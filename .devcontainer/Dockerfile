# Metronome dev environment: Python + cocotb, OSS CAD Suite (yosys+slang, sby, bitwuzla, verilator, gtkwave), Icarus
# Verilog 13, and the IHP SG13CMOS5L standard-cell views needed for scripts/synth.sh and gate-level simulation.
# Builds natively on linux/amd64 and linux/arm64 (Apple Silicon).
#
# Every tool version comes from .devcontainer/versions.env, the same file the CI workflows read (see the header there
# and scripts/check_versions.py). Do not write a version into this file; the base image tag below is the one
# exception (FROM cannot read a file) and check_versions.py checks it against PYTHON_VERSION.
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

ARG TARGETARCH

# The base image ships a Yarn apt source whose key has expired; we do not need it.
RUN rm -f /etc/apt/sources.list.d/yarn.list && apt-get update && export DEBIAN_FRONTEND=noninteractive \
    && apt-get install -y --no-install-recommends make git curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*

# OSS CAD Suite; the tarball is verified against the sha256 in versions.env.
RUN --mount=type=bind,source=.devcontainer/versions.env,target=/versions.env \
    set -eux; . /versions.env; \
    case "$TARGETARCH" in \
      amd64) a=x64;   sum=$OSS_CAD_SHA256_X64 ;; \
      arm64) a=arm64; sum=$OSS_CAD_SHA256_ARM64 ;; \
      *) echo "unsupported arch $TARGETARCH"; exit 1 ;; \
    esac; \
    d=$(echo "$OSS_CAD_DATE" | tr -d -); \
    curl -fsSL -o /tmp/suite.tgz \
      "https://github.com/YosysHQ/oss-cad-suite-build/releases/download/${OSS_CAD_DATE}/oss-cad-suite-linux-${a}-${d}.tgz"; \
    echo "$sum  /tmp/suite.tgz" | sha256sum -c -; \
    tar -xzf /tmp/suite.tgz -C /opt; rm /tmp/suite.tgz

# Standalone Icarus Verilog for cocotb, the version the Tiny Tapeout gl_test action installs (CI uses that build in every
# job that simulates). Built from the upstream tag, whose commit is checked, because Tiny Tapeout only ships an amd64
# .deb. Not the OSS CAD Suite's iverilog (14-devel): its vvp wrapper forces the suite's own lib/ dir, whose libgpi.so (a
# cocotb dev build) does not match pip's cocotb ("undefined symbol: gpi_debug_enabled", seen on linux-arm64).
# Installed in /usr/local/bin, ahead of the suite. `iverilog -V` prints "v13_0-dirty": autoconf.sh regenerates the
# tracked configure script, so the git describe is dirty; the TT .deb reports the same string.
RUN --mount=type=bind,source=.devcontainer/versions.env,target=/versions.env \
    set -eux; . /versions.env; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends autoconf gperf flex bison g++ libz-dev; \
    git clone --branch "$IVERILOG_REF" https://github.com/steveicarus/iverilog.git /tmp/iverilog; \
    cd /tmp/iverilog; \
    test "$(git rev-parse HEAD)" = "$IVERILOG_COMMIT"; \
    sh autoconf.sh; ./configure --prefix=/usr/local; make -j"$(nproc)"; make install; \
    cd /; rm -rf /tmp/iverilog /var/lib/apt/lists/*; \
    iverilog -V | head -1 | grep -F "version 13.0"

# IHP SG13CMOS5L: only the stdcell and IO libs.ref views (liberty + Verilog models), at the IHP-Open-PDK commit that the
# gds / precheck / gl_test jobs install through ciel (their PDK_VERSION).
RUN --mount=type=bind,source=.devcontainer/versions.env,target=/versions.env \
    set -eux; . /versions.env; \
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
RUN --mount=type=bind,source=.devcontainer/versions.env,target=/versions.env \
    . /versions.env && pip install --no-cache-dir "uv==$UV_VERSION"
ENV UV_PYTHON=/usr/local/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH
COPY pyproject.toml uv.lock /tmp/uvsync/
RUN cd /tmp/uvsync && uv sync --frozen --no-install-project --group test && rm -rf /tmp/uvsync

# post-create.sh prints these; scripts/harden_local.sh reads the same file from the checkout.
COPY .devcontainer/versions.env /etc/metronome-versions.env
