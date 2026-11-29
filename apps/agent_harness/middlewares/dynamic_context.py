"""
动态运行态上下文注入与自然语言相对时间解析中间件（DynamicContextMiddleware）。

对应优化方案 B2：
  - 消除子图内部硬编码基准日期（如 `2026-12-15`）与硬编码财年财季（如 `2026 Q4`）；
  - 基于东八区实时时间（使用固定偏移 timezone(timedelta(hours=8))，兼容无 tzdata 的 Windows 环境），
    结合数据库用户档案与部门组织树，统一构建系统 Prompt 环境块与相对日期解析。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from apps.agent_harness.state import TenantContext

SHANGHAI_TZ = timezone(timedelta(hours=8))
_WEEKDAY_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_CN_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_CN_NUM_MAP = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def get_shanghai_today() -> date:
    """获取东八区当前真实日期。"""
    return datetime.now(SHANGHAI_TZ).date()


def current_fiscal_quarter(d: date) -> tuple[int, int]:
    """根据日期计算所属财年与财季 (year, 1..4)。"""
    return d.year, (d.month - 1) // 3 + 1


def parse_relative_trip_dates(
    query: str,
    today: date | None = None,
    default_days: int = 3,
) -> tuple[date, date, int]:
    """
    基于真实日期解析行程出发日与天数：
      - 支持 `YYYY-MM-DD` / `YYYY年M月D日` / `M月D日`
      - 支持 `今天` / `明天` / `后天` / `大后天`
      - 支持 `下周[一二三四五六日天]` / `本周[一..日]` / `周[一..日]` / `下周`
    """
    ref = today or get_shanghai_today()

    days = default_days
    dm = re.search(r"(\d+)\s*[天晚]", query)
    if dm:
        days = max(1, min(14, int(dm.group(1))))
    else:
        cn_dm = re.search(r"([一二两三四五六七八九十])\s*[天晚]", query)
        if cn_dm:
            days = max(1, min(14, _CN_NUM_MAP.get(cn_dm.group(1), default_days)))

    start_d: date | None = None

    iso_m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})[日号]?", query)
    if iso_m:
        try:
            start_d = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        except ValueError:
            start_d = None

    if start_d is None:
        md_m = re.search(r"(\d{1,2})月(\d{1,2})[日号]", query)
        if md_m:
            try:
                start_d = date(ref.year, int(md_m.group(1)), int(md_m.group(2)))
            except ValueError:
                start_d = None

    if start_d is None:
        next_wd_m = re.search(r"下周([一二三四五六日天])", query)
        this_wd_m = re.search(r"(?:这|本)?周([一二三四五六日天])", query)
        if next_wd_m:
            target_wd = _CN_WEEKDAY_MAP[next_wd_m.group(1)]
            days_to_next_monday = 7 - ref.weekday()
            start_d = ref + timedelta(days=days_to_next_monday + target_wd)
        elif "下周" in query:
            days_to_next_monday = 7 - ref.weekday()
            start_d = ref + timedelta(days=days_to_next_monday + 1)
        elif this_wd_m:
            target_wd = _CN_WEEKDAY_MAP[this_wd_m.group(1)]
            delta = (target_wd - ref.weekday()) % 7
            start_d = ref + timedelta(days=delta if delta > 0 else 7)
        elif "大后天" in query:
            start_d = ref + timedelta(days=3)
        elif "后天" in query:
            start_d = ref + timedelta(days=2)
        elif "明天" in query:
            start_d = ref + timedelta(days=1)
        elif "今天" in query:
            start_d = ref
        else:
            start_d = ref + timedelta(days=3)

    end_d = start_d + timedelta(days=days)
    return start_d, end_d, days


def parse_fiscal_period(query: str, today: date | None = None) -> tuple[int | None, int | None]:
    """从查询文本中提取显式或相对财年与财季；未提及则返回 (None, None)。"""
    ref = today or get_shanghai_today()
    cur_y, cur_q = current_fiscal_quarter(ref)

    year: int | None = None
    ym = re.search(r"(20\d{2})\s*年?", query)
    if ym:
        year = int(ym.group(1))
    elif "今年" in query or "本年" in query:
        year = cur_y
    elif "去年" in query:
        year = cur_y - 1

    quarter: int | None = None
    qm = re.search(r"(?:Q|q)([1-4])|第([一二三四1234])季度", query)
    if qm:
        raw_q = qm.group(1) or qm.group(2)
        q_map = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
        quarter = q_map.get(raw_q)
    elif "本季度" in query or "当季" in query:
        year = year or cur_y
        quarter = cur_q
    elif "上季度" in query or "上个季度" in query:
        if cur_q == 1:
            year = year or (cur_y - 1)
            quarter = 4
        else:
            year = year or cur_y
            quarter = cur_q - 1

    return year, quarter


@dataclass(frozen=True)
class DynamicPromptContext:
    today: date
    weekday_cn: str
    fiscal_year: int
    fiscal_quarter: int
    home_city: str
    rank_level: str
    role: str
    managed_dept_ids: tuple[str, ...]
    tenant_depts_map: dict[str, str]

    def to_system_prompt_block(self) -> str:
        depts_desc = ", ".join(f"{did}:{name}" for did, name in self.tenant_depts_map.items()) or "无"
        return (
            "<runtime_context>\n"
            f"当前日期: {self.today.isoformat()} ({self.weekday_cn})\n"
            f"当前财季: {self.fiscal_year} Q{self.fiscal_quarter}\n"
            f"用户常驻城市: {self.home_city} | 职级: {self.rank_level} | 角色: {self.role}\n"
            f"管辖部门ID: {', '.join(self.managed_dept_ids) or '无'}\n"
            f"租户部门目录: {depts_desc}\n"
            "</runtime_context>"
        )


class DynamicContextMiddleware:
    """动态运行态上下文构建器。"""

    @staticmethod
    def build_context(
        ctx: TenantContext,
        profile: dict[str, Any] | None = None,
        tenant_depts: list[dict[str, Any]] | None = None,
        reference_date: date | None = None,
    ) -> DynamicPromptContext:
        today = reference_date or get_shanghai_today()
        fy, fq = current_fiscal_quarter(today)
        home_city = str(profile["home_city"]) if profile and profile.get("home_city") else "上海"
        depts_map = {str(d["id"]): str(d["dept_name"]) for d in (tenant_depts or [])}
        return DynamicPromptContext(
            today=today,
            weekday_cn=_WEEKDAY_CN[today.weekday()],
            fiscal_year=fy,
            fiscal_quarter=fq,
            home_city=home_city,
            rank_level=ctx.rank_level,
            role=ctx.role,
            managed_dept_ids=ctx.managed_dept_ids,
            tenant_depts_map=depts_map,
        )
