"""两个推荐页面共用的仓库配置与平台请求参数。"""
import json
import os
import threading

from core.paths import runtime_path

_lock = threading.Lock()


def read_warehouse_config():
    with _lock:
        path = runtime_path("config/warehouse_config.json")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_warehouse_config(config):
    with _lock:
        path = runtime_path("config/warehouse_config.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    return config


def get_warehouse_params():
    """返回 warehouseCode、warehouseId、erpId；空值原样保留。"""
    config = read_warehouse_config()
    if config is None:
        raise ValueError("请先在推荐页面加载并保存仓库配置")
    return {key: config[key] for key in ("warehouseCode", "warehouseId", "erpId")}
