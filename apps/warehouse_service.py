"""统一仓储入口：HTTP接收、数据获取、任务分发和结果保存。"""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from io import BytesIO
import json
import math
import re
import time
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.encoders import jsonable_encoder
from apps.uploads import read_upload
from fastapi.responses import HTMLResponse, Response
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from starlette.concurrency import run_in_threadpool

from apps.warehouse_data import load_input, load_specs, number, prepare, save_specs
from core.algorithm_settings import read_settings
from core.paths import resource_path, runtime_path
from core.warehouse_config import list_warehouses
from core.warehouse_layout import WarehouseLayout, read_layout
from core.location_catalog import read_catalog, save_catalog, validate_projects, project_scope, location_code
from core.settings_scope import resolve_scope, use_scope, current_scope
from apps.settings_scope import get_scope, get_warehouse, validate_in_scope
from core import location_borrowing
from modules.slotting import planning_service as inbound_service
from modules.picking_path import planning_service as outbound_service
from modules.picking_path.presentation import summarize_picks

router = APIRouter(tags=["warehouse-planning"])
UPLOAD_TTL_SECONDS = 24 * 3600


@router.get("/api/warehouse/locations")
def locations(scope: dict = Depends(get_warehouse)):
    with use_scope(scope):
        return read_catalog()


@router.get("/api/warehouse/locations/borrowing")
def get_location_borrowing(scope: dict = Depends(get_scope)):
    try:
        with use_scope(scope):
            project, locations = location_borrowing.other_locations(scope)
            return dict(**location_borrowing.read_settings().model_dump(), project_name=project, locations=locations)
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error


@router.put("/api/warehouse/locations/borrowing")
@router.post("/api/warehouse/locations/borrowing")
def put_location_borrowing(values: dict, scope: dict = Depends(get_scope)):
    values = validate_in_scope(location_borrowing.BorrowingSettings, values, scope)
    try:
        with use_scope(scope):
            return location_borrowing.save_settings(values, scope).model_dump()
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/warehouse/locations")
async def upload_locations(file: UploadFile = File(...), scope: dict = Depends(get_warehouse)):
    try:
        content = await read_upload(file)
        with use_scope(scope):
            return await run_in_threadpool(save_catalog, content)
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def get_inventory_snapshot(request: dict) -> list[dict]:
    """平台库存GET调用边界；联调时在此完成请求和响应标准化。"""
    raise NotImplementedError("远程库存GET尚未联调，请使用文件快照模式")


def get_sku_master_data(sku_ids: list[str], request: dict) -> list[dict]:
    """平台SKU GET调用边界；request保留仓库、货主等调用上下文。"""
    raise NotImplementedError("远程SKU GET尚未联调，请使用文件规格数据")


def _keep_upload(data):
    """暂存解析结果，页面离开后按编号取回；超过保留时长的暂存顺便删除。"""
    folder = runtime_path("results/uploads")
    folder.mkdir(parents=True, exist_ok=True)
    expired = time.time() - UPLOAD_TTL_SECONDS
    for path in folder.glob("*.json"):
        try:
            if path.stat().st_mtime < expired:
                path.unlink()
        except OSError:
            pass  # 并发请求可能已删除
    data = {**jsonable_encoder(data), "upload_id": uuid4().hex}
    (folder / f"{data['upload_id']}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


@router.get("/api/warehouse/uploads/{upload_id}")
def read_kept_upload(upload_id: str):
    path = runtime_path(f"results/uploads/{upload_id}.json")
    fresh = re.fullmatch(r"[a-f0-9]{32}", upload_id) and path.exists() and path.stat().st_mtime >= time.time() - UPLOAD_TTL_SECONDS
    if not fresh:
        raise HTTPException(status_code=404, detail="暂存数据已过期，请重新上传")
    return json.loads(path.read_text(encoding="utf-8"))


async def _load_input(module, kind, scope, content=None, filename=""):
    operation = {"slotting": "入库", "picking-path": "出库"}.get(module)
    if operation is None:
        raise HTTPException(status_code=404, detail="未知任务")
    try:
        with use_scope(scope):
            data = await run_in_threadpool(load_input, kind, content, filename, operation=operation)
        # 货位按上传时的仓库布局换算，页面据此判断切换仓库后数据是否仍可使用。
        return await run_in_threadpool(_keep_upload, {**data, "warehouse": scope})
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/api/{module}/inputs/{kind}/sample")
async def sample_input(module: str, kind: str, scope: dict = Depends(get_warehouse)):
    return await _load_input(module, kind, scope)


@router.post("/api/{module}/inputs/{kind}")
async def upload_input(module: str, kind: str, file: UploadFile = File(...), scope: dict = Depends(get_warehouse)):
    return await _load_input(module, kind, scope, await read_upload(file), file.filename or "")


def _specs_info(document):
    return {key: document.get(key) for key in ("filename", "count", "saved_at")}


@router.get("/api/warehouse/specs")
def current_specs(scope: dict = Depends(get_warehouse)):
    try:
        with use_scope(scope):
            return _specs_info(load_specs())
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/api/warehouse/specs")
async def upload_specs(file: UploadFile = File(...), scope: dict = Depends(get_warehouse)):
    try:
        content = await read_upload(file)
        with use_scope(scope):
            return _specs_info(await run_in_threadpool(save_specs, content, file.filename or ""))
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/api/slotting/plan")
async def plan_inbound(payload: dict):
    return await _plan("slotting", payload)


@router.post("/api/picking-path/plan")
async def plan_outbound(payload: dict):
    return await _plan("picking_path", payload)


async def _plan(operation, payload):
    source = payload.get("source", "file_snapshot")
    if source not in {"file_snapshot", "platform"}:
        raise HTTPException(status_code=422, detail="未知数据来源")
    if not isinstance(payload.get("orders"), list) or (source == "file_snapshot" and not isinstance(payload.get("inventory"), list)):
        raise HTTPException(status_code=422, detail="请加载本次库存快照和订单")
    if any(not isinstance(row, dict) for row in payload["orders"]) or (source == "file_snapshot" and any(not isinstance(row, dict) for row in payload["inventory"])):
        raise HTTPException(status_code=422, detail="库存和订单明细格式无效")
    if payload.get("specs") is not None and (not isinstance(payload["specs"], list) or any(not isinstance(row, dict) for row in payload["specs"])):
        raise HTTPException(status_code=422, detail="SKU规格格式无效")
    if not payload.get("settings_scope"):
        raise HTTPException(status_code=422, detail="请求须通过settings_scope指定组织、仓库和项目")
    try:
        return await run_in_threadpool(plan, operation, payload)
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/api/warehouse/runs/{run_id}")
def read_run(run_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    path = runtime_path(f"results/warehouse/{run_id}/result.json")
    if not path.exists():
        raise HTTPException(status_code=404, detail="任务不存在")
    result = json.loads(path.read_text(encoding="utf-8"))
    # 货位编号取自规划时保存的布局，不受之后更换布局影响。
    codes = {s["slot_id"]: s.get("location_code") for s in (result.get("layout") or {}).get("slots", [])}
    for field in ("assignments", "picks", "remaining_inventory", "packing_estimates"):
        for row in result.get(field) or []:
            if row.get("slot_id") and not row.get("location_code"):
                row["location_code"] = codes.get(row["slot_id"]) or location_code(row["slot_id"])
    if result.get("operation") == "picking_path":
        result["pick_summary"] = summarize_picks(result.get("picks", []), within_trip=result.get("storeBatchFlag", 0) == 0)
    return result


@router.get("/warehouse-results/{run_id}")
def result_page(run_id: str):
    read_run(run_id)
    page = resource_path("apps/static/warehouse-result.html").read_text(encoding="utf-8")
    page = page.replace('id="download" download',
                        f'id="download" href="/whshelve/api/warehouse/runs/{run_id}/excel" download="{run_id}.xlsx"')
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


@router.get("/api/warehouse/runs/{run_id}/excel")
def download_result_excel(run_id: str):
    result = read_run(run_id)
    fields = [("order_no", "关联单号"), ("owner_code", "货主"), ("sku_id", "SKU"),
              ("name", "名称"), ("location_code", "货位"), ("level", "层"), ("timestamp", "入库时间"),
              ("base_quantity", "主单位数量"), ("base_unit", "主单位"), ("boxes", "箱数"),
              ("tail", "尾板"), ("mixed", "混托"), ("appended", "追加"),
              ("grade", "周转等级"), ("trip", "送出口趟次"), ("project_name", "项目")]
    if result["operation"] == "picking_path":
        fields = [(key, label) for key, label in fields if key != "grade"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "入库分配明细" if result["operation"] == "slotting" else "出库拣货明细"
    sheet.append([label for _, label in fields])
    def sort_key(row):
        return tuple(tuple((1, int(part)) if part.isdigit() else (0, part)
                           for part in re.split(r"(\d+)", str(row.get(key) or "")))
                     for key in ("order_no", "sku_id", "slot_id"))
    details = result.get("assignments", []) if result["operation"] == "slotting" else result.get("pick_summary", [])
    details = sorted(details, key=sort_key) if result["operation"] == "slotting" else details
    for row_index, row in enumerate(details, 2):
        for column, (key, _) in enumerate(fields, 1):
            value = row.get(key)
            if key == "location_code" and not value:
                value = location_code(row.get("slot_id"))
            value = ("是" if value else "否") if isinstance(value, bool) else "—" if value is None else value
            if key in {"base_quantity", "boxes"} and value != "—":
                value = float(value)
            cell = sheet.cell(row_index, column, value)
            if isinstance(value, str):
                cell.data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, (_, label) in enumerate(fields, 1):
        sheet.cell(1, column).font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(column)].width = 24 if label in {"名称", "入库时间", "关联单号"} else 16
    if result.get("shortages"):
        shortages = workbook.create_sheet("缺货明细")
        columns = [("project_name", "项目"), ("order_no", "关联单号"), ("owner_code", "货主"), ("sku_code", "SKU"),
                   ("sku_name", "名称"), ("requested_quantity", "需求主单位数量"),
                   ("fulfilled_quantity", "已满足主单位数量"), ("shortage_quantity", "缺货主单位数量"), ("unit", "主单位")]
        shortages.append([label for _, label in columns])
        for row_index, row in enumerate(result["shortages"], 2):
            for column, (key, _) in enumerate(columns, 1):
                value = row.get(key, "")
                if key.endswith("_quantity") and value != "":
                    value = float(value)
                cell = shortages.cell(row_index, column, value)
                if isinstance(value, str):
                    cell.data_type = "s"
        shortages.freeze_panes = "A2"
        shortages.auto_filter.ref = shortages.dimensions
        for column, (_, label) in enumerate(columns, 1):
            shortages.cell(1, column).font = Font(bold=True)
            shortages.column_dimensions[get_column_letter(column)].width = 48 if label == "名称" else 24
    if result.get("packing_estimates"):
        packing = workbook.create_sheet("混托预计摆放")
        packing.append(["货位", "堆码层（自下而上）", "左右位置（面向通道）", "SKU", "预计箱数", "需同托整理", "说明"])
        for plan in result["packing_estimates"]:
            for position in plan["positions"]:
                values = [plan.get("location_code") or location_code(plan["slot_id"]), position["layer"], position["side"], position["sku_id"],
                          float(position["boxes"]), "是" if plan["requires_rearrangement"] else "否",
                          "保守预估；标识朝向通道，允许同托整理、不换货位"]
                packing.append(values)
                for cell in packing[packing.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
        packing.freeze_panes = "A2"
        packing.auto_filter.ref = packing.dimensions
        for column in range(1, 8):
            packing.cell(1, column).font = Font(bold=True)
            packing.column_dimensions[get_column_letter(column)].width = 58 if column == 7 else 26
    output = BytesIO()
    workbook.save(output)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{run_id}.xlsx"'})


def _json_value(value):
    # Decimal保留为十进制字符串，避免把1瓶回写为1.002瓶；Fraction同样写成十进制。
    if isinstance(value, Fraction):
        value = Decimal(value.numerator) / Decimal(value.denominator)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    raise TypeError(f"结果序列化失败：{type(value).__name__}")


def warehouse_snapshot():
    """随结果保存的仓库和布局版本。"""
    scope = current_scope()
    row = next((r for r in list_warehouses() if (str(r["orgCode"]), str(r["warehouseCode"])) == (scope["org_code"], scope["warehouse_code"])), None)
    if row is None:
        raise ValueError(f"仓库{scope['warehouse_code']}尚未导入布局和货位信息")
    return dict(org_code=scope["org_code"], org_name=row["orgName"], warehouse_code=scope["warehouse_code"],
                warehouse_name=row["warehouseName"], layout_revision=read_layout().get("layout_revision"))


def plan(operation, payload, *, output_root=None, settings=None):
    if payload.get("settings_scope") and (not isinstance(payload["settings_scope"], dict)
            or set(payload["settings_scope"]) != {"org_code", "warehouse_code", "project_code"}):
        raise ValueError("配置组合格式无效，请指定组织、仓库和项目")
    scope = resolve_scope(**payload["settings_scope"]) if payload.get("settings_scope") else resolve_scope()
    orders = payload.get("orders", [])
    if any(not str(r.get("project_name", "")).strip() for r in orders):
        raise ValueError("订单缺少项目名称")
    projects = {r["project_name"] for r in orders}
    if len(projects) != 1:
        raise ValueError("每次规划须指定唯一项目，请选择项目后分别规划")
    project = next(iter(projects))
    if scope["project_code"] not in {"ALL", project_scope(project)}:
        raise ValueError("订单项目与所选项目不一致")
    scope = {**scope, "project_code": project_scope(project)}
    with use_scope(scope):
        return _scoped_plan(operation, payload, output_root=output_root, settings=settings)


def _scoped_plan(operation, payload, *, output_root=None, settings=None):
    if operation not in {"slotting", "picking_path"}:
        raise ValueError("未知任务")
    settings = settings or read_settings()
    config = settings[operation]
    if operation == "slotting" and config["backend"] == "copt":
        from solvers.warehouse_inbound_runtime import optimized_config
        config = optimized_config(config)
    run_id = uuid4().hex
    folder = (output_root or runtime_path("results/warehouse")) / run_id
    folder.mkdir(parents=True)
    request = deepcopy(payload)
    request["layer_weight"] = payload.get("layer_weight", config.get("layer_weight", 1))
    request.update(operation=operation, settings=settings, settings_scope=current_scope(), effective_solver_config=config)
    (folder / "input.json").write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
    result = dict(run_id=run_id, operation=operation, status="failed", backend=config["backend"],
                  settings_scope=current_scope(), warehouse=warehouse_snapshot(),
                  settings=settings, source=payload.get("source", "file_snapshot"), started_at=datetime.now(timezone.utc).isoformat(),
                  effective_solver_config=config,
                  shortages=[], unassigned=[], warnings=[], layer_weight=request["layer_weight"])
    try:
        if config["backend"] not in {"heuristic", "copt", "ortools"}:
            raise ValueError("立体库规划支持启发式、COPT和OR-Tools，请在算法设置中选择后重试")
        source = payload.get("source", "file_snapshot")
        if source == "platform":
            # 正式请求不接受调用方的旧快照；每次都从统一入口获取新数据。
            payload = deepcopy(payload)
            payload["inventory"] = get_inventory_snapshot(payload)
            sku_ids = sorted({row["sku_id"] for row in payload["inventory"] + payload["orders"]})
            payload["specs"] = get_sku_master_data(sku_ids, payload)
            request.update(payload)
            (folder / "input.json").write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
        elif source != "file_snapshot":
            raise ValueError("未知数据来源")
        weight = float(number(request["layer_weight"], "层间距离权重"))
        if not math.isfinite(weight):
            raise ValueError("层间距离权重数值过大")
        layout = WarehouseLayout(weight)
        validate_projects(payload.get("inventory", []), payload.get("orders", []), layout)
        project = payload["orders"][0]["project_name"]
        # 同一任务只求解一个项目，其他项目库存保留在快照和结果中。
        other_inventory = [r for r in payload.get("inventory", []) if r["project_name"] != project]
        project_inventory = [r for r in payload.get("inventory", []) if r["project_name"] == project]
        own_slots = {s for s, info in layout.slots.items() if info.get("project_name") == project}
        inventory_slots = {r.get("slot_id") for r in project_inventory}
        candidates = set(own_slots)
        if operation == "slotting":
            borrowing = location_borrowing.read_settings()
            layout.borrowed_slots = {s for s, info in layout.slots.items() if info.get("project_name")
                                     and info["project_name"] != project and borrowing.enabled
                                     and any(r.contains(info) for r in borrowing.ranges)}
            candidates |= layout.borrowed_slots
            # 其他项目的库存只作为占用屏障，不能作为追加或混托目标。
            occupied_elsewhere = {r.get("slot_id") for r in other_inventory
                                  if number(r.get("base_quantity"), "主单位数量") > 0
                                  and r.get("warehouse_code") == payload["orders"][0]["warehouse_code"]}
            candidates -= occupied_elsewhere
            layout.inbound_allowed = candidates
            layout.primary_slots = own_slots & candidates
            layout.borrowed_slots &= candidates
            result["location_borrowing"] = borrowing.model_dump()
            request["location_borrowing"] = borrowing.model_dump()
            (folder / "input.json").write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
        layout.slots = {s: info for s, info in layout.slots.items() if s in candidates or s in inventory_slots}
        specs = payload.get("specs")
        if specs is None:
            # 仓库规格以后会被替换，随输入保存本次实际使用的规格。
            specs = request["specs"] = load_specs()["rows"]
            (folder / "input.json").write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
        inventory_warnings = []
        inventory, orders, capacities = prepare(project_inventory, payload.get("orders", []), specs, layout, operation,
                                               warnings=inventory_warnings)
        if payload.get("settings_scope") and any(r["warehouse_code"] != current_scope()["warehouse_code"] for r in inventory + orders):
            raise ValueError("库存和订单仓库必须与所选配置仓库一致")
        task_service = inbound_service if operation == "slotting" else outbound_service
        result.update(task_service.plan(inventory, orders, capacities, layout, payload, config))
        if operation == "slotting" and result.get("unassigned"):
            reasons = "；".join(dict.fromkeys(r["reason"].replace("库位不足，需要移库", "可用货位不足或存放限制未满足")
                                            for r in result["unassigned"]))
            details = (f"现有占用、容量、混托摆放预估及业务规则限制下，无法满足全部入库需求，本次入库失败。{reasons}。"
                       + ("请在设置页面的货位信息管理中调整货位借用范围后重新规划；扩大范围不保证能够解决。" if borrowing.enabled else
                          "请在设置页面的货位信息管理中配置可用货位，或开启并指定货位借用范围后重新规划。"))
            message = "入库失败：货位不足或存放条件不满足，请调整货位或借用范围后重试。"
            result.update(status="failed", message=message, assignments=[], legs=[], total_distance=0,
                          remaining_inventory=deepcopy(inventory), packing_estimates=[],
                          unassigned=[{**row, "reason": details} for row in orders])
            result["warnings"] = [w for w in result["warnings"] if "为左右半层摆放的保守预估" not in w]
        result.setdefault("warnings", []).extend(inventory_warnings)
        result["project_name"] = project
        result.setdefault("remaining_inventory", []).extend(other_inventory)
        for field in ("assignments", "picks", "shortages", "unassigned", "legs", "trips"):
            for row in result.get(field, []):
                row.setdefault("project_name", project)
                if row.get("slot_id"):
                    row["location_code"] = location_code(row["slot_id"])
        if config["backend"] == "heuristic":
            result["warnings"].append("启发式为单线程；threads及mip_gap不生效，结果不保证全局最优。")
        result["layout"] = dict(slots=list(layout.slots.values()), nodes=layout.nodes,
                                edges=[dict(start=a, end=b, distance=d) for a, targets in layout.graph.items() for b, d in targets.items() if a < b])
    except (ValueError, RuntimeError, TimeoutError, OSError, BadZipFile, NotImplementedError) as error:
        result.update(status="failed", message=str(error))
        for field in ("timings", "solution_read", "objective_strategy", "copt_runtime"):
            if hasattr(error, field):
                result[field] = getattr(error, field)
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    if operation == "picking_path":
        result["pick_summary"] = summarize_picks(result.get("picks", []), within_trip=result.get("storeBatchFlag", 0) == 0)
    try:
        text = json.dumps(result, ensure_ascii=False, indent=2, default=_json_value)
    except TypeError as error:
        # 结果含未知对象时整次判失败，但仍保存可追溯的失败结果，不返回500。
        keys = ("run_id", "operation", "backend", "settings_scope", "warehouse", "settings", "source", "started_at",
                "effective_solver_config", "layer_weight", "finished_at")
        result = {**{k: result[k] for k in keys if k in result}, "status": "failed", "message": str(error),
                  "shortages": [], "unassigned": [], "warnings": []}
        text = json.dumps(result, ensure_ascii=False, indent=2, default=_json_value)
    (folder / "result.json").write_text(text, encoding="utf-8")
    return json.loads(text)
