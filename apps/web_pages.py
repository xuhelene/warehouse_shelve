# 文件说明：用 Jinja2 模板渲染首页，静态资源在 apps/static/。
from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from core.paths import resource_path


MODULES: dict[str, dict[str, Any]] = {
    "slotting": {"title": "货位推荐", "description": "以最小化总入库距离为目标，为新增入库货物实时推荐货位。"},
    "picking-path": {"title": "拣货路径优化", "description": "以最小化总拣货路程为目标，配置拣货路径优化任务。"},
    "relocation": {"title": "快速移库", "description": "就近合并高层尾托与一层库存，减少搬箱和整理工作量。"},
}

_env = Environment(
    loader=FileSystemLoader(str(resource_path("apps/templates"))),
    autoescape=select_autoescape(["html"]),
)


def _static_version() -> int:
    """给 portal.css 带上按 mtime 生成的版本号，改样式后浏览器不会继续用旧缓存。"""
    try:
        return int(resource_path("apps/static/portal.css").stat().st_mtime)
    except OSError:
        return 0


def render_preview(layout, locations) -> HTMLResponse:
    layout, rows = deepcopy(layout), {row["slot_id"]: row for row in locations}
    for slot in layout["slots"]:
        slot.update(rows.get(slot["slot_id"], {}))
    # JSON 作为数据内嵌，确保 iframe 的 load 事件发生前布局已初始化。
    payload = json.dumps(layout, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    page = resource_path("apps/static/warehouse-preview.html").read_text(encoding="utf-8")
    page = page.replace("<!-- warehouse-layout -->", '<script id="warehouse-layout" type="application/json">' + payload + '</script>')
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


def render_home() -> HTMLResponse:
    html = _env.get_template("home.html").render(
        title="Warehouse Optimization Portal", modules=MODULES, active_module_key=None,
        static_version=_static_version())
    return HTMLResponse(html)
