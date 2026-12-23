"""设置按组织、仓库、项目隔离；保留旧配置并为当前组合复制一次。"""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import shutil
import threading

from core.paths import default_input_path, runtime_path
from core.warehouse_config import is_default_warehouse, read_warehouse_config

_scope = ContextVar("settings_scope", default=None)
_lock = threading.Lock()


def selection_scope(selection):
    if not selection:
        raise ValueError("请先选择组织、仓库和项目")
    values = [selection.get(key) for key in ("orgCode", "warehouseCode", "erpId")]
    if any(value is None or not str(value).strip() for value in values):
        raise ValueError("组织、仓库和项目不能为空")
    return dict(zip(("org_code", "warehouse_code", "project_code"), map(str, values)))


def resolve_scope(org_code=None, warehouse_code=None, project_code=None):
    values = (org_code, warehouse_code, project_code)
    if all(value is None for value in values):
        return selection_scope(read_warehouse_config())
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("必须同时指定组织、仓库和项目")
    return dict(zip(("org_code", "warehouse_code", "project_code"), values))


def scope_key(scope):
    return sha256(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def scope_relative(relative, scope):
    category, rest = relative.split("/", 1)
    return f"{category}/scopes/{scope_key(scope)}/{rest}"


def migrate_legacy():
    marker = runtime_path("config/settings_legacy_scope.json")
    with _lock:
        if marker.exists():
            return
        selection = read_warehouse_config()
        if not selection:  # 尚未保存全局配置时，暂缓迁移，允许设置页按显式组合读取。
            return
        owner = selection_scope(selection)
        for relative in ("config/algorithm_config.json", "config/business_config.json", "results/sku_turnover"):
            source = runtime_path(relative)
            target = runtime_path(scope_relative(relative, owner))
            if source.is_dir():
                shutil.copytree(source, target, dirs_exist_ok=True)
            elif source.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    if relative == "config/business_config.json":
                        document = json.loads(source.read_text(encoding="utf-8"))
                        document["rules"] = [r for r in document["rules"] if r["warehouse_code"] == owner["warehouse_code"]]
                        target.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
                    else:
                        shutil.copy2(source, target)
        marker.parent.mkdir(parents=True, exist_ok=True)
        temporary = marker.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(owner, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(marker)


@contextmanager
def use_scope(scope):
    migrate_legacy()
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


def scoped_path(relative, legacy_path=None):
    scope = _scope.get()
    return runtime_path(scope_relative(relative, scope)) if scope else (legacy_path or runtime_path(relative))


def current_scope():
    return _scope.get()


def warehouse_relative(name):
    """当前仓库的布局、货位信息和备份位置；默认仓库及未指定仓库的脚本沿用 config/ 下的原位置。"""
    if belongs_to_default():
        return f"config/{name}"
    scope = _scope.get()
    return f"config/warehouses/{scope_key({k: scope[k] for k in ('org_code', 'warehouse_code')})}/{name}"


def belongs_to_default():
    """随项目发布的数据只属于默认仓库；未指定仓库的脚本也按默认仓库处理。"""
    scope = _scope.get()
    return not scope or is_default_warehouse(scope)


def packaged_path(relative):
    """随项目发布的布局和货位表。"""
    if not belongs_to_default():
        raise ValueError(f"仓库{_scope.get()['warehouse_code']}尚未导入布局和货位信息")
    return default_input_path(relative)
