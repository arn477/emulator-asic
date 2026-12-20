# Metronome dev environment: Python + cocotb, OSS CAD Suite (iverilog, yosys+slang, sby, bitwuzla, verilator,
# gtkwave), and the IHP SG13CMOS5L standard-cell views needed for scripts/synth.sh and gate-level simulation.
# Builds natively on linux/amd64 and linux/arm64 (Apple Silicon).
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

ARG TARGETARCH
# Same OSS CAD Suite release as .github/workflows/verify.yaml.
ARG OSS_CAD_DATE=2026-12-18
# IHP-Open-PDK commit (dev branch, which carries ihp-sg13cmos5l). Bump deliberately.
ARG IHP_PDK_REF=b1dafc43fb0553f475d27e8550d56bda2540f64c

# The base image ships a Yarn apt source whose key has expired; we do not need it.
RUN rm -f /etc/apt/sources.list.d/yarn.list && apt-get update && export DEBIAN_FRONTEND=noninteractive \
    && apt-get install -y --no-install-recommends make git curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*

# OSS CAD Suite
RUN set -eux; \
    case "$TARGETARCH" in amd64) a=x64 ;; arm64) a=arm64 ;; *) echo "unsupported arch $TARGETARCH"; exit 1 ;; esac; \
    d=$(echo "$OSS_CAD_DATE" | tr -d -); \
    curl -fsSL -o /tmp/suite.tgz \
      "https://github.com/YosysHQ/oss-cad-suite-build/releases/download/${OSS_CAD_DATE}/oss-cad-suite-linux-${a}-${d}.tgz"; \
    tar -xzf /tmp/suite.tgz -C /opt; rm /tmp/suite.tgz

# Standalone Icarus Verilog for cocotb. The suite's vvp wrapper forces the suite's own lib/ dir, whose libgpi.so
# (a cocotb dev build) does not match pip's cocotb ("undefined symbol: gpi_debug_enabled"; seen with the
# linux-arm64 build, while the x64 build in CI works). v12_0 matches the
# apt iverilog that the Tiny Tapeout test job gets on ubuntu-24.04. Installed in /usr/local/bin, ahead of the suite.
ARG IVERILOG_REF=v12_0
RUN set -eux; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends autoconf gperf flex bison g++ libz-dev; \
    git clone --depth 1 --branch "$IVERILOG_REF" https://github.com/steveicarus/iverilog.git /tmp/iverilog; \
    cd /tmp/iverilog; sh autoconf.sh; ./configure --prefix=/usr/local; make -j"$(nproc)"; make install; \
    cd /; rm -rf /tmp/iverilog /var/lib/apt/lists/*

# IHP SG13CMOS5L: only the stdcell and IO libs.ref views (liberty + Verilog models).
RUN set -eux; \
    git clone --filter=blob:none --no-checkout https://github.com/IHP-GmbH/IHP-Open-PDK.git /opt/pdk; \
    cd /opt/pdk; \
    git sparse-checkout init --cone; \
    git sparse-checkout set ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell ihp-sg13cmos5l/libs.ref/sg13cmos5l_io; \
    git checkout "$IHP_PDK_REF"; \
    rm -rf .git; \
    test -f ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/lib/sg13cmos5l_stdcell_slow_1p08V_125C.lib

# sigrok-cli (+ libsigrokdecode): independent protocol decoders for scripts/sigrok_check.py. Same apt package as the
# `sigrok` job in .github/workflows/verify.yaml. Kept after the expensive layers so they stay cached.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends sigrok-cli \
    && rm -rf /var/lib/apt/lists/*

# The suite goes LAST on PATH so its bundled Python does not hide the one with cocotb (same as CI).
ENV PDK_ROOT=/opt/pdk \
    PDK=ihp-sg13cmos5l \
    YOSYSHQ_ROOT=/opt/oss-cad-suite/ \
    PATH=/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin:/opt/oss-cad-suite/bin

# uv manages the Python dependencies (pyproject.toml + uv.lock). The venv lives outside the bind-mounted workspace
# and is first on PATH, so `python` and `cocotb-config` resolve to it. It is built on the image's own Python (cocotb
# needs a shared libpython; uv-managed standalone builds have caused trouble). post-create.sh installs the project.
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /uvx /bin/
ENV UV_PYTHON=/usr/local/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH
COPY pyproject.toml uv.lock /tmp/uvsync/
RUN cd /tmp/uvsync && uv sync --frozen --no-install-project --group test && rm -rf /tmp/uvsync
