"""
智能体路由与条件 QueryRewrite（HITL 粘性 + 大模型 Tool-Calling 路由 + 离线确定性仿真兼容）。

对应优化方案 B1：
  - `LLM_MODE=openai`（真实百炼调用）：直接跳过脆弱的 L1 正则与 L2 本地哈希向量，
    采用“HITL 挂起粘性优先 -> 大模型 Tool-Calling 统一意图分发与槽位提取”；
  - `LLM_MODE=mock`（离线单测与 Eval 模式）：保留 L1 -> L2 -> L3 确定性路径，
    并结合 `rolling_summary` 与 `durable_facts` 完成多轮指代消解。
"""

from __future__ import annotations

import time
from typing import Any

from apps.agent_harness.router.l1_regex import RegexRuleRouter, contains_coreference
from apps.agent_harness.router.l2_vector import VectorIntentRouter
from apps.agent_harness.runtime.llm_client import UnifiedLLMClient
from apps.agent_harness.state import IntentResult, IntentType
from apps.common.config import get_settings

INTENT_TO_SUBGRAPH: dict[str, str] = {
    "TRIP_PLAN_BOOK": "TripPlanAndBookSubgraph",
    "POLICY_INFO": "PolicyAndInfoSubgraph",
    "EXPENSE_DRAFT": "ExpenseDraftSubgraph",
    "BUDGET_INSIGHT": "BudgetInsightSubgraph",
    "DEEP_ADVISORY": "DeepTravelAdvisorSubgraph",
}


class LLMIntentRouter:
    """大模型 Tool-Calling 路由与多轮上下文指代改写器。"""

    def __init__(self, llm_client: UnifiedLLMClient | None = None) -> None:
        self._llm = llm_client or UnifiedLLMClient()

    @staticmethod
    def _resolve_target(intents: list[IntentType]) -> str:
        if len(intents) == 1 and intents[0] in INTENT_TO_SUBGRAPH:
            return INTENT_TO_SUBGRAPH[intents[0]]
        return "MasterSupervisorGraph"

    async def route(
        self,
        query: str,
        history_summaries: list[str] | None = None,
        rolling_summary: str = "",
        durable_facts: dict[str, Any] | None = None,
        dynamic_context: str = "",
        memory_context: str = "",
    ) -> IntentResult:
        t0 = time.perf_counter()
        needs_rw = contains_coreference(query)
        settings = get_settings()

        if settings.llm_mode == "openai" and settings.openai_api_key:
            res = await self._llm.route_and_extract_via_tools(
                query=query,
                history_summaries=history_summaries,
                rolling_summary=rolling_summary,
                durable_facts=durable_facts,
                dynamic_context=dynamic_context,
                memory_context=memory_context,
            )
            intents: list[IntentType] = res.get("intents") or ["GENERAL_CHAT"]
            rewritten = res.get("rewritten_query")
            return IntentResult(
                intents=intents,
                confidence=float(res.get("confidence", 0.9)),
                source="LLM_TOOL",
                direct_route_target=self._resolve_target(intents),
                rewritten_query=rewritten if rewritten and rewritten != query else None,
                direct_reply=res.get("direct_reply"),
                extracted_slots=dict(res.get("extracted_slots") or {}),
                needs_rewrite=needs_rw or bool(rewritten),
                llm_called=True,
                latency_ms=round((time.perf_counter() - t0) * 1000, 3),
            )

        effective_query = query
        if needs_rw and (history_summaries or rolling_summary or durable_facts):
            effective_query = await self._llm.rewrite_query(
                query,
                history_summaries or [],
                rolling_summary=rolling_summary,
                durable_facts=durable_facts,
            )

        raw = await self._llm.classify_intent(effective_query)
        intents = raw.get("intents") or ["GENERAL_CHAT"]
        confidence = float(raw.get("confidence", 0.75))
        return IntentResult(
            intents=intents,
            confidence=confidence,
            source="LLM",
            direct_route_target=self._resolve_target(intents),
            rewritten_query=effective_query if effective_query != query else None,
            extracted_slots={},
            needs_rewrite=needs_rw,
            llm_called=True,
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        )


class ThreeTierIntentRouter:
    """统一路由器：HITL 粘性直跳 + 真实模式 Tool-Calling 路由（Mock 模式兼容三层短路）。"""

    def __init__(self) -> None:
        self.l1 = RegexRuleRouter()
        self.l2 = VectorIntentRouter()
        self.l3 = LLMIntentRouter()

    async def route(
        self,
        query: str,
        active_subgraph: str | None = None,
        has_pending_hitl: bool = False,
        history_summaries: list[str] | None = None,
        force_llm_only: bool = False,
        rolling_summary: str = "",
        durable_facts: dict[str, Any] | None = None,
        dynamic_context: str = "",
        memory_context: str = "",
    ) -> IntentResult:
        t0 = time.perf_counter()
        if has_pending_hitl and active_subgraph:
            return IntentResult(
                intents=[self.l1._subgraph_to_intent(active_subgraph)],
                confidence=0.99,
                source="STICKY",
                direct_route_target=active_subgraph,
                needs_rewrite=False,
                llm_called=False,
                latency_ms=round((time.perf_counter() - t0) * 1000, 3),
            )

        settings = get_settings()
        use_direct_llm = force_llm_only or (settings.llm_mode == "openai" and bool(settings.openai_api_key))
        if not use_direct_llm:
            res_l1 = self.l1.route(query, active_subgraph=active_subgraph, has_pending_hitl=has_pending_hitl)
            if res_l1 is not None:
                return res_l1

            res_l2 = self.l2.route(query)
            if res_l2 is not None:
                return res_l2

        return await self.l3.route(
            query,
            history_summaries=history_summaries,
            rolling_summary=rolling_summary,
            durable_facts=durable_facts,
            dynamic_context=dynamic_context,
            memory_context=memory_context,
        )


AgentIntentRouter = ThreeTierIntentRouter
