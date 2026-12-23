"""仓库布局导入：校验、预览、启用与恢复。每个仓库的布局、货位主数据和备份分开保存。"""
from datetime import datetime
from io import BytesIO
import json
import re
import shutil
import threading
import time
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from apps.settings_scope import get_warehouse
from apps.uploads import read_upload
from apps.web_pages import render_preview
from core.layout_builder import build_layout
from core.location_catalog import parse_catalog, project_scope, read_catalog
from core.paths import resource_path, runtime_path
from core.settings_scope import packaged_path, scope_relative, use_scope, warehouse_relative
from core.warehouse_config import list_warehouses
from core.warehouse_layout import ACTIVE_LAYOUT, WarehouseLayout, read_layout, slot_bounds

router = APIRouter(tags=["warehouse-layout"])
FILES = (ACTIVE_LAYOUT, "location_catalog.json")
TEMPLATES = {"layout_template": "仓库布局信息表模板.xlsx", "layout_example": "仓库布局信息表示例.xlsx", "shelf_example": "货架表示例.xlsx"}
DRAFT_TTL_SECONDS = 24 * 3600
_lock = threading.Lock()


def _write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _draft(draft_id):
    path = runtime_path(f"results/layout_drafts/{draft_id}.json")
    if not re.fullmatch(r"[a-f0-9]{32}", draft_id) or not path.exists():
        raise HTTPException(404, "导入记录不存在或已过期，请重新上传")
    return _read(path)


def _exists(scope):
    return any((str(r["orgCode"]), str(r["warehouseCode"])) == (scope["org_code"], scope["warehouse_code"]) for r in list_warehouses())


def _conflicts(layout, catalog, warehouse):
    """已保存的货架范围若超出新布局，设置将无法读取，须先调整。"""
    slots = WarehouseLayout(data=layout).slots.values()
    bounds = slot_bounds({s["slot_id"]: s for s in slots})
    names = {project_scope(r["project_name"]): r["project_name"] for r in catalog["rows"]} | {"ALL": "全部"}
    result = []
    for project, name in names.items():
        scope = dict(warehouse, project_code=project)
        for relative, field, label in (("config/business_config.json", "rules", "货架规则"),
                                       ("config/location_borrowing.json", "ranges", "跨项目借用范围")):
            path = runtime_path(scope_relative(relative, scope))
            for item in _read(path)[field] if path.exists() else []:
                inside = all(low <= item[k + "_start"] <= item[k + "_end"] <= high for k, (low, high) in bounds.items())
                if not inside or not any(all(item[k + "_start"] <= v <= item[k + "_end"] for k, v in (
                        ("rack", int(s["rack"][1:])), ("column", s["column"]), ("level", s["level"]))) for s in slots):
                    text = "，".join(f"{item[k + '_start']}—{item[k + '_end']}{unit}" for k, unit in (("rack", "排"), ("column", "列"), ("level", "层")))
                    result.append(f"{name}的{label}（{text}）超出新布局")
    return result


def _import(shelf, aisles, org_code, org_name):
    layout, warnings = build_layout(BytesIO(shelf), BytesIO(aisles))
    catalog = parse_catalog(shelf, {s["location_code"]: s["slot_id"] for s in layout["slots"]})
    layout["layout_revision"] = datetime.now().strftime("%Y%m%d-%H%M%S")
    scope = dict(org_code=org_code, warehouse_code=layout["warehouse_id"])
    folder = runtime_path("results/layout_drafts")
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.glob("*.json"):
        if path.stat().st_mtime < time.time() - DRAFT_TTL_SECONDS:
            path.unlink(missing_ok=True)
    draft_id = uuid4().hex
    _write(folder / f"{draft_id}.json", dict(scope=scope, org_name=org_name, layout=layout, catalog=catalog))
    codes = {r["location_code"] for r in catalog["rows"]}
    exists = _exists(scope)
    with use_scope(scope):
        current = {r["location_code"] for r in read_catalog()["rows"]} if exists else set()
    projects = {}
    for row in catalog["rows"]:
        projects[row["project_name"]] = projects.get(row["project_name"], 0) + 1
    return dict(draft_id=draft_id, **scope, is_new=not exists, slot_count=len(codes), projects=projects,
                racks=sorted({s["rack"] for s in layout["slots"]}, key=lambda r: int(r[1:])),
                added=len(codes - current), removed=len(current - codes),
                warnings=warnings, conflicts=_conflicts(layout, catalog, scope))


@router.post("/api/warehouse/layout/drafts")
async def import_layout(shelf: UploadFile = File(...), aisles: UploadFile = File(...), org_code: str = Form(""), org_name: str = Form("")):
    org_code, org_name = org_code.strip(), org_name.strip()
    if not org_code or not org_name:
        raise HTTPException(422, "请填写组织编码和组织名称")
    try:
        return await run_in_threadpool(_import, await read_upload(shelf), await read_upload(aisles), org_code, org_name)
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error


@router.get("/api/warehouse/layout/templates/{name}")
def template(name: str):
    if name not in TEMPLATES:
        raise HTTPException(404, "模板不存在")
    return FileResponse(resource_path(f"data/template/{name}.xlsx"), filename=TEMPLATES[name])


@router.get("/warehouse-layout/drafts/{draft_id}/preview", response_class=HTMLResponse)
def draft_preview(draft_id: str):
    draft = _draft(draft_id)
    return render_preview(draft["layout"], draft["catalog"]["rows"])


@router.get("/api/warehouse/layout/drafts/{draft_id}/route/{slot_id}")
def draft_route(draft_id: str, slot_id: str):
    layout = WarehouseLayout(data=_draft(draft_id)["layout"])
    if slot_id not in layout.slots:
        raise HTTPException(404, "货位不存在")
    leg = layout.leg("STAGING", slot_id)
    return dict(path=leg["path"], distance=leg["horizontal_distance"])


def _target(name):
    return runtime_path(warehouse_relative(name))


def _backup():
    # 同一秒内多次操作也不能覆盖已有备份。
    backup_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = _target("layout_backups") / backup_id
    folder.mkdir(parents=True)
    for name in FILES:
        if _target(name).exists():
            shutil.copy2(_target(name), folder)
    layout = read_layout()
    _write(folder / "info.json", dict(id=backup_id, created_at=datetime.now().isoformat(timespec="seconds"),
                                      layout_revision=layout["layout_revision"], slot_count=len(layout["slots"])))
    return folder


def _restore(folder):
    """folder 为空表示启用前没有该仓库，删除已写入的文件。"""
    for name in FILES:
        if folder and (folder / name).exists():
            _write(_target(name), _read(folder / name))
        else:
            _target(name).unlink(missing_ok=True)


@router.post("/api/warehouse/layout/drafts/{draft_id}/activate")
def activate(draft_id: str):
    draft = _draft(draft_id)
    scope = draft["scope"]
    with _lock, use_scope(scope):
        conflicts = _conflicts(draft["layout"], draft["catalog"], scope)
        if conflicts:
            raise HTTPException(409, "请先在设置页调整或删除以下设置：" + "；".join(conflicts))
        backup = _backup() if _exists(scope) else None
        try:
            for name in FILES:
                _write(_target(name), draft["layout" if name == ACTIVE_LAYOUT else "catalog"])
            if not backup:  # 最后写入仓库信息，写完才会出现在仓库列表中。
                _write(_target("warehouse.json"), dict(orgCode=scope["org_code"], orgName=draft["org_name"], warehouseId=None,
                                                       warehouseCode=scope["warehouse_code"], warehouseName=scope["warehouse_code"]))
        except OSError as error:
            _restore(backup)
            raise HTTPException(500, f"启用失败，{'已恢复原布局' if backup else '未新增仓库'}：{error}") from error
    return dict(scope, backup_id=backup and backup.name, slot_count=len(draft["layout"]["slots"]))


@router.get("/api/warehouse/layout/backups")
def backups(scope: dict = Depends(get_warehouse)):
    with use_scope(scope):
        layout = read_layout()
        return dict(current=dict(revision=layout["layout_revision"], slot_count=len(layout["slots"])),
                    backups=[_read(p) for p in sorted(_target("layout_backups").glob("*/info.json"), reverse=True)])


@router.post("/api/warehouse/layout/backups/{backup_id}/restore")
def restore(backup_id: str, scope: dict = Depends(get_warehouse)):
    with _lock, use_scope(scope):
        folder = _target("layout_backups") / backup_id
        if not re.fullmatch(r"\d{8}-\d{6}-\d{6}", backup_id) or not (folder / "info.json").exists():
            raise HTTPException(404, "备份不存在")
        layout = _read(folder / ACTIVE_LAYOUT if (folder / ACTIVE_LAYOUT).exists() else packaged_path("data/warehouse_layout.json"))
        catalog = _read(folder / FILES[1]) if (folder / FILES[1]).exists() else read_catalog()
        conflicts = _conflicts(layout, catalog, scope)
        if conflicts:
            raise HTTPException(409, "请先在设置页调整或删除以下设置：" + "；".join(conflicts))
        current = _backup()  # 恢复前也留一份，便于反悔。
        try:
            _restore(folder)
        except OSError as error:
            _restore(current)
            raise HTTPException(500, f"恢复失败，布局未改变：{error}") from error
    return dict(slot_count=len(layout["slots"]))
