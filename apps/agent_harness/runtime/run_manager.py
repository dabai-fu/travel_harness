"""
图执行与 SSE 连接彻底解耦的后台 Run 调度器（RunManager）。

对应优化方案 B1 / B2 / C1 / C2 / C3 / C4：
  - 绑定 Run 级 `ContextEngineeringMiddleware`（单次请求 Token 硬止损与大结果卸载全链路共享）；
  - 注入 `DynamicContextMiddleware` 真实日期/财季/组织目录 与 Token 预算内长期偏好 `<memory>`；
  - 维护会话级 `rolling_summary`（滚动摘要）与 `durable_facts`（持久工作记忆）写入 `chat_conversation.summary_json`；
  - 对话结束异步入队 `PreferenceDebounceQueue`，零延迟提炼并淘汰长期偏好；
  - 仅透传 `attachment_ids`（持久化对象存储句柄），绝不在 State/Checkpoint 存 Base64。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.types import Command

from apps.agent_harness.graphs.master import get_master_coordinator
from apps.agent_harness.middlewares.cluster_cancel import ClusterCancelMiddleware, RunCancelledError
from apps.agent_harness.middlewares.context_engineering import (
    ContextEngineeringMiddleware,
    TokenBudgetExceededError,
)
from apps.agent_harness.middlewares.dynamic_context import DynamicContextMiddleware
from apps.agent_harness.middlewares.langfuse_observability import (
    LangfuseObservabilityMiddleware,
    TenantQuotaExceededError,
)
from apps.agent_harness.middlewares.pipeline import bind_context_engineering
from apps.agent_harness.middlewares.stream_progress import StreamProgressMiddleware, make_stream_key
from apps.agent_harness.middlewares.tenant_context import bind_tenant_context
from apps.agent_harness.runtime.llm_client import UnifiedLLMClient
from apps.agent_harness.runtime.services import (
    ConversationTitleService,
    QuestionRecommendationService,
    UserPreferenceService,
    get_preference_queue,
)
from apps.agent_harness.state import TenantContext
from apps.common.config import get_settings
from apps.common.db import get_repository
from apps.common.redis_client import get_redis

THREAD_META_TTL_SECONDS = 86400


def _merge_durable_facts(prev: dict[str, Any], out_state: dict[str, Any]) -> dict[str, Any]:
    """从子图执行输出提取结构化工作记忆，供后续多轮追问与跨子图复用。"""
    facts = dict(prev or {})
    slots = out_state.get("trip_slots") or {}
    if slots.get("dest_city"):
        facts["last_dest_city"] = slots["dest_city"]
    if slots.get("origin_city"):
        facts["last_origin_city"] = slots["origin_city"]
    if slots.get("start_date"):
        facts["last_start_date"] = slots["start_date"]
    if slots.get("end_date"):
        facts["last_end_date"] = slots["end_date"]
    if slots.get("policy_city"):
        facts["last_policy_city"] = slots["policy_city"]
    if out_state.get("travel_order_id"):
        facts["last_travel_order_id"] = out_state["travel_order_id"]
    if out_state.get("budget_allowed_depts"):
        facts["last_budget_depts"] = out_state["budget_allowed_depts"]
    if out_state.get("budget_fiscal_year"):
        facts["last_budget_year"] = out_state["budget_fiscal_year"]
    if out_state.get("budget_fiscal_quarter"):
        facts["last_budget_quarter"] = out_state["budget_fiscal_quarter"]
    if out_state.get("expense_draft_result"):
        facts["last_expense_draft_no"] = out_state["expense_draft_result"].get("draft_no")
    return facts


class AgentRunManager:
    """
    管理会话状态（thread_id = `{tenant_id}:{user_id}:{conversation_id}`）、
    后台异步图执行、HITL 断点挂起与恢复、以及 SSE 标准事件流推送。
    """

    def __init__(self) -> None:
        self.coordinator = get_master_coordinator()
        self.cancel_mw = ClusterCancelMiddleware()
        self.obs_mw = LangfuseObservabilityMiddleware()

    @staticmethod
    def make_thread_id(tenant_id: str, user_id: str, conversation_id: str) -> str:
        """强制命名空间前缀，防止跨租户会话劫持（2.2 节）。"""
        return f"{tenant_id}:{user_id}:{conversation_id}"

    @staticmethod
    def _meta_key(tenant_id: str, thread_id: str) -> str:
        return f"pytravel:{tenant_id}:thread_meta:{thread_id}"

    async def save_thread_meta(self, tenant_id: str, thread_id: str, meta: dict[str, Any]) -> None:
        await get_redis().set(
            self._meta_key(tenant_id, thread_id),
            json.dumps(meta, ensure_ascii=False, default=str),
            ex=THREAD_META_TTL_SECONDS,
        )

    async def get_thread_meta(self, tenant_id: str, thread_id: str) -> dict[str, Any]:
        raw = await get_redis().get(self._meta_key(tenant_id, thread_id))
        return dict(json.loads(raw)) if raw else {}

    async def start_chat_run(
        self,
        ctx: TenantContext,
        conversation_id: str,
        user_query: str,
        extra_slots: dict[str, Any] | None = None,
        attachment_ids: list[str] | None = None,
    ) -> str:
        """
        启动一次异步后台对话 Run（立刻返回 thread_id，前端通过 SSE 订阅 Redis Stream）。
        """
        repo = get_repository()
        await repo.get_or_create_conversation(ctx.tenant_id, ctx.user_id, conversation_id)
        att_ids = [str(x) for x in (attachment_ids or []) if x]
        user_extra = {"attachment_ids": att_ids} if att_ids else {}
        await repo.append_message(ctx.tenant_id, conversation_id, "user", user_query, extra_json=user_extra)

        thread_id = self.make_thread_id(ctx.tenant_id, ctx.user_id, conversation_id)
        await self.cancel_mw.clear_cancel_flag(ctx.tenant_id, thread_id)
        # 清理上一轮已完成对话遗留在同一 thread_id 的 SSE Stream，防止新一轮从 0-0 重放上一轮的 message/done
        await get_redis().delete(make_stream_key(ctx.tenant_id, thread_id))

        task = asyncio.create_task(
            self._execute_run(ctx, conversation_id, thread_id, user_query, extra_slots or {}, att_ids),
            name=f"run-{conversation_id}",
        )
        self.cancel_mw.register_task(ctx.tenant_id, thread_id, task)
        return thread_id

    async def _execute_run(
        self,
        ctx: TenantContext,
        conversation_id: str,
        thread_id: str,
        user_query: str,
        extra_slots: dict[str, Any],
        attachment_ids: list[str] | None = None,
    ) -> None:
        t0 = time.perf_counter()
        stream = StreamProgressMiddleware(ctx.tenant_id, thread_id)
        repo = get_repository()
        settings = get_settings()
        ctx_eng = ContextEngineeringMiddleware()

        with bind_tenant_context(ctx), bind_context_engineering(ctx_eng):
            try:
                await self.obs_mw.check_tenant_quota(ctx.tenant_id)
                await self.cancel_mw.check_cancelled(ctx.tenant_id, thread_id)

                await ConversationTitleService.generate_and_save(ctx.tenant_id, conversation_id, user_query)

                meta = await self.get_thread_meta(ctx.tenant_id, thread_id)
                conv = await repo.get_conversation_by_tenant(ctx.tenant_id, conversation_id)
                summary_obj = dict((conv or {}).get("summary_json") or {})
                rolling_summary = str(summary_obj.get("rolling_summary") or "")
                durable_facts = dict(summary_obj.get("durable_facts") or {})

                profile = await repo.get_user_profile(ctx.tenant_id, ctx.user_id)
                tenant_depts = await repo.list_tenant_depts(ctx.tenant_id)
                dynamic_ctx = DynamicContextMiddleware.build_context(ctx, profile, tenant_depts)
                dynamic_block = dynamic_ctx.to_system_prompt_block()
                memory_block = await UserPreferenceService().format_preferences_for_prompt(ctx)

                msgs = await repo.list_messages(ctx.tenant_id, conversation_id)
                history_msgs = [f"{m['role']}: {str(m['content'])[:200]}" for m in msgs[-7:-1]]

                intent_res = await self.coordinator.route_query(
                    query=user_query,
                    active_subgraph=meta.get("active_subgraph"),
                    has_pending_hitl=bool(meta.get("pending_hitl")),
                    history_summaries=history_msgs,
                    rolling_summary=rolling_summary,
                    durable_facts=durable_facts,
                    dynamic_context=dynamic_block,
                    memory_context=memory_block,
                )
                targets = self.coordinator.resolve_target_subgraphs(intent_res)

                if not targets:
                    answer = (intent_res.direct_reply or "").strip()
                    if not answer and settings.llm_mode == "openai" and settings.openai_api_key:
                        answer = (
                            await UnifiedLLMClient().answer_general_chat(
                                user_query,
                                dynamic_context=dynamic_block,
                                memory_context=memory_block,
                                rolling_summary=rolling_summary,
                            )
                            or ""
                        )
                    if not answer:
                        answer = (
                            "您好，我是 PyTravel 企业差旅智能协同助手（LangGraph + Deep Agents 混合 Harness 架构）。我可以为您处理以下任务：\n"
                            "1. **行程规划与预订**：比价生成 4 套往返方案（最省钱 / 最省时 / 最合规 / 最舒适），并衔接 OA 审批与途牛分段下单；\n"
                            "2. **差标与出行指南**：结合您的职级精确查询舱位、住宿、餐补标准与目的地天气；\n"
                            "3. **发票识别与报销**：上传发票图片自动关联差旅单并生成 ERP 报销草稿；\n"
                            "4. **部门预算与归因**：按部门权限生成带量价拆分与图表的费控分析报告；\n"
                            "5. **开放式差旅与费控深度顾问（Deep Agent）**：自主拆解调研计划、隔离委派精算与制度专家子图，产出落盘降本整改方案。"
                        )
                    for chunk_start in range(0, len(answer), 24):
                        await stream.emit_delta("message", answer[chunk_start : chunk_start + 24])
                    await stream.flush_all()
                    await stream.emit("suggestions", {"questions": QuestionRecommendationService.recommend(None, ctx.role)})
                    saved_msg = await repo.append_message(ctx.tenant_id, conversation_id, "assistant", answer)
                    cost_ms = int((time.perf_counter() - t0) * 1000)
                    used_tok = max(60, ctx_eng.consumed_tokens)
                    await stream.emit(
                        "done",
                        {
                            "thread_id": thread_id,
                            "message_id": saved_msg["id"],
                            "usage": {"tokens": used_tok, "cost_ms": cost_ms},
                        },
                    )
                    await self.obs_mw.record_usage_and_trace(
                        ctx.tenant_id,
                        ctx.user_id,
                        ctx.trace_id,
                        "GENERAL_CHAT",
                        used_tok,
                        cost_ms,
                        {"query": user_query, "answer": answer},
                        session_id=conversation_id,
                    )
                    return

                plan_steps = [{"id": i + 1, "title": f"执行 {t}", "status": "pending"} for i, t in enumerate(targets)]
                await stream.emit("plan_update", {"tasks": plan_steps})

                combined_answers: list[str] = []
                total_tokens = 0
                last_out_state: dict[str, Any] = {}
                att_ids = list(attachment_ids or [])

                for idx, sub_name in enumerate(targets):
                    await self.cancel_mw.check_cancelled(ctx.tenant_id, thread_id)
                    plan_steps[idx]["status"] = "running"
                    await stream.emit("agent_switch", {"from": "router", "to": sub_name, "route_source": intent_res.source})
                    await stream.emit("plan_update", {"tasks": plan_steps})
                    await stream.emit("progress", {"step": f"正在运行 {sub_name}...", "status": "running"})

                    sub_thread_id = f"{thread_id}:{sub_name}"
                    config = {"configurable": {"thread_id": sub_thread_id}, "recursion_limit": 25}
                    subgraph = self.coordinator.subgraphs[sub_name]

                    merged_slots = {**dict(intent_res.extracted_slots or {}), **dict(extra_slots or {})}
                    init_state: dict[str, Any] = {
                        "conversation_id": conversation_id,
                        "user_query": user_query,
                        "effective_query": intent_res.rewritten_query or user_query,
                        "messages": [HumanMessage(content=user_query)],
                        "rolling_summary": rolling_summary,
                        "durable_facts": durable_facts,
                        "dynamic_context": dynamic_block,
                        "memory_context": memory_block,
                        "attachment_ids": att_ids,
                        "intent_result": intent_res.model_dump(),
                        "trip_slots": merged_slots,
                    }
                    if merged_slots.get("budget_fiscal_year"):
                        init_state["budget_fiscal_year"] = int(merged_slots["budget_fiscal_year"])
                    if merged_slots.get("budget_fiscal_quarter"):
                        init_state["budget_fiscal_quarter"] = int(merged_slots["budget_fiscal_quarter"])

                    out_state = await subgraph.ainvoke(init_state, config=config)
                    last_out_state = out_state
                    durable_facts = _merge_durable_facts(durable_facts, out_state)
                    snap = await subgraph.aget_state(config)
                    total_tokens += int(out_state.get("total_tokens") or 0)

                    if out_state.get("travel_options"):
                        await stream.emit("travel_cards", {"options": out_state["travel_options"]})
                    if out_state.get("chart_payloads"):
                        await stream.emit("chart_data", {"charts": out_state["chart_payloads"]})
                    if out_state.get("error_info"):
                        await stream.emit("error", out_state["error_info"])

                    if snap.next:
                        pending_hitl: dict[str, Any] = {}
                        if snap.tasks:
                            for t in snap.tasks:
                                if getattr(t, "interrupts", None):
                                    pending_hitl = dict(t.interrupts[0].value)
                                    break
                        if not pending_hitl:
                            pending_hitl = dict(out_state.get("pending_hitl") or {})

                        await repo.update_conversation_summary(
                            ctx.tenant_id,
                            conversation_id,
                            {"rolling_summary": rolling_summary, "durable_facts": durable_facts},
                        )
                        await self.save_thread_meta(
                            ctx.tenant_id,
                            thread_id,
                            {
                                "tenant_id": ctx.tenant_id,
                                "user_id": ctx.user_id,
                                "conversation_id": conversation_id,
                                "active_subgraph": sub_name,
                                "sub_thread_id": sub_thread_id,
                                "pending_hitl": pending_hitl,
                            },
                        )
                        if pending_hitl:
                            await stream.emit("hitl_form", pending_hitl)
                        await stream.emit("progress", {"step": f"{sub_name} 等待人工确认", "status": "done"})
                        await stream.emit("interrupted", {"thread_id": thread_id, "interrupt_id": pending_hitl.get("interrupt_id", "")})
                        await self.obs_mw.record_usage_and_trace(
                            ctx.tenant_id,
                            ctx.user_id,
                            ctx.trace_id,
                            f"{sub_name}.hitl_pause",
                            max(total_tokens, ctx_eng.consumed_tokens),
                            int((time.perf_counter() - t0) * 1000),
                            {"query": user_query, "answer": f"[HITL 挂起] {pending_hitl.get('title', '')}"},
                            session_id=conversation_id,
                        )
                        return

                    plan_steps[idx]["status"] = "done"
                    await stream.emit("progress", {"step": f"{sub_name} 执行完成", "status": "done"})
                    if out_state.get("plan_steps"):
                        await stream.emit("plan_update", {"tasks": out_state["plan_steps"]})
                    else:
                        await stream.emit("plan_update", {"tasks": plan_steps})
                    if out_state.get("final_answer"):
                        combined_answers.append(out_state["final_answer"])

                final_md = "\n\n---\n\n".join(combined_answers)
                for chunk_start in range(0, len(final_md), 24):
                    await stream.emit_delta("message", final_md[chunk_start : chunk_start + 24])
                await stream.flush_all()

                suggestions = QuestionRecommendationService.recommend(targets[-1], ctx.role)
                await stream.emit("suggestions", {"questions": suggestions})
                cost_ms = int((time.perf_counter() - t0) * 1000)

                saved_msg = await repo.append_message(
                    ctx.tenant_id,
                    conversation_id,
                    "assistant",
                    final_md,
                    extra_json={
                        "travel_options": last_out_state.get("travel_options"),
                        "chart_payloads": last_out_state.get("chart_payloads"),
                    },
                )
                total_tokens = max(total_tokens, ctx_eng.consumed_tokens)
                await stream.emit(
                    "done",
                    {
                        "thread_id": thread_id,
                        "message_id": saved_msg["id"],
                        "usage": {"tokens": total_tokens, "cost_ms": cost_ms},
                    },
                )

                # 更新滚动摘要与持久工作记忆
                if len(msgs) + 1 >= settings.summary_trigger_messages:
                    rolling_summary = await UnifiedLLMClient().summarize_conversation(
                        rolling_summary,
                        [*msgs, {"role": "assistant", "content": final_md}],
                    )
                await repo.update_conversation_summary(
                    ctx.tenant_id,
                    conversation_id,
                    {"rolling_summary": rolling_summary, "durable_facts": durable_facts},
                )

                # 后台防抖队列异步提炼长期偏好，零增加前台响应延迟
                get_preference_queue().enqueue(ctx, conversation_id, user_query, final_md)

                await self.obs_mw.record_usage_and_trace(
                    ctx.tenant_id,
                    ctx.user_id,
                    ctx.trace_id,
                    targets[-1],
                    total_tokens,
                    cost_ms,
                    {"query": user_query, "answer": final_md},
                    session_id=conversation_id,
                )
            except TokenBudgetExceededError as exc:
                await stream.emit("error", {"code": "TOKEN_BUDGET_EXCEEDED", "message": str(exc), "retryable": False})
            except TenantQuotaExceededError as exc:
                await stream.emit("error", {"code": "QUOTA_EXCEEDED", "message": str(exc), "retryable": False})
            except (RunCancelledError, asyncio.CancelledError):
                await stream.emit("error", {"code": "RUN_CANCELLED", "message": "任务已应您的请求停止。", "retryable": True})
            except Exception as exc:
                await stream.emit("error", {"code": "INTERNAL_ERROR", "message": f"执行异常: {exc}", "retryable": True})
            finally:
                self.cancel_mw.unregister_task(ctx.tenant_id, thread_id)

    async def resume_hitl_run(
        self,
        ctx: TenantContext,
        conversation_id: str,
        resume_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """恢复挂起的 HITL 断点（从 Redis thread_meta 与 PG Checkpointer 恢复，支持重启不丢状态）。"""
        thread_id = self.make_thread_id(ctx.tenant_id, ctx.user_id, conversation_id)
        meta = await self.get_thread_meta(ctx.tenant_id, thread_id)
        if not meta or not meta.get("active_subgraph"):
            raise ValueError(f"会话 {conversation_id} 当前没有待恢复的挂起断点")

        if meta["tenant_id"] != ctx.tenant_id or meta["user_id"] != ctx.user_id:
            raise PermissionError("跨租户或跨用户恢复会话断点被拒绝")

        sub_name = meta["active_subgraph"]
        sub_thread_id = meta["sub_thread_id"]
        subgraph = self.coordinator.subgraphs[sub_name]
        config = {"configurable": {"thread_id": sub_thread_id}, "recursion_limit": 25}
        stream = StreamProgressMiddleware(ctx.tenant_id, thread_id)
        repo = get_repository()
        ctx_eng = ContextEngineeringMiddleware()

        with bind_tenant_context(ctx), bind_context_engineering(ctx_eng):
            out_state = await subgraph.ainvoke(Command(resume=resume_payload), config=config)
            snap = await subgraph.aget_state(config)
            if snap.next:
                pending_hitl: dict[str, Any] = {}
                if snap.tasks:
                    for t in snap.tasks:
                        if getattr(t, "interrupts", None):
                            pending_hitl = dict(t.interrupts[0].value)
                            break
                if not pending_hitl:
                    pending_hitl = dict(out_state.get("pending_hitl") or {})
                meta["pending_hitl"] = pending_hitl
                await self.save_thread_meta(ctx.tenant_id, thread_id, meta)
                await stream.emit("hitl_form", pending_hitl)
                await stream.emit("interrupted", {"thread_id": thread_id, "interrupt_id": pending_hitl.get("interrupt_id", "")})
                return {"status": "interrupted", "pending_hitl": pending_hitl}

            meta["pending_hitl"] = None
            await self.save_thread_meta(ctx.tenant_id, thread_id, meta)
            final_md = out_state.get("final_answer") or "操作已确认并执行完成。"
            saved_msg = await repo.append_message(ctx.tenant_id, conversation_id, "assistant", final_md)

            conv = await repo.get_conversation_by_tenant(ctx.tenant_id, conversation_id)
            summary_obj = dict((conv or {}).get("summary_json") or {})
            updated_facts = _merge_durable_facts(dict(summary_obj.get("durable_facts") or {}), out_state)
            await repo.update_conversation_summary(
                ctx.tenant_id,
                conversation_id,
                {"rolling_summary": str(summary_obj.get("rolling_summary") or ""), "durable_facts": updated_facts},
            )

            await stream.emit("message", {"delta": final_md})
            await stream.emit(
                "done",
                {
                    "thread_id": thread_id,
                    "message_id": saved_msg["id"],
                    "usage": {"tokens": out_state.get("total_tokens", 0), "cost_ms": 120},
                },
            )
            return {"status": "completed", "message_id": saved_msg["id"], "final_answer": final_md, "state": out_state}


_run_manager_singleton: AgentRunManager | None = None


def get_run_manager() -> AgentRunManager:
    global _run_manager_singleton
    if _run_manager_singleton is None:
        _run_manager_singleton = AgentRunManager()
    return _run_manager_singleton
