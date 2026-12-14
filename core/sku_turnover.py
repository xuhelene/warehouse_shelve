"""按近30天入库+出库箱数累计贡献80%/95%计算周转等级。"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from typing import Literal
from uuid import uuid4

import pandas as pd
from pydantic import BaseModel, ConfigDict

from core.paths import default_input_path, runtime_path
from core.settings_scope import scoped_path, current_scope


class TurnoverSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    source: Literal["recent", "history"] = "recent"


def read_settings():
    path = scoped_path("config/turnover_config.json", runtime_path("config/turnover_config.json"))
    return TurnoverSettings.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else TurnoverSettings()


def save_settings(values):
    path = scoped_path("config/turnover_config.json", runtime_path("config/turnover_config.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(values.model_dump_json(indent=2), encoding="utf-8")
    temporary.replace(path)
    return values


def calculate(content: bytes, filename: str, end_date: date | None, *, allow_empty=False, specs=None) -> dict:
    from apps.warehouse_data import _read_csv, _read_excel
    if not content:
        raise ValueError("上传文件为空，请选择包含数据的 CSV 或 XLSX 文件")
    if filename.lower().endswith(".xlsx"):
        frame = _read_excel(content)
    elif filename.lower().endswith(".csv"):
        frame = _read_csv(content)
    else:
        raise ValueError("仅支持 CSV、XLSX")
    frame.columns = [str(column).strip() for column in frame.columns]
    required = {"操作类型", "操作时间", "仓库编码", "货主编码", "货品编码", "订单单位数量", "订单单位"}
    if required - set(frame.columns):
        raise ValueError("缺少字段：" + "、".join(sorted(required - set(frame.columns))))
    scope = current_scope()
    if scope:
        frame = frame.loc[frame["仓库编码"].str.strip().eq(scope["warehouse_code"])]
        if "项目名称" not in frame.columns or frame["项目名称"].str.strip().eq("").any():
            raise ValueError("周转记录缺少项目名称")
        from core.location_catalog import project_scope
        frame = frame.loc[frame["项目名称"].str.strip().map(project_scope).eq(scope["project_code"])]
    movements = frame.loc[frame["操作类型"].str.strip().isin(["入库", "出库"])]
    if movements.empty and not allow_empty:
        raise ValueError("没有入库或出库记录")
    dates = pd.to_datetime(movements["操作时间"].str.strip(), errors="coerce")
    if dates.isna().any():
        raise ValueError("作业记录存在无效操作时间")
    end_date = end_date or dates.max().date()
    start_date = end_date - timedelta(days=29)
    selected = movements.loc[(dates.dt.date >= start_date) & (dates.dt.date <= end_date)]
    if selected.empty and not allow_empty:
        raise ValueError("所选30天窗口没有入库或出库记录，未更新结果")
    from apps.warehouse_data import load_specs, normalize_order, number
    # 规划时传入本次规格，使周转箱数与规划的单位换算口径一致；未传入时用默认规格。
    if specs is None:
        specs = load_specs()["rows"] if not selected.empty else []
    totals, outbound_totals = {}, {}
    for index, row in selected.iterrows():
        warehouse, owner, sku = row["仓库编码"].strip(), row["货主编码"].strip(), row["货品编码"].strip()
        if not warehouse or not owner or not sku:
            raise ValueError(f"第 {index + 2} 行：仓库编码、货主编码、货品编码不能为空")
        order = dict(sku_id=sku, warehouse_code=warehouse, owner_code=owner,
                     quantity=row["订单单位数量"], unit=row["订单单位"].strip(),
                     project_name=row.get("项目名称", ""), owner_name=row.get("货主名称", ""))
        key = (warehouse, owner, sku)
        # 零数量历史记录保留SKU、搬运量计0（评为低周转），不参与单位换算；规划订单仍禁止零数量。
        if number(order["quantity"], f"第 {index + 2} 行：{sku}订单单位数量") == 0:
            totals.setdefault(key, Decimal(0))
            continue
        try:
            normalize_order(order, specs)
        except ValueError as error:
            raise ValueError(f"第 {index + 2} 行：{error}") from error
        qty, ratio = order["base_quantity"], order["conversion_ratio"]
        totals[key] = totals.get(key, Decimal(0)) + qty / ratio
        if row["操作类型"].strip() == "出库":
            outbound_totals[key] = outbound_totals.get(key, Decimal(0)) + qty / ratio
    rows = []
    for warehouse in sorted({key[0] for key in totals}):
        ranked = sorted(((owner, sku, qty) for (wh, owner, sku), qty in totals.items() if wh == warehouse),
                        key=lambda item: (-item[2], item[1], item[0]))
        total = sum(qty for _, _, qty in ranked)
        cumulative = Decimal(0)
        for rank, (owner, sku, qty) in enumerate(ranked, 1):
            grade = "低" if not qty or not total else "高" if cumulative < total * Decimal('.8') else "中" if cumulative < total * Decimal('.95') else "低"
            cumulative += qty
            rows.append(dict(warehouse_code=warehouse, owner_code=owner, sku_id=sku,
                             outbound_boxes=str(outbound_totals.get((warehouse, owner, sku), Decimal(0))),
                             movement_boxes=str(qty), rank=rank, grade=grade))
    return dict(start_date=start_date.isoformat(), end_date=end_date.isoformat(),
                outbound_rows=sum(selected["操作类型"].str.strip().eq("出库")), sku_count=len(rows), rows=rows,
                metric="入库+出库订单数量按SKU订单单位与主单位换算为箱；按仓库+货主+SKU分别统计",
                ranking="同仓库按搬运量降序，累计贡献80%/95%；跨阈值条目归入当前等级；零搬运量最低；同量按SKU、货主编码排序")


def today():
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date()


def update(content=None, filename="", end_date=None, *, output_root=None, recent=False):
    sample = content is None
    if sample:
        path = default_input_path("data/slotting/orders.csv")
        content, filename = path.read_bytes(), path.name
    result = calculate(content, filename, today() if recent else end_date, allow_empty=recent)
    scope = current_scope()
    if scope:
        result["scope"] = scope
    result.update(run_id=uuid4().hex, source="recent" if recent else "sample" if sample else "upload",
                  filename=filename, updated_at=datetime.now(timezone.utc).isoformat())
    root = output_root or scoped_path("results/sku_turnover", runtime_path("results/sku_turnover"))
    folder = root / result["run_id"]
    folder.mkdir(parents=True)
    (folder / ("orders.xlsx" if filename.lower().endswith(".xlsx") else "orders.csv")).write_bytes(content)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    (folder / "result.json").write_text(text, encoding="utf-8")
    temporary = root / (result["run_id"] + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(root / "latest.json")
    if recent or not sample:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(root / ("recent.json" if recent else "history.json"))
    return result


def read_latest(source=None):
    root = scoped_path("results/sku_turnover", runtime_path("results/sku_turnover"))
    path = root / (source + ".json" if source else "latest.json")
    if source and not path.exists():
        path = root / "latest.json"
    if not path.exists():
        return None
    result = json.loads(path.read_text(encoding="utf-8"))
    if source and result.get("source") != ("upload" if source == "history" else source):
        return None
    scope = current_scope()
    if scope and "scope" not in result:
        result["rows"] = [r for r in result["rows"] if r["warehouse_code"] == scope["warehouse_code"]]
        if not result["rows"]:
            return None
        filename = "orders.xlsx" if result["filename"].lower().endswith(".xlsx") else "orders.csv"
        source = path.parent / result["run_id"] / filename
        if source.exists():
            result.update(calculate(source.read_bytes(), filename, date.fromisoformat(result["end_date"])))
        result["sku_count"] = len(result["rows"])
        result["scope"] = scope
    return result


def calculate_selected(settings, specs=None):
    if settings.source == "recent":
        path = default_input_path("data/slotting/orders.csv")
        return calculate(path.read_bytes(), path.name, today(), allow_empty=True, specs=specs)
    latest = read_latest("history")
    if not latest:
        raise ValueError("请先在周转等级页面上传历史订单并完成计算")
    root = scoped_path("results/sku_turnover", runtime_path("results/sku_turnover"))
    path = root / latest["run_id"] / ("orders.xlsx" if latest["filename"].lower().endswith(".xlsx") else "orders.csv")
    return calculate(path.read_bytes(), path.name, date.fromisoformat(latest["end_date"]), specs=specs)
