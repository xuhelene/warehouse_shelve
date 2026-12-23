"""各接口共用的组织、仓库、项目参数；请求必须明确指定，不使用全局选择。"""
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from core.settings_scope import resolve_scope, use_scope
from core.warehouse_config import list_warehouses


def get_scope(org_code: str | None = None, warehouse_code: str | None = None, project_code: str | None = None):
    if org_code is None and warehouse_code is None and project_code is None:
        raise HTTPException(422, "必须同时指定组织、仓库和项目")
    try:
        return resolve_scope(org_code, warehouse_code, project_code)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def get_warehouse(org_code: str | None = None, warehouse_code: str | None = None):
    if not org_code or not warehouse_code:
        raise HTTPException(422, "必须同时指定组织和仓库")
    if not any((str(r["orgCode"]), str(r["warehouseCode"])) == (org_code, warehouse_code) for r in list_warehouses()):
        raise HTTPException(422, f"仓库{warehouse_code}尚未导入布局和货位信息")
    return dict(org_code=org_code, warehouse_code=warehouse_code)


def validate_in_scope(model, values, scope):
    """货架范围的上下限取自所选仓库的布局，须在该仓库范围内校验。"""
    with use_scope(scope):
        try:
            return model.model_validate(values)
        except ValidationError as error:
            raise RequestValidationError(error.errors()) from error
