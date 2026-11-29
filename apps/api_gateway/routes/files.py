"""
企业附件上传、预签名与受控下载路由（/api/files/*）。

对应优化方案 C1：
  - 前端直接上传发票图片/PDF，后端落盘至持久对象存储（与沙箱物理隔离），返回轻量 `file_id`；
  - 对话流 `/api/chat/stream` 与 LangGraph Checkpoint 中不再携带 `image_base64`。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel

from apps.agent_harness.state import TenantContext
from apps.api_gateway.auth import get_current_tenant_context
from apps.common.db import get_repository
from apps.common.storage import FileStorageError, get_file_storage

router = APIRouter(prefix="/api/files", tags=["Files"])


class PresignUploadRequest(BaseModel):
    filename: str
    mime_type: str = "image/jpeg"
    conversation_id: str | None = None


@router.post("/upload")
async def upload_file(
    file: UploadFile = File(...),
    conversation_id: str | None = Form(default=None),
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> dict[str, Any]:
    """上传发票图片/PDF至企业持久化存储，返回轻量 file_id 与签名预览地址。"""
    storage = get_file_storage()
    raw = await file.read()
    try:
        saved = await storage.save_bytes(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            filename=file.filename or "invoice.jpg",
            content_bytes=raw,
            mime_type=file.content_type or "image/jpeg",
        )
    except FileStorageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved["conversation_id"] = conversation_id
    record = await get_repository().create_uploaded_file(saved)
    preview_url = storage.build_signed_read_url(
        tenant_id=ctx.tenant_id,
        file_id=record["id"],
        storage_provider=record["storage_provider"],
        storage_key=record["storage_key"],
    )
    return {
        "file_id": record["id"],
        "filename": record["filename"],
        "mime_type": record["mime_type"],
        "size_bytes": record["size_bytes"],
        "sha256": record["sha256"],
        "storage_provider": record["storage_provider"],
        "preview_url": preview_url,
    }


@router.post("/presign")
async def presign_upload(
    req: PresignUploadRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> dict[str, Any]:
    """签发直传 OSS/MinIO 或网关受控上传描述符。"""
    storage = get_file_storage()
    try:
        return storage.build_presigned_upload_spec(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            filename=req.filename,
            mime_type=req.mime_type,
        )
    except FileStorageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
async def list_files(
    conversation_id: str | None = Query(default=None),
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> list[dict[str, Any]]:
    """列出当前用户已上传的持久化附件句柄列表。"""
    storage = get_file_storage()
    rows = await get_repository().list_uploaded_files(ctx.tenant_id, ctx.user_id, conversation_id=conversation_id)
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "file_id": r["id"],
                "filename": r["filename"],
                "mime_type": r["mime_type"],
                "size_bytes": r["size_bytes"],
                "conversation_id": r.get("conversation_id"),
                "created_at": r["created_at"],
                "preview_url": storage.build_signed_read_url(
                    ctx.tenant_id,
                    r["id"],
                    storage_provider=r["storage_provider"],
                    storage_key=r["storage_key"],
                ),
            }
        )
    return out


@router.get("/{file_id}/content")
async def download_file_content(
    file_id: str,
    tid: str | None = Query(default=None),
    exp: int | None = Query(default=None),
    sig: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
) -> Response:
    """
    受控读取附件字节流：
      - 支持标准 Bearer JWT 鉴权（校验租户归属）；
      - 或支持短时 HMAC 签名 URL 参数（tid + exp + sig），供预览图与内部读取使用。
    """
    storage = get_file_storage()
    tenant_id: str | None = None

    if authorization and authorization.lower().startswith("bearer "):
        ctx = await get_current_tenant_context(authorization=authorization)
        tenant_id = ctx.tenant_id
    elif tid and exp is not None and sig:
        if not storage.verify_signed_read_params(tid, file_id, exp, sig):
            raise HTTPException(status_code=403, detail="附件签名链接无效或已过期")
        tenant_id = tid
    else:
        raise HTTPException(status_code=401, detail="缺少访问凭据或签名参数")

    record = await get_repository().get_uploaded_file(tenant_id, file_id)
    if not record:
        raise HTTPException(status_code=404, detail="附件不存在或无权限访问")

    try:
        raw = await storage.read_bytes(record["storage_provider"], record["storage_key"])
    except FileStorageError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return Response(
        content=raw,
        media_type=record["mime_type"],
        headers={"Cache-Control": "private, max-age=300"},
    )
