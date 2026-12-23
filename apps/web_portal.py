# 文件说明：FastAPI Web 入口，负责路由注册和服务启动。
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.web_pages import render_home, render_preview
from core.paths import resource_path
from core.settings_scope import use_scope
from core.warehouse_layout import read_layout
from apps.settings_scope import get_warehouse
from apps.settings_api import router as settings_router
from apps.business_settings_api import router as business_settings_router
from apps.turnover_api import router as turnover_router
from apps.warehouse_service import router as warehouse_router
from apps.warehouse_config_api import router as warehouse_config_router
from apps.owner_catalog_api import router as owner_catalog_router
from apps.relocation_api import router as relocation_router
from apps.layout_api import router as layout_router
from solvers.warehouse_inbound_runtime import start_runtime, shutdown_runtime
from solvers.warehouse_inbound_ortools_runtime import start_runtime as start_ortools, shutdown_runtime as shutdown_ortools


URL_PREFIX = "/whshelve"

def layout_import_enabled() -> bool:
    """导入权限确认前默认关闭：不注册导入接口，设置页也不显示“布局导入”。"""
    return os.getenv("WAREHOUSE_LAYOUT_IMPORT") == "1"


app = FastAPI(
    title="Warehouse Optimization Portal",
    docs_url=f"{URL_PREFIX}/docs",
    redoc_url=f"{URL_PREFIX}/redoc",
    openapi_url=f"{URL_PREFIX}/openapi.json",
    swagger_ui_oauth2_redirect_url=f"{URL_PREFIX}/docs/oauth2-redirect",
)
pages_router = APIRouter(prefix=URL_PREFIX)
app.include_router(settings_router, prefix=URL_PREFIX)
app.include_router(business_settings_router, prefix=URL_PREFIX)
app.include_router(turnover_router, prefix=URL_PREFIX)
app.include_router(warehouse_router, prefix=URL_PREFIX)
app.include_router(warehouse_config_router, prefix=URL_PREFIX)
app.include_router(owner_catalog_router, prefix=URL_PREFIX)
app.include_router(relocation_router, prefix=URL_PREFIX)
if layout_import_enabled():
    app.include_router(layout_router, prefix=URL_PREFIX)
app.mount(f"{URL_PREFIX}/static", StaticFiles(directory=str(resource_path("apps/static"))), name="static")


@app.on_event("startup")
def _start_runtimes() -> None:
    start_runtime()
    start_ortools()


@app.on_event("shutdown")
def _close_copt_inbound() -> None:
    try:
        shutdown_runtime()
    finally:
        shutdown_ortools()


@pages_router.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    return render_home()


@pages_router.get("/warehouse-preview", response_class=HTMLResponse)
def warehouse_preview(scope: dict = Depends(get_warehouse)) -> HTMLResponse:
    from core.location_catalog import read_catalog
    with use_scope(scope):
        return render_preview(read_layout(), [r for r in read_catalog()["rows"] if r["warehouse_code"] == scope["warehouse_code"]])


@pages_router.get("/settings", response_class=HTMLResponse)
def settings_page() -> HTMLResponse:
    page = resource_path("apps/static/settings.html").read_text(encoding="utf-8")
    if layout_import_enabled():
        page = page.replace('data-section="layout" aria-pressed="false" hidden', 'data-section="layout" aria-pressed="false"')
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


@pages_router.get("/locations", response_class=HTMLResponse)
def locations_page() -> FileResponse:
    return FileResponse(resource_path("apps/static/locations.html"))


@pages_router.get("/owners", response_class=HTMLResponse)
def owners_page() -> FileResponse:
    return FileResponse(resource_path("apps/static/owners.html"))


@pages_router.get("/sku-turnover", response_class=HTMLResponse)
def turnover_page() -> FileResponse:
    return FileResponse(resource_path("apps/static/sku-turnover.html"))


@pages_router.get("/modules/{module_key}", response_class=HTMLResponse)
def module_page(module_key: str) -> HTMLResponse:
    if module_key == "relocation":
        return FileResponse(resource_path("apps/static/relocation.html"), headers={"Cache-Control": "no-cache"})
    if module_key == "slotting":
        return FileResponse(resource_path("apps/static/slotting.html"), headers={"Cache-Control": "no-cache"})
    if module_key == "picking-path":
        return FileResponse(resource_path("apps/static/picking-path.html"), headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="Unknown module")


@pages_router.get("/templates/{name}")
def download_template(name: str) -> FileResponse:
    filenames = {
        "inventory": "库存_template.xlsx",
        "inbound": "入库订单_template.xlsx",
        "outbound": "出库订单_template.xlsx",
    }
    if name not in filenames:
        raise HTTPException(status_code=404, detail="模板不存在")
    path = resource_path(f"data/template/{filenames[name]}")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="模板文件不存在")
    return FileResponse(path, filename=filenames[name])


app.include_router(pages_router)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Unified web portal for warehouse optimization.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    uvicorn.run("apps.web_portal:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
