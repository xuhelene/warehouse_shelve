#!/bin/sh
# 使用现有服务器 Python/COPT 环境；可用 PYTHON 指定解释器。
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
exec "${PYTHON:-python3}" -u -m tools.benchmark_quick_relocation \
  --backend copt --max-tasks 20 --max-columns 5 \
  --time-limit 60 --threads 8 --layer-weight 1 "$@"
