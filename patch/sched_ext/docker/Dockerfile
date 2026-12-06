# SPDX-License-Identifier: GPL-2.0-only
#
# Reproducible build environment for the sched_ext backport verification.
# Mirrors the CI toolchain (clang/lld 18 + pahole/dtc) and keeps the build off
# the host: docker run --rm -v "$PWD/fullsrc:/work" -w /work rmx-kbuild:clang18 ...
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN sed -i 's|http://archive.ubuntu.com/ubuntu|https://mirrors.tuna.tsinghua.edu.cn/ubuntu|g; s|http://security.ubuntu.com/ubuntu|https://mirrors.tuna.tsinghua.edu.cn/ubuntu|g' /etc/apt/sources.list.d/ubuntu.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      clang-18 lld-18 llvm-18 make bc flex bison libssl-dev libelf-dev \
      device-tree-compiler pahole python3 gcc g++ libc6-dev zstd cpio \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*
ENV PATH=/usr/lib/llvm-18/bin:$PATH
WORKDIR /work
