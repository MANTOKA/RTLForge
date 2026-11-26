FROM ubuntu:22.04 AS toolchain_builder
ARG UBUNTU_MIRROR=
ARG BUILD_JOBS=2
ENV DEBIAN_FRONTEND=noninteractive
RUN if [ -n "$UBUNTU_MIRROR" ]; then sed -i \
    -e "s/archive.ubuntu.com/$UBUNTU_MIRROR/g" \
    -e "s/security.ubuntu.com/$UBUNTU_MIRROR/g" /etc/apt/sources.list; fi \
    && apt-get update -o Acquire::Retries=2 -o Acquire::http::Timeout=20 \
    && apt-get install -y --no-install-recommends \
    autoconf bison ca-certificates clang flex g++ gawk git libffi-dev libfl-dev \
    libreadline-dev lld make pkg-config python3-pip tcl-dev zlib1g-dev \
    && python3 -m pip install --no-cache-dir cmake==3.31.6 \
    && rm -rf /var/lib/apt/lists/*
RUN apt-get update -o Acquire::Retries=2 -o Acquire::http::Timeout=20 \
    && apt-get install -y --no-install-recommends help2man \
    && rm -rf /var/lib/apt/lists/*

# Release archives include the Yosys Slang/ABC dependencies; hashes pin their contents.
ADD --checksum=sha256:18658731b46922ef660bcb650be0aa503d751e5c17eb9d4644fdfabb11835198 \
    https://codeload.github.com/verilator/verilator/tar.gz/refs/tags/v5.054 /src/verilator.tar.gz
RUN tar -xzf /src/verilator.tar.gz -C /src \
    && cd /src/verilator-5.054 && autoconf \
    && ./configure --prefix=/opt/eda/verilator CXXFLAGS="-O2 -g0" \
    && make -j"$BUILD_JOBS" && make install

FROM toolchain_builder AS yosys_builder
RUN apt-get update -o Acquire::Retries=2 -o Acquire::http::Timeout=20 \
    && apt-get install -y --no-install-recommends g++-12 \
    && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:c6bd8b83aad633f6786fc861fe8f5dbc74c37bfae77f7bd0220e6f00f15f1d55 \
    https://github.com/YosysHQ/yosys/releases/download/v0.70/yosys.tar.gz /src/yosys.tar.gz
RUN mkdir /src/yosys && tar -xzf /src/yosys.tar.gz -C /src/yosys \
    && cmake -S /src/yosys -B /src/yosys-build \
       -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=gcc-12 -DCMAKE_CXX_COMPILER=g++-12 \
       -DCMAKE_INSTALL_PREFIX=/opt/eda/yosys -DBUILD_SHARED_LIBS=OFF \
       -DYOSYS_USE_BUNDLED_LIBS=ON -DYOSYS_ENABLE_UNIT_TESTS=OFF \
    && cmake --build /src/yosys-build --parallel "$BUILD_JOBS" \
    && cmake --install /src/yosys-build --strip

FROM ubuntu:22.04 AS progress_builder
ARG UBUNTU_MIRROR=
RUN if [ -n "$UBUNTU_MIRROR" ]; then sed -i \
    -e "s/archive.ubuntu.com/$UBUNTU_MIRROR/g" \
    -e "s/security.ubuntu.com/$UBUNTU_MIRROR/g" /etc/apt/sources.list; fi \
    && apt-get update -o Acquire::Retries=2 -o Acquire::http::Timeout=20 \
    && apt-get install -y --no-install-recommends \
    iverilog gcc libc6-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY rtlforge/services/eda_progress.c .
RUN iverilog-vpi eda_progress.c

FROM ubuntu:22.04
ARG UBUNTU_MIRROR=

WORKDIR /work

# 设置环境变量，避免交互式弹窗打断构建
ENV DEBIAN_FRONTEND=noninteractive

# Install the deterministic EDA toolchain used by the sandbox.
RUN if [ -n "$UBUNTU_MIRROR" ]; then sed -i \
    -e "s/archive.ubuntu.com/$UBUNTU_MIRROR/g" \
    -e "s/security.ubuntu.com/$UBUNTU_MIRROR/g" /etc/apt/sources.list; fi \
    && apt-get update -o Acquire::Retries=2 -o Acquire::http::Timeout=20 \
    && apt-get install -y --no-install-recommends \
    iverilog \
    libffi8 libfl2 libreadline8 libstdc++6 libtcl8.6 zlib1g \
    python3 \
    perl \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# A fixed unprivileged identity prevents generated RTL from running as root.
RUN groupadd --gid 10001 eda \
    && useradd --uid 10001 --gid eda --no-create-home --shell /usr/sbin/nologin eda \
    && mkdir -p /work /opt/rtlforge \
    && chown -R eda:eda /work /opt/rtlforge

COPY --chown=eda:eda tool_wrapper.py /opt/rtlforge/tool_wrapper.py
COPY --from=yosys_builder /opt/eda /opt/eda
COPY --chown=eda:eda rtlforge/services/simulation_progress.py /opt/rtlforge/rtlforge/services/simulation_progress.py
COPY --from=progress_builder --chown=eda:eda /build/eda_progress.vpi /opt/rtlforge/rtlforge/services/eda_progress.vpi
COPY --chown=eda:eda rtlforge/static_quality.py rtlforge/static_score_v2.json /opt/rtlforge/rtlforge/

ENV PATH=/opt/eda/verilator/bin:/opt/eda/yosys/bin:$PATH \
    TMPDIR=/work \
    RTLFORGE_YOSYS_FRONTEND=slang \
    RTLFORGE_INPUT_ROOT=/inputs \
    RTLFORGE_SCORE_CONFIG=/opt/rtlforge/rtlforge/static_score_v2.json

USER 10001:10001

RUN verilator --version | grep 'Verilator 5.054' \
    && yosys -V | grep 'Yosys 0.70' \
    && yosys -Q -T -p 'help read_slang' | grep 'read_slang' \
    && iverilog -V 2>&1 | grep 'Icarus Verilog version 11.0'

CMD ["python3", "-u", "/opt/rtlforge/tool_wrapper.py"]
