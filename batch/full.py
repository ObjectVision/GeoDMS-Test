# Before running tests, read the operational wiki -- it captures the non-obvious
# gotchas (detaching runs, WSL/Linux, references, the report, integrity rules):
#   https://github.com/ObjectVision/GeoDMS-Test/wiki/Running-tests-with-Claude
#   https://github.com/ObjectVision/GeoDMS-Test/wiki/Running-Linux-tests-on-Windows
#   https://github.com/ObjectVision/GeoDMS-Test/wiki/Test-references-and-report-generation
#
# Long runs: do NOT launch this as a child of an interactive terminal or an
# automation/agent session -- such a child gets killed when that session is
# cleaned up (the whole python + wsl-bridge + GeoDmsRun tree dies at once, no
# error, GeoDMS log cut off mid-line; looks like a crash but is not). Use the
# detached launcher instead:  batch\run_detached.ps1 -Version <ver> [-Tests ...]
# It starts the run as a session-independent Windows process (Start-Process),
# logs stdout/stderr to a file, and saves the PID next to the results.
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
import importlib
import importlib.util
#from generic.regression import *
import glob
import shutil
import subprocess

def import_module_from_path(path):
    module_name = os.path.splitext(os.path.basename(path))[0]  # Extract "module" from "module.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None:
        raise ImportError(f"Can't find spec for {module_name} at {path}")
    
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    globals()[module_name] = module  # Inject into global namespace
    spec.loader.exec_module(module)

# Machine-specific paths live in batch/local_settings.json (gitignored).
# A template is committed as batch/local_settings.json.template — copy it
# to local_settings.json once per working copy and adjust drive letters /
# user names. Each key may also be overridden via an environment variable
# of the same name (env wins over file wins over built-in default).
_BUILT_IN_DEFAULTS = {
    "RegressionTestsSourceDataDir": "C:/SourceData/RegressionTests",
    "RegressionTestsAltSourceDataDir": "D:/SourceData",
    "SourceDataDir": "",  # if blank, derived from RegressionTestsSourceDataDir
    "LocalDataDir": "C:/LocalData",
    # Where result folders + the HTML report are stored. Keep this OUT of the
    # per-user working copy so several working copies / users share one result
    # history. If blank, falls back to <TstDir>/Regression/GeoDMSTestResults.
    "ResultsBaseDir": "C:/LocalData/GeoDMS_Test_Results",
    # ProfilerDir is ONLY used for `-version local` builds: its parent is taken
    # as the GeoDMS source-repo root (to read the build version + locate bin/).
    # The report scripts no longer come from here (see report_scripts_dir below).
    # A test machine that only tests installed GeoDms versions can ignore this.
    "ProfilerDir": "C:/dev/GeoDMS/profiler",
    "LocalBuildDir": str(Path(__file__).resolve().parent.parent.parent / "GeoDMS" / "build" / "windows-x64-release" / "bin").replace("\\", "/"),
    "LocalBuilds": {},
    # Limit the HTML/bokeh report columns to full GitHub releases (no
    # pre-releases or drafts) plus the version under test. Set to false to
    # compare against every historical result folder again.
    "ReportOnlyReleases": True,
    # Opt this machine into the FULL linux (.l) suite: run the heavy tests
    # (t641/t2000) and GUI tests that full.py otherwise skips on .l by the
    # host-RAM heuristic. Default False -> keep the filtering (protects
    # low-memory boxes). Only read from local_settings.json / env; per-machine.
    "RunAllLinuxTests": False,
}

def _load_local_settings() -> dict:
    """Resolve machine-specific paths from local_settings.json + env vars + defaults."""
    settings = dict(_BUILT_IN_DEFAULTS)
    settings_path = Path(__file__).resolve().parent / "local_settings.json"
    if settings_path.exists():
        with open(settings_path, "r", encoding="utf-8") as f:
            file_settings = json.load(f)
        for k in _BUILT_IN_DEFAULTS:
            if k in file_settings:
                settings[k] = file_settings[k]
    for k in _BUILT_IN_DEFAULTS:
        if k == "LocalBuilds":
            continue  # dict-valued, not env-overridable
        env_value = os.environ.get(k)
        if env_value:
            settings[k] = env_value
    return settings

def _read_local_geodms_version(repo_root:Path) -> str:
    """Version '<MAJOR>.<MINOR>.<PATCH>' of a local source tree.
    RtcVersionNumbers.h is the tracked source of truth (the C++ code includes it,
    and CMake/GeoDmsVersion.cmd parse it). RtcGeneratedVersion.h is only a
    build-artifact that can be stale (seen: it lagged at 20.8.0 while the tree
    was at 20.13.0, which made a local run overwrite the 20_8_0_m results)."""
    major = minor = patch = "0"
    for name in ("RtcVersionNumbers.h", "RtcGeneratedVersion.h"):
        header = repo_root / "rtc" / "dll" / "src" / name
        if not header.exists():
            continue
        with open(header, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#define DMS_VERSION_MAJOR"):
                    major = line.split()[-1]
                elif line.startswith("#define DMS_VERSION_MINOR"):
                    minor = line.split()[-1]
                elif line.startswith("#define DMS_VERSION_PATCH"):
                    patch = line.split()[-1]
        break
    return f"{major}.{minor}.{patch}"

def _resolve_local_build(version:str, settings:dict):
    """Map -version local[-flavor] to a build descriptor.
    Returns None if `version` is not a local pseudo-version.
    Returned dict: {BinDir, Suffix, RunPrefix, ExeSuffix, Flavor}.
    """
    if version == "local":
        flavor = "cmake-release"
    elif version.startswith("local-"):
        flavor = version[len("local-"):]
    else:
        return None

    repo_root = Path(settings["ProfilerDir"]).parent.as_posix()
    win_repo_tail = repo_root[2:] if len(repo_root) > 2 and repo_root[1] == ":" else repo_root
    built_in = {
        "cmake-release":   {"BinDir": f"{repo_root}/build/windows-x64-release/bin", "Suffix": "c"},
        "cmake-debug":     {"BinDir": f"{repo_root}/build/windows-x64-debug/bin",   "Suffix": "c"},
        "msbuild-release": {"BinDir": f"{repo_root}/bin/Release/x64",               "Suffix": "m"},
        "msbuild-debug":   {"BinDir": f"{repo_root}/bin/Debug/x64",                 "Suffix": "m"},
        "linux-release":   {"BinDir": f"/mnt/c{win_repo_tail}/build/linux-x64-release/bin",
                            "Suffix": "l", "RunPrefix": "wsl --", "ExeSuffix": ""},
        "linux-debug":     {"BinDir": f"/mnt/c{win_repo_tail}/build/linux-x64-debug/bin",
                            "Suffix": "l", "RunPrefix": "wsl --", "ExeSuffix": ""},
    }

    spec = dict(built_in.get(flavor, {}))
    file_builds = settings.get("LocalBuilds") or {}
    spec.update(file_builds.get(flavor, {}))

    if not spec.get("BinDir") and flavor == "cmake-release" and settings.get("LocalBuildDir"):
        spec["BinDir"] = settings["LocalBuildDir"]

    if not spec.get("BinDir"):
        raise ValueError(f"No BinDir configured for local build flavor '{flavor}'. Add LocalBuilds.{flavor}.BinDir to local_settings.json.")

    spec.setdefault("Suffix", "")
    spec.setdefault("RunPrefix", "")
    spec.setdefault("ExeSuffix", ".exe")
    spec["Flavor"] = flavor
    return spec

def get_local_machine_parameters() -> dict:
    s = _load_local_settings()
    local_machine_parameters = {}
    local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"] = s["RegressionTestsSourceDataDir"]
    local_machine_parameters["RegressionTestsSourceDataDir"] = s["RegressionTestsSourceDataDir"]
    local_machine_parameters["RegressionTestsAltSourceDataDir"] = s["RegressionTestsAltSourceDataDir"]
    local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"] = s["LocalDataDir"]

    # SourceDataDir mirrors the value the Windows registry holds (set via
    # GUI Options). On Linux there is no registry, so we forward it via the
    # GEODMS_directories_SourceDataDir env var. Falls back to stripping the
    # trailing /RegressionTests off RegressionTestsSourceDataDir, which is
    # how the cfg-side fallback (`%sourcedataDir%\RegressionTests`) reverses
    # the relation.
    src = s.get("SourceDataDir") or ""
    if not src:
        rts = s["RegressionTestsSourceDataDir"].rstrip("/")
        src = rts[:-len("/RegressionTests")] if rts.lower().endswith("/regressiontests") else rts
    local_machine_parameters["GEODMS_directories_SourceDataDir"] = src

    # derived
    local_machine_parameters["LocalDataDirRegression"] = f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/regression"
    local_machine_parameters["tmpFileDir"] = f"{local_machine_parameters["LocalDataDirRegression"]}/log"
    # Pass through additional roots used by get_geodms_paths.
    local_machine_parameters["ProfilerDir"] = s["ProfilerDir"]
    local_machine_parameters["LocalBuildDir"] = s["LocalBuildDir"]
    return local_machine_parameters

def _newest_pand_snapshot(poly_data_dir:str) -> str:
    """Naam van de BAG-snapshotmap (VolledigeTabel_<jjjjmmdd>) met een pand.fss erin.

    De snapshotdatum verschilt per machine (OVSRV08 _20240708, OVSRV05 _20250710);
    t020 controleert zichzelf (geen referentiebestanden), dus elke snapshot voldoet
    - nieuwste wint. Welke snapshot gedraaid heeft blijft zichtbaar via het
    pandenaantal in de indicator. pand.fss is een fss-opslagmap, geen los bestand.
    """
    cands = sorted(
        (d.name for d in Path(poly_data_dir).glob("Vastgoed/VolledigeTabel_*") if (d / "pand.fss").exists()),
        reverse=True)
    return cands[0] if cands else "VolledigeTabel_20240708"

def get_regression_test_paths(local_machine_parameters:dict) -> dict:
    regression_test_paths = {}
    regression_test_paths["BatchDir"] = str(os.getcwd()).replace("\\", "/")
    regression_test_paths["TstDir"] = str(Path(regression_test_paths["BatchDir"]).parent.absolute()).replace("\\", "/")
    # Projectconfiguraties zijn gemigreerd van %RegressionTestsSourceDataDir%/prj_snapshots
    # naar de repo zelf (GeoDMS-Test/projects) zodat ze onder versiebeheer staan;
    # de bijbehorende (grote) data staat in SourceData en wordt via
    # GEODMS_Overridable_*-env-vars aan de configs doorgegeven.
    regression_test_paths["projectsDir"] = f"{regression_test_paths["TstDir"]}/Projects"

    regression_test_paths["OperatorPath"] = f"{regression_test_paths["TstDir"]}/Operator/cfg/Operator.dms"
    regression_test_paths["StoragePath"] = f"{regression_test_paths["TstDir"]}/Storage/cfg/Regression.dms"
    regression_test_paths["StorageGDALPath"] = f"{regression_test_paths["TstDir"]}/Storage_gdal/cfg/Regression.dms"
    regression_test_paths["StorageWriteMemoryPath"] = f"{regression_test_paths["TstDir"]}/Storage/cfg/gdalwrite_vect_memory.dms"
    regression_test_paths["RegressionPath"] = f"{regression_test_paths["TstDir"]}/Regression/cfg/stam.dms"
    regression_test_paths["BLRDConversiePath"] = f"{regression_test_paths["projectsDir"]}/bl_rd_conversie/cfg/root.dms"

    regression_test_paths["LusDemoRunPath2023"] = f"{regression_test_paths["projectsDir"]}/lus_demo_2023/cfg/demo.dms"
    regression_test_paths["LandUseModellingPath"] = f"{regression_test_paths["projectsDir"]}/LandUseModelling_v2026.12/cfg/demo.dms"
    regression_test_paths["RSLight_2020Path"] = f"{regression_test_paths["projectsDir"]}/RSLight_2020/cfg/Regression_test.dms"
    regression_test_paths["HestiaDevelopment"] = f"{regression_test_paths["projectsDir"]}/model-hestia-development.main_18_0_4/Runs/HestiaRun.dms"

    regression_test_paths["TwoUPRunPath"] = f"{regression_test_paths["projectsDir"]}/2UP/cfg/stam.dms"
    regression_test_paths["TwoBURPRunPath"] = f"{regression_test_paths["projectsDir"]}/2BURP/cfg/main.dms"
    regression_test_paths["DynaPopPath"] = f"{regression_test_paths["projectsDir"]}/100m_DynaPop/cfg/StatusQuo.dms"
    regression_test_paths["BAG20MakeSnapShotPath"] = f"{regression_test_paths["projectsDir"]}/BAG20/cfg/BAG20_MakeSnaphot.dms"
    regression_test_paths["RSopen_RegressieTestPath_v2025"] = f"{regression_test_paths["projectsDir"]}/RSopen_RegressieTest_v2025H2_wLB/cfg"
    regression_test_paths["RSopen_RegressieTestPath_v2026"] = f"{regression_test_paths["projectsDir"]}/RSopen_RegressieTest_v2026H2/cfg"
    regression_test_paths["CusaRunPath"] = f"{regression_test_paths["projectsDir"]}/geodms_africa_cusa2/cfg/africa.dms"
    regression_test_paths["Networkmodel_pbl_regressietest"] = f"{regression_test_paths["projectsDir"]}/NetworkModel_PBL_RegressieTest/cfg"
    regression_test_paths["Networkmodel_eu_regressietest"] = f"{regression_test_paths["projectsDir"]}/NetworkModel_EU_regressietest/cfg"
    regression_test_paths["GEODMS_Overridable_HestiaDataDir"] = f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/SD51"
    regression_test_paths["GEODMS_Overridable_RSo_DataDir"] = f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/RSOpen"
    # t020 leest zijn CBS/BAG-bron onder een eigen naam (PolyDataDir), zodat die per
    # machine kan afwijken van RSo_DataDir; PandSnapshot is de BAG-snapshotmap
    # daarbinnen. Beide zijn te overrulen met een gelijknamige env-var. Ontbrekende
    # data hoort rood te worden, maar een andere snapshotdatum is geen datafout.
    regression_test_paths["GEODMS_Overridable_PolyDataDir"] = os.environ.get(
        "GEODMS_Overridable_PolyDataDir",
        f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/RSOpen")
    regression_test_paths["GEODMS_Overridable_PandSnapshot"] = os.environ.get(
        "GEODMS_Overridable_PandSnapshot",
        _newest_pand_snapshot(regression_test_paths["GEODMS_Overridable_PolyDataDir"]))
    # Env-namen moeten exact matchen met de parameternamen in ConfigSettings/Overridable
    # van de RSopen-config (RS_Lb_DataDir, PrivDataDir) — anders valt GeoDMS terug op
    # registry-overrides (HKCU\Software\ObjectVision\<machine>\GeoDMS) of de config-default.
    regression_test_paths["GEODMS_Overridable_RS_Lb_DataDir"] = f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/RS_Landbouw"
    regression_test_paths["GEODMS_Overridable_PrivDataDir"] = f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/RSOpen_Priv"
    regression_test_paths["GEODMS_Overridable_ToBURPDataDir"]         = f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/2BURP"
    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = local_machine_parameters["LocalDataDirRegression"]
    regression_test_paths["GEODMS_Overridable_MondiaalDataDir"] = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/2UP"
    regression_test_paths["GEODMS_Overridable_CUSA2_DataDir"] = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/CUSA2"
    regression_test_paths["GEODMS_Overridable_LUSDemo_DataDir"] = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/LUS_Demo"
    regression_test_paths["GEODMS_Overridable_LUSDemo2026_DataDir"] = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/LUS_Demo_v2026.12"
    regression_test_paths["GEODMS_Overridable_NetworkModel_Dir"]      = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/NetworkModel_PBL"
    regression_test_paths["GEODMS_Overridable_NetworkModelDataDir"]   = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/NetworkModel_EU"
    # Centrale map met referentie-/benchmark-bestanden, per test in een submap.
    # Configs lezen deze via %TestRefDir%; full.py-file_comparisons via onderstaande paden.
    regression_test_paths["TestRefDir"] = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}/TestReferenceFiles"
    regression_test_paths["GEODMS_Overridable_TestRefDir"] = regression_test_paths["TestRefDir"]
    return regression_test_paths

# Tests that a full run leaves out: they run only when a -tests filter names them, as in
# '-tests t406' or '-tests t406_4', and not with '-tests t40'. A new test whose source data is not yet on
# the test machine goes here until it has run green there. t643 and t406 left this list after their
# first green run on OVSRV05 (7 December 2026).
_ON_DEMAND_TESTS = ()

# The heavy tier: tests that take hours and most of a large machine, so that a standard round, which
# should be short enough to run after every build, leaves them out. They run with -heavy (for instance
# monthly) or when a -tests filter names them. Their small siblings run in every round: t642 (RSopen
# v2026.12 for Noord-Holland) for t643 and t641, t407 (the network model with two departure moments)
# and t408 (one OD pair) for t406 (four departure moments) and t409 (the network model for all Wijk
# areas of the country). Sets E, G and H of t408 (t408_5, t408_7, t408_8) are in the heavy tier as well:
# the design in GeoDMS-Test#40 moves them there when the eight sets together take more than an hour, and
# they took 77 minutes on 25 December 2026, of which E, G and H 34; batch/network_tests.py leaves their
# values out when they did not run. Keep in sync with _HEAVY_TIER_NOTE in regression.py.
_HEAVY_TESTS = ("t641", "t643", "t406", "t409", "t408_5", "t408_7", "t408_8")

def get_experiments(local_machine_parameters:dict, geodms_paths:dict, regression_test_paths:dict, result_paths:dict, version:str, MT1:str, MT2:str, MT3:str, SP:str="") -> list:
    exps = []
    # GeoDMS < 18.1.0 has no bare yx()/xy() point-literal syntax (added in v18.1.0,
    # engine commit 80932667); the Operator config uses it, so t010 and t1742 (which
    # run that config) fail to parse on 17.x builds. Route the Operator config to
    # operator_pre1810.dms — an auto-generated copy with the pre-18.1.0 brace {y,x}
    # notation (see batch/make_operator_pre1810.py). 18.1.0+ keeps the canonical file.
    # Done before env_vars so the OperatorPath env entry matches the config actually used.
    _vm = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    if _vm and tuple(int(g) for g in _vm.groups()) < (18, 1, 0):
        regression_test_paths["OperatorPath"] = f"{regression_test_paths["TstDir"]}/Operator/cfg/operator_pre1810.dms"
        # De pre-18.1.0-kopie is een gegenereerd artefact van Operator.dms; genereer
        # hem automatisch (bij) als hij ontbreekt of verouderd is, zodat 17.x-runs
        # nooit stil een oude testset draaien. Alleen relevant zolang versies < 18.1.0
        # in de vergelijking meedraaien.
        _pre = regression_test_paths["OperatorPath"]
        _srcs = [f"{regression_test_paths["TstDir"]}/Operator/cfg/Operator.dms"] \
              + glob.glob(f"{regression_test_paths["TstDir"]}/Operator/cfg/Operator/*.dms")
        _newest = max((os.path.getmtime(p) for p in _srcs if os.path.exists(p)), default=0)
        if not os.path.exists(_pre) or _newest > os.path.getmtime(_pre):
            print("operator_pre1810 ontbreekt of is ouder dan Operator.dms(+includes); regenereren...", file=sys.stderr)
            subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "make_operator_pre1810.py")], check=True)

    # MicroTst.dms (t1642) includes MicroTst/functions.dms, which uses the function/instantiate
    # syntax of GeoDMS >= 20.19. That is syntax, so GeoDmsVersion() cannot gate it: an older
    # GeoDmsGuiQt crashes with an access violation (<= 20.8) or hangs (20.12-20.17) while loading
    # the config -- t1642 did on every build below 20.19 from 2026-08-25 on, while its cells
    # stayed green from earlier runs. Route those builds to MicroTst_pre2019.dms, a generated
    # mirror without that include (batch/make_microtst_pre2019.py), like operator_pre1810 above.
    regression_test_paths["MicroTstPath"] = f"{regression_test_paths["TstDir"]}/Operator/cfg/MicroTst.dms"
    if _vm and tuple(int(g) for g in _vm.groups()) < (20, 19, 0):
        regression_test_paths["MicroTstPath"] = f"{regression_test_paths["TstDir"]}/Operator/cfg/MicroTst_pre2019.dms"
        _pre = regression_test_paths["MicroTstPath"]
        _srcs = [f"{regression_test_paths["TstDir"]}/Operator/cfg/MicroTst.dms"] \
              + glob.glob(f"{regression_test_paths["TstDir"]}/Operator/cfg/MicroTst/*.dms")
        _newest = max((os.path.getmtime(p) for p in _srcs if os.path.exists(p)), default=0)
        if not os.path.exists(_pre) or _newest > os.path.getmtime(_pre):
            print("MicroTst_pre2019 ontbreekt of is ouder dan MicroTst.dms(+includes); regenereren...", file=sys.stderr)
            subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "make_microtst_pre2019.py")], check=True)

    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    result_folder_name = regression.get_result_folder_name(version, geodms_paths, MT1, MT2, MT3)

    # add experiments
    # t010 — Operator/functie-test: draait de Operator-config die vele DMS-operatoren/functies dekt.
    regression.add_exp(exps, name=f"{result_folder_name}__t010_operator_test", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t010_operator_test.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["OperatorPath"]} results/regression/t010_operator_test/stored_result results/regression/t010_operator_test/operator_groups", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t010_operator_test.txt", indicator_results_file=f"{result_paths["results_folder"]}/t010_operator_test.txt")
    # t020 — Polygonen: vergelijk de vijf geometrie-families (geos/bg/bp/cgal/dms) op
    # synthetische, deterministische data (Polygons/cfg/compare.dms, geen SourceData
    # nodig). Eén gezamenlijk experiment; de indicator splitst per familie uit
    # (status, uniearealen, afwijking t.o.v. de geos-referentie) met een EN-oordeel.
    # EEN t020-experiment (beleid Jip): synthetisch + CBS/BAG-data in dezelfde
    # uitslag. GEEN databeschikbaarheidscheck: ontbreekt de databron (pad
    # instelbaar via GEODMS_Overridable_PolyDataDir), dan hoort de test rood te
    # worden - een stille terugval naar synthetisch-only zou een
    # omgevingsprobleem maskeren. Onder GeoDMS 20.3 draait alleen het synthetische
    # deel: daar past area() de gridset-projectie nog niet toe, waardoor de
    # bp-arealen op de echte data een factor 1e4/1e6 verkeerd uitkomen
    # (semantiekverschil, geen engine- of omgevingsfout).
    #
    # 2026-08-12: de grens stond op >= 20 maar is gemeten op 20.1.0 vs 20.3.0. Op
    # 20.1.0 is bp/geos exact 9999.99993 bij de gemeenten (rd_cm) en 999999.949 bij
    # de panden (rd_mm) -- de gridset-schaal in het kwadraat, dus de oude
    # area()-semantiek. Op 20.3.0 is die ratio 0.99999999. 20.1.0 hoort dus onder de
    # grens; de exacte invoerversie ligt in (20.1.0, 20.3.0].
    _POLY_REAL_MIN_VERSION = (20, 3)
    regression_test_paths["PolygonComparePath"] = f"{regression_test_paths["TstDir"]}/Polygons/cfg/compare.dms"
    try:
        _m = re.match(r"(\d+)\.(\d+)", geodms_paths.get("GeoDmsDisplayVersion", version) or version)
        _poly_real_version_ok = (int(_m.group(1)), int(_m.group(2))) >= _POLY_REAL_MIN_VERSION
    except (AttributeError, ValueError):
        _poly_real_version_ok = True  # local-builds zijn per definitie nieuw genoeg
    # >= 20.3 schrijft ook de structured .result.json (TEST_OUTPUT_STANDARD.md); het
    # rapport geeft die voorrang boven de legacy .txt. Onder de grens draait
    # results/all, een andere meting, die alleen de legacy .txt schrijft.
    _poly_item = "results/combined/stored_result results/combined/result_json" if _poly_real_version_ok \
                 else "results/all/stored_result"
    regression.add_exp(exps, name=f"{result_folder_name}__t020_polygons", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t020_polygons.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["PolygonComparePath"]} {_poly_item}", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t020_polygons.txt", indicator_results_file=f"{result_paths["results_folder"]}/t020_polygons.txt")

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/Storage"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t050 — Storage: schrijf ESRI-shapefile (polygon) via de storage manager; round-trip-test.
    #        De referentie is tevens de bron-input (Storage/data/polygon/area.*) en blijft daarom
    #        bij de config in de repo — niet in TestReferenceFiles.
    #        Het gegenereerde pad wordt afgeleid van LocalDataDirRegression, dezelfde waarde die
    #        de config via %LocalDataProjDir% (= <LocalDataDirRegression>/Storage) krijgt. Eerder
    #        stond hier <LocalDataDir>/Regression/Storage/... : dat pad bestond niet, de glob
    #        matchte niets, en compare_files geeft op een lege lijst True terug — de vergelijking
    #        was dus stil inactief (GeoDMS-Test #37).
    regression.add_exp(exps, name=f"{result_folder_name}__t050_Storage_Write_Shape_Polygon_Folder_Compare", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t050_Storage_Write_Shape_Polygon_Folder_Compare.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["StoragePath"]} EsriShape/polygon/Write", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t050_Storage_Write_Shape_Polygon_Folder_Compare.txt", file_comparison=(f"{regression_test_paths["TstDir"]}/Storage/data/polygon/area.*", f"{local_machine_parameters["LocalDataDirRegression"]}/Storage/polygon/area.*"))
    # t051 — Storage: write a csv of ten rows with gdalwrite.vect whose eight columns each sum
    #        ten attributes of 30 million rows (Storage/cfg/gdalwrite_vect_memory.dms; synthetic,
    #        no SourceData). The test is for its peak committed memory, which the report compares
    #        with the perf baseline in the mem badge: from 20.19.1 to 20.31.0, writing the first
    #        column of a layer calculated its other columns with an update that cannot suspend,
    #        which raised it (ObjectVision/GeoDMS#1427). t2000 does not see that, as it writes none of Hestia's csv
    #        exports. The written csv is compared with Storage/data/t051/repro_kpis.csv (1.4 kB, so
    #        versioned next to its config); pre_clean removes the csv of an earlier run, so a run
    #        that does not write it cannot pass on an old copy.
    _t051_csv = f"{local_machine_parameters["LocalDataDirRegression"]}/Storage/t051_Storage_Write_Csv_Memory/repro_kpis.csv"
    regression.add_exp(exps, name=f"{result_folder_name}__t051_Storage_Write_Csv_Memory", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t051_Storage_Write_Csv_Memory.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["StorageWriteMemoryPath"]} /Export/KPIs", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t051_Storage_Write_Csv_Memory.txt", file_comparison=(f"{regression_test_paths["TstDir"]}/Storage/data/t051/repro_kpis.csv", _t051_csv), pre_clean=[_t051_csv])

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/BAG20"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t060 — Storage: maak BAG-snapshot Utrecht in GeoPackage-formaat; vergelijk gegenereerde .gpkg met referentie.
    # From 20.22.1 on the reference is the gpkg of the 20.22.1 round at 15651313f (OVSRV05): vbo/pand_id_geom
    # comes from point_in_polygon, which returns the first of overlapping panden that the spatial index visits
    # (unspecified, ObjectVision/GeoDMS#1290), and 20.22.1 splits its nodes from 16 objects instead of 4 (#1289),
    # which moves 3,331 vbo's to another pand and the per-pand counts with them. Built with 4, the same commit
    # gives the older reference exactly; a later change to the index may move the result again.
    # It did in 20.25.0: from there on the reference is the gpkg of the 20.25.0 round at cd3e83ec7 (OVSRV05,
    # 2026-10-16). 20.25.0 keeps polygons in a loose quadtree (ObjectVision/GeoDMS#1292), which moves 11,160 vbo's
    # to another of the panden they lie in; the release 20.24.2 (0176bebdb), whose code differs only by that
    # change, gives the 20.22.1 gpkg.
    _t060_ref = "snapshot_Utrecht_20210701.gpkg"
    if _vm and tuple(int(g) for g in _vm.groups()) >= (20, 25, 0):
        _t060_ref = "snapshot_Utrecht_20210701_v20250.gpkg"
    elif _vm and tuple(int(g) for g in _vm.groups()) >= (20, 22, 1):
        _t060_ref = "snapshot_Utrecht_20210701_v20221.gpkg"
    regression.add_exp(exps, name=f"{result_folder_name}__t060_Storage_BAGSnapshot_Utrecht_GeoPackage_Compare", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t060_Storage_BAGSnapshot_Utrecht_GeoPackage_Compare.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["BAG20MakeSnapShotPath"]} snapshot_date_nl_geoparaat_gpkg/result_gpkg/make_geopackage", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t060_Storage_BAGSnapshot_Utrecht_GeoPackage_Compare.txt", file_comparison=(f"{regression_test_paths["TestRefDir"]}/t060/{_t060_ref}", f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/Regression/BAG20/snapshot_Utrecht_20210701.gpkg"))
    # t100 — Netwerk: verbind PC6-punten aan het wegennet (NL/BE/GE); vergelijk met opgenomen referentie.
    regression.add_exp(exps, name=f"{result_folder_name}__t100_network_connect", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t100_network_connect.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RegressionPath"]} results/t100_network_connect/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t100_network_connect.txt", indicator_results_file=f"{result_paths["results_folder"]}/t100_network_connect.txt")
    # t101 — Netwerk: OD PC4 dense impedance-matrix over wegennet (NL/BE/GE). (Mantis #1021, gearchiveerd)
    regression.add_exp(exps, name=f"{result_folder_name}__t101_network_od_pc4_dense", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t101_network_od_pc4_dense.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RegressionPath"]} results/t101_network_od_pc4_dense/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t101_network_od_pc4_dense.txt", indicator_results_file=f"{result_paths["results_folder"]}/t101_network_od_pc4_dense.txt")
    # t102 — Netwerk: OD PC6 sparse impedance-matrix (met cut) over wegennet (NL/BE/GE). (Mantis #1021, gearchiveerd)
    regression.add_exp(exps, name=f"{result_folder_name}__t102_network_od_pc6_sparse", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t102_network_od_pc6_sparse.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RegressionPath"]} results/t102_network_od_pc6_sparse/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t102_network_od_pc6_sparse.txt", indicator_results_file=f"{result_paths["results_folder"]}/t102_network_od_pc6_sparse.txt") 
    # t151 — Conversie van Belgische (Lambert) naar RD-coördinaten voor Belgische gemeenten.
    regression.add_exp(exps, name=f"{result_folder_name}__t151_conversie_bl_rd_test", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t151_conversie_bl_rd_test.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["BLRDConversiePath"]} t151_conversie_bl_rd_test/result_html", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t151_conversie_bl_rd_test.txt", indicator_results_file=f"{result_paths["results_folder"]}/t151_conversie_bl_rd_test.txt") 
    # t200 — Grid: poly2grid van CBS-bodemgebruik (BBG) naar 10m-grid (NL). (Mantis #929, gearchiveerd)
    regression.add_exp(exps, name=f"{result_folder_name}__t200_grid_Poly2Grid", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t200_grid_Poly2Grid.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RegressionPath"]} results/t200_grid_Poly2Grid/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t200_grid_Poly2Grid.txt", indicator_results_file=f"{result_paths["results_folder"]}/t200_grid_Poly2Grid.txt") 

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t300 — XML-bestanden (BAG) lezen en polygon-geometrieën parsen.
    regression.add_exp(exps, name=f"{result_folder_name}__t300_xml_ReadParse", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t300_xml_ReadParse.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RegressionPath"]} results/t300_xml_ReadParse/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t300_xml_ReadParse.txt", indicator_results_file=f"{result_paths["results_folder"]}/t300_xml_ReadParse.txt")
    # t301 — Woningtype (residential type) afleiden uit BAG-geometrie pand/vbo; vergelijk met referentie (1 promille foutmarge).
    regression.add_exp(exps, name=f"{result_folder_name}__t301_BAG_ResidentialType", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t301_BAG_ResidentialType.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RegressionPath"]} results/t301_BAG_ResidentialType/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t301_BAG_ResidentialType.txt", indicator_results_file=f"{result_paths["results_folder"]}/t301_BAG_ResidentialType.txt")

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/NetworkModel"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t405_1 — NetworkModel PBL, stap 1: invoerdata prepareren.
    regression.add_exp(exps, name=f"{result_folder_name}__t405_1_NetworkModel_PBL_prepare_data", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t405_1_NetworkModel_PBL_prepare_data.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["Networkmodel_pbl_regressietest"]}/main.dms RegressieTest/Step1_prepare_data", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t405_1_NetworkModel_PBL_prepare_data.txt", pre_clean=[f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/NetworkModel_PBL_Regressietest"])

    regression_test_paths["UseFence"] = "FALSE"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t405_2 — NetworkModel PBL, stap 2.1: tiled modelrun zonder fence (UseFence=FALSE).
    regression.add_exp(exps, name=f"{result_folder_name}__t405_2_NetworkModel_PBL_zonderFence", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t405_2_NetworkModel_PBL_zonderFence.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["Networkmodel_pbl_regressietest"]}/main.dms RegressieTest/Step2_1_run_model_tiled_zonderFence", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t405_2_NetworkModel_PBL_zonderFence.txt", pre_clean=[f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/NetworkModel_PBL_Regressietest/Output/PerRegio"])
    # t405_2_2 — indicator-vergelijking van de zonderFence-run.
    regression.add_exp(exps, name=f"{result_folder_name}__t405_2_2_NetworkModel_PBL_indicator_zonderFence", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t405_2_2_NetworkModel_PBL_indicator_zonderFence.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["Networkmodel_pbl_regressietest"]}/main.dms RegressieTest/t405_2_NetworkModel_PBL_indicator_results_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t405_2_2_NetworkModel_PBL_indicator_zonderFence.txt", store_results=False)
    
    regression_test_paths["UseFence"] = "TRUE"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t405_3 — NetworkModel PBL, stap 2.2: tiled modelrun met fence (UseFence=TRUE).
    regression.add_exp(exps, name=f"{result_folder_name}__t405_3_NetworkModel_PBL_metFence", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t405_3_NetworkModel_PBL_metFence.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["Networkmodel_pbl_regressietest"]}/main.dms RegressieTest/Step2_2_run_model_tiled_metFence", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t405_3_NetworkModel_PBL_metFence.txt", pre_clean=[f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/NetworkModel_PBL_Regressietest/Output/PerRegio"])
    # t405_3_2 — indicator-vergelijking van de metFence-run.
    regression.add_exp(exps, name=f"{result_folder_name}__t405_3_2_NetworkModel_PBL_indicator_metFence", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t405_3_2_NetworkModel_PBL_indicator_metFence.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["Networkmodel_pbl_regressietest"]}/main.dms RegressieTest/t405_3_NetworkModel_PBL_fenced_indicator_results_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t405_3_2_NetworkModel_PBL_indicator_metFence.txt", store_results=False)

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/networkmodel_eu_regressietest"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t410 — NetworkModel EU: indicator-results regressietest.
    regression.add_exp(exps, name=f"{result_folder_name}__t410_NetworkModel_EU", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t410_NetworkModel_EU.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["Networkmodel_eu_regressietest"]}/main.dms RegressieTest/t410_NetworkModel_EU_indicator_results_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t410_NetworkModel_EU.txt")

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/LUSDemo2023"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t611 — LUS Demo 2023 (Land Use Scanner): allocatie-resultaten vergelijken.
    regression.add_exp(exps, name=f"{result_folder_name}__t611_Lus_demo_2023", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t611_Lus_demo_2023.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["LusDemoRunPath2023"]} t611_lus_demo_2023_results_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t611_Lus_demo_2023.txt")

    # t612 — LandUseModelling v2026.12 (ObjectVision/LandUseModelling, the Land Use Scanner student
    # edition): A1_GE with weights on the thematic maps and B2_RC with weights on the policy maps, each
    # allocated discretely and continuously (logit with IPF balancing), cell by cell against
    # TestReferenceFiles/t612. Runs next to t611 (the demo of January 2023) until that one is retired.
    # The config demands GeoDMS 17 (16.0.5 cannot read two of its tifs). See
    # Projects/LandUseModelling_v2026.12/README.md.
    if not _vm or tuple(int(g) for g in _vm.groups()) >= (17, 0, 0):
        regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/LandUseModelling2026"
        env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
        regression.add_exp(exps, name=f"{result_folder_name}__t612_LandUseModelling", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t612_LandUseModelling.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["LandUseModellingPath"]} t612_LandUseModelling_results_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t612_LandUseModelling.txt")
    
    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/RSopen_RegressieTest_v2025"
    regression_test_paths["AlleenEindjaar"] = "FALSE"
    # VariantDataOntkoppeld wordt bewust NIET via een env-var gezet: de config
    # is leidend (ModelParameters/VariantDataOntkoppeld := FALSE). Daardoor
    # berekent de allocatie de variantdata inline en is een aparte
    # WriteVariantData-stap overbodig. Zie issue #22.
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t641_1 — RuimteScanner Open v2025H2: basisdata genereren (WriteBasedata).
    regression.add_exp(exps, name=f"{result_folder_name}__t641_1_RSopen_MakeBaseData", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t641_1_RSopen_MakeBaseData.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RSopen_RegressieTestPath_v2025"]}/Regression_test.dms WriteBasedata/Generate_Run1", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t641_1_RSopen_MakeBaseData.txt", pre_clean=[f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/rsopen_regressietest_v2025h2_wlb/BaseData"])
    # t641_1_2 — indicator-vergelijking van de basisdata-stap.
    regression.add_exp(exps, name=f"{result_folder_name}__t641_1_2_RSopen_prepare_base_data_indicator", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t641_1_2_RSopen_prepare_base_data_indicator.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RSopen_RegressieTestPath_v2025"]}/Regression_test.dms /t641_1_RSopen_MakeBaseData/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t641_1_2_RSopen_prepare_base_data_indicator.txt", store_results=False)
    
    regression_test_paths["IsProductieRun"] = "FALSE"
    regression_test_paths["RSL_VARIANT_NAME"] = "BAU"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t641_2 — RSopen: TWEETRAPS. De indicatoren lezen .tif-bestanden die de allocatie
    #          wegschrijft (file-koppeling, GEEN rekengraaf-dependency), dus de allocatie
    #          moet EERST expliciet draaien — anders leest de indicator-stap stale/lege
    #          .tif's. Stap 1 target /t641_2_RSopen_Indicator_results/RunAllocation_y2050
    #          (een parameter<string>-handle in de test-container = /Allocatie/.../Generate,
    #          netter dan het diepe pad; scalar-target -> exit 0, i.t.t. het container-
    #          target Generate dat exit 1 gaf). Stap 2 target result_json (leest de .tif's,
    #          schrijft de indicatoren). Experiments draaien in toevoeg-volgorde, dus de
    #          .tif's staan er voordat de indicator-stap leest. t641_1 = prerequisite.
    regression.add_exp(exps, name=f"{result_folder_name}__t641_2_RSopen_Allocatie", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t641_2_RSopen_Allocatie.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RSopen_RegressieTestPath_v2025"]}/Regression_test.dms /t641_2_RSopen_Indicator_results/RunAllocation_y2050", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t641_2_RSopen_Allocatie.txt", pre_clean=[f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/rsopen_regressietest_v2025h2_wlb/Allocatie"])
    # store_results=False -> de indicator-stap krijgt GEEN eigen rapportrij; hij draait
    # (leest de .tif's, schrijft de json) maar z'n duur telt niet mee. De json moet de
    # naam van de Allocatie-rij dragen (storagename in de config = t641_2_RSopen_Allocatie
    # .result.json), zodat hij op DIE ene rij landt -> één regel met de allocatie-duur +
    # de indicatorwaarden. (De Allocatie-stap exit 0 via de scalar RunAllocation_y2050,
    # dus het rapport komt voorbij de status-check en parset de json.)
    regression.add_exp(exps, name=f"{result_folder_name}__t641_2_RSopen_indicator", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t641_2_RSopen_indicator.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RSopen_RegressieTestPath_v2025"]}/Regression_test.dms /t641_2_RSopen_Indicator_results/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t641_2_RSopen_indicator.txt", store_results=False)

    # t643: RuimteScanner Open v2026.12 next to t641. Projects/RSopen_RegressieTest_v2026H2/README.md
    # lists what the test changes against the release: national, all six sectors, 3 iterations,
    # sight years 2040 and 2050. The chain follows the production route of RSopen
    # batch/RunAllocatie.ps1: every step is its own GeoDmsRun, because a step reads files the
    # previous step wrote and GeoDMS binds a file it reads when it loads the config.
    # StandAllocatieOntkoppeld and VariantDataOntkoppeld are TRUE, so 2050 reads the 2040 state from
    # its tifs. The 2026 source data (RSopen, RS_Landbouw, RSopen_Priv) has its own folder, so t641
    # keeps its 2025 data. Its MMD stores have the form of GeoDMS 20.29, data files with the
    # extension .mmddata (GeoDMS #1349), which an older build cannot read; a build from 20.20 (the
    # config demands it) to 20.28 reads RSopen_v2026H2_pre2029 instead, the same files under their
    # old names, which batch/make_pre2029_data.py makes with hard links.
    # t642 is the small sibling: the same chain and measurement for the province of Noord-Holland
    # (ModelParameters/StudyArea via GEODMS_Overridable_Test_StudyArea), in its own project folder,
    # so that it fits in every round; t643 is the national test of the heavy tier (-heavy).
    _RSOPEN_2026_MIN_VERSION = (20, 20, 0)
    # GeoDMS #1349: builds before 20.29 read the copy of the source data with the old MMD file names.
    _MMD_DATA_SUFFIX = "_pre2029" if _vm and tuple(int(g) for g in _vm.groups()) < (20, 29, 0) else ""

    def _rsopen_2026_chain(test, projdir_name, study_area):
        keys = ("GEODMS_Overridable_RSo_DataDir", "GEODMS_Overridable_RS_Lb_DataDir", "GEODMS_Overridable_PrivDataDir",
                "GEODMS_Overridable_Test_StudyArea", "GEODMS_Overridable_Test_Id", "GEODMS_DIRECTORIES_LOCALDATAPROJDIR", "StandAllocatieOntkoppeld", "VariantDataOntkoppeld")
        saved = {k: regression_test_paths.get(k) for k in keys}
        data = f"{local_machine_parameters["RegressionTestsAltSourceDataDir"]}/RSopen_v2026H2{_MMD_DATA_SUFFIX}"
        projdir = f"{local_machine_parameters["LocalDataDirRegression"]}/{projdir_name}"
        regression_test_paths["GEODMS_Overridable_RSo_DataDir"]      = f"{data}/RSopen"
        regression_test_paths["GEODMS_Overridable_RS_Lb_DataDir"]    = f"{data}/RS_Landbouw"
        regression_test_paths["GEODMS_Overridable_PrivDataDir"]      = f"{data}/RSopen_Priv"
        regression_test_paths["GEODMS_Overridable_Test_StudyArea"]   = study_area
        regression_test_paths["GEODMS_Overridable_Test_Id"]          = test
        regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = projdir
        regression_test_paths["StandAllocatieOntkoppeld"]            = "TRUE"
        regression_test_paths["VariantDataOntkoppeld"]               = "TRUE"
        env = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
        cfg = f"{regression_test_paths["RSopen_RegressieTestPath_v2026"]}/Regression_test.dms"
        # (row name, item, folders to remove first). The first step clears the whole project folder,
        # so every round starts from the source data; the later clears serve a run with -tests.
        steps = [
            (f"{test}_1_RSopen_BaseData_Run1",    "/WriteBasedata/Generate_Run1",                           [projdir]),
            (f"{test}_1_RSopen_BaseData_Run2",    "/WriteBasedata/Generate_Run2",                           []),
            (f"{test}_1_RSopen_BaseData_Run3",    "/WriteBasedata/Generate_Run3",                           []),
            (f"{test}_2_RSopen_VariantData_Run1", "/WriteVariantData/per_Variant/BAU/Generate_Run1",        [f"{projdir}/VariantData"]),
            (f"{test}_2_RSopen_VariantData_Run2", "/WriteVariantData/per_Variant/BAU/Generate_Run2",        []),
            (f"{test}_3_RSopen_Allocatie_Y2040",  "/Allocatie/WLO_hoog_BAU/Zichtjaren/Y2040/Impl/Generate", [f"{projdir}/Allocatie"]),
            (f"{test}_3_RSopen_Allocatie_Y2050",  "/Allocatie/WLO_hoog_BAU/Zichtjaren/Y2050/Impl/Generate", []),
            # The measurement reads the written state and has a row of its own (the storagename in the
            # config is <test>_4_RSopen_Uitkomsten.result.json): a measurement step that fails then shows
            # red, instead of hiding behind the green row of the allocation as with store_results=False.
            (f"{test}_4_RSopen_Uitkomsten",       "/RSopen_Meting/result_json",                              []),
        ]
        for name, item, clean in steps:
            regression.add_exp(exps, name=f"{result_folder_name}__{name}", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/{name}.txt /{MT1} /{MT2} /{MT3} {SP}{cfg} {item}", exp_fldr=f"{result_paths["results_folder"]}", env=env, log_fn=f"{result_paths["results_log_folder"]}/{name}.txt", pre_clean=clean)
        for k, v in saved.items():
            if v is None:
                regression_test_paths.pop(k, None)
            else:
                regression_test_paths[k] = v

    if not _vm or tuple(int(g) for g in _vm.groups()) >= _RSOPEN_2026_MIN_VERSION:
        _rsopen_2026_chain("t642", "RSopen_RegressieTest_v2026H2_NH", "Noord_Holland")
        _rsopen_2026_chain("t643", "RSopen_RegressieTest_v2026H2", "Nederland")

    # t406: the network model for the Wijk areas of one province: the source caches, the legs, the chains, the car caches, six components,
    # seven merges with their counts and the measurement. Projects/NetworkModel_RegressieTest_v2/README.md lists what the test changes and what the steps cost.
    # Every step is its own GeoDmsRun, as the production steps of the model are: a step reads files the previous step wrote, and GeoDMS
    # binds a file it reads when it loads the config. The province and the number of departure moments are settings of the config
    # (Test_Province, Test_NrMoments), taken from the environment of the harness, GEODMS_Overridable_Test_Province and
    # GEODMS_Overridable_Test_NrMoments (default Utrecht and 4). The source data has folders of its own, which GEODMS_Overridable_NetworkModel_Dir
    # and GEODMS_Overridable_NetworkModel_PrivDir in the environment of the harness replace; t405 keeps its data.
    # t407 is the same chain with 2 departure moments, in a project folder of its own (Test_Id names the result file of the measurement).
    # The config demands 20.28 (pareto_optimal_eps); before 20.29 the data comes from the _pre2029 copies (#1349).
    _NETWORKMODEL_MIN_VERSION = (20, 28, 0)
    def _network_chain(test, projdir_name, nr_moments):
        _nm_keys = ("GEODMS_Overridable_NetworkModel_Dir", "GEODMS_Overridable_NetworkModel_PrivDir", "GEODMS_DIRECTORIES_LOCALDATAPROJDIR",
                    "GEODMS_Overridable_Test_Province", "GEODMS_Overridable_Test_NrMoments", "GEODMS_Overridable_RunComponent", "GEODMS_Overridable_Variant", "GEODMS_Overridable_Test_Id")
        _nm_saved = {k: regression_test_paths.get(k) for k in _nm_keys}
        _nm_alt = local_machine_parameters["RegressionTestsAltSourceDataDir"]
        _nm_projdir = f"{local_machine_parameters["LocalDataDirRegression"]}/{projdir_name}"
        _nm_cfg = f"{regression_test_paths["projectsDir"]}/NetworkModel_RegressieTest_v2/cfg/main.dms"
        regression_test_paths["GEODMS_Overridable_NetworkModel_Dir"]     = os.environ.get("GEODMS_Overridable_NetworkModel_Dir", f"{_nm_alt}/NetworkModel{_MMD_DATA_SUFFIX}")
        regression_test_paths["GEODMS_Overridable_NetworkModel_PrivDir"] = os.environ.get("GEODMS_Overridable_NetworkModel_PrivDir", f"{_nm_alt}/NetworkModel_priv{_MMD_DATA_SUFFIX}")
        regression_test_paths["GEODMS_Overridable_Test_Province"]         = os.environ.get("GEODMS_Overridable_Test_Province", "Utrecht")
        regression_test_paths["GEODMS_Overridable_Test_NrMoments"]        = nr_moments
        regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"]      = _nm_projdir
        regression_test_paths["GEODMS_Overridable_Test_Id"]               = test

        def _nm_step(name, items, component="W_PT_W", variant=None, clean=(), bare=False):
            # The component and the merge variant of a step are environment variables of its GeoDmsRun (ConfigSettings/Overridable of the config).
            regression_test_paths["GEODMS_Overridable_RunComponent"] = component
            if variant:
                regression_test_paths["GEODMS_Overridable_Variant"] = variant
            else:
                regression_test_paths.pop("GEODMS_Overridable_Variant", None)
            env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
            requests = " ".join(items if bare else [f"@statistics {item}" for item in items])
            regression.add_exp(exps, name=f"{result_folder_name}__{name}", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/{name}.txt /{MT1} /{MT2} /{MT3} {SP}{_nm_cfg} {requests}", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/{name}.txt", pre_clean=list(clean))

        # The first step clears the whole project folder, so every round starts from the source data; the output of the first component clears the
        # output folder, so that a component with a changed signature finds no folder of an earlier round.
        _nm_step(f"{test}_1_1_NetworkModel_Sources_OSM",  ["/MakeUnlinkedData/Step1_Sources/OSM_Network"], clean=[_nm_projdir])
        _nm_step(f"{test}_1_2_NetworkModel_Sources_GTFS", ["/MakeUnlinkedData/Step1_Sources/GTFS_Feed"])
        _nm_step(f"{test}_2_NetworkModel_Legs",           ["/MakeUnlinkedData/Step2_PrePostTransport/Generate_All"])
        _nm_step(f"{test}_3_NetworkModel_Chains",         ["/MakeUnlinkedData/Step3_PT_Chains/Generate_ToDo"])
        _nm_step(f"{test}_4_NetworkModel_CarCaches",      ["/MakeUnlinkedData/Step4_DirectCar/Generate_All"], component="Car")
        for _i, _comp in enumerate(("WW", "CC", "Car", "W_PT_W", "Crm_PT_W", "Crm_PT_ovfC"), 1):
            _nm_step(f"{test}_5_{_i}_NetworkModel_Output_{_comp}", ["/t406_NetworkModel/Write_OutputDir", "/NetworkSetup/GenerateOutput/Generate_Output"], component=_comp, clean=[f"{_nm_projdir}/Output"] if _i == 1 else [])
        _nm_variants = ("WW__W_PT_W", "WW__CC__W_PT_W__Crm_PT_W", "Auto", "WW__W_PT_W__Car", "WW__CC__W_PT_W__Crm_PT_W__Car",
                        "WW__CC__W_PT_W__Crm_PT_ovfC", "WW__CC__W_PT_W__Crm_PT_ovfC__Car")
        for _i, _variant in enumerate(_nm_variants, 1):
            _nm_step(f"{test}_6_{_i}_NetworkModel_Merge_{_variant}", ["/t406_NetworkModel/Write_OutputDir", "/NetworkSetup/GenerateOutput/Generate_Output"], component="Merged", variant=_variant)
        # A merge writes the counts of its origin blocks; the counts over all blocks, od_tellingen.csv and unieke_od_tellingen.csv, come from a
        # GeoDmsRun after it, as in batch/WriteOutputBlocks.ps1 of the model (a component makes them in its own output step). The step reads
        # the files that the merge wrote, which GeoDMS binds when it loads the config, so it cannot be in the same GeoDmsRun.
        for _i, _variant in enumerate(_nm_variants, 1):
            _nm_step(f"{test}_7_{_i}_NetworkModel_MergeCounts_{_variant}", ["/NetworkSetup/GenerateOutput/OD_Counts_FromFiles/Generate"], component="Merged", variant=_variant)
        # The measurement reads the counts files that the output steps wrote and has a row of its own (the storagename in the config is
        # t406_8_NetworkModel_Results.result.json), so that a measurement that fails shows red.
        _nm_step(f"{test}_8_NetworkModel_Results",        ["/t406_NetworkModel/result_json"], bare=True)
        for _k, _v in _nm_saved.items():
            if _v is None:
                regression_test_paths.pop(_k, None)
            else:
                regression_test_paths[_k] = _v

    # t408 and t409 run the model as a user does, with its script batch/UpdateAll.cmd (the copy in the project folder of the test),
    # which runs every step in a GeoDmsRun of its own, skips what is complete and writes its logs and status file to batch_log in the
    # project folder of the test. GEODMS_EXE points it at the engine under test. The settings that a test changes are environment
    # variables GEODMS_Overridable_Test_<name> of ConfigSettings/Overridable, because the script gives only its own -set settings to
    # GeoDMS, and an argument with a comma does not survive the command line of the harness. The script is a cmd script, so these
    # tests run on Windows only.
    _nm_updateall = f"{regression_test_paths["projectsDir"]}/NetworkModel_RegressieTest_v2/batch/UpdateAll.cmd"
    _nm_test_keys = ("GEODMS_Overridable_NetworkModel_Dir", "GEODMS_Overridable_NetworkModel_PrivDir", "GEODMS_DIRECTORIES_LOCALDATAPROJDIR",
                     "GEODMS_Overridable_Test_Province", "GEODMS_Overridable_Test_NrMoments", "GEODMS_Overridable_Test_Id", "GEODMS_Overridable_Test_Set",
                     "GEODMS_Overridable_Test_OD_Origin", "GEODMS_Overridable_Test_OD_Destination", "GEODMS_Overridable_Test_OD_DepartureTime",
                     "GEODMS_Overridable_Test_OD_MergeCriteria", "GEODMS_Overridable_Test_MinimiseCriteria", "GEODMS_Overridable_Test_ChainParetoTimeEpsilon",
                     "GEODMS_Overridable_Test_CarFrontEpsilon", "GEODMS_Overridable_Test_CarTD_Search", "GEODMS_Overridable_Test_MaxStopBlockSize",
                     "GEODMS_Overridable_Test_ParetoLegs_R", "GEODMS_Overridable_Test_OriginStopsOnly", "GEODMS_Overridable_RunComponent",
                     "GEODMS_Overridable_Variant", "GEODMS_Overridable_Orgset", "GEODMS_Overridable_Destset", "GEODMS_EXE")

    def _updateall_chain(test, projdir_name, settings, steps):
        """steps: (row name, 'updateall' and its arguments, or 'geodms' and the requested items, settings of this step, folders to remove first)."""
        saved = {k: regression_test_paths.get(k) for k in _nm_test_keys}
        alt = local_machine_parameters["RegressionTestsAltSourceDataDir"]
        projdir = f"{local_machine_parameters["LocalDataDirRegression"]}/{projdir_name}"
        cfg = f"{regression_test_paths["projectsDir"]}/NetworkModel_RegressieTest_v2/cfg/main.dms"
        base = {
            "GEODMS_Overridable_NetworkModel_Dir":     os.environ.get("GEODMS_Overridable_NetworkModel_Dir", f"{alt}/NetworkModel{_MMD_DATA_SUFFIX}"),
            "GEODMS_Overridable_NetworkModel_PrivDir": os.environ.get("GEODMS_Overridable_NetworkModel_PrivDir", f"{alt}/NetworkModel_priv{_MMD_DATA_SUFFIX}"),
            "GEODMS_DIRECTORIES_LOCALDATAPROJDIR":     projdir,
            "GEODMS_Overridable_Test_Province":        "Utrecht",
            "GEODMS_Overridable_Test_Id":              test,
            "GEODMS_EXE":                              os.path.normpath(geodms_paths["GeoDmsRunPath"].replace('"', "")),
        }
        for name, kind, what, step_settings, clean in steps:
            for k in _nm_test_keys:
                regression_test_paths.pop(k, None)
            regression_test_paths.update(base)
            regression_test_paths.update(settings)
            regression_test_paths.update(step_settings)
            env = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
            if kind == "updateall":
                cmd = f"\"{_nm_updateall}\" {what}"
            elif kind == "python":
                cmd = f"\"{Path(sys.executable).as_posix()}\" \"{Path(__file__).resolve().parent.as_posix()}/network_tests.py\" {what}"
            else:
                cmd = f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/{name}.txt /{MT1} /{MT2} /{MT3} {SP}{cfg} {what}"
            regression.add_exp(exps, name=f"{result_folder_name}__{name}", cmd=cmd, exp_fldr=f"{result_paths["results_folder"]}", env=env,
                               log_fn=f"{result_paths["results_log_folder"]}/{name}.txt" if kind == "geodms" else None, pre_clean=list(clean))
        for k, v in saved.items():
            if v is None:
                regression_test_paths.pop(k, None)
            else:
                regression_test_paths[k] = v

    # t408: one OD pair (ModelParameters OD_Origin, OD_Destination, OD_DepartureTime: from Wijk 02 of Amersfoort to the
    # Wijk Binnenstad of Utrecht at 07:00, a pair with train options in every public transport component and ten car routes in
    # the output of t407) with eight sets of settings, A to H. Each set is a call of UpdateAll.cmd all -variant all,
    # which calculates only what the set changes against the caches of the sets before it (their signatures differ), and a GeoDmsRun
    # that writes the options of the pair in all 13 outputs to t408_<set>_options.csv; batch/network_tests.py compares the sets and
    # writes the measurement. A is the base, each other set changes one setting (README.md of the copy, and network_tests.py).
    _t408_base = {"GEODMS_Overridable_Test_OD_Origin": "WK030702", "GEODMS_Overridable_Test_OD_Destination": "WK034406",
                  "GEODMS_Overridable_Test_OD_DepartureTime": "07:00", "GEODMS_Overridable_Test_NrMoments": "1",
                  "GEODMS_Overridable_Test_OD_MergeCriteria": "Price,Time,Car,Bike"}
    _t408_sets = [
        ("A", {}, ""),
        ("B", {"GEODMS_Overridable_Test_OD_MergeCriteria": "Price,Time"}, ""),
        ("C", {"GEODMS_Overridable_Test_OD_MergeCriteria": "Time"}, ""),
        ("D", {"GEODMS_Overridable_Test_MinimiseCriteria": "Time"}, ""),
        ("E", {"GEODMS_Overridable_Test_ChainParetoTimeEpsilon": "0", "GEODMS_Overridable_Test_CarFrontEpsilon": "0"}, ""),
        ("F", {"GEODMS_Overridable_Test_CarTD_Search": "scalar"}, ""),
        # The size of a stop block is not in the signature of the chain cache, so G gets an OutputLabel of its own: its output would
        # otherwise land in the folders of A, which the script then finds complete.
        ("G", {"GEODMS_Overridable_Test_MaxStopBlockSize": "52"}, " -set OutputLabel b2025_blk52"),
        ("H", {"GEODMS_Overridable_Test_ParetoLegs_R": "FALSE"}, ""),
    ]
    def _t408_steps():
        steps = []
        for i, (s, delta, args) in enumerate(_t408_sets, 1):
            st = dict(delta, GEODMS_Overridable_Test_Set=s)
            # The first set clears the whole project folder, so every round starts from the source data.
            steps.append((f"t408_{i}_1_ODPair_{s}_UpdateAll", "updateall", f"all -variant all{args}", st,
                          [f"{local_machine_parameters["LocalDataDirRegression"]}/NetworkModel_RegressieTest_v2_odpair"] if i == 1 else []))
            steps.append((f"t408_{i}_2_ODPair_{s}_Options", "geodms", "/t406_NetworkModel/t408_ODPair/Write", st,
                          [f"{result_paths["results_folder"]}/result/t408_{s}_options.csv"]))
        steps.append(("t408_9_ODPair_Results", "python", f"t408 \"{result_paths["results_folder"]}/result\"", {}, []))
        return steps

    # t409 (heavy tier): the whole model for all Wijk areas of the country (Orgset and Destset Wijk), with the chains from all stops
    # (PT_Chains_OriginStopsOnly FALSE, as in production), for one departure moment, 07:00 of the morning: first the source caches,
    # then UpdateAll.cmd all -variant all, which makes the six components and the seven merges, then the same call once more, which
    # must find everything complete and calculate nothing, and then the measurement of t406, which for t409 also counts the steps
    # of the second call (RegressionTest.dms, SecondCall). The source step names a merge variant: without one the settings check
    # of UpdateAll.cmd judges the variant of ModelParameters, which has pre-transport types and no post-transport type, and stops.
    # The source caches do not depend on the variant.
    _t409_settings = {"GEODMS_Overridable_Test_NrMoments": "1", "GEODMS_Overridable_Test_OriginStopsOnly": "FALSE"}
    _t409_area = "-set Orgset Wijk -set Destset Wijk"
    def _t409_steps():
        projdir = f"{local_machine_parameters["LocalDataDirRegression"]}/NetworkModel_RegressieTest_v2_country"
        return [
            ("t409_1_Country_Sources",     "updateall", f"sources -variant WW__W_PT_W {_t409_area}", {}, [projdir]),
            ("t409_2_Country_UpdateAll",   "updateall", f"all -variant all {_t409_area}", {}, []),
            ("t409_3_Country_SecondCall",  "updateall", f"all -variant all {_t409_area}", {}, []),
            ("t409_8_NetworkModel_Results", "geodms",   "/t406_NetworkModel/result_json",
             {"GEODMS_Overridable_Orgset": "Wijk", "GEODMS_Overridable_Destset": "Wijk", "GEODMS_Overridable_RunComponent": "W_PT_W"}, []),
        ]

    if not _vm or tuple(int(g) for g in _vm.groups()) >= _NETWORKMODEL_MIN_VERSION:
        _network_chain("t406", "NetworkModel_RegressieTest_v2", os.environ.get("GEODMS_Overridable_Test_NrMoments", "4"))
        # t407: two departure moments, 07:00 and 07:15 (since 24 December 2026; one before), in the project folder it always had.
        _network_chain("t407", "NetworkModel_RegressieTest_v2_1moment", "2")
        if not geodms_paths.get("GeoDmsRunPrefix"):
            _updateall_chain("t408", "NetworkModel_RegressieTest_v2_odpair", _t408_base, _t408_steps())
            _updateall_chain("t409", "NetworkModel_RegressieTest_v2_country", _t409_settings, _t409_steps())

    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/2UP"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t710 — 2UP-model (mondiaal urbanisatiemodel): indicator-results, zonder calcache.
    regression.add_exp(exps, name=f"{result_folder_name}__t710_2UP", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t710_2UP.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["TwoUPRunPath"]} test_2UP_indicator_results/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t710_2UP.txt")
    
    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/2BURP"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t720 — 2BURP-model: indicator-results regressietest.
    regression.add_exp(exps, name=f"{result_folder_name}__t720_2BURP", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t720_2BURP.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["TwoBURPRunPath"]} t720_2BURP_indicator_results/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t720_2BURP.txt")
    
    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/100m_DynaPop"
    regression_test_paths["GEODMS_Overridable_SourceDataProjDir"] = f"{local_machine_parameters["GEODMS_OVERRIDABLE_RegressionTestsSourceDataDir"]}"
    #regression_test_paths["GEODMS_Overridable_RunRegions"] = "JrcRegion"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t810 — ValLuisa/100m_DynaPop (EuClueScanner): LandUse & bevolking Tsjechië 2050 op 100m.
    # TWEETRAPS (als t405/t641): stap 1 'compute' draait het model + schrijft de result-tifs
    # (WriteResultTifs -> make_calculated, gdalwrite.grid); stap 2 'indicator' leest die tifs
    # terug (calculated) en vergelijkt -> result_json. Eén rapportrij: de indicator-stap
    # (store_results=False) schrijft de json onder de naam van de compute-rij (t810_ValLuisa),
    # die de zware modelduur draagt. Her-beoordelen tegen een gewijzigde ref = alleen stap 2.
    regression.add_exp(exps, name=f"{result_folder_name}__t810_ValLuisa", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t810_ValLuisa.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["DynaPopPath"]} t810_ValLuisa_Czech_LU_POP/WriteResultTifs", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t810_ValLuisa.txt")
    regression.add_exp(exps, name=f"{result_folder_name}__t810_ValLuisa_indicator", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t810_ValLuisa_indicator.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["DynaPopPath"]} t810_ValLuisa_Czech_LU_POP/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t810_ValLuisa_indicator.txt", store_results=False)
    
    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/Cusa"
    env_vars = regression.get_full_regression_test_environment_string(local_machine_parameters, geodms_paths, regression_test_paths, result_paths)
    # t910 — Cusa2 Afrika-model (geodms_africa_cusa2): indicator-results regressietest.
    regression.add_exp(exps, name=f"{result_folder_name}__t910_Cusa2_Africa", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t910_Cusa2_Africa.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["CusaRunPath"]} t910_cusa2_Africa_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t910_Cusa2_Africa.txt")


    regression_test_paths["GEODMS_DIRECTORIES_LOCALDATAPROJDIR"] = f"{local_machine_parameters["LocalDataDirRegression"]}/gui"
    # t1630 — GUI-robuustheidstest: klap SourceData/Claims/ReadData van RSLight_2020 volledig
    #         uit (items worden rood door onbereikbare RSL-data — dat is verwacht) en check dat
    #         de GUI dit overleeft; het gescoorde resultaat is een classificatie-labelcheck.
    #         (Mantis #887/#1429, gearchiveerd)
    regression.add_exp(exps, name=f"{result_folder_name}__t1630_expandtest", cmd=f"{geodms_paths["GeoDmsGuiQtPath"]} /L{result_paths["results_log_folder"]}/t1630_expandtest.txt /T{regression_test_paths["TstDir"]}/dmsscript/RSLight_2020_expand_{MT1}{MT2}.dmsscript /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["RSLight_2020Path"]} t1630_expandtest_{MT1}{MT2}", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t1630_expandtest.txt")
    # t1640 — GUI: vergelijk detailpagina value-info op aggregaties met opgenomen referentie (14.5.0). (Mantis #1434, gearchiveerd)
    regression.add_exp(exps, name=f"{result_folder_name}__t1640_value_info", cmd=f"{geodms_paths["GeoDmsGuiQtPath"]} /L{result_paths["results_log_folder"]}/t1640_value_info.txt /T{regression_test_paths["TstDir"]}/dmsscript/value_info.dmsscript /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["OperatorPath"]} t1640_value_info", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t1640_value_info.txt")
    # t1642 — GUI: vergelijk detailpagina statistics/value-info met group-by op geometrie. (Mantis #1438, gearchiveerd)
    # The script saves the two value-info pages (City grouped by region, City/inhabitants) with
    # SaveValueInfo; from 20.10.0 on (GeoDMS 176980a46) that writes the page text and the pages
    # are compared with the reference recorded from 20.20.0.m (TestReferenceFiles/t1642/v20100,
    # one file per page, same names as the script writes -- a later format change gets its own
    # epoch folder). Before 20.10.0 the GUI writes an EMPTY file by construction (SaveValueInfo
    # and SaveDetailPage are both stubs), so there is nothing to compare and the report marks the
    # cell as "only the GUI's survival checked" (_LIMITED_CHECK_NOTE in regression.py).
    _t1642_out = f"{local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]}/regression/t1642_value_info_group_by"
    _t1642_cmp = None
    if _vm and tuple(int(g) for g in _vm.groups()) >= (20, 10, 0):
        _t1642_cmp = (f"{regression_test_paths["TestRefDir"]}/t1642/v20100/t1642_value_info_group_by*.txt", f"{_t1642_out}/t1642_value_info_group_by*.txt")
    regression.add_exp(exps, name=f"{result_folder_name}__t1642_value_info_group_by", cmd=f"{geodms_paths["GeoDmsGuiQtPath"]} /L{result_paths["results_log_folder"]}/t1642_value_info_group_by.txt /T{regression_test_paths["TstDir"]}/dmsscript/value_info_group_by.dmsscript /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["MicroTstPath"]} t1642_value_info_group_by", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t1642_value_info_group_by.txt", file_comparison=_t1642_cmp, pre_clean=[f"{_t1642_out}/t1642_value_info_group_by.txt", f"{_t1642_out}/t1642_value_info_group_by_inh.txt"])

    # t1742 — command-line @statistics op de Operator-config (/Arithmetics/UnTiled/add/attr);
    #         vergelijk gegenereerde HTML met TestReferenceFiles/t1742/Statistics_AUAA.html.
    generated_statfile = f"{local_machine_parameters["tmpFileDir"]}/t1742_command_statistics_stat.html"
    # Pre-18 @statistics output has no thousand-separators ("1105" vs "1,105") and echoes
    # the requested path casing ("add/attr" vs the canonical "add/Attr"); the statistics
    # themselves are identical. Use a version-specific reference for major < 18 (the
    # _tm_v19 pattern, as for t2000). These builds also load operator_pre1810.dms.
    # Reference epoch depends on the @statistics output format:
    #   major < 18             -> _tm_v17 (no thousand-sep, echoed path casing; pre-1810 config)
    #   18 <= v < 20.7         -> ""       (thousand-sep, canonical casing; long-standing reference)
    #   20.7 <= v < 20.10      -> _v2070   (adds an "Item name <path>" clipboard row; #1149 / 871a9b59)
    #   20.10 <= v < 20.19     -> _v20100  (ValuesType spelled canonical lowercase: "Float32" -> "float32")
    #   v >= 20.19 (and local) -> _v20190  (the item path is spelled in the engine's canonical case)
    #
    # The _v20190 epoch is GeoDMS 67c88835 (#1161), which re-cased the engine's own interned
    # names to lower case: `attrID("Attr")` -> `("attr")` and its siblings. The name table is
    # case-folded and the engine's literals are interned before any configuration is read, so
    # the engine's spelling is the canonical one for every name that folds onto it. The item
    # here is configured as `attr` (Arithmetics.dms), so up to 20.18 the engine reported it
    # under its OWN spelling `Attr` and now reports the configured one: the header and the
    # "Item name" clipboard row read `/Arithmetics/UnTiled/add/attr`. Measured on the released
    # 20.19.1: those two lines are the ONLY difference against the _v20100 reference, every
    # statistic is identical. See GeoDMS wiki "Tree item name" for the rule and for the same
    # canonicalisation in written column names.
    _t1742_parts = version.split(".")
    _t1742_maj = _t1742_parts[0]
    _t1742_min = _t1742_parts[1] if len(_t1742_parts) > 1 else ""
    if _t1742_maj.isdigit() and int(_t1742_maj) < 18:
        _t1742_suffix = "_tm_v17"
    elif _t1742_maj.isdigit() and (int(_t1742_maj), int(_t1742_min) if _t1742_min.isdigit() else 0) < (20, 7):
        _t1742_suffix = ""
    elif _t1742_maj.isdigit() and (int(_t1742_maj), int(_t1742_min) if _t1742_min.isdigit() else 0) < (20, 10):
        _t1742_suffix = "_v2070"
    elif _t1742_maj.isdigit() and (int(_t1742_maj), int(_t1742_min) if _t1742_min.isdigit() else 0) < (20, 19):
        _t1742_suffix = "_v20100"
    else:
        # v >= 20.19, or a non-numeric pseudo-version ("local") built from current source
        _t1742_suffix = "_v20190"
    reference_statfile = f"{regression_test_paths["TestRefDir"]}/t1742/Statistics_AUAA{_t1742_suffix}.html"
    regression.add_exp(exps, name=f"{result_folder_name}__t1742_command_statistics", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t1742_command_statistics.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["OperatorPath"]} @statistics /Arithmetics/UnTiled/add/attr @file {generated_statfile}", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t1742_command_statistics.txt", file_comparison=(reference_statfile, generated_statfile))
    
    # t2000 — Hestia-development (model-hestia-development.main_18_0_4): hWP_asl family of
    #         connection indicators (hWP_asl / A_asl / eWP_asl / gebiedsoptie_nieuw per
    #         zichtjaar) compared in-engine to the 17.4.6 reference (references.json:t2000).
    #         Replaces the old @statistics-HTML-page file comparison with a real measurement
    #         (HestiaRun/t2000_hestia_test/result_json). Still RAM-heavy (~73 GB working set).
    regression.add_exp(exps, name=f"{result_folder_name}__t2000_hestia_hWP_asl_statistics", cmd=f"{geodms_paths["GeoDmsRunPath"]} /L{result_paths["results_log_folder"]}/t2000_hestia_hWP_asl_statistics.txt /{MT1} /{MT2} /{MT3} {SP}{regression_test_paths["HestiaDevelopment"]} t2000_hestia_test/result_json", exp_fldr=f"{result_paths["results_folder"]}", env=env_vars, log_fn=f"{result_paths["results_log_folder"]}/t2000_hestia_hWP_asl_statistics.txt")
    return exps

_RELEASE_CACHE_FILENAME = "github_release_versions.json"

def _github_release_versions(cache_dir:str):
    """Return the set of full-release versions ('major.minor.patch') of
    github.com/ObjectVision/GeoDMS (pre-releases and drafts excluded), or
    None when neither the GitHub API nor a previously cached list is
    available. The list is cached in cache_dir so offline runs keep
    filtering consistently."""
    cache = Path(cache_dir) / _RELEASE_CACHE_FILENAME
    versions = None
    try:
        import urllib.request
        req = urllib.request.Request(
            "https://api.github.com/repos/ObjectVision/GeoDMS/releases?per_page=100",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "GeoDMS-Test-regression"})
        with urllib.request.urlopen(req, timeout=10) as f:
            releases = json.load(f)
        # tag_name comes as v20.1.0 / v19.0.0.b / v17.9.5b -> keep the numeric triple
        versions = sorted({m.group(1) for r in releases
                           if not r.get("prerelease") and not r.get("draft")
                           for m in [re.match(r"v?(\d+\.\d+\.\d+)", r.get("tag_name", ""))] if m})
        cache.parent.mkdir(parents=True, exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(versions, f)
    except Exception as e:
        if cache.exists():
            print(f"[report filter] GitHub releases not reachable ({e}); using cached list {cache}")
            with open(cache, "r", encoding="utf-8") as f:
                versions = json.load(f)
        else:
            print(f"[report filter] GitHub releases not reachable ({e}) and no cache; report will show all versions")
    return set(versions) if versions is not None else None

def restrict_report_to_releases(display_version:str, tmp_file_dir:str):
    """Monkeypatch regression.get_valid_result_folders so the comparison
    report only gets columns for full GitHub releases plus the version under
    test. Result folders of pre-releases / retracted / intermediate versions
    stay on disk but are no longer shown."""
    releases = _github_release_versions(tmp_file_dir)
    if releases is None:
        return
    keep = set(releases)
    current = re.match(r"(\d+\.\d+\.\d+)", display_version)
    if current:
        keep.add(current.group(1))
    original_get_valid_result_folders = regression.get_valid_result_folders
    def _only_release_folders(version, result_paths):
        folders = original_get_valid_result_folders(version, result_paths)
        kept = [f for f in folders if regression.get_semantic_version_from_folder_name(f) in keep]
        dropped = len(folders) - len(kept)
        if dropped:
            print(f"[report filter] {dropped} result folder(s) of non-release versions hidden from the report (ReportOnlyReleases=false shows them again)")
        return kept
    regression.get_valid_result_folders = _only_release_folders

def isolate_local_data_dir_per_run(local_machine_parameters:dict, run_id:str) -> str:
    """Re-root LocalDataDir at <LocalDataDir>/runs/<run_id> for this round.

    Every intermediate a run produces hangs off LocalDataDir: the harness-driven
    `regression/<project>` trees (GEODMS_DIRECTORIES_LOCALDATAPROJDIR) and the
    config-written project dirs (NetworkModel_PBL_Regressietest,
    rsopen_regressietest_v2025h2_wlb, ...). Sharing them between flavours or
    versions means a later round silently reuses results the previous one
    computed -- a .l round then reports on .m-computed data and a genuine
    flavour regression can pass unnoticed. Per-run roots make each round compute
    its own intermediates.

    NOT affected: the result/report history, which lives under ResultsBaseDir
    (a separate setting) and must survive across rounds for the comparison
    columns -- that is exactly the "final test results" a new round must keep.
    """
    base = local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"].rstrip("/")
    if base.endswith(f"/runs/{run_id}"):
        run_root = base  # already re-rooted (idempotent: never nest runs/<id>/runs/<id>)
    else:
        run_root = f"{base}/runs/{run_id}"
    local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"] = run_root
    # keep the derived members in sync with the new root (see get_local_machine_parameters)
    local_machine_parameters["LocalDataDirRegression"] = f"{run_root}/regression"
    local_machine_parameters["tmpFileDir"] = f"{local_machine_parameters["LocalDataDirRegression"]}/log"
    os.makedirs(local_machine_parameters["tmpFileDir"], exist_ok=True)
    return run_root

def clean_run_intermediates(run_root:str, base_local_data_dir:str):
    """Wipe one round's intermediates tree before the round starts.

    Only this run's own root is removed; sibling runs (another flavour or
    version, possibly running in parallel) and the result/report history are
    untouched. The guards below refuse to delete anything that is not a
    <LocalDataDir>/runs/<run_id> path, so a mis-derived root can never take out
    C:/LocalData itself.
    """
    base = base_local_data_dir.rstrip("/")
    expected_parent = f"{base}/runs"
    if not run_root.startswith(f"{expected_parent}/") or run_root.count("/") < 2:
        print(f"[clean] REFUSED: {run_root} is not a per-run root under {expected_parent} -- nothing removed")
        return
    if not os.path.isdir(run_root):
        return
    print(f"[clean] removing intermediates of the previous round: {run_root}")
    shutil.rmtree(run_root, ignore_errors=True)
    os.makedirs(run_root, exist_ok=True)

def remove_local_data_dir_regression(local_data_regression_folder:str):
    files = glob.glob(local_data_regression_folder+"/*")
    for f in files:
        if os.path.isfile(f):
            os.remove(f)
        else:
            shutil.rmtree(f)
    return

# Workaround for https://github.com/ObjectVision/GeoDMS/issues/1101 — the
# 20.0.0 GeoDMS binary cannot overwrite existing .dmsdata files whose names
# contain non-ASCII characters (e.g. `_β`). Wipe the known-affected .fss
# folders before each run so each test starts with fresh-create semantics.
_ISSUE_1101_AFFECTED_FSS = [
    "RSopen_RegressieTest_v2025/BaseData/Vastgoed/Verblijfsrecreatie/Provincie/Betas_Objecten_Nederland.fss",
]

def workaround_issue_1101(local_data_dir_regression:str):
    for rel in _ISSUE_1101_AFFECTED_FSS:
        path = f"{local_data_dir_regression}/{rel}"
        if not os.path.isdir(path):
            continue
        for f in glob.glob(f"{path}/*"):
            try:
                os.remove(f) if os.path.isfile(f) else shutil.rmtree(f)
            except OSError as e:
                print(f"[1101 workaround] could not remove {f}: {e}")
        print(f"[1101 workaround] cleaned: {path}")
    return

_FLAVOR_RE = re.compile(r'^(\d+(?:\.\d+)+)([a-z])$')

# Windows absolute paths anywhere in a string. The "preceded by" alternation
# avoids URL false positives (`https://` — where `s` is part of a multi-letter
# scheme name) while still matching switch-attached paths (`/LC:/foo` — where
# `C` is preceded by `/L`, i.e. a slash + a single switch-letter). Drive
# letters used in actual cmds are always exactly one letter.
_WIN_PATH_RE = re.compile(r"(^|[\s;=\"']|/[A-Za-z])([A-Za-z]):[/\\]([^\s;\"']*)")

def to_wsl_path(s:str) -> str:
    """Translate every Windows absolute path in `s` to its WSL `/mnt/<letter>/…`
    equivalent. Non-path tokens, env-var names, switches like `/S1`, and the
    `wsl --` prefix all pass through unchanged.

    Examples:
        "C:/dev/tst"                          -> "/mnt/c/dev/tst"
        "F:\\\\SourceData\\\\BAG20"           -> "/mnt/f/SourceData/BAG20"
        "wsl -- /opt/.../GeoDmsRun /LC:/log.txt /S1 C:/cfg/x.dms target"
            -> "wsl -- /opt/.../GeoDmsRun /L/mnt/c/log.txt /S1 /mnt/c/cfg/x.dms target"
        "https://example.com/page"            -> unchanged (URL scheme not a drive)
    """
    def repl(m):
        prefix = m.group(1) or ''
        letter = m.group(2).lower()
        rest = m.group(3).replace(chr(92), '/')
        return f"{prefix}/mnt/{letter}/{rest}"
    return _WIN_PATH_RE.sub(repl, s)

def _display_version_with_flavor_dot(version:str) -> str:
    """Make sure the display-version inserts a dot before any one-letter
    flavor suffix (m / c / l / …) so the folder name later splits cleanly
    on `_` into [major, minor, patch, flavor, arch, …].

    `20.0.0c` -> `20.0.0.c`     # split-on-`_` gives [20, 0, 0, c, …]
    `20.0.0`  -> `20.0.0`       # no flavor letter, unchanged
    `local`   -> `local`        # not numeric, unchanged

    Without this, `20.0.0c` produces folder `20_0_0c_x64_…` which
    `parse_folder_name` reads as patch=`0c`, no flavor, breaking the
    report's column lookup for that run.
    """
    m = _FLAVOR_RE.match(version)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    return version

def get_geodms_paths(version:str) -> dict:
    assert(version)
    s = _load_local_settings()
    geodms_paths = {}
    geodms_paths["GeoDmsPlatform"] = "x64"
    # version="local" / "local-<flavor>" resolves to a working-copy build via
    # LocalBuilds (see _resolve_local_build). Any other value resolves to an
    # installed GeoDms{version} under %ProgramFiles%/ObjectVision/.
    local_spec = _resolve_local_build(version, s)
    if local_spec is not None:
        geodms_paths["GeoDmsPath"] = f"\"{local_spec["BinDir"]}\""
        numeric_version = _read_local_geodms_version(Path(s["ProfilerDir"]).parent)
        suffix = local_spec["Suffix"]
        geodms_paths["GeoDmsDisplayVersion"] = f"{numeric_version}.{suffix}" if suffix else numeric_version
        geodms_paths["GeoDmsRunPrefix"] = local_spec["RunPrefix"]
        geodms_paths["GeoDmsExeSuffix"] = local_spec["ExeSuffix"]
        geodms_paths["GeoDmsLocalFlavor"] = local_spec["Flavor"]
    else:
        # Canonicalise the user-supplied version to the dotted form the
        # rest of the pipeline expects (folder name parser splits on `_`
        # into [major, minor, patch, flavor, arch, …], install dirs are
        # named GeoDms<ver>.<flavor>, etc.). Accepts either form on the
        # CLI: `-version 20.0.0.l` (canonical) or `-version 20.0.0l`
        # (compact, kept as a courtesy).
        canonical = _display_version_with_flavor_dot(version)
        if canonical.endswith(".l"):
            # Linux flavor installed via .deb (nsi/CreateLinuxSetup.sh) at
            # /opt/ObjectVision/GeoDms<canonical>. Invoked via `wsl --` so
            # the rest of the test command (paths, env vars, args) is
            # forwarded into the WSL distro.
            geodms_paths["GeoDmsPath"] = f"/opt/ObjectVision/GeoDms{canonical}"
            geodms_paths["GeoDmsDisplayVersion"] = canonical
            geodms_paths["GeoDmsRunPrefix"] = "wsl --"
            geodms_paths["GeoDmsExeSuffix"] = ""
            geodms_paths["GeoDmsLocalFlavor"] = "linux-release"
        else:
            geodms_paths["GeoDmsPath"] = f"\"{os.path.expandvars(f"%ProgramFiles%/ObjectVision/GeoDms{canonical}")}\""
            geodms_paths["GeoDmsDisplayVersion"] = canonical
            geodms_paths["GeoDmsRunPrefix"] = ""
            geodms_paths["GeoDmsExeSuffix"] = ".exe"
            geodms_paths["GeoDmsLocalFlavor"] = ""
    # Report-generation scripts (profiler.py + regression.py) are bundled with
    # this test harness in batch/generic/ and version-controlled here, so a test
    # machine only needs [this repo] + [installed GeoDms versions] — not the
    # GeoDMS source tree. (They also ship inside each GeoDms install and live in
    # the GeoDMS repo's profiler/, but full.py uses its own bundled copy.)
    report_scripts_dir = str(Path(__file__).resolve().parent / "generic").replace("\\", "/")
    geodms_paths["GeoDmsProfilerPath"] = f"{report_scripts_dir}/profiler.py"
    geodms_paths["GeoDmsRegressionPath"] = f"{report_scripts_dir}/regression.py"
    exe = geodms_paths["GeoDmsExeSuffix"]
    # If a RunPrefix is set (e.g. "wsl --" for linux-release flavors), prepend
    # it so any consumer that just builds f"{GeoDmsRunPath} <args>" actually
    # invokes the binary through WSL rather than as a direct Windows process.
    prefix = geodms_paths["GeoDmsRunPrefix"]
    prefix_str = f"{prefix} " if prefix else ""
    geodms_paths["GeoDmsRunPath"] = f"{prefix_str}{geodms_paths["GeoDmsPath"]}/GeoDmsRun{exe}"
    geodms_paths["GeoDmsGuiQtPath"] = f"{prefix_str}{geodms_paths["GeoDmsPath"]}/GeoDmsGuiQt{exe}"
    return geodms_paths

def run_full_regression_test(version:str="20.0.1.m", MT1="S1", MT2="S2", MT3="S3"):
    parser = argparse.ArgumentParser()
    parser.add_argument("-version", help="Geodms version ie: 17.4.6")
    parser.add_argument("-MT1", help="Multithreading 1: S1 or C1")
    parser.add_argument("-MT2", help="Multithreading 2: S2 or C2")
    parser.add_argument("-MT3", help="Multithreading 3: S3 or C3")
    parser.add_argument(
        "-sp",
        action="store_true",
        help=(
            "Run GeoDmsRun with /SP (PerformanceLogging, GeoDMS 20.16.0 and later). "
            "Off by default. Turned on, GeoDMS measures and reports the cost and "
            "footprint of each operation under the 'performance' message category -- "
            "every operator run, scheduled calculation and storage read -- plus the "
            "memory diagnostics on the same gate: the huge-allocation lines, the "
            "periodic live-memory census and the end-of-run allocation histogram. "
            "All of it goes to the log, and nothing in this harness reads it, while "
            "it costs real time on the operation-dense tests (GeoDMS issue #1203)."
        ),
    )
    parser.add_argument(
        "-tests",
        help=(
            "Comma-separated test-name substrings to run. Substring is matched "
            "against the full experiment name. Examples: '-tests t060' runs only "
            "the t060_ test; '-tests t060,t301' runs both; '-tests t06' runs all "
            "t06* (t060, t061, ...). Omit to run the full suite."
        ),
    )
    parser.add_argument(
        "-all-versions",
        dest="all_versions",
        action="store_true",
        help=(
            "Show every historical result folder as a report column, including "
            "pre-releases and intermediate versions. Default: only full GitHub "
            "releases plus the version under test (see also ReportOnlyReleases "
            "in local_settings.json)."
        ),
    )
    parser.add_argument(
        "-linux-gui",
        dest="linux_gui",
        action="store_true",
        help=(
            "Run the GeoDmsGuiQt GUI tests (t1630/t1640/t1642) on the .l (linux) "
            "flavor too. Off by default because GUI tests hang and wedge WSL when "
            "Qt6 is missing; only pass this once Qt6 + a WSLg display are present."
        ),
    )
    parser.add_argument(
        "-no-gui",
        dest="no_gui",
        action="store_true",
        help=(
            "Skip the GeoDmsGuiQt GUI tests (t1630/t1640/t1642) on ANY flavor. "
            "Use for older builds whose GUI binary crashes on the current test "
            "scripts (OS structured exception + modal crash dialog). On .l the GUI "
            "tests are already skipped unless -linux-gui is set; this is the "
            "Windows / cross-flavor opt-out."
        ),
    )
    parser.add_argument(
        "-report-only",
        dest="report_only",
        action="store_true",
        help=(
            "Skip running any experiments; just (re)generate the HTML report "
            "from the result folders already in ResultsBaseDir. Use after a run "
            "was interrupted before the report step, or after editing the report "
            "renderer, to refresh the report without re-running the suite."
        ),
    )
    parser.add_argument(
        "-heavy",
        action="store_true",
        help=(
            "Also run the heavy tier (_HEAVY_TESTS: t641 and t643, national RSopen, "
            "hours each and ~250 GB of commit; t406 and t409, the network model with "
            "four departure moments and for the whole country; sets E, G and H of "
            "t408, the OD pair). Off by default so that a standard "
            "round stays short enough to run after every build; run it for instance "
            "monthly. A -tests filter that names a heavy test runs it without -heavy."
        ),
    )
    parser.add_argument(
        "-resume",
        action="store_true",
        help=(
            "Continue an interrupted round instead of restarting it: keep this "
            "round's intermediates (both the per-run /mnt/c root and the .l ext4 "
            "projdir) instead of wiping them at round start. Tests whose .bin is "
            "already stored are skipped as always, but the store_results=False "
            "indicator steps always re-run -- and they read back what their "
            "(skipped) compute step wrote. Without -resume those inputs are gone "
            "and every one of them has to recompute the model first. Only pass it "
            "when continuing the SAME version: a fresh round must wipe, or it "
            "silently measures the previous round's leftovers."
        ),
    )
    args = parser.parse_args()
    
    if args.version:
        version = args.version

    if args.MT1:
        MT1 = args.MT1
    if args.MT2:
        MT2 = args.MT2
    if args.MT3:
        MT3 = args.MT3

    # "/SP " or "/CP ". The off arm passes /CP rather than nothing on purpose.
    # PerformanceLogging is a per-machine registry DWORD under
    # HKCU\Software\ObjectVision\<ComputerName>\GeoDMS, which the GUI exposes as a
    # setting; /SP and /CP only override it for the session (SetPerformanceLogging
    # goes through RTC_SetCachedDWord, which updates the in-memory cache and never
    # writes the hive). So omitting the switch inherits whatever that machine has,
    # and on a machine where it is 1 the suite would silently pay the per-operation
    # estimate and report again and produce timings not comparable with any other
    # machine's. /CP pins it off for the run. Verified 2026-08-23 on OVSRV10, three
    # arms of t010: no switch -> 0 [performance] lines (its registry value is 0),
    # /SP -> 70,403, /CP -> 0.
    SP = "/SP " if args.sp else "/CP "

    print(version, MT1, MT2, MT3, "/SP" if args.sp else "(no /SP)")
    if args.sp:
        print("-sp: PerformanceLogging ON -- per-operation cost/footprint and the memory "
              "diagnostics are written to the log")

    local_machine_parameters = get_local_machine_parameters()
    geodms_paths = get_geodms_paths(version)
    import_module_from_path(geodms_paths["GeoDmsRegressionPath"])
    regression.import_module_from_path(geodms_paths["GeoDmsProfilerPath"])

    display_version = geodms_paths["GeoDmsDisplayVersion"]

    # Per-round intermediates: give this version+flavour its own LocalDataDir
    # (see isolate_local_data_dir_per_run). IsolateIntermediatesPerRun=false in
    # local_settings.json restores the old shared C:/LocalData layout.
    isolate = str(_load_local_settings().get("IsolateIntermediatesPerRun", True)).lower() not in ("false", "0", "no", "")
    if isolate:
        base_local_data_dir = local_machine_parameters["GEODMS_DIRECTORIES_LOCALDATADIR"]
        run_id = regression.get_result_folder_name(display_version, geodms_paths, MT1, MT2, MT3)
        # wipe BEFORE re-rooting, so the mkdir of the new root's log dir survives
        # -report-only touches no intermediates, so it must not wipe them either,
        # and neither may -resume: continuing a round means keeping what it computed.
        if not args.report_only and not args.resume:
            clean_run_intermediates(f"{base_local_data_dir.rstrip("/")}/runs/{run_id}", base_local_data_dir)
        elif args.resume:
            print(f"[clean] -resume: keeping the intermediates of "
                  f"{base_local_data_dir.rstrip("/")}/runs/{run_id}")
        run_root = isolate_local_data_dir_per_run(local_machine_parameters, run_id)
        print(f"[intermediates] this round computes into {run_root} (result history stays in ResultsBaseDir)")

    report_only_releases =str(_load_local_settings().get("ReportOnlyReleases", True)).lower() not in ("false", "0", "no", "")
    if report_only_releases and not args.all_versions:
        restrict_report_to_releases(display_version, local_machine_parameters["tmpFileDir"])
    # -all-versions also drops the "<= version under test" filter in
    # get_valid_result_folders, so EVERY result folder becomes a report column
    # (incl. versions newer than the one under test). Default: only <= target.
    regression.report_include_all_versions = bool(args.all_versions)

    regression_test_paths = get_regression_test_paths(local_machine_parameters)
    result_paths = regression.get_result_paths(geodms_paths, regression_test_paths, display_version, MT1, MT2, MT3)

    # Redirect result storage out of the working copy when ResultsBaseDir is set
    # (see _BUILT_IN_DEFAULTS / local_settings.json). This keeps the ~GB result
    # history and the HTML report in a shared location so multiple working
    # copies / users on this machine accumulate into one comparison set.
    results_base = _load_local_settings().get("ResultsBaseDir")
    if results_base:
        folder_name = regression.get_result_folder_name(display_version, geodms_paths, MT1, MT2, MT3)
        result_paths["results_base_folder"] = results_base
        result_paths["results_folder"] = f"{results_base}/{folder_name}"
        result_paths["results_log_folder"] = f"{result_paths["results_folder"]}/log"
        os.makedirs(result_paths["results_log_folder"], exist_ok=True)
    #remove_local_data_dir_regression(local_machine_parameters["LocalDataDirRegression"])
    #import_module_from_path(geodms_paths["GeoDmsProfilerPath"])

    # Report-only: skip building/running experiments entirely and just rebuild
    # the HTML report from the result folders already on disk. The report uses
    # the same release-filter + ResultsBaseDir setup as a real run, so the
    # output is identical to what a completed run would have produced.
    if args.report_only:
        print("-report-only: regenerating HTML report from existing result folders (no experiments run)")
        regression.collect_and_generate_test_results(display_version, result_paths)
        return

    # The GeoDmsRun command lines below embed the config paths unquoted, so a TstDir with a space
    # ("C:/Users/Jip Claassens/...") is split into two arguments: every experiment dies with
    # exit 2 within a second -- AFTER -tests has wiped the cached .bin files it meant to re-run
    # (2026-10-01: 19 results of 17.4.6 lost that way). Refuse up front; -report-only is fine.
    if " " in regression_test_paths["TstDir"]:
        sys.exit(f"TstDir '{regression_test_paths['TstDir']}' contains a space, which the unquoted "
                 "GeoDmsRun command lines cannot carry. Run from a space-free checkout (e.g. C:/dev/...).")

    regression.header_stuff_to_be_removed_in_future(local_machine_parameters, result_paths, MT1, MT2, MT3)
    operator_experiments = get_experiments(local_machine_parameters, geodms_paths, regression_test_paths, result_paths, display_version, MT1, MT2, MT3, SP)

    # The on-demand tests (_ON_DEMAND_TESTS) leave the run unless a -tests filter names them.
    requested = [t.strip() for t in args.tests.split(",") if t.strip()] if args.tests else []
    operator_experiments = [exp for exp in operator_experiments
                            if not any(f"__{t}" in exp.name and not any(t in f for f in requested) for t in _ON_DEMAND_TESTS)]
    # The heavy tier (_HEAVY_TESTS) likewise, unless -heavy asks for it.
    if not args.heavy:
        _skipped_heavy = sorted({t for exp in operator_experiments for t in _HEAVY_TESTS
                                 if f"__{t}" in exp.name and not any(t in f for f in requested)})
        operator_experiments = [exp for exp in operator_experiments
                                if not any(f"__{t}" in exp.name and not any(t in f for f in requested) for t in _HEAVY_TESTS)]
        if _skipped_heavy:
            print(f"[heavy] leaving out the heavy tier {', '.join(_skipped_heavy)}; pass -heavy to run it")

    # Optional test-name filter for fast iteration -- applied FIRST, so every block
    # below sees the tests that will actually run. This matters for the issue-1101
    # BaseData cleanups: they delete fss files that only t641_1 regenerates, which is
    # only safe when t641_1 is in the run. (Previously this filter ran last, so a
    # `-tests t641_2` run deleted the Betas_Objecten fss it needed as input and
    # failed 1.4h in with OpenForRead .../LockFile.fss ErrorCode 2.) The HTML report
    # still picks up cached results for the unselected tests. We also wipe the
    # matching .bin caches so the runner actually re-runs the targeted tests
    # (otherwise it skips them with "results are reused").
    if args.tests:
        filters = [t.strip() for t in args.tests.split(",") if t.strip()]
        filtered = [exp for exp in operator_experiments
                    if any(f in exp.name for f in filters)]
        if not filtered:
            print(f"-tests filter {filters} matched 0 experiments out of "
                  f"{len(operator_experiments)}; available names:", file=sys.stderr)
            for exp in operator_experiments:
                print(f"  {exp.name}", file=sys.stderr)
            sys.exit(2)
        print(f"-tests filter {filters} -> running {len(filtered)} of "
              f"{len(operator_experiments)} experiments:")
        wiped = 0
        for exp in filtered:
            print(f"  {exp.name}")
            cache = f"{result_paths['results_folder']}/bin/{exp.name}.bin"
            if os.path.exists(cache):
                os.remove(cache)
                wiped += 1
        if wiped:
            print(f"-tests: wiped {wiped} cached .bin file(s) to force re-run")
        operator_experiments = filtered

    # issue-1101 cleanup of the Windows-side projdir copy: ONLY when t641_1 runs and
    # will re-create the affected fss fresh. Without t641_1 in the run the cleanup
    # would just destroy the input of a later t641_2.
    if any("t641_1" in e.name for e in operator_experiments):
        workaround_issue_1101(local_machine_parameters["LocalDataDirRegression"])

    # -no-gui: drop the GeoDmsGuiQt GUI tests (t1630/t1640/t1642) on ANY flavor.
    # Older Windows builds crash GeoDmsGuiQt on the current test scripts (OS
    # structured exception, e.g. read at 0x38), and the modal crash dialog blocks
    # nothing but clutters the screen and needs manual dismissal. (.l skips GUI
    # separately for the Qt6 mismatch.)
    if args.no_gui:
        gui_exps = [e for e in operator_experiments if "GeoDmsGuiQt" in (e.command or "")]
        if gui_exps:
            print(f"-no-gui: skipping {len(gui_exps)} GUI test(s): "
                  + ", ".join(e.name.split('__', 1)[-1] for e in gui_exps))
            operator_experiments = [e for e in operator_experiments if "GeoDmsGuiQt" not in (e.command or "")]

    # Inject /SH (RSF_ShowThousandSeparator) on every flavor, right after the last /S<N>
    # multithreading flag. The reference files (t1742's statistics HTML, test_log strings) were
    # captured with the thousand separator on, and on Windows that flag is the running account's
    # registry setting, so a round under an account without it reported t1742 as "output differs"
    # (20.21.0.m and 20.21.1.m on OVSRV05, 2026-09-16 and -20) while the same build under another
    # account passed. On the command line the flag makes the output the same under every account
    # and every flavor; .l already got it here for the same reason.
    for exp in operator_experiments:
        cmd = exp.command or ""
        if " /SH " in cmd:
            continue
        for tail in (" /S3 ", " /S2 ", " /S1 "):
            if tail in cmd:
                exp.command = cmd.replace(tail, tail.rstrip() + " /SH ", 1)
                break

    # Linux-flavor path translation. The whole command line + every env var
    # value contains Windows-style paths (C:/…, F:/…); the WSL-side binary
    # needs them in /mnt/<letter>/… form. Translate both, and prepend a
    # `WSLENV=…` entry so wsl.exe forwards the (now POSIX-shaped) values
    # to the Linux distro. Without this every linux-flavor test fails
    # at the first I/O on the cfg path or log path.
    if geodms_paths.get("GeoDmsLocalFlavor") == "linux-release":
        # RunAllLinuxTests (local_settings.json, .gitignored): opt THIS machine into the
        # COMPLETE linux suite -- bypass both the GUI-skip and the heavy-test host-RAM
        # skip below. Only machines that set the flag run everything; machines without it
        # (the default) keep the filtering, so a low-memory box (e.g. OVSRV05) stays
        # protected. Absent / false / 0 / no -> default filtering.
        _run_all_linux = str(_load_local_settings().get("RunAllLinuxTests", False)).strip().lower() in ("true", "1", "yes", "on")
        if _run_all_linux:
            print("RunAllLinuxTests=true (local_settings.json): running the FULL linux suite "
                  "(GUI + heavy tests) on this machine; other machines keep the default filtering.")

        # GUI tests (GeoDmsGuiQt) historically needed Qt6, which used to be absent
        # in WSL. They don't just fail -- they hang and, when killed, wedge WSL so
        # every following test reports "sampler produced no rows" (cascade). So they
        # are skipped on .l by default. Pass -linux-gui (or set RunAllLinuxTests) to run
        # them anyway once Qt6 (libqt6{core,gui,widgets,svg}6) and a WSLg display
        # (DISPLAY/wayland) are in place; the per-test timeout + wsl --shutdown contain a hang.
        gui_exps = [e for e in operator_experiments if "GeoDmsGuiQt" in (e.command or "")]
        if gui_exps and not (args.linux_gui or _run_all_linux):
            print(f"linux flavor: skipping {len(gui_exps)} GUI test(s) (GeoDmsGuiQt; pass -linux-gui to run on .l): "
                  + ", ".join(e.name.split('__', 1)[-1] for e in gui_exps))
            operator_experiments = [e for e in operator_experiments if "GeoDmsGuiQt" not in (e.command or "")]
        elif gui_exps:
            print(f"linux flavor: -linux-gui set -> running {len(gui_exps)} GUI test(s) on .l: "
                  + ", ".join(e.name.split('__', 1)[-1] for e in gui_exps))

        # Heavy .l tests whose working set exceeds this host's RAM swap-thrash through
        # WSL and never finish in practice (raising the WSL memory cap only delays the
        # wall -- the working set exceeds total host RAM). On Windows the OS page file
        # absorbs the overflow so they still pass on .m; this is .l-only. So skip them
        # when the host has too little RAM. Detection failure -> do not skip.
        #   t2000 (Hestia)  ~73 GB working set  -> needs a >=96 GB box (e.g. Maarten's 128 GB).
        #   t641  (RSopen) ~155 GB working set  -> its drvfs BaseData-write failure is fixed
        #         (ext4 relocation below), but once PAST the writes the allocation phase
        #         balloons to ~155 GB (44 GB RSS + 111 GB swap) and thrashes on this 64 GB
        #         host (~5% CPU, log frozen). Even a 128 GB box swaps; ~192 GB to run clean.
        #   t643  (RSopen v2026.12) national like t641; same host floor until a .l run is measured.
        _HEAVY_L_MIN_HOST_GB = {"t2000": 96, "t641": 192, "t643": 192}
        try:
            import psutil
            _host_gb = psutil.virtual_memory().total / (1024 ** 3)
        except Exception:
            _host_gb = None
        if _host_gb is not None and not _run_all_linux:
            for _tag, _min_gb in _HEAVY_L_MIN_HOST_GB.items():
                if _host_gb < _min_gb and any(_tag in e.name for e in operator_experiments):
                    print(f"linux flavor on a {_host_gb:.0f} GB host: skipping {_tag} "
                          f"(working set > host RAM; needs a >={_min_gb} GB machine; "
                          f"set RunAllLinuxTests=true in local_settings.json to run anyway)")
                    operator_experiments = [e for e in operator_experiments if _tag not in e.name]

        # %LocalDataProjDir% holds each project's writable working data (the
        # generated BaseData). For t641 (RSopen) that is GBs of libtiff TIFs;
        # on .l it resolves to /mnt/c/... (drvfs), where large sequential strip
        # writes sporadically fail ("gdal Failure: TIFFAppendToStrip: Write error
        # at scanline N" — a drvfs/9p write-reliability limit, not disk-full) and
        # are very slow. Relocate the RSopen projdir onto a WSL-native ext4 path so
        # those writes land on ext4 (reliable + fast). tmpFileDir, results_folder.txt
        # and %LocalDataDir% stay on /mnt/c: small reads, and written by this
        # (Windows) python process, which cannot write into the distro's ext4 fs.
        wsl_projdir_base  = to_wsl_path(local_machine_parameters["LocalDataDirRegression"])  # /mnt/c/LocalData/regression
        # ext4 base = the WSL default user's HOME (queried once). Hardcoding "/root/regression"
        # only worked on boxes whose WSL default user is root; on a uid-1000 box GeoDmsRun gets
        # "MakeDir('/root/regression'): Permission denied" and every t641 sub-test fails (rc=1).
        try:
            _wsl_home = subprocess.run(["wsl", "--", "sh", "-c", "echo $HOME"],
                                       capture_output=True, text=True, timeout=60).stdout.strip()
        except Exception:
            _wsl_home = ""
        ext4_projdir_base = f"{_wsl_home or '/root'}/regression"  # ext4 (distro disk, ~950 GB free)

        # Round-start cleanup of the ext4 projdir. main() wipes this round's
        # /mnt/c per-run root, but the t641 relocation above puts GBs of RSopen
        # BaseData INSIDE the distro, where that wipe cannot reach -- without
        # this, a new .l round silently reuses the previous round's BaseData.
        if args.resume:
            print(f"[clean] -resume: keeping the ext4 intermediates in {ext4_projdir_base}")
        elif not args.report_only and ext4_projdir_base.endswith("/regression"):
            print(f"[clean] removing ext4 intermediates of the previous round: {ext4_projdir_base}")
            try:
                subprocess.run(["wsl", "--", "rm", "-rf", ext4_projdir_base], timeout=900)
            except Exception as e:
                print(f"[clean] could not remove {ext4_projdir_base}: {e}")

        for exp in operator_experiments:
            exp.command = to_wsl_path(exp.command) # /SH was injected above, for every flavor
            if exp.environment_variables:
                ev = to_wsl_path(exp.environment_variables)
                # t641 (RSopen) writes GBs of BaseData TIFs under %LocalDataProjDir%;
                # keep those off drvfs (see above). Anchored on the LOCALDATAPROJDIR
                # assignment so the sibling /mnt/c paths (tmpFileDir, …) are untouched.
                if "t641" in exp.name or "t643" in exp.name:
                    ev = ev.replace(
                        f"GEODMS_DIRECTORIES_LOCALDATAPROJDIR={wsl_projdir_base}",
                        f"GEODMS_DIRECTORIES_LOCALDATAPROJDIR={ext4_projdir_base}")
                # GUI tests (GeoDmsGuiQt) on .l run ON SCREEN via WSLg -- the WSL session
                # provides DISPLAY/WAYLAND_DISPLAY itself; windows appear on the Windows
                # desktop during the run. Do NOT force QT_QPA_PLATFORM=offscreen: offscreen
                # runs hang until the per-test timeout cap (t1630/t1640/t1642 on 20.7.0.l),
                # while the GUI unit tests prove the on-screen WSLg path works fine. (The
                # 20.3.0.l-era display-init crash that once motivated offscreen no longer
                # reproduces.)
                # Build WSLENV listing every variable name so wsl.exe propagates
                # them (without /p — we've already translated paths ourselves).
                names = [pair.split('=', 1)[0].strip()
                         for pair in ev.split(';') if '=' in pair]
                ev = ev + ';WSLENV=' + ':'.join(names)
                exp.environment_variables = ev

        # The relocated ext4 projdir must exist before GeoDMS writes into it, and
        # the issue-1101 non-ASCII .fss cleanup (done for the /mnt/c copy by
        # workaround_issue_1101 above) must also cover the ext4 copy so repeat runs
        # keep fresh-create semantics. The rm -rf of the 1101 fss is gated on t641_1
        # ACTUALLY running (operator_experiments is post -tests filter here): those
        # files are t641_1 OUTPUT and t641_2 INPUT, so deleting them in a run without
        # t641_1 destroys t641_2's input. Best-effort — never abort the run on this.
        if any("t641" in e.name for e in operator_experiments):
            ext4_rsopen = f"{ext4_projdir_base}/RSopen_RegressieTest_v2025"
            prep_cmd = f"mkdir -p '{ext4_rsopen}'"
            if any("t641_1" in e.name for e in operator_experiments):
                stale = " ".join(f"'{ext4_projdir_base}/{rel}'" for rel in _ISSUE_1101_AFFECTED_FSS)
                prep_cmd += f"; rm -rf {stale}"
            try:
                subprocess.run(["wsl", "--", "bash", "-c", prep_cmd], check=False)
            except OSError as e:
                print(f"[.l projdir] could not prepare {ext4_rsopen}: {e}")
        if any("t643" in e.name for e in operator_experiments):
            ext4_rsopen = f"{ext4_projdir_base}/RSopen_RegressieTest_v2026H2"
            try:
                subprocess.run(["wsl", "--", "bash", "-c", f"mkdir -p '{ext4_rsopen}'"], check=False)
            except OSError as e:
                print(f"[.l projdir] could not prepare {ext4_rsopen}: {e}")

        # Override results_folder.txt with the WSL-translated path so the
        # cfg-side `results_folder` parameter (read via %LocalDataDir%/.../
        # results_folder.txt) hands the Linux binary a /mnt/c/… path instead
        # of a C:/… path that maps to nowhere on Linux.
        rf_path = f"{local_machine_parameters['tmpFileDir']}/results_folder.txt"
        with open(rf_path, "w") as f:
            f.write(to_wsl_path(result_paths["results_folder"] + "/result"))

    # (the -tests filter is applied right after get_experiments above, so the
    # .l cleanup/translation blocks all see the final test selection)
    regression.run_experiments(operator_experiments)
    regression.collect_and_generate_test_results(display_version, result_paths)

    return

if __name__=="__main__":
    run_full_regression_test()