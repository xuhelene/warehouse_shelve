"""仓库清单：随项目发布的默认仓库，以及通过布局导入新增的仓库。"""
from functools import lru_cache
import json

from core import paths
from core.paths import default_input_path, runtime_path

FIELDS = ("orgCode", "orgName", "warehouseName", "warehouseCode", "warehouseId")


def read_warehouse_config():
    """旧版保存的全局仓库选择，只用于确定默认仓库和旧设置的归属，不再写入。"""
    path = runtime_path("config/warehouse_config.json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@lru_cache(maxsize=4)
def _default(root):
    return read_warehouse_config() or json.loads(default_input_path("data/warehouse.json").read_text(encoding="utf-8"))


def default_warehouse():
    """默认仓库沿用原有的布局和货位文件；运行期间不变，逐货位查询时不重复读文件。"""
    return _default(paths.RUNTIME_ROOT)


def is_default_warehouse(scope):
    default = default_warehouse()
    return (scope["org_code"], scope["warehouse_code"]) == (str(default["orgCode"]), str(default["warehouseCode"]))


def list_warehouses():
    saved = [json.loads(path.read_text(encoding="utf-8")) for path in runtime_path("config/warehouses").glob("*/warehouse.json")]
    return [{key: row[key] for key in FIELDS} for row in
            [default_warehouse(), *sorted(saved, key=lambda r: (r["orgCode"], r["warehouseCode"]))]]
