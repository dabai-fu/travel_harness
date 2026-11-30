"""
官方 LangChain Deep Agents (`deepagents`) 混合 Harness 集成测试：
  1. 路由分层验证：开放式深度调研 -> `DeepTravelAdvisorSubgraph`，强合规业务仍走原有确定性子图；
  2. 官方 `create_deep_agent()` 全闭环验证：`write_todos` 规划 + `CompiledSubAgent` 隔离委派
     （`fpa-budget-specialist` 沙箱精算 & `policy-compliance-specialist` 双通道差标）+ `write_file` 沙箱落盘 + Recharts 图表回收；
  3. 多租户 RBAC 穿透验证：普通员工在 Deep Agent 内试探平行/全公司部门预算仍被严格拦截；
  4. FastAPI `/api/chat/stream` 端到端 SSE 推送（含 Deep Agent 动态 `plan_update`、`chart_data`、`message`、`done`）；
  5. LangGraph Studio 导出图 `deep_travel_advisor_graph` 可直接调用。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage

from apps.agent_harness.graphs.deep_advisor import build_deep_advisor_subgraph
from apps.agent_harness.graphs.master import MasterSupervisorCoordinator
from apps.agent_harness.graphs.studio_graphs import deep_travel_advisor_graph
from apps.agent_harness.middlewares.context_engineering import ContextEngineeringMiddleware
from apps.agent_harness.middlewares.pipeline import bind_context_engineering
from apps.agent_harness.middlewares.tenant_context import bind_tenant_context
from apps.agent_harness.router.l3_llm import ThreeTierIntentRouter
from apps.agent_harness.skills.loader import SkillLoader
from apps.agent_harness.state import TenantContext
from apps.api_gateway.main import app
from apps.common.db import reset_repository_for_tests
from apps.common.redis_client import reset_redis_for_tests


def _mgr_ctx() -> TenantContext:
    return TenantContext(
        tenant_id="T001",
        user_id="u_mgr_d1",
        dept_id="D001",
        managed_dept_ids=("D001", "D002", "D003"),
        role="DEPT_MANAGER",
        rank_level="P9",
        rank_no=9,
        trace_id="tr_deep_mgr",
    )


def _emp_ctx() -> TenantContext:
    return TenantContext(
        tenant_id="T001",
        user_id="u_emp_1",
        dept_id="D002",
        managed_dept_ids=("D002",),
        role="EMPLOYEE",
        rank_level="P6",
        rank_no=6,
        trace_id="tr_deep_emp",
    )


async def test_router_routes_open_ended_advisory_to_deep_agent_without_breaking_workflows() -> None:
    router = ThreeTierIntentRouter()

    # 开放式深度调研/整改方案 -> 官方 Deep Agents 子图
    r_deep = await router.route("深度分析2026年Q4部门预算超支并排查差旅制度漏洞，输出给CFO的降本整改方案")
    assert r_deep.intents == ["DEEP_ADVISORY"]
    assert r_deep.direct_route_target == "DeepTravelAdvisorSubgraph"

    # 原有单意图确定性链路不受影响
    r_budget = await router.route("分析华东业务交付部第四季度差旅预算超支归因")
    assert r_budget.direct_route_target == "BudgetInsightSubgraph"

    r_policy = await router.route("查询北京的差旅住宿限额和天气")
    assert r_policy.direct_route_target == "PolicyAndInfoSubgraph"

    # 技能索引包含新技能且带 description/trigger
    loader = SkillLoader()
    index_prompt = loader.get_index_prompt()
    assert "deep-travel-advisory" in index_prompt
    assert "budget-fpa-attribution" in index_prompt


async def test_deep_advisor_runs_full_deepagents_loop_with_todos_subagents_and_workspace() -> None:
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)

    coord = MasterSupervisorCoordinator()
    assert "DeepTravelAdvisorSubgraph" in coord.subgraphs
    subgraph = coord.subgraphs["DeepTravelAdvisorSubgraph"]

    ctx = _mgr_ctx()
    with bind_tenant_context(ctx), bind_context_engineering(ContextEngineeringMiddleware()):
        out = await subgraph.ainvoke(
            {
                "conversation_id": "conv_deep_mgr_1",
                "user_query": "请深度调研2026年Q4华东业务交付部预算超支原因，并结合差旅政策输出降本整改方案",
                "effective_query": "请深度调研2026年Q4华东业务交付部预算超支原因，并结合差旅政策输出降本整改方案",
                "messages": [HumanMessage(content="请深度调研2026年Q4华东业务交付部预算超支原因，并结合差旅政策输出降本整改方案")],
                "budget_fiscal_year": 2026,
                "budget_fiscal_quarter": 4,
            },
            config={"configurable": {"thread_id": "T001:u_mgr_d1:conv_deep_mgr_1:deep"}},
        )

    assert out["active_subgraph"] == "DeepTravelAdvisorSubgraph"
    assert "deep-travel-advisory" in out.get("loaded_skills", [])

    # 1. 验证官方 TodoListMiddleware 驱动了真实 write_todos 规划并全部完成
    assert len(out.get("deep_todos", [])) >= 3
    assert all(t.get("status") == "completed" for t in out["deep_todos"])
    assert len(out.get("plan_steps", [])) == len(out["deep_todos"])
    assert all(s.get("status") == "done" for s in out["plan_steps"])

    # 2. 验证 FilesystemMiddleware 真实在隔离会话沙箱落盘了深度研报
    ws_files = out.get("deep_workspace_files", [])
    assert any(f.startswith("/advisory_report_") and f.endswith(".md") for f in ws_files)
    ws_dir = Path(out["workspace_dir"])
    written_file = ws_dir / ws_files[0].lstrip("/")
    assert written_file.exists()
    written_text = written_file.read_text(encoding="utf-8")
    assert "fpa-budget-specialist" in written_text
    assert "policy-compliance-specialist" in written_text

    # 3. 验证隔离 CompiledSubAgent 返回了真实精算图表与政策依据
    assert len(out.get("chart_payloads", [])) >= 1
    assert "Deep Agent Harness" in (out.get("final_answer") or "")
    assert "差旅政策" in (out.get("final_answer") or "")


async def test_deep_advisor_preserves_rbac_isolation_for_regular_employee() -> None:
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)

    subgraph = build_deep_advisor_subgraph()
    ctx = _emp_ctx()
    with bind_tenant_context(ctx), bind_context_engineering(ContextEngineeringMiddleware()):
        out = await subgraph.ainvoke(
            {
                "conversation_id": "conv_deep_emp_rbac",
                "user_query": "请深度调研研发与交付中心(D001)2026年Q4预算超支并写一份管理层整改方案",
                "effective_query": "请深度调研研发与交付中心(D001)2026年Q4预算超支并写一份管理层整改方案",
                "messages": [HumanMessage(content="请深度调研研发与交付中心(D001)2026年Q4预算超支并写一份管理层整改方案")],
                "budget_fiscal_year": 2026,
                "budget_fiscal_quarter": 4,
            }
        )

    # 普通员工无权查看任何部门汇总预算，CompiledSubAgent 必须拦截并返回权限提示
    answer = out.get("final_answer") or ""
    assert "权限拦截" in answer
    assert out.get("chart_payloads", []) == []


def test_deep_advisor_end_to_end_sse_stream_via_gateway() -> None:
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)

    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"tenant_id": "T001", "username": "vp_rd", "password": "123456"})
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        resp = client.post(
            "/api/chat/stream",
            headers=headers,
            json={
                "conversation_id": "conv_sse_deep_1",
                "query": "深度调研2026年Q4华东业务交付部差旅预算超支原因，并结合差旅制度漏洞输出降本整改方案",
            },
        )
        assert resp.status_code == 200
        body = resp.text
        assert "event: agent_switch" in body
        assert "DeepTravelAdvisorSubgraph" in body
        assert "event: plan_update" in body
        assert "fpa-budget-specialist" in body
        assert "event: chart_data" in body
        assert "event: message" in body
        assert "event: done" in body


async def test_studio_deep_travel_advisor_graph_runs() -> None:
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)

    out = await deep_travel_advisor_graph.ainvoke(
        {"messages": [HumanMessage(content="深度调研2026年Q4部门预算超支并输出管理层降本整改方案")]}
    )
    assert out.get("active_subgraph") == "DeepTravelAdvisorSubgraph"
    assert out.get("final_answer")


def test_same_conversation_multi_turn_stream_does_not_replay_first_turn() -> None:
    """回归测试：同一 conversation_id 连续发送多轮消息，绝不可重放第 1 轮 Redis Stream 的 message/done。"""
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)

    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"tenant_id": "T001", "username": "alice", "password": "123456"})
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        conv_id = "conv_multi_turn_regression"

        # 第 1 轮：通用问答
        r1 = client.post("/api/chat/stream", headers=headers, json={"conversation_id": conv_id, "query": "你好"})
        assert r1.status_code == 200
        assert "event: done" in r1.text

        # 第 2 轮：同一会话查询差标（必须路由到 PolicyAndInfoSubgraph，不得重放第 1 轮）
        r2 = client.post(
            "/api/chat/stream",
            headers=headers,
            json={"conversation_id": conv_id, "query": "查询北京的差旅住宿限额和天气"},
        )
        assert r2.status_code == 200
        assert "PolicyAndInfoSubgraph" in r2.text
        assert "差旅政策与出行指南" in r2.text

        # 第 3 轮：同一会话行程规划（必须触发 TripPlanAndBookSubgraph 与 travel_cards）
        r3 = client.post(
            "/api/chat/stream",
            headers=headers,
            json={"conversation_id": conv_id, "query": "下周二从上海去北京出差3天，住国贸附近，帮我规划并预订"},
        )
        assert r3.status_code == 200
        assert "TripPlanAndBookSubgraph" in r3.text
        assert "event: travel_cards" in r3.text

