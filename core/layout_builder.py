"""由货架表（业务信息）和仓库布局信息表（物理信息）生成布局 JSON。

用法：python -m core.layout_builder 货架表.xlsx 仓库布局信息表.xlsx 输出.json
"""
import heapq
import json
import math
import sys
from pathlib import Path

import pandas as pd

LEVEL_HEIGHT = 1.7  # 与 WarehouseLayout.leg 的固定层高一致，仅用于提示
TOLERANCE = 0.01  # 重叠判断允许的测量误差（米）


def _text(row, field, where, choices=None, default=None):
    value = str(row.get(field, "")).strip() or default
    if not value:
        raise ValueError(f"{where}：缺少“{field}”")
    if choices and value not in choices:
        raise ValueError(f"{where}：“{field}”须为{'、'.join(choices)}，当前为{value}")
    return value


def _number(row, field, where, positive=False, integer=False):
    text = _text(row, field, where)
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or positive and value <= 0 or integer and value != int(value):
        raise ValueError(f"{where}：“{field}”须为{'正' if positive else ''}{'整数' if integer else '数'}，当前为{text}")
    return int(value) if integer else round(value, 4)


def _rows(source, sheet, header, key, first_row, **options):
    try:
        frame = pd.read_excel(source, sheet_name=sheet, header=header, dtype=str, **options).fillna("")
    except ValueError as error:
        raise ValueError(f"无法读取{sheet or '货架表'}，请使用 xlsx 模板并保留工作表名称和表头") from error
    if key not in frame.columns:
        raise ValueError(f"{sheet or '货架表'}缺少字段：{key}")
    return [(f"{sheet or '货架表'}第{i + first_row}行", row) for i, row in enumerate(frame.to_dict("records"))
            if any(str(v).strip() for v in row.values())]


def _unique(items, key, where, name):
    if key in items:
        raise ValueError(f"{where}：{name}{key}重复")


def _read_aisles(book):
    # 第2行是填写要求，数据从第3行开始。
    sheets = {name: _rows(book, name, 0, key, 3, skiprows=[1])
              for name, key in (("巷道", "巷道编号"), ("货架排", "排号"), ("层高", "排号"), ("横通道", "横通道编号"), ("出入口", "出入口编号"))}
    aisles, racks, heights, crosses, ports = {}, [], {}, {}, {}
    for where, row in sheets["巷道"]:
        key = _text(row, "巷道编号", where)
        _unique(aisles, key, where, "巷道编号")
        aisles[key] = dict(x=_number(row, "中心线x（米）", where), y0=_number(row, "起点y（米）", where),
                           y1=_number(row, "终点y（米）", where), width=_number(row, "宽度（米）", where, True),
                           direction=_text(row, "通行方向", where, ("双向", "向里", "向外"), "双向"))
        if aisles[key]["y0"] >= aisles[key]["y1"]:
            raise ValueError(f"{where}：终点y须大于起点y")
    for where, row in sheets["货架排"]:
        rack = dict(where=where, rack=_number(row, "排号", where, True, True),
                    first=_number(row, "起始列", where, True, True), last=_number(row, "结束列", where, True, True),
                    aisle=_text(row, "取货巷道", where, tuple(aisles)), side=_text(row, "位于巷道哪侧", where, ("左", "右")),
                    edge=_number(row, "起始列外边缘y（米）", where), pitch=_number(row, "列距（米）", where, True),
                    depth=_number(row, "货架深度（米）", where, True),
                    sign=1 if _text(row, "列号方向", where, ("向里递增", "向外递增")) == "向里递增" else -1)
        if rack["first"] > rack["last"]:
            raise ValueError(f"{where}：结束列不能小于起始列")
        if any(r["rack"] == rack["rack"] and r["first"] <= rack["last"] and rack["first"] <= r["last"] for r in racks):
            raise ValueError(f"{where}：{rack['rack']}排的列范围与其他行重叠")
        racks.append(rack)
    for where, row in sheets["层高"]:
        key = _number(row, "排号", where, True, True), _number(row, "层", where, True, True)
        _unique(heights, key, where, "排号和层")
        heights[key] = _number(row, "层高（米）", where, True)
    for where, row in sheets["横通道"]:
        key = _text(row, "横通道编号", where)
        _unique({**aisles, **crosses}, key, where, "通道编号")
        ends = [_text(row, field, where, tuple(aisles)) for field in ("起始巷道", "结束巷道")]
        x0, x1 = sorted(aisles[a]["x"] for a in ends)
        y = _number(row, "中心线y（米）", where)
        linked = [k for k, a in aisles.items() if x0 <= a["x"] <= x1]
        outside = [k for k in linked if not aisles[k]["y0"] <= y <= aisles[k]["y1"]]
        if x0 == x1 or outside:
            raise ValueError(f"{where}：" + (f"中心线y不在巷道{'、'.join(outside)}的范围内" if outside else "须连接两条不同位置的巷道"))
        width = _number(row, "宽度（米）", where, True) if str(row.get("宽度（米）", "")).strip() else 1.0
        crosses[key] = dict(y=y, x0=x0, x1=x1, linked=linked, width=width,
                            direction=_text(row, "通行方向", where, ("双向", "向右", "向左"), "双向"))
    for where, row in sheets["出入口"]:
        key = _text(row, "出入口编号", where)
        _unique(ports, key, where, "出入口编号")
        x, y = _number(row, "x（米）", where), _number(row, "y（米）", where)
        target = _text(row, "接入通道", where, (*aisles, *crosses))
        foot = (aisles[target]["x"], y) if target in aisles else (x, crosses[target]["y"])
        inside = (aisles[target]["y0"] <= y <= aisles[target]["y1"] if target in aisles
                  else crosses[target]["x0"] <= x <= crosses[target]["x1"])
        if not inside:
            raise ValueError(f"{where}：出入口无法垂直接入{target}")
        ports[key] = dict(type=_text(row, "类型", where, ("入库", "出库", "共用")), at=(x, y), foot=foot, target=target,
                          default=_text(row, "是否默认", where, ("是", "否")) == "是")
    return aisles, racks, heights, crosses, ports


def _read_slots(shelf, racks, heights):
    slots, warehouses, unmatched = {}, set(), []
    for where, row in _rows(shelf, 0, 1, "货位编号", 3):
        if str(row.get("货位类型", "")).strip() == "临时货位":
            continue
        code = _text(row, "货位编号", where)
        rack, column, level = (_number(row, k, where, True, True) for k in ("排号", "列", "层"))
        slot_id = f"C{rack}-{column}-{level}"  # 沿用系统现有的内部货位标识
        _unique(slots, slot_id, where, "排列层")
        if any(s["code"] == code for s in slots.values()):
            raise ValueError(f"{where}：货位编号{code}重复")
        segment = next((r for r in racks if r["rack"] == rack and r["first"] <= column <= r["last"]), None)
        if segment is None:
            unmatched.append(code)
            continue
        missing = [k for k in range(1, level + 1) if (rack, k) not in heights]
        if missing:
            raise ValueError(f"层高：缺少{rack}排第{missing[0]}层")
        warehouses.add(_text(row, "仓库编码", where))
        slots[slot_id] = dict(code=code, rack=rack, column=column, level=level, height=heights[rack, level], segment=segment,
                              z=sum(heights[rack, k] for k in range(1, level)))
    if unmatched:
        raise ValueError(f"{len(unmatched)}个货位不在“货架排”的列范围内：{'、'.join(unmatched[:10])}")
    if len(warehouses) != 1:
        raise ValueError(f"货架表须且只能包含一个仓库的正常货位，当前仓库：{'、'.join(sorted(warehouses)) or '无'}")
    # 固定货位顺序，避免等距货位的选择受表格行序影响。
    return warehouses.pop(), dict(sorted(slots.items(), key=lambda kv: (kv[1]["rack"], kv[1]["column"], kv[1]["level"])))


def _column_y(segment, column):
    return round(segment["edge"] + segment["sign"] * segment["pitch"] * (column - segment["first"] + .5), 4)


def _check_geometry(aisles, racks, crosses, slots):
    """检查货架与货架、巷道、横通道的重叠；返回漏填横通道的提示。"""
    warnings = []
    for rack in racks:
        own = [s for s in slots.values() if s["segment"] is rack]
        if not own:
            raise ValueError(f"{rack['where']}：货架表中没有对应货位")
        aisle = aisles[rack["aisle"]]
        rack["x"] = round(aisle["x"] + (1 if rack["side"] == "右" else -1) * (aisle["width"] + rack["depth"]) / 2, 4)
        end = rack["edge"] + rack["sign"] * rack["pitch"] * (rack["last"] - rack["first"] + 1)
        rack["box"] = (rack["x"] - rack["depth"] / 2, rack["x"] + rack["depth"] / 2, *sorted((rack["edge"], end)))
        columns = sorted({s["column"] for s in own})
        outside = [c for c in columns if not aisle["y0"] <= _column_y(rack, c) <= aisle["y1"]]
        if outside:
            raise ValueError(f"{rack['where']}：第{outside[0]}列的取货点超出巷道{rack['aisle']}的范围")
        ground = {s["column"] for s in own if s["level"] == 1}

        def crossed(column):
            y = _column_y(rack, column)
            return [k for k, c in crosses.items() if abs(c["y"] - y) < rack["pitch"] / 2 - TOLERANCE and c["x0"] < rack["x"] < c["x1"]]
        blocked = [(c, crossed(c)[0]) for c in sorted(ground) if crossed(c)]
        if blocked:
            raise ValueError(f"{rack['where']}：横通道{blocked[0][1]}穿过第{blocked[0][0]}列的底层货位")
        gaps = []
        for column in columns:
            if ground and column not in ground:
                gaps[-1].append(column) if gaps and gaps[-1][-1] == column - 1 else gaps.append([column])
        for gap in gaps:
            between = min(a["x"] for a in aisles.values()) < rack["x"] < max(a["x"] for a in aisles.values())
            if len(gap) > 1 and between and not any(crossed(c) for c in gap):
                warnings.append(f"{rack['rack']}排第{gap[0]}—{gap[-1]}列没有底层货位，但未填写对应横通道，请确认是否可通行")
    boxes = [(f"{r['rack']}排{r['first']}—{r['last']}列", r["box"]) for r in racks]
    lanes = [(f"巷道{k}", (a["x"] - a["width"] / 2, a["x"] + a["width"] / 2, a["y0"], a["y1"])) for k, a in aisles.items()]
    for i, (name, a) in enumerate(boxes):
        for other, b in boxes[i + 1:] + lanes:
            if min(a[1], b[1]) - max(a[0], b[0]) > TOLERANCE and min(a[3], b[3]) - max(a[2], b[2]) > TOLERANCE:
                raise ValueError(f"{name}与{other}重叠，请检查中心线、宽度和起始列外边缘")
    return warnings


def _build_network(aisles, crosses, ports, slots):
    """在取货点、交叉口和出入口接入点拆分通道，返回有向线段。"""
    points = {k: {a["y0"], a["y1"]} for k, a in aisles.items()} | {k: {c["x0"], c["x1"]} for k, c in crosses.items()}
    for slot in slots.values():
        points[slot["segment"]["aisle"]].add(_column_y(slot["segment"], slot["column"]))
    for key, cross in crosses.items():
        for aisle in cross["linked"]:
            points[aisle].add(cross["y"])
            points[key].add(aisles[aisle]["x"])
    for port in ports.values():
        points[port["target"]].add(port["foot"][1 if port["target"] in aisles else 0])
    edges = []
    for key, values in points.items():
        lane = aisles.get(key) or crosses[key]
        line = [(lane["x"], v) if key in aisles else (v, lane["y"]) for v in sorted(values)]
        for a, b in zip(line, line[1:]):
            if lane["direction"] in ("向外", "向左"):
                a, b = b, a
            edges.append((a, b, "both" if lane["direction"] == "双向" else "forward"))
    return edges + [(p["at"], p["foot"], "both") for p in ports.values() if p["at"] != p["foot"]]


def _reachable(edges, start, reverse=False):
    graph = {}
    for a, b, direction in edges:
        a, b = (b, a) if reverse else (a, b)
        graph.setdefault(a, []).append(b)
        if direction == "both":
            graph.setdefault(b, []).append(a)
    seen, queue = {start}, [start]
    while queue:
        for node in graph.get(queue.pop(), []):
            if node not in seen:
                seen.add(node)
                queue.append(node)
    return seen


def _visualization(aisles, racks, crosses, slots, origin):
    """三维对象，坐标与路网一致（米）；颜色沿用现有预览。"""
    objects = []

    def box(x, y, z, width, depth, height, color, opacity=1, **extra):
        objects.append(dict(type="box", size=dict(width=width, height=height, depth=depth),
                            position=dict(x=x, y=y, z=z), color=color, opacity=opacity, **extra))

    def label(text, x, y, z, scale, **extra):
        objects.append(dict(type="label", text=text, position=dict(x=x, y=y, z=z), scale=scale, **extra))
    lanes = [(a["x"] - a["width"] / 2, a["x"] + a["width"] / 2, a["y0"], a["y1"]) for a in aisles.values()]
    lanes += [(c["x0"], c["x1"], c["y"] - c["width"] / 2, c["y"] + c["width"] / 2) for c in crosses.values()]
    areas = lanes + [r["box"] for r in racks] + [(origin[0], origin[0], origin[1], origin[1])]
    x0, x1, y0, y1 = (f(a[i] for a in areas) for i, f in enumerate((min, max, min, max)))
    box((x0 + x1) / 2, (y0 + y1) / 2, -.1, x1 - x0 + 1, y1 - y0 + 1, .08, 16448766)
    for i, (a, b, c, d) in enumerate(lanes):
        box((a + b) / 2, (c + d) / 2, 0 if i < len(aisles) else .01, b - a, d - c, .025, 14018797 if i < len(aisles) else 11526620)
    for key, aisle in aisles.items():
        label(key, aisle["x"], aisle["y1"] + .8, .3, .7)
    for key, cross in crosses.items():
        label(key, cross["x0"], cross["y"], .3, .7)
    label("起点", origin[0], origin[1] - .8, .3, .7)
    for slot_id, slot in slots.items():
        rack, y, depth, pitch = slot["segment"], _column_y(slot["segment"], slot["column"]), slot["segment"]["depth"], slot["segment"]["pitch"]
        box(rack["x"], y, slot["z"] + slot["height"] / 2, depth * .88, pitch * .84, slot["height"] * .74, 14017003, .22, slot_id=slot_id)
        box(rack["x"], y, slot["z"], depth * .97, pitch * .99, .055, 14654802, metadata=dict(level=slot["level"], rack=f"C{slot['rack']}"))
    for rack in racks:
        name, own = f"C{rack['rack']}", [s for s in slots.values() if s["segment"] is rack]
        for column in sorted({s["column"] for s in own}):
            top = max(s["z"] + s["height"] for s in own if s["column"] == column)
            for side in (-1, 1):
                box(rack["x"] + side * rack["depth"] * .475, _column_y(rack, column) - rack["pitch"] / 2, top / 2,
                    .045, .045, top, 5335424, metadata=dict(rack=name))
        label(name, rack["x"], rack["box"][2] - 2.2, 2, .9, metadata=dict(rack=name))
        for column in {rack["first"], rack["last"]}:
            label(str(column), rack["x"], _column_y(rack, column), max(s["z"] + s["height"] for s in own) + .3, .25, metadata=dict(rack=name))
    return dict(coordinate_system="Z_UP", unit="m", position_anchor="center",
                config=dict(origin=dict(x=origin[0], y=origin[1], z=0)), objects=objects)


def build_layout(shelf, aisle_book):
    """返回（布局文档, 提示列表）；输入不合法时抛出 ValueError。"""
    aisles, racks, heights, crosses, ports = _read_aisles(aisle_book)
    warehouse, slots = _read_slots(shelf, racks, heights)
    warnings = _check_geometry(aisles, racks, crosses, slots)
    defaults = {}
    for kind, name in (("inbound", "入库"), ("outbound", "出库")):
        found = [k for k, p in ports.items() if p["default"] and p["type"] in (name, "共用")]
        if len(found) != 1:
            raise ValueError(f"出入口：{name}须且只能有一个默认口，当前{len(found)}个")
        defaults[kind] = found[0]
    edges = _build_network(aisles, crosses, ports, slots)
    for kind, text in (("inbound", "默认入口无法到达"), ("outbound", "无法到达默认出口")):
        reached = _reachable(edges, ports[defaults[kind]]["at"], reverse=kind == "outbound")
        lost = [s["code"] for s in slots.values()
                if (aisles[s["segment"]["aisle"]]["x"], _column_y(s["segment"], s["column"])) not in reached]
        if lost:
            raise ValueError(f"{len(lost)}个货位{text}：{'、'.join(lost[:10])}")
    start = ports[defaults["inbound"]]["at"]
    if start != ports[defaults["outbound"]]["at"]:
        warnings.append("默认入口与出口位置不同：现有求解器只使用一个起点，出库也会从默认入口出发")
    if any(direction != "both" for _, _, direction in edges):
        warnings.append("包含单向通道：现有求解器仍按双向通行计算")
    if any(s["height"] != LEVEL_HEIGHT for s in slots.values()):
        warnings.append(f"层高不是{LEVEL_HEIGHT}米：现有求解器仍按{LEVEL_HEIGHT}米计算垂直距离")

    def node(point):
        return "STAGING" if point == start else f"{point[0]}:{point[1]}"  # STAGING 为求解器固定起点
    nodes = {node(p): p for a, b, _ in edges for p in (a, b)}
    layout = dict(
        schema_version=1, warehouse_id=warehouse, layout_revision="1", warehouse_type="rack", unit="m",
        nodes=[dict(id=k, x=x, y=y) for k, (x, y) in nodes.items()],
        aisles=[{"id": f"L{i}", "from": node(a), "to": node(b), "direction": d} for i, (a, b, d) in enumerate(edges, 1)],
        ports=[dict(id=k + suffix, type=kind, node=node(p["at"])) for k, p in ports.items()
               for kind, name, suffix in (("inbound", "入库", "-IN"), ("outbound", "出库", "-OUT")) if p["type"] in (name, "共用")],
        default_ports=dict(inbound=defaults["inbound"] + "-IN", outbound=defaults["outbound"] + "-OUT"),
        slots=[dict(slot_id=k, location_code=s["code"], rack=f"C{s['rack']}", column=s["column"], level=s["level"],
                    node=node((aisles[s["segment"]["aisle"]]["x"], _column_y(s["segment"], s["column"])))) for k, s in slots.items()],
        visualization=_visualization(aisles, racks, crosses, slots, start))
    return layout, warnings


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    try:
        document, notes = build_layout(sys.argv[1], sys.argv[2])
    except ValueError as error:
        sys.exit(f"生成失败：{error}")
    Path(sys.argv[3]).write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成 {sys.argv[3]}：{len(document['slots'])}个货位，{len(document['nodes'])}个节点，{len(document['aisles'])}段通道")
    for note in notes:
        print("提示：" + note)
