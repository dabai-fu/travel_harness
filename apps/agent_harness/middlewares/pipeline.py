"""
统一 Agent 中间件执行管道（AgentMiddlewarePipeline）。

对应优化方案 C2（参考 DeerFlow Middleware Chain）：
  - 通过 ContextVar 在单次对话 Run 内共享 `ContextEngineeringMiddleware` 实例，
    使 Token 预算熔断、4KB 工具结果自动落盘卸载、历史 SKILL.md 折叠真正串联生效；
  - 每次调用大模型前自动经过统一管道：
      1. 修复断裂的 tool_calls / ToolMessage 链（DanglingToolCall 修复，防中断后 API 报错）；
      2. 注入 DynamicContext（真实日期/财季/角色）与 Token 预算内长期记忆 `<memory>`；
      3. 按需加载当前激活 `SKILL.md` 正文，并将历史非激活 Skill 折叠为 1 行摘要；
      4. 统计与检查单次请求 Token 预算硬熔断；
  - 提供 `LoopDetectionGuard` 防止重复同参工具调用陷入死循环。
"""

from __future__ import annotations

import contextvars
import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from apps.agent_harness.middlewares.context_engineering import (
    ContextEngineeringMiddleware,
    estimate_tokens,
)
from apps.agent_harness.skills.loader import SkillLoader

_CTX_ENG_VAR: contextvars.ContextVar[ContextEngineeringMiddleware | None] = contextvars.ContextVar(
    "pytravel_ctx_engineering",
    default=None,
)


def get_current_context_engineering() -> ContextEngineeringMiddleware:
    """获取当前 Run 绑定的 ContextEngineeringMiddleware；若未绑定则返回临时实例。"""
    mw = _CTX_ENG_VAR.get()
    if mw is None:
        mw = ContextEngineeringMiddleware()
    return mw


@contextmanager
def bind_context_engineering(mw: ContextEngineeringMiddleware) -> Iterator[ContextEngineeringMiddleware]:
    """在单次 Run 生命周期内绑定上下文工程中间件，实现全链路 Token 记账与工件注册共享。"""
    token = _CTX_ENG_VAR.set(mw)
    try:
        yield mw
    finally:
        _CTX_ENG_VAR.reset(token)


def repair_dangling_tool_calls(messages: list[BaseMessage]) -> list[BaseMessage]:
    """
    DanglingToolCall 修复器：
    若历史消息中存在带 `tool_calls` 的 AIMessage 但缺少对应的 ToolMessage（常见于用户点击取消或超时），
    自动在紧邻位置补齐占位 ToolMessage，防止大模型 API 返回 400 错误。
    """
    answered_ids = {
        str(getattr(m, "tool_call_id", ""))
        for m in messages
        if isinstance(m, ToolMessage) and getattr(m, "tool_call_id", None)
    }
    repaired: list[BaseMessage] = []
    for msg in messages:
        repaired.append(msg)
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            for tc in msg.tool_calls:
                tc_id = str(tc.get("id") or "")
                tc_name = str(tc.get("name") or "unknown_tool")
                if tc_id and tc_id not in answered_ids:
                    repaired.append(
                        ToolMessage(
                            content=f"[系统恢复] 工具 {tc_name} 上次执行被中断或取消，未产生返回结果。",
                            tool_call_id=tc_id,
                        )
                    )
                    answered_ids.add(tc_id)
    return repaired


class LoopDetectionGuard:
    """工具防死循环守卫：对 (tool_name, canonical_args_hash) 计数，超阈值立即拦截。"""

    def __init__(self, max_identical_calls: int = 3) -> None:
        self.max_identical_calls = max_identical_calls
        self._counts: Counter[str] = Counter()

    def check_and_record(self, tool_name: str, args: dict[str, Any]) -> None:
        sig_raw = f"{tool_name}|{json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)}"
        sig = hashlib.sha256(sig_raw.encode("utf-8")).hexdigest()[:16]
        self._counts[sig] += 1
        if self._counts[sig] > self.max_identical_calls:
            raise RuntimeError(
                f"检测到重复工具调用死循环: {tool_name} 连续相同参数调用超过 {self.max_identical_calls} 次"
            )


class AgentMiddlewarePipeline:
    """统一拦截并优化 LLM 输入消息、Skill 上下文、工具大结果与 Token 预算。"""

    def __init__(self, skill_loader: SkillLoader | None = None) -> None:
        self.skill_loader = skill_loader or SkillLoader()

    def prepare_messages(
        self,
        system_prompt: str,
        user_prompt: str | list[dict[str, Any]],
        active_skill: str | None = None,
        history_messages: list[BaseMessage] | None = None,
        dynamic_block: str = "",
        memory_block: str = "",
    ) -> list[BaseMessage]:
        """组装受控消息序列：修复断裂工具链 -> 注入动态上下文与记忆 -> 渐进加载/折叠 Skill -> 预扣预算检查。"""
        ctx_eng = get_current_context_engineering()
        raw_msgs: list[BaseMessage] = []

        sys_parts = [system_prompt.strip()] if system_prompt.strip() else []
        if dynamic_block:
            sys_parts.append(dynamic_block.strip())
        if memory_block:
            sys_parts.append(memory_block.strip())
        if not active_skill:
            index_prompt = self.skill_loader.get_index_prompt()
            if index_prompt:
                sys_parts.append(index_prompt)
        if sys_parts:
            raw_msgs.append(SystemMessage(content="\n\n".join(sys_parts)))

        if history_messages:
            repaired_hist = repair_dangling_tool_calls(list(history_messages))
            raw_msgs.extend(repaired_hist)

        if active_skill:
            try:
                skill_body = self.skill_loader.load_skill_body(active_skill)
                raw_msgs.append(
                    SystemMessage(
                        content=f"[激活技能规范: {active_skill}]\n{skill_body}",
                        additional_kwargs={"skill_name": active_skill},
                    )
                )
            except KeyError:
                pass

        folded_msgs = ctx_eng.fold_historical_skills(raw_msgs, active_skill_name=active_skill)
        folded_msgs.append(HumanMessage(content=user_prompt))

        est_in = sum(estimate_tokens(m.content) for m in folded_msgs)
        ctx_eng.add_and_check_budget(est_in)
        return folded_msgs

    @staticmethod
    def record_response_usage(response: Any) -> int:
        """记录大模型返回消费的 Token，并在超出单次请求硬预算时立即抛 TokenBudgetExceededError。"""
        ctx_eng = get_current_context_engineering()
        out_tokens = 0
        usage_meta = getattr(response, "usage_metadata", None)
        if isinstance(usage_meta, dict) and usage_meta.get("output_tokens"):
            out_tokens = int(usage_meta["output_tokens"])
        else:
            out_tokens = estimate_tokens(getattr(response, "content", ""))
        ctx_eng.add_and_check_budget(out_tokens)
        return out_tokens

    @staticmethod
    def process_tool_output(
        payload: Any,
        workspace_dir: Path,
        prefix: str = "tool_result",
        is_tuniu: bool = False,
    ) -> dict[str, Any]:
        """对工具返回执行去重裁剪与 >4KB 落盘卸载。"""
        ctx_eng = get_current_context_engineering()
        cleaned = ctx_eng.compress_tuniu_payload(payload) if is_tuniu and isinstance(payload, dict) else payload
        return ctx_eng.offload_if_large(cleaned, workspace_dir=workspace_dir, prefix=prefix)
