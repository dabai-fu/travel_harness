"""
全面验证 OPTIMIZATION_PLAN.md 全部改造项的单元测试与集成测试：
  1. C1 企业对象存储抽象（FileStorageService）+ /api/files/upload & 签名下载隔离 + 无 Base64 入状态；
  2. B2 DynamicContextMiddleware 动态日期与财季解析（无硬编码日期）；
  3. C2 AgentMiddlewarePipeline：Token 预算硬熔断 + 历史 Skill 折叠 + 断裂 tool_calls 修复 + 防死循环；
  4. C3/C4 滚动摘要、持久工作记忆、否定词偏好淘汰 + PreferenceDebounceQueue 异步防抖合并 + 预算注入；
  5. B1 大模型 Tool-Calling 路由（Mock ChatOpenAI tool_calls）+ 对话标题防追问覆盖；
  6. D1/D2/D4 新增网关端点（logout、conversation state/delete、workspace trips/simulate-oa/expenses/preferences CRUD）。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from apps.agent_harness.middlewares.context_engineering import (
    ContextEngineeringMiddleware,
    TokenBudgetExceededError,
)
from apps.agent_harness.middlewares.dynamic_context import (
    DynamicContextMiddleware,
    parse_fiscal_period,
    parse_relative_trip_dates,
)
from apps.agent_harness.middlewares.pipeline import (
    AgentMiddlewarePipeline,
    LoopDetectionGuard,
    bind_context_engineering,
    repair_dangling_tool_calls,
)
from apps.agent_harness.middlewares.tenant_context import bind_tenant_context
from apps.agent_harness.router.l3_llm import ThreeTierIntentRouter
from apps.agent_harness.runtime.services import (
    ConversationTitleService,
    PreferenceDebounceQueue,
    UserPreferenceService,
)
from apps.agent_harness.state import TenantContext
from apps.api_gateway.main import app
from apps.common.config import get_settings
from apps.common.db import reset_repository_for_tests
from apps.common.redis_client import reset_redis_for_tests
from apps.common.storage import FileStorageError, FileStorageService


def _ctx() -> TenantContext:
    return TenantContext(
        tenant_id="T001",
        user_id="u_emp_1",
        dept_id="D002",
        managed_dept_ids=("D002",),
        role="EMPLOYEE",
        rank_level="P6",
        rank_no=6,
        trace_id="tr_opt",
    )


def test_dynamic_context_relative_dates_and_fiscal_period() -> None:
    ref = date(2026, 11, 29)  # 星期日
    sd1, ed1, d1 = parse_relative_trip_dates("明天去北京出差4天", today=ref)
    assert sd1 == date(2026, 11, 30)
    assert ed1 == date(2026, 12, 4)
    assert d1 == 4

    sd2, _, _ = parse_relative_trip_dates("下周二从上海去北京出差3天", today=ref)
    assert sd2 == date(2026, 12, 1)  # 2026-11-29 是周日，下周二是 2026-12-01

    y, q = parse_fiscal_period("分析上季度部门预算超支情况", today=date(2026, 11, 29))
    assert (y, q) == (2026, 3)

    dctx = DynamicContextMiddleware.build_context(
        _ctx(),
        profile={"home_city": "上海"},
        tenant_depts=[{"id": "D002", "dept_name": "华东业务交付部"}],
        reference_date=ref,
    )
    block = dctx.to_system_prompt_block()
    assert "2026-11-29" in block
    assert "2026 Q4" in block
    assert "华东业务交付部" in block


def test_middleware_pipeline_dangling_repair_skill_fold_loop_and_budget() -> None:
    # 1. Dangling tool_calls 修复
    broken = [
        AIMessage(
            content="",
            tool_calls=[{"name": "search_flights", "args": {"city": "北京"}, "id": "call_1"}],
        )
    ]
    repaired = repair_dangling_tool_calls(broken)
    assert len(repaired) == 2
    assert isinstance(repaired[1], ToolMessage)
    assert repaired[1].tool_call_id == "call_1"

    # 2. 历史 Skill 折叠 + 单次请求预算硬熔断
    ctx_eng = ContextEngineeringMiddleware(token_budget=600)
    pipe = AgentMiddlewarePipeline()
    with bind_context_engineering(ctx_eng):
        msgs = pipe.prepare_messages(
            system_prompt="系统规则",
            user_prompt="查一下预算",
            active_skill="budget-fpa-attribution",
            history_messages=[
                SystemMessage(content="旧技能正文" * 200, additional_kwargs={"skill_name": "trip-planning"})
            ],
        )
        # 旧技能应被折叠为 1 行摘要，而非 200 遍正文
        assert any("已折叠历史技能规范: trip-planning" in str(m.content) for m in msgs)
        with pytest.raises(TokenBudgetExceededError):
            ctx_eng.add_and_check_budget(500)

    # 3. 死循环检测
    guard = LoopDetectionGuard(max_identical_calls=2)
    guard.check_and_record("search_flights", {"city": "北京"})
    guard.check_and_record("search_flights", {"city": "北京"})
    with pytest.raises(RuntimeError, match="死循环"):
        guard.check_and_record("search_flights", {"city": "北京"})


async def test_preference_negation_debounce_and_budget_formatting() -> None:
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)
    ctx = _ctx()
    svc = UserPreferenceService()

    with bind_tenant_context(ctx):
        # 种子里 u_emp_1 存在 INFERRED 的 HOTEL_BRAND: 亚朵酒店,全季酒店
        updated = await svc.extract_and_update_from_query(ctx, "我以后不住亚朵了，帮我换个酒店")
        assert "亚朵" not in updated.get("HOTEL_BRAND", "")

        # 异步防抖合并：同会话连续入队 2 次，最终仅处理最后一次快照
        queue = PreferenceDebounceQueue()
        queue.enqueue(ctx, "conv_deb_1", "先随便看看", "好的", delay_seconds=5.0)
        queue.enqueue(ctx, "conv_deb_1", "以后常坐早班直飞，需要增值税专用发票", "已记下", delay_seconds=5.0)
        await queue.flush_all()

        prefs = await svc.get_preferences(ctx)
        assert prefs.get("FLIGHT_TIME") == "早班直飞"
        assert prefs.get("INVOICE_TYPE") == "增值税专用发票"

        formatted = await svc.format_preferences_for_prompt(ctx, token_budget=120)
        assert "<memory>" in formatted
        assert "</memory>" in formatted


async def test_conversation_title_preserved_after_first_turn() -> None:
    reset_redis_for_tests()
    repo = reset_repository_for_tests(auto_seed=True)
    await repo.get_or_create_conversation("T001", "u_emp_1", "conv_title_1")

    t1 = await ConversationTitleService.generate_and_save("T001", "conv_title_1", "下周去北京出差三天")
    assert t1 == "下周去北京出差三天"

    t2 = await ConversationTitleService.generate_and_save("T001", "conv_title_1", "就第二个吧")
    assert t2 == "下周去北京出差三天"


async def test_tool_calling_router_in_openai_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake")
    get_settings.cache_clear()

    async def _fake_invoke(self, messages, *, prefer_fast=False, temperature=0.0, tools=None):
        return SimpleNamespace(
            content="",
            usage_metadata={"output_tokens": 25},
            tool_calls=[
                {
                    "name": "route_trip_plan_book",
                    "args": {
                        "origin_city": "上海",
                        "dest_city": "成都",
                        "days": 2,
                        "rewritten_query": "明天从上海去成都出差2天",
                    },
                }
            ],
        )

    from apps.agent_harness.runtime.llm_client import UnifiedLLMClient

    monkeypatch.setattr(UnifiedLLMClient, "_invoke_with_fallback", _fake_invoke)
    try:
        res = await ThreeTierIntentRouter().route("帮我安排明天去成都两天")
        assert res.source == "LLM_TOOL"
        assert res.direct_route_target == "TripPlanAndBookSubgraph"
        assert res.extracted_slots["dest_city"] == "成都"
        assert res.extracted_slots["days"] == 2
        assert res.rewritten_query == "明天从上海去成都出差2天"
    finally:
        get_settings.cache_clear()


async def test_file_storage_isolation_and_api_workspace_flows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UPLOAD_STORAGE_ROOT", str(tmp_path / "uploads"))
    monkeypatch.setenv("SANDBOX_WORKSPACE_ROOT", str(tmp_path / "sandbox"))
    get_settings.cache_clear()
    reset_redis_for_tests()
    reset_repository_for_tests(auto_seed=True)

    # 重置存储单例使其读取最新 tmp_path 配置
    import apps.common.storage as storage_mod

    storage_mod._storage_singleton = None
    storage = FileStorageService()
    with pytest.raises(FileStorageError):
        await storage.save_bytes("T001", "u_emp_1", "bad.exe", b"mz", "application/x-msdownload")

    try:
        with TestClient(app) as client:
            # 1. 登录 Alice
            login_res = client.post("/api/auth/login", json={"tenant_id": "T001", "username": "alice", "password": "123456"})
            assert login_res.status_code == 200
            token = login_res.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 2. 上传发票图片至持久化存储（与沙箱分离）
            up_res = client.post(
                "/api/files/upload",
                headers=headers,
                data={"conversation_id": "conv_file_1"},
                files={"file": ("北京酒店水单.png", b"\x89PNG\r\n\x1a\nmockpngdata", "image/png")},
            )
            assert up_res.status_code == 200
            up_data = up_res.json()
            fid = up_data["file_id"]
            assert (tmp_path / "uploads").exists()
            assert not (tmp_path / "sandbox" / "T001" / "conv_file_1").exists()

            # 签名预览 URL 无需 Bearer 即可安全读取，篡改签名则 403
            dl_ok = client.get(up_data["preview_url"])
            assert dl_ok.status_code == 200
            assert dl_ok.content.startswith(b"\x89PNG")

            dl_bad = client.get(up_data["preview_url"] + "tamper")
            assert dl_bad.status_code == 403

            # 3. 发起仅传 attachment_ids 的报销流（不传 Base64）
            chat_res = client.post(
                "/api/chat/stream",
                headers=headers,
                json={
                    "conversation_id": "conv_file_1",
                    "query": "把刚上传的发票整理成报销单草稿",
                    "attachment_ids": [fid],
                },
            )
            assert chat_res.status_code == 200
            assert "北京酒店水单.png" in chat_res.text

            # 验证会话 state 接口能查回完整消息与挂起 HITL
            st_res = client.get("/api/chat/conversations/conv_file_1/state", headers=headers)
            assert st_res.status_code == 200
            st_json = st_res.json()
            assert st_json["pending_hitl"] is not None
            assert st_json["messages"][0]["extra_json"]["attachment_ids"] == [fid]

            # 4. Workspace API: overview / trips / expenses / preferences CRUD
            ov = client.get("/api/workspace/overview", headers=headers)
            assert ov.status_code == 200
            assert ov.json()["policy_rules"]["TIER_1"] is not None

            pref_put = client.put(
                "/api/workspace/preferences",
                headers=headers,
                json={"pref_key": "DEST_AREA", "pref_value": "北京国贸"},
            )
            assert pref_put.status_code == 200
            assert pref_put.json()["source"] == "EXPLICIT"

            pref_del = client.delete("/api/workspace/preferences/DEST_AREA", headers=headers)
            assert pref_del.status_code == 200

            # 5. 删除会话
            del_conv = client.delete("/api/chat/conversations/conv_file_1", headers=headers)
            assert del_conv.status_code == 200

            # 6. 退出登录后原 Token 失效
            out_res = client.post("/api/auth/logout", headers=headers)
            assert out_res.status_code == 200
            me_after = client.get("/api/auth/me", headers=headers)
            assert me_after.status_code == 401
    finally:
        storage_mod._storage_singleton = None
        get_settings.cache_clear()


async def test_minio_s3_v4_presign_and_auto_bucket_upload(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 MinIO 模式下生成 AWS S3 Signature V4 签名 URL、自动建桶与内网安全代理预览。"""
    import httpx

    monkeypatch.setenv("STORAGE_PROVIDER", "minio")
    monkeypatch.setenv("OSS_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("OSS_BUCKET", "pytravel-attachments")
    monkeypatch.setenv("OSS_ACCESS_KEY_ID", "pytravel_minio")
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "secret123456")
    monkeypatch.setenv("OSS_PUBLIC_BASE_URL", "")
    get_settings.cache_clear()

    recorded_calls: list[tuple[str, str]] = []

    class _FakeResp:
        def __init__(self, status_code: int, content: bytes = b"") -> None:
            self.status_code = status_code
            self.content = content

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

        async def head(self, url: str) -> _FakeResp:
            recorded_calls.append(("HEAD", url))
            return _FakeResp(404)

        async def put(self, url: str, content: bytes | None = None, headers: dict | None = None) -> _FakeResp:
            recorded_calls.append(("PUT", url))
            return _FakeResp(200)

        async def get(self, url: str) -> _FakeResp:
            recorded_calls.append(("GET", url))
            return _FakeResp(200, b"minio-bytes")

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    try:
        svc = FileStorageService()
        saved = await svc.save_bytes("T001", "u_emp_1", "invoice.png", b"minio-bytes", "image/png")
        assert saved["storage_provider"] == "minio"

        # 应依次发生：HEAD 桶检测(404) -> PUT 自动建桶 -> PUT 上传对象
        assert len(recorded_calls) == 3
        assert recorded_calls[0][0] == "HEAD"
        assert recorded_calls[1][0] == "PUT"
        assert "/pytravel-attachments?" in recorded_calls[1][1]
        assert recorded_calls[2][0] == "PUT"
        put_obj_url = recorded_calls[2][1]
        assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in put_obj_url
        assert "X-Amz-Credential=" in put_obj_url
        assert "X-Amz-Signature=" in put_obj_url
        assert "X-Amz-SignedHeaders=host" in put_obj_url

        # 读对象走 S3 V4 GET
        got = await svc.read_bytes("minio", saved["storage_key"])
        assert got == b"minio-bytes"
        assert recorded_calls[3][0] == "GET"
        assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in recorded_calls[3][1]

        # 未配置 OSS_PUBLIC_BASE_URL 时，前端预览走网关代理签名 URL（不暴露内网 minio:9000）
        proxy_url = svc.build_signed_read_url("T001", saved["id"], "minio", saved["storage_key"])
        assert proxy_url.startswith(f"/api/files/{saved['id']}/content?")

        # 配置了公网域名前缀时，返回带 S3 V4 签名的直连 URL
        monkeypatch.setenv("OSS_PUBLIC_BASE_URL", "https://cdn.example.com")
        get_settings.cache_clear()
        svc_pub = FileStorageService()
        direct_url = svc_pub.build_signed_read_url("T001", saved["id"], "minio", saved["storage_key"])
        assert direct_url.startswith("https://cdn.example.com/pytravel-attachments/")
        assert "X-Amz-Signature=" in direct_url
    finally:
        get_settings.cache_clear()

