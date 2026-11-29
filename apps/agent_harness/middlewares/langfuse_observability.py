"""
中间件 7：Langfuse 全链路可观测性与租户月度 Token 配额管控（LangfuseObservabilityMiddleware）。

对应文档章节：
  - 六、中间件 7（LangfuseObservabilityMiddleware）
  - 八、8.2 Redis Key 规范（pytravel:{tenant_id}:quota:{yyyyMM}）
  - 十一、v1.1 P1 #22（上报前复用脱敏器 + 配额真正可执行）
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from apps.api_gateway.security.masker import SensitiveDataMasker
from apps.common.config import get_settings
from apps.common.db import get_repository
from apps.common.redis_client import get_redis

logger = logging.getLogger(__name__)
QUOTA_TTL_SECONDS = 40 * 24 * 3600  # 40 天自然过期


class TenantQuotaExceededError(PermissionError):
    """租户本月 Token 用量已超过 sys_tenant.monthly_token_quota 配额限制。"""


class LangfuseObservabilityMiddleware:
    """
    负责全链路 Trace 采集（上报前强制 PII 脱敏）与租户月度 Token 配额硬拦截。
    支持 `LANGFUSE_ENABLED=true` 时通过 Langfuse 标准 `/api/public/ingestion` REST 接口
    异步实时上报（同时完美兼容自部署 Langfuse Server v2.x 与 v3.x / Cloud）。
    """

    def __init__(self) -> None:
        self._redis = get_redis()
        self._settings = get_settings()
        self.local_traces: list[dict[str, Any]] = []

    @staticmethod
    def _quota_key(tenant_id: str) -> str:
        ym = datetime.now(UTC).strftime("%Y%m")
        return f"pytravel:{tenant_id}:quota:{ym}"

    async def check_tenant_quota(self, tenant_id: str) -> tuple[int, int]:
        """校验租户月度 Token 配额是否超限（v1.1 P1 #22）。"""
        repo = get_repository()
        tenant = await repo.get_tenant(tenant_id)
        limit = int(tenant["monthly_token_quota"]) if tenant else 10_000_000
        used_str = await self._redis.get(self._quota_key(tenant_id))
        used = int(used_str) if used_str else 0
        if used >= limit:
            raise TenantQuotaExceededError(
                f"租户 {tenant_id} 本月 Token 用量 ({used}) 已达上限 ({limit})，请联系管理员扩容"
            )
        return used, limit

    async def _post_langfuse_ingestion(
        self,
        *,
        trace_id: str,
        tenant_id: str,
        user_id: str,
        session_id: str | None,
        span_name: str,
        tokens_used: int,
        latency_ms: float,
        masked_payload: dict[str, Any],
    ) -> None:
        """
        使用 Langfuse 官方 /api/public/ingestion 批量写入接口上报 Trace + Generation。
        原因：langfuse Python SDK v3+/v5+ 默认走 OTel 端点，不兼容自部署 langfuse/langfuse:2 (v2.95.x)；
        直调 /api/public/ingestion 同时兼容 v2 与 v3 服务端，且全程原生异步不阻塞事件循环。
        """
        settings = get_settings()
        if not settings.langfuse_enabled:
            return
        if not settings.langfuse_public_key or not settings.langfuse_secret_key:
            logger.warning("Langfuse 已开启但未配置 PUBLIC/SECRET KEY，跳过上报")
            return

        now = datetime.now(UTC)
        start_time = now - timedelta(milliseconds=max(1.0, float(latency_ms)))
        now_iso = now.isoformat().replace("+00:00", "Z")
        start_iso = start_time.isoformat().replace("+00:00", "Z")

        lf_trace_id = trace_id or uuid.uuid4().hex
        gen_id = uuid.uuid4().hex
        metadata = {
            "tenant_id": tenant_id,
            "user_id": user_id,
            "tokens_used": tokens_used,
            "latency_ms": round(latency_ms, 2),
        }
        trace_input = {"query": masked_payload.get("query")}
        trace_output = {"answer": masked_payload.get("answer")}

        batch_body = {
            "batch": [
                {
                    "id": str(uuid.uuid4()),
                    "type": "trace-create",
                    "timestamp": now_iso,
                    "body": {
                        "id": lf_trace_id,
                        "timestamp": start_iso,
                        "name": span_name,
                        "userId": f"{tenant_id}:{user_id}",
                        "sessionId": session_id,
                        "input": trace_input,
                        "output": trace_output,
                        "metadata": metadata,
                        "tags": [tenant_id, span_name],
                    },
                },
                {
                    "id": str(uuid.uuid4()),
                    "type": "generation-create",
                    "timestamp": now_iso,
                    "body": {
                        "id": gen_id,
                        "traceId": lf_trace_id,
                        "name": f"{span_name}.run",
                        "startTime": start_iso,
                        "endTime": now_iso,
                        "model": settings.llm_main_model,
                        "input": trace_input,
                        "output": trace_output,
                        "usage": {"total": int(tokens_used)},
                        "metadata": metadata,
                    },
                },
            ]
        }

        url = f"{settings.langfuse_host.rstrip('/')}/api/public/ingestion"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(
                    url,
                    auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                    json=batch_body,
                )
            if resp.status_code >= 300:
                logger.warning("Langfuse 上报失败 HTTP %s: %s", resp.status_code, resp.text[:300])
        except Exception as exc:
            logger.warning("Langfuse 上报异常 (%s): %s", url, exc)

    async def record_usage_and_trace(
        self,
        tenant_id: str,
        user_id: str,
        trace_id: str,
        span_name: str,
        tokens_used: int,
        latency_ms: float,
        payload: dict[str, Any],
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """
        1. 将本次消耗原子累加到 Redis 月度配额计数器；
        2. 复用 SensitiveDataMasker.langfuse_mask_callback 对 Trace 载荷全量脱敏后再上报。
        """
        if tokens_used > 0:
            await self._redis.incrby(self._quota_key(tenant_id), tokens_used, ex=QUOTA_TTL_SECONDS)

        masked_payload = SensitiveDataMasker.langfuse_mask_callback(payload)
        trace_record = {
            "trace_id": trace_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "span_name": span_name,
            "tokens_used": tokens_used,
            "latency_ms": round(latency_ms, 2),
            "payload": masked_payload,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        self.local_traces.append(trace_record)
        if len(self.local_traces) > 500:
            self.local_traces = self.local_traces[-500:]

        await self._post_langfuse_ingestion(
            trace_id=trace_id,
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
            span_name=span_name,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
            masked_payload=masked_payload,
        )
        return trace_record
