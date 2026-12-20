#!/usr/bin/env python3
"""Keep CI and the dev container on the same tool versions.

.devcontainer/versions.env is the single source. This fails when

  * a workflow, composite action, the Dockerfile or scripts/harden_local.sh hardcodes a version, download URL or
    checksum that belongs in that file (offline, always run), or
  * with --online, the file disagrees with what TinyTapeout/tt-gds-action at TT_GDS_ACTION_REF installs (LibreLane
    version, PDK commit, iverilog build, Python) or with the sha256 GitHub publishes for the downloads.

    python3 scripts/check_versions.py            # offline
    python3 scripts/check_versions.py --online   # also compares with the tt-gds-action pin and the release assets
"""
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSIONS = ROOT / ".devcontainer" / "versions.env"
KEYS = ["PYTHON_VERSION", "TT_PYTHON_VERSION", "UV_VERSION", "OSS_CAD_DATE", "OSS_CAD_SHA256_X64",
        "OSS_CAD_SHA256_ARM64", "IVERILOG_REF", "IVERILOG_COMMIT", "IVERILOG_DEB_URL", "IVERILOG_DEB_SHA256",
        "TT_GDS_ACTION_REF", "TT_TOOLS_REF", "LIBRELANE_VERSION", "IHP_PDK_REF"]

# Files that may not be migrated yet. Keep this list empty when possible: every entry is a place where CI can drift
# from the container unnoticed.
#   gl_smoke.yaml: owned by the gl-coverage branch (PR #15); convert it to the actions in .github/actions/ when that
#   merges (versions, setup-iverilog, setup-oss-cad, setup-ihp-views) and delete this entry.
PENDING_MIGRATION = {".github/workflows/gl_smoke.yaml"}
# Where each kind of download is allowed to be spelled out (they read the pins from versions.env).
OSS_CAD_OWNERS = {".github/actions/setup-oss-cad/action.yml", ".devcontainer/Dockerfile"}
PDK_OWNERS = {".github/actions/setup-ihp-views/action.yml", ".devcontainer/Dockerfile"}
IVERILOG_OWNERS = {".github/actions/setup-iverilog/action.yml", ".devcontainer/Dockerfile"}

errors = []


def err(msg):
    errors.append(msg)
    print("FAIL", msg)


def load():
    v = {}
    for line in VERSIONS.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            k, _, val = line.partition("=")
            v[k] = val
    for k in KEYS:
        if not v.get(k):
            err(f"{VERSIONS.relative_to(ROOT)}: {k} is missing or empty")
    for k in ("OSS_CAD_SHA256_X64", "OSS_CAD_SHA256_ARM64", "IVERILOG_DEB_SHA256"):
        if not re.fullmatch(r"[0-9a-f]{64}", v.get(k, "")):
            err(f"{k} is not a sha256")
    for k in ("IVERILOG_COMMIT", "TT_TOOLS_REF", "IHP_PDK_REF"):
        if not re.fullmatch(r"[0-9a-f]{40}", v.get(k, "")):
            err(f"{k} must be a full commit sha")
    return v


def code_lines(path):
    """Non-comment lines with 1-based numbers."""
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield n, line


def check_workflow_like(path, v):
    rel = str(path.relative_to(ROOT))
    for n, line in code_lines(path):
        where = f"{rel}:{n}"
        if "oss-cad-suite-build" in line and rel not in OSS_CAD_OWNERS:
            err(f"{where}: OSS CAD Suite download outside .github/actions/setup-oss-cad")
        if v.get("OSS_CAD_DATE") and re.search(r"\b20\d\d-\d\d-\d\d\b|oss-cad-suite-linux", line) and "oss-cad" in line.lower() \
                and rel not in OSS_CAD_OWNERS:
            err(f"{where}: hardcoded OSS CAD Suite release")
        if "IHP-Open-PDK" in line and "git" in line and rel not in PDK_OWNERS:
            err(f"{where}: IHP-Open-PDK clone outside .github/actions/setup-ihp-views")
        if re.search(r"\b[0-9a-f]{40}\b", line) and "uses:" not in line:
            err(f"{where}: hardcoded commit sha (put it in versions.env)")
        if re.search(r"apt(-get)? install\b.*\biverilog(\s|$)", line):
            err(f"{where}: distro iverilog; use .github/actions/setup-iverilog")
        if "TinyTapeout/iverilog" in line and rel not in IVERILOG_OWNERS:
            err(f"{where}: iverilog download outside .github/actions/setup-iverilog")
        m = re.search(r"python-version:\s*['\"]?([^'\"\s]+)", line)
        if m:
            val = m.group(1)
            if val.startswith("${{"):
                ref = re.search(r"env\.(\w+)", line)
                if not ref or ref.group(1) not in ("PYTHON_VERSION", "TT_PYTHON_VERSION"):
                    err(f"{where}: python-version must come from PYTHON_VERSION or TT_PYTHON_VERSION")
            elif val not in (v.get("PYTHON_VERSION"), v.get("TT_PYTHON_VERSION")):
                err(f"{where}: python-version {val} is not in versions.env")
        m = re.search(r"TinyTapeout/tt-gds-action[\w/]*@(\S+)", line)
        if m and m.group(1) != v.get("TT_GDS_ACTION_REF"):
            err(f"{where}: tt-gds-action@{m.group(1)} differs from TT_GDS_ACTION_REF={v.get('TT_GDS_ACTION_REF')}")
        m = re.search(r"\b(tools-ref|librelane-version):\s*(\S+)", line)
        if m and not m.group(2).startswith("${{"):
            err(f"{where}: {m.group(1)} must come from versions.env")
        m = re.search(r"^\s*version:\s*['\"]?(\d+\.\d+\.\d+)", line)
        if m and m.group(1) != v.get("UV_VERSION"):
            err(f"{where}: version {m.group(1)} differs from UV_VERSION={v.get('UV_VERSION')}")


def check_uses_versions(path):
    """A workflow that reads ${{ env.X }} pins must run the versions action first."""
    text = path.read_text()
    uses_env = re.search(r"env\.(PYTHON_VERSION|TT_PYTHON_VERSION|UV_VERSION|TT_TOOLS_REF|LIBRELANE_VERSION)", text)
    if uses_env and "./.github/actions/versions" not in text:
        err(f"{path.relative_to(ROOT)}: reads versions.env values without the versions action")


def check_dockerfile(v):
    p = ROOT / ".devcontainer" / "Dockerfile"
    text = p.read_text()
    m = re.search(r"^FROM\s+\S*python:\S*?-(\d+\.\d+)-\S+", text, re.M)
    if not m or m.group(1) != v.get("PYTHON_VERSION"):
        err(f"Dockerfile FROM python tag ({m.group(1) if m else '?'}) differs from PYTHON_VERSION={v.get('PYTHON_VERSION')}")
    for n, line in code_lines(p):
        if re.match(r"\s*ARG\s+\w*(VERSION|REF|DATE|SHA256|COMMIT)\w*=", line):
            err(f"Dockerfile:{n}: version ARG with a default; read it from versions.env")
        if re.search(r"\bv?\d+_\d+\b.*iverilog|uv:\d+\.\d+|20\d\d-\d\d-\d\d", line):
            err(f"Dockerfile:{n}: hardcoded version")
    if "versions.env" not in text:
        err("Dockerfile does not read versions.env")


def check_harden(v):
    p = ROOT / "scripts" / "harden_local.sh"
    text = p.read_text()
    if "versions.env" not in text:
        err("scripts/harden_local.sh does not read versions.env")
    for n, line in code_lines(p):
        if re.search(r"LIBRELANE_VERSION:-\d|TT_TOOLS_REF:-\w", line) and "_ll" not in line:
            err(f"scripts/harden_local.sh:{n}: hardcoded default; versions.env owns it")


def http_json(url):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "check_versions"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def http_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "check_versions"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


def check_online(v):
    ref = v["TT_GDS_ACTION_REF"]
    raw = f"https://raw.githubusercontent.com/TinyTapeout/tt-gds-action/{ref}"
    gds = http_text(f"{raw}/action.yml")
    # `gds` action: LibreLane default for sg13cmos5l, Python version.
    m = re.search(r'ihp-sg13cmos5l"\s*\]; then\s*#[^\n]*\n\s*LIBRELANE_VERSION="([^"]+)"', gds)
    if not m:
        err("online: cannot find the sg13cmos5l LibreLane default in the gds action (format changed?)")
    elif m.group(1) != v["LIBRELANE_VERSION"]:
        err(f"online: gds action uses LibreLane {m.group(1)}, versions.env has {v['LIBRELANE_VERSION']}")
    for name, text in (("gds", gds), ("precheck", http_text(f"{raw}/precheck/action.yml")),
                       ("gl_test", http_text(f"{raw}/gl_test/action.yml"))):
        pys = set(re.findall(r"python-version:\s*'([^']+)'", text))
        if pys != {v["TT_PYTHON_VERSION"]}:
            err(f"online: {name} action uses Python {sorted(pys)}, TT_PYTHON_VERSION={v['TT_PYTHON_VERSION']}")
    pre = http_text(f"{raw}/precheck/action.yml")
    m = re.search(r'"ihp-sg13cmos5l" \]; then\s*PDK_VERSION="([0-9a-f]{40})"', pre)
    if not m:
        err("online: cannot find the sg13cmos5l PDK_VERSION in the precheck action (format changed?)")
    elif m.group(1) != v["IHP_PDK_REF"]:
        err(f"online: precheck installs PDK {m.group(1)}, IHP_PDK_REF={v['IHP_PDK_REF']}")
    gl = http_text(f"{raw}/gl_test/action.yml")
    m = re.search(r"wget (\S+\.deb)", gl)
    if not m or m.group(1) != v["IVERILOG_DEB_URL"]:
        err(f"online: gl_test installs {m.group(1) if m else '?'}, IVERILOG_DEB_URL={v['IVERILOG_DEB_URL']}")
    # Checksums as GitHub records them for the release assets.
    rel = http_json("https://api.github.com/repos/TinyTapeout/iverilog/releases/tags/"
                    + v["IVERILOG_DEB_URL"].split("/download/")[1].split("/")[0])
    want = {a["name"]: a.get("digest") for a in rel["assets"]}
    got = want.get(v["IVERILOG_DEB_URL"].rsplit("/", 1)[1])
    if got != "sha256:" + v["IVERILOG_DEB_SHA256"]:
        err(f"online: iverilog .deb digest on GitHub is {got}")
    tag = http_json(f"https://api.github.com/repos/steveicarus/iverilog/git/ref/tags/{v['IVERILOG_REF']}")["object"]
    sha = tag["sha"]
    if tag["type"] == "tag":
        sha = http_json(tag["url"])["object"]["sha"]
    if sha != v["IVERILOG_COMMIT"]:
        err(f"online: upstream {v['IVERILOG_REF']} is commit {sha}, IVERILOG_COMMIT={v['IVERILOG_COMMIT']}")
    rel = http_json("https://api.github.com/repos/YosysHQ/oss-cad-suite-build/releases/tags/" + v["OSS_CAD_DATE"])
    d = v["OSS_CAD_DATE"].replace("-", "")
    for arch, key in (("x64", "OSS_CAD_SHA256_X64"), ("arm64", "OSS_CAD_SHA256_ARM64")):
        name = f"oss-cad-suite-linux-{arch}-{d}.tgz"
        got = {a["name"]: a.get("digest") for a in rel["assets"]}.get(name)
        if got != "sha256:" + v[key]:
            err(f"online: {name} digest on GitHub is {got}, {key} differs")
    # Informational: has tt-support-tools main moved past the pinned commit?
    head = http_json("https://api.github.com/repos/TinyTapeout/tt-support-tools/commits/main")["sha"]
    if head != v["TT_TOOLS_REF"]:
        print(f"note: tt-support-tools main is {head[:8]}, pinned {v['TT_TOOLS_REF'][:8]} (bump deliberately)")


def main():
    v = load()
    for p in sorted((ROOT / ".github" / "workflows").glob("*.y*ml")) + sorted((ROOT / ".github" / "actions").glob("*/action.yml")):
        rel = str(p.relative_to(ROOT))
        if rel in PENDING_MIGRATION:
            print(f"skip {rel} (pending migration)")
            continue
        check_workflow_like(p, v)
        if "workflows" in rel:
            check_uses_versions(p)
    check_dockerfile(v)
    check_harden(v)
    if "--online" in sys.argv:
        check_online(v)
    if errors:
        print(f"{len(errors)} problem(s)")
        return 1
    print("versions OK" + (" (online)" if "--online" in sys.argv else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
