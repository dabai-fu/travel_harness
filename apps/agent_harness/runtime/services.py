"""
模块 5：长期出行偏好记忆（异步防抖 Diff 抽取 + Token 预算注入）与轻量会话体验服务。

对应优化方案 C3 / C4（参考 DeerFlow DeerMem & MemoryMiddleware）：
  1. `UserPreferenceService`：
     - 保留企业级 PG `user_preference` + RLS + `EXPLICIT` 防覆盖底座；
     - 支持同步否定词修正（如“以后不住亚朵了，改住全季”自动移除亚朵）；
     - 新增 `apply_preference_diff`（增删改 Diff 落库）与 `format_preferences_for_prompt(token_budget=600)`；
  2. `PreferenceDebounceQueue`：
     - 后台异步防抖队列（默认静默 15s，同会话新回合自动覆盖旧快照，零阻塞前台 SSE 回复），
       调用轻量模型 `llm_fast_model` 提取长期偏好 Diff 并淘汰过时记录；
  3. `ConversationTitleService`：仅在会话标题仍为初始默认标题时自动生成精简标题（<=18字），避免后续追问覆盖原标题。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from typing import Any

from apps.agent_harness.middlewares.context_engineering import estimate_tokens
from apps.agent_harness.middlewares.tenant_context import bind_tenant_context
from apps.agent_harness.runtime.llm_client import UnifiedLLMClient
from apps.agent_harness.state import TenantContext
from apps.common.config import get_settings
from apps.common.db import get_repository
from apps.common.redis_client import get_redis

PREF_CACHE_TTL_SECONDS = 3600


class UserPreferenceService:
    """员工跨会话长期偏好记忆服务（带 Redis 1h 请求级缓存防重复查库）。"""

    @staticmethod
    def _cache_key(tenant_id: str, user_id: str) -> str:
        return f"pytravel:{tenant_id}:pref:{user_id}"

    async def get_preferences(self, ctx: TenantContext) -> dict[str, str]:
        redis = get_redis()
        ckey = self._cache_key(ctx.tenant_id, ctx.user_id)
        cached = await redis.get(ckey)
        if cached:
            return dict(json.loads(cached))

        repo = get_repository()
        rows = await repo.list_user_preferences(ctx.tenant_id, ctx.user_id)
        prefs = {r["pref_key"]: r["pref_value"] for r in rows}
        await redis.set(ckey, json.dumps(prefs, ensure_ascii=False), ex=PREF_CACHE_TTL_SECONDS)
        return prefs

    async def format_preferences_for_prompt(
        self,
        ctx: TenantContext,
        token_budget: int = 600,
    ) -> str:
        """按显式优先级与置信度排序，将长期偏好严格打包在 token_budget 内注入系统上下文。"""
        rows = await get_repository().list_user_preferences(ctx.tenant_id, ctx.user_id)
        if not rows:
            return ""
        sorted_rows = sorted(
            rows,
            key=lambda r: (1 if r.get("source") == "EXPLICIT" else 0, float(r.get("confidence", 0.5))),
            reverse=True,
        )
        lines: list[str] = []
        used_tokens = estimate_tokens("<memory>\n</memory>")
        for r in sorted_rows:
            line = f"- {r['pref_key']}: {r['pref_value']} ({r.get('source', 'INFERRED')}, conf={float(r.get('confidence', 0.7)):.2f})"
            cost = estimate_tokens(line + "\n")
            if used_tokens + cost > token_budget:
                break
            lines.append(line)
            used_tokens += cost
        if not lines:
            return ""
        return "<memory>\n" + "\n".join(lines) + "\n</memory>"

    async def apply_preference_diff(self, ctx: TenantContext, diff: dict[str, Any]) -> dict[str, str]:
        """执行偏好 Diff（支持淘汰失效偏好与新增/更新），并清理 Redis 缓存。"""
        repo = get_repository()
        changed = False
        for rkey in diff.get("remove_keys") or []:
            if await repo.delete_user_preference(ctx.tenant_id, ctx.user_id, str(rkey), allow_explicit=False):
                changed = True

        for item in diff.get("upserts") or []:
            pk = str(item.get("pref_key") or "").strip()
            pv = str(item.get("pref_value") or "").strip()
            if not pk or not pv:
                continue
            conf = float(item.get("confidence", 0.78))
            await repo.upsert_user_preference(
                ctx.tenant_id,
                ctx.user_id,
                pk,
                pv,
                source="INFERRED",
                confidence=min(0.95, max(0.3, conf)),
            )
            changed = True

        if changed:
            await get_redis().delete(self._cache_key(ctx.tenant_id, ctx.user_id))
        return await self.get_preferences(ctx)

    async def extract_and_update_from_query(self, ctx: TenantContext, query: str) -> dict[str, str]:
        """同步即时偏好识别（支持否定词淘汰，确保本轮行程规划立即可用）。"""
        current = await self.get_preferences(ctx)
        diff = await UnifiedLLMClient().extract_preference_diff(query=query, assistant_reply="", current_prefs=current)
        if not diff.get("upserts") and not diff.get("remove_keys"):
            return current
        return await self.apply_preference_diff(ctx, diff)


class PreferenceDebounceQueue:
    """
    后台异步防抖记忆更新队列（参考 DeerFlow MemoryMiddleware）：
      - 同一会话连续追问时重置静默计时器并覆盖快照，避免频繁调模型浪费成本；
      - 完全异步后台运行，不增加前台 SSE 首字或完成延迟。
    """

    def __init__(self) -> None:
        self._tasks: dict[tuple[str, str, str], asyncio.Task[None]] = {}
        self._snapshots: dict[tuple[str, str, str], tuple[TenantContext, str, str]] = {}

    def enqueue(
        self,
        ctx: TenantContext,
        conversation_id: str,
        user_query: str,
        assistant_reply: str,
        delay_seconds: float | None = None,
    ) -> None:
        key = (ctx.tenant_id, ctx.user_id, conversation_id)
        self._snapshots[key] = (ctx, user_query, assistant_reply)
        old_task = self._tasks.get(key)
        if old_task and not old_task.done():
            old_task.cancel()

        delay = get_settings().preference_debounce_seconds if delay_seconds is None else delay_seconds
        self._tasks[key] = asyncio.create_task(
            self._debounced_worker(key, delay),
            name=f"pref-debounce-{conversation_id}",
        )

    async def _debounced_worker(self, key: tuple[str, str, str], delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await self._process_snapshot(key)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if self._tasks.get(key) is asyncio.current_task():
                self._tasks.pop(key, None)

    async def _process_snapshot(self, key: tuple[str, str, str]) -> dict[str, str] | None:
        snap = self._snapshots.pop(key, None)
        if not snap:
            return None
        ctx, user_query, assistant_reply = snap
        svc = UserPreferenceService()
        with bind_tenant_context(ctx):
            current = await svc.get_preferences(ctx)
            diff = await UnifiedLLMClient().extract_preference_diff(
                query=user_query,
                assistant_reply=assistant_reply,
                current_prefs=current,
            )
            if diff.get("upserts") or diff.get("remove_keys"):
                return await svc.apply_preference_diff(ctx, diff)
            return current

    async def flush_all(self) -> None:
        """立即触发并等待所有待处理防抖记忆任务完成（用于服务关闭或测试验证）。"""
        keys = list(self._snapshots.keys())
        for k in keys:
            t = self._tasks.pop(k, None)
            if t and not t.done():
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
            await self._process_snapshot(k)


_pref_queue_singleton: PreferenceDebounceQueue | None = None


def get_preference_queue() -> PreferenceDebounceQueue:
    global _pref_queue_singleton
    if _pref_queue_singleton is None:
        _pref_queue_singleton = PreferenceDebounceQueue()
    return _pref_queue_singleton


class ConversationTitleService:
    """异步生成精简会话标题（<=18字），仅在初始默认标题时写入，防止追问覆盖原主题。"""

    @staticmethod
    async def generate_and_save(tenant_id: str, conversation_id: str, first_query: str) -> str:
        repo = get_repository()
        conv = await repo.get_conversation_by_tenant(tenant_id, conversation_id)
        if conv and conv.get("title") and conv["title"] not in ("新对话", ""):
            return str(conv["title"])

        cleaned = re.sub(r"\s+", " ", first_query).strip()
        title = cleaned[:18] + ("..." if len(cleaned) > 18 else "")
        if not title:
            title = "差旅协同会话"
        await repo.update_conversation_title(tenant_id, conversation_id, title)
        return title


class QuestionRecommendationService:
    """每轮结束后的智能追问胶囊推荐服务（对应 SSE `suggestions` 事件）。"""

    @staticmethod
    def recommend(active_subgraph: str | None, role: str) -> list[str]:
        if active_subgraph == "TripPlanAndBookSubgraph":
            return [
                "查看北京近期天气与出行建议",
                "顺便查一下我这个职级的酒店和餐补标准",
                "帮我把上次出差的发票整理成报销草稿",
            ]
        if active_subgraph == "BudgetInsightSubgraph":
            return [
                "导出华东业务交付部临期订票明细",
                "测算将提前预订门槛从3天收紧到5天的降本空间",
                "发起部门预算超支预警 OA 通知",
            ]
        if active_subgraph == "DeepTravelAdvisorSubgraph":
            return [
                "针对超支最高的部门发起 OA 预算预警通知",
                "帮我规划下周从上海去北京出差3天的最合规行程",
                "查看当前职级在二线城市的差旅住宿与交通差标",
            ]
        if active_subgraph == "ExpenseDraftSubgraph":
            return [
                "查看我的历史报销草稿状态",
                "一线城市住宿超标80元需要提交什么说明？",
            ]
        if role in ("DEPT_MANAGER", "FINANCE_ADMIN"):
            return [
                "帮我分析2026年Q4部门差旅预算执行与超支原因",
                "下周二从上海去北京出差3天，按公司差标帮我规划行程",
                "查询我当前职级在一线城市的住宿与机票差标",
            ]
        return [
            "下周二从上海去北京出差3天，住国贸附近，帮我规划并预订",
            "查询我当前职级去北京出差的差标限额和天气",
            "帮我把这几张出差发票整理成报销单草稿",
        ]
