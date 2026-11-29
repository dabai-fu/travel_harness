"""
企业级对象存储抽象层（FileStorageService）。

对应优化方案 C1：
  - 将发票/凭证附件从临时沙箱（12h 自动清理）及 LangGraph State Base64 中彻底解耦；
  - 支持 `STORAGE_PROVIDER=local|minio|oss`：
      * local：独立持久化目录 `.uploads/{tenant_id}/{user_id}/{file_id}{ext}`，
        通过短时 HMAC 签名 URL `/api/files/{file_id}/content?tid=...&exp=...&sig=...` 受控读取；
      * minio：标准 AWS S3 Signature V4 预签名（`AWS4-HMAC-SHA256`），支持自动建桶与内网直读；
      * oss：阿里云 OSS 标准签名预签名 PUT/GET URL（不向 Agent 暴露永久 AK/SK）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
import urllib.parse
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from apps.common.config import get_settings
from apps.common.crypto import sign_hmac_sha256, verify_hmac_sha256

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,10}$")

ALLOWED_MIME_EXTENSIONS: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB


class FileStorageError(ValueError):
    """文件存储格式、大小或越权访问异常。"""


def _hmac_sha256_bytes(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


class FileStorageService:
    """统一企业文件存储服务（Local 持久化目录 / MinIO S3-V4 / 阿里云 OSS）。"""

    def __init__(self) -> None:
        self.settings = get_settings()
        self._bucket_ensured: bool = False

    @staticmethod
    def _validate_segment(value: str, label: str) -> str:
        if not _SAFE_ID_RE.match(value):
            raise FileStorageError(f"非法 {label} 标识符: {value!r}")
        return value

    @staticmethod
    def _safe_ext(filename: str, mime_type: str) -> str:
        ext = Path(filename).suffix.lower()
        if _SAFE_EXT_RE.match(ext):
            return ext
        return ALLOWED_MIME_EXTENSIONS.get(mime_type.lower(), ".bin")

    def build_storage_key(self, tenant_id: str, user_id: str, file_id: str, filename: str, mime_type: str) -> str:
        safe_tid = self._validate_segment(tenant_id, "tenant_id")
        safe_uid = self._validate_segment(user_id, "user_id")
        safe_fid = self._validate_segment(file_id, "file_id")
        ext = self._safe_ext(filename, mime_type)
        return f"{safe_tid}/{safe_uid}/invoices/{safe_fid}{ext}"

    def _resolve_local_path(self, storage_key: str) -> Path:
        root = self.settings.upload_root_path.resolve()
        target = (root / storage_key).resolve()
        if not str(target).startswith(str(root)):
            raise FileStorageError("非法附件存储路径")
        return target

    def _has_cloud_credentials(self) -> bool:
        return bool(
            self.settings.oss_endpoint
            and self.settings.oss_bucket
            and self.settings.oss_access_key_id
            and self.settings.oss_access_key_secret
        )

    def _oss_v1_presign_url(self, method: str, storage_key: str, ttl_seconds: int, content_type: str = "") -> str:
        """生成阿里云 OSS V1 预签名 URL。"""
        if not self._has_cloud_credentials():
            raise FileStorageError("阿里云 OSS 未配置 endpoint/bucket/AK/SK")
        expires = int(time.time()) + ttl_seconds
        canonical_resource = f"/{self.settings.oss_bucket}/{storage_key}"
        string_to_sign = f"{method}\n\n{content_type}\n{expires}\n{canonical_resource}"

        digest = hmac.new(
            self.settings.oss_access_key_secret.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha1,
        ).digest()
        sig = urllib.parse.quote(base64.b64encode(digest).decode("ascii"), safe="")
        base = self.settings.oss_public_base_url or f"{self.settings.oss_endpoint.rstrip('/')}/{self.settings.oss_bucket}"
        return (
            f"{base.rstrip('/')}/{storage_key}"
            f"?OSSAccessKeyId={urllib.parse.quote(self.settings.oss_access_key_id, safe='')}"
            f"&Expires={expires}&Signature={sig}"
        )

    def _s3_v4_presign_url(
        self,
        method: str,
        storage_key: str,
        ttl_seconds: int,
        base_url_override: str = "",
        now_utc: datetime | None = None,
    ) -> str:
        """
        生成严格符合 AWS S3 Signature V4 规范的预签名 URL（兼容 MinIO / S3，Path-Style）。
        仅签名 `host` 请求头与 `UNSIGNED-PAYLOAD`，保证后端 PUT/GET 与浏览器预览零签名偏差。
        """
        if not self._has_cloud_credentials():
            raise FileStorageError("MinIO/S3 未配置 endpoint/bucket/AK/SK")

        base_endpoint = (base_url_override or self.settings.oss_endpoint).rstrip("/")
        parsed = urllib.parse.urlsplit(base_endpoint)
        host = parsed.netloc
        base_path = parsed.path.rstrip("/")

        raw_path = f"{self.settings.oss_bucket}/{storage_key}" if storage_key else self.settings.oss_bucket
        encoded_segs = "/".join(urllib.parse.quote(seg, safe="-_.~") for seg in raw_path.split("/") if seg != "")
        canonical_uri = f"{base_path}/{encoded_segs}" if base_path else f"/{encoded_segs}"

        dt = now_utc or datetime.now(UTC)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        datestamp = dt.strftime("%Y%m%d")
        region = self.settings.oss_region or "us-east-1"
        scope = f"{datestamp}/{region}/s3/aws4_request"

        params = [
            ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
            ("X-Amz-Credential", f"{self.settings.oss_access_key_id}/{scope}"),
            ("X-Amz-Date", amz_date),
            ("X-Amz-Expires", str(ttl_seconds)),
            ("X-Amz-SignedHeaders", "host"),
        ]
        params.sort(key=lambda kv: kv[0])
        canonical_qs = "&".join(
            f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
            for k, v in params
        )

        canonical_request = (
            f"{method.upper()}\n"
            f"{canonical_uri}\n"
            f"{canonical_qs}\n"
            f"host:{host}\n\n"
            f"host\n"
            f"UNSIGNED-PAYLOAD"
        )
        req_hash = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
        string_to_sign = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{req_hash}"

        k_date = _hmac_sha256_bytes(("AWS4" + self.settings.oss_access_key_secret).encode("utf-8"), datestamp)
        k_region = _hmac_sha256_bytes(k_date, region)
        k_service = _hmac_sha256_bytes(k_region, "s3")
        k_signing = _hmac_sha256_bytes(k_service, "aws4_request")
        signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        origin = f"{parsed.scheme}://{host}"
        return f"{origin}{canonical_uri}?{canonical_qs}&X-Amz-Signature={signature}"

    def _presign_cloud_url(
        self,
        provider: str,
        method: str,
        storage_key: str,
        ttl_seconds: int,
        content_type: str = "",
        base_url_override: str = "",
    ) -> str:
        if provider == "minio":
            return self._s3_v4_presign_url(method, storage_key, ttl_seconds, base_url_override=base_url_override)
        return self._oss_v1_presign_url(method, storage_key, ttl_seconds, content_type=content_type)

    async def ensure_minio_bucket(self) -> None:
        """在 MinIO 模式下自动检测并在 404 时创建存储桶，免去额外初始化容器。"""
        if self._bucket_ensured or self.settings.storage_provider != "minio" or not self._has_cloud_credentials():
            return
        head_url = self._s3_v4_presign_url("HEAD", "", 60)
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.head(head_url)
            if resp.status_code == 404:
                put_bucket_url = self._s3_v4_presign_url("PUT", "", 60)
                create_resp = await client.put(put_bucket_url)
                create_resp.raise_for_status()
            elif resp.status_code >= 400:
                resp.raise_for_status()
        self._bucket_ensured = True

    async def save_bytes(
        self,
        tenant_id: str,
        user_id: str,
        filename: str,
        content_bytes: bytes,
        mime_type: str,
        file_id: str | None = None,
    ) -> dict[str, Any]:
        """校验大小并持久化写入对象存储，返回元数据字典。"""
        if not content_bytes:
            raise FileStorageError("上传文件内容不能为空")
        if len(content_bytes) > MAX_UPLOAD_BYTES:
            raise FileStorageError(f"上传文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 限制")

        norm_mime = (mime_type or "application/octet-stream").split(";")[0].strip().lower()
        if norm_mime not in ALLOWED_MIME_EXTENSIONS:
            raise FileStorageError(f"不支持的文件类型: {norm_mime}，仅允许 JPG/PNG/WebP/PDF")

        fid = file_id or f"file_{uuid.uuid4().hex[:12]}"
        storage_key = self.build_storage_key(tenant_id, user_id, fid, filename, norm_mime)
        sha256_hex = hashlib.sha256(content_bytes).hexdigest()
        provider = self.settings.storage_provider

        if provider in ("oss", "minio") and self._has_cloud_credentials():
            if provider == "minio":
                await self.ensure_minio_bucket()
            put_url = self._presign_cloud_url(
                provider,
                "PUT",
                storage_key,
                self.settings.file_presign_ttl_seconds,
                content_type=norm_mime,
            )
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.put(put_url, content=content_bytes, headers={"Content-Type": norm_mime})
                resp.raise_for_status()
        else:
            provider = "local"
            target = self._resolve_local_path(storage_key)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content_bytes)

        return {
            "id": fid,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "filename": Path(filename).name[:255] or f"{fid}{self._safe_ext(filename, norm_mime)}",
            "mime_type": norm_mime,
            "size_bytes": len(content_bytes),
            "sha256": sha256_hex,
            "storage_provider": provider,
            "storage_key": storage_key,
        }

    async def read_bytes(self, storage_provider: str, storage_key: str) -> bytes:
        """从持久化存储读取原始字节（供鉴权下载、内网 MinIO 读取或 VLM 瞬时编码）。"""
        if storage_provider in ("oss", "minio") and self._has_cloud_credentials():
            get_url = self._presign_cloud_url(
                storage_provider,
                "GET",
                storage_key,
                self.settings.file_presign_ttl_seconds,
            )
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(get_url)
                resp.raise_for_status()
                return resp.content
        target = self._resolve_local_path(storage_key)
        if not target.is_file():
            raise FileStorageError("附件文件不存在或已被移除")
        return target.read_bytes()

    def build_signed_read_url(
        self,
        tenant_id: str,
        file_id: str,
        storage_provider: str = "local",
        storage_key: str = "",
        ttl_seconds: int | None = None,
        prefer_direct_cloud_url: bool = False,
    ) -> str:
        """
        签发短时只读签名 URL：
          - 当配置了公网可访问的 `oss_public_base_url` 或显式 `prefer_direct_cloud_url=True` 时，
            返回云端对象存储直读签名 URL；
          - 当 MinIO 运行在 Docker 内网（如 `http://minio:9000`）且未配置公网域名前缀时，
            返回网关签名代理路径 `/api/files/{file_id}/content?tid=...&exp=...&sig=...`，保证前端浏览器可直接预览。
        """
        ttl = ttl_seconds or self.settings.file_presign_ttl_seconds
        has_public_url = bool(self.settings.oss_public_base_url)
        if (
            storage_provider in ("oss", "minio")
            and storage_key
            and self._has_cloud_credentials()
            and (prefer_direct_cloud_url or has_public_url)
        ):
            return self._presign_cloud_url(
                storage_provider,
                "GET",
                storage_key,
                ttl,
                base_url_override=self.settings.oss_public_base_url,
            )

        exp = int(time.time()) + ttl
        msg = f"{tenant_id}|{file_id}|{exp}"
        sig = sign_hmac_sha256(msg, self.settings.internal_token_secret)
        return f"/api/files/{file_id}/content?tid={urllib.parse.quote(tenant_id)}&exp={exp}&sig={sig}"

    def verify_signed_read_params(self, tenant_id: str, file_id: str, exp: int, sig: str) -> bool:
        """校验短时只读签名 URL 是否有效且未过期。"""
        if exp < int(time.time()):
            return False
        msg = f"{tenant_id}|{file_id}|{exp}"
        return verify_hmac_sha256(msg, sig, self.settings.internal_token_secret)

    def build_presigned_upload_spec(
        self,
        tenant_id: str,
        user_id: str,
        filename: str,
        mime_type: str,
    ) -> dict[str, Any]:
        """生成前端直传/受控上传描述符。"""
        norm_mime = (mime_type or "image/jpeg").split(";")[0].strip().lower()
        if norm_mime not in ALLOWED_MIME_EXTENSIONS:
            raise FileStorageError(f"不支持的文件类型: {norm_mime}")
        fid = f"file_{uuid.uuid4().hex[:12]}"
        storage_key = self.build_storage_key(tenant_id, user_id, fid, filename, norm_mime)
        ttl = self.settings.file_presign_ttl_seconds
        prov = self.settings.storage_provider
        if prov in ("oss", "minio") and self._has_cloud_credentials() and (prov == "oss" or self.settings.oss_public_base_url):
            return {
                "file_id": fid,
                "storage_provider": prov,
                "storage_key": storage_key,
                "upload_url": self._presign_cloud_url(
                    prov,
                    "PUT",
                    storage_key,
                    ttl,
                    content_type=norm_mime,
                    base_url_override=self.settings.oss_public_base_url,
                ),
                "method": "PUT",
                "headers": {"Content-Type": norm_mime},
                "expires_in": ttl,
            }
        return {
            "file_id": fid,
            "storage_provider": "local" if prov == "local" else prov,
            "storage_key": storage_key,
            "upload_url": "/api/files/upload",
            "method": "POST",
            "headers": {},
            "expires_in": ttl,
        }


_storage_singleton: FileStorageService | None = None


def get_file_storage() -> FileStorageService:
    global _storage_singleton
    if _storage_singleton is None:
        _storage_singleton = FileStorageService()
    return _storage_singleton
