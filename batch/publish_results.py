#!/usr/bin/env python3
"""Publish a version's regression report on www.geodms.nl/tests, with exactly the files it links to.

A report in <ResultsBaseDir>/reports/ links, per result column, to ../<folder>/log/<test>.txt
and ../<folder>/html/<test>.html, and to nothing else on the site. So this publishes those files
and the report itself; bin/, result/, *.sample.csv and the unlinked indicator logs stay here.

The linked files are staged as hard links in <ResultsBaseDir>/_publish/stage, in the site's
layout, and WinSCP synchronises that tree with /tests on the web server: it uploads a file the site
lacks or holds in another size, and deletes nothing. The other versions' columns come along:
a version that was re-run after its last upload would otherwise link to the log of the old run.
The report goes up last, so it never links to a file that is not there yet.

Leave the comparison to WinSCP's one session. Checking the 1,300 linked files with HTTP
requests instead made the previous host stop answering this machine (2026-10-21).

WinSCP logs in over SFTP with a key file of this machine, which every Windows account that
publishes can read, so nothing is set up per account. The server account sees only /tests and
/downloads, and has to own the files in /tests: WinSCP sets the time of a file it overwrites,
and the server refuses that for a file of another account. A key kept elsewhere: --key, or
PublishKey in local_settings.json or the environment.

Usage:
    python publish_results.py 20.24.2                 # dry run: what would be staged; no login
    python publish_results.py 20.24.2 --preview       # WinSCP lists what it would upload; sends nothing
    python publish_results.py 20.24.2 --upload        # upload the files, then the report
    python publish_results.py 20.24.2 --own-only ...  # only the columns of 20.24.2 itself
    python publish_results.py <ResultsBaseDir>/reports/20_24_2_m___16_0_5.html --upload
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

SITE_URL = "https://www.geodms.nl/tests"
REMOTE_DIR = "/tests"
SERVER = "testreports@37.97.226.58"
SERVER_HOST_KEY = "ssh-ed25519 255 q8aHHkM0ByZsJElikUoS68brcUaRgdGC5f+TfPpbcmc"


def _setting(key: str, default: str) -> str:
    """env wins over local_settings.json wins over the default, as in full.py."""
    value = default
    settings_path = Path(__file__).resolve().parent / "local_settings.json"
    if settings_path.exists():
        with open(settings_path, encoding="utf-8") as f:
            value = json.load(f).get(key) or value
    return os.environ.get(key) or value


def find_report(arg: str, results_base: str) -> str:
    """The report for a version is the newest of its flavours' reports: each run writes one,
    and only the last one to finish shows every flavour's final results."""
    if arg.lower().endswith(".html"):
        return arg
    stem = arg.replace(".", "_")
    candidates = glob.glob(f"{results_base}/reports/{stem}___*.html") + glob.glob(f"{results_base}/reports/{stem}_?___*.html")
    if not candidates:
        sys.exit(f"no report for {arg} in {results_base}/reports")
    return max(candidates, key=os.path.getmtime).replace("\\", "/")


def linked_files(report: str) -> list:
    with open(report, encoding="utf-8") as f:
        return sorted(set(re.findall(r'href="\.\./([^"]+)"', f.read())))


def stage(results_base: str, rel_paths: list, stage_dir: str):
    """Mirror the linked files under stage_dir as hard links: no copy of the gigabytes of profiles."""
    shutil.rmtree(stage_dir, ignore_errors=True)
    for rel_path in rel_paths:
        target = os.path.join(stage_dir, rel_path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            os.link(f"{results_base}/{rel_path}", target)
        except OSError:
            shutil.copy2(f"{results_base}/{rel_path}", target)


def winscp_script(key: str, stage_dir: str, report: str, preview: bool) -> str:
    # batch mode before the login, so a refused key stops the script instead of asking for a password
    lines = ["option batch abort", "option confirm off",
             f'open sftp://{SERVER}/ -privatekey="{os.path.normpath(key)}" -hostkey="{SERVER_HOST_KEY}"']
    # -mirror: a size difference uploads the file even when the site's copy is newer
    sync = f'synchronize remote{" -preview" if preview else ""} -mirror -criteria=size -transfer=binary "{os.path.normpath(stage_dir)}" "{REMOTE_DIR}"'
    lines.append(sync)
    if not preview:
        lines.append(f'put -transfer=binary "{os.path.normpath(report)}" "{REMOTE_DIR}/reports/"')
    lines.append("exit")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version", help="version such as 20.24.2, or the path of a report .html")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="let WinSCP list what it would upload, without sending anything")
    mode.add_argument("--upload", action="store_true", help="upload; without --preview or --upload this is a dry run")
    parser.add_argument("--own-only", action="store_true", help="leave the other versions' columns as the site has them")
    parser.add_argument("--key", default=_setting("PublishKey", "C:/LocalData/GeoDMS_Test_Publish/testreports.ppk"), help="private key (.ppk) that the web server of geodms.nl accepts")
    parser.add_argument("--winscp", default=_setting("WinSCP", "C:/Program Files (x86)/WinSCP/WinSCP.com"))
    args = parser.parse_args()

    results_base = _setting("ResultsBaseDir", "C:/LocalData/GeoDMS_Test_Results").replace("\\", "/")
    report = find_report(args.version, results_base)
    report_name = os.path.basename(report)
    own = re.sub(r"_[a-z]$", "", report_name.split("___")[0])
    rel_paths = linked_files(report)
    if args.own_only:
        rel_paths = [p for p in rel_paths if re.match(rf"{own}(_[a-z])?/", p)]

    per_folder = {}
    for rel_path in rel_paths:
        n, size = per_folder.get(rel_path.split("/")[0], (0, 0))
        per_folder[rel_path.split("/")[0]] = (n + 1, size + os.path.getsize(f"{results_base}/{rel_path}"))
    print(f"report: {report}")
    print(f"links {len(rel_paths)} files; WinSCP uploads those the site lacks or holds in another size:")
    for folder, (n, size) in sorted(per_folder.items()):
        print(f"  {folder:12s} {n:3d} files {size / 1e6:8.1f} MB{'   <- this version' if re.match(rf'{own}(_[a-z])?$', folder) else ''}")
    print(f"  {'total':12s} {len(rel_paths):3d} files {sum(s for _, s in per_folder.values()) / 1e6:8.1f} MB")

    stage_dir = f"{results_base}/_publish/stage"
    script = winscp_script(args.key, stage_dir, report, args.preview)
    if not (args.preview or args.upload):
        print(f"\ndry run; --preview or --upload stages the files in {stage_dir} and runs WinSCP:\n{script}")
        return 0
    if not os.path.isfile(args.key):
        sys.exit(f"no key {args.key}: pass --key or set PublishKey in local_settings.json")

    stage(results_base, rel_paths, stage_dir)
    script_path = os.path.normpath(f"{results_base}/_publish/winscp_script.txt")
    log_path = os.path.normpath(f"{results_base}/_publish/winscp.log")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(script)
    exit_code = subprocess.run([args.winscp, f"/script={script_path}", f"/log={log_path}"]).returncode
    if exit_code:
        sys.exit(f"WinSCP stopped with exit code {exit_code}; see {log_path}")
    if args.preview:
        return 0

    report_url = f"{SITE_URL}/reports/{report_name}"
    try:
        with urllib.request.urlopen(urllib.request.Request(report_url, method="HEAD"), timeout=30) as response:
            published = int(response.headers.get("Content-Length", -1)) == os.path.getsize(report)
    except OSError as e:
        published = False
        print(f"{report_url} did not answer: {e}")
    print(f"\n{'published' if published else 'uploaded, but the site does not serve this report yet'}; release notes line:")
    print(f"[Test report]({report_url.replace('www.', '')})")
    return 0 if published else 1


if __name__ == "__main__":
    sys.exit(main())
