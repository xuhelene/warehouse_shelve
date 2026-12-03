"""上传文件读取：统一大小上限，避免超大文件整体读入内存。"""
from fastapi import HTTPException

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


async def read_upload(file):
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "上传文件超过20MB，请拆分或精简后重试")
    return content
