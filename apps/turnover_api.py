"""周转等级手动更新入口。"""
from zipfile import BadZipFile
from fastapi import APIRouter, File, HTTPException, UploadFile, Depends
from starlette.concurrency import run_in_threadpool
from core.sku_turnover import read_latest, update, TurnoverSettings, read_settings, save_settings
from apps.settings_scope import get_scope
from core.settings_scope import use_scope

router = APIRouter(prefix="/api/sku-turnover", tags=["sku-turnover"])


@router.get("/settings")
def settings(scope: dict = Depends(get_scope)):
    with use_scope(scope):
        return read_settings()


@router.put("/settings")
def configure(values: TurnoverSettings, scope: dict = Depends(get_scope)):
    with use_scope(scope):
        return save_settings(values)


@router.get("")
def latest(scope: dict = Depends(get_scope)):
    with use_scope(scope):
        return read_latest(read_settings().source)


async def _update(scope, *args, **kwargs):
    try:
        with use_scope(scope):
            return await run_in_threadpool(update, *args, **kwargs)
    except (ValueError, OSError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/sample")
async def sample(scope: dict = Depends(get_scope)):
    return await _update(scope)


@router.post("/update")
async def uploaded(file: UploadFile = File(...), scope: dict = Depends(get_scope)):
    return await _update(scope, await file.read(), file.filename or "")


@router.post("/recent")
async def recent(scope: dict = Depends(get_scope)):
    return await _update(scope, recent=True)
