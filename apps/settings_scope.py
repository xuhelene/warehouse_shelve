"""三个设置接口共用的显式组合参数。"""
from fastapi import HTTPException
from core.settings_scope import resolve_scope


def get_scope(org_code: str | None = None, warehouse_code: str | None = None, project_code: str | None = None):
    try:
        return resolve_scope(org_code, warehouse_code, project_code)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
