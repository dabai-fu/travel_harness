"""
LangGraph Studio 可视化调试专用图入口（apps/agent_harness/graphs/studio_graphs.py）。

说明：
  1. LangGraph Studio / `langgraph dev` 会直接加载 `langgraph.json` 暴露的图对象，
     不经过 FastAPI JWT 登录网关，且由 Studio 自身托管 Checkpointer（导出图需 `checkpointer=None`）。
  2. 本模块在不改动任何生产子图逻辑的前提下：
     - 自动将 Studio Chat 面板输入的 `messages` 同步填充为 `user_query` / `conversation_id`；
     - 在无 FastAPI 上下文时自动注入演示租户主管身份（T001 / u_mgr_1），便于在 Studio 中一站式调试
       行程规划、差标问答、报销草拟、部门预算并行归因全部 4 大能力；
     - 执行完成后将 `final_answer` 同步写入 `messages`（AIMessage），使 Studio 聊天窗口直接展示回复。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from dotenv import load_dotenv
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from apps.agent_harness.graphs.budget_insight import (
    aggregate_and_write_node,
    behavior_premium_worker,
    cost_saving_worker,
    fan_out_sandbox_workers,
    fetch_and_offload_node,
    hitl_alert_confirm_node,
    route_after_verification,
    send_alert_notification_node,
    verification_node,
    volume_price_worker,
)
from apps.agent_harness.graphs.deep_advisor import run_deep_advisor_node
from apps.agent_harness.graphs.expense_draft import (
    hitl_expense_confirm_node,
    parse_and_match_invoices_node,
    push_expense_erp_node,
)
from apps.agent_harness.graphs.policy_info import (
    channel_a_structured_policy,
    channel_b_rag_and_weather,
)
from apps.agent_harness.graphs.trip_plan_book import (
    conflict_and_search_node,
    execute_booking_node,
    extract_slots_node,
    hitl_reconfirm_price_node,
    hitl_select_option_node,
    oa_approval_node,
    price_recheck_node,
    route_after_oa,
    route_after_recheck,
    route_after_search,
    route_after_slots,
    wait_oa_webhook_node,
)
from apps.agent_harness.middlewares.context_engineering import ContextEngineeringMiddleware
from apps.agent_harness.middlewares.dynamic_context import DynamicContextMiddleware
from apps.agent_harness.middlewares.pipeline import bind_context_engineering
from apps.agent_harness.middlewares.tenant_context import (
    bind_tenant_context,
    get_current_tenant_context,
)
from apps.agent_harness.router.l3_llm import INTENT_TO_SUBGRAPH, ThreeTierIntentRouter
from apps.agent_harness.runtime.services import UserPreferenceService
from apps.agent_harness.state import BaseAgentState, TenantContext
from apps.common.config import get_settings
from apps.common.db import get_repository

load_dotenv(override=False)

NodeFn = Callable[[BaseAgentState], Awaitable[dict[str, Any]]]


def _default_studio_context() -> TenantContext:
    """Studio 可视化调试默认演示身份（对齐种子库真实账号 u_mgr_d1 研发与交付中心总监，具备 4 大子图完整权限）。"""
    return TenantContext(
        tenant_id="T001",
        user_id="u_mgr_d1",
        dept_id="D001",
        managed_dept_ids=("D001", "D002", "D003"),
        role="DEPT_MANAGER",
        rank_level="P9",
        rank_no=9,
        trace_id=f"studio_{uuid.uuid4().hex[:10]}",
    )


def _extract_query_from_state(state: BaseAgentState) -> str:
    if state.get("user_query"):
        return str(state["user_query"])
    messages = state.get("messages") or []
    for msg in reversed(messages):
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = [str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("text")]
            joined = " ".join(p.strip() for p in parts if p.strip())
            if joined:
                return joined
    return ""


def _prepare_studio_state(state: BaseAgentState) -> BaseAgentState:
    hydrated: dict[str, Any] = dict(state)
    if not hydrated.get("conversation_id"):
        hydrated["conversation_id"] = "studio_conv_default"
    q = _extract_query_from_state(state)
    if q and not hydrated.get("user_query"):
        hydrated["user_query"] = q
    if q and not hydrated.get("effective_query"):
        hydrated["effective_query"] = q
    return hydrated  # type: ignore[return-value]


def _wrap_studio_node(
    fn: NodeFn,
    *,
    append_ai_message: bool = False,
    persist_input_fields: bool = False,
) -> NodeFn:
    """为生产节点注入 Studio 演示上下文与 Repository 初始化，不破坏 interrupt() 重入语义。"""

    @wraps(fn)
    async def _wrapped(state: BaseAgentState) -> dict[str, Any]:
        settings = get_settings()
        get_repository(auto_seed=(settings.app_storage_mode == "memory"))
        ctx = get_current_tenant_context() or _default_studio_context()
        prepared = _prepare_studio_state(state)
        with bind_tenant_context(ctx), bind_context_engineering(ContextEngineeringMiddleware()):
            res = await fn(prepared)
        if isinstance(res, dict):
            extra: dict[str, Any] = {}
            if persist_input_fields:
                if not state.get("conversation_id"):
                    extra["conversation_id"] = prepared["conversation_id"]
                if not state.get("user_query") and prepared.get("user_query"):
                    extra["user_query"] = prepared["user_query"]
                if not state.get("effective_query") and prepared.get("effective_query"):
                    extra["effective_query"] = prepared["effective_query"]
            if append_ai_message and res.get("final_answer"):
                extra["messages"] = [AIMessage(content=str(res["final_answer"]))]
            if extra:
                res = {**extra, **res}
        return res

    return _wrapped


def _build_studio_trip_graph():
    builder = StateGraph(BaseAgentState)
    builder.add_node("extract_slots", _wrap_studio_node(extract_slots_node, append_ai_message=True, persist_input_fields=True))
    builder.add_node("conflict_and_search", _wrap_studio_node(conflict_and_search_node, append_ai_message=True))
    builder.add_node("hitl_select_option", _wrap_studio_node(hitl_select_option_node))
    builder.add_node("oa_approval", _wrap_studio_node(oa_approval_node, append_ai_message=True))
    builder.add_node("wait_oa_webhook", _wrap_studio_node(wait_oa_webhook_node))
    builder.add_node("price_recheck", _wrap_studio_node(price_recheck_node, append_ai_message=True))
    builder.add_node("hitl_reconfirm_price", _wrap_studio_node(hitl_reconfirm_price_node))
    builder.add_node("execute_booking", _wrap_studio_node(execute_booking_node, append_ai_message=True))

    builder.add_edge(START, "extract_slots")
    builder.add_conditional_edges("extract_slots", route_after_slots, {"conflict_and_search": "conflict_and_search", END: END})
    builder.add_conditional_edges("conflict_and_search", route_after_search, {"hitl_select_option": "hitl_select_option", END: END})
    builder.add_edge("hitl_select_option", "oa_approval")
    builder.add_conditional_edges("oa_approval", route_after_oa, {"wait_oa_webhook": "wait_oa_webhook", "price_recheck": "price_recheck", END: END})
    builder.add_edge("wait_oa_webhook", "price_recheck")
    builder.add_conditional_edges("price_recheck", route_after_recheck, {"hitl_reconfirm_price": "hitl_reconfirm_price", "execute_booking": "execute_booking", END: END})
    builder.add_edge("hitl_reconfirm_price", "execute_booking")
    builder.add_edge("execute_booking", END)
    return builder.compile()


def _build_studio_policy_graph():
    builder = StateGraph(BaseAgentState)
    builder.add_node("channel_a_policy", _wrap_studio_node(channel_a_structured_policy, persist_input_fields=True))
    builder.add_node("channel_b_rag_weather", _wrap_studio_node(channel_b_rag_and_weather, append_ai_message=True))
    builder.add_edge(START, "channel_a_policy")
    builder.add_edge("channel_a_policy", "channel_b_rag_weather")
    builder.add_edge("channel_b_rag_weather", END)
    return builder.compile()


def _build_studio_expense_graph():
    builder = StateGraph(BaseAgentState)
    builder.add_node("parse_and_match", _wrap_studio_node(parse_and_match_invoices_node, persist_input_fields=True))
    builder.add_node("hitl_confirm", _wrap_studio_node(hitl_expense_confirm_node))
    builder.add_node("push_erp", _wrap_studio_node(push_expense_erp_node, append_ai_message=True))
    builder.add_edge(START, "parse_and_match")
    builder.add_edge("parse_and_match", "hitl_confirm")
    builder.add_edge("hitl_confirm", "push_erp")
    builder.add_edge("push_erp", END)
    return builder.compile()


def _build_studio_budget_graph():
    builder = StateGraph(BaseAgentState)
    builder.add_node("fetch_and_offload", _wrap_studio_node(fetch_and_offload_node, append_ai_message=True, persist_input_fields=True))
    builder.add_node("volume_price_worker", _wrap_studio_node(volume_price_worker))
    builder.add_node("behavior_premium_worker", _wrap_studio_node(behavior_premium_worker))
    builder.add_node("cost_saving_worker", _wrap_studio_node(cost_saving_worker))
    builder.add_node("aggregate_and_write", _wrap_studio_node(aggregate_and_write_node))
    builder.add_node("verification_node", _wrap_studio_node(verification_node, append_ai_message=True))
    builder.add_node("hitl_alert_confirm", _wrap_studio_node(hitl_alert_confirm_node))
    builder.add_node("send_alert_notification", _wrap_studio_node(send_alert_notification_node, append_ai_message=True))

    builder.add_edge(START, "fetch_and_offload")
    builder.add_conditional_edges(
        "fetch_and_offload",
        fan_out_sandbox_workers,
        ["volume_price_worker", "behavior_premium_worker", "cost_saving_worker", END],
    )
    builder.add_edge("volume_price_worker", "aggregate_and_write")
    builder.add_edge("behavior_premium_worker", "aggregate_and_write")
    builder.add_edge("cost_saving_worker", "aggregate_and_write")
    builder.add_edge("aggregate_and_write", "verification_node")
    builder.add_conditional_edges(
        "verification_node",
        route_after_verification,
        {"aggregate_and_write": "aggregate_and_write", "hitl_alert_confirm": "hitl_alert_confirm", END: END},
    )
    builder.add_edge("hitl_alert_confirm", "send_alert_notification")
    builder.add_edge("send_alert_notification", END)
    return builder.compile()


def _build_studio_deep_advisor_graph():
    builder = StateGraph(BaseAgentState)
    builder.add_node(
        "deep_advisor_harness",
        _wrap_studio_node(run_deep_advisor_node, append_ai_message=True, persist_input_fields=True),
    )
    builder.add_edge(START, "deep_advisor_harness")
    builder.add_edge("deep_advisor_harness", END)
    return builder.compile()


# 5 个独立专家子图（4 个确定性业务子图 + 1 个官方 Deep Agents 开放深度顾问子图）
trip_plan_book_graph = _build_studio_trip_graph()
policy_info_graph = _build_studio_policy_graph()
expense_draft_graph = _build_studio_expense_graph()
budget_insight_graph = _build_studio_budget_graph()
deep_travel_advisor_graph = _build_studio_deep_advisor_graph()


async def _studio_intent_router_node(state: BaseAgentState) -> dict[str, Any]:
    """总入口路由节点：解析 Studio 输入 -> 注入动态上下文与偏好 -> 分发至对应业务子图。"""
    settings = get_settings()
    repo = get_repository(auto_seed=(settings.app_storage_mode == "memory"))
    ctx = get_current_tenant_context() or _default_studio_context()
    prepared = _prepare_studio_state(state)
    query = str(prepared.get("user_query") or "")

    with bind_tenant_context(ctx), bind_context_engineering(ContextEngineeringMiddleware()):
        profile = await repo.get_user_profile(ctx.tenant_id, ctx.user_id)
        tenant_depts = await repo.list_tenant_depts(ctx.tenant_id)
        dynamic_block = DynamicContextMiddleware.build_context(ctx, profile, tenant_depts).to_system_prompt_block()
        memory_block = await UserPreferenceService().format_preferences_for_prompt(ctx)

        router = ThreeTierIntentRouter()
        intent_res = await router.route(
            query=query,
            active_subgraph=state.get("active_subgraph"),
            has_pending_hitl=bool(state.get("pending_hitl")),
            dynamic_context=dynamic_block,
            memory_context=memory_block,
        )

    target = intent_res.direct_route_target
    if target not in INTENT_TO_SUBGRAPH.values():
        mapped = [INTENT_TO_SUBGRAPH[i] for i in intent_res.intents if i in INTENT_TO_SUBGRAPH]
        target = mapped[0] if mapped else "GENERAL_CHAT"

    return {
        "conversation_id": prepared["conversation_id"],
        "user_query": query,
        "effective_query": intent_res.rewritten_query or query,
        "dynamic_context": dynamic_block,
        "memory_context": memory_block,
        "intent_result": intent_res.model_dump(),
        "trip_slots": dict(intent_res.extracted_slots or {}),
        "active_subgraph": target,
        "step_count": 1,
    }


async def _studio_general_chat_node(state: BaseAgentState) -> dict[str, Any]:
    answer = (
        "您好，我是 PyTravel 企业差旅智能协同助手（LangGraph Studio 调试模式）。您可以直接输入：\n"
        "1. **行程规划与预订**：例如「下周二从上海去北京出差 3 天」\n"
        "2. **差标与天气问答**：例如「查一下我这个职级去北京的住宿差标和天气」\n"
        "3. **报销单草拟**：例如「帮我根据发票生成差旅报销草稿」\n"
        "4. **部门预算归因**：例如「分析研发部 Q4 差旅预算超支原因」"
    )
    return {
        "final_answer": answer,
        "messages": [AIMessage(content=answer)],
        "step_count": 1,
    }


def _route_from_studio_master(state: BaseAgentState) -> str:
    target = str(state.get("active_subgraph") or "")
    mapping = {
        "TripPlanAndBookSubgraph": "trip_plan_book",
        "PolicyAndInfoSubgraph": "policy_info",
        "ExpenseDraftSubgraph": "expense_draft",
        "BudgetInsightSubgraph": "budget_insight",
        "DeepTravelAdvisorSubgraph": "deep_travel_advisor",
    }
    return mapping.get(target, "general_chat")


def _build_studio_master_graph():
    builder = StateGraph(BaseAgentState)
    builder.add_node("intent_router", _studio_intent_router_node)
    builder.add_node("trip_plan_book", trip_plan_book_graph)
    builder.add_node("policy_info", policy_info_graph)
    builder.add_node("expense_draft", expense_draft_graph)
    builder.add_node("budget_insight", budget_insight_graph)
    builder.add_node("deep_travel_advisor", deep_travel_advisor_graph)
    builder.add_node("general_chat", _studio_general_chat_node)

    builder.add_edge(START, "intent_router")
    builder.add_conditional_edges(
        "intent_router",
        _route_from_studio_master,
        {
            "trip_plan_book": "trip_plan_book",
            "policy_info": "policy_info",
            "expense_draft": "expense_draft",
            "budget_insight": "budget_insight",
            "deep_travel_advisor": "deep_travel_advisor",
            "general_chat": "general_chat",
        },
    )
    builder.add_edge("trip_plan_book", END)
    builder.add_edge("policy_info", END)
    builder.add_edge("expense_draft", END)
    builder.add_edge("budget_insight", END)
    builder.add_edge("deep_travel_advisor", END)
    builder.add_edge("general_chat", END)
    return builder.compile()


# 统一主控总图（Studio 默认入口）
pytravel_master_graph = _build_studio_master_graph()
