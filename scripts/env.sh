# Source this (bash) to put the tools on PATH and define `py`.
#   Linux / CI : install OSS CAD Suite yourself and `uv sync --frozen` (or `pip install -r test/requirements.txt`).
#   Windows    : unpack OSS CAD Suite in tools/suite and the Python packages in tools/pysite (Git Bash).
#   PY         : the Python interpreter to use when uv is not used (set PY_NO_UV=1 to skip uv).
_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
_s="$_root/tools/suite/oss-cad-suite"
if [ -d "$_s" ]; then
    export PATH="$_s/bin:$_s/lib:$_s/py3bin:$PATH"
    export YOSYSHQ_ROOT="$_s/"
fi
if command -v cygpath > /dev/null; then
    _amd=/c/AMDDesignTools/2026.1/tps/win64/python-3.13.0/python.exe
    [ -n "${PY:-}" ] || { [ -x "$_amd" ] && PY="$_amd" || PY=python; }
    py() { PYTHONPATH="$(cygpath -w "$_root/tools/pysite");$(cygpath -w "$_root/sw")" "$PY" "$@"; }
else
    PY="${PY:-python3}"
    if [ -z "${PY_NO_UV:-}" ] && command -v uv > /dev/null && [ -f "$_root/uv.lock" ]; then
        # uv-managed environment (.venv, or UV_PROJECT_ENVIRONMENT); `metronome` is installed in it.
        py() { PYTHONPATH="$_root/sw${PYTHONPATH:+:$PYTHONPATH}" uv run --frozen --project "$_root" python "$@"; }
    else
        py() { PYTHONPATH="$_root/sw${PYTHONPATH:+:$PYTHONPATH}" "$PY" "$@"; }
    fi
fi
