"""
子图 5：开放式差旅与费控深度顾问（DeepTravelAdvisorSubgraph — Official LangChain Deep Agents Harness）。

架构定位（分层混合 Agent Harness — Hybrid Workflow + Deep Agent）：
  - 强资金、强合规、确定性交易链路（订票下单/OA 审批/精确差标/发票入账）继续由原有 4 条
    LangGraph 确定性状态机子图锁死安全底线；
  - 开放式、跨模块、长链路综合调研与降本方案撰写（无法预先写死 DAG 节点），交由官方
    `deepagents.create_deep_agent()` 驱动的自主 Agent Harness 闭环执行：
      1. **Task Planning (`TodoListMiddleware` -> `write_todos`)**：自主拆解调研步骤并动态追踪状态，
         同步映射回 `BaseAgentState.plan_steps` 供前端 `plan_update` SSE 实时展示；
      2. **Composite Filesystem Backend (`FilesystemMiddleware`)**：
         - `/` -> 绑定会话隔离沙箱目录（`FilesystemBackend(..., virtual_mode=True)`），
           支持 `ls / read_file / write_file / edit_file / glob / grep` 持久化沉淀调研报告与大结果卸载；
         - `/skills/` -> 只读挂载项目 `apps/agent_harness/skills/` 目录；
      3. **Progressive Skills (`SkillsMiddleware`)**：按需发现并渐进加载 `SKILL.md`，保持初始上下文精简；
      4. **Isolated Subagent Delegation (`SubAgentMiddleware` -> `task`)**：
         通过 `CompiledSubAgent` 直接挂载本项目已有的强合规确定性 LangGraph 子图：
         - `fpa-budget-specialist` -> 包装 `BudgetInsightSubgraph`（断网 Docker 沙箱精算 + 零幻觉校验 + RBAC 隔离）
         - `policy-compliance-specialist` -> 包装 `PolicyAndInfoSubgraph`（通道 A 结构化差标 + 通道 B 租户隔离 RAG + 天气）
      5. **Context Compaction & PatchToolCalls**：自动继承 `deepagents` 内置摘要压缩、断裂工具链修复与
         `AsyncPostgresSaver` 持久化 Checkpointer；
      6. **双模式运行**：
         - `LLM_MODE=openai`：接入项目配置的 `ChatOpenAI`（通义千问 / DeepSeek 等）；
         - `LLM_MODE=mock`：使用支持 `bind_tools` 的本地确定性 `BaseChatModel` 真实驱动 `create_deep_agent()`
           完整走通 `write_todos -> task(subagents) -> write_file -> final_answer` 闭环，零外部依赖可测可演示。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Annotated, Any, TypedDict

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend
from deepagents.middleware.subagents import CompiledSubAgent
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from apps.agent_harness.graphs.budget_insight import build_budget_insight_subgraph
from apps.agent_harness.graphs.policy_info import build_policy_info_subgraph
from apps.agent_harness.middlewares.context_engineering import estimate_tokens
from apps.agent_harness.middlewares.pipeline import (
    LoopDetectionGuard,
    get_current_context_engineering,
)
from apps.agent_harness.middlewares.tenant_context import bind_tenant_context, require_tenant_context
from apps.agent_harness.skills.loader import SKILLS_ROOT
from apps.agent_harness.state import BaseAgentState, TenantContext
from apps.common.config import get_settings
from apps.common.db import get_repository

DEEP_ADVISOR_SYSTEM_PROMPT = """你是 PyTravel-Harness 企业级差旅与费控深度顾问（Deep Agent Harness 主脑）。
你擅长处理跨模块、开放式的长链路差旅与费控深度调研任务（如：综合归因多部门超支根因、对照公司差旅政策排查制度漏洞、输出给管理层/CFO 的降本整改方案）。

必须严格遵守以下工作规范：
1. **先规划再执行**：收到复杂调研请求时，先调用 `write_todos` 拆解清晰的执行计划，并在关键节点更新进度；
2. **隔离委派确定性专家子图**：
   - 需要部门预算执行率、量价分解、临期溢价或降本测算数据时，必须调用 `task(subagent_type="fpa-budget-specialist", description=...)`，绝不允许口算财务数字；
   - 需要查询职级精确差标、公司制度条款或城市出行信息时，调用 `task(subagent_type="policy-compliance-specialist", description=...)`；
3. **沙箱工作区沉淀产物**：将完整的结构化调研报告通过 `write_file` 写入会话工作区（例如 `/advisory_report.md`），再向用户输出清晰精炼的执行摘要与落地建议；
4. **多租户与合规红线**：
   - 严格尊重子智能体返回的 RBAC 权限边界，绝不编造权限外部门数据；
   - 如用户同时要求直接执行订机票/酒店下单或提交报销入账，明确说明需交由强合规确定性交易子图经 HITL 人工确认后执行。
"""


class _SubagentMessagesState(TypedDict):
    """供 `deepagents.CompiledSubAgent` 使用的最小消息状态（必须包含 `messages` 键）。"""

    messages: Annotated[list[BaseMessage], add_messages]


def _extract_last_user_text(messages: list[BaseMessage]) -> str:
    for msg in reversed(messages):
        content = getattr(msg, "content", "")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("text")]
            joined = " ".join(p.strip() for p in parts if p.strip())
            if joined:
                return joined
    return ""


def _build_fpa_compiled_subagent(
    *,
    ctx: TenantContext,
    conversation_id: str,
    fiscal_year: int | None,
    fiscal_quarter: int | None,
    collector: dict[str, Any],
) -> CompiledSubAgent:
    """将确定性 `BudgetInsightSubgraph`（断网 Docker 沙箱精算 + 零幻觉校验）包装为隔离 `CompiledSubAgent`。"""
    budget_graph = build_budget_insight_subgraph(checkpointer=None)

    async def _run_budget(sub_state: _SubagentMessagesState) -> dict[str, Any]:
        task_text = _extract_last_user_text(sub_state.get("messages") or [])
        init: dict[str, Any] = {
            "conversation_id": conversation_id,
            "user_query": task_text,
            "effective_query": task_text,
            "messages": [HumanMessage(content=task_text)],
            "trip_slots": {"enable_alert_hitl": False},
        }
        if fiscal_year:
            init["budget_fiscal_year"] = fiscal_year
        if fiscal_quarter:
            init["budget_fiscal_quarter"] = fiscal_quarter

        with bind_tenant_context(ctx):
            out = await budget_graph.ainvoke(init)

        if out.get("chart_payloads"):
            collector.setdefault("chart_payloads", []).extend(out["chart_payloads"])
        if out.get("artifact_files"):
            collector.setdefault("artifact_files", []).extend(out["artifact_files"])
        if out.get("budget_allowed_depts"):
            collector["budget_allowed_depts"] = list(out["budget_allowed_depts"])
        if out.get("error_info"):
            collector["last_subagent_error"] = out["error_info"]

        summary = str(out.get("final_answer") or "预算精算子图未生成结论。")
        return {"messages": [AIMessage(content=summary)]}

    builder = StateGraph(_SubagentMessagesState)
    builder.add_node("run_fpa_budget", _run_budget)
    builder.add_edge(START, "run_fpa_budget")
    builder.add_edge("run_fpa_budget", END)

    return CompiledSubAgent(
        name="fpa-budget-specialist",
        description=(
            "隔离财务精算与预算归因专家（底层为断网 Docker 沙箱 Pandas+Decimal 精算子图 + 零幻觉勾稽校验 + RBAC 拦截）。"
            "需要任意部门预算执行率、量价拆分、临期溢价或降本测算数据时必须委派给它。"
        ),
        runnable=builder.compile(),
    )


def _build_policy_compiled_subagent(
    *,
    ctx: TenantContext,
    conversation_id: str,
) -> CompiledSubAgent:
    """将双通道 `PolicyAndInfoSubgraph`（精确结构化差标 + 租户隔离 RAG + 天气）包装为隔离 `CompiledSubAgent`。"""
    policy_graph = build_policy_info_subgraph(checkpointer=None)

    async def _run_policy(sub_state: _SubagentMessagesState) -> dict[str, Any]:
        task_text = _extract_last_user_text(sub_state.get("messages") or [])
        init: dict[str, Any] = {
            "conversation_id": conversation_id,
            "user_query": task_text,
            "effective_query": task_text,
            "messages": [HumanMessage(content=task_text)],
            "trip_slots": {},
        }
        with bind_tenant_context(ctx):
            out = await policy_graph.ainvoke(init)
        summary = str(out.get("final_answer") or "未检索到匹配的差旅制度信息。")
        return {"messages": [AIMessage(content=summary)]}

    builder = StateGraph(_SubagentMessagesState)
    builder.add_node("run_policy_info", _run_policy)
    builder.add_edge(START, "run_policy_info")
    builder.add_edge("run_policy_info", END)

    return CompiledSubAgent(
        name="policy-compliance-specialist",
        description=(
            "隔离差旅政策与差标核查专家（通道 A 结构化精确差标 + 通道 B 租户隔离 RAG 制度条款 + 目的地天气）。"
            "需要核对舱位、酒店限额、提前预订天数、审批阈值或制度漏洞时委派给它。"
        ),
        runnable=builder.compile(),
    )


def _build_enterprise_readonly_tools(
    *,
    ctx: TenantContext,
    workspace_dir: Path,
    loop_guard: LoopDetectionGuard,
) -> list[Any]:
    """构建带多租户隔离、防死循环与 4KB 大结果落盘卸载的企业只读工具。"""

    @tool("query_department_directory")
    async def query_department_directory() -> str:
        """查询当前租户的部门目录及当前用户在 RBAC 下的授权管辖部门范围。"""
        loop_guard.check_and_record("query_department_directory", {})
        repo = get_repository()
        depts = await repo.list_tenant_depts(ctx.tenant_id)
        payload = {
            "tenant_id": ctx.tenant_id,
            "user_role": ctx.role,
            "user_dept_id": ctx.dept_id,
            "managed_dept_ids": list(ctx.managed_dept_ids),
            "departments": [{"id": d["id"], "dept_name": d["dept_name"]} for d in depts],
        }
        offloaded = get_current_context_engineering().offload_if_large(
            payload, workspace_dir=workspace_dir, prefix="dept_dir"
        )
        return json.dumps(offloaded, ensure_ascii=False, default=str)

    @tool("query_user_travel_profile_and_trips")
    async def query_user_travel_profile_and_trips() -> str:
        """查询当前用户的职级档案、长期偏好以及近期差旅行程记录摘要。"""
        loop_guard.check_and_record("query_user_travel_profile_and_trips", {})
        repo = get_repository()
        profile = await repo.get_user_profile(ctx.tenant_id, ctx.user_id)
        prefs = await repo.list_user_preferences(ctx.tenant_id, ctx.user_id)
        trips = await repo.list_user_trips(ctx.tenant_id, ctx.user_id)
        payload = {
            "user_id": ctx.user_id,
            "rank_level": ctx.rank_level,
            "role": ctx.role,
            "home_city": (profile or {}).get("home_city", "上海"),
            "preferences": {p["pref_key"]: p["pref_value"] for p in prefs},
            "recent_trips": [
                {
                    "order_no": t.get("order_no"),
                    "dest_city": t.get("dest_city"),
                    "start_date": t.get("start_date"),
                    "end_date": t.get("end_date"),
                    "status": t.get("status"),
                }
                for t in trips[:10]
            ],
        }
        offloaded = get_current_context_engineering().offload_if_large(
            payload, workspace_dir=workspace_dir, prefix="user_profile"
        )
        return json.dumps(offloaded, ensure_ascii=False, default=str)

    return [query_department_directory, query_user_travel_profile_and_trips]


class _DeterministicDeepAdvisorChatModel(BaseChatModel):
    """
    离线 Mock 模式专用的确定性 ChatModel（支持原生 `bind_tools`）。

    关键设计价值：
      即便在 `LLM_MODE=mock`（无云端 API Key）的本地单测/离线演示环境下，
      仍会**真实驱动官方 `create_deep_agent()` 内部完整图循环**，依次真实触发：
        1. `write_todos`（TodoListMiddleware 显式规划任务）；
        2. `task(subagent_type="fpa-budget-specialist")` + `task(subagent_type="policy-compliance-specialist")`
           （SubAgentMiddleware 派生隔离上下文子图）；
        3. `write_file`（FilesystemMiddleware 落盘深度研报至会话隔离沙箱）+ 更新 todos 为 completed；
        4. 输出整合真实子图核验数据的最终管理层深度报告。
    """

    report_path: str = "/advisory_report.md"

    @property
    def _llm_type(self) -> str:
        return "pytravel-deterministic-deep-advisor"

    def bind_tools(self, tools: Any, **kwargs: Any) -> _DeterministicDeepAdvisorChatModel:
        return self

    def _build_next_message(self, messages: list[BaseMessage]) -> AIMessage:
        user_query = ""
        for msg in messages:
            if isinstance(msg, HumanMessage):
                user_query = str(msg.content or "")
                break

        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        called_names = {str(getattr(m, "name", "") or "") for m in tool_msgs}
        task_results = [str(m.content) for m in tool_msgs if getattr(m, "name", "") == "task"]

        # 阶段 1：调用 write_todos 建立显式任务规划，并读取组织目录确认权限范围
        if "write_todos" not in called_names:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"call_todos_{uuid.uuid4().hex[:8]}",
                        "name": "write_todos",
                        "args": {
                            "todos": [
                                {"content": "确认当前用户租户权限与部门目录范围", "status": "in_progress"},
                                {"content": "委派 fpa-budget-specialist 执行沙箱量价归因与降本精算", "status": "pending"},
                                {"content": "委派 policy-compliance-specialist 核查差旅差标与制度条款", "status": "pending"},
                                {"content": "将深度研报写入会话沙箱工作区并输出执行建议", "status": "pending"},
                            ]
                        },
                    },
                    {
                        "id": f"call_dir_{uuid.uuid4().hex[:8]}",
                        "name": "query_department_directory",
                        "args": {},
                    },
                ],
            )

        # 阶段 2：并行委派 2 个隔离 CompiledSubAgent（精算子图 + 差标制度子图）
        if not task_results:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"call_fpa_{uuid.uuid4().hex[:8]}",
                        "name": "task",
                        "args": {
                            "subagent_type": "fpa-budget-specialist",
                            "description": user_query or "请执行当前授权部门的差旅预算执行与超支归因精算。",
                        },
                    },
                    {
                        "id": f"call_policy_{uuid.uuid4().hex[:8]}",
                        "name": "task",
                        "args": {
                            "subagent_type": "policy-compliance-specialist",
                            "description": f"请结合以下调研目标核查相关职级差标、提前预订要求及制度条款：{user_query}",
                        },
                    },
                ],
            )

        # 阶段 3：将融合两个专家子智能体核验结果的完整报告写入会话工作区，并标记全部 Todo 完成
        if "write_file" not in called_names:
            fpa_section = task_results[0] if len(task_results) >= 1 else "暂无预算精算数据。"
            policy_section = task_results[1] if len(task_results) >= 2 else "暂无差旅政策核查结果。"
            report_md = (
                f"# PyTravel Deep Agent 差旅与费控深度调研报告\n\n"
                f"## 一、调研目标\n{user_query}\n\n"
                f"## 二、隔离精算子智能体结论（fpa-budget-specialist · 沙箱零幻觉核验）\n{fpa_section}\n\n"
                f"## 三、差旅政策与合规核查结论（policy-compliance-specialist · 双通道检索）\n{policy_section}\n\n"
                f"## 四、管理层落地整改建议\n"
                f"1. **事前硬控（临期预订治理）**：对未满足公司提前预订天数要求的机票订单启用 OA 升级审批与原因必填，压缩临期溢价支出；\n"
                f"2. **高频城市协议价覆盖**：针对差旅高频一线/二线城市扩充企业协议酒店池，并将默认推荐排序优先匹配合规协议价；\n"
                f"3. **分权闭环执行**：后续涉及具体员工行程预订、OA 审批与 ERP 报销入账时，交由对应强合规确定性业务子图在 HITL 人工确认下执行。\n"
            )
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"call_write_{uuid.uuid4().hex[:8]}",
                        "name": "write_file",
                        "args": {
                            "file_path": self.report_path,
                            "content": report_md,
                        },
                    },
                    {
                        "id": f"call_todos_done_{uuid.uuid4().hex[:8]}",
                        "name": "write_todos",
                        "args": {
                            "todos": [
                                {"content": "确认当前用户租户权限与部门目录范围", "status": "completed"},
                                {"content": "委派 fpa-budget-specialist 执行沙箱量价归因与降本精算", "status": "completed"},
                                {"content": "委派 policy-compliance-specialist 核查差旅差标与制度条款", "status": "completed"},
                                {"content": "将深度研报写入会话沙箱工作区并输出执行建议", "status": "completed"},
                            ]
                        },
                    },
                ],
            )

        # 阶段 4：返回精炼高价值最终回复，保留真实子图核验结果与落盘工件句柄
        fpa_section = task_results[0] if len(task_results) >= 1 else ""
        policy_section = task_results[1] if len(task_results) >= 2 else ""
        final_text = (
            "### 企业差旅与费控深度调研方案（Deep Agent Harness）\n\n"
            "> 本次深度调研由官方 **LangChain Deep Agents** 自主规划驱动，已隔离委派 **财务沙箱精算子图** 与 **双通道政策核查子图** 完成交叉验证，"
            f"完整研报已沉淀至会话沙箱工作区 `{self.report_path}`。\n\n"
            f"#### 1. 预算执行与超支归因核验（沙箱零幻觉数据）\n{fpa_section}\n\n"
            f"#### 2. 差旅制度与差标对照（双通道精准检索）\n{policy_section}\n\n"
            "#### 3. 可落地降本与风控整改路线\n"
            "- **临期溢价治理**：将提前预订要求与 OA 审批门槛联动，非紧急出差强制提前预订；\n"
            "- **协议价与职级差标对齐**：在高频出差城市优先锁定协议酒店与合规经济舱/二等座；\n"
            "- **执行安全边界**：如后续需要实际预订机酒、发送部门预警或生成 ERP 报销草稿，将无缝移交对应强合规确定性子图并触发 HITL 人工确认。"
        )
        return AIMessage(content=final_text)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._build_next_message(messages))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._build_next_message(messages))])


def _build_deep_advisor_model(report_path: str) -> BaseChatModel:
    settings = get_settings()
    if settings.llm_mode == "openai" and settings.openai_api_key:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.llm_main_model,
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            temperature=0.1,
        )
    return _DeterministicDeepAdvisorChatModel(report_path=report_path)


def _create_session_deep_agent(
    *,
    ctx: TenantContext,
    conversation_id: str,
    workspace_dir: Path,
    fiscal_year: int | None,
    fiscal_quarter: int | None,
    dynamic_context: str,
    memory_context: str,
    collector: dict[str, Any],
    checkpointer: Any = None,
):
    """为单次会话装配官方 `deepagents.create_deep_agent()` 实例。"""
    workspace_dir.mkdir(parents=True, exist_ok=True)
    report_path = f"/advisory_report_{uuid.uuid4().hex[:8]}.md"

    backend = CompositeBackend(
        default=FilesystemBackend(root_dir=workspace_dir, virtual_mode=True),
        routes={"/skills/": FilesystemBackend(root_dir=SKILLS_ROOT, virtual_mode=True)},
    )
    loop_guard = LoopDetectionGuard(max_identical_calls=4)
    tools = _build_enterprise_readonly_tools(ctx=ctx, workspace_dir=workspace_dir, loop_guard=loop_guard)
    subagents: list[CompiledSubAgent] = [
        _build_fpa_compiled_subagent(
            ctx=ctx,
            conversation_id=conversation_id,
            fiscal_year=fiscal_year,
            fiscal_quarter=fiscal_quarter,
            collector=collector,
        ),
        _build_policy_compiled_subagent(
            ctx=ctx,
            conversation_id=conversation_id,
        ),
    ]

    sys_parts = [DEEP_ADVISOR_SYSTEM_PROMPT.strip()]
    if dynamic_context:
        sys_parts.append(dynamic_context.strip())
    if memory_context:
        sys_parts.append(memory_context.strip())

    return create_deep_agent(
        model=_build_deep_advisor_model(report_path=report_path),
        tools=tools,
        system_prompt="\n\n".join(sys_parts),
        middleware=[TodoListMiddleware()],
        subagents=subagents,
        skills=["/skills/"],
        backend=backend,
        checkpointer=checkpointer,
        name="pytravel_deep_advisor",
    )


def _todos_to_plan_steps(todos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    status_map = {"completed": "done", "in_progress": "running", "pending": "pending"}
    steps: list[dict[str, Any]] = []
    for idx, item in enumerate(todos, start=1):
        steps.append(
            {
                "id": idx,
                "title": str(item.get("content") or f"任务 {idx}"),
                "status": status_map.get(str(item.get("status") or "pending"), "pending"),
            }
        )
    return steps


async def run_deep_advisor_node(state: BaseAgentState) -> dict[str, Any]:
    """
    核心执行节点：启动官方 `create_deep_agent()` 闭环并回写结构化状态至 `BaseAgentState`。
    """
    ctx = require_tenant_context()
    settings = get_settings()
    conv_id = state["conversation_id"]
    query = state.get("effective_query") or state.get("user_query", "")

    ws_root = Path(settings.sandbox_workspace_root).resolve()
    workspace_dir = (ws_root / ctx.tenant_id / conv_id / "deep_workspace").resolve()
    if not str(workspace_dir).startswith(str(ws_root)):
        raise ValueError("非法的 Deep Agent 工作区路径")

    collector: dict[str, Any] = {"chart_payloads": [], "artifact_files": []}
    deep_agent = _create_session_deep_agent(
        ctx=ctx,
        conversation_id=conv_id,
        workspace_dir=workspace_dir,
        fiscal_year=state.get("budget_fiscal_year"),
        fiscal_quarter=state.get("budget_fiscal_quarter"),
        dynamic_context=str(state.get("dynamic_context") or ""),
        memory_context=str(state.get("memory_context") or ""),
        collector=collector,
        checkpointer=None,
    )

    user_prompt = query
    if state.get("rolling_summary"):
        user_prompt = f"历史对话摘要：{state['rolling_summary']}\n\n当前调研请求：{query}"

    result = await deep_agent.ainvoke(
        {"messages": [HumanMessage(content=user_prompt)]},
        config={"recursion_limit": 30},
    )

    out_messages = result.get("messages") or []
    final_answer = ""
    for msg in reversed(out_messages):
        if isinstance(msg, AIMessage) and isinstance(msg.content, str) and msg.content.strip():
            final_answer = msg.content.strip()
            break
    if not final_answer:
        final_answer = "Deep Agent 深度调研已完成，但未生成文本结论。"

    raw_todos = list(result.get("todos") or [])
    plan_steps = _todos_to_plan_steps(raw_todos)

    workspace_files: list[str] = []
    artifact_files = list(collector.get("artifact_files") or [])
    if workspace_dir.exists():
        for fp in sorted(workspace_dir.rglob("*")):
            if fp.is_file():
                rel = "/" + fp.relative_to(workspace_dir).as_posix()
                workspace_files.append(rel)
                artifact_files.append(
                    {
                        "artifact_id": f"deep_ws:{rel}",
                        "type": fp.suffix.lstrip(".") or "file",
                        "summary": f"Deep Agent 工作区产物 {rel} ({fp.stat().st_size} bytes)",
                    }
                )

    est_tokens = sum(estimate_tokens(getattr(m, "content", "")) for m in out_messages)
    get_current_context_engineering().add_and_check_budget(min(est_tokens, 6000))

    out_update: dict[str, Any] = {
        "workspace_dir": str(workspace_dir),
        "deep_todos": raw_todos,
        "deep_workspace_files": workspace_files,
        "plan_steps": plan_steps,
        "artifact_files": artifact_files,
        "chart_payloads": list(collector.get("chart_payloads") or []),
        "loaded_skills": ["deep-travel-advisory"],
        "active_subgraph": "DeepTravelAdvisorSubgraph",
        "final_answer": final_answer,
        "step_count": max(1, len(out_messages)),
        "total_tokens": max(200, est_tokens),
    }
    if collector.get("budget_allowed_depts"):
        out_update["budget_allowed_depts"] = collector["budget_allowed_depts"]
    return out_update


def build_deep_advisor_subgraph(checkpointer: Any = None):
    """编译开放式差旅与费控深度顾问子图（兼容 MasterSupervisorCoordinator 与共享 Checkpointer）。"""
    builder = StateGraph(BaseAgentState)
    builder.add_node("deep_advisor_harness", run_deep_advisor_node)
    builder.add_edge(START, "deep_advisor_harness")
    builder.add_edge("deep_advisor_harness", END)
    return builder.compile(checkpointer=checkpointer)
