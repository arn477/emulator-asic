#!/usr/bin/env bash
# Local place-and-route of the Tiny Tapeout tile, same LibreLane/PDK as the gds workflow,
# with step-range presets so a PDN problem shows up in minutes instead of ~45.
#
#   scripts/harden_local.sh pdn      synthesis .. Project.ExtendPowerStripes, then a PSM connectivity check
#   scripts/harden_local.sh place    .. up to and including detailed placement
#   scripts/harden_local.sh full     whole flow (includes IRDropReport)
#   scripts/harden_local.sh resume [pdn|place|full]
#                                    re-use runs/local (--last-run), starting at the first step that has
#                                    no state_out.json yet; default target 'full'
#   scripts/harden_local.sh check    only the PSM connectivity check on the newest PDN-step .odb of runs/local
#
# Needs: docker (LibreLane image runs natively on arm64), uv, git.  First run fetches tt-support-tools into ./tt
# (git-ignored) and builds .venv-tt; the PDK is fetched by ciel into ~/.ciel.
# Versions: LIBRELANE_VERSION and TT_TOOLS_REF come from .devcontainer/versions.env, the file the gds workflow and the
# dev container read, so a local run hardens with what CI hardens with. The LibreLane tools (OpenROAD, Yosys, Magic,
# KLayout) are not installed in the dev container: they run in the ghcr.io/librelane/librelane:$LIBRELANE_VERSION
# image, which is the same release the gds job pip-installs.
# Env: LIBRELANE_VERSION, TT_TOOLS_REF (override the file), TAG (runs/<tag>, default local)
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
_ll=${LIBRELANE_VERSION:-}; _tt=${TT_TOOLS_REF:-}
. "$ROOT/.devcontainer/versions.env"
LIBRELANE_VERSION=${_ll:-$LIBRELANE_VERSION}; TT_TOOLS_REF=${_tt:-$TT_TOOLS_REF}
LL_VER=$LIBRELANE_VERSION
TAG=${TAG:-local}
PDK=ihp-sg13cmos5l
mode=${1:-pdn}
target=${2:-full}

setup() {
    # tt-support-tools at exactly TT_TOOLS_REF (a commit); an existing ./tt at another commit is moved to it.
    if [ ! -d tt/.git ]; then
        git init -q tt && git -C tt remote add origin https://github.com/TinyTapeout/tt-support-tools
    fi
    if [ "$(git -C tt rev-parse HEAD 2>/dev/null)" != "$TT_TOOLS_REF" ]; then
        git -C tt fetch -q --depth 1 origin "$TT_TOOLS_REF"
        git -C tt checkout -q --detach FETCH_HEAD
        rm -rf .venv-tt  # its requirements may have changed with the checkout
    fi
    if [ ! -x .venv-tt/bin/python ]; then
        uv venv -q --python "$TT_PYTHON_VERSION" .venv-tt
        uv pip install -q --python .venv-tt/bin/python -r tt/requirements.txt
    fi
    # src/user_config.json + src/config_merged.json (the DEF template path is ../tt/tech/...)
    PATH="$ROOT/.venv-tt/bin:$PATH" .venv-tt/bin/python tt/tt_tool.py --create-user-config --pdk $PDK
}

ll() {  # librelane in docker, as tt_tool.py --harden calls it
    uv tool run --quiet --from "librelane==$LL_VER" librelane --docker-no-tty --dockerized \
        --pdk $PDK --run-tag "$TAG" --force-run-dir "runs/$TAG" --hide-progress-bar "$@" src/config_merged.json
}

# Re-enter runs/$TAG at its last finished step: that step is re-run (an unfinished one has no
# state_out.json) on the state the step before it wrote.  Step ids come from flow.log.
resume_args() {
    local dirs last prev id
    dirs=$(for d in runs/$TAG/[0-9]*/; do [ -f "$d/state_out.json" ] && echo "${d%/}"; done)
    last=$(echo "$dirs" | tail -1); prev=$(echo "$dirs" | tail -2 | head -1)
    [ -n "$last" ] || { echo "runs/$TAG has no finished step" >&2; exit 1; }
    id=$(sed -n "s/^Running '\([^']*\)' at '$(echo "$last" | sed 's/[.\/]/\\&/g')'.*/\1/p" "runs/$TAG/flow.log" | tail -1)
    [ -n "$id" ] || { echo "cannot find the step id of $last in flow.log" >&2; exit 1; }
    echo "resuming at $id ($last)" >&2
    printf '%s\n' --from "$id"
    [ "$prev" != "$last" ] && printf '%s\n' -i "$prev/state_out.json"
    return 0
}

stop_for() {
    case "$1" in
        pdn) echo "Project.ExtendPowerStripes" ;;
        place) echo "OpenROAD.DetailedPlacement" ;;
        full) echo "" ;;
        *) echo "unknown target $1" >&2; exit 2 ;;
    esac
}

pdn_check() {
    odb=$(ls -d runs/$TAG/*-project-extendpowerstripes/*.odb 2>/dev/null | head -1)
    [ -n "$odb" ] || { echo "no Project.ExtendPowerStripes .odb in runs/$TAG yet" >&2; exit 1; }
    echo "PSM connectivity check on $odb"
    docker run --rm -v "$ROOT:$ROOT" -w "$ROOT" -e ODB="$odb" "ghcr.io/librelane/librelane:$LL_VER" \
        openroad -exit -no_init scripts/pdn_check.tcl 2>&1 | grep -v "^\[WARNING PSM-0038\]" | tee "runs/$TAG/pdn_check.log" | tail -40
    # grep -c exits 1 when nothing matches
    if grep -q "^FAIL\|PSM-0043\|PSM-0069" "runs/$TAG/pdn_check.log"; then echo "PDN CHECK FAILED"; exit 1; fi
    echo "PDN CHECK PASSED"
}

case "$mode" in
    check) pdn_check ;;
    pdn|place|full)
        setup; rm -rf "runs/$TAG"; mkdir -p "runs/$TAG"; to=$(stop_for "$mode")
        ll ${to:+--to "$to"}
        [ "$mode" = pdn ] && pdn_check || true ;;
    resume)
        setup; [ -d "runs/$TAG" ] || { echo "no runs/$TAG to resume" >&2; exit 1; }
        to=$(stop_for "$target")
        args=(); while IFS= read -r l; do args+=("$l"); done < <(resume_args)
        # the re-run step overwrites its own directory; the steps after it are recomputed
        ll "${args[@]}" ${to:+--to "$to"}
        [ "$target" = pdn ] && pdn_check || true ;;
    *) sed -n 2,16p "$0"; exit 2 ;;
esac
