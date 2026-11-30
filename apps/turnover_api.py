"""周转等级手动更新入口。"""
from datetime import date
from zipfile import BadZipFile
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, Depends
from starlette.concurrency import run_in_threadpool
from core.sku_turnover import read_latest, update
from apps.settings_scope import get_scope
from core.settings_scope import use_scope

router = APIRouter(prefix="/api/sku-turnover", tags=["sku-turnover"])


@router.get("")
def latest(scope: dict = Depends(get_scope)):
    with use_scope(scope):
        return read_latest()


async def _update(scope, *args):
    try:
        with use_scope(scope):
            return await run_in_threadpool(update, *args)
    except (ValueError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/sample")
async def sample(scope: dict = Depends(get_scope)):
    return await _update(scope)


@router.post("/update")
async def uploaded(file: UploadFile = File(...), end_date: date | None = Form(None), scope: dict = Depends(get_scope)):
    return await _update(scope, await file.read(), file.filename or "", end_date)
