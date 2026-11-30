# 文件说明：FastAPI Web 入口，负责路由注册和服务启动。
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.web_jobs import reconcile_stale_jobs_on_startup
from apps.web_pages import render_home, render_job_page, render_module_page, render_result_page
from apps.web_api import router as web_router
from core.paths import default_input_path, resource_path
from apps.settings_api import router as settings_router
from apps.business_settings_api import router as business_settings_router
from apps.turnover_api import router as turnover_router
from apps.warehouse_service import router as warehouse_router
from apps.warehouse_config_api import router as warehouse_config_router
from apps.owner_catalog_api import router as owner_catalog_router
from solvers.warehouse_inbound_runtime import start_runtime, shutdown_runtime
from solvers.warehouse_inbound_ortools_runtime import start_runtime as start_ortools, shutdown_runtime as shutdown_ortools


URL_PREFIX = "/whshelve"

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
app.include_router(web_router, prefix=URL_PREFIX)
app.include_router(warehouse_router, prefix=URL_PREFIX)
app.include_router(warehouse_config_router, prefix=URL_PREFIX)
app.include_router(owner_catalog_router, prefix=URL_PREFIX)
app.mount(f"{URL_PREFIX}/static", StaticFiles(directory=str(resource_path("apps/static"))), name="static")


@app.on_event("startup")
def _cleanup_stale_jobs() -> None:
    start_runtime()
    start_ortools()
    reconciled = reconcile_stale_jobs_on_startup()
    if reconciled > 0:
        print(f"[startup] Marked {reconciled} interrupted job(s) as failed on restart.")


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
def warehouse_preview() -> HTMLResponse:
    layout = json.loads(default_input_path("data/warehouse_layout.json").read_text(encoding="utf-8"))
    from core.location_catalog import read_catalog
    locations = {r["slot_id"]: r for r in read_catalog()["rows"] if r["warehouse_code"] == "WH01"}
    for slot in layout["slots"]:
        slot.update(locations.get(slot["slot_id"], {}))
    # JSON 作为数据内嵌，确保 iframe 的 load 事件发生前布局已初始化。
    payload = json.dumps(layout, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    page = resource_path("apps/static/warehouse-preview.html").read_text(encoding="utf-8")
    page = page.replace("<!-- warehouse-layout -->", '<script id="warehouse-layout" type="application/json">' + payload + '</script>')
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


@pages_router.get("/settings", response_class=HTMLResponse)
def settings_page() -> FileResponse:
    return FileResponse(resource_path("apps/static/settings.html"))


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
    if module_key == "slotting":
        return FileResponse(resource_path("apps/static/slotting.html"), headers={"Cache-Control": "no-cache"})
    if module_key == "picking-path":
        return FileResponse(resource_path("apps/static/picking-path.html"), headers={"Cache-Control": "no-cache"})
    return render_module_page(module_key)


@pages_router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(job_id: str) -> HTMLResponse:
    return render_job_page(job_id)


@pages_router.get("/results/{job_id}", response_class=HTMLResponse)
def result_page(job_id: str) -> HTMLResponse:
    return render_result_page(job_id)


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
