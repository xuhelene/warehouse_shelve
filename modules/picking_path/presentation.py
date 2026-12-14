"""拣货展示汇总；保留求解器原始明细供库存扣减及路线追溯。"""
from decimal import Decimal


def summarize_picks(picks, *, within_trip):
    groups = {}
    identity = ("warehouse_code", "project_name", "owner_code", "sku_id", "slot_id", "location_code",
                "base_unit", "conversion_ratio", "trip") + (("order_no",) if within_trip else ())
    for row in picks:
        key = tuple(str(row.get(field, "")) for field in identity)
        groups.setdefault(key, []).append(row)
    result = []
    for rows in groups.values():
        summary = dict(rows[0])
        for field in ("base_quantity", "boxes") + (("quantity",) if all("quantity" in row for row in rows) else ()):
            summary[field] = str(sum((Decimal(str(row[field])) for row in rows), Decimal(0)))
        for field in ("order_no", "trip", "timestamp"):
            values = list(dict.fromkeys(str(row[field]) for row in rows if row.get(field) is not None))
            summary[field] = "、".join(values)
        for field in ("tail", "mixed", "appended"):
            if any(field in row for row in rows):
                summary[field] = any(row.get(field, False) for row in rows)
        result.append(summary)
    return sorted(result, key=lambda row: int(row.get("trip") or 0))
