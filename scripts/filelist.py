#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""RTL file list: info.yaml `project.source_files` is the single source of truth.

    filelist.py [--sep ' '] [--abs | --prefix DIR] [--exclude NAME]... [--add PATH]...
    filelist.py --check

Files are printed in info.yaml order (the package comes first). --exclude drops a listed file by
name (e.g. sram_bb.v when a behavioural model replaces it); --add appends extra paths unchanged.
--check verifies that every src/ file named by formal/*.sby, formal/teeth.py and
fpga/basys3/build.tcl is in info.yaml and exists, and exits non-zero otherwise.
Stdlib only. From Python: sys.path.insert(0, <scripts dir>); from filelist import rtl_sources.
"""
import argparse
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")


def source_names(info=os.path.join(ROOT, "info.yaml")):
    """Names in `source_files:` of info.yaml, in order (minimal parser for the block list)."""
    names, inside = [], False
    for line in open(info, encoding="utf-8"):
        line = line.split("#", 1)[0].rstrip()
        if re.match(r"\s*source_files\s*:\s*$", line):
            inside = True
        elif inside:
            m = re.match(r"\s+-\s*[\"']?([^\"'\s]+)[\"']?\s*$", line)
            if m:
                names.append(m.group(1))
            elif line.strip():
                break
    if not names:
        raise SystemExit("filelist: no source_files found in info.yaml")
    return names


def rtl_sources(prefix=SRC, exclude=(), add=()):
    """Full paths (prefix + name) of the RTL files in info.yaml order, minus `exclude`, plus `add`."""
    return [os.path.join(prefix, n) for n in source_names() if n not in exclude] + list(add)


def check():
    listed = set(source_names())
    refs = {}  # file -> where referenced

    def ref(name, where):
        refs.setdefault(name, []).append(where)

    for f in glob.glob(os.path.join(ROOT, "formal", "*.sby")):
        for line in open(f, encoding="utf-8"):
            m = re.match(r"\s*(?:\.\./)?src/(\S+\.s?v)\s*$|\s*\.\./src/(\S+)\s*$", line)
            if m:
                ref(m.group(1) or m.group(2), os.path.relpath(f, ROOT))
    teeth = open(os.path.join(ROOT, "formal", "teeth.py"), encoding="utf-8").read()
    for m in re.finditer(r"[\"']([\w./]+\.s?v)[\"']", teeth):
        if os.path.exists(os.path.join(SRC, m.group(1))):
            ref(m.group(1), "formal/teeth.py")
    tcl = os.path.join(ROOT, "fpga", "basys3", "build.tcl")
    if "source_files" not in open(tcl, encoding="utf-8").read():  # build.tcl hard-codes a list
        for m in re.finditer(r"\b([\w]+\.s?v)\b", open(tcl, encoding="utf-8").read()):
            if os.path.exists(os.path.join(SRC, m.group(1))):
                ref(m.group(1), "fpga/basys3/build.tcl")
    bad = 0
    for n in sorted(listed):
        if not os.path.isfile(os.path.join(SRC, n)):
            print(f"MISSING: info.yaml lists src/{n} but the file does not exist"); bad += 1
    for n, where in sorted(refs.items()):
        if n not in listed:
            print(f"NOT LISTED: src/{n} used by {', '.join(sorted(set(where)))} is not in info.yaml source_files"); bad += 1
    print("filelist check:", "FAIL" if bad else f"ok ({len(listed)} files in info.yaml, {len(refs)} referenced elsewhere)")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sep", default="\n", help="separator between files (default newline)")
    ap.add_argument("--abs", action="store_true", help="absolute paths under <repo>/src")
    ap.add_argument("--prefix", help="directory to prefix to each name (default: bare names)")
    ap.add_argument("--exclude", action="append", default=[], metavar="NAME")
    ap.add_argument("--add", action="append", default=[], metavar="PATH")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        sys.exit(check())
    prefix = SRC if a.abs else (a.prefix or "")
    out = [os.path.join(prefix, n) if prefix else n for n in source_names() if n not in a.exclude] + a.add
    sys.stdout.write(a.sep.join(out) + "\n")


if __name__ == "__main__":
    main()
