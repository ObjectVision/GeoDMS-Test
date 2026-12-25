import os
import shutil
import re
import psutil
from datetime import datetime
import time
import pickle
import difflib
import subprocess
import shlex
import argparse
import csv
import sys
import traceback
from bokeh import plotting
from bokeh.document import Document
from bokeh.models import HoverTool, PanTool, ResetTool, WheelZoomTool, CheckboxGroup, CheckboxButtonGroup, CustomJS, CustomJSHover, Legend, LegendItem, Label, ColumnDataSource, Div, InlineStyleSheet
from bokeh.layouts import row, column
from bokeh.palettes import Category10, Category20, Category20b, Category20c
import glob
import filecmp


def _harden_stdio():
    """Make stdout/stderr survive any character, whatever the environment says.

    A multi-hour regression run must never die because a log line it merely
    ECHOES cannot be encoded. Two ways that happened here:

    * redirected output defaults to the locale codec with errors="strict"
      (cp1252 on this box), so one non-cp1252 character in a GeoDMS log line
      raises UnicodeEncodeError out of an innocent print();
    * a shim that sets the handler in a cmd one-liner --
      `set PYTHONIOENCODING=cp1252:replace && python full.py ...` -- silently
      passes the TRAILING SPACE into the value, so every encode raises
      `LookupError: unknown error handler name 'replace '`. That killed the
      20.15.1.l run on 2026-08-17 at 03:04 inside readLogAllocator's print,
      after 17 tests and 2.5 hours, with t641_1 already successfully run.

    So: unless the stream already carries a handler that CANNOT raise, switch it
    to backslashreplace -- lossy in the console only, never fatal, and the escaped
    characters stay readable in the log. That also covers "surrogateescape", the
    default on some hosts, which still raises on an ordinary character the codec
    does not know.
    """
    never_raises = {"replace", "backslashreplace", "xmlcharrefreplace", "namereplace", "ignore"}
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # not a TextIOWrapper (pytest capture, pipes in some hosts)
            continue
        handler = getattr(stream, "errors", None)
        if handler in never_raises:
            continue
        try:
            reconfigure(errors="backslashreplace")
        except Exception as e:  # last resort: say so, but keep running
            print(f"could not harden stdio error handler ({handler!r}): {e!r}")


_harden_stdio()


class Experiment:
    def __init__(self, name:str=None, command:str=None, experiment_folder:str=None, environment_variables=None, cwd=None, geodms_logfile:str=None, indicator_results_file:str=None, binary_experiment_file:str=None, file_comparison:tuple=None, store_results:bool=True, pre_clean:list=None):
        self.name                   = name
        self.command                = command
        self.experiment_folder      = experiment_folder
        self.environment_variables  = environment_variables
        self.cwd                    = cwd
        self.geodms_logfile         = geodms_logfile
        self.indicator_results_file = indicator_results_file
        self.binary_experiment_file = binary_experiment_file
        self.file_comparison=file_comparison
        self.store_results = store_results
        self.pre_clean = pre_clean or []  # dirs/files to delete right before this experiment runs (stale output it regenerates)
        self.result = {}

    def __str__(self):
        return f"Experiment: name:{self.name} command:{self.command}"
    
    def __repr__(self):
        # name;command;experiment_folder;environment_variables;cwd;geodms_logfile;binary_experiment_file
        return f"{self.name};{self.command};{self.experiment_folder};{self.environment_variables};{self.cwd};{self.geodms_logfile};{self.binary_experiment_file}"
    
    def __eq__(self, other):
        name_is_eq = self.name == other.name
        command_is_eq = self.command == other.command
        exp_fldr_is_eq = self.experiment_folder == other.experiment_folder
        env_vars_is_eq = self.environment_variables == other.environment_variables
        cwd_is_eq = self.cwd == other.cwd
        logfile_is_eq = self.geodms_logfile == other.geodms_logfile
        binfile_is_eq = self.binary_experiment_file == other.binary_experiment_file
        return name_is_eq and command_is_eq and exp_fldr_is_eq and env_vars_is_eq and cwd_is_eq and logfile_is_eq and binfile_is_eq  

    def summary(self) -> dict:
        status = True if self.result else False
        log = self.result.get('log') if self.result else None
        if not log or not log.get('time'):
            # Experiment ran but produced no profile samples (a truncated or
            # failed run, or a sampler that wrote 0 rows). Return a no-data
            # summary with the same keys so the report renders an empty cell
            # -- still showing the real pass/fail status set by the caller --
            # instead of crashing on log['time'][0] (issue: empty report columns).
            return {"status": status, "command": self.command, "start_time": None,
                    "end_time": None, "duration": 0, "highest_commit": 0, "highest_rss": 0,
                    "total_read": 0, "total_write": 0, "max_threads": 0}
        start_time = log['time'][0]
        end_time = log['time'][-1]
        duration = (end_time - start_time).total_seconds()
        # vms = piek COMMITTED: psutil's vms is op Windows de commit charge (PagefileUsage),
        # wat de run nodig heeft ook als het niet in het RAM past -- het getal waarop het
        # rapport geheugen beoordeelt. Op Linux is het VmSize (virtuele adresruimte).
        # rss = piek FYSIEK geheugen; loopt vast op het RAM zodra de run swapt.
        highest_commit = max(log['vms'])
        highest_rss = max(log['rss'])
        total_read = log['total_read_bytes'][-1]
        total_write = log['total_write_bytes'][-1]
        max_threads = max(log['num_threads'])

        return {"status":status, "command":self.command, "start_time":start_time, "end_time":end_time, "duration":duration, "highest_commit":highest_commit, "highest_rss":highest_rss, "total_read":total_read, "total_write":total_write, "max_threads":max_threads}

def readLog(log_filename, filter=None):
    ret = {"time":[], "text":[]}
    if not log_filename or not os.path.exists(log_filename):
        return ret

    # Decode explicitly, and never let one odd byte kill a multi-hour run.
    # GeoDMS writes its log as UTF-8 (e.g. the area unit renders as "m²" =
    # 0xC2 0xB2), but the text can carry raw high bytes straight from the data:
    # t060's issue-#1119 area-metric deprecation warning embeds a 0xFF separator
    # in "EPSG:28992<0xFF>wmts_layer". Without an explicit encoding this open()
    # used the LOCALE default -- cp1252 on a Dutch/US Windows box, which happens
    # to absorb 0xFF, but strict UTF-8 wherever the interpreter runs in UTF-8
    # mode (PYTHONUTF8=1, -X utf8, or a UTF-8 locale). There it raised
    # UnicodeDecodeError from getLogInfoForPlotting AFTER the test's GeoDmsRun had
    # already succeeded, aborting the whole suite mid-run (2026-07-29: killed a
    # 20.8.0.m run at experiment 3 of 31).
    # utf-8 + errors="replace" is also MORE faithful than the old locale default:
    # cp1252 mangled "m²" into "mÂ²" in the rendered report.
    # (RunExperiments' sibling log read at ~line 515 already guarded this with
    # errors="ignore"; this is the same defence for the plotting path.)
    with open(log_filename, "r", encoding="utf-8", errors="replace") as f:
        date_end = 19
        while (True):
            line = f.readline()
            if not line:
                break
                
            if len(line) <= 26: # empty line, no information
                continue
                 
            if not line[0].isnumeric():
                continue
                
            if filter and not filter in line:
                continue

            date  = line[0:date_end]

            #2023-11-15 09:39:22
            datet = datetime.strptime(date, "%Y-%m-%d %H:%M:%S")
            ret["time"].append(datet)
            ret["text"].append(f"{line[date_end:]}<br>")
    return ret

def readLogAllocator(log_fn, start_time):
    log_alloc = {"time":[], "dtime":[], "reserved":[], "allocated":[], "freed":[], "uncommitted":[], "PageFileUsage":[]}
    alloc_log = readLog(log_fn, filter="Reserved in Blocks")

    if len(alloc_log["time"]) == 0:
        return None

    for ind in range(len(alloc_log["time"])):
        print(alloc_log["time"][ind], alloc_log["text"][ind])  
        # 2023-11-21 14:10:50[1]Reserved in Blocks 63532[MB]; allocated: 0[MB]; freed: 62532[MB]; uncommitted: 999[MB]; PageFileUsage: 62767[MB]
        integers_in_entry = re.findall(r"\d+", alloc_log["text"][ind])[1:]
        print(integers_in_entry)
        if len(integers_in_entry) < 5:
            continue
        
        log_alloc["time"].append(alloc_log["time"][ind])
        log_alloc["dtime"].append((alloc_log["time"][ind]-start_time).total_seconds())
        log_alloc["reserved"].append(int(integers_in_entry[0])*10**-3)      # [GB]
        log_alloc["allocated"].append(int(integers_in_entry[1])*10**-3)     # [GB]
        log_alloc["freed"].append(int(integers_in_entry[2])*10**-3)         # [GB]
        log_alloc["uncommitted"].append(int(integers_in_entry[3])*10**-3)   # [GB]
        log_alloc["PageFileUsage"].append(int(integers_in_entry[4])*10**-3) # [GB]
    return log_alloc

def _to_wsl_path(p:str) -> str:
    """Translate a Windows path like 'C:/foo/bar.csv' into the WSL form
    '/mnt/c/foo/bar.csv'. Paths that already look POSIX or are not drive-
    rooted are returned unchanged."""
    if not p or len(p) < 2:
        return p
    if p[1] == ":" and p[0].isalpha():
        return f"/mnt/{p[0].lower()}{p[2:]}".replace("\\", "/")
    return p.replace("\\", "/")


def _read_sampler_csv(csv_path:str) -> dict:
    """Read a linux_sampler.py CSV into the same dict shape as the
    Windows-side profile_log. Returns an empty-but-keyed dict if the
    CSV is missing or unreadable, so downstream code sees consistent
    structure even on sampler failure."""
    profile_log = {"time":[], "dtime":[], "cpu_percent":[], "cpu_curr_time":[],
                   "memory_percent":[], "rss":[], "vms":[], "num_threads":[],
                   "total_read_bytes":[], "total_write_bytes":[],
                   "net_connections":[], "processes":[]}
    if not os.path.exists(csv_path):
        return profile_log
    try:
        with open(csv_path, "r", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                # `time` is ISO-8601 in the CSV; profile_log uses datetime
                # objects on the Windows path, so parse for parity.
                try:
                    t = datetime.fromisoformat(row["time"])
                except (ValueError, KeyError):
                    continue
                profile_log["time"].append(t)
                profile_log["dtime"].append(float(row["dtime"]))
                profile_log["cpu_percent"].append(float(row["cpu_percent"]))
                profile_log["cpu_curr_time"].append(float(row["cpu_curr_time"]))
                profile_log["memory_percent"].append(float(row["memory_percent"]))
                profile_log["rss"].append(float(row["rss"]))
                profile_log["vms"].append(float(row["vms"]))
                profile_log["num_threads"].append(int(row["num_threads"]))
                profile_log["total_read_bytes"].append(float(row["total_read_bytes"]))
                profile_log["total_write_bytes"].append(float(row["total_write_bytes"]))
                profile_log["net_connections"].append(int(row["net_connections"]))
                profile_log["processes"].append(int(row["processes"]))
    except (OSError, csv.Error, ValueError) as e:
        print(f"_read_sampler_csv: failed to parse {csv_path}: {e}")
    return profile_log


def _tree_kill(parent_process:psutil.Process):
    """Terminate parent_process AND every descendant. Plain
    parent_process.kill() on Windows is TerminateProcess on a single PID
    — it doesn't propagate to children, so a `cmd.exe` wrapper's wsl.exe
    descendants survive as orphans, conhost keeps the console window
    visible, and the Linux GeoDmsRun keeps running detached. Walk first
    so we don't lose visibility into descendants when the parent dies."""
    try:
        descendants = parent_process.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        descendants = []
    for p in descendants:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    try:
        parent_process.kill()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    # Belt-and-braces on Windows: also issue `taskkill /T /F /PID <ppid>`
    # in case a child was reparented mid-walk and now hangs off the
    # session leader instead of our parent. Cheap and silent on success.
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(parent_process.pid)],
                capture_output=True, check=False,
            )
        except FileNotFoundError:
            pass


def getProcessCurrentStatistics(process:psutil.Process, experiment_start_time):
    t=None
    dt=None
    cpu_p=0
    mem_p=0
    rss=0
    vms=0
    num_threads=0
    rb=0
    wb=0
    net_c=0

    try:
        with process.oneshot():
            cur_time = datetime.now()
            t = cur_time
            dt = (cur_time-experiment_start_time).total_seconds()
            cpu_p_raw = process.cpu_percent()
            num_cpus = psutil.cpu_count()
            cpu_p = cpu_p_raw / num_cpus
            if cpu_p_raw > 0.0:
                print(f"{process.name()} {num_cpus} {cpu_p_raw} {cpu_p}")
            mem_p = process.memory_percent()
            memory_info = process.memory_info()
            rss = memory_info.rss * 10.0**-9.0 # GB
            vms = memory_info.vms * 10.0**-9.0 # GB
            num_threads = process.num_threads()
            io_counters = process.io_counters()
            rb = io_counters.read_bytes/10.0**9 # GB
            wb = io_counters.write_bytes/10.0**9 # GB
            net_c = len(process.net_connections())
    except:
        return [t, dt, cpu_p, mem_p, rss, vms, num_threads, rb, wb, net_c]
    return [t, dt, cpu_p, mem_p, rss, vms, num_threads, rb, wb, net_c]

# Per-test wall-clock timeout caps (seconds). A test that runs longer than ~5x
# its expected duration is treated as hung/regressed, tree-killed, and the suite
# continues -- so a fast test can never block the whole run for hours again (a 4s
# test once held the run on the flat 4h default). Values are 5x the benchmark
# duration determined from the historical reports, rounded, floored at 60s.
# t301 uses its post-fix benchmark (~2.5 min), NOT the stale pre-fix 2.9h.
# Tests not listed (e.g. indicator sub-steps) fall back to DEFAULT_TIMEOUT.
DEFAULT_TIMEOUT = 14400  # 4h, safe fallback for tests with no determined cap
# WSL (.l) is markedly slower on I/O-heavy tests (drvfs over /mnt), so linux runs
# get extra headroom on top of the base cap before a test counts as hung.
LINUX_TIMEOUT_FACTOR = 2
TEST_TIMEOUTS = {
    # 2026-08-11: verruimd van 60 naar 600 -- de dekkingsronde bracht t010 naar
    # ~3110 testjes (~150 s engine-tijd op 20.13); de oude cap tree-killde de run
    # halverwege, wat eruitzag als een stille engine-crash (log midden in een regel
    # afgebroken, geen [E])
    # 2026-08-11 (later): opnieuw geraakt, zelfde beeld. De for_each-familie (1632
    # varianten) + bp-kernelsuffixen brachten t010 naar ~4778 testjes, en oude
    # engines zijn trager: 17.4.6/18.1.2/19.0.0 liepen alle drie tegen de 600 s.
    # Nu 3600 s -- ruim boven de traagste meting, en een echte hang blijft zichtbaar
    # doordat de indicator dan ontbreekt en het log midden in een regel stopt.
    "t010_operator_test":                                  3600,
    "t050_Storage_Write_Shape_Polygon_Folder_Compare":     60,
    "t051_Storage_Write_Csv_Memory":                       120,    # 4-11 s from 18.1.2 to 20.31.0 (2026-12-10)
    "t060_Storage_BAGSnapshot_Utrecht_GeoPackage_Compare": 1500,   # ~25m
    "t100_network_connect":                                60,
    "t101_network_od_pc4_dense":                           1200,   # ~20m
    "t102_network_od_pc6_sparse":                          60,
    "t151_conversie_bl_rd_test":                           60,
    "t200_grid_Poly2Grid":                                 180,
    "t300_xml_ReadParse":                                  750,
    "t301_BAG_ResidentialType":                            750,    # post-fix ~2.5m x5
    "t405_1_NetworkModel_PBL_prepare_data":                4500,
    "t405_2_NetworkModel_PBL_zonderFence":                 5400,
    "t405_3_NetworkModel_PBL_metFence":                    5400,
    "t410_NetworkModel_EU":                                1500,
    # t406 (network model, one province): at least 6000 s per step (2026-12-24). Five times the duration on
    # 20.31.0.m (2026-12-07) left the merge steps 120 s, which 21.0.0.l overran by writing slowly to /mnt/c
    # (six t406_6 steps killed at 240 s, and t406_7/t406_8 then lacked their input); a slow step should show
    # as slow, not as a timeout. t406_4 keeps its five times, which is already more.
    "t406_1_1_NetworkModel_Sources_OSM":                   6000,
    "t406_1_2_NetworkModel_Sources_GTFS":                  6000,
    "t406_2_NetworkModel_Legs":                            6000,
    "t406_3_NetworkModel_Chains":                          6000,
    "t406_4_NetworkModel_CarCaches":                       7920,
    "t406_5_1_NetworkModel_Output_WW":                     6000,
    "t406_5_2_NetworkModel_Output_CC":                     6000,
    "t406_5_3_NetworkModel_Output_Car":                    6000,
    "t406_5_4_NetworkModel_Output_W_PT_W":                 6000,
    "t406_5_5_NetworkModel_Output_Crm_PT_W":               6000,
    "t406_5_6_NetworkModel_Output_Crm_PT_ovfC":            6000,
    "t406_6_1_NetworkModel_Merge_WW__W_PT_W":              6000,
    "t406_6_2_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_W": 6000,
    "t406_6_3_NetworkModel_Merge_Auto":                    6000,
    "t406_6_4_NetworkModel_Merge_WW__W_PT_W__Car":         6000,
    "t406_6_5_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_W__Car": 6000,
    "t406_6_6_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_ovfC": 6000,
    "t406_6_7_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_ovfC__Car": 6000,
    "t406_7_1_NetworkModel_MergeCounts_WW__W_PT_W":        6000,
    "t406_7_2_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_W": 6000,
    "t406_7_3_NetworkModel_MergeCounts_Auto":              6000,
    "t406_7_4_NetworkModel_MergeCounts_WW__W_PT_W__Car":   6000,
    "t406_7_5_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_W__Car": 6000,
    "t406_7_6_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_ovfC": 6000,
    "t406_7_7_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_ovfC__Car": 6000,
    "t406_8_NetworkModel_Results":                         6000,
    "t611_Lus_demo_2023":                                  180,
    "t612_LandUseModelling":                               900,
    "t641_1_RSopen_MakeBaseData":                          5400,   # 90m cap (bench ~34m warm; ~57m from-scratch BaseData regen on .m)
    "t641_2_RSopen_Allocatie":                             10800,  # 3h cap (benchmark ~20m on .m; cap is a hang-guard. With the x2 linux factor -> 6h: a swap-bound .l run on a 128 GB host (~155 GB working set, RunAllLinuxTests) writes correct output but needs >2h -- it was tree-killed mid Y2040 with zero errors at the old cap)
    # t407 (network model, two departure moments since 24 December 2026): five times the duration measured on the local msbuild of main 9049665a5 (21.0.0 sources, OVSRV05, 24 December 2026), rounded up to whole minutes, at least 10 minutes, which leaves room for the slow writes of .l to /mnt/c that killed six t406_6 steps at 240 s
    "t407_1_1_NetworkModel_Sources_OSM":                   720,
    "t407_1_2_NetworkModel_Sources_GTFS":                  1440,
    "t407_2_NetworkModel_Legs":                            660,
    "t407_3_NetworkModel_Chains":                          1020,
    "t407_4_NetworkModel_CarCaches":                       4980,
    "t407_5_1_NetworkModel_Output_WW":                     600,
    "t407_5_2_NetworkModel_Output_CC":                     600,
    "t407_5_3_NetworkModel_Output_Car":                    600,
    "t407_5_4_NetworkModel_Output_W_PT_W":                 600,
    "t407_5_5_NetworkModel_Output_Crm_PT_W":               600,
    "t407_5_6_NetworkModel_Output_Crm_PT_ovfC":            600,
    "t407_6_1_NetworkModel_Merge_WW__W_PT_W":              600,
    "t407_6_2_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_W": 600,
    "t407_6_3_NetworkModel_Merge_Auto":                    600,
    "t407_6_4_NetworkModel_Merge_WW__W_PT_W__Car":         600,
    "t407_6_5_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_W__Car": 600,
    "t407_6_6_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_ovfC": 600,
    "t407_6_7_NetworkModel_Merge_WW__CC__W_PT_W__Crm_PT_ovfC__Car": 600,
    "t407_7_1_NetworkModel_MergeCounts_WW__W_PT_W":        600,
    "t407_7_2_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_W": 600,
    "t407_7_3_NetworkModel_MergeCounts_Auto":              600,
    "t407_7_4_NetworkModel_MergeCounts_WW__W_PT_W__Car":   600,
    "t407_7_5_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_W__Car": 600,
    "t407_7_6_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_ovfC": 600,
    "t407_7_7_NetworkModel_MergeCounts_WW__CC__W_PT_W__Crm_PT_ovfC__Car": 600,
    "t407_8_NetworkModel_Results":                         600,
    # t642 (RSopen v2026.12, Noord-Holland): five times the duration measured on 20.31.0.m (OVSRV05, 2026-12-08),
    # rounded up to whole minutes, at least 2 minutes. Measured: 72, 131, 228, 90, 375, 310, 310 and 5 s (25 min in all).
    "t642_1_RSopen_BaseData_Run1": 360,
    "t642_1_RSopen_BaseData_Run2": 660,
    "t642_1_RSopen_BaseData_Run3": 1140,
    "t642_2_RSopen_VariantData_Run1": 480,
    "t642_2_RSopen_VariantData_Run2": 1920,
    "t642_3_RSopen_Allocatie_Y2040": 1560,
    "t642_3_RSopen_Allocatie_Y2050": 1560,
    "t642_4_RSopen_Uitkomsten": 120,
    # t643 (RSopen v2026.12, national), measured on a 128 GB host with 20.31.0.m in December 2026:
    # base data 3, 3 and 11 min, variant data 8 and 10 min, each allocation 22 min at a peak commit
    # of 250 GB, the measurement seconds. The caps are hang guards with room for a 64 GB host such as
    # OVSRV05, where the allocations run largely on the page file.
    "t643_1_RSopen_BaseData_Run1":                         1800,
    "t643_1_RSopen_BaseData_Run2":                         1800,
    "t643_1_RSopen_BaseData_Run3":                         5400,
    "t643_2_RSopen_VariantData_Run1":                      2700,
    "t643_2_RSopen_VariantData_Run2":                      3600,
    "t643_3_RSopen_Allocatie_Y2040":                       10800,
    "t643_3_RSopen_Allocatie_Y2050":                       10800,
    "t643_4_RSopen_Uitkomsten":                            900,
    # t408 (network model, one OD pair, eight sets of settings through UpdateAll.cmd): five times the duration of each set on the local msbuild
    # of main 9049665a5 (OVSRV05, 25 December 2026, the pair Amersfoort Wijk 02 to Utrecht Binnenstad), rounded up to whole minutes, at least
    # 10 minutes: A 1348 s, which makes every cache, B 172, C 179, D 652, E 679, F 185, G 750 (stop blocks of 52), H 628.
    "t408_1_1_ODPair_A_UpdateAll":                         6780,
    "t408_2_1_ODPair_B_UpdateAll":                         900,
    "t408_3_1_ODPair_C_UpdateAll":                         900,
    "t408_4_1_ODPair_D_UpdateAll":                         3300,
    "t408_5_1_ODPair_E_UpdateAll":                         3420,
    "t408_6_1_ODPair_F_UpdateAll":                         960,
    "t408_7_1_ODPair_G_UpdateAll":                         3780,
    "t408_8_1_ODPair_H_UpdateAll":                         3180,
    "t408_1_2_ODPair_A_Options":                            600,
    "t408_2_2_ODPair_B_Options":                            600,
    "t408_3_2_ODPair_C_Options":                            600,
    "t408_4_2_ODPair_D_Options":                            600,
    "t408_5_2_ODPair_E_Options":                            600,
    "t408_6_2_ODPair_F_Options":                            600,
    "t408_7_2_ODPair_G_Options":                            600,
    "t408_8_2_ODPair_H_Options":                            600,
    "t408_9_ODPair_Results":                               600,
    # t409 (the country, heavy tier): the same rule on its trial run of 25 December 2026: the sources 381 s, the first call of UpdateAll.cmd
    # 8,167 s (the car cache 4,457 s and the chains 1,668 s of it), the second call 123 s, the measurement 58 s.
    "t409_1_Country_Sources":                              1920,
    "t409_2_Country_UpdateAll":                            40860,
    "t409_3_Country_SecondCall":                           660,
    "t409_8_NetworkModel_Results":                         600,
    "t710_2UP":                                            360,
    "t720_2BURP":                                          3600,
    "t810_ValLuisa":                                       1500,
    "t910_Cusa2_Africa":                                   240,
    "t1630_expandtest":                                    300,
    "t1640_value_info":                                    60,
    "t1642_value_info_group_by":                           60,
    "t1742_command_statistics":                            60,
    "t2000_hestia_hWP_asl_statistics":                     21600,  # ~6h
}

def timeout_for_experiment(exp) -> int:
    """Per-test wall-clock timeout cap. exp.name is '<resultfolder>__<test>';
    look the test part up in TEST_TIMEOUTS, else DEFAULT_TIMEOUT. Linux-flavor
    (.l, wsl) commands get LINUX_TIMEOUT_FACTOR extra headroom (drvfs is slow)."""
    name = getattr(exp, "name", "") or ""
    test = name.split("__", 1)[1] if "__" in name else name
    base = TEST_TIMEOUTS.get(test, DEFAULT_TIMEOUT)
    # GEODMS_TEST_TIMEOUT_FACTOR multiplies every cap of a run, for a one-off run that is known to take longer (such as t407 with
    # GEODMS_Overridable_Test_OriginStopsOnly=FALSE, whose chain step has 500 stop blocks instead of 37) or a slow machine.
    base = int(base * float(os.environ.get("GEODMS_TEST_TIMEOUT_FACTOR", "1") or "1"))
    cmd = getattr(exp, "command", "") or ""
    if cmd.lstrip().lower().startswith("wsl"):
        base *= LINUX_TIMEOUT_FACTOR
    return base

def getPerformance(exp:Experiment, sampling_rate=1.0, timeout=14400):
    profile_log = {"time":[], "dtime":[], "cpu_percent":[], "cpu_curr_time":[], "memory_percent":[], "rss":[], "vms":[], "num_threads":[], "total_read_bytes":[], "total_write_bytes":[], "net_connections":[], "processes":[]} # rss=resident set size (aka physical non swapped memory in use by process), vms virtual memory ize
    command_with_args = exp.command
    environment_string = exp.environment_variables
    cwd = exp.cwd
    profiler_status = "ok"
    profiler_status_detail = ""
    sample_csv = None
    is_linux_flavor = False

    try:
        # If command_with_args is a full string like "path\\to\\script.bat arg1 arg2"
        # and the first part is a relative path, resolve it:
        parts = shlex.split(command_with_args)  # splits respecting quotes

        if cwd:
            parts[0] = os.path.abspath(os.path.join(cwd, parts[0]))  # make sure script path is absolute

        # ----- Linux/WSL flavor detection (#1104) --------------------
        # For the .l flavor, parts looks like:
        #   ["wsl", "--", "/opt/ObjectVision/GeoDms<ver>/GeoDmsRun", ...]
        # Splice run_with_sampler.sh between "--" and GeoDmsRun so the
        # wrapper runs Linux-side and forks linux_sampler.py against the
        # exact GeoDmsRun PID. The CSV path is on the Windows side (under
        # the experiment folder) and translated to /mnt/<x>/... for wsl.
        is_linux_flavor = bool(parts) and parts[0] in ("wsl", "wsl.exe") and len(parts) >= 3 and parts[1] == "--"
        if is_linux_flavor:
            geodms_exec_linux = parts[2]
            install_root_linux = os.path.dirname(geodms_exec_linux)
            wrapper_linux = f"{install_root_linux}/profiler/run_with_sampler.sh"
            sample_csv = os.path.join(exp.experiment_folder, f"{exp.name}.sample.csv").replace("\\", "/")
            sample_csv_linux = _to_wsl_path(sample_csv)
            # Remove a stale CSV from a prior aborted run so an empty/old
            # file can't masquerade as a successful sample.
            if os.path.exists(sample_csv):
                try:
                    os.remove(sample_csv)
                except OSError:
                    pass
            parts = parts[:2] + [
                wrapper_linux, sample_csv_linux, str(sampling_rate), "--",
            ] + parts[2:]

        title = exp.name.replace('"', "'")  # zorg dat er geen quotes inzitten
        print(f"Running subprocess: {parts}, cwd={cwd}, title={title}")

        # Bouw custom_env, en vertaal environment_string
        custom_env = os.environ.copy()  # behoud bestaande omgeving
        if environment_string:
            for pair in environment_string.split(';'):
                if '=' in pair:
                    key, value = pair.split('=', 1)
                    custom_env[key.strip()] = value.strip()

        # Construct a single command that sets the title, calls the batch, and optionally pauses (if needed to detect command-line syntax errors)
        cmd_parts = [
            "cmd", "/C",#"/k",  # new console, keep open on error
            "title", title, "&&",  # set title
            "call",  # call the batch file
        ] + parts  # add the rest of the command
        # + ["&&", "pause"]  # keep the console open, uncomment for debugging non-waiting failures

        cmd_parts_final = []
        for cmd_part in cmd_parts:
            cmd_parts_final.append(cmd_part.replace('"', ""))
        print(f"Full command: {cmd_parts}\n")

        cmd_parts = cmd_parts_final

        # Launch this in a new console window (not via start!)
        try:
            parent_process_open_handle = subprocess.Popen(
                cmd_parts,
                cwd=cwd, env=custom_env,
                creationflags=subprocess.CREATE_NEW_CONSOLE,
                shell=False
            )
        except Exception as e:
            pass

        parent_process = psutil.Process(parent_process_open_handle.pid)
        experiment_start_time = datetime.fromtimestamp(parent_process.create_time())
        cpu_ct = 0

        if is_linux_flavor:
            # No Windows-side sample loop -- linux_sampler.py inside WSL is
            # writing the CSV. Just watch for timeout and wait. The CSV is
            # ingested after parent_process.wait() returns.
            while psutil.pid_exists(parent_process.pid):
                if (datetime.now() - experiment_start_time).total_seconds() > timeout:
                    profiler_status = "failed"
                    profiler_status_detail = f"timeout after {timeout}s -- tree-killed"
                    _tree_kill(parent_process)
                    break
                time.sleep(sampling_rate)
        else:
            while (psutil.pid_exists(parent_process.pid)):
                time_measurement_start = datetime.now()

                # timeout
                if (time_measurement_start - experiment_start_time).total_seconds() > timeout:
                    profiler_status = "failed"
                    profiler_status_detail = f"timeout after {timeout}s -- tree-killed"
                    _tree_kill(parent_process)
                    break

                try: # dry run cpu_p for every child, first time cpu_percent() always returns 0.0, see

                    child_processes = parent_process.children(recursive=True)
                    dummy_parent_cpu_p = parent_process.cpu_percent()
                    for child_process in child_processes:
                        dummy_child_cpu_p = child_process.cpu_percent()
                except:
                    pass
                time.sleep(0.1)

                t, dt, cpu_p, mem_p, rss, vms, num_threads, rb, wb, net_c = getProcessCurrentStatistics(parent_process, experiment_start_time)
                if not t:
                    continue

                # add a log row to each attribute
                profile_log["time"].append(t)
                profile_log["dtime"].append(dt)
                profile_log["cpu_percent"].append(cpu_p)
                profile_log["memory_percent"].append(mem_p)
                profile_log["rss"].append(rss)
                profile_log["vms"].append(vms)
                profile_log["num_threads"].append(num_threads)
                profile_log["total_read_bytes"].append(rb)
                profile_log["total_write_bytes"].append(wb)
                profile_log["net_connections"].append(net_c)

                profile_log["processes"].append(len(child_processes)+1)

                for child_process in child_processes:
                    t, _, cpu_p, mem_p, rss, vms, num_threads, rb, wb, net_c = getProcessCurrentStatistics(child_process, experiment_start_time)
                    if not t:
                        continue
                    profile_log["cpu_percent"][-1]       += cpu_p
                    profile_log["memory_percent"][-1]    += mem_p
                    profile_log["rss"][-1]               += rss
                    profile_log["vms"][-1]               += vms
                    profile_log["num_threads"][-1]       += num_threads
                    profile_log["total_read_bytes"][-1]  += rb
                    profile_log["total_write_bytes"][-1] += wb
                    profile_log["net_connections"][-1]   += net_c
                cpu_ct += profile_log["cpu_percent"][-1] / 100.0
                profile_log["cpu_curr_time"].append(cpu_ct)

                time_measurement_end = datetime.now()
                dtimestamp = (time_measurement_end-time_measurement_start).total_seconds()
                sleep_time = sampling_rate-dtimestamp

                if sleep_time > 0.0:
                    time.sleep(sleep_time)
                else:
                    print(f"Warning: measurements of calculation process took {dtimestamp} seconds, and is longer than sampling rate: {sampling_rate}")

    except FileNotFoundError as e:
        print(f"FileNotFoundError: {e}")
        print("Check if the batch, command, or executable file exists at the specified location:")
        print(f"  Resolved command path: {parts[0]}")
        print(f"  Working directory: {cwd}")
        if profiler_status == "ok":
            profiler_status = "failed"
            profiler_status_detail = f"FileNotFoundError: {e}"

    except Exception as e:
        print(f"Unexpected error occurred: {e}")
        if profiler_status == "ok":
            profiler_status = "failed"
            profiler_status_detail = f"sampling exception: {e}"

    return_code = parent_process.wait()

    # ---- Linux-flavor: ingest sampler CSV -----------------------------
    if is_linux_flavor and sample_csv:
        linux_log = _read_sampler_csv(sample_csv)
        if not linux_log["time"]:
            if profiler_status == "ok":
                profiler_status = "unavailable"
                profiler_status_detail = (
                    "WSL sampler produced no rows; run_with_sampler.sh or "
                    "linux_sampler.py may be missing from the .deb install "
                    "(check /opt/ObjectVision/GeoDms<ver>/profiler/), or "
                    "python3-psutil is not installed in the WSL distro."
                )
        else:
            profile_log = linux_log

    # ---- Common: detect empty/short profile_log as a sampler failure --
    # A real GeoDmsRun is expected to take at least a few seconds. If the
    # run took noticeable wall time but we ended up with zero samples or a
    # near-zero CommitCharge while the test reported success, the sampler
    # was broken. Flag it so VisualizeExperiments can overlay a placeholder
    # series instead of misleading the user with a flat-zero line.
    wall_time_s = (datetime.now() - experiment_start_time).total_seconds()
    if profiler_status == "ok" and wall_time_s >= 5 and len(profile_log["time"]) == 0:
        profiler_status = "failed"
        profiler_status_detail = (
            f"sampler produced 0 rows for a {wall_time_s:.0f}s run "
            "(test may still have passed -- check GeoDmsRun /L log)"
        )

    # ---- Detect a binary that crashed at startup before it ran anything ----
    # A successful GeoDmsRun/GeoDmsGuiQt always writes its /L log, starting with
    # the "@@@@@ Logging started" header. If the run reports success (return_code
    # 0) but the log was never written / is empty / lacks that header, the binary
    # aborted before doing any work and the 0 is bogus -- e.g. a GeoDmsGuiQt Qt
    # platform-plugin abort or segfault on .l, whose real exit code is swallowed
    # by the wsl -> run_with_sampler.sh -> timeout pipe chain (observed: reported
    # "finished (ok)" with a 231-byte header-only sample and no /L log). Surface
    # it as a failure instead of a hollow "ok".
    log_fn = getattr(exp, "geodms_logfile", None)
    if return_code == 0 and log_fn:
        logged_start = False
        try:
            if os.path.exists(log_fn) and os.path.getsize(log_fn) > 0:
                with open(log_fn, "r", errors="ignore") as f:
                    logged_start = "Logging started" in f.read(8192)
        except OSError:
            logged_start = False
        if not logged_start:
            return_code = 134  # crashed before logging (SIGABRT-ish) -> renders as fail
            if profiler_status == "ok":
                profiler_status = "failed"
                profiler_status_detail = (
                    f"GeoDms binary wrote no /L log ({log_fn}); it aborted at "
                    "startup before doing any work, so the 0 exit code is bogus "
                    "(e.g. a GeoDmsGuiQt Qt-platform/segfault on .l swallowed by "
                    "the wsl/run_with_sampler.sh/timeout chain)."
                )

    #C005 -> access violation niet in log
    # return_code 0 -> geen fout
    # return_code > 0 fout
    # toevoegen log file aan output
    # error level -> kleur
    return profile_log, experiment_start_time, return_code, profiler_status, profiler_status_detail

def getClosestLog(dms_log_t, profile_log, param, current_ind):
    smallest_dt = float("inf") # start with positive infinity
    ind_chosen = None
    profile_log_time_array = profile_log["time"]
    max_ind = len(profile_log_time_array)

   # Start searching from the initial estimate and go in both directions
    for direction in (-1, 1):  # First search backwards, then forwards
        search_ind = current_ind
        while 0 <= search_ind < max_ind:
            profile_log_t = profile_log_time_array[search_ind]
            dt = abs((dms_log_t - profile_log_t).total_seconds())
            
            # Update if a smaller dt is found
            if dt < smallest_dt:
                smallest_dt = dt
                ind_chosen = search_ind
            elif dt > smallest_dt:
                # If the difference is increasing or larger than already found values, stop searching in this direction
                break
            
            search_ind += direction

    assert ind_chosen is not None, (
        "dms_log datetime falls within profile log datetime range, "
        "hence index should be between 0 and the end of the profile log"
    )
    return (ind_chosen, profile_log[param][ind_chosen])

def getClosestProfilelogForGeodmslog(profile_log, geodms_log, param):
    xy = {"ind":[], "x":[], "y":[], "dms_log_ind":[]}
    ind = 0
    profile_log_first_datetime = profile_log['time'][0]
    profile_log_last_datetime = profile_log['time'][-1]

    for i, dms_log_t in enumerate(geodms_log["time"]):
        if not (profile_log_first_datetime <= dms_log_t <= profile_log_last_datetime):
            print(f"Geodms log entry is outside experiment timeline: {dms_log_t}")
            continue

        (ind, y) = getClosestLog(dms_log_t, profile_log, param, ind)
        xy["ind"].append(ind)
        xy["x"].append(profile_log["dtime"][ind])
        xy["y"].append(y)
        xy["dms_log_ind"].append(i)
    return xy

def getCompactClosestLogForRLog(profile_log, geodms_log, param, max_lines=50):
    rlog_compact = {"inds":{}, "x":[], "y":[], "text":[], "num_text_lines":[], "IsEnded":{}}
    xy = getClosestProfilelogForGeodmslog(profile_log, geodms_log, param)
    
    ind_cur = 0
    for i in range(len(xy["x"])):
        ind_log = xy["ind"][i]
        dtime = xy["x"][i]
        val   = xy["y"][i]
        ind_geodms_log = xy["dms_log_ind"][i]

        if ind_log not in rlog_compact["inds"]:
            rlog_compact["inds"][ind_log] = ind_cur
            rlog_compact["x"].append(dtime)
            rlog_compact["y"].append(val)
            rlog_compact["text"].append(geodms_log["text"][ind_geodms_log])
            rlog_compact["num_text_lines"].append(1)
            ind_cur += 1
        else:
            rlog_compact["num_text_lines"][rlog_compact["inds"][ind_log]] += 1
            if (rlog_compact["num_text_lines"][rlog_compact["inds"][ind_log]] > max_lines):
                continue
            rlog_compact["text"][rlog_compact["inds"][ind_log]] += geodms_log["text"][ind_geodms_log]
            if (rlog_compact["num_text_lines"][rlog_compact["inds"][ind_log]] == max_lines):
                rlog_compact["text"][rlog_compact["inds"][ind_log]] += "...<br>"

    return rlog_compact
    
def getLogInfoForPlotting(log, log_fn, param):
    geodms_log = readLog(log_fn)
    rlog_compact = getCompactClosestLogForRLog(log, geodms_log, param)
    return rlog_compact

def _empty_plot_series():
    """The shape getCompactClosestLogForRLog returns, with no points in it.

    Fallback for a series that could not be derived (see the post-processing
    guard in RunExperiments): the report code can still subscript ["x"]/["y"]/
    ["text"] and simply draws nothing for that experiment."""
    return {"inds":{}, "x":[], "y":[], "text":[], "num_text_lines":[], "IsEnded":{}}

def getSvnVersion(exp):
    if exp.svn[0]:
        svn_id = subprocess.run("svn info --show-item last-changed-revision", cwd=exp.svn[0], capture_output=True).stdout.decode("utf-8")
        svn_id = svn_id.replace("\n", "")
        svn_id = svn_id.replace("\r", "")
    else:
        svn_id = "<non versioned>"
    return svn_id

def getExperimentFileName(experiment:Experiment):
    #experiment_hash = int(hashlib.sha256((experiment.name + experiment.command).encode('utf-8')).hexdigest(), 16) % 10**15
    
    fldrname = f"{experiment.experiment_folder}/bin"
    if not os.path.exists(fldrname):
        os.makedirs(fldrname)
    filename  = f"{experiment.name}.bin"
    return (fldrname, filename)

def storeExperimentToPickleFile(experiment):
    fldrname, filename = getExperimentFileName(experiment)
    exp_fn = f"{fldrname}/{filename}"
    with open(exp_fn, "wb") as f:
        pickle.dump(experiment, f)
    return
    
def loadExperimentFromPickleFile(experiment, exp_fn=None):
    if not exp_fn:
        fldrname, filename = getExperimentFileName(experiment)
        exp_fn = fldrname + filename

    # Legacy .bin files were pickled under module name "Profiler" (capital P);
    # the current module loads under "profiler". Alias so unpickling resolves.
    sys.modules.setdefault('Profiler', sys.modules[__name__])
    with open(exp_fn, "rb") as f:
        experiment = pickle.load(f)
    return experiment

def get_filepairs(benchmark_files:list, generated_files:list) -> list:
    file_pairs = []

    # single file case
    if len(benchmark_files) == 1 and len(generated_files) == 1:
        return [(benchmark_files[0], generated_files[0])]

    # multi file case: pair each benchmark file with the generated file of the same
    # name, or with None when there is none -- compare_files reads a None partner as
    # "missing generated file" and fails the comparison.
    #
    # This used to append the (benchmark_file, None) pair from inside the scan, on the
    # last generated file, WITHOUT checking whether a match had been found. Every
    # benchmark file therefore got a None partner as well as its match, so a multi-file
    # comparison could never pass -- while a comparison whose generated side did not
    # exist at all produced no pairs and passed on the empty list. t050 was the only
    # multi-file comparison and was green only because its generated path was wrong;
    # the single-file case above is positional and was never affected, which is why
    # t060 and t1742 kept working. See GeoDMS-Test #37.
    for benchmark_file in benchmark_files:
        benchmark_filename = os.path.basename(benchmark_file)
        match = next((generated_file for generated_file in generated_files
                      if os.path.basename(generated_file) == benchmark_filename), None)
        file_pairs.append((benchmark_file, match))
    return file_pairs

def _normalised_bytes(path:str) -> bytes:
    """Read file as bytes with CRLF/CR collapsed to LF so cross-platform
    line-ending differences (e.g. Windows-captured norm vs Linux-generated
    @file output) don't cause spurious file-comparison failures."""
    with open(path, "rb") as f:
        data = f.read()
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")

# Files we compare table-by-table instead of byte-for-byte. GeoPackage and
# SQLite store user data deterministically but also carry SQLite-managed
# internal book-keeping (rtree_*_node / _parent / _rowid index packing,
# sqlite_sequence) whose physical layout is non-deterministic across runs
# of the same producer. Byte-comparing them therefore reports spurious
# diffs even when every user-visible row is identical.
_SQLITE_SUFFIXES = (".gpkg", ".sqlite", ".sqlite3", ".db")

def _is_sqlite_path(path:str) -> bool:
    return path.lower().endswith(_SQLITE_SUFFIXES)

# A .dbf records the day it was written in its own header: byte 0 is the version,
# bytes 1..3 the year counted from 1900, the month and the day of the last update.
# Every writer stamps them, so the same table written on two days differs in exactly
# those three bytes and a byte comparison then fails on the calendar rather than on
# the data. t050 writes the .dbf of a shapefile and compares it against the one it
# read, so it was red on every day but the one its benchmark was written. Blanking
# the three bytes on both sides leaves the rest of the header and every record
# compared as strictly as before. Found while working on ObjectVision/GeoDMS#587.
def _is_dbf_path(path:str) -> bool:
    return path.lower().endswith(".dbf")

def _dbf_bytes_without_date(path:str) -> bytes:
    """The file's bytes with the dBase last-update date blanked. Read raw: a .dbf is
    binary, and the CRLF collapsing that _normalised_bytes does for text would shift
    every offset behind a 0x0D 0x0A that happens to fall inside a record."""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 32:  # shorter than a dBase header: nothing to blank
        return data
    return data[:1] + bytes(3) + data[4:]

# Per-table columns to ignore during the content hash. These hold values
# that vary between runs of the same producer even though the user data
# is identical — write-timestamps, generation IDs etc. Match table-name
# case-insensitively, column-name case-insensitively.
_SQLITE_SKIP_COLS = {
    "gpkg_contents":           {"last_change"},        # GeoPackage write timestamp
    "gpkg_metadata":           {"timestamp"},          # GeoPackage metadata timestamp
    "gpkg_metadata_reference": {"timestamp"},
}

def _hash_sqlite_table(con, table:str) -> str:
    """Hash all rows of `table` from `con`, ordered by the first column.
    BLOB columns are hex-encoded so the hash captures content, not the
    Python sqlite3 driver's memoryview-vs-bytes representation. Columns
    listed in _SQLITE_SKIP_COLS for this table are excluded so timestamp-
    like fields don't trip the comparison."""
    import hashlib
    cols_info = list(con.execute(f'PRAGMA table_info("{table}")'))
    if not cols_info:
        return ""
    skip = {c.lower() for c in _SQLITE_SKIP_COLS.get(table.lower(), set())}
    select_exprs = []
    for cid, name, ctype, notnull, dflt, pk in cols_info:
        if name.lower() in skip:
            continue
        if ctype and ctype.upper() == "BLOB":
            select_exprs.append(f'hex("{name}")')
        else:
            select_exprs.append(f'"{name}"')
    if not select_exprs:
        return ""
    sql = f'SELECT {", ".join(select_exprs)} FROM "{table}" ORDER BY 1'
    h = hashlib.sha256()
    for row in con.execute(sql):
        h.update(repr(row).encode())
    return h.hexdigest()

def _sqlite_content_equivalent(path_a:str, path_b:str) -> bool:
    """True if both .gpkg/.sqlite files have identical user-data tables.
    Skips internal SQLite/GeoPackage tables whose physical layout is not
    a function of the user data (rtree_* index packing, sqlite_sequence).
    """
    import sqlite3
    keep_q = ("SELECT name FROM sqlite_master "
              "WHERE type='table' "
              "AND name NOT LIKE 'rtree_%' "
              "AND name NOT LIKE 'sqlite_%' "
              "ORDER BY name")
    con_a = sqlite3.connect(path_a)
    con_b = sqlite3.connect(path_b)
    try:
        tables_a = [r[0] for r in con_a.execute(keep_q)]
        tables_b = [r[0] for r in con_b.execute(keep_q)]
        if tables_a != tables_b:
            return False
        for t in tables_a:
            if _hash_sqlite_table(con_a, t) != _hash_sqlite_table(con_b, t):
                return False
        return True
    finally:
        con_a.close()
        con_b.close()

_NUM_RE = re.compile(r"[-+]?\d[\d,]*\.?\d*(?:[eE][-+]?\d+)?")

def _parse_num(tok:str) -> float:
    """Locale-robust number parse for comparison. Dot present -> dot is the
    decimal separator and commas are thousand separators; otherwise a comma is
    the decimal separator (Dutch output). Applied identically to both files, so
    the relative comparison stays valid even where the absolute reading is
    ambiguous."""
    tok = tok.strip()
    if "." in tok:
        return float(tok.replace(",", ""))
    if "," in tok:
        return float(tok.replace(",", "."))
    return float(tok)

def _numeric_tolerant_equivalent(benchmark:str, generated:str, rel_tol:float=0.0) -> bool:
    """True if two TEXT files differ only in numeric values within rel_tol
    (relative). rel_tol defaults to 0.0 = EXACT: any numeric difference fails (no
    tolerance anywhere, per project rule -- every drift must stay visible). The
    non-numeric skeleton must be identical and the number count must match.
    Returns False for non-decodable (binary) files, leaving the byte comparison
    as the verdict."""
    try:
        a = _normalised_bytes(benchmark).decode("utf-8")
        b = _normalised_bytes(generated).decode("utf-8")
    except (UnicodeDecodeError, OSError):
        return False
    if _NUM_RE.split(a) != _NUM_RE.split(b):   # non-numeric skeleton must match
        return False
    a_nums, b_nums = _NUM_RE.findall(a), _NUM_RE.findall(b)
    if len(a_nums) != len(b_nums):
        return False
    for na, nb in zip(a_nums, b_nums):
        if na == nb:
            continue
        try:
            fa, fb = _parse_num(na), _parse_num(nb)
        except ValueError:
            return False
        denom = max(abs(fa), abs(fb))
        if denom != 0 and abs(fa - fb) / denom > rel_tol:
            return False
    return True

def _files_equivalent(benchmark:str, generated:str) -> bool:
    """Dispatch: SQLite-family files go through content compare so non-
    deterministic index packing doesn't fail the test; a .dbf is byte-compared with
    its header date blanked, since every writer stamps the day into it; everything
    else is byte-compared with CRLF/CR normalisation, with a numeric-tolerant
    fallback for text files (float noise in @statistics output etc.)."""
    if _is_sqlite_path(benchmark) and _is_sqlite_path(generated):
        return _sqlite_content_equivalent(benchmark, generated)
    if _is_dbf_path(benchmark) and _is_dbf_path(generated):
        return _dbf_bytes_without_date(benchmark) == _dbf_bytes_without_date(generated)
    if _normalised_bytes(benchmark) == _normalised_bytes(generated):
        return True
    return _numeric_tolerant_equivalent(benchmark, generated)

def compare_files(file_comparison:tuple):
    benchmark_files = glob.glob(file_comparison[0])
    generated_files = glob.glob(file_comparison[1])
    # No reference file at all is a FAILED comparison, not a vacuous pass: with an empty
    # benchmark list there are no pairs to disagree, and a test whose reference was never
    # recorded (or whose glob no longer matches) read as green.
    if not benchmark_files:
        print(f"compare_files: no reference file matches {file_comparison[0]} -- comparison failed")
        return False
    filepairs = get_filepairs(benchmark_files, generated_files)

    for benchmark_file, generated_file in filepairs:
        if not generated_file:
            return False
        if not _files_equivalent(benchmark_file, generated_file):
            return False
    return True

def RunExperiments(experiments:list[Experiment]):
    for exp_index, exp in enumerate(experiments):
        print(f"Running experiment: {experiments[exp_index].__dict__}\n")
        bin_exp_fn = exp.binary_experiment_file
        if bin_exp_fn:
            if not os.path.exists(bin_exp_fn): # check if experiment exists
                print(f"Experiment file: {bin_exp_fn} does not exist, skipping experiment.")
                experiments[exp_index] = None
                continue
            experiments[exp_index] = loadExperimentFromPickleFile(None, exp_fn=bin_exp_fn)
            print(experiments[exp_index])
            continue
        
        fldrname, filename = getExperimentFileName(exp)
        exp_fn = f"{fldrname}/{filename}"

        print(f"experiment file: {exp_fn}")
        
        if os.path.exists(exp_fn): # Experiment is calculated before, do not recalculate
            print(f"already exists; results are reused and not recalculated!\n")
            experiments[exp_index] = loadExperimentFromPickleFile(None, exp_fn)
            continue

        # Remove named experiment figure filename, as experiment is being recalculated the previous figure is invalid
        named_experiment_figure = None
        try:
            named_experiment_figure = f"{fldrname}/{filename.split("__")[1][0:-4]}.html"
        except:
            pass
        if named_experiment_figure and os.path.isfile(named_experiment_figure):
            os.remove(named_experiment_figure)

        # Sample performance
        geodms_logfile = exp.geodms_logfile
        # A step that is no GeoDmsRun (a script such as UpdateAll.cmd of the network model, or a Python step) has no /L log.
        if geodms_logfile and os.path.exists(geodms_logfile): # always start with empty log
            os.remove(geodms_logfile)

        # Per-step pre-clean: remove the stale output THIS step regenerates, before it
        # runs, so a later step never reads leftovers from a previous/partial run (e.g.
        # the indicator step reading .tif's an aborted allocation left behind). Only
        # reached when the experiment actually runs (past the reuse-skip above), so a
        # cached/reused result is never wiped.
        for _p in getattr(exp, "pre_clean", None) or []:
            if os.path.isdir(_p):
                shutil.rmtree(_p, ignore_errors=True)
                print(f"pre-clean: removed dir {_p}")
            elif os.path.isfile(_p):
                try:
                    os.remove(_p)
                    print(f"pre-clean: removed file {_p}")
                except OSError as e:
                    print(f"pre-clean: could not remove {_p}: {e}")

        exp_timeout = timeout_for_experiment(exp)
        exp.result["log"], start_time, status_code, profiler_status, profiler_status_detail = getPerformance(exp, timeout=exp_timeout)
        exp.result["status_code"] = status_code
        exp.result["profiler_status"] = profiler_status
        exp.result["profiler_status_detail"] = profiler_status_detail

        # Reset WSL after every .l (WSL) test that actually ran. A killed or
        # degraded test otherwise leaves the VM in a state where the next test's
        # sampler gets no rows (the cascade we saw after a t641_1 timeout); a
        # fresh VM per test also avoids cumulative memory/swap degradation on
        # long unattended runs. Cheap (~10s boot) relative to test durations.
        is_wsl = bool(exp.command) and exp.command.lstrip().lower().startswith("wsl")
        if is_wsl:
            print(f"Linux-flavor test '{exp.name}' finished ({profiler_status}); "
                  f"'wsl --shutdown' to give the next test a clean WSL VM.")
            try:
                subprocess.run(["wsl", "--shutdown"], timeout=180)
                time.sleep(3)
            except Exception as e:
                print(f"wsl --shutdown failed: {e}")

        # if file comparison check, change status in case of failure
        if exp.result["status_code"]==0 and exp.file_comparison and not compare_files(exp.file_comparison):
            exp.result["status_code"] = 99

        # Indicators
        exp.result["indicators"] = None
        if exp.indicator_results_file and os.path.isfile(exp.indicator_results_file):
            with open(exp.indicator_results_file) as f:
                exp.result["indicators"] = f.read()

        # --- post-processing ------------------------------------------------------
        # Everything below only DERIVES report material from a test that has ALREADY
        # run: it reads the log the test wrote, and pickles the result. A raise here
        # therefore throws away work that succeeded -- and, because the .bin is
        # written last, throws away every hour of it. That is not hypothetical: on
        # 2026-08-17 a bad PYTHONIOENCODING handler made readLogAllocator's echo
        # raise, killing the 20.15.1.l run after 17 green tests and 2.5 hours with
        # t641_1 (70 min) freshly finished and nothing wrong in GeoDMS.
        # So each step is isolated: it reports its failure, records it on the
        # experiment, and the suite carries on.
        post_errors = []

        def _post_step(what, fn, fallback=None):
            try:
                return fn()
            except Exception as e:
                post_errors.append(f"{what}: {e!r}")
                print(f"[postprocess] {exp.name}: {what} failed: {e!r}; "
                      f"continuing with the rest of the suite")
                traceback.print_exc()
                return fallback

        #  "read_bytes" / "write_bytes" stay out (per-sample deltas, not plotted).
        plot_series = ("cpu_percent", "cpu_curr_time", "memory_percent", "num_threads",
                       "rss", "vms", "total_read_bytes", "total_write_bytes")
        if geodms_logfile and os.path.exists(geodms_logfile):
            # All series in ONE step: they parse the same log, so they fail together --
            # and a partial set would feed the report's shared ColumnDataSource columns
            # of unequal length.
            exp.result.update(_post_step(
                "plot series",
                lambda: {k: getLogInfoForPlotting(exp.result["log"], geodms_logfile, k)
                         for k in plot_series},
                fallback={k: _empty_plot_series() for k in plot_series}))

        # Get allocator state from log
        exp.result["log_alloc"] = _post_step(
            "allocator trace", lambda: readLogAllocator(geodms_logfile, start_time))

        if post_errors:
            # Keep the defect ON the result: the report then shows a test that ran,
            # with a named gap, instead of a silently empty graph.
            exp.result["postprocess_errors"] = post_errors

        if exp.store_results:
            # Store even after a post-processing failure. The .bin is what lets a
            # resumed run SKIP this (often hour-long) test; without it the resume
            # re-runs it straight back into the same deterministic defect.
            _post_step("store result", lambda: storeExperimentToPickleFile(exp))

    print(f"Experiments profiling completed\n")
    return experiments

def vgroupToLabel(vgroup):
    if vgroup[0] == "cpu_percent":
        label = "cpu (%)"
    elif vgroup[0] == "cpu_curr_time":
        label = "cpu time (s)"
    elif vgroup[0] == "memory_percent":
        label = "memory (%)"
    elif vgroup[0] == "num_threads":
        label = "threads (#)"
    elif vgroup[0] == "read_bytes":
        label = "read bytes (mb/s)"
    elif vgroup[0] == "write_bytes":
        label = "written bytes (mb/s)"
    elif vgroup[0] == "total_read_bytes":
        label = "total read bytes (GB)"
    elif vgroup[0] == "total_write_bytes":
        label = "total written bytes (GB)"    
    elif type(vgroup[0]) is tuple or vgroup[0]=="vms":
        label = "Committed and freelist allocated memory (^) (GB)"

    return label

# Per-graph titles (issue #13/#4): technically correct but readable for users
# who don't know the metric from the axis alone. Each title also states the
# time dimension (the x-axis is elapsed wall-clock runtime in seconds), which
# is otherwise only clear after inspecting the chart. The y-axis keeps the
# short unit label (vgroupToLabel).
_VGROUP_TITLES = {
    "cpu_percent":       "CPU load (%) over runtime: share of total processor capacity this process used, sampled across elapsed wall-clock seconds",
    "cpu_curr_time":     "Cumulative CPU time (s) over runtime: processor-seconds consumed so far (summed over all threads), against elapsed wall-clock seconds",
    "memory_percent":    "Memory footprint (%) over runtime: share of system RAM held by this process, sampled across elapsed wall-clock seconds",
    "num_threads":       "Active threads (#) over runtime: worker threads running concurrently, sampled across elapsed wall-clock seconds",
    "total_read_bytes":  "Disk read (GB) over runtime: cumulative data read from disk, against elapsed wall-clock seconds",
    "total_write_bytes": "Disk written (GB) over runtime: cumulative data written to disk, against elapsed wall-clock seconds",
}

def vgroupToTitle(vgroup):
    key = vgroup[0]
    if isinstance(key, tuple) or key == "vms":
        return ("Memory use (GB) over runtime: committed virtual memory (line) and "
                "allocator reservations (triangles), against elapsed wall-clock seconds")
    return _VGROUP_TITLES.get(key, vgroupToLabel(vgroup))


def ExpHasLogAvailable(exp, key):
    if key in exp.result and len(exp.result[key]):
        return True
    return False

# --- Log-message categorisation for the hover-tooltip filter (issue #13) -----
# Categories mirror the GeoDMS GUI eventlog buckets. When GeoDMS is built to
# write its severity + MsgCategory into the /L log (a "[<sev>][<category>]"
# prefix right after the thread marker, see DebugStream.cpp), we use those
# authoritatively; otherwise we fall back to text heuristics so historical
# .bin results still filter.
#
# One bucket per message: progress is split into minor/major by trace severity;
# storage / background-layer / memory / commands / other come from MsgCategory;
# warnings and errors come from severity (case-mixup warnings have their own
# severity in GeoDMS, ST_CaseMixup).
LOG_CATEGORIES = ["minor", "major", "read", "write", "connection", "request",
                  "commands", "memory", "other",
                  "case mix-up warnings", "other warnings", "error"]
# The deprecation noise lives in the two warning buckets (case-mixup =
# ST_CaseMixup, "depreciated operator used" = ST_Warning), so both are hidden
# by default; everything informative stays visible.
LOG_CATEGORIES_HIDDEN_BY_DEFAULT = {"case mix-up warnings", "other warnings"}
_DEFAULT_ACTIVE = {c for c in LOG_CATEGORIES if c not in LOG_CATEGORIES_HIDDEN_BY_DEFAULT}
_DEFAULT_ACTIVE_IDX = [i for i, c in enumerate(LOG_CATEGORIES) if c in _DEFAULT_ACTIVE]
_CATEGORY_INDEX = {c: i for i, c in enumerate(LOG_CATEGORIES)}

# Optional GeoDMS tags emitted right after the "[<thread>]" marker: a severity
# char in . ! C W E F D N and/or a bracketed MsgCategory name.
_THREAD_CAPTURE_RE = re.compile(r"^\s*(\[\d+\])\s*")
_SEVCAT_RE = re.compile(
    r"^(?:\[([.!CWEFDN])\])?\s*"
    r"(?:\[(progress|storage read|storage write|background layer connection|"
    r"background layer request|other|memory|commands)\])?\s*")

_SEV_WARN_ERR = {"C": "case mix-up warnings", "W": "other warnings",
                 "E": "error", "F": "error", "D": "error"}
_CAT_BUCKET = {"storage read": "read", "storage write": "write",
               "background layer connection": "connection",
               "background layer request": "request",
               "memory": "memory", "commands": "commands", "other": "other"}

def _bucket_from_tags(sev, cat):
    if sev in _SEV_WARN_ERR:
        return _SEV_WARN_ERR[sev]
    if cat in (None, "progress"):
        return "major" if sev == "!" else "minor"
    return _CAT_BUCKET.get(cat, "other")

def _bucket_from_text(msg):
    """Best-effort bucket for logs without GeoDMS tags (historical .bin)."""
    low = msg.lower()
    if "mix-up of cases" in low:
        return "case mix-up warnings"
    if ("depreciated" in low or "deprecated" in low or "obsolete" in low
            or low.startswith("use ")):
        return "other warnings"
    if ("error" in low or "failure" in low or "cannot open" in low
            or "no such file" in low):
        return "error"
    if ("reserved in blocks" in low or "emptyworkingset" in low
            or "empty working set" in low or "pagefileusage" in low):
        return "memory"
    if msg.startswith("@@@@@") or low.startswith("load ") or msg.startswith("Item "):
        return "commands"
    return "minor"  # progress traces: operations, reads, network markers, etc.

def classify_and_clean(line):
    """Return (gui_bucket, display_line) for one GeoDMS log line. Uses the
    GeoDMS [severity][category] tags when present (authoritative), else text
    heuristics. The display line keeps the [thread] marker + message but drops
    the severity/category tags so the tooltip stays readable."""
    thread = ""
    rest = line
    mt = _THREAD_CAPTURE_RE.match(rest)
    if mt:
        thread = mt.group(1)
        rest = rest[mt.end():]
    msc = _SEVCAT_RE.match(rest)
    sev = msc.group(1) if msc else None
    cat = msc.group(2) if msc else None
    if sev or cat:
        rest = rest[msc.end():]
        bucket = _bucket_from_tags(sev, cat)
    else:
        bucket = _bucket_from_text(rest.strip())
    display = f"{thread}{rest}" if thread else rest
    return bucket, display

def split_log_text_to_cat_lines(text:str):
    """Split a concatenated tooltip text ("line1<br>line2<br>...") into a list
    of [bucket, display_line] pairs (display without its trailing <br> and line
    end, and without the severity/category tags)."""
    if not text:
        return []
    out = []
    for p in text.split("<br>"):
        if not p.strip():
            continue
        bucket, display = classify_and_clean(p)
        out.append([bucket, display.rstrip()])
    return out

# Graph order (issue #13/#5): most decision-relevant first. Memory is the
# prime regression risk (leaks / OOM), then CPU load (utilisation), then total
# CPU cost, thread parallelism, and finally disk I/O.
_DEFAULT_VGROUPS = [
    ("vms", False),
    ("cpu_percent", (0, 100)),
    ("cpu_curr_time", False),
    ("num_threads", False),
    ("total_read_bytes", False),
    ("total_write_bytes", False),
]

def VisualizeExperiments(experiments, show_figure:bool=True, vgroups=_DEFAULT_VGROUPS) -> str:
    print("Rendering experiments.\n")
    # The tooltip shows only the GeoDMS log message(s) at that point -- the x/y
    # coordinates carry no information for the reader (issue #13). The tooltip is
    # attached to the scatter log-points only; the continuous lines get no hover
    # at all (so they never show Bokeh's "???" missing-field marker either).
    # Bokeh HTML-escapes a field value in a tooltip, so the log lines are joined
    # with newlines, which `white-space: pre-line` breaks.
    log_tool_tips = """
    <div style="max-width: 900px; white-space: normal;">
        <span style="font-size: 12px; white-space: pre-line;">@cat_lines{custom}</span>
    </div>
    """
    alloc_tool_tips = """
    <div style="max-width: 900px; white-space: normal;">
        <span style="font-size: 12px;">@text</span>
    </div>
    """

    figs = []
    renderers = []
    # Renderers grouped per experiment so the legend can toggle one experiment
    # at a time. Grouping by color (the old behaviour) made experiments that
    # share a color -- colors wrap every 9 via i % 9 -- toggle together, e.g.
    # the crash graph of 18.1.3 reappearing when 19.4.0 is shown (issue #17).
    exp_renderers = [[] for _ in experiments]
    colors = []
    labels = []
    for i, exp in enumerate(experiments):
        color_index = i % 9
        colors.append(Category10[10][color_index])
        fldrname, filename = getExperimentFileName(exp)
        labels.append(filename[:-4])

    def add_renderer(idx, r):
        renderers.append(r)
        exp_renderers[idx].append(r)
        return r

    # create ColumnDataSource(s)
    exps_ds = []
    log_sources = []   # shared CDS per experiment, fed to the #13 filter callback
    for i, exp in enumerate(experiments):
        exp_ds_graphs = {}
        exp_ds_logs = {}
        exp_ds_alloc = {"time":[], "allocated":[], "text":[]}
        exp_ds_graphs["time"] = exp.result["log"]["dtime"]
        for ii, vgroup in enumerate(vgroups):
            if type(vgroup[0]) is tuple:
                if not "time" in exp_ds_logs and ExpHasLogAvailable(exp, vgroup[0][0]):
                    exp_ds_logs["time"]     = exp.result[vgroup[0][0]]["x"]
                    exp_ds_logs["text"]     = exp.result[vgroup[0][0]]["text"]
                if ExpHasLogAvailable(exp, vgroup[0][0]):
                    exp_ds_logs[vgroup[0][0]]   = exp.result[vgroup[0][0]]["y"]
                    exp_ds_logs[vgroup[0][1]]   = exp.result[vgroup[0][1]]["y"]
                exp_ds_graphs[vgroup[0][0]] = exp.result["log"][vgroup[0][0]]
                exp_ds_graphs[vgroup[0][1]] = exp.result["log"][vgroup[0][1]]
            else:
                if not "time" in exp_ds_logs and ExpHasLogAvailable(exp, vgroup[0]):
                    exp_ds_logs["time"] = exp.result[vgroup[0]]["x"]
                    exp_ds_logs["text"] = exp.result[vgroup[0]]["text"]
                if ExpHasLogAvailable(exp, vgroup[0]):
                    exp_ds_logs[vgroup[0]]  = exp.result[vgroup[0]]["y"]
                exp_ds_graphs[vgroup[0]] = exp.result["log"][vgroup[0]]
            if vgroup[0]=="vms": # allocator log only added to committed memory figure
                if exp.result["log_alloc"]:
                    exp_ds_alloc["time"] = exp.result["log_alloc"]["dtime"] 
                    exp_ds_alloc["allocated"] = exp.result["log_alloc"]["allocated"]
                    for i in range(len(exp.result["log_alloc"]["dtime"])):
                        exp_ds_alloc["text"].append(f"A: {exp.result['log_alloc']['allocated'][i]}, R: {exp.result['log_alloc']['reserved'][i]}, F: {exp.result['log_alloc']['freed'][i]}, U: {exp.result['log_alloc']['uncommitted'][i]}")

        # Tag each tooltip log line with the index of its category in
        # LOG_CATEGORIES, so the hover formatter can keep the ticked ones
        # (issue #13). The log text is stored once, as these pairs: a rendered
        # `text` column next to them stored it twice. Categories are derived
        # from the text, so historical .bin results -- pickled before this
        # feature -- filter too.
        if "text" in exp_ds_logs:
            exp_ds_logs["cat_lines"] = [[[_CATEGORY_INDEX[cat], line] for cat, line in split_log_text_to_cat_lines(text)]
                                        for text in exp_ds_logs.pop("text")]
            log_cds = ColumnDataSource(exp_ds_logs)
            log_sources.append(log_cds)
        else:
            log_cds = exp_ds_logs
        # One ColumnDataSource per series, shared by every figure: a plain dict
        # passed as `source` is copied into a source of its own per glyph, which
        # put each experiment's samples in the page once per figure.
        exps_ds.append([ColumnDataSource(exp_ds_graphs), log_cds, ColumnDataSource(exp_ds_alloc)])

    # Issue #13: log-category filter for the hover tooltips. The formatter reads
    # the ticked categories each time it builds a tooltip, so the static HTML
    # needs no server and a toggle no callback.
    if log_sources:
        checkbox = CheckboxGroup(labels=LOG_CATEGORIES, active=list(_DEFAULT_ACTIVE_IDX))
        log_lines_formatter = CustomJSHover(args=dict(checkbox=checkbox, max_lines=50), code="""
            const active = new Set(checkbox.active);
            const out = [];
            for (const [cat, line] of value) {
                if (!active.has(cat)) { continue; }
                if (out.length >= max_lines) { out.push('...'); break; }
                out.push(line);
            }
            return out.join('\\n');
        """)
        
    for ii, vgroup in enumerate(vgroups):
        title = vgroupToTitle(vgroup)

        # No figure-level hover: we attach two scoped HoverTools below so that
        # lines (no log text) never trigger the "???" placeholder (issue #13).
        base_tools = "pan,wheel_zoom,box_zoom,reset,save"
        if not vgroup[1]: # no y_range
            p = plotting.figure(width=2000, height=500, tools=base_tools, title=title)
        else:
            p = plotting.figure(width=2000, height=500, y_range=(vgroup[1][0], vgroup[1][1]), tools=base_tools, title=title)

        # Collect per-figure renderers so hover can be scoped: log points get the
        # log-line tooltip, allocator points their @text, continuous lines none.
        log_renderers = []
        alloc_renderers = []
        line_renderers = []

        # Track failed-profiler experiments per figure so we can overlay a
        # placeholder annotation instead of misleading the user with a flat
        # zero line. Status comes from getPerformance / RunExperiments and
        # is sticky in exp.result (issue #1104, also Windows sampler crashes).
        failed_overlay_lines = []
        for i, exp in enumerate(experiments):
            if not exp:
                continue
            color_index = i % 9
            color = Category10[10][color_index]

            fldrname, filename = getExperimentFileName(exp)
            prof_status = exp.result.get("profiler_status", "ok")
            if prof_status != "ok":
                detail = exp.result.get("profiler_status_detail", "") or prof_status
                failed_overlay_lines.append(f"{labels[i]}: {detail}")
                # Skip the line/scatter render -- the only data we'd plot is
                # a flat zero series, which is exactly the visual confusion
                # we're trying to remove.
                continue
            if type(vgroup[0]) is tuple: # do something with this vgroup case
                line_renderers.append(add_renderer(i,p.line('time', vgroup[0][0], color=color, line_dash="4 4", source=exps_ds[i][0])))
                line_renderers.append(add_renderer(i,p.line('time', vgroup[0][1], color=color, source=exps_ds[i][0])))
                if ExpHasLogAvailable(exp, vgroup[0][0]):
                    log_renderers.append(add_renderer(i,p.scatter('time', vgroup[0][1], size=5, color=color, source=exps_ds[i][1])))

                if exps_ds[i][2]: # allocation log was available
                    line_renderers.append(add_renderer(i,p.line('time', "allocated", color=color, line_dash="4 4", source=exps_ds[i][2])))
                    alloc_renderers.append(add_renderer(i,p.scatter('time', 'allocated', marker='triangle', size=7, fill_color=color, line_color=color, source=exps_ds[i][2])))
            else:
                line_renderers.append(add_renderer(i,p.line('time', vgroup[0],            color=color, source=exps_ds[i][0])))
                if ExpHasLogAvailable(exp, vgroup[0]):
                    log_renderers.append(add_renderer(i,p.scatter('time', vgroup[0], size=5, color=color, source=exps_ds[i][1])))
            if vgroup[0]=="vms": # allocator log only added to committed memory figure
                line_renderers.append(add_renderer(i,p.line('time', "allocated", color=color, line_dash="4 4", source=exps_ds[i][2])))
                alloc_renderers.append(add_renderer(i,p.scatter('time', 'allocated', marker='triangle', size=7, fill_color=color, line_color=color, source=exps_ds[i][2])))

        # Hover only on the scatter points; the lines (line_renderers)
        # intentionally get no hover -- coordinates are not informative and a
        # line hover would only show the "???" marker.
        if log_renderers:
            p.add_tools(HoverTool(renderers=log_renderers, tooltips=log_tool_tips, formatters={"@cat_lines": log_lines_formatter}))
        if alloc_renderers:
            p.add_tools(HoverTool(renderers=alloc_renderers, tooltips=alloc_tool_tips))

        p.xaxis.axis_label = 'time (s)'
        #p.xaxis.axis_label_text_font_size = '15px'
        #p.yaxis.axis_label_text_font_size = '15px'
        p.yaxis.axis_label = vgroupToLabel(vgroup)
        p.toolbar.logo = None # remove Bokeh logo

        # Overlay the sampler-failure annotation pinned to the top-left in
        # screen space so it stays visible regardless of pan/zoom. One line
        # per failed experiment (#1104).
        for line_idx, msg in enumerate(failed_overlay_lines):
            p.add_layout(Label(
                x=10, y=10 + 18 * line_idx, x_units="screen", y_units="screen",
                text=msg, text_color="#a00", text_font_size="11px",
                background_fill_color="#fff", background_fill_alpha=0.85,
                border_line_color="#a00", border_line_alpha=0.4,
            ))

        if figs:
            p.x_range = figs[0].x_range # sync xrange between figures

        figs.append(p) # add figure to figs

    legend_items = []
    for i, exp in enumerate(experiments):
        legend_items.append(LegendItem(label=labels[i], renderers=exp_renderers[i]))

    # Transparent "dummy figure" that only hosts the shared Legend so
    # click_policy='hide' toggles a version across every graph (issue #17). The
    # height grows with the number of versions so no entry is clipped; the
    # legend is pinned top-left with zero borders so there is no empty white
    # band beside or below it (issue #13/#3).
    legend_height = 24 * len(legend_items) + 30
    dum_fig = plotting.figure(width=470, height=legend_height, outline_line_alpha=0,
                              tools="", toolbar_location=None,
                              min_border=0, min_border_left=0, min_border_right=0,
                              min_border_top=0, min_border_bottom=0)
    dum_fig.background_fill_alpha = 0
    dum_fig.border_fill_alpha = 0
    dum_fig.outline_line_color = None
    # Bokeh 3.x renders the plot in a shadow root, so a page-level <style> can't
    # reach the canvas. An InlineStyleSheet on the figure is injected *inside*
    # that shadow root, so it can kill the blue focus outline the browser draws
    # around the canvas when a legend entry is clicked (issue #13/#2).
    dum_fig.stylesheets = [InlineStyleSheet(css=(
        ":host, :host:focus, :host:focus-within { outline: none !important; } "
        "canvas:focus, canvas:focus-visible { outline: none !important; }"))]
    for fig_component in [dum_fig.grid[0],dum_fig.ygrid[0],dum_fig.xaxis[0],dum_fig.yaxis[0]]:
        fig_component.visible = False
    dum_fig.renderers += renderers
    dum_fig.x_range.end = 1001
    dum_fig.x_range.start = 1000
    version_legend = Legend(click_policy='hide', border_line_alpha=0, items=legend_items,
                            location="top_left", glyph_height=16, label_height=16,
                            spacing=3, padding=2, margin=0,
                            label_text_font_size='12px')
    dum_fig.add_layout(version_legend)

    output_fn = f"{experiments[0].experiment_folder}/compare.html"
    print(f"Storing experiments interactive figure in {output_fn}")

    # Graphs stacked vertically; the Bokeh tool icons merge to the left of the
    # stack (next to the top graph).
    grid = plotting.gridplot([[fig] for fig in figs], toolbar_location="left")

    # Overall header so a reader immediately knows what they are looking at.
    test_label = labels[0].split("__")[-1] if labels and "__" in labels[0] else (labels[0] if labels else "")
    title_div = Div(width=1100, text=(
        f"<h2 style='margin:2px 0'>GeoDMS regression: {test_label}</h2>"
        "<div style='color:#555;font-size:12px;margin-bottom:6px'>"
        "Resource use over elapsed wall-clock runtime, per GeoDMS version. "
        "Each dot marks a GeoDMS log event; hover a dot to read its message. "
        "Use the legend to show/hide a version, and the checkboxes to filter "
        "log categories shown in the tooltips.</div>"))

    if log_sources:
        filters = column(
            Div(text="<b>Show log categories in tooltips</b><br>(unchecked = hidden):"),
            checkbox,
        )
        # Both boxes get a title + one-line explanation so they line up and it
        # is clear the legend entries are clickable toggles too (issue #13/#3).
        legend_box = column(
            Div(text="<b>Versions</b><br>(click a name to show/hide):"),
            dum_fig,
        )
        # Header row: the version legend on the left, the category filters to
        # its right; the graphs (with their toolbar) sit below.
        header = row(legend_box, filters)
    else:
        header = dum_fig

    layout = column(title_div, header, grid)

    # The legend paints its colour marks with the renderer views of dum_fig.
    # Since the series sources are shared by every figure, its first paint can
    # come before those views have their data, and nothing repaints it after:
    # the version list then shows no marks. Repaint it once the page is ready.
    doc = Document()
    doc.add_root(layout)
    doc.js_on_event("document_ready", CustomJS(args=dict(legend=version_legend), code="legend.change.emit()"))

    plotting.output_file(output_fn)
    plotting.save(layout)
    if show_figure:
        plotting.show(layout)
    return output_fn

def InitExperimentFromCommandLineDefinition(direct_call:str):
    name, experiment_folder, geodms_logfile, command = direct_call.split(";")
    return [Experiment(name=name, command=command, experiment_folder=experiment_folder, environment_variables=None, cwd=None, geodms_logfile=geodms_logfile, binary_experiment_file=None)]

def InitExperimentsFromCsvFile(fn):
    if not os.path.exists(fn):
        raise Exception(f"Experiment file does not exist: {fn}")
    
    experiments = []
    with open(fn) as experiment_csv_file:
        csv_reader = csv.reader(experiment_csv_file, delimiter=";")

        print("Skipping first line in experiment file, assuming it has a header")
        next(csv_reader)
        for row_index, csv_row in enumerate(csv_reader):
            assert len(csv_row)==7, f"Unexpected number of csv fields ({len(csv_row)}) in experiment file row {row_index}, should be semicolon separated with fields: name;command;experiment_folder;environment_variables(optional);cwd(optional);geodms_logfile(optional);binary_experiment_file(optional), skipping"
            # experiment fields
            name,command,experiment_folder,environment_variables,cwd,geodms_logfile,binary_experiment_file = csv_row 
            experiments.append(Experiment(name=name, command=command, experiment_folder=experiment_folder, environment_variables=environment_variables,cwd=cwd,geodms_logfile=geodms_logfile,binary_experiment_file=binary_experiment_file))

    return experiments
    
def pause():
    while (True):
        abort = input("Results differ between experiments, investigation required, abort? Press 'y' [yes] or 'n' [no] followed by <ENTER>")
        if abort == "y":
            return True
        elif abort == "n":
            break
        else:
            print(f"Invalid input: {abort}")
        
    return False
    
def compareStatFiles(name1, statfn_1, name2, statfn_2):
    files_are_different = False
    with open(statfn_1) as f, open(statfn_2) as g:
        flines = f.readlines()
        glines = g.readlines()

        d = difflib.Differ()
        diffs = d.compare(flines, glines)
        for lineNum, line in enumerate(diffs):
            # split off the code
            code = line[:2]
            # if the  line is in both files or just b, increment the line number.
            if code in ("  ", "+ "):
                lineNum += 1
            # if this line is only in b, print the line number and the text on the line
            if code == "+ " or code == "- ":
                files_are_different = True
                print(f"{code} {line[2:].strip()}")
        
        if files_are_different:
            print(f"\nFound differences in statistics of experiments: {name1} and {name2}")
        
        return files_are_different

def compareExperimentStatisticsFiles(experiments):
    evaluated_combinations = {}
    results = []
    for i,exp1 in enumerate(experiments):
        if not exp1.cfg and not exp1.item: # batch processed experiment
            continue
        fldrname, filename = getExperimentFileName(exp1)
        name1 = filename[:-4]
        statfn_1 = stat_fn = f"{exp1.storage_fldr}stat{i}.txt"
        for j,exp2 in enumerate(experiments):
            if i == j: # same experiment, same statistics file
                continue
            if (i,j) in evaluated_combinations or (j,i) in evaluated_combinations: # dont evaluate similar combinations
                continue

            fldrname, filename = getExperimentFileName(exp2)
            name2 = filename[:-4]
            statfn_2 = f"{exp2.storage_fldr}stat{j}.txt"
            results.append(compareStatFiles(name1, statfn_1, name2, statfn_2))
            
            evaluated_combinations[(i,j)] = True
            evaluated_combinations[(j,i)] = True
            
    result = False    
    if any(results):    
        result = pause()
    
    return result

def testReadLog():
    log_fn = "D:\\GeoDMS_experiments\\log3.txt"
    log = readLog(log_fn)
    print(log)
    return

def testReadAllocatorInfoLog():
    alloc_info = {"time":[], "reserved":[], "allocated":[], "freed":[], "uncommitted":[]}
    log_fn = "log_with_alloc_info.txt"
    alloc_log = readLog(log_fn, filter="Reserved in Blocks")

    for ind in range(len(alloc_log["time"])):
        print(alloc_log["time"][ind], alloc_log["text"][ind])

        integers_in_entry = re.findall(r"\d+", alloc_log["text"][ind])[1:]
        assert(len(integers_in_entry)==4)
        
        alloc_info["time"].append(alloc_log["time"][ind])
        alloc_info["reserved"].append(int(integers_in_entry[0]))
        alloc_info["allocated"].append(int(integers_in_entry[1]))
        alloc_info["freed"].append(int(integers_in_entry[2]))
        alloc_info["uncommitted"].append(int(integers_in_entry[3]))

    return alloc_log

def Run(experiment_filename):
    # init experiments from either direct_call or csv experiment file definition
    experiments = InitExperimentsFromCsvFile(experiment_filename)

    if not experiments:
        print(f"No valid experiments found in experiment file: {experiment_filename}")
        return
        
    # run 
    experiments = RunExperiments(experiments)
    
    # visualize    
    #vgroups = [("cpu_percent", (0,100)), ("cpu_curr_time", False), ("vms", False), ("num_threads", False), ("total_read_bytes", False), ("total_write_bytes", False)]
    visualized_experiments_filename = VisualizeExperiments(experiments)

    return

def UpdateExperiments(experiments:list[Experiment], new_experiment:Experiment) -> list[Experiment]:
    for experiment in experiments:
        if experiment == new_experiment: # new_experiment is duplicate
            return experiments
    return experiments.append(new_experiment)

def WriteExperimentsToExperimentFile(experiment_filename:str, experiments:list[Experiment]):
    pass

def WriteExperimentsToExperimentFile(experiment_filename:str, experiments:list[Experiment]):
    with open(experiment_filename, "w") as f:
        f.write("name;command;experiment_folder;environment_variables;cwd;geodms_logfile;binary_experiment_file\n") # header
        for experiment in experiments:
            f.write(f"{repr(experiment)}\n")
    return


def AppendExperimentToExperimentFile(experiment_filename:str, experiment_definition:str):
    new_experiment = InitExperimentFromCommandLineDefinition(experiment_definition)

    # make sure experiment_filename exists
    os.makedirs(os.path.dirname(experiment_filename), exist_ok=True)
    if not os.path.isfile(experiment_filename):
        with open(experiment_filename, "w") as f:
            f.write("")

    experiments = InitExperimentsFromCsvFile(experiment_filename)
    experiments = UpdateExperiments(experiment_filename, experiments, new_experiment)
    WriteExperimentsToExperimentFile(experiment_filename, experiments)

def ExportExperimentSummariesToFile(experiment_filename:str):
    # retrieve summary
    experiments = InitExperimentsFromCsvFile(experiment_filename)
    experiment_summaries = []
    for exp_index, experiment in enumerate(experiments):
        fldrname, filename = getExperimentFileName(experiment)
        exp_fn = f"{fldrname}/{filename}"
        print(f"Summarizing experiment file: {exp_fn}")
        experiment = loadExperimentFromPickleFile(None, exp_fn)
        experiment_summaries.append(experiment.summary())

    # write to file
    summary_file = f"{experiment_filename[:-4]}.summary"
    with open(summary_file, "w") as f:
        f.write("name;status;start_time;duration;highest_commit\n")
        for summary in experiment_summaries:
            f.write(f"{summary}\n")
    
    return

def RunFromCmdLine():
    # arguments
    parser = argparse.ArgumentParser()
    parser.add_argument("-f", help="filename that describes experiments, syntax: -f path/to/file.csv")
    parser.add_argument("-a", help="append an cmdline defined experiment to the experiment filename, syntax: -a name;experiment_folder;geodms_logfile;command")
    parser.add_argument("-s", help="exports a summary of all experiments in the experiment file, syntax: -s name;status;starttime;duration;highestcommit;")
    
    print(sys.argv[1:])
    args = parser.parse_args()
    experiment_filename = args.f

    if args.a:
        experiment_definition = args.a
        print(f"Appending experiment definition {args.a}")
        AppendExperimentToExperimentFile(experiment_definition)
        return

    if args.s:
        ExportExperimentSummariesToFile(experiment_filename)
        return


    Run(experiment_filename=experiment_filename)
    return

def RunTestConfig(experiment_filename):
    Run(experiment_filename=experiment_filename)
    return

def main():
    RunFromCmdLine()
    return
    
if __name__=="__main__":
    main() # python Profiler.py -direct_call test_profile_direct_call;'C:/Program Files/ObjectVision/GeoDms17.4.6/GeoDmsRun.exe' /LE:/experiments/direct_call/log.txt 'c:/users/cicada/prj/edm/cfg/stam.dms' @statistics /Evaluatie/test_tov_vorige_versie/checks/FR/test;E:/experiments/direct_call;E:/experiments/direct_call/log.txt
    #python Profiler.py -direct_call naam_van_run E:/experiments/direct_call E:/experiments/direct_call/log.txt "C:/Program Files/ObjectVision/GeoDms17.4.6/GeoDmsRun.exe" /LE:/experiments/direct_call/log.txt "c:/users/cicada/prj/edm/cfg/stam.dms" @statistics /Evaluatie/test_tov_vorige_versie/checks/FR/test
    #RunTestDirectCall("test_profile_direct_call;'C:/Program Files/ObjectVision/GeoDms17.4.6/GeoDmsRun.exe' /LE:/experiments/direct_call/log.txt 'c:/users/cicada/prj/edm/cfg/stam.dms' @statistics /Evaluatie/test_tov_vorige_versie/checks/FR/test;E:/experiments/direct_call;E:/experiments/direct_call/log.txt") # name, command, experiment_folder, geodms_logfile
    #RunTestConfig("./profile_setups.txt")
    #RunTestConfig("C:/Users/Cicada/prj/GeoDMS-Test/Performance/scripts/profiler_rework.txt")
    #RunTestConfig("./profile_setups_profile_rework.txt")
    #testReadLog()
    #testReadAllocatorInfoLog()

    # -a regel toevoegen experiment file, tenzij deze al bestaat
    # apparte run command
    # run specifiek experiment: naam