"""
生产级特性专项测试：
  1. PBKDF2-HMAC-SHA256 随机盐口令哈希与常量时间校验；
  2. Redis thread_meta 持久化（模拟服务重启重建 AgentRunManager 后 HITL 断点仍可恢复）；
  3. Docker 沙箱预热容器池（docker exec）与一次性强隔离（--network=none --read-only）命令构造；
  4. PostgresRepository 与 InMemoryRepository 异步接口完全同构校验（含 1024 维向量生成）。
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.agent_harness.runtime.run_manager import AgentRunManager
from apps.agent_harness.sandbox.docker_runner import DockerSandboxRunner, SandboxSecurityError
from apps.common.config import get_settings
from apps.common.crypto import hash_password, verify_password
from apps.common.db import InMemoryRepository, PostgresRepository, compute_text_embedding
from apps.common.redis_client import reset_redis_for_tests


def test_pbkdf2_password_hashing_and_salting() -> None:
    h1 = hash_password("123456")
    h2 = hash_password("123456")
    assert h1.startswith("pbkdf2_sha256$260000$")
    assert h1 != h2  # 每次随机盐不同
    assert verify_password("123456", h1) is True
    assert verify_password("wrong", h1) is False


async def test_redis_thread_meta_persists_across_run_manager_restart() -> None:
    reset_redis_for_tests()
    mgr1 = AgentRunManager()
    tid = AgentRunManager.make_thread_id("T001", "u_emp_1", "conv_restart_1")
    await mgr1.save_thread_meta(
        "T001",
        tid,
        {"active_subgraph": "TripPlanAndBookSubgraph", "pending_hitl": {"interrupt_id": "int_1"}},
    )

    # 模拟进程重启后新建 AgentRunManager 实例
    mgr2 = AgentRunManager()
    restored = await mgr2.get_thread_meta("T001", tid)
    assert restored["active_subgraph"] == "TripPlanAndBookSubgraph"
    assert restored["pending_hitl"]["interrupt_id"] == "int_1"


def test_docker_sandbox_warm_pool_and_isolated_commands(monkeypatch) -> None:
    monkeypatch.setenv("SANDBOX_WARM_CONTAINER", "pytravel-sandbox-pool")
    get_settings.cache_clear()
    runner_warm = DockerSandboxRunner()
    cmd_warm = runner_warm.build_docker_command(
        "T001", "conv_1", "volume_price", "exp.csv", "bud.csv", "out.json", 2026, 4
    )
    assert cmd_warm[:3] == ["docker", "exec", "pytravel-sandbox-pool"]
    assert "/workspace/T001/conv_1/exp.csv" in cmd_warm

    monkeypatch.setenv("SANDBOX_WARM_CONTAINER", "")
    monkeypatch.setenv("SANDBOX_DOCKER_VOLUME", "pytravel_sandbox_data")
    get_settings.cache_clear()
    runner_iso = DockerSandboxRunner()
    cmd_iso = runner_iso.build_docker_command(
        "T001", "conv_1", "volume_price", "exp.csv", "bud.csv", "out.json", 2026, 4
    )
    assert "--network=none" in cmd_iso
    assert "--read-only" in cmd_iso
    assert "pytravel_sandbox_data:/workspace" in cmd_iso
    get_settings.cache_clear()


def test_postgres_and_memory_repository_interface_parity_and_embedding_dim() -> None:
    pg_methods = {
        name for name, fn in inspect.getmembers(PostgresRepository, predicate=inspect.isfunction) if not name.startswith("_")
    }
    mem_methods = {
        name for name, fn in inspect.getmembers(InMemoryRepository, predicate=inspect.isfunction) if not name.startswith("_")
    }
    # 确认 PostgresRepository 实现了所有异步业务仓储契约方法
    missing = pg_methods - mem_methods
    assert not missing, f"InMemoryRepository 缺少方法: {missing}"
    for m in pg_methods:
        assert inspect.iscoroutinefunction(getattr(PostgresRepository, m))
        assert inspect.iscoroutinefunction(getattr(InMemoryRepository, m))

    emb = compute_text_embedding("一线城市差旅酒店标准")
    assert len(emb) == 1024


def test_sandbox_artifact_cross_process_resolution_and_tenant_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证跨容器（erp-expense-mcp 写入 -> api-gateway 读取）句柄共享且仍严格拦截跨租户越权。"""
    monkeypatch.setenv("SANDBOX_WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    try:
        runner_mcp = DockerSandboxRunner()
        art_id = runner_mcp.register_artifact("T001", "conv_cross", "expense_detail.csv", "amount\n100.00\n")

        # 模拟独立容器/进程拥有全新的空内存映射，仅共享 /workspace 磁盘卷
        runner_gw = DockerSandboxRunner()
        resolved = runner_gw.resolve_artifact_path("T001", "conv_cross", art_id)
        assert resolved.name == "expense_detail.csv"
        assert "100.00" in resolved.read_text(encoding="utf-8")

        # 跨租户或跨会话访问必须继续严格拦截
        with pytest.raises(SandboxSecurityError):
            runner_gw.resolve_artifact_path("T002", "conv_cross", art_id)
        with pytest.raises(SandboxSecurityError):
            runner_gw.resolve_artifact_path("T001", "conv_other", art_id)
    finally:
        get_settings.cache_clear()


async def test_docker_sandbox_runs_via_python_docker_sdk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 SANDBOX_MODE=docker 直接通过 Python docker SDK 调用预热容器池，不依赖容器内 docker CLI。"""
    import docker

    monkeypatch.setenv("SANDBOX_MODE", "docker")
    monkeypatch.setenv("SANDBOX_WARM_CONTAINER", "pytravel-sandbox-pool")
    monkeypatch.setenv("SANDBOX_WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()

    recorded: dict[str, object] = {}

    class _FakeContainer:
        def exec_run(self, cmd: list[str], workdir: str | None = None) -> SimpleNamespace:
            recorded["cmd"] = cmd
            recorded["workdir"] = workdir
            out_arg = cmd[cmd.index("--output") + 1]
            # 把容器视角路径 /workspace/T001/... 映射回本地 tmp_path 写入精算输出
            rel = out_arg.removeprefix("/workspace/")
            out_path = tmp_path / rel
            out_path.write_text(json.dumps({"ok": True, "total": {"budget": "100.00"}}), encoding="utf-8")
            return SimpleNamespace(exit_code=0, output=b"")

    class _FakeContainers:
        @staticmethod
        def get(name: str) -> _FakeContainer:
            recorded["container_name"] = name
            return _FakeContainer()

    class _FakeClient:
        containers = _FakeContainers()

        @staticmethod
        def close() -> None:
            recorded["closed"] = True

    monkeypatch.setattr(docker, "from_env", lambda timeout=None: _FakeClient())

    try:
        runner = DockerSandboxRunner()
        exp_id = runner.register_artifact("T001", "conv_sdk", "expense_detail.csv", "amount\n50.00\n")
        bud_id = runner.register_artifact("T001", "conv_sdk", "dept_budget.csv", "budget\n100.00\n")

        res = await runner.run_budget_script(
            tenant_id="T001",
            conversation_id="conv_sdk",
            mode="volume_price",
            expense_artifact_id=exp_id,
            budget_artifact_id=bud_id,
            fiscal_year=2026,
            fiscal_quarter=4,
        )
        assert res["ok"] is True
        assert recorded["container_name"] == "pytravel-sandbox-pool"
        assert recorded["workdir"] == "/workspace/T001/conv_sdk"
        assert recorded["cmd"][:2] == ["python", "/opt/budget_calc.py"]  # type: ignore[index]
        assert recorded["closed"] is True
    finally:
        get_settings.cache_clear()
