"""货主主数据读取和Excel更新入口。"""
from zipfile import BadZipFile
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from apps.settings_scope import get_warehouse
from apps.uploads import read_upload
from starlette.concurrency import run_in_threadpool

from core.owner_catalog import read_catalog, save_catalog
from core.settings_scope import use_scope

router = APIRouter(tags=["owner-catalog"])


@router.get("/api/warehouse/owners")
def owners(scope: dict = Depends(get_warehouse)):
    try:
        with use_scope(scope):
            return read_catalog()
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/warehouse/owners")
async def upload_owners(file: UploadFile = File(...), scope: dict = Depends(get_warehouse)):
    try:
        content = await read_upload(file)
        with use_scope(scope):
            return await run_in_threadpool(save_catalog, content)
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error
