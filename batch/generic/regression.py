import os
import json
import re
import collections
import fnmatch
import platform
import importlib
import warnings
import sys
from packaging.version import Version, InvalidVersion

_FLAVOR_SUFFIXES = ("c", "m", "l")

def _try_parse_version(s:str):
    """Return packaging.Version(s), or None if s is not a semantic version
    (e.g. the "local" pseudo-version). None means "newer than anything"
    in the comparisons below. A trailing flavor suffix (".c"/".m"/".l")
    is stripped before parsing — otherwise PEP 440 would interpret ".c"
    as a release-candidate marker (e.g. "20.0.0.c" -> 20.0.0rc0)."""
    if "." in s:
        head, tail = s.rsplit(".", 1)
        if tail in _FLAVOR_SUFFIXES:
            s = head
    try:
        return Version(s)
    except InvalidVersion:
        return None
import glob
from bs4 import BeautifulSoup
import webbrowser
import subprocess
from datetime import datetime

# Heavy tests that full.py auto-skips on the .l (Linux/WSL) flavor when the test
# host has too little RAM (_HEAVY_L_MIN_HOST_GB): their working set exceeds host
# RAM and swap-thrashes through WSL, while on Windows the OS page file absorbs the
# overflow so they still pass on .m. Mirrored here so the report can explain the
# resulting empty .l cell (keep the GB figures in sync with full.py).
_HEAVY_L_SKIP_NOTE = {
    "t641":  "skipped on the Linux (.l) build: RSopen working set ~155 GB exceeds this test host's RAM (needs a >=192 GB machine); runs on Windows, where the OS page file absorbs the overflow",
    "t2000": "skipped on the Linux (.l) build: Hestia working set ~73 GB exceeds this test host's RAM (needs a >=96 GB machine); runs on Windows, where the OS page file absorbs the overflow",
    "t643":  "skipped on the Linux (.l) build: RSopen v2026.12 is national like t641, so its working set exceeds this test host's RAM (needs a >=192 GB machine); runs on Windows, where the OS page file absorbs the overflow",
    "t408":  "not run on the Linux (.l) build: the test runs the batch script of the network model, UpdateAll.cmd, which is a cmd script",
    "t409":  "not run on the Linux (.l) build: the test runs the batch script of the network model, UpdateAll.cmd, which is a cmd script",
}

# Tests that full.py only adds from some GeoDMS version on, because their config demands it.
# Mirrored here (keep in sync with full.py) so the report can explain the empty older cells.
_MIN_VERSION_NOTE = {
    "t406": ((20, 28, 0), "not run on this build: the network model config demands GeoDMS 20.28 or newer (pareto_optimal_eps)"),
    "t407": ((20, 28, 0), "not run on this build: the network model config demands GeoDMS 20.28 or newer (pareto_optimal_eps)"),
    "t408": ((20, 28, 0), "not run on this build: the network model config demands GeoDMS 20.28 or newer (pareto_optimal_eps)"),
    "t409": ((20, 28, 0), "not run on this build: the network model config demands GeoDMS 20.28 or newer (pareto_optimal_eps)"),
    "t642": ((20, 20, 0), "not run on this build: the RSopen v2026.12 test copy demands GeoDMS 20.20 or newer (the dms_ polygon operators; before 20.24 its buffers use geos_buffer_multi_polygon)"),
    "t643": ((20, 20, 0), "not run on this build: the RSopen v2026.12 test copy demands GeoDMS 20.20 or newer (the dms_ polygon operators; before 20.24 its buffers use geos_buffer_multi_polygon)"),
    "t612": ((17, 0, 0), "not run on this build: the LandUseModelling v2026.12 config demands GeoDMS 17 or newer (16.0.5 cannot read two of its tifs)"),
}

# The heavy tier (keep in sync with _HEAVY_TESTS in full.py): a round leaves these out unless it
# runs with -heavy or a -tests filter names them, so an empty cell of such a test is expected.
_HEAVY_TIER_NOTE = {
    "t641": "not run in this round: t641 is in the heavy tier (national RSopen, hours and ~250 GB), which runs only with -heavy, for instance monthly; t642 is the small RSopen test of every round",
    "t643": "not run in this round: t643 is in the heavy tier (national RSopen, hours and ~250 GB), which runs only with -heavy, for instance monthly; t642 is the small RSopen test of every round",
    "t406": "not run in this round: t406 is in the heavy tier (the network model with four departure moments), which runs only with -heavy; t407 and t408 are the small network model tests of every round",
    "t409": "not run in this round: t409 is in the heavy tier (the network model for all Wijk areas of the country), which runs only with -heavy; t407 and t408 are the small network model tests of every round",
    "t408_5": "not run in this round: set E of t408 is in the heavy tier, which runs only with -heavy; a standard round runs sets A, B, C, D and F of the OD pair",
    "t408_7": "not run in this round: set G of t408 is in the heavy tier, which runs only with -heavy; a standard round runs sets A, B, C, D and F of the OD pair",
    "t408_8": "not run in this round: set H of t408 is in the heavy tier, which runs only with -heavy; a standard round runs sets A, B, C, D and F of the OD pair",
}

# Tests whose check is only PARTLY possible below some GeoDMS version: the cell says so, instead
# of a green that reads as a full pass. t1642: before 20.10.0 the GUI's SaveValueInfo (and
# SaveDetailPage) are stubs that write an empty file -- GeoDMS 176980a46 made SaveValueInfo
# write the page text, first in v20.10.0 -- so only the GUI's survival of the script can be
# checked there; from 20.10.0 on full.py compares the two saved pages with the reference.
_LIMITED_CHECK_NOTE = {
    "t1642": ("20.10.0", "value-info pages not compared: before GeoDMS 20.10.0 SaveValueInfo writes an "
                         "empty file (fixed in 176980a46), so only the GUI's survival of the script is checked"),
}

def _esc_attr(s:str) -> str:
    """Escape a string for use inside a double-quoted HTML attribute (title/hover)."""
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")

def get_empty_table_row_col_html(note:str=None) -> str:
    # An empty cell means the experiment was not run for that version -> show it
    # explicitly instead of a blank (e.g. GUI tests skipped on the linux flavor).
    # An optional note (e.g. WHY a heavy test is skipped on .l, issue #32) is shown
    # on hover and marks the pill as annotated.
    if note:
        return f'<td class="cell skip"><span class="pill skip noted" title="{_esc_attr(note)}">not run</span></td>\n'
    return '<td class="cell skip"><span class="pill skip">not run</span></td>\n'

# Crash decoding for get_status_meta. Popen.wait() reports a POSIX signal death as
# -N (N <= 64), while Windows surfaces a crash as an NTSTATUS in the exit code, which
# Python hands back signed (0xC0000409 -> -1073740791).
_MAX_SIGNAL = 64
_SIGNAL_NAMES = {2: "SIGINT", 4: "SIGILL", 6: "SIGABRT", 7: "SIGBUS", 8: "SIGFPE",
                 9: "SIGKILL", 11: "SIGSEGV", 13: "SIGPIPE", 15: "SIGTERM"}
_NTSTATUS_NAMES = {
    0x80000003: "breakpoint",
    0xC0000005: "access violation",
    0xC000001D: "illegal instruction",
    0xC0000094: "integer divide by zero",
    0xC0000096: "privileged instruction",
    0xC00000FD: "stack overflow",
    0xC000013A: "interrupted (Ctrl+C)",
    0xC0000374: "heap corruption",
    0xC0000409: "stack buffer overrun / fastfail",
    0xC0000417: "invalid CRT parameter",
}

def get_status_meta(status:str) -> tuple:
    """Map a raw status (OK / TIMEOUT / FCFAIL / a numeric GeoDmsRun exit code /
    an indicator <result> text) to (human label, css class, code note) for the
    report. css class is one of: ok, fail, warn, timeout."""
    code_labels = {"1": "data error", "2": "config / parse error", "6": "config error",
                   "15": "timeout", "99": "output differs", "134": "crashed (no log)"}
    if status == "OK":
        return ("ok", "ok", "")
    if status == "TIMEOUT":
        return ("timeout", "timeout", "exit 15")
    if status == "FCFAIL":
        return ("output differs", "fail", "exit 99")  # output differs from reference = a real failure (red)
    if status == "no result":
        return ("not validated", "warn", "indicator missing")
    if status == "reference pending":
        return ("reference pending", "warn", "no reference yet")
    if status == "error":
        return ("error", "fail", "")
    if status in ("False", "false"):
        return ("failed", "fail", "")
    if status.lstrip("-").isdigit():
        code = int(status)
        if code < 0:
            # A negative code is a CRASH, and must render red -- never a grey skip.
            # status_code is the raw process exit code (profiler.getPerformance ->
            # Popen.wait()); nothing anywhere sets a negative "not executed" sentinel.
            # An experiment that genuinely did not run has no summary at all and is
            # drawn by get_empty_table_row_col_html instead. Showing these as "not run"
            # hid a reproducible 0xC0000409 fastfail on 20.19.0.c t641_2, which read as
            # "this test was skipped" when the process had in fact died after 21 minutes.
            if code >= -_MAX_SIGNAL:  # POSIX (.l): killed by signal -code
                return (f"crashed ({_SIGNAL_NAMES.get(-code, f'signal {-code}')})",
                        "fail", f"exit {code}")
            ntstatus = code & 0xFFFFFFFF  # Windows: NTSTATUS, surfaced signed
            named = _NTSTATUS_NAMES.get(ntstatus)
            return (f"crashed ({named})" if named else "crashed",
                    "fail", f"0x{ntstatus:08X}")
        return (code_labels.get(status, f"error (code {status})"), "fail", f"exit {status}")
    return (status, "ok", "")  # arbitrary <result> text

def fmt_gb(x:float) -> str:
    """Uniform GB formatting: always 2 decimals so a column lines up
    (mem 51.00 / rd 0.00 / wr 0.00)."""
    return f"{x:.2f}"

def cap_testname(name:str) -> str:
    """Uniformly capitalize the first letter of a test name's descriptive part,
    leaving the tNNN[_n] code lowercase and preserving deviant casing elsewhere
    (e.g. hWP, Poly2Grid, RSopen). Only the first descriptive word is touched,
    and only if it currently starts lowercase."""
    words = name.split(" ")
    for i, w in enumerate(words):
        if i == 0 and re.match(r"^t\d", w):   # leading test code (t010, t641)
            continue
        if w.isdigit():                        # sub-number (t641 _3_ ...)
            continue
        if w and w[0].islower():
            words[i] = w[0].upper() + w[1:]
        break
    return " ".join(words)

def get_days_hours_minutes_seconds_from_duration(duration:int):
    # split duration [s] into components
    time = duration
    day = time // (24 * 3600)
    time = time % (24 * 3600)
    hour = time // 3600
    time %= 3600
    minutes = time // 60
    time %= 60
    seconds = time
    return day, hour, minutes, seconds

def format_duration(duration:int) -> str:
    """Format a duration [s] as a zero-padded H:MM:SS string, prefixed with
    a day count only when it is non-zero (e.g. "3:23:09" or "1d 2:30:19")."""
    day, hour, minutes, seconds = get_days_hours_minutes_seconds_from_duration(duration)
    time_part = f"{int(hour)}:{int(minutes):02d}:{int(seconds):02d}"
    return f"{int(day)}d {time_part}" if day else time_part

def _add_thousand_separators(text:str) -> str:
    """Insert thousand separators into standalone integers of 4+ digits, leaving
    decimals (dot- or comma-separated), already-grouped numbers, #issue-nummers
    and MARKUP untouched. Binnen tags niets aanraken: een issuenummer in een
    href werd anders 'issues/1,176', wat GitHub naar een verkeerde pagina stuurt."""
    def _fmt(seg):
        # ook het gehele deel van decimale getallen groeperen (107791.59 ->
        # 107,791.59); breukdelen zijn beschermd door de punt in de lookbehind
        return re.sub(r"(?<![\d.,#])(\d{4,})(?![\d,])", lambda m: f"{int(m.group(1)):,}", seg)
    parts = re.split(r"(<[^>]*>)", text)
    return "".join(p if i % 2 else _fmt(p) for i, p in enumerate(parts))

# Keys of a parsed result that are no indicator lines: verdict pill / under title / metadata / cell flags
_INDICATOR_NON_LINES = ("result", "description", "issue", "_epoch_changed", "_is_ref", "_ref_lin", "_epoch_hover", "_ref_note", "_ref_srcs", "_ref_pending", "_limited")

def get_indicator_part_from_parsed_results(parsed_results:dict)->list:
    # Render each indicator's VALUE (the label lives in the value, set by the test's
    # result_html) -- not "tagname: value", so no underscored tag names leak into the
    # overview. 'result' is the verdict pill; 'description' is shown under the test name.
    indicator_part = ""
    # The "changed" badge marks a REFERENCE-EPOCH switch at this version (a refset was
    # deliberately re-baselined here), NOT per-version drift -- drift that matters already
    # shows as a red (failing) line via the status. So it is driven by _epoch_changed.
    set_indicator_flag = bool(parsed_results.get("_epoch_changed", [False])[0])
    for indicator in parsed_results:
        if indicator in _INDICATOR_NON_LINES:
            continue
        value = _add_thousand_separators(parsed_results[indicator][0])
        status = parsed_results[indicator][1]
        drift = len(parsed_results[indicator]) > 2 and parsed_results[indicator][2] == "drift"
        # red = failing (vs its reference); amber Δ = changed since the previous shown version --
        # a legacy .txt test reports no per-metric verdict, so a changed count or skip list is
        # information, not a failure
        if not status:
            indicator_part += f"<div class='ind-line changed'>{value}</div>"
        elif drift:
            indicator_part += f"<div class='ind-line drift' title='changed since the previous shown version (not a failure)'>{value}</div>"
        else:
            indicator_part += f"<div class='ind-line'>{value}</div>"
    if indicator_part:
        indicator_part = f"<div class='ind'>{indicator_part}</div>"
    return [indicator_part, set_indicator_flag]

def _perf_class(value, baseline, warn_ratio, bad_ratio, floor, abs_warn=None, abs_bad=None, completed=True):
    # Colour a duration/memory cell by how far it sits ABOVE the reference build's value.
    # Needs an absolute jump >= floor first (kills sub-floor wobble: 3:50-vs-4:00, 5s-vs-9s),
    # then flags on EITHER a large relative ratio OR a large absolute delta. The absolute arm
    # matters on long/heavy tests: t641_2 ran +10 min (~+25%, a hair under the ratio) and a
    # ratio-only check missed it. abs_warn/abs_bad are in the value's own unit (sec / GB).
    # BELOW: the warn bar mirrored (as many percent or GB lower, past the same floor) is an
    # improvement, "perf-good" -- otherwise a speed-up never shows and a trade-off of more memory
    # for less time reads as a pure loss. Only for a run that ran to completion: a crash or a
    # timeout stops early without being any faster.
    if not baseline or not value:
        return ""
    delta = value - baseline
    if completed and -delta >= floor and (-delta >= (warn_ratio - 1) * baseline or (abs_warn is not None and -delta >= abs_warn)):
        return "perf-good"
    if delta < floor:
        return ""
    r = value / baseline
    if r >= bad_ratio or (abs_bad is not None and delta >= abs_bad):
        return "perf-bad"
    if r >= warn_ratio or (abs_warn is not None and delta >= abs_warn):
        return "perf-warn"
    return ""

def _ran_to_completion(status:str) -> bool:
    """True when the run exited normally, whatever its verdict (OK, failed, output differs).
    A timeout or an exit/crash code stops a run early without it being any faster."""
    status = str(status)
    return status not in ("TIMEOUT", "error") and not status.lstrip("-").isdigit()

def _verdict_basis(cell:dict) -> str:
    """Hover of the status pill: what the verdict was judged against -- the reference
    version(s) for a <test>.result.json, the recorded file for a file comparison, or the
    test's own check."""
    status = str(cell.get("status", ""))
    if not _ran_to_completion(status):
        return "not judged: the run did not complete"
    if status == "no result":
        return "not judged: the declared result indicator is missing"
    parsed = cell["results"][1] if cell.get("results") else {}
    if parsed.get("_limited"):
        return "ran without errors; " + parsed["_limited"][0]
    srcs = parsed.get("_ref_srcs", [None])[0]
    if srcs is not None:   # the report judged each metric against references.json
        counts = collections.Counter()
        for src, n in srcs.items():
            counts["an unrecorded build" if src == "unknown" else src] += n
        order = sorted(counts, key=lambda s: (_try_parse_version(s) is None, _try_parse_version(s) or Version("0")))
        if len(order) == 1:
            txt = f"result judged against the {order[0]} reference set"
        elif order:   # reference epochs are kept per test, so this only shows up for a half-captured set
            txt = "result judged against reference values from " + ", ".join(f"{s} ({counts[s]} metric{'s' * (counts[s] != 1)})" for s in order)
        else:
            txt = "no reference value involved"
        pending = parsed.get("_ref_pending", [0])[0]
        if pending:
            txt += f"; no reference yet for {pending} metric{'s' * (pending != 1)}"
        return txt
    fc = cell.get("file_comparison")
    if fc:
        ref = str(fc[0]).replace("\\", "/")
        m = re.search(r"TestReferenceFiles/.*$", ref)
        shown = m.group(0) if m else re.sub(r"^.*?/GeoDMS-Test/", "", ref)
        return f"output compared with the recorded reference {shown}; the build it was captured from is not recorded"
    if parsed:
        return "verdict reported by the test itself; no reference version recorded"
    return "ran without errors; this step has no result check of its own"

def _dur_thresholds(baseline):
    # Graduated duration thresholds: a long run needs only a small % to read as a notable
    # slowdown (5% of 1h = 3 min), a short run needs a large % (50% of 10s = 5s) -- the same
    # +X% is wildly different wall-clock on a 10s vs a 1h test, so the bar slides with length.
    # baseline is in seconds; returns (warn_ratio, bad_ratio).
    for max_sec, warn, bad in ((60, 1.50, 2.00), (300, 1.25, 1.50), (1200, 1.15, 1.30), (3600, 1.08, 1.18)):
        if baseline < max_sec:
            return warn, bad
    return 1.05, 1.13   # >= 1 hour: >=5% warn / >=13% bad

def _signed_pct(cur, base):
    p = round((cur / base - 1) * 100)
    return f"+{p}%" if p >= 0 else f"−{-p}%"

def _duration_class(value, baseline, completed=True):
    return _perf_class(value, baseline, *_dur_thresholds(baseline), 10, completed=completed)   # graduated %, same-platform baseline (10s floor kills sub-floor wobble)

def _memory_class(value, baseline, completed=True):
    return _perf_class(value, baseline, 1.05, 1.13, 0.5, abs_warn=10, abs_bad=32, completed=completed)  # >=0.5GB, then >=5%/13% OR >=10/32 GB heavier (or >=5% / 10 GB lighter) than the same-platform baseline

def _perf_baselines(summary_row:list, test_keys:list) -> tuple:
    """The perf baseline of every cell of one row: (_baseline, _label, _perf_role), shared by a test row
    and a model row. test_keys are the PERF_EPOCHS keys of the row (a test row has one, a model row its
    own plus those of its steps)."""
    # perf baseline = ONE run per cell that both duration and memory are compared with, on the
    # SAME platform, and deliberately NOT the result reference: a value epoch says the RESULT
    # changed acceptably, not the speed, so it must not reset timing/memory (t641.2 got 11% slower
    # and 7% heavier at its 18.1.2 value epoch, and nobody saw it). The chain of baseline runs is
    # the REFERENCE_BUILD run (17.4.6; a test without it: its oldest run) followed by the
    # PERF_EPOCHS: "*" = an accepted engine step for every test, "<test>" = that test does other
    # work from there on. A cell is compared with the newest baseline run at or below its version;
    # a baseline run itself with the one before it, so an accepted step stays visible where it was
    # accepted -- except a workload epoch, whose run is not comparable with the previous one (other
    # work). A cell older than the first baseline is not judged (never against a newer run). A
    # baseline is ONE build: the .m (or pre-20, flavorless) run, never its .c sibling, so the
    # choice doesn't hang on column order; Linux (.l) has its own chain: the oldest .l run and the
    # .l runs of the same epochs. NB columns run newest->oldest.
    _global_epochs = PERF_EPOCHS.get("*", {})
    _test_epochs = {}
    for _key in test_keys:   # a model row has the epochs of each of its steps: one of them changes the work the model does
        for _ver, _epoch in PERF_EPOCHS.get(_key, {}).items():
            _test_epochs.setdefault(_ver, _epoch)
    _vkey = lambda v: _try_parse_version(v) or Version("0")
    def _chain(runs):
        """baseline runs among `runs` (newest->oldest): the epoch runs, then the first run"""
        first = next((c for c in runs if c.get("version") == REFERENCE_BUILD), runs[-1] if runs else None)
        epochs = [c for c in runs if c is not first and (c.get("version") in _global_epochs or c.get("version") in _test_epochs)]
        return epochs + ([first] if first else [])
    _chains = {"l": _chain([c for c in summary_row[1:] if c and c.get("flavor") == "l"]),
               "":  _chain([c for c in summary_row[1:] if c and c.get("flavor") not in ("l", "c")])}
    def _chain_of(cell):
        return _chains["l" if cell.get("flavor") == "l" else ""]
    def _baseline(cell):
        chain = _chain_of(cell)
        if any(cell is b for b in chain) and cell.get("version") in _test_epochs:
            return None   # a workload-epoch run: other work than before, nothing to compare with
        vc = _try_parse_version(cell.get("version"))
        cands = [b for b in chain if b is not cell and (vc is None or _vkey(b.get("version")) <= vc)]
        return cands[0] if cands else None   # newest first; none = older than the first baseline
    def _label(cell):
        return (cell["version"] + ("." + cell["flavor"] if cell.get("flavor") else "")) if cell else ""
    def _perf_role(cell):
        """hover of the "perf" pill: why this run is a baseline, and for which versions"""
        chain = _chain_of(cell)
        if not any(cell is b for b in chain):
            return ""
        ver = cell.get("version")
        note = (_test_epochs.get(ver) or _global_epochs.get(ver) or {}).get("note", "")
        if cell is not chain[-1]:
            role = f"timing/memory baseline from {ver} on"
        else:
            later = [b.get("version") for b in chain if b is not cell]
            until = f"for the versions before {min(later, key=_vkey)}" if later else "for this test"
            what = ("oldest Linux run" if cell.get("flavor") == "l" else
                    "the reference build" if ver == REFERENCE_BUILD else "oldest run of this test")
            role = f"timing/memory baseline {until} ({what})"
        return role + (f" — {note}" if note else "")
    return _baseline, _label, _perf_role

def _empty_cell_note(testname:str, header_row:list, col:int):
    """Why a test was not run for the version of column `col`, when that is known and expected;
    None otherwise. On the .l (Linux) flavor the heavy RAM-bound tests (t641 / t2000) are
    auto-skipped on small hosts (issue #32), and a test that demands a GeoDMS version leaves the
    older columns empty. Flavor and version come from the column header's coltag (folder name);
    the cell itself carries no data."""
    _note = None
    _hcol = header_row[col] if (header_row is not None and col < len(header_row)) else None
    _coltag = _hcol.get("coltag") if isinstance(_hcol, dict) else None
    if _coltag and parse_folder_name(_coltag)[3] == "l":
        _note = next((msg for tag, msg in _HEAVY_L_SKIP_NOTE.items() if tag in testname), None)
    if _coltag and _note is None:
        _parts = parse_folder_name(_coltag)
        try:
            _colver = (int(_parts[0]), int(_parts[1]), int(_parts[2]))
        except ValueError:
            _colver = None   # a local build is newer than any floor
        if _colver is not None:
            _note = next((msg for tag, (floor, msg) in _MIN_VERSION_NOTE.items() if tag in testname and _colver < floor), None)
    if _note is None:
        _note = next((msg for tag, msg in _HEAVY_TIER_NOTE.items() if tag in testname), None)
    return _note

# The short title of a test with a row of its own, next to its code (a model row has _GROUP_TITLES).
_TEST_TITLES = {
    "t010": "Operators", "t020": "Polygons", "t050": "Shapefile", "t051": "Csv memory", "t060": "BAG gpkg",
    "t100": "Connect", "t101": "OD pc4", "t102": "OD pc6", "t151": "BL-RD",
    "t200": "Poly2Grid", "t300": "XML", "t301": "BAG type",
    "t410": "NetworkModel EU", "t611": "RS-1", "t612": "RS-1 2026", "t710": "2UP", "t720": "2BURP", "t810": "LUISA",
    "t910": "CUSA2", "t1630": "GUI expand", "t1640": "GUI info", "t1642": "GUI group_by",
    "t1742": "Statistics", "t2000": "Hestia",
}

def get_table_regression_test_row(result_paths:dict, summary_row:list, header_row:list=None, group:str=None) -> str:
    """The table row of one test. `group` is the model id (e.g. "t643") when the row is a step
    under a model row (get_table_group_row): the row is then marked as a step, which the script
    shows and hides with its model. A test of its own gets its short title next to its code."""
    regression_test_row = get_table_row_title_html_template()
    testname = summary_row[0]
    testclass = testname.replace(" ", "_")
    _code = get_test_code(testname)
    if group:
        _shown = _step_title_html(_code)
    else:
        _short = _TEST_TITLES.get(_code.split(" ")[0].replace(".", "_"))
        _shown = f"{_code} {_short}" if _short else _code
    regression_test_row = regression_test_row.replace("@@@TESTNAME@@@", _shown)
    regression_test_row = regression_test_row.replace("@@@TESTNAME_RAW@@@", testname)
    regression_test_row = regression_test_row.replace("@@@TESTCLASS@@@", testclass)
    regression_test_row = regression_test_row.replace("@@@TESTDESC@@@", get_test_description(testname))
    # perf baseline of every cell of this row, see _perf_baselines
    _test_key = get_test_code(testname).split(" ")[0].replace(".", "_")
    _baseline, _label, _perf_role = _perf_baselines(summary_row, [_test_key])
    for _col, summary_col_row in enumerate(summary_row[1:], start=1):
        if not summary_col_row:
            # An empty cell = the test was not run for this version; say why when that is known
            _note = _empty_cell_note(testname, header_row, _col)
            regression_test_row += get_empty_table_row_col_html(_note)
            continue
        table_col_header = get_table_row_col_html_template(result_paths, summary_col_row["log_filename"], summary_col_row["profile_figure_filename"])
        status = summary_col_row["status"]
        status_label, status_class, status_code = get_status_meta(status)
        table_col_header = table_col_header.replace("@@@TESTCLASS@@@", testclass)
        table_col_header = table_col_header.replace("@@@STATUSLABEL@@@", status_label)
        table_col_header = table_col_header.replace("@@@STATUSCLASS@@@", status_class)
        table_col_header = table_col_header.replace("@@@STATUSCODE@@@", status_code)
        table_col_header = table_col_header.replace("@@@STATUSTITLE@@@", _esc_attr(_verdict_basis(summary_col_row)))
        # the one perf baseline run for THIS cell (see above), for duration and memory alike
        _pref = _baseline(summary_col_row)
        _pbl = _label(_pref)
        _completed = _ran_to_completion(status)   # only a completed run can be "faster"
        _base_dur = _pref["duration"] if _pref else 0
        _dcls = _duration_class(summary_col_row["duration"], _base_dur, _completed)
        _dval = format_duration(summary_col_row["duration"])
        table_col_header = table_col_header.replace("@@@DURATION@@@", f'<span class="{_dcls}" title="duration vs {_pbl}">{_dval}</span>' if _dcls else _dval)

        #2025 05 21 : 12.24.32
        command = summary_col_row["command"]#.replace("GeoDmsRun.exe", "GeoDmsGuiQt.exe")
        # Merge the leading "dir"/GeoDmsRun.exe into one quoted token so the
        # executable path — which lives under "Program Files" (a space) — stays
        # paste-ready (issue #21). Linux 'wsl -- /opt/...' commands have no
        # leading quote and are left untouched.
        command = re.sub(r'^"([^"]*)"(\S+)', r'"\1\2"', command)
        # HTML-escape for the href attribute; copy_href reads getAttribute("href"),
        # which decodes entities, so the clipboard receives the real quotes.
        command = command.replace("&", "&amp;").replace('"', "&quot;")
        table_col_header = table_col_header.replace("@@@GEODMS_CMD@@@", command)
        start_time_value = summary_col_row["start_time"]
        table_col_header = table_col_header.replace("@@@STARTTIME@@@", start_time_value.strftime("%Y-%m-%d %H:%M") if start_time_value else "n/a")
        # twee geheugenmetrieken naast elkaar, elk met eigen label en eenheid. Het oordeel
        # (kleur + badge) gaat over cmt = piek committed (vms): wat de run nodig heeft, ook
        # als het niet in het RAM past. fys = piek fysiek (rss) loopt vast op het RAM van de
        # testmachine zodra er geswapt wordt -- t641 stond zo op ~61 GB terwijl hij 160-380 GB
        # commit -- en mist bij korte runs de piek tussen twee samples (t102: 0.6-2.5 GB,
        # cmt 2.3-2.6 GB). Op .l is vms de virtuele adresruimte (VmSize), geen commit charge;
        # dat blijft vergelijkbaar omdat een .l-cel alleen tegen een .l-run wordt gelegd.
        _cur_mem = summary_col_row["highest_commit"]
        _base_mem = _pref["highest_commit"] if _pref else 0
        _mcls = _memory_class(_cur_mem, _base_mem, _completed)
        _mval = f"cmt {fmt_gb(_cur_mem)} GB"
        _mtitle = f"peak committed memory (vms) vs {_pbl}"
        _mspan = f'<span title="peak physical memory (rss); stops at the test host\'s RAM once a run swaps">fys {fmt_gb(summary_col_row.get("highest_rss") or 0)} GB</span> &middot; '
        _mspan += f'<span class="{_mcls}" title="{_mtitle}">{_mval}</span>' if _mcls else f'<span title="{_mtitle}">{_mval}</span>'
        table_col_header = table_col_header.replace("@@@HIGHESTCOMMIT@@@", _mspan)
        # perf badge next to the status pill: a green/OK cell can still hide a 2x-memory or much-slower
        # run, and a gain shows as well (green), so a trade-off reads as one ("mem +30% dur −40%")
        _pbadge = ""
        if _mcls:
            _pbadge += f'<span class="perfbadge {_mcls}" title="{_mtitle}">mem {_signed_pct(_cur_mem, _base_mem)}</span>'
        if _dcls:
            _pbadge += f'<span class="perfbadge {_dcls}" title="duration vs {_pbl}">dur {_signed_pct(summary_col_row["duration"], _base_dur)}</span>'
        table_col_header = table_col_header.replace("@@@PERF_BADGE@@@", _pbadge)
        table_col_header = table_col_header.replace("@@@MAXTHREADS@@@", str(summary_col_row["max_threads"]))
        table_col_header = table_col_header.replace("@@@TOTALREAD@@@", fmt_gb(summary_col_row["total_read"]))
        table_col_header = table_col_header.replace("@@@TOTALWRITE@@@", fmt_gb(summary_col_row["total_write"]))
        table_col_header = table_col_header.replace("@@@LOG@@@", summary_col_row["log_filename"])
        table_col_header = table_col_header.replace("@@@PROFILE_FIGURE@@@", summary_col_row["profile_figure_filename"])

        # indicators        
        indicator_part, indicator_flag = get_indicator_part_from_parsed_results(summary_col_row["results"][1])
        is_ref_cell = summary_col_row["results"][1].get("_is_ref", [False])[0]
        # triangle = the comparison baseline (refset) changes here; suppress it on the ref-source cell,
        # where the "ref" pill already conveys it (avoids the double marker -- e.g. t910 at the new ref).
        _flag_title = summary_col_row["results"][1].get("_epoch_hover", [""])[0] or "comparison baseline (refset) changed at this version"
        _flag_title = _esc_attr(_flag_title)  # hover may carry an author note (issue #32)
        table_col_header = table_col_header.replace("@@@INDICATOR_FLAG@@@", f'<span class="flag" title="{_flag_title}">&#9650;</span>' if (indicator_flag and not is_ref_cell) else "")
        # Pills, top-right: "ref" on the run the RESULT reference values were captured from (ONE
        # build: Windows .m / pre-20, or a Linux run for a Linux platform epoch -- never a .c
        # sibling), "perf" on a run that timing and memory are compared with (the reference build
        # or a perf epoch; an epoch's note says why, issue #32). A run can be both (17.4.6 mostly).
        _show_pill = is_ref_cell and summary_col_row.get("flavor") != "c" and (
            summary_col_row.get("flavor") != "l" or summary_col_row["results"][1].get("_ref_lin", [False])[0])
        _ref_note = summary_col_row["results"][1].get("_ref_note", [""])[0]
        _ref_title = "the result reference values of this test were captured from this run"
        if _ref_note:
            _ref_title += " — " + _ref_note
        _role = _perf_role(summary_col_row)
        _pills = ""
        if _show_pill:
            _pills += f'<span class="{"refpill noted" if _ref_note else "refpill"}" title="{_esc_attr(_ref_title)}">ref</span>'
        if _role:
            _pills += f'<span class="{"refpill perfref noted" if " — " in _role else "refpill perfref"}" title="{_esc_attr(_role)}">perf</span>'
        table_col_header = table_col_header.replace("@@@REF_PILL@@@", f'<span class="pills">{_pills}</span>' if _pills else "")
        table_col_header = table_col_header.replace("@@@INDICATORS@@@", indicator_part)

        regression_test_row += table_col_header

    return f'<tr class="step" data-grp="{group}">{regression_test_row}</tr>\n' if group else f'<tr>{regression_test_row}</tr>\n'

TEST_DESCRIPTIONS = {
    "t010": "Operator/function test: exercises many DMS operators on the Operator config.",
    "t020_polygons": "Polygon family compare (geos/bg/bp/cgal): union invariants on synthetic scenarios and on CBS/BAG data, all vs the geos reference. One verdict line per family; a FAILS names the scenario and failing invariant. Known engine issues are skipped explicitly with a link.",
    "t050": "Storage: write an ESRI shapefile (polygon) via the storage manager; round-trip.",
    "t051": "Storage: write a 10-row csv with gdalwrite.vect whose columns sum 30M-row attributes; watch the mem badge (GeoDMS #1427); csv compared to reference.",
    "t060": "Storage: build a BAG snapshot (Utrecht, 1 July 2021) as GeoPackage; compare to reference. Config Projects/BAG20, in the suite since 2022.",
    "t100": "Network: connect PC6 points to the road network (NL/BE/DE); compare to reference.",
    "t101": "Network: OD PC4 dense impedance matrix over the road network (NL/BE/DE).",
    "t102": "Network: OD PC6 sparse impedance matrix (with cut) over the road network.",
    "t151": "Coordinate conversion Belgian Lambert → RD for Belgian municipalities. Config Projects/bl_rd_conversie, in the suite since October 2023.",
    "t200": "Grid: poly2grid of CBS land use (BBG) to a 10 m grid (NL).",
    "t300": "Read BAG XML files and parse polygon geometries.",
    "t301": "Derive residential type from BAG pand/vbo geometry; compare to reference.",
    "t405": "NetworkModel PBL: prepare the input data, then a tiled model run without and one with fence, each with its indicator comparison.",
    "t405_1": "NetworkModel PBL, step 1: prepare input data.",
    "t405_2": "NetworkModel PBL, step 2.1: tiled model run without fence.",
    "t405_2_2": "NetworkModel PBL: indicator comparison of the no-fence run.",
    "t405_3": "NetworkModel PBL, step 2.2: tiled model run with fence.",
    "t405_3_2": "NetworkModel PBL: indicator comparison of the fenced run.",
    "t406": "Network model for the Wijk areas of one province: the source caches, legs, chains and car caches, the outputs of six components and seven merges with their counts, then the measurement of the OD pairs.",
    "t407": "Network model as t406, with two departure moments (07:00 and 07:15) instead of four: the small sibling that runs every round.",
    "t408": "Network model for one OD pair, from Wijk 02 of Amersfoort to the Wijk Binnenstad of Utrecht at 07:00, with eight sets of settings (A to H), each run by UpdateAll.cmd all -variant all: the options of the pair per component and merge, and per set whether its setting changes them only as it may. Sets E, G and H run only with -heavy.",
    "t408_9": "Network model, one OD pair: the comparison of the eight sets and the measurement.",
    "t409": "Network model for all Wijk areas of the country, with the chains from all stops, for one departure moment: the source caches, UpdateAll.cmd all -variant all, the same call again, which must find every output complete, and the measurement.",
    "t409_1": "Network model, country: the source caches (UpdateAll.cmd sources).",
    "t409_2": "Network model, country: the legs, chains, car caches, six components and seven merges (UpdateAll.cmd all -variant all).",
    "t409_3": "Network model, country: the same call again, which must calculate nothing.",
    "t409_8": "Network model, country: the measurement of every output, the intermediate steps, the size of the run and the second call.",
    "t406_1_1": "Network model: the OSM network cache.",
    "t406_1_2": "Network model: the GTFS cache of the analysis day.",
    "t406_2": "Network model: the walking and cycling legs from the origins to the stops and from the stops to the destinations.",
    "t406_3": "Network model: the public transport chains of the stops that the origins reach, in stop blocks.",
    "t406_4": "Network model: the car caches per departure moment.",
    "t406_5_1": "Network model: the output of the direct walking trip (WW).",
    "t406_5_2": "Network model: the output of the direct cycling trip (CC).",
    "t406_5_3": "Network model: the output of the direct car trip (Car).",
    "t406_5_4": "Network model: the output of walking, public transport and walking (W_PT_W).",
    "t406_5_5": "Network model: the output of cycling to a rail or metro stop, public transport and walking (Crm_PT_W).",
    "t406_5_6": "Network model: the output of cycling to a rail or metro stop, public transport and the OV-fiets (Crm_PT_ovfC).",
    "t406_6_1": "Network model: the merge of WW and W_PT_W.",
    "t406_6_2": "Network model: the merge of WW, CC, W_PT_W and Crm_PT_W.",
    "t406_6_3": "Network model: the merge of the car alone (Auto).",
    "t406_6_4": "Network model: the merge of WW, W_PT_W and Car.",
    "t406_6_5": "Network model: the merge of WW, CC, W_PT_W, Crm_PT_W and Car.",
    "t406_6_6": "Network model: the merge of WW, CC, W_PT_W and Crm_PT_ovfC.",
    "t406_6_7": "Network model: the merge of WW, CC, W_PT_W, Crm_PT_ovfC and Car.",
    "t406_7_1": "Network model: the counts over all origin blocks of the merge of WW and W_PT_W.",
    "t406_7_2": "Network model: the counts over all origin blocks of the merge of WW, CC, W_PT_W and Crm_PT_W.",
    "t406_7_3": "Network model: the counts over all origin blocks of the merge of the car alone (Auto).",
    "t406_7_4": "Network model: the counts over all origin blocks of the merge of WW, W_PT_W and Car.",
    "t406_7_5": "Network model: the counts over all origin blocks of the merge of WW, CC, W_PT_W, Crm_PT_W and Car.",
    "t406_7_6": "Network model: the counts over all origin blocks of the merge of WW, CC, W_PT_W and Crm_PT_ovfC.",
    "t406_7_7": "Network model: the counts over all origin blocks of the merge of WW, CC, W_PT_W, Crm_PT_ovfC and Car.",
    "t406_8": "Network model: the measurement of the rows, unique OD pairs, travel times and prices of every output, and of the size of the run.",
    "t410": "NetworkModel EU: indicator results. Version without a recorded revision, infrastructure of 4 October 2021; in the suite since November 2023.",
    "t611": "RS-1, the Land Use Scanner demo 2023 (lus_demo_2023): compare allocation results. In the suite since January 2024.",
    "t612": "LandUseModelling v2026.12 (ObjectVision/LandUseModelling, tag of 9 December 2026), the Land Use Scanner student edition: A1_GE with weights on the thematic maps and B2_RC with weights on the policy maps, each allocated discretely and continuously (logit with IPF balancing), compared cell by cell. Runs next to t611 until that one is retired.",
    "t641": "RSopen 2025 H2: generate the base data, then the land-use allocation for target year 2050 with its indicators.",
    "t641_1": "RSOpen: generate base data.",
    "t641_2": "RSOpen: land-use allocation for target year 2050.",
    "t643_4": "RSopen v2026.12: the measurement of the base year, 2040 and 2050, from the files the chain wrote.",
    "t642": "RSopen v2026.12 for Noord-Holland, all six sectors: the small sibling of t643 that runs every round, with the same chain and measurement.",
    "t643": "RSopen v2026.12, all six sectors: base data and variant data, the allocation for 2040 and 2050, then the measurement of the result.",
    "t710": "2UP, SVN revision 7961, of 2022 or earlier (the date of the revision is not traceable; in the suite since 2022): indicator results for SSP1, 2100, Europe.",
    "t720": "2BURP, git revision f64fbf3 of 5 July 2024 (the model before it was renamed CRISP): indicator results for 2100.",
    "t810": "ValLuisa (EuClueScanner 100m_DynaPop, SVN revision 13287, of 2022 or earlier: the date of the revision is not traceable, in the suite since 2022): land use & population, Czechia 2050.",
    "t910": "Cusa2 Africa, version 2023-03-29: indicator results.",
    "t1630": "GUI robustness: expand configuation with many erronous items.",
    "t1640": "GUI: value-info detail page on aggregations vs recorded reference.",
    "t1642": "GUI: statistics/value-info detail page with group-by on geometry.",
    "t1742": "Command-line @statistics on the Operator config (Arithmetics/UnTiled/add/attr).",
    "t2000": "Hestia development main of October-November 2025, between releases 1.1 and 1.2 (closest to pbl-nl commits 7ee976d of 8 October to 9cd8263 of 18 November 2025; energy prices KEV 2024): the full simulation of the Netherlands for 2020-2025, then four year series of counts (hWP_asl, A_asl, eWP_asl, gebiedsoptie_nieuw).",
}

# The small sibling tests run the same steps as a big test, with a smaller setting (full.py).
_DESCRIPTION_SIBLINGS = {"t407": "t406", "t642": "t643"}

def get_test_description(testname:str) -> str:
    """Short English description for a test: first the full test name (so
    t020_polygons and t020_polygons_real get their own text), then the leading
    code (t010, t405_3_2, ...). Returns '' when no description is defined."""
    full = testname.lower().replace(" ", "_")
    if full in TEST_DESCRIPTIONS:
        return TEST_DESCRIPTIONS[full]
    m = re.match(r"(t\d+(?:[ _]\d+(?![A-Za-z]))*)", testname, re.IGNORECASE)
    if not m:
        return ""
    code = m.group(1).lower().replace(" ", "_")
    if code not in TEST_DESCRIPTIONS and "_" in code:
        # A step of a small sibling test has the description of the same step of its big test.
        head, _, rest = code.partition("_")
        if head in _DESCRIPTION_SIBLINGS:
            code = f"{_DESCRIPTION_SIBLINGS[head]}_{rest}"
    return TEST_DESCRIPTIONS.get(code, "")

def get_test_code(testname:str) -> str:
    """Short dotted display code for a row title: 'T641 1 RSopen MakeBaseData' -> 't641.1',
    'T405 2 2 ...' -> 't405.2.2'. Falls back to the raw name if there is no leading code."""
    m = re.match(r"(t\d+(?:[ _]\d+(?![A-Za-z]))*)", testname, re.IGNORECASE)
    if not m:
        return testname
    code = re.sub(r"[ _]+", ".", m.group(1).strip()).lower()
    # varianten van dezelfde testcode onderscheidbaar houden in de rijtitel
    # (t020_polygons en t020_polygons_real werden allebei 't020')
    if re.search(r"real", testname, re.IGNORECASE):
        code += " real"
    return code

def get_table_row_title_html_template() -> str:
    return '<td class="testname">\
                <button onclick="expand_test_row(\'@@@TESTCLASS@@@\')" title="@@@TESTNAME_RAW@@@ &mdash; click to expand/collapse all versions">@@@TESTNAME@@@</button>\
                <div class="testdesc">@@@TESTDESC@@@</div>\
            </td>\n'

def get_table_row_col_html_template(result_paths:dict, log_fn:str=None, profile_fig_fn:str=None) -> str:
    absolute_log_fn = f"{result_paths["results_base_folder"]}/{log_fn[3:]}"
    absolute_profile_fn = f"{result_paths["results_base_folder"]}/{profile_fig_fn[3:]}"

    log_part = "" if not os.path.isfile(absolute_log_fn) else '<a href="@@@LOG@@@" target="_blank" title="log">log</a>'
    profile_part = "" if not os.path.isfile(absolute_profile_fn) else '<a href="@@@PROFILE_FIGURE@@@" target="_blank" title="profile">profile</a>'
    geodms_part = '<a href="@@@GEODMS_CMD@@@" onclick="copy_href(event, this)" title="copy GeoDmsRun command">command</a>'
    return f'<td class="cell @@@STATUSCLASS@@@">\
    <details class=@@@TESTCLASS@@@>\
    <summary><span class="sleft"><span class="pill @@@STATUSCLASS@@@" title="@@@STATUSTITLE@@@">@@@STATUSLABEL@@@</span><span class="code">@@@STATUSCODE@@@</span>@@@PERF_BADGE@@@@@@INDICATOR_FLAG@@@</span>@@@REF_PILL@@@</summary>\
    <div class="meta">@@@STARTTIME@@@ &middot; @@@DURATION@@@</div>\
    <div class="metrics">@@@HIGHESTCOMMIT@@@ &middot; rd @@@TOTALREAD@@@ GB &middot; wr @@@TOTALWRITE@@@ GB &middot; @@@MAXTHREADS@@@ thr</div>\
    @@@INDICATORS@@@\
    <div class="links">{log_part} {geodms_part} {profile_part}</div>\
    </details>\
    </td>\n'

# Upper bound on how many version curves are overlaid in a single profile plot.
# regression_test_experiments is ordered OLD->NEW (the version under test is
# last), so when we have to trim for legibility we keep the tail (newest) and
# drop the oldest -- never the newest. Generous enough that normal reports show
# every version; only very long histories get their oldest curves dropped.
_MAX_PLOT_VERSIONS = 15

def collect_experiment_summaries(version_range:tuple, result_paths:dict, sorted_valid_result_folders:list, regression_test_names:list, regression_test_files:dict) -> list[list]:
    # initialize table
    rows = len(regression_test_names)+1
    cols = len(sorted_valid_result_folders)+1
    summaries = [[None for _ in range(cols)] for _ in range(rows)]
    # Per column, which column counts as its "previous version" for the
    # indicator-changed (gewijzigd) flag -- same flavor preferred, else mainline.
    prev_col_map = build_prev_col_map(sorted_valid_result_folders)

    # Subtitle under the corner title: when the report was generated + the test host
    # (the PC the runs were executed on; report is generated on that machine).
    _subtitle = (f"<span style='font-size:0.62em;font-weight:400;color:#888'>"
                 f"report generated {datetime.now().strftime('%Y-%m-%d %H:%M')}"
                 f"<br>test host: {_esc_attr(get_local_machine_name())}</span>")
    if "title" in result_paths and "logo" in result_paths:
        summaries[0][0] = f"<img src='{result_paths['logo']}' alt='TNO logo' width='150' height='75'><br>\
                            {result_paths['title']}<br>{_subtitle}"
    else:
        summaries[0][0] = f"GeoDMS test results<br>{_subtitle}"

    # fill table with summaries
    for regression_test in regression_test_files.keys():
        row = get_result_row(regression_test, regression_test_names)
        summaries[row][0] = cap_testname(regression_test.replace("_", " "))
        binary_experiment_result_files = regression_test_files[regression_test]
        regression_test_experiments = []
        for experiment_file in reversed(binary_experiment_result_files):
            col = get_result_col(experiment_file, sorted_valid_result_folders)
            if not summaries[0][col]:
                summaries[0][col] = get_col_header(col, sorted_valid_result_folders)
            experiment = profiler.loadExperimentFromPickleFile(None, experiment_file)
            summaries[row][col] = experiment.summary()
            summaries[row][col]["version"] = get_semantic_version_from_folder_name(sorted_valid_result_folders[col-1][0])
            summaries[row][col]["flavor"] = parse_folder_name(sorted_valid_result_folders[col-1][0])[3]
            summaries[row][col]["file_comparison"] = getattr(experiment, "file_comparison", None)   # -> status-pill hover
            regression_test_experiments.append(experiment)
            log_filename = get_log_filename(sorted_valid_result_folders[col-1][0], regression_test)
            profile_fig_filename = get_profile_figure_filename(sorted_valid_result_folders[col-1][0], regression_test)
            summaries[row][col]["profile_figure_filename"] = f"../{profile_fig_filename}"
            summaries[row][col]["log_filename"] = f"../{log_filename}"
            status_code = experiment.result["status_code"] if "status_code" in experiment.result else 0
            prev_indicators = {}
            prev_version = None
            prev_col = prev_col_map.get(col)
            # prev_col is always an older version => higher column index, which
            # is processed earlier (experiments run old->new here), so it is
            # already filled in `summaries` by the time we reach this column.
            if prev_col and summaries[row][prev_col]:
                prev_indicators = summaries[row][prev_col]["results"][1]
            # Epoch (refset-change) flag: compare to the nearest OLDER column that actually
            # has data for THIS test -- not the flavour-prev, which may be an empty cell for a
            # version that didn't run this test (e.g. 20.0.1 wasn't in the chain).
            for _c in range(col + 1, len(sorted_valid_result_folders) + 1):
                if summaries[row][_c]:
                    prev_version = _try_parse_version(get_semantic_version_from_folder_name(sorted_valid_result_folders[_c - 1][0]))
                    break

            results = get_regression_test_result(status_code, regression_test, f"{result_paths["results_base_folder"]}/{sorted_valid_result_folders[col-1][0]}", experiment.file_comparison, experiment.result.get('indicators'), prev_indicators, getattr(experiment, "indicator_results_file", None), prev_version)
            summaries[row][col]["status"] = results[0]
            summaries[row][col]["results"] = results
        
        # Cap the overlaid curves, KEEPING THE NEWEST. experiments are old->new,
        # so slice off the head (oldest) if we exceed the cap; the version under
        # test (last element) is always retained. Announce any drop -- a silent
        # cap would read as "all versions shown" when it isn't.
        if len(regression_test_experiments) > _MAX_PLOT_VERSIONS:
            _dropped = len(regression_test_experiments) - _MAX_PLOT_VERSIONS
            print(f"[report] {regression_test}: profile plot capped to newest {_MAX_PLOT_VERSIONS} versions (dropped {_dropped} oldest)")
            regression_test_experiments = regression_test_experiments[-_MAX_PLOT_VERSIONS:]

        # ALWAYS (re)generate the current run's figure. It lives in this run's own
        # results_folder and must include the version under test plus history. A
        # stale cached figure -- e.g. one left by an earlier partial or `-tests`
        # run whose bins predate this run -- must NOT suppress the new curve, so we
        # overwrite instead of skip-if-exists (the old `if not os.path.exists`
        # guard is exactly why 20.7.0.m went missing from its own plot). os.replace
        # is atomic and, unlike os.rename, overwrites an existing target on Windows.
        target_visualized_experiments_filename = get_profile_figure_filename(result_paths["results_folder"], regression_test)
        visualized_experiments_filename = profiler.VisualizeExperiments(regression_test_experiments, show_figure=False)
        os.replace(visualized_experiments_filename, target_visualized_experiments_filename)

    # get column total duration and success ratio
    for col in range(1, cols):
        total_tests = rows - 1
        total_duration = 0
        succeeded = 0
        for row in range(1, rows):
            if not summaries[row][col]:
                total_tests -= 1
                continue
            summary_row_col = summaries[row][col]
            total_duration += summary_row_col["duration"]
            if summaries[row][col]["status"] == "OK":
                succeeded += 1
        if summaries[0][col] is None:
            summaries[0][col] = get_col_header(col, sorted_valid_result_folders)
        summaries[0][col]["coltag"] = sorted_valid_result_folders[col-1][0]  # stable column id (folder name) for the column-toggle chips
        summaries[0][col]["total_duration"] = total_duration
        summaries[0][col]["success_ratio"] = (succeeded, total_tests)
    return summaries

def _label_failing(parsed:dict):
    """Falende tests zijn het allerbelangrijkste in de cel; het kale pad
    ('Grid/perimeter/test_attr;') las niet als zodanig. Render ze als
    bulletlijst met aantal, met per pad-vermelding de operatornaam voorop
    (de containernaam voor het test-blad is per conventie de operatornaam;
    verzameltests tonen hun verzamelnaam)."""
    if "failing" not in parsed:
        return
    content = parsed["failing"][0]
    if not content.strip() or content.startswith("FAILING"):
        return
    # geneste AGG-groepen 'Thema/Inst: [rij; rij2; ]' uitvouwen tot losse items
    items = []
    for m in re.finditer(r"([A-Za-z0-9_/-]+):\s*\[(.*?)\]", content):
        ctx = m.group(1)
        for row in m.group(2).split(";"):
            row = row.strip()
            if row:
                items.append(f"{ctx}: {row}")
    flat = re.sub(r"[A-Za-z0-9_/-]+:\s*\[.*?\]", "", content)
    for tok in flat.split(";"):
        tok = tok.strip()
        if tok:
            items.append(tok)
    if not items:
        return
    lines = []
    for it in items:
        path = it.split(": ")[-1]
        hint = ""
        if "/" in path:  # operatorhint alleen voor pad-vermeldingen (t010-stijl)
            segs = path.split("/")
            leaf_i = next((i for i, s in enumerate(segs) if s.startswith("test")), len(segs))
            hint = (segs[leaf_i - 1] if leaf_i > 0 else segs[-1]) + " &mdash; "
        lines.append(f"&bull; {hint}{it}")
    parsed["failing"][0] = f"FAILING ({len(items)}):<br>" + "<br>".join(lines)
    parsed["failing"][1] = False   # a failing list is a failure (red), whatever the previous version showed

def _compress_skipped(parsed:dict, rdir:str, regression_test:str):
    """De <skipped>-lijst beschrijft VERWACHT versie-afhankelijk gedrag (rijen die
    op deze versie overslaan omdat een vereiste operator er niet bestaat) en groeide
    met de volledige dekking tot een muur tekst die in het rapport juist de
    informatie verdringt die er wel toe doet (falende tests, tellingen). Toon
    daarom een samenvatting gegroepeerd op skip-reden (de vereiste tussen [..])
    en schrijf de volledige lijst naar <test>_skipped_tests.txt in de result-map."""
    if "skipped" not in parsed:
        return
    full = parsed["skipped"][0]
    reasons = re.findall(r"\[([^\[\]]+)\]", full)  # alleen de binnenste [reden]-delen
    if not reasons:
        return
    cnt = collections.Counter(reasons)
    top = cnt.most_common()
    parts = [f"{r} ({n}x)" if n > 1 else r for r, n in top[:10]]
    summary = f"{sum(cnt.values())} version-dependent skips: " + ", ".join(parts)
    if len(top) > 10:
        summary += f", +{len(top) - 10} more reasons"
    fn = f"{regression_test}_skipped_tests.txt"
    summary += f" (full list: {fn})"
    try:
        with open(os.path.join(rdir, fn), "w", encoding="utf-8") as f:
            f.write(full.replace(" ] ", " ]\n") + "\n")
    except OSError:
        pass
    # <br>-prefix: witregel voor het skipblok in de rapportcel
    parsed["skipped"][0] = "<br>" + summary

def parse_indicators(indicators:str) -> dict:
    # <description>operator test</description><size>number unique tests: 1356</size><result>OK</result>
    raw_html = indicators
    result_dict = {}
    soup = BeautifulSoup(raw_html, "html.parser")
    for child in soup.children:
        if child.name is None:  # stray text node between tags -> skip
            continue
        # decode_contents() keeps inner <br>/<b> markup so multi-value indicator
        # blocks (t405/t641/t710/t720/t910) render with their line breaks instead
        # of being collapsed onto one line by .text.
        result_dict[child.name] = [child.decode_contents(), True]
    return result_dict

# --- Reference values + tolerance policy (applied by the REPORT; GeoDMS only MEASURES) ---
# Indicator reference VALUES live in a version-controlled file, references.json, captured
# deliberately from the trusted GeoDMS build (17.4.6) -- a test run NEVER writes it, so a
# regression cannot silently rebaseline itself. The report judges each version's measured
# value against this reference; tolerance is 0% (exact) everywhere unless overridden in
# TOLERANCES. Cell/diff tests (n_diff) are judged against 0 (their reference is the recorded
# .fss/.tif in TestReferenceFiles). Re-capture deliberately via batch/capture_references.py
# after a trusted-build run -- never automatically.
def _load_reference_doc() -> dict:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "references.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

_REFERENCE_DOC   = _load_reference_doc()
REFERENCE_BUILD  = _REFERENCE_DOC.get("_captured_from", "reference")
REFERENCE_VALUES = {k: v for k, v in _REFERENCE_DOC.items() if not k.startswith("_")}
# Perf epochs ({"*" | "<test>": {version: {"note": ...}}}): from such a version on, its own run
# is the ONE baseline that both duration and memory are compared with. "*" = an accepted engine
# step for every test (18.1.2: GeoDMS 18 changed its memory management); "<test>" = that test
# does other work from there on (t020: CBS/BAG part from 20.3, dms family from 20.20).
# Deliberately separate from _captured_from: that is the provenance of the VALUE references
# (every scalar reference and the "ref" pills hang off it), so moving it to shift only the perf
# baseline would relabel them.
PERF_EPOCHS      = _REFERENCE_DOC.get("_perf_epochs", {})

# Kolommen die het rapport standaard uitgevinkt toont, met de mapnaam als tag
# (16_0_5, 20_13_0_m, ...). Bedoeld om de default-weergave te beperken tot wat de
# meeste lezers willen zien; iedereen kan ze met een klik weer aanzetten en die
# keuze wordt in localStorage bewaard. Namen die in een reeks niet voorkomen worden
# genegeerd, dus een nog niet gedraaide versie mag hier vast in staan.
#
# De standaard blijft leidend tot een lezer zelf een chip aanklikt: het laden van de
# pagina schrijft niets weg (_apply_col_hide(false)). Zou het dat wel doen, dan legde
# de eerste opening deze lijst vast als persoonlijke keuze en bereikte een latere
# wijziging hier die lezer nooit meer -- relevant zodra 20.13 uit deze lijst gaat.
DEFAULT_HIDDEN_COLUMNS = [
    "16_0_5",                                   # oudste referentiebuild
    "20_13_0_m", "20_13_0_c", "20_13_0_l",      # nog geen uitgebrachte release
]

# Optional per test+metric tolerance override (percent); default 0.0 = exact match.
TOLERANCES = {
    # '2050 Ha Landbouw' reads 0.5 ha (0.00002%) under its 18.1.2 reference on every 20.x build
    # incl. cmake (#34): float rounding, not a changed result -- so a tolerance, not a reference epoch.
    "t641_2": {"2050 Ha Landbouw": 0.0001},
}

def _tol(test:str, name:str) -> float:
    return TOLERANCES.get(test, {}).get(name, 0.0)

def _fmt_num(x):
    """Human-friendly number for the report: thousands separators, no trailing noise."""
    if isinstance(x, bool) or x is None or isinstance(x, str):
        return str(x)
    try:
        return f"{x:,}"
    except (ValueError, TypeError):
        return str(x)

def _fmt_pct(dev:float) -> str:
    """Signed deviation %. A nonzero diff below 0.001% is shown as '<0.001%' rather than
    rounding to a misleading '0.000%' -- so 1-ulp float noise stays visibly nonzero."""
    if abs(dev) >= 0.001:
        return f"{dev:+.3f}%"
    return ("+" if dev >= 0 else "-") + "<0.001%"

def _resolve_ref(entry, version, flavor:str=""):
    """A reference value is either a scalar (one baseline for every version) or a
    {threshold_version: value} map = version-dependent epochs (connect changed at
    19.5.0 -> a new accepted baseline; t810 land-use has several epochs). A threshold
    may carry a flavor prefix, e.g. "l:0.0.0" = a PLATFORM baseline that applies only
    to that flavor (t710 on Linux deterministically allocates 1 cell differently than
    Windows; same value on every measured .l release). When the cell's flavor has any
    applicable prefixed epoch, those take precedence over the generic (unprefixed)
    epochs; otherwise the generic epochs apply as before. Returns (value, epoch_label,
    src, note) for the highest applicable threshold <= the version under test, or
    (None, None, None, None) if no epoch applies yet. note is the optional "note"
    string on the chosen epoch entry (why this baseline exists -- shown on the 'ref'
    pill / epoch hover); None when absent."""
    if not isinstance(entry, dict):
        return entry, REFERENCE_BUILD, REFERENCE_BUILD, None
    def _best_for(prefix):
        best = None  # (threshold_version, value_entry, threshold_str)
        for thr, val in entry.items():
            if prefix:
                if not thr.startswith(prefix):
                    continue
                thr_num = thr[len(prefix):]
            else:
                if ":" in thr:      # flavor-prefixed epoch of some OTHER flavor
                    continue
                thr_num = thr
            tv = _try_parse_version(thr_num)
            if tv is None:
                continue
            if version is None or version >= tv:
                if best is None or tv > best[0]:
                    best = (tv, val, thr_num)
        return best
    best = (_best_for(f"{flavor}:") if flavor else None) or _best_for("")
    if best is None:
        return None, None, None, None
    val = best[1]
    if isinstance(val, dict):   # {"v": <value>, "src": "<version>"[, "note": ...]} = value + build it came from
        return val.get("v"), f">={best[2]}", val.get("src"), val.get("note")
    return val, f">={best[2]}", None, None   # bare value (no recorded source)

def _version_from_result_path(path):
    """Version under test, from a result.json path .../<folder>[/result]/<file>."""
    d = os.path.dirname(path)
    folder = os.path.basename(os.path.dirname(d)) if os.path.basename(d) == "result" else os.path.basename(d)
    try:
        return _try_parse_version(get_semantic_version_from_folder_name(folder))
    except Exception:
        return None

def _flavor_from_result_path(path):
    """Flavor letter (m/c/l, or '') of the run, from a result.json path -- selects
    flavor-prefixed reference epochs ("l:0.0.0") in _resolve_ref."""
    d = os.path.dirname(path)
    folder = os.path.basename(os.path.dirname(d)) if os.path.basename(d) == "result" else os.path.basename(d)
    try:
        return parse_folder_name(folder)[3]
    except Exception:
        return ""

def parse_result_json(path:str, prev_indicators:dict={}, prev_version=None) -> tuple:
    """Read a <test>.result.json MEASUREMENT (raw counts / values; GeoDMS does not judge)
    and return the (verdict_text, indicator_dict) the report expects. The verdict is computed
    HERE, so it is tunable with -report-only: a cell metric (n_diff) is judged against 0 within
    tolerance; a value metric is compared to the trusted reference value (references.json,
    captured from REFERENCE_BUILD) within tolerance. A value metric with no reference yet ->
    'reference pending'. indicator_dict maps a display line key -> [html, ok]; ok=False
    highlights the line (a failing metric, or drift vs the previous version)."""
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    test = doc.get("test", "")
    refs = REFERENCE_VALUES.get(test, {})
    metrics = doc.get("metrics", [])
    # "all" (default) = elke metric krijgt een regel; "on_deviation" = alleen tonen als de
    # waarde afwijkt, voor tests die de getallen zelf al in een note presenteren
    metrics_display = doc.get("metrics_display", "all")

    lines = {}
    any_fail = any_pending = False
    totals = {m.get("n_total") for m in metrics if "n_diff" in m and m.get("n_total") is not None}
    single_total = len(totals) == 1
    if single_total:
        lines["cells in test"] = [f"cells in test: {_fmt_num(next(iter(totals)))}", True]

    version = _version_from_result_path(path)
    flavor  = _flavor_from_result_path(path)
    epoch_changed = False   # did any metric's reference EPOCH begin at THIS version (a new refset baseline)?
    is_ref = False          # is THIS version the source/baseline for any metric? (-> "ref" pill, top-right of the cell)
    ref_on_linux = False    # ... through a Linux platform epoch (src "<ver>.l")?
    epoch_srcs = set()      # refset identity now in force here (its threshold/source -- always <= this version, never newer)
    epoch_prev_srcs = set() # refset identity the PREVIOUS shown version still used (-> triangle hover)
    ref_notes = set()       # "note" of an epoch THIS version is the source of (-> appended to the "ref" pill hover)
    epoch_notes = set()     # "note" of an epoch that BEGINS at this version (-> appended to the triangle hover)
    ref_srcs = collections.Counter()   # reference build each metric is judged against (-> status-pill hover)
    n_pending = 0

    for m in metrics:
        name = str(m.get("name", "metric"))
        unit = m.get("unit", "")
        unit_s = f" {unit}" if unit else ""
        tol = _tol(test, name)
        ref, epoch, src, note = _resolve_ref(refs.get(name), version, flavor)
        # a cell metric is judged against its recorded reference file (src = where it came from),
        # a value metric only once it has a reference value
        if ref is not None or "n_diff" in m:
            ref_srcs[src or "unknown"] += 1
        else:
            n_pending += 1
        if src is not None and version is not None and version == _try_parse_version(src):
            is_ref = True   # this version's own value IS the reference for this metric/epoch
            if src.endswith(".l"): ref_on_linux = True   # a Linux platform epoch -> the .l cell carries the "ref" pill
            if note: ref_notes.add(note)   # why this baseline exists -> shown on the "ref" pill hover (issue #32)
        if prev_version is not None and ref is not None:
            prev_ref, prev_epoch, prev_src, _ = _resolve_ref(refs.get(name), prev_version, flavor)
            if epoch != prev_epoch:
                epoch_changed = True   # this metric's reference baseline switched at this version
                if src:      epoch_srcs.add(src)            # refset now compared against (e.g. "19.5.0")
                if prev_src: epoch_prev_srcs.add(prev_src)  # refset the previous shown version used (e.g. "17.4.6")
                if note:     epoch_notes.add(note)          # why the baseline switched here -> triangle hover
        if "n_diff" in m:
            n_total = m.get("n_total") or 0
            n_diff = m.get("n_diff") or 0
            extra = "" if (single_total or m.get("n_total") is None) else f" of {_fmt_num(m.get('n_total'))}"
            if ref is not None:
                # Accepted-diff baseline (version-dependent), e.g. t810 land-use: the model
                # never matches LUISA exactly, so judge the diff-count against the accepted
                # level for this version's epoch instead of against 0.
                ok = n_diff == ref
                any_fail = any_fail or not ok
                suffix = f"(= {epoch} baseline)" if ok else f"(baseline {epoch} {_fmt_num(ref)})"
                lines[name] = [f"{name}: {_fmt_num(n_diff)} differ{extra} {suffix}", ok]
            else:
                pct = (100.0 * n_diff / n_total) if n_total else 0.0
                ok = pct <= tol
                any_fail = any_fail or not ok
                if n_diff:
                    lines[name] = [f"{name}: {_fmt_num(n_diff)} differ{extra} ({pct:.3f}%)", ok]
                else:
                    lines[name] = [f"{name}: no differences{extra}", ok]
        else:  # a measured VALUE -> compare to the trusted reference value
            value = m.get("value")
            if ref is None:
                any_pending = True
                lines[name] = [f"{name}: {_fmt_num(value)}{unit_s} (no reference yet)", True]
            else:
                dev = (100.0 * (value - ref) / abs(ref)) if ref else (0.0 if value == ref else 100.0)
                ok = abs(dev) <= tol
                any_fail = any_fail or not ok
                if value == ref:
                    # "on_deviation": de test zet deze waarden zelf al in een note (t020's
                    # ankerregel), dus een eigen regel per metric zou dubbelop zijn. Alleen
                    # verbergen zolang de waarde exact klopt -- afwijkingen tonen altijd.
                    if metrics_display != "on_deviation":
                        lines[name] = [f"{name}: {_fmt_num(value)}{unit_s}", ok]
                else:
                    lines[name] = [f"{name}: {_fmt_num(value)}{unit_s} (ref {_fmt_num(ref)}, {_fmt_pct(dev)})", ok]

    # Optionele presentatieregels naast de metrics: tekst die de test zelf al goed
    # kan formuleren en die niet als getal te vangen is (t020: de per-familie-regels
    # met hun issue-links en expliciete skips). Zonder dit zou migreren naar .json
    # de celvorm weggooien, want een gevonden .json vervangt de legacy .txt volledig.
    # Elk item is {"key": ..., "text": ...} of een kale string; "ok": false licht op.
    for _i, _n in enumerate(doc.get("notes", [])):
        if isinstance(_n, dict):
            _key, _text, _ok = _n.get("key", f"note{_i}"), _n.get("text", ""), bool(_n.get("ok", True))
        else:
            _key, _text, _ok = f"note{_i}", str(_n), True
        if _text:
            lines[_key] = [_text, _ok]
            any_fail = any_fail or not _ok

    verdict = "False" if any_fail else ("reference pending" if any_pending else "OK")
    parsed = {"result": [verdict, True]}
    parsed.update(lines)

    verdir = os.path.basename(os.path.dirname(path))
    for a in doc.get("artifacts", []):
        kind, metric = a.get("kind", "artifact"), a.get("metric", "")
        label = f"{kind} ({metric})" if metric else kind
        parsed[f"artifact:{kind}:{metric}"] = [f"<a href='../{verdir}/{a.get('path')}'>{label}</a>", True]

    # "Gewijzigd"-vlag = de referentie-baseline (epoch) is bij DEZE versie gewisseld,
    # NIET per-versie drift (drift die ertoe doet staat al rood via de status). Zo
    # markeert het icoon waar een refset bewust is herijkt; latere versies in dezelfde
    # epoch krijgen 'm niet meer.
    parsed["_epoch_changed"] = [epoch_changed, True]
    parsed["_is_ref"] = [is_ref, True]
    # Optional human note attached to a reference epoch (references.json "note", issue #32):
    # WHY this baseline exists. Surfaced on the "ref" pill hover when this version is the epoch
    # source, and appended to the triangle hover where the epoch begins.
    parsed["_ref_note"] = ["; ".join(sorted(ref_notes)), True]
    parsed["_ref_lin"] = [ref_on_linux, True]
    parsed["_ref_srcs"] = [dict(ref_srcs), True]
    parsed["_ref_pending"] = [n_pending, True]
    # Triangle hover: name the refset now in force and the one the previous shown version
    # still used, so a refset whose own version isn't a column (the >=19.5.0 connect-change
    # baseline lives at 19.5.0, not a column) stays identifiable. We always compare against
    # this version's refset or an OLDER one -- never a newer version.
    _now = ", ".join(sorted(epoch_srcs))
    _was = ", ".join(sorted(epoch_prev_srcs))
    _hover = "comparison baseline (refset) changed at this version"
    if _now:
        _hover += f": now the {_now} reference"
    if prev_version is not None and _was:
        _hover += f"; the previous shown version ({prev_version}) used the {_was} reference"
    if epoch_notes:
        _hover += " — " + "; ".join(sorted(epoch_notes))
    parsed["_epoch_hover"] = [_hover if epoch_changed else "", True]
    return (verdict, parsed)

# --- t010 operator-coverage (informational) ---
# The t010 run dumps the running version's OperatorList group names next to its
# result (t010_operator_groups.txt). Combined with the (version-independent) Spec
# rows in Operator/cfg/Operator.dms this shows how many operator groups have a
# testje in that version; the untested names go to t010_operator_coverage.txt in
# the same result folder. GeoDMS only MEASURES (the dump); the report judges.
def _t010_spec_tested_ops() -> set:
    cfg_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "Operator", "cfg")
    files = [os.path.join(cfg_dir, "Operator.dms")] + sorted(glob.glob(os.path.join(cfg_dir, "Operator", "*.dms")))
    text = ""
    for fn in files:
        try:
            with open(fn, "r", encoding="latin-1") as f:
                text += f.read()
        except OSError:
            pass
    if not text:
        return set()
    ops = set()
    for spec_block in re.findall(r"attribute<string> Spec :\s*\[(.*?)\];", text, re.S):
        for row in re.findall(r"'([^']+)'", spec_block):
            if row.startswith("AGG|"):
                continue
            path, _, req = row.partition("|")
            # expliciete vereisten tellen als getest; daarnaast heten testcontainers
            # naar hun operator (…/<container>/test_attr), evt. met _op-suffix
            ops.update(r.strip().lower() for r in req.split(";") if r.strip())
            for seg in (s.lower() for s in path.split("/")[:-1]):
                ops.add(seg[:-3] if seg.endswith("_op") else seg)
    return ops

class _TargetsDict(dict):
    """Doellijst met familiekrediet: de for_each_*-suffixfamilie (1632
    lettercombinaties van een constructie) is als geheel gedocumenteerd via de
    wiki-pagina For_each (suffixgrammatica) en telt dus als gedocumenteerd
    zonder dat elke variantnaam in de doellijst staat."""
    def __contains__(self, key):
        return dict.__contains__(self, key) or str(key).lower().startswith("for_each_")

def _t010_documented_targets() -> dict:
    """{lowercase naam: (naam, wiki-categorie)} uit operator_coverage_targets.txt
    (gegenereerd door batch/make_operator_coverage_targets.py uit de wiki)."""
    fn = os.path.join(os.path.dirname(os.path.abspath(__file__)), "operator_coverage_targets.txt")
    targets = _TargetsDict()
    try:
        with open(fn, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                name, _, category = line.partition("\t")
                targets[name.lower()] = (name, category)
    except OSError:
        pass
    return targets

def _t010_exclusions() -> list:
    """[(fnmatch-patroon lowercase, reden)] uit operator_coverage_exclusions.txt.
    Een uitsluiting geldt alleen voor groepen ZONDER test (getest wint altijd)."""
    fn = os.path.join(os.path.dirname(os.path.abspath(__file__)), "operator_coverage_exclusions.txt")
    rules = []
    try:
        with open(fn, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                pattern, _, reason = line.partition("\t")
                rules.append((pattern.lower(), reason))
    except OSError:
        pass
    return rules

def _append_t010_coverage(parsed_indicators:dict, rdir:str):
    """Dispositie-model (engine = leidend): elke operator-groep van de draaiende
    versie is getest, nog-te-testen, of expliciet uitgesloten met reden. De
    wiki-doellijst is signalering (gedocumenteerd hoort getest; in-engine-maar-
    ongedocumenteerd = wiki-achterstand)."""
    groups_fn = f"{rdir}/t010_operator_groups.txt"
    if not os.path.isfile(groups_fn):
        return
    with open(groups_fn, "r", encoding="utf-8", errors="replace") as f:
        groups = [g for g in f.read().split(";") if g]
    if not groups:
        return
    tested = _t010_spec_tested_ops()
    targets = _t010_documented_targets()
    rules = _t010_exclusions()

    def exclusion_reason(low):
        for pattern, reason in rules:
            if fnmatch.fnmatchcase(low, pattern):
                return reason
        return None

    tested_g, excluded_g, todo_g = [], [], []
    for g in groups:
        low = g.lower()
        if low in tested:
            tested_g.append(g)
        else:
            reason = exclusion_reason(low)
            (excluded_g if reason else todo_g).append((g, reason))
    todo_doc = [g for g, _ in todo_g if g.lower() in targets]
    todo_undoc = [g for g, _ in todo_g if g.lower() not in targets]
    doc_excluded = [(g, r) for g, r in excluded_g if g.lower() in targets]
    doc_unmatched = sorted(t for t in targets if t not in {g.lower() for g in groups})

    with open(f"{rdir}/t010_operator_coverage.txt", "w", encoding="utf-8") as f:
        f.write(f"# gedocumenteerde operatoren in deze versie zonder test ({len(todo_doc)}):\n")
        for g in sorted(todo_doc, key=str.lower):
            f.write(f"{g}\t{targets[g.lower()][1]}\n")
        f.write(f"\n# ongedocumenteerde groepen zonder test ({len(todo_undoc)}) - triage: testen, uitsluiten of wiki bijwerken:\n")
        f.write("\n".join(sorted(todo_undoc, key=str.lower)) + "\n")
        f.write(f"\n# uitgesloten met reden ({len(excluded_g)}):\n")
        for g, r in sorted(excluded_g, key=lambda x: x[0].lower()):
            f.write(f"{g}\t{r}\n")
        if doc_excluded:
            f.write(f"\n# LET OP: gedocumenteerd maar uitgesloten ({len(doc_excluded)}) - wiki of uitsluiting aanpassen:\n")
            for g, r in sorted(doc_excluded, key=lambda x: x[0].lower()):
                f.write(f"{g}\t{r}\n")
        f.write(f"\n# wiki-namen zonder DocData-groep in deze versie ({len(doc_unmatched)}) - rewrite-macro's (RewriteExpr.lsp), aliassen of verwijderd:\n")
        for t in doc_unmatched:
            f.write(f"{targets[t][0]}\t{targets[t][1]}\n")

    # GEEN dekkingsregels in de rapportcel (feedback Jip): "X of X operator
    # groups" beschrijft de test-OPZET (per constructie 100% zolang de dekking
    # compleet is), niet de uitslag van deze run. De cel houdt: uitgevoerd-
    # telling, FAILING en de skip-samenvatting. De volledige dekkings- en
    # documentatiestand staat in t010_operator_coverage.txt (per versie) en op
    # de wiki-werklijstpagina.

def get_regression_test_result(status_code:int, regression_test:str, regression_test_folder:str, file_comparison:tuple, indicators:str=None, prev_indicators:dict={}, indicator_results_file:str=None, prev_version=None) -> tuple:

    # Did the experiment DECLARE a result indicator? If so its <result> is the
    # test's verdict and a missing file must NOT silently become a hollow "OK".
    declared_indicator = bool(indicator_results_file)
    rdir = _result_dir(regression_test_folder)  # <version>/result, or the flat folder if un-migrated
    if not indicators and indicator_results_file:
        # The cfg writes the file the experiment declared; read exactly that one
        # (its basename can be longer than the experiment name, e.g.
        # t810_ValLuisa -> t810_ValLuisa_Czech_LU_POP.txt).
        declared = f"{rdir}/{os.path.basename(indicator_results_file)}"
        if os.path.isfile(declared):
            with open(declared, "r") as f:
                indicators = f.read()

    if not indicators: # attempt get default indicators from experiment if not specified
        indicators_default_fn_txt = f"{rdir}/{regression_test}.txt"
        indicators_default_fn_xml = f"{rdir}/{regression_test}.xml"
        if os.path.isfile(indicators_default_fn_txt):
            with open(indicators_default_fn_txt, "r") as f:
                indicators = f.read()
        elif os.path.isfile(indicators_default_fn_xml):
            with open(indicators_default_fn_xml, "r") as f:
                indicators = f.read()
        else:
            # Prefer the real result .txt. The *.xml here are GeoDMS MetaInfo
            # sidecars (incl. *.result.xml written next to a migrated .result.json),
            # which have no <result> tag -- only fall back to .xml when there is no
            # .txt, and never to a *.result.xml sidecar.
            cands = sorted(glob.glob(f"{rdir}/{regression_test}*.txt"))
            if not cands:
                cands = sorted(c for c in glob.glob(f"{rdir}/{regression_test}*.xml")
                               if not c.endswith(".result.xml"))
            for cand in cands:
                with open(cand, "r") as f:
                    indicators = f.read()
                break

    if status_code == 99:
        return ("FCFAIL", {})

    if status_code == 15:
        return ("TIMEOUT", {})

    if status_code != 0:
        return (str(status_code), {})

    # Prefer the structured <test>.result.json (new standard) over the legacy tag
    # .txt; fall through to the legacy path on a parse error.
    json_cands = sorted(glob.glob(f"{rdir}/{regression_test}*.result.json"))
    if json_cands:
        try:
            return parse_result_json(json_cands[0], prev_indicators, prev_version)
        except Exception as e:
            warnings.warn(f"{regression_test}: unreadable result.json ({e}); using legacy result")

    if not indicators:
        # exit 0 but the declared result indicator is missing -> the test ran but
        # was never validated. Surface it (red) instead of a hollow "OK".
        if declared_indicator:
            return ("no result", {})
        # a check that is only partly possible on this build: say so in the cell (one grey
        # line, and the status hover) instead of a green that reads as a full pass
        _m = re.match(r"t\d+", regression_test)
        _lim = _LIMITED_CHECK_NOTE.get(_m.group(0)) if _m else None
        if _lim and not file_comparison:
            _ver = _try_parse_version(get_semantic_version_from_folder_name(os.path.basename(regression_test_folder)))
            if _ver is not None and _ver < Version(_lim[0]):
                return ("OK", {"result": ["OK", True], "limited": [_lim[1], True], "_limited": [_lim[1], True]})
        return ("OK", {})
    
    # compare previous with current indicators for flagging differences
    parsed_indicators = parse_indicators(indicators)
    if regression_test.startswith("t010"):
        _append_t010_coverage(parsed_indicators, rdir)   # voor de flag-loop, zodat wijzigingen t.o.v. de vorige versie oplichten
    _compress_skipped(parsed_indicators, rdir, regression_test)  # idem: compacte vorm diffstabiel tegen de vorige versie
    _label_failing(parsed_indicators)
    # drift against the previous shown version: a legacy .txt test reports no per-metric verdict,
    # so a changed line is information (amber Δ in the cell), not a failure (red)
    for indicator in parsed_indicators:
        if not indicator in prev_indicators:
            continue
        if parsed_indicators[indicator][0] != prev_indicators[indicator][0]:
            parsed_indicators[indicator].append("drift")

    if parsed_indicators.get("result"):    
        result_text = parsed_indicators["result"][0]
        if len(result_text)>15:
            
            #if "OK" in result_text:
            print(f"Compressing geodms result_text from '{result_text}' to 'OK'")
            result_text = "OK"
    else:
        warnings.warn(f"Experiment {regression_test} has no 'result' indicator")
        result_text = "no result"  # surface honestly (red), never crash / hollow OK

    return (result_text, parsed_indicators)

# --- Per-version-folder layout: log/ bin/ result/ html/. Reads fall back to the flat
# layout, so historical / not-yet-migrated folders keep working. ---
def _result_dir(folder:str) -> str:
    """GeoDMS result files (.result.json/.xml, legacy .txt) live in <folder>/result;
    fall back to the flat <folder> for folders not migrated to the new layout."""
    sub = f"{folder}/result"
    return sub if os.path.isdir(sub) else folder

def _bin_glob(folder:str) -> list:
    """*.bin under <folder>/bin, falling back to the flat <folder>."""
    sub = glob.glob(f"{folder}/bin/*.bin")
    return sub if sub else glob.glob(f"{folder}/*.bin")

def get_log_filename(result_folder:str, regression_test:str):
    return f"{result_folder}/log/{regression_test}.txt"

def get_profile_figure_filename(result_folder:str, regression_test:str):
    d = f"{result_folder}/html"
    os.makedirs(d, exist_ok=True)
    return f"{d}/{regression_test}.html"

def get_col_header(col:int, sorted_valid_result_folders:list) -> dict:
    result_folder_name, _,_ = sorted_valid_result_folders[col-1]
    major, minor, patch, flavor, architecture, sf, multithreading, local_machine_name, time, hash = parse_folder_name(result_folder_name)
    display_version = f"{major}.{minor}.{patch}" + (f".{flavor}" if flavor else "")
    return {"version":display_version, "build":"Release", "platform":architecture, "multi_tasking":multithreading, "computer_name":local_machine_name, "time":time, "hash":hash}

def get_result_col(experiment_file:str, sorted_valid_result_folders:list):
    col = 1
    experiment_filename = os.path.basename(experiment_file)
    foldername_from_experiment_file = experiment_filename.split("__")[0]
    for foldername, _,_ in sorted_valid_result_folders:
        if foldername == foldername_from_experiment_file:
            return col
        col+=1

    raise(Exception(f"col out of range regression: {col}"))

def get_result_row(regression_test:str, regression_test_names:list):
    row = 1
    for testname in regression_test_names:
        if testname == regression_test:
            return row
        row+=1
    return row

def collect_experiment_filenames_per_experiment(regression_tests:list, result_paths:dict, sorted_valid_result_folders:list) -> dict:
    regression_tests_experiment_filenames = {}
    for regression_test in regression_tests:
        regression_tests_experiment_filenames[regression_test] = []
        for experiment_folder, _, _ in sorted_valid_result_folders:
            experiment_folder_path = f"{result_paths["results_base_folder"]}/{experiment_folder}"
            experiment_filenames = get_all_experiments_from_experiment_folder(experiment_folder_path)
            for experiment_filename in experiment_filenames:
                experiment_name = get_experiment_name_from_experiment_filename(experiment_filename)
                if not experiment_name == regression_test:
                    continue
                regression_tests_experiment_filenames[regression_test].append(experiment_filename)
    return regression_tests_experiment_filenames

def test_sort_key(name:str):
    """Order test names by their numeric tNNN code (and sub-numbers), so e.g.
    t200 sorts before t1742 -- not alphabetically, where 't1742' < 't200'
    because '1' < '2'. t405_2 sorts before t405_3 via the sub-numbers."""
    m = re.match(r"t(\d+)((?:_\d+)*)", name)
    if not m:
        return (10**9, [], name)
    return (int(m.group(1)), [int(x) for x in m.group(2).split("_") if x], name)

def get_test_group(name:str):
    """Id of the model a test belongs to: the number of its test id, shared by the steps of one model
    (t643_1 ... t643_4 -> "t643"). Works on the test name as well as on the row title. None when the
    name starts with no test number or its number is not in _GROUPED_MODELS. The rows of one model are
    adjacent (test_sort_key)."""
    m = re.match(r"t(\d+)(?![A-Za-z\d])", name, re.IGNORECASE)
    group = f"t{m.group(1)}" if m else None
    return group if group in _GROUPED_MODELS else None

def get_all_regression_tests_by_name(result_paths:dict, valid_result_folders:list):
    regression_tests = []
    for result_folder in valid_result_folders:
        experiment_folder_path = f"{result_paths["results_base_folder"]}/{result_folder}"
        experiment_filenames = get_all_experiments_from_experiment_folder(experiment_folder_path)
        for experiment_filename in experiment_filenames:
            experiment_name = get_experiment_name_from_experiment_filename(experiment_filename)
            if experiment_name in regression_tests:
                continue
            regression_tests.append(experiment_name)
    return sorted(regression_tests, key=test_sort_key)

def sort_valid_result_folders_new_to_old(valid_result_folders:list) -> list:
    sorted_valid_result_folders = []
    for result_folder in valid_result_folders:
        time = get_datetime_from_folder_name(result_folder)
        version = Version(get_semantic_version_from_folder_name(result_folder))
        sorted_valid_result_folders.append((result_folder, time, version))
        sorted_valid_result_folders.sort(reverse=True, key=lambda x: (x[1], x[2]))
    return sorted_valid_result_folders

def build_prev_col_map(sorted_valid_result_folders:list) -> dict:
    """For each column (1-based, as used in `summaries`), the column to diff its
    indicators against = the "previous version". Flavor-aware: prefer the newest
    strictly-older result of the SAME flavor (e.g. 20.1.0.m -> 20.0.x.m), and if
    there is none, fall back to the newest strictly-older result with NO flavor
    (the mainline reference, e.g. 20.1.0.m -> 19.0.0). Returns col -> prev_col|None."""
    metas = []  # (col, flavor, version)
    for i, (folder, _, _) in enumerate(sorted_valid_result_folders):
        major, minor, patch, flavor, *_ = parse_folder_name(folder)
        metas.append((i + 1, flavor, Version(f"{major}.{minor}.{patch}")))
    prev_col_map = {}
    for col, flavor, ver in metas:
        same_flavor_older = [(c, v) for (c, f, v) in metas if f == flavor and v < ver]
        if same_flavor_older:
            prev_col_map[col] = max(same_flavor_older, key=lambda cv: cv[1])[0]
            continue
        mainline_older = [(c, v) for (c, f, v) in metas if f == "" and v < ver]
        prev_col_map[col] = max(mainline_older, key=lambda cv: cv[1])[0] if mainline_older else None
    return prev_col_map

def get_all_experiments_from_experiment_folder(experiment_folder_path:str):
    return _bin_glob(experiment_folder_path)

def get_experiment_name_from_experiment_filename(experiment_filename:str) -> str:
    return experiment_filename.split("__")[1][:-4]

# Set to True (by full.py for -all-versions) to drop the "<= version under test"
# filter below, so EVERY result folder in ResultsBaseDir becomes a report column
# -- including versions NEWER than the one whose run triggered the report.
report_include_all_versions = False

def get_valid_result_folders(version:str, result_paths:dict) -> list:
    valid_result_folders = []
    if not os.path.isdir(result_paths["results_base_folder"]):
        return valid_result_folders
    target = _try_parse_version(version)
    result_folder_candidates = os.listdir(result_paths["results_base_folder"])
    for candidate in result_folder_candidates:
        if not folder_is_results_folder(candidate):
            continue
        major, minor, patch, flavor, architecture, sf, multithreading, local_machine_name, time, hash = parse_folder_name(candidate)
        # Non-semver `version` (e.g. "local") is treated as newer than any
        # historical numeric version, so all candidates are valid for compare.
        if report_include_all_versions or target is None or Version(f"{major}.{minor}.{patch}") <= target:
            # Skip folders with no stored experiments (*.bin) -- they only
            # produce empty report columns. These are typically abandoned runs
            # or old preset-named folders (e.g. 20_0_1_x64-linux-cmake_... and
            # 20_0_1_x64-windows-{cmake,msbuild}_... instead of 20_0_1_{l,c,m}_...),
            # which carry 0 experiments.
            if not _bin_glob(f"{result_paths['results_base_folder']}/{candidate}"):
                continue
            valid_result_folders.append(candidate)

    return valid_result_folders

def folder_is_results_folder(result_folder_name:str) -> bool:
    # A result folder starts with a numeric major_minor_patch version. Accepts
    # both the current short names (e.g. 20_1_0_m, 20_1_0_m_<ts>_<hash>) and the
    # historical long names (e.g. 17_4_5_x64_SF_C1C2C3_OVSRV07[_<ts>_<hash>]).
    parts = result_folder_name.split("_")
    if len(parts) < 3:
        return False
    major, minor, patch = parts[0:3]
    return major.isdigit() and minor.isdigit() and patch.isdigit()

def parse_folder_name(result_folder_name:str) -> list:
    """Always returns 10 elements:
    [major, minor, patch, flavor, arch, sf, multitask, machine, time, hash].
    Parsed by content so both the current short names (20_1_0_m[_<ts>_<hash>])
    and historical long names (17_4_5_x64_SF_C1C2C3_OVSRV07[_<ts>_<hash>]) work;
    fields absent in a given name come back as empty strings."""
    parts = result_folder_name.split("_")
    major, minor, patch = (parts + ["", "", ""])[0:3]
    rest = parts[3:]
    # trailing timestamp(14 digits) + abbreviated hash
    time = hash = ""
    if len(rest) >= 2 and re.fullmatch(r"\d{14}", rest[-2]):
        time, hash = rest[-2], rest[-1]
        rest = rest[:-2]
    flavor = ""
    if rest and re.fullmatch(r"[a-z]", rest[0]):          # single-letter flavor (m/c/l)
        flavor, rest = rest[0], rest[1:]
    arch = ""
    if rest and re.match(r"x(64|86)", rest[0]):           # x64, x86, x64-windows-msbuild, ...
        arch, rest = rest[0], rest[1:]
    sf = ""
    if rest and rest[0] == "SF":                          # vestigial status-flags marker
        sf, rest = rest[0], rest[1:]
    multitask = ""
    if rest and re.fullmatch(r"[SC]1[SC]2[SC]3", rest[0]):
        multitask, rest = rest[0], rest[1:]
    machine = rest[0] if rest else ""
    return [major, minor, patch, flavor, arch, sf, multitask, machine, time, hash]

def get_datetime_from_folder_name(result_folder_name:str) -> datetime:
    # Timestamp is the 14-digit part (present only for local-build folders).
    for part in result_folder_name.split("_"):
        if re.fullmatch(r"\d{14}", part):
            return datetime.strptime(part, r'%Y%m%d%H%M%S')
    return datetime(1970, 1, 1)

def get_semantic_version_from_folder_name(result_folder_name:str):
    major, minor, patch, *_ = parse_folder_name(result_folder_name)
    return f"{major}.{minor}.{patch}"

def get_display_version_from_folder_name(result_folder_name:str) -> str:
    """Numeric version + optional flavor suffix, e.g. "20.0.0.c" or "17.9.5"."""
    major, minor, patch, flavor, *_ = parse_folder_name(result_folder_name)
    return f"{major}.{minor}.{patch}" + (f".{flavor}" if flavor else "")

def get_version_range(valid_result_folders:list) -> tuple:
    """Returns (newest_display, oldest_display) where the strings include any
    flavor suffix so reports for different flavors land in distinct files."""
    if not valid_result_folders:
        return ("", "")
    newest_numeric = get_semantic_version_from_folder_name(valid_result_folders[0])
    oldest_numeric = newest_numeric
    newest_display = get_display_version_from_folder_name(valid_result_folders[0])
    oldest_display = newest_display
    for result_folder_name in valid_result_folders:
        version = get_semantic_version_from_folder_name(result_folder_name)
        display = get_display_version_from_folder_name(result_folder_name)
        if Version(version) > Version(newest_numeric):
            newest_numeric = version
            newest_display = display
        if Version(version) < Version(oldest_numeric):
            oldest_numeric = version
            oldest_display = display
    return (newest_display, oldest_display)

def get_full_regression_test_environment_string(local_machine_parameters:dict, geodms_paths:dict, regression_test_paths:dict, result_paths:dict) -> str:
    full_regression_test_string = ""
    for key in local_machine_parameters:
        value = local_machine_parameters[key]
        full_regression_test_string = f"{full_regression_test_string};{key}={value}"

    for key in geodms_paths:
        value = geodms_paths[key]
        full_regression_test_string = f"{full_regression_test_string};{key}={value}"
    
    for key in regression_test_paths:
        value = regression_test_paths[key]
        full_regression_test_string = f"{full_regression_test_string};{key}={value}"
    
    for key in result_paths:
        value = result_paths[key]
        full_regression_test_string = f"{full_regression_test_string};{key}={value}"

    return full_regression_test_string[1:]

def import_module_from_path(path):
    module_name = os.path.splitext(os.path.basename(path))[0]  # Extract "module" from "module.py"

    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None:
        raise ImportError(f"Can't find spec for {module_name} at {path}")
    
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    globals()[module_name] = module  # Inject into global namespace
    spec.loader.exec_module(module)
    
    return module

def get_geodms_paths(version:str) -> dict:
    assert(version)
    geodms_profiler_env_key = f"%GeodmsProfiler%"
    geodms_profiler = os.path.expandvars(geodms_profiler_env_key)
    geodms_paths = {}
    geodms_paths["GeoDmsPlatform"] = "x64"
    geodms_paths["GeoDmsPath"] = os.path.expandvars(f"%ProgramFiles%/ObjectVision/GeoDms{version}")
    geodms_paths["GeoDmsProfilerPath"] = geodms_profiler if geodms_profiler_env_key!=geodms_profiler else f"{geodms_paths["GeoDmsPath"]}/profiler.py"
    geodms_paths["GeoDmsRunPath"] = f"{geodms_paths["GeoDmsPath"]}/GeoDmsRun.exe"
    geodms_paths["GeoDmsGuiQtPath"] = f"{geodms_paths["GeoDmsPath"]}/GeoDmsGuiQt.exe"
    return geodms_paths

def get_git_repo_latest_commit_timestamp_and_hash(local_git_repo:str) -> list[datetime, str]:
    if local_git_repo == "latest":
        time_object_full = datetime.now()
        time_object = time_object_full.replace(minute=0, second=0, microsecond=0)
        abbreviated_hash = "latest"
        return [time_object, abbreviated_hash]

    # check if repo is clean
    repo_porcelain_status = str(subprocess.check_output(r"git status --porcelain", cwd=local_git_repo))
    if len(repo_porcelain_status)>4:
        raise(Exception("git repo has non-empty porcelain status, use 'latest' or make sure there are no uncommitted changes"))

    # commit time
    commit_time = str(subprocess.check_output(r"git show -s --format=%cd --date=format:%Y%m%d%H%M%S HEAD", cwd=local_git_repo))
    commit_time = commit_time[2:-3]
    time_object = datetime.strptime(commit_time, r'%Y%m%d%H%M%S')

    # abbreviated hash
    abbreviated_hash = str(subprocess.check_output(r"git show -s --format=%h HEAD", cwd=local_git_repo))
    abbreviated_hash = abbreviated_hash[2:-3]

    return [time_object, abbreviated_hash]

def get_result_folder_name(version:str, geodms_paths:dict, MT1:str, MT2:str, MT3:str, local_git_repo:str=None) -> str:
    # datetime format: git show
    # Folder identity = version (incl. flavor), e.g. "20_1_0_m". Architecture
    # (always x64 since 32-bit is gone), the SF/multitasking flags (dropped from
    # the report) and the machine name (one ResultsBaseDir holds one machine's
    # results) are no longer encoded. Local builds still get a timestamp+hash
    # suffix to distinguish successive builds of the same version.
    folder_name = version.replace(".", "_")
    if local_git_repo:
        latest_commit_timestamp, abbreviated_hash = get_git_repo_latest_commit_timestamp_and_hash(local_git_repo)
        folder_name = f"{folder_name}_{latest_commit_timestamp.strftime('%Y%m%d%H%M%S')}_{abbreviated_hash}"
    return folder_name

def get_result_paths(geodms_paths:dict, regression_test_paths:dict, version:str, MT1:str, MT2:str, MT3:str) -> dict:
    result_paths = {}
    # Results tree base. Prefer the configured ResultsBaseDir (full.py sets it
    # from the RegressionResultsDir setting, default {LocalDataDir}/GeoDMS-Test)
    # so results live under C:\LocalData, not the source/tst tree. Falls back to
    # TstDir for callers that don't set it (legacy behavior).
    result_base = regression_test_paths.get("ResultsBaseDir") or regression_test_paths["TstDir"]
    result_paths["results_base_folder"] = f"{result_base}/Regression/GeoDMSTestResults"
    result_paths["results_folder"] = f"{result_paths["results_base_folder"]}/{get_result_folder_name(version, geodms_paths, MT1, MT2, MT3)}"
    result_paths["results_log_folder"] = f"{result_paths["results_folder"]}/log"
    return result_paths

def get_local_machine_name() -> str:
    return platform.node()

def header_stuff_to_be_removed_in_future(local_machine_parameters:dict, result_paths:dict, MT1:str, MT2:str, MT3:str):
    """
    needed for:
    regression/cfg/stam.dms /results/VersionInfo/results_folder results/VersionInfo/all /results/VersionInfo/ComputerName /results/VersionInfo/RegionalSettings
    operator/cfg/operator.dms /results/Regression/results_folder /results/Regression/t010_operator_test
    """
    local_machine_name = get_local_machine_name()
    date_format = "YYYYMMDD"
    status_flags = f"{MT1}{MT2}{MT3}"

    if not os.path.exists(local_machine_parameters["tmpFileDir"]):
        os.makedirs(local_machine_parameters["tmpFileDir"])

    with open(f"{local_machine_parameters["tmpFileDir"]}/computername.txt", "w") as f:
        f.write(local_machine_name)

    with open(f"{local_machine_parameters["tmpFileDir"]}/date_format.txt", "w") as f:
        f.write(date_format)

    with open(f"{local_machine_parameters["tmpFileDir"]}/statusflags.txt", "w") as f:
        f.write(status_flags)

    result_data_dir = f"{result_paths["results_folder"]}/result"
    os.makedirs(result_data_dir, exist_ok=True)
    with open(f"{local_machine_parameters["tmpFileDir"]}/results_folder.txt", "w") as f:
        f.write(result_data_dir)
    return

def get_table_title_html_template() -> str:
    return '<td class="corner"><div class="report-title">@@@TITLE@@@</div></td>\n'

def get_table_col_header_html_template() -> str:
    return '<td class="colhdr"><div class="ver">@@@VERSION@@@</div>\
    <div class="subhdr">@@@GITSHORTHASH@@@</div>\
    <div class="subhdr">@@@TOTALTIME@@@ &middot; @@@SUCCESSRATIO@@@ ok</div></td>\n'

    #'<td style="border-right: 0px; border-bottom: 1px solid #BEBEE6; box-shadow: 0 1px 0 #FFFFFF; padding: 0px;"><B>@@@VERSION@@@</B><BR>\
    #<B>Release</B><BR>\
    #<B>@@@PLATFORM@@@</B><BR>\
    #<B>@@@MULTITASKING@@@</B><BR>\
    #<B>@@@COMPUTER_NAME@@@</B><BR> </td>\n'

def get_table_header_row(summary_row:list) -> str:
    table_header_row = get_table_title_html_template()
    table_header_row = table_header_row.replace("@@@TITLE@@@", summary_row[0])
    for summary_col_header in summary_row[1:]:
        table_col_header = get_table_col_header_html_template()
        table_col_header = table_col_header.replace("@@@GITSHORTHASH@@@", summary_col_header["hash"])
        table_col_header = table_col_header.replace("@@@VERSION@@@", summary_col_header["version"])
        table_col_header = table_col_header.replace("@@@PLATFORM@@@", summary_col_header["platform"])
        table_col_header = table_col_header.replace("@@@TOTALTIME@@@", format_duration(summary_col_header["total_duration"]))
        table_col_header = table_col_header.replace("@@@SUCCESSRATIO@@@", f"{summary_col_header["success_ratio"][0]}/{summary_col_header["success_ratio"][1]}")
        table_col_header = table_col_header.replace("@@@COMPUTER_NAME@@@", summary_col_header["computer_name"])
        table_header_row += table_col_header
        
    return f'<tr class="hdr">{table_header_row}</tr>'

# The tests (steps) of one model share the number of their test id; a model in _GROUPED_MODELS with
# more than one test gets a row of its own above its steps, with the sum of the steps per version.
# The list holds the chains of RSopen and the network model; other tests with more than one row to a
# number, like t810 with its indicator row, keep their rows as they are.
_GROUPED_MODELS = ("t405", "t406", "t407", "t641", "t642", "t643")
_GROUP_SEVERITY = {"ok": 0, "warn": 1, "timeout": 2, "fail": 3}   # css class of a verdict -> how bad; the worst step decides
_GROUP_KEY_LINES = 4   # lines of the last step's measurement shown in the model row

def _split_test_name(name:str) -> tuple:
    """('t643.1', ['RSopen', 'BaseData', 'Run1']) from 'T643 1 RSopen BaseData Run1': the dotted
    code of the test (as get_test_code, without its 'real' mark) and the words that describe it."""
    m = re.match(r"(t\d+(?:[ _]\d+(?![A-Za-z]))*)\s*(.*)", name, re.IGNORECASE)
    if not m:
        return name, []
    return re.sub(r"[ _]+", ".", m.group(1).strip()).lower(), m.group(2).split()

def get_group_title(group:str, step_names:list) -> tuple:
    """(title of a model row, number of descriptive words in it): the model id plus the words all
    its steps start with ('t643 RSopen'; just the id when they share none)."""
    common = []
    for same in zip(*[_split_test_name(name)[1] for name in step_names]):
        if len(set(same)) != 1:
            break
        common.append(same[0])
    return " ".join([group] + common), len(common)

def _step_label(name:str, n_common:int) -> str:
    """'t643.3 Allocatie Y2040': a step by its code and the words that tell it from the other steps."""
    code, words = _split_test_name(name)
    return " ".join([code] + words[n_common:])

def _key_numbers(parsed:dict, step_label:str) -> str:
    """The head of the measurement of the last step, for the model row: the failing lines first,
    then the top of the list, at most _GROUP_KEY_LINES; the step row below has all of them."""
    lines = [k for k in parsed if k not in _INDICATOR_NON_LINES]
    chosen = set(sorted(lines, key=lambda k: bool(parsed[k][1]))[:_GROUP_KEY_LINES])   # failing (False) sorts first
    html = get_indicator_part_from_parsed_results({k: parsed[k] for k in lines if k in chosen})[0]
    if not html:
        return ""
    more = f'<div class="gmore">+{len(lines) - len(chosen)} more in {step_label}</div>' if len(lines) > len(chosen) else ""
    return f'<div class="gkey" title="measurement of {_esc_attr(step_label)}">{html}</div>{more}'

def _group_cell(steps:list):
    """The cell of a model in one version column, made of the cells of its steps: `steps` is
    [(test name, cell)] of the steps that have a result in this column, in step order. Duration is
    the sum, memory the highest of the steps. The cells themselves stay in "steps", for the
    comparison with the baseline run over the steps both runs have. None when no step has a result."""
    if not steps:
        return None
    cells = [cell for _, cell in steps]
    return {"version": cells[0]["version"], "flavor": cells[0].get("flavor"), "steps": dict(steps),
            "duration": sum(c["duration"] for c in cells),
            "highest_commit": max(c["highest_commit"] for c in cells),
            "highest_rss": max(c.get("highest_rss") or 0 for c in cells)}

# The short name of a step of a model, by its code (model.step); the steps of t407 and t642 are named
# after those of t406 and t643 (_DESCRIPTION_SIBLINGS). Runs of a model that share that code show as
# one row (one GeoDmsRun each: the two sources, the six components, the seven merges, the base data in
# three runs, the two sight years ...), with the description of _STEP_DESCRIPTIONS.
_STEP_TITLES = {
    "t405.1": "Prepare data", "t405.2": "No fence", "t405.3": "Fence",
    "t406.1": "Sources", "t406.2": "Legs", "t406.3": "PT chains", "t406.4": "Car caches", "t406.5": "Components",
    "t406.6": "Merges", "t406.7": "Merge counts", "t406.8": "Measurement",
    "t641.1": "Base data", "t641.2": "Allocation",
    "t643.1": "Base data", "t643.2": "Variant data", "t643.3": "Allocation", "t643.4": "Measurement",
}
_STEP_DESCRIPTIONS = {
    "t406.1": "The OSM network cache and the GTFS cache of the analysis day, one run each.",
    "t406.5": "The outputs of the six components: WW, CC, Car, W_PT_W, Crm_PT_W and Crm_PT_ovfC, one run each.",
    "t406.6": "The seven merges of ModelParameters/MergeVariants, one run each; they write the counts per origin block.",
    "t406.7": "The counts over all origin blocks of the seven merges, one run each, read from the files of the merge.",
    "t643.1": "The base data, in the three runs of the production script (Generate_Run1 to Run3).",
    "t643.2": "The variant data of BAU, in two runs (Generate_Run1 and Run2).",
    "t643.3": "The land-use allocation of WLO hoog BAU for sight years 2040 and 2050, one run each.",
}

def _step_key(code:str) -> str:
    """'t406.5' for 't407.5.3': the model.step part of a step code, with the model of the sibling
    whose names and descriptions it shares."""
    parts = code.split(".")
    model = _DESCRIPTION_SIBLINGS.get(parts[0], parts[0])
    return ".".join([model] + parts[1:2])

def _step_title(code:str) -> str:
    """'t406.2 Legs': a step code with its short name, when it has one."""
    name = _STEP_TITLES.get(_step_key(code)) if code.count(".") >= 1 else None
    return f"{code} {name}" if name else code

def _step_title_html(code:str) -> str:
    """_step_title as html: the code grey, the name in the colour of the text."""
    name = _STEP_TITLES.get(_step_key(code)) if code.count(".") >= 1 else None
    return f'<span class="scode">{code}</span>{name}' if name else f'<span class="scode">{code}</span>'

# The name of a model row where the words its steps share do not say it, and the line under it.
_GROUP_TITLES = {"t405": "t405 NetworkModel NL", "t406": "t406 NetworkModel NL", "t407": "t407 NetworkModel NL", "t408": "t408 NetworkModel OD pair", "t409": "t409 NetworkModel country"}
_GROUP_SUBTITLES = {
    "t405": "model code of 15 July 2024 (NetworkModel_PBL 7b712715, the closest commit), timetable of 28 September 2022: input data, then a tiled run without and with fence",
    "t406": "copy of the model of December 2026 (BAG 8 October, timetable 13 October 2026): Wijk areas of Utrecht, 4 departure moments",
    "t407": "as t406, with 2 departure moments",
    "t408": "as t406, one OD pair (Amersfoort Wijk 02 to Utrecht Binnenstad, 07:00), eight sets of settings, through UpdateAll.cmd",
    "t409": "as t406, all Wijk areas of the country, chains from all stops, 1 departure moment, through UpdateAll.cmd",
    "t641": "RSopen 2025 H2 (branch RegressieTest_wLB, revision 55cf66), national, target year 2050",
    "t642": "RSopen tag v2026.12 (9081295e), Noord-Holland, 2040 and 2050",
    "t643": "RSopen tag v2026.12 (9081295e), national, 2040 and 2050",
}

def _fold_key(name:str):
    """'t406.5' for a step of a model (t406_5_3, one of the six components; t643_3 Y2040): the steps
    that share it show as one row when there is more than one (get_table_rows)."""
    parts = _split_test_name(name)[0].split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else None

def get_table_group_row(result_paths:dict, group:str, step_rows:list, header_row:list=None, fold_of:tuple=None) -> str:
    """The row of a model above its steps (`step_rows`, the summary rows that share the id `group`).
    Per version column: the total duration (sum of the steps), the highest memory, the worst verdict
    with the step it comes from, and the head of the measurement of the last step. Duration and memory
    are compared with the same baseline run as a test row (_perf_baselines), over the steps both runs
    have, so a version that lacks a step does not read as faster. Clicking the name shows or hides
    the steps (toggle_group); this row itself is always visible.
    With `fold_of` = (code, words of the model title) the same row stands among the steps instead, for
    the steps that share `code` (_fold_key): a step row of the model, folded like it, whose name opens
    its cells in every column."""
    step_names = [row[0] for row in step_rows]
    title, n_common = get_group_title(group, step_names)
    n_steps = len(step_rows)
    if fold_of:
        code, n_model = fold_of
        title = _step_title(code)
        desc = _STEP_DESCRIPTIONS.get(_step_key(code)) or get_test_description(step_names[0])
    else:
        title = _GROUP_TITLES.get(group, title)
        desc = get_test_description(group)
    tip = f"{desc} " if desc else ""
    group_row = [title] + [_group_cell([(row[0], row[col]) for row in step_rows if row[col]]) for col in range(1, len(step_rows[0]))]
    _test_keys = [group] + [get_test_code(name).split(" ")[0].replace(".", "_") for name in step_names]
    _baseline, _label, _perf_role = _perf_baselines(group_row, _test_keys)
    det_class = "grpdet"
    if fold_of:
        det_class = f"folddet_{fold_of[0].replace('.', '_')}"
        group_row_html = (f'<td class="testname"><button onclick="expand_test_row(\'{det_class}\')" title="{_esc_attr(tip)}({n_steps} runs together; click to expand/collapse all versions)">{_step_title_html(fold_of[0])}</button>'
                          f'<div class="testdesc">{_esc_attr(desc)}</div></td>\n')
    else:
        _sub = _GROUP_SUBTITLES.get(group)
        # a test of the heavy tier runs only with -heavy: its empty cells are expected, the tag says why
        _heavy = f' <span class="tiertag" title="{_esc_attr(_HEAVY_TIER_NOTE[group].replace("not run in this round: ", ""))}">heavy</span>' if group in _HEAVY_TIER_NOTE else ""
        group_row_html = (f'<td class="testname grp"><button onclick="toggle_group(\'{group}\')" title="{_esc_attr(tip)}({n_steps} steps; click to show or hide them)">{_esc_attr(title)}</button>{_heavy}'
                          + (f'<div class="gsub">{_esc_attr(_sub)}</div>' if _sub else "") + '</td>\n')
    for _col, cell in enumerate(group_row[1:], start=1):
        if not cell:
            group_row_html += get_empty_table_row_col_html(_empty_cell_note(title, header_row, _col))
            continue
        steps = list(cell["steps"].items())
        # verdict = the worst step; of equally bad steps the first, since later steps mostly fail because an earlier one did
        worst = None
        for name, step_cell in steps:
            label, css, code = get_status_meta(step_cell["status"])
            if worst is None or _GROUP_SEVERITY.get(css, 0) > _GROUP_SEVERITY.get(worst[2], 0):
                worst = (name, step_cell, css, label, code)
        worst_name, worst_cell, css, label, code = worst
        n_not_ok = sum(1 for _, step_cell in steps if get_status_meta(step_cell["status"])[1] != "ok")
        if css == "ok":
            basis, note = f"all {len(steps)} steps with a result are ok", ""
        else:
            step = _step_label(worst_name, n_common)
            basis = f"{step}: {_verdict_basis(worst_cell)}"
            note = f'<div class="gnote">at {_esc_attr(step)}{f" and {n_not_ok - 1} more" if n_not_ok > 1 else ""}</div>'
        # duration and memory against the baseline run of this row, over the steps both runs have
        _pref = _baseline(cell)
        _pbl = _label(_pref)
        _both = [name for name in cell["steps"] if _pref and name in _pref["steps"]]
        _completed = all(_ran_to_completion(c["status"]) for c in cell["steps"].values())
        _cur_dur = sum(cell["steps"][name]["duration"] for name in _both)
        _base_dur = sum(_pref["steps"][name]["duration"] for name in _both)
        _cur_mem = max((cell["steps"][name]["highest_commit"] for name in _both), default=0)
        _base_mem = max((_pref["steps"][name]["highest_commit"] for name in _both), default=0)
        _dcls = _duration_class(_cur_dur, _base_dur, _completed)
        _mcls = _memory_class(_cur_mem, _base_mem, _completed)
        _over = f", over the {len(_both)} steps both runs have" if _pref and not len(_both) == len(cell["steps"]) == len(_pref["steps"]) else ""
        _vs = f" vs {_pbl}{_over}" if _pref else ""
        _dtitle = f"total duration{_vs}"
        _mtitle = f"highest peak committed memory (vms) of the steps{_vs}"
        _dval = format_duration(cell["duration"])
        _dspan = f'<span class="{_dcls}" title="{_dtitle}">{_dval}</span>' if _dcls else _dval
        _mval = f"cmt {fmt_gb(cell['highest_commit'])} GB"
        _mspan = f'<span title="highest peak physical memory (rss) of the steps">fys {fmt_gb(cell["highest_rss"])} GB</span> &middot; '
        _mspan += f'<span class="{_mcls}" title="{_mtitle}">{_mval}</span>' if _mcls else f'<span title="{_mtitle}">{_mval}</span>'
        _pbadge = ""
        if _mcls:
            _pbadge += f'<span class="perfbadge {_mcls}" title="{_mtitle}">mem {_signed_pct(_cur_mem, _base_mem)}</span>'
        if _dcls:
            _pbadge += f'<span class="perfbadge {_dcls}" title="{_dtitle}">dur {_signed_pct(_cur_dur, _base_dur)}</span>'
        _role = _perf_role(cell)
        _pills = f'<span class="pills"><span class="{"refpill perfref noted" if " — " in _role else "refpill perfref"}" title="{_esc_attr(_role)}">perf</span></span>' if _role else ""
        _steps_txt = f"{len(steps)} steps" if len(steps) == n_steps else f'<span class="gpart" title="only {len(steps)} of the {n_steps} steps of this model have a result for this version">{len(steps)} of {n_steps} steps</span>'
        last_name, last_cell = steps[-1]
        # folded like a test cell: the verdict line shows, the totals and the measurement open with the model
        group_row_html += (f'<td class="cell {css}"><details class="grpdet {det_class}"><summary><div class="gsum"><span class="sleft"><span class="pill {css}" title="{_esc_attr(basis)}">{label}</span><span class="code">{code}</span>{_pbadge}</span>{_pills}</div>'
                           f'{note}</summary><div class="meta">total {_dspan} &middot; {_steps_txt}</div><div class="metrics">peak {_mspan}</div>'
                           f'{_key_numbers(last_cell["results"][1], _step_label(last_name, n_common))}</details></td>\n')
    return f'<tr class="{"step" if fold_of else "grp"}" data-grp="{group}">{group_row_html}</tr>\n'

def get_table_rows(result_paths:dict, regression_test_summaries:list[list]) -> str:
    rows = ""    
    header_row = regression_test_summaries[0] if regression_test_summaries else None
    # the rows of each model that has more than one test, for the model row above them
    model_rows = {}
    for summary_row in regression_test_summaries[1:]:
        model_rows.setdefault(get_test_group(summary_row[0]), []).append(summary_row)
    for index, summary_row in enumerate(regression_test_summaries):
        if index == 0:
            rows += get_table_header_row(summary_row)
            continue
        group = get_test_group(summary_row[0])
        if group and len(model_rows[group]) > 1:
            if summary_row is model_rows[group][0]:
                rows += get_table_group_row(result_paths, group, model_rows[group], header_row)
            # steps three levels deep (t406_5_1 ... t406_5_6) show as one row, at the place of the first
            fold = _fold_key(summary_row[0])
            if fold:
                block = [row for row in model_rows[group] if _fold_key(row[0]) == fold]
                if len(block) > 1:
                    if summary_row is block[0]:
                        n_model = get_group_title(group, [row[0] for row in model_rows[group]])[1]
                        rows += get_table_group_row(result_paths, group, block, header_row, fold_of=(fold, n_model))
                    continue
        else:
            group = None   # a model with a single test gets no model row, and its row stays as it is
        rows += get_table_regression_test_row(result_paths, summary_row, header_row, group)
    return rows

def render_regression_test_result_html(version_range:tuple, result_paths:dict, regression_test_summaries:dict) -> str:
    result_html = '<!DOCTYPE html>\
    <html>\
        <link href="https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined" rel="stylesheet" />\
        <head>\
            <meta charset="UTF-8">\
            <style>\
              body { font-family: "Aptos","Aptos Display","Segoe UI Variable","Segoe UI",system-ui,-apple-system,sans-serif; color:#1c1c1a; background:#fbfbfa; margin:20px; font-size:13px; }\
              table.report { border-collapse:separate; border-spacing:0; }\
              table.report td { padding:7px 10px; vertical-align:top; border-bottom:1px solid #ececE6; }\
              tr.hdr td { border-bottom:1.5px solid #d7d7d0; position:sticky; top:0; background:#fbfbfa; }\
              td.corner .report-title { font-weight:500; font-size:16px; white-space:nowrap; }\
              td.colhdr .ver { font-weight:500; font-size:14px; }\
              td.colhdr .subhdr { color:#86867e; font-size:11.5px; }\
              td.testname { white-space:nowrap; font-weight:500; }\
              td.testname button { border:0; background:transparent; font:inherit; font-weight:500; color:#1c1c1a; cursor:pointer; padding:0; text-align:left; }\
              td.testname button:hover { color:#534ab7; text-decoration:underline; }\
              td.cell { border-left:3px solid transparent; }\
              td.cell.ok { background:#d6efce; border-left-color:#2e9e5b; }\
              td.cell.fail { background:#ffd1d1; border-left-color:#d6453d; }\
              td.cell.warn { background:#ffe4b8; border-left-color:#d98a1f; }\
              td.cell.skip { background:#ececE8; border-left-color:#b8b8b0; }\
              summary { cursor:pointer; list-style:none; outline:none; display:flex; align-items:center; flex-wrap:wrap; gap:3px 8px; } summary::-webkit-details-marker { display:none; }\
              .pill { display:inline-flex; align-items:center; line-height:1; font-size:11.5px; font-weight:500; padding:3px 10px; border-radius:999px; color:#fff; }\
              .pill.ok { background:#2e9e5b; } .pill.fail { background:#d6453d; } .pill.warn { background:#cf8420; } .pill.timeout { background:#3a78c2; } .pill.skip { background:#9a9a92; }\
              .pill.noted { cursor:help; } .pill.noted::after { content:\"\\2009*\"; }\
              .code { color:#a6a69e; font-size:11px; } .code:empty { display:none; }\
              .meta { color:#6b6b64; font-size:11.5px; margin-top:6px; white-space:nowrap; }\
              .metrics { color:#444441; font-size:12px; margin-top:3px; white-space:nowrap; font-variant-numeric:tabular-nums; }\
              .ind { margin-top:6px; padding-top:5px; border-top:1px solid #ececE6; font-size:11.5px; color:#5f5e5a; }\
              .ind-line.changed { color:#a32d2d; font-weight:500; }\
              .ind-line.drift { color:#7a5c00; cursor:help; } .ind-line.drift::before { content:\"\\0394 \"; }\
              td.testname .testdesc { font-weight:400; font-style:italic; color:#86867e; font-size:11px; white-space:normal; max-width:300px; margin-top:3px; display:none; }\
              tr:has(td.cell details[open]) td.testname .testdesc { display:block; }\
              .flag { color:#a32d2d; font-size:11px; font-weight:500; white-space:nowrap; }\
              .perf-warn { color:#b8860b; font-weight:600; }\
              .perf-bad { color:#a32d2d; font-weight:700; }\
              .perf-good { color:#1f6f3f; font-weight:600; }\
              .perfbadge { font-size:10px; font-weight:600; white-space:nowrap; }\
              /* status and badges on the left, the ref/perf pills in a corner of their own on the right: in a narrow column they stack instead of dropping to a line below */\
              summary, .gsum { flex-wrap:nowrap !important; align-items:flex-start !important; }\
              .tiertag { font-size:10px; font-weight:500; color:#86867e; border:1px solid #d7d7d0; border-radius:9px; padding:1px 6px; margin-left:4px; cursor:help; vertical-align:1px; }\
              .sleft { display:flex; flex-wrap:wrap; align-items:center; gap:3px 8px; flex:1 1 auto; min-width:0; }\
              .pills { margin-left:auto; display:inline-flex; flex-wrap:wrap; justify-content:flex-end; gap:3px 4px; flex:0 1 auto; min-width:0; }\
              .refpill { display:inline-flex; flex:none; white-space:nowrap; align-items:center; line-height:1; background:#2d6da3; color:#fff; font-size:10px; font-weight:600; padding:3px 7px; border-radius:9px; letter-spacing:.3px; }\
              .refpill.noted { cursor:help; box-shadow:0 0 0 1.5px #cfe0ef; } .refpill.noted::after { content:\"\\2009*\"; }\
              /* alleen tijd/geheugen-basislijn, geen referentiewaarde: doffer dan de echte ref-pil */\
              .refpill.perfref { background:#8fa9bd; cursor:help; }\
              .links { margin-top:7px; font-size:11px; } .links a { color:#9a9a92; text-decoration:none; margin-right:9px; }\
              .links a:hover { color:#534ab7; text-decoration:underline; }\
              .colbar { margin:0 0 14px; display:flex; flex-wrap:wrap; gap:6px; align-items:center; }\
              .colbar .lbl { color:#86867e; font-size:11.5px; margin-right:2px; }\
              .colchip { border:1px solid #c9c9c0; background:#eef0ef; color:#1c1c1a; font:inherit; font-size:11.5px; padding:3px 10px; border-radius:999px; cursor:pointer; }\
              .colchip.off { background:#fbfbfa; color:#b0b0a8; text-decoration:line-through; border-style:dashed; }\
              .colpreset { border:0; background:transparent; color:#534ab7; font:inherit; font-size:11.5px; cursor:pointer; text-decoration:underline; margin-left:2px; }\
              .legend { color:#86867e; font-size:11.5px; margin:-6px 0 14px; } .legend .refpill { font-size:9px; padding:2px 6px; }\
              /* model row above its steps: the steps are only hidden by the script (class collapsed), so without it every row shows */\
              tr.grp td.testname button { font-weight:600; }\
              table.report td.testname { vertical-align:middle; }\
              /* a model name stands in line with the other tests (a click on it shows the steps); its steps indent, with a thin line down from the model, the code grey */\
              tr.step td.testname { padding-left:24px; background:linear-gradient(#d7d7d0,#d7d7d0) no-repeat 14px 0 / 1px 100%; }\
              tr.step td.testname button { font-weight:400; } td.testname .scode { color:#86867e; margin-right:4px; }\
              tr.step.collapsed { display:none; }\
              .gsum { display:flex; align-items:center; flex-wrap:wrap; gap:3px 8px; } details.grpdet > summary { display:block; }\
              td.testname .gsub { font-weight:400; font-style:italic; color:#86867e; font-size:11px; white-space:normal; max-width:300px; margin-top:3px; } tr.grp.collapsed td.testname .gsub { display:none; }\
              .gnote, .gmore, .gpart { color:#6b6b64; font-size:11.5px; } .gnote { margin-top:4px; } .gpart { color:#7a5c00; cursor:help; }\
            </style>\
            <style id="colhide"></style>\
        </head>\
        <body>\
            <script>\
                function copy_href(event, element) {\
                event.preventDefault(); \
                const rawPath = element.getAttribute("href");\
                navigator.clipboard.writeText(rawPath)\
                    .then(() => {\
                    alert("Copied the path: " + rawPath);\
                    })\
                    .catch(err => {\
                    console.error("Failed to copy path: ", err);\
                    });\
                }\
                function expand_test_row(element_class_name) {\
                    var elements = document.getElementsByClassName(element_class_name);\
                    const attribute_name = "open";\
                    /* Title click expands ALL versions; it collapses only when every one is already open. A per-element toggle would FLIP a cell the user opened by hand, so the title overrides rather than flips. NB: this whole template is one line in the HTML, so a // comment would silence the rest of the script -- use block comments only. */\
                    var all_open = true;\
                    for (const el of elements) {\
                        if (el == null) { continue; }\
                        if (el.getAttribute(attribute_name) == null) { all_open = false; break; }\
                    }\
                    for (const el of elements) {\
                        if (el == null) { continue; }\
                        if (all_open) { el.removeAttribute(attribute_name); }\
                        else { el.setAttribute(attribute_name, ""); }\
                    }\
                }\
                var HIDDEN_COLS = null;\
                try { var _s = localStorage.getItem("geodms_hidden_cols"); if (_s) { HIDDEN_COLS = JSON.parse(_s); } } catch (e) {}\
                /* Geen eigen keuze opgeslagen -> de standaard uit DEFAULT_HIDDEN_COLUMNS.\
                   Zodra iemand zelf een chip aanklikt (ook "show all", dat slaat {} op)\
                   wint die keuze, en blijft hij staan over hergeneraties heen. */\
                if (HIDDEN_COLS === null) { HIDDEN_COLS = @@@DEFAULT_HIDDEN@@@; }\
                var COL_OFF = {}; var GRP_TOUCHED = {};\
                function _apply_col_hide(persist) {\
                    var chips = document.getElementsByClassName("colchip"); var rules = "";\
                    COL_OFF = {};\
                    for (var i = 0; i < chips.length; i++) {\
                        var tag = chips[i].getAttribute("data-col"); var idx = parseInt(chips[i].getAttribute("data-idx"), 10);\
                        var off = !!HIDDEN_COLS[tag]; chips[i].classList.toggle("off", off);\
                        if (off) { rules += "table.report tr>*:nth-child(" + (idx + 2) + "){display:none}"; COL_OFF[idx + 1] = true; }\
                    }\
                    var sh = document.getElementById("colhide"); if (sh) { sh.textContent = rules; }\
                    if (persist) { try { localStorage.setItem("geodms_hidden_cols", JSON.stringify(HIDDEN_COLS)); } catch (e) {} }\
                    _apply_groups();\
                }\
                /* A model row (tr.grp) sits above its step rows (tr.step); both carry data-grp. The steps are collapsed here and not in the markup, so a page without script shows every row. Every model starts closed: its row shows per version the worst verdict of its steps and the memory and time badges of the whole, and a click on its name opens the totals and the steps. Opening by itself on a red or slower step kept t405 and t641 open for good, on failures of 16.0.5 and slowdowns of old builds. */\
                function _grp_set(g, collapsed) {\
                    var rows = document.getElementsByTagName("tr");\
                    for (var i = 0; i < rows.length; i++) {\
                        if (rows[i].getAttribute("data-grp") !== g) { continue; }\
                        rows[i].classList.toggle("collapsed", collapsed);\
                        if (rows[i].classList.contains("grp")) {\
                            rows[i].getElementsByTagName("button")[0].setAttribute("aria-expanded", collapsed ? "false" : "true");\
                            /* the model cells fold with their steps: open model = totals and measurement shown */\
                            var dets = rows[i].getElementsByClassName("grpdet");\
                            for (var d = 0; d < dets.length; d++) { if (collapsed) { dets[d].removeAttribute("open"); } else { dets[d].setAttribute("open", ""); } }\
                        }\
                    }\
                }\
                function toggle_group(g) {\
                    var rows = document.getElementsByTagName("tr"); var collapsed = false;\
                    for (var i = 0; i < rows.length; i++) {\
                        if (rows[i].getAttribute("data-grp") === g && rows[i].classList.contains("grp")) { collapsed = rows[i].classList.contains("collapsed"); break; }\
                    }\
                    GRP_TOUCHED[g] = true; _grp_set(g, !collapsed);\
                }\
                function _apply_groups() {\
                    var rows = document.getElementsByTagName("tr"); var seen = {};\
                    for (var i = 0; i < rows.length; i++) { var g = rows[i].getAttribute("data-grp"); if (g !== null) { seen[g] = true; } }\
                    for (var k in seen) { if (!GRP_TOUCHED[k]) { _grp_set(k, true); } }\
                }\
                function toggle_col(t) { HIDDEN_COLS[t] = !HIDDEN_COLS[t]; _apply_col_hide(true); }\
                function show_all_cols() { HIDDEN_COLS = {}; _apply_col_hide(true); }\
                function only_flavor(fl) { var chips = document.getElementsByClassName("colchip"); for (var i = 0; i < chips.length; i++) { var t = chips[i].getAttribute("data-col"); HIDDEN_COLS[t] = (fl === "m") ? (t.endsWith("_l") || t.endsWith("_c")) : !t.endsWith("_" + fl); } _apply_col_hide(true); }\
                window.addEventListener("DOMContentLoaded", function () { _apply_col_hide(false); });\
            </script>\
            @@@TOGGLE_BAR@@@\
            <div class="legend"><span class="refpill">ref</span> = run the result reference values were captured from &middot; <span class="refpill perfref">perf</span> = run that timing and memory are compared with &middot; <span class="flag">&#9650;</span> = result reference changes here &middot; mem/dur badge = vs the perf run, red worse, green better &middot; &Delta; line = changed since the previous version, not a failure &middot; model row = its steps together: total duration, highest memory, worst verdict; click its name to show or hide its totals and steps, closed at first &middot; hover for details</div>\
            <table class="report">\
                @@@TABLE_CONTENT@@@\
            </Table>\
        </body>\
    </html>'

    #//sum_det_element.setAttribute(attribute_name, "");\
    #//sum_det_element.removeAttribute(attribute_name);\
    table_content = get_table_rows(result_paths, regression_test_summaries)
    result_html = result_html.replace("@@@TABLE_CONTENT@@@", table_content)
    # Column-toggle chip bar: one chip per version column. Hiding is client-side
    # (CSS nth-child display:none, applied via the #colhide stylesheet) and persisted
    # in localStorage keyed by the stable folder tag -- so columns can be shown/hidden
    # without regenerating, and the choice survives a regeneration (tags are matched
    # back to the current columns on load).
    _chips = ""
    for _i, _c in enumerate(regression_test_summaries[0][1:]):
        if not _c:
            continue
        _tag = _c.get("coltag", "")
        _chips += f'<button class="colchip" data-idx="{_i}" data-col="{_tag}" onclick="toggle_col(\'{_tag}\')">{_tag.replace("_", ".")}</button>'
    _toggle_bar = f'<div class="colbar"><span class="lbl">columns:</span>{_chips}<button class="colpreset" onclick="show_all_cols()">show all</button><button class="colpreset" onclick="only_flavor(\'l\')">only .l</button><button class="colpreset" title="msbuild Windows, incl. pre-20 (no-flavor) builds" onclick="only_flavor(\'m\')">only .m</button></div>'
    result_html = result_html.replace("@@@TOGGLE_BAR@@@", _toggle_bar)
    # Kolommen die standaard uitgevinkt openen (DEFAULT_HIDDEN_COLUMNS): alleen voor
    # wie nog geen eigen keuze heeft opgeslagen. Een tag die in deze reeks niet
    # voorkomt wordt genegeerd, dus de lijst mag versies noemen die er (nog) niet zijn.
    _present = {c.get("coltag", "") for c in regression_test_summaries[0][1:] if c}
    result_html = result_html.replace(
        "@@@DEFAULT_HIDDEN@@@",
        json.dumps({t: True for t in DEFAULT_HIDDEN_COLUMNS if t in _present}))

    final_html_filename = f"{result_paths['results_base_folder']}/reports/{version_range[0].replace(".","_")}___{version_range[1].replace(".","_")}.html"
    report_dir = f"{result_paths['results_base_folder']}/reports"
    if not os.path.isdir(report_dir):
        os.makedirs(report_dir)
    with open(final_html_filename, "w", encoding="utf-8") as f:  # report declares <meta charset="UTF-8">
        f.write(result_html)
    return final_html_filename

def collect_and_generate_test_results(version:str, result_paths:dict):
    valid_result_folders        = get_valid_result_folders(version, result_paths)
    version_range               = get_version_range(valid_result_folders)
    # Anchor the report filename and title to the just-run flavor so per-flavor
    # runs produce distinct reports (20_0_0_c vs 20_0_0_m even though both are
    # numerically 20.0.0).
    if version:
        version_range = (version, version_range[1])
    sorted_valid_result_folders = sort_valid_result_folders_new_to_old(valid_result_folders)
    regression_test_names       = get_all_regression_tests_by_name(result_paths, valid_result_folders)
    regression_test_files       = collect_experiment_filenames_per_experiment(regression_test_names, result_paths, sorted_valid_result_folders)
    regression_test_summaries   = collect_experiment_summaries(version_range, result_paths, sorted_valid_result_folders, regression_test_names, regression_test_files)
    final_html_file = render_regression_test_result_html(version_range, result_paths, regression_test_summaries)
    webbrowser.open(final_html_file)
    return

def add_exp(exps:list, name, cmd, exp_fldr, env=None, cwd=None, log_fn=None, indicator_results_file=None, bin_fn=None, file_comparison:tuple=None, store_results=True, pre_clean=None) -> list:
    exps.append(profiler.Experiment(name=name, command=cmd, experiment_folder=exp_fldr, environment_variables=env, cwd=cwd, geodms_logfile=log_fn, indicator_results_file=indicator_results_file, binary_experiment_file=bin_fn, file_comparison=file_comparison, store_results=store_results, pre_clean=pre_clean))
    return exps

def add_cexp(exps:list, name, cmd, exp_fldr, env=None, cwd=None, log_fn=None, bin_fn=None, file_comparison:tuple=None) -> list:
    exps.append(profiler.Experiment(name=name, command=cmd, experiment_folder=exp_fldr, environment_variables=env, cwd=cwd, geodms_logfile=log_fn, binary_experiment_file=bin_fn, file_comparison=file_comparison))
    return exps

def run_experiments(exps):
    profiler.RunExperiments(exps)