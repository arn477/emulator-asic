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
import time
import urllib.error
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


def logical_lines(text):
    """(line number, text) of the non-comment lines, with backslash continuations joined into one line."""
    out, cur, start = [], "", 0
    for n, line in enumerate(text.splitlines(), 1):
        if not cur and line.lstrip().startswith("#"):
            continue
        if not cur:
            start = n
        if line.rstrip().endswith("\\"):
            cur += line.rstrip()[:-1] + " "
            continue
        out.append((start, cur + line))
        cur = ""
    if cur:
        out.append((start, cur))
    return out


def code_lines(path):
    return logical_lines(path.read_text())


INSTALL = re.compile(r"\b(apt(-get)?|dpkg|pip3?|uv\s+pip|dnf|yum|brew|nix-env|conda)\b.*\binstall\b")
# A job that does any of this needs cocotb or Icarus, hence the pinned standalone iverilog.
# Why each alternative means "this job simulates with Icarus":
#   iverilog | vvp | cocotb       the tools themselves (cocotb drives Icarus through vvp)
#   uv sync | pip install -r test/requirements.txt   installs cocotb for the test suite; no job installs it to not simulate
#   test/run.py                  the runner for all cocotb tests (also used as `py test/run.py`)
#   cd/pushd test, working-directory: test, make -C test, make -f test/Makefile, make --directory=test
#                                test/ holds only the cocotb suite (Makefile, tb.v, harness, models), so working in it
#                                means simulating. A bare `make` elsewhere (docs, echo, a step name) is not matched.
NEEDS_IVERILOG = re.compile(
    r"\b(iverilog|vvp|cocotb)\b|uv sync|pip install -r test/requirements|test/run\.py"
    r"|\b(cd|pushd)\s+\.?/?test\b|working-directory:\s*['\"]?\.?/?test\b"
    r"|\bmake\b[^\n]*?(-C\s*|--directory[= ]\s*|-f\s*)\.?/?test\b")


def scan_text(rel, text, v):
    """Return the problems of one workflow or composite action, as strings."""
    found = []

    def bad(n, msg):
        found.append(f"{rel}:{n}: {msg}")

    for n, line in logical_lines(text):
        if "oss-cad-suite-build" in line and rel not in OSS_CAD_OWNERS:
            bad(n, "OSS CAD Suite download outside .github/actions/setup-oss-cad")
        if re.search(r"oss-cad-suite-linux|oss-cad.*\b20\d\d-\d\d-\d\d\b", line) and rel not in OSS_CAD_OWNERS:
            bad(n, "hardcoded OSS CAD Suite release")
        if "IHP-Open-PDK" in line and "git" in line and rel not in PDK_OWNERS:
            bad(n, "IHP-Open-PDK clone outside .github/actions/setup-ihp-views")
        if re.search(r"\b[0-9a-f]{40}\b", line) and "uses:" not in line:
            bad(n, "hardcoded commit sha (put it in versions.env)")
        if INSTALL.search(line) and re.search(r"\biverilog\b", line) and rel not in IVERILOG_OWNERS:
            bad(n, "iverilog installed here (any version); use .github/actions/setup-iverilog")
        if "TinyTapeout/iverilog" in line and rel not in IVERILOG_OWNERS:
            bad(n, "iverilog download outside .github/actions/setup-iverilog")
        # Every download goes through an action that checks its sha256.
        if re.search(r"\b(curl|wget)\b|urllib\.request|Invoke-WebRequest", line) and not rel.startswith(".github/actions/"):
            bad(n, "download in a workflow; put it in a composite action that verifies a pinned sha256")
        m = re.search(r"python-version:\s*['\"]?([^'\"\s]+)", line)
        if m:
            val = m.group(1)
            if val.startswith("${{"):
                ref = re.search(r"env\.(\w+)", line)
                if not ref or ref.group(1) not in ("PYTHON_VERSION", "TT_PYTHON_VERSION"):
                    bad(n, "python-version must come from PYTHON_VERSION or TT_PYTHON_VERSION")
            elif val not in (v.get("PYTHON_VERSION"), v.get("TT_PYTHON_VERSION")):
                bad(n, f"python-version {val} is not in versions.env")
        m = re.search(r"TinyTapeout/tt-gds-action[\w/]*@(\S+)", line)
        if m and m.group(1) != v.get("TT_GDS_ACTION_REF"):
            bad(n, f"tt-gds-action@{m.group(1)} differs from TT_GDS_ACTION_REF={v.get('TT_GDS_ACTION_REF')}")
        m = re.search(r"\b(tools-ref|librelane-version):\s*(\S+)", line)
        if m and not m.group(2).startswith("${{"):
            bad(n, f"{m.group(1)} must come from versions.env")
    # Positive rules, per setup-uv step (its `version:` must be the env pin; other actions' `version:` keys are theirs)
    # and per job. Like the download and pin rules above, they cover only the tools versions.env owns; git clone,
    # gh release download, pip == pins and docker tags are out of scope.
    for m in re.finditer(r"astral-sh/setup-uv@[^\n]*\n((?:[ \t]+[^\n]*\n?)*)", text):
        step = m.group(1).split("\n      - ")[0]
        if not re.search(r"version:\s*\$\{\{\s*env\.UV_VERSION\s*\}\}", step):
            bad(text[:m.start()].count("\n") + 1, "setup-uv without `version: ${{ env.UV_VERSION }}`")
    if "/workflows/" in rel:
        if re.search(r"env\.(PYTHON_VERSION|TT_PYTHON_VERSION|UV_VERSION|TT_TOOLS_REF|LIBRELANE_VERSION|IHP_PDK_REF)", text) \
                and "./.github/actions/versions" not in text:
            bad(1, "reads versions.env values without the versions action")
        for job, body in jobs_of(text):
            if NEEDS_IVERILOG.search(strip_comments(body)) and "./.github/actions/setup-iverilog" not in body:
                bad(1, f"job {job} simulates (cocotb/iverilog/uv sync) without ./.github/actions/setup-iverilog")
    return found


def strip_comments(text):
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def jobs_of(text):
    """(name, body) of each entry under the top-level `jobs:` key (two-space-indented job names)."""
    m = re.search(r"^jobs:\s*$", text, re.M)
    if not m:
        return []
    parts = re.split(r"^  ([\w-]+):\s*$", text[m.end():], flags=re.M)
    return [(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)]


def check_workflow_like(path, v):
    check_text(str(path.relative_to(ROOT)), path.read_text(), v)


def check_text(rel, text, v):
    found = scan_text(rel, text, v)
    if rel in PENDING_MIGRATION:
        # Loud, and it must not outlive its reason.
        print(f"::warning file={rel}::{rel} is exempt from check_versions.py ({len(found)} problem(s)): CI and the "
              f"container can drift there until it is migrated")
        print(f"WARNING {rel}: exempt, {len(found)} unmigrated pin(s):")
        for f in found:
            print("   ", f)
        if not found:
            err(f"{rel} no longer needs the exemption: remove it from PENDING_MIGRATION in scripts/check_versions.py")
        return
    for f in found:
        err(f)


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
        if re.search(r"--python\s+\d", line):
            err(f"scripts/harden_local.sh:{n}: hardcoded Python version; use TT_PYTHON_VERSION from versions.env")


class NetworkError(Exception):
    pass


def fetch(url, tries=4):
    """GET with retries (the weekly job must not fail on a blip); NetworkError carries a one-line reason."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "check_versions"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok and "api.github.com" in url:
        req.add_header("Authorization", f"Bearer {tok}")
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode()
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (401, 403, 404):  # 403 is also GitHub's rate limit; retrying will not help within seconds
                break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = str(getattr(e, "reason", e))
        time.sleep(2 ** i)
    raise NetworkError(f"cannot fetch {url}: {last}")


def http_json(url):
    return json.loads(fetch(url))


def http_text(url):
    return fetch(url)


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
        check_workflow_like(p, v)
    check_dockerfile(v)
    check_harden(v)
    if "--online" in sys.argv:
        try:
            check_online(v)
        except NetworkError as e:
            print(f"ERROR online check could not run: {e}")
            return 2
    if errors:
        print(f"{len(errors)} problem(s)")
        return 1
    print("versions OK" + (" (online)" if "--online" in sys.argv else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
