#!/bin/sh
# 在项目根目录或任意目录调用；使用当前 Python 环境，可通过 PYTHON 指定解释器。
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec "${PYTHON:-python3}" -u -m tools.benchmark_inbound_copt "$@"
