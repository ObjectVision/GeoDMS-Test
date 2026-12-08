"""Make a copy of a source data folder that GeoDMS 20.28 and earlier can read.

GeoDMS 20.29 (GeoDMS #1349) gave the data files of an MMD store the extension .mmddata: the attribute
dom/a is the file dom/a.mmddata, with dom/a.mmddata.seq for the values of a string, and the holder is
@main.mmddata. A build of 20.28 or earlier looks for dom/a, dom/a.seq and @main, and cannot read a store
written by 20.29 or later. Nothing else in the store changed (0Dictionary.dms included), so a store of
the old form is the same files under the old names. 20.29 and later still read the old names, with a
deprecation warning, until GeoDMS 21.

This script mirrors <src> to <src>_pre2029 (or --dst) with hard links: it strips .mmddata from every
name that has it (the extension exists only for MMD stores), every other file keeps its name. Hard links cost no space, but they share the
content, so the copy is for reading only, as source data is. Source and copy must be on one volume.
Run it again after the source has changed: it only adds what is missing and reports files whose link
no longer points at the source file.

    python make_pre2029_data.py D:/SourceData/RSopen_v2026H2
    python make_pre2029_data.py D:/SourceData/NetworkModel D:/SourceData/NetworkModel_priv

batch/full.py points the rows of builds before 20.29 at <folder>_pre2029 (t642/t643, t406/t407).
"""
import argparse
import os
import sys

EXT = ".mmddata"


def old_name(name: str) -> str:
    if name.endswith(EXT):
        return name[: -len(EXT)]
    if name.endswith(EXT + ".seq"):
        return name[: -len(EXT + ".seq")] + ".seq"
    return name


def mirror(src: str, dst: str) -> int:
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    if not os.path.isdir(src):
        print(f"no folder {src}", file=sys.stderr)
        return 1
    linked = present = renamed = stale = 0
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target_root = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(target_root, exist_ok=True)
        for name in files:
            s = os.path.join(root, name)
            new = old_name(name)
            d = os.path.join(target_root, new)
            if new != name:
                renamed += 1
            if os.path.exists(d):
                present += 1
                if not os.path.samefile(s, d):
                    stale += 1
                    print(f"STALE (not the source file any more): {d}")
                continue
            os.link(s, d)
            linked += 1
    print(f"{dst}: {linked} linked, {present} already there, {renamed} with the old MMD name, {stale} stale")
    return 1 if stale else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", nargs="+", help="source data folder(s)")
    ap.add_argument("--dst", help="target folder (one src only); default <src>_pre2029")
    a = ap.parse_args()
    if a.dst and len(a.src) > 1:
        ap.error("--dst takes one src")
    rc = 0
    for s in a.src:
        rc |= mirror(s, a.dst or s.rstrip("/\\") + "_pre2029")
    return rc


if __name__ == "__main__":
    sys.exit(main())
