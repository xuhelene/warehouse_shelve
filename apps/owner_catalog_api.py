"""货主主数据读取和Excel更新入口。"""
from zipfile import BadZipFile
from fastapi import APIRouter, File, HTTPException, UploadFile
from apps.uploads import read_upload
from starlette.concurrency import run_in_threadpool

from core.owner_catalog import read_catalog, save_catalog

router = APIRouter(tags=["owner-catalog"])


@router.get("/api/warehouse/owners")
def owners():
    try:
        return read_catalog()
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/warehouse/owners")
async def upload_owners(file: UploadFile = File(...)):
    try:
        return await run_in_threadpool(save_catalog, await read_upload(file))
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error
