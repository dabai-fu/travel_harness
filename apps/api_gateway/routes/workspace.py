"""
企业差旅工作台业务数据视图路由（/api/workspace/*）。

对应优化方案 D4 & C4：
  - 差旅申请单与途牛预订分段台账查询 + 演示用一键触发 OA 审批 Webhook；
  - 报销草稿箱与持久化附件列表查询；
  - 员工个人出行偏好查看、显式新增/更新（source='EXPLICIT'）与删除；
  - 当前职级精确差旅政策标准查询。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from apps.agent_harness.runtime.run_manager import get_run_manager
from apps.agent_harness.runtime.services import UserPreferenceService
from apps.agent_harness.state import TenantContext
from apps.api_gateway.auth import build_tenant_context_for_user, get_current_tenant_context
from apps.common.db import OptimisticLockError, get_repository
from apps.common.redis_client import get_redis

router = APIRouter(prefix="/api/workspace", tags=["Workspace"])


class UpsertPreferenceRequest(BaseModel):
    pref_key: str = Field(min_length=2, max_length=64)
    pref_value: str = Field(min_length=1, max_length=256)


class SimulateOaRequest(BaseModel):
    action: str = "APPROVED"  # APPROVED / REJECTED
    conversation_id: str | None = None
    comment: str = "演示工作台主管审批操作"


@router.get("/overview")
async def workspace_overview(ctx: TenantContext = Depends(get_current_tenant_context)) -> dict[str, Any]:
    """返回当前登录用户的差旅标准、偏好数、行程单与报销草稿统计概览。"""
    repo = get_repository()
    prof = await repo.get_user_profile(ctx.tenant_id, ctx.user_id)
    rule_t1 = await repo.get_policy_rule(ctx.tenant_id, ctx.rank_no, "TIER_1")
    rule_t2 = await repo.get_policy_rule(ctx.tenant_id, ctx.rank_no, "TIER_2")
    trips = await repo.list_user_trips(ctx.tenant_id, ctx.user_id)
    expenses = await repo.list_expense_drafts(ctx.tenant_id, ctx.user_id)
    prefs = await repo.list_user_preferences(ctx.tenant_id, ctx.user_id)
    return {
        "profile": prof,
        "policy_rules": {"TIER_1": rule_t1, "TIER_2": rule_t2},
        "counts": {
            "trips": len(trips),
            "pending_trips": sum(1 for t in trips if t["status"] == "SUBMITTED"),
            "expenses": len(expenses),
            "preferences": len(prefs),
        },
    }


@router.get("/trips")
async def list_workspace_trips(
    scope: str = Query(default="mine"),
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> list[dict[str, Any]]:
    """查询本人或管辖部门的差旅单及对应的途牛分段预订回执。"""
    repo = get_repository()
    if scope == "managed" and ctx.role != "EMPLOYEE":
        orders = await repo.list_dept_travel_orders(ctx.tenant_id, ctx.managed_dept_ids)
    else:
        orders = await repo.list_user_trips(ctx.tenant_id, ctx.user_id)

    orders = orders[:30]
    if not orders:
        return []

    bookings = await repo.list_bookings(
        tenant_id=ctx.tenant_id,
        dept_ids=ctx.managed_dept_ids if (scope == "managed" and ctx.role != "EMPLOYEE") else None,
        user_id=None if (scope == "managed" and ctx.role != "EMPLOYEE") else ctx.user_id,
    )
    by_order: dict[int, list[dict[str, Any]]] = {}
    for b in bookings:
        oid = int(b["travel_order_id"])
        by_order.setdefault(oid, []).append(b)

    enriched: list[dict[str, Any]] = []
    for o in orders:
        segs = sorted(by_order.get(int(o["id"]), []), key=lambda x: x.get("segment_no", 1))
        enriched.append({**o, "bookings": segs})
    return enriched


@router.post("/trips/{order_id}/simulate-oa")
async def simulate_oa_decision(
    order_id: int,
    req: SimulateOaRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> dict[str, Any]:
    """
    演示/联调端点：模拟企业 OA 主管审批通过/驳回，走乐观锁更新 + 审批留痕，
    并在存在挂起 `wait_oa_webhook` 断点时自动唤醒图继续执行途牛实时复核与下单。
    """
    repo = get_repository()
    order = await repo.get_travel_order(ctx.tenant_id, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="差旅申请单不存在或无权限")

    if order["user_id"] != ctx.user_id and order["dept_id"] not in ctx.managed_dept_ids and ctx.role == "EMPLOYEE":
        raise HTTPException(status_code=403, detail="无权审批他人差旅单")

    action = req.action.upper()
    if action not in ("APPROVED", "REJECTED"):
        raise HTTPException(status_code=400, detail="action 仅支持 APPROVED 或 REJECTED")

    try:
        updated = await repo.update_travel_order_status(
            ctx.tenant_id,
            order_id,
            new_status=action,
            expected_version=order["version"],
        )
    except OptimisticLockError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    await repo.add_approval_record(
        ctx.tenant_id,
        order_id,
        approver_id=ctx.user_id,
        action="APPROVE" if action == "APPROVED" else "REJECT",
        comment=req.comment,
    )

    graph_res: dict[str, Any] | None = None
    target_conv = req.conversation_id
    if target_conv:
        owner_ctx = await build_tenant_context_for_user(ctx.tenant_id, str(order["user_id"]))
        mgr = get_run_manager()
        tid = mgr.make_thread_id(owner_ctx.tenant_id, owner_ctx.user_id, target_conv)
        meta = await mgr.get_thread_meta(owner_ctx.tenant_id, tid)
        pending = meta.get("pending_hitl") or {}
        if pending.get("waiting_for") == "OA_APPROVAL_WEBHOOK":
            graph_res = await mgr.resume_hitl_run(
                ctx=owner_ctx,
                conversation_id=target_conv,
                resume_payload={"action": action, "event_id": f"sim_oa_{order_id}"},
            )

    return {
        "status": "processed",
        "order": updated,
        "graph_result": graph_res,
    }


@router.get("/expenses")
async def list_workspace_expenses(ctx: TenantContext = Depends(get_current_tenant_context)) -> list[dict[str, Any]]:
    """查询当前用户的报销草稿箱。"""
    return await get_repository().list_expense_drafts(ctx.tenant_id, ctx.user_id)


@router.get("/preferences")
async def list_workspace_preferences(ctx: TenantContext = Depends(get_current_tenant_context)) -> list[dict[str, Any]]:
    """查询当前用户的显式及 AI 推断长期偏好列表。"""
    rows = await get_repository().list_user_preferences(ctx.tenant_id, ctx.user_id)
    return [
        {
            "id": r["id"],
            "pref_key": r["pref_key"],
            "pref_value": r["pref_value"],
            "source": r["source"],
            "confidence": float(r["confidence"]),
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


@router.put("/preferences")
async def upsert_workspace_preference(
    req: UpsertPreferenceRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> dict[str, Any]:
    """用户手动维护显式长期偏好（source='EXPLICIT'，受保护不被自动推断覆盖）。"""
    row = await get_repository().upsert_user_preference(
        ctx.tenant_id,
        ctx.user_id,
        req.pref_key.strip().upper(),
        req.pref_value.strip(),
        source="EXPLICIT",
        confidence=1.0,
    )
    await get_redis().delete(UserPreferenceService._cache_key(ctx.tenant_id, ctx.user_id))
    return {
        "id": row["id"],
        "pref_key": row["pref_key"],
        "pref_value": row["pref_value"],
        "source": row["source"],
        "confidence": float(row["confidence"]),
        "updated_at": row["updated_at"],
    }


@router.delete("/preferences/{pref_key}")
async def delete_workspace_preference(
    pref_key: str,
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> dict[str, str]:
    """删除指定偏好键（允许用户手动删除 EXPLICIT 或 INFERRED 偏好）。"""
    ok = await get_repository().delete_user_preference(
        ctx.tenant_id,
        ctx.user_id,
        pref_key.strip().upper(),
        allow_explicit=True,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="偏好项不存在")
    await get_redis().delete(UserPreferenceService._cache_key(ctx.tenant_id, ctx.user_id))
    return {"status": "deleted", "pref_key": pref_key.strip().upper()}
