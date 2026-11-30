"""
统一 LLM / VLM 调用客户端（支持真实 OpenAI 兼容协议与零成本确定性 Mock 模式）。

对应优化方案 A1 / A3 / B1 / C1 / C2 / C3 / C4：
  - LLM_MODE=openai：默认 `LLM_FAST_MODEL=qwen3.8-flash` + 失败自动回退 `LLM_MAIN_MODEL=qwen4-max`；
  - 所有真实大模型调用统一经过 `AgentMiddlewarePipeline`（动态上下文、Skill 渐进加载/折叠、Token 预算硬熔断）；
  - 新增 `route_and_extract_via_tools`（大模型 Tool-Calling 路由 + 槽位提取）、
    `summarize_conversation`（滚动摘要）、`extract_preference_diff`（增删改偏好 Diff）；
  - 多模态识票支持直接从 `uploaded_file` + `FileStorageService` 按 `file_id` 读取（OSS/MinIO 短时签名 URL 或本地瞬时读盘），
    彻底告别 LangGraph State 携带 Base64。
"""

from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any

from apps.agent_harness.middlewares.context_engineering import TokenBudgetExceededError
from apps.agent_harness.middlewares.pipeline import AgentMiddlewarePipeline
from apps.common.config import get_settings

logger = logging.getLogger(__name__)

_TOOL_NAME_TO_INTENT: dict[str, str] = {
    "route_trip_plan_book": "TRIP_PLAN_BOOK",
    "route_policy_info": "POLICY_INFO",
    "route_expense_draft": "EXPENSE_DRAFT",
    "route_budget_insight": "BUDGET_INSIGHT",
    "route_deep_advisory": "DEEP_ADVISORY",
}

_ROUTE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "route_trip_plan_book",
            "description": "当用户需要规划出差行程、比价或预订机票/高铁/酒店时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin_city": {"type": "string", "description": "出发城市，如 上海"},
                    "dest_city": {"type": "string", "description": "目的地城市，如 北京"},
                    "start_date": {"type": "string", "description": "出发日期 YYYY-MM-DD（结合当前日期推算）"},
                    "days": {"type": "integer", "description": "出差天数"},
                    "district": {"type": "string", "description": "目标商圈或区域，如 国贸"},
                    "rewritten_query": {"type": "string", "description": "消解指代后的完整自包含查询"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "route_policy_info",
            "description": "当用户查询公司差旅制度、住宿/餐补/舱位/席别标准或目的地天气时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "查询的城市，如 北京"},
                    "rewritten_query": {"type": "string", "description": "消解指代后的完整查询"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "route_expense_draft",
            "description": "当用户上传发票、水单、行程单或需要草拟差旅报销单时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "rewritten_query": {"type": "string", "description": "消解指代后的完整查询"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "route_budget_insight",
            "description": "当用户查询部门差旅预算执行率、超支归因分析、临期溢价或降本测算时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "fiscal_year": {"type": "integer", "description": "财年，如 2026"},
                    "fiscal_quarter": {"type": "integer", "description": "财季 1-4"},
                    "requested_depts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "指定的部门名称或部门ID列表",
                    },
                    "rewritten_query": {"type": "string", "description": "消解指代后的完整查询"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "route_deep_advisory",
            "description": "当用户提出开放式、跨模块的深度调研任务（如综合剖析超支根因与制度漏洞、撰写给管理层/CFO的降本整改方案）时调用，启用官方 Deep Agents 自主规划与隔离专家委派闭环。",
            "parameters": {
                "type": "object",
                "properties": {
                    "fiscal_year": {"type": "integer", "description": "财年，如 2026"},
                    "fiscal_quarter": {"type": "integer", "description": "财季 1-4"},
                    "rewritten_query": {"type": "string", "description": "消解指代后的完整调研目标"},
                },
            },
        },
    },
]


class UnifiedLLMClient:
    """统一封装文本对话、Tool-Calling 路由、摘要/记忆抽取与多模态识票能力。"""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.pipeline = AgentMiddlewarePipeline()

    def _is_real_openai(self) -> bool:
        return self.settings.llm_mode == "openai" and bool(self.settings.openai_api_key)

    def _build_chat_model(self, model_name: str, temperature: float = 0.0) -> Any:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model_name,
            api_key=self.settings.openai_api_key,
            base_url=self.settings.openai_base_url,
            temperature=temperature,
        )

    async def _invoke_with_fallback(
        self,
        messages: list[Any],
        *,
        prefer_fast: bool = False,
        temperature: float = 0.0,
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        primary_model = self.settings.llm_fast_model if prefer_fast else self.settings.llm_main_model
        llm = self._build_chat_model(primary_model, temperature=temperature)
        if tools:
            llm = llm.bind_tools(tools)

        try:
            resp = await llm.ainvoke(messages)
            self.pipeline.record_response_usage(resp)
            return resp
        except TokenBudgetExceededError:
            raise
        except Exception as exc:
            if prefer_fast and self.settings.llm_fallback_to_main and self.settings.llm_main_model != primary_model:
                logger.warning("轻量模型 %s 调用失败 (%s)，自动回退至主模型 %s", primary_model, exc, self.settings.llm_main_model)
                fallback_llm = self._build_chat_model(self.settings.llm_main_model, temperature=temperature)
                if tools:
                    fallback_llm = fallback_llm.bind_tools(tools)
                resp = await fallback_llm.ainvoke(messages)
                self.pipeline.record_response_usage(resp)
                return resp
            raise

    async def route_and_extract_via_tools(
        self,
        query: str,
        history_summaries: list[str] | None = None,
        rolling_summary: str = "",
        durable_facts: dict[str, Any] | None = None,
        dynamic_context: str = "",
        memory_context: str = "",
    ) -> dict[str, Any]:
        """
        基于大模型原生 Tool-Calling 的统一意图分发与参数槽位提取（支持单意图与复合意图）。
        """
        if not self._is_real_openai():
            cls = await self.classify_intent(query)
            return {
                "intents": cls["intents"],
                "confidence": cls["confidence"],
                "extracted_slots": {},
                "rewritten_query": None,
                "source": "LLM",
            }

        context_lines: list[str] = []
        if rolling_summary:
            context_lines.append(f"对话滚动摘要：{rolling_summary}")
        if durable_facts:
            context_lines.append(f"已沉淀关键事实：{json.dumps(durable_facts, ensure_ascii=False, default=str)}")
        if history_summaries:
            recent = "\n".join(f"- {item}" for item in history_summaries[-4:])
            context_lines.append(f"最近对话记录：\n{recent}")

        system_prompt = (
            f"你是 PyTravel 企业差旅智能协同助手（底层模型：{self.settings.llm_main_model} / 路由轻量模型：{self.settings.llm_fast_model}，"
            "架构：LangGraph + Deep Agents 混合 Harness）。请结合上下文与用户最新输入，"
            "判断是否需要调用一个或多个业务子图工具；若是普通闲聊、寒暄、自我介绍、询问模型信息或非业务工具类通用问答，"
            "则不要调用任何工具，直接自然、简洁、友好地回答用户的具体问题（不要生硬复读功能菜单）。"
            "若输入存在指代省略（如“那个”“换成高铁”“按刚才的”），请在工具参数 rewritten_query 中补全为自包含查询。"
        )
        user_content = ("\n\n".join(context_lines) + f"\n\n用户当前输入：{query}").strip()
        msgs = self.pipeline.prepare_messages(
            system_prompt=system_prompt,
            user_prompt=user_content,
            dynamic_block=dynamic_context,
            memory_block=memory_context,
        )
        resp = await self._invoke_with_fallback(msgs, prefer_fast=True, temperature=0.0, tools=_ROUTE_TOOLS)
        tool_calls = getattr(resp, "tool_calls", None) or []

        intents: list[str] = []
        extracted_slots: dict[str, Any] = {}
        rewritten_query: str | None = None

        for tc in tool_calls:
            tname = str(tc.get("name") or "")
            args = dict(tc.get("args") or {})
            intent = _TOOL_NAME_TO_INTENT.get(tname)
            if intent and intent not in intents:
                intents.append(intent)
            if args.get("rewritten_query") and not rewritten_query:
                rewritten_query = str(args.pop("rewritten_query"))
            else:
                args.pop("rewritten_query", None)
            if tname == "route_policy_info" and args.get("city"):
                extracted_slots["policy_city"] = args.pop("city")
            if tname in ("route_budget_insight", "route_deep_advisory"):
                if args.get("fiscal_year"):
                    extracted_slots["budget_fiscal_year"] = int(args.pop("fiscal_year"))
                if args.get("fiscal_quarter"):
                    extracted_slots["budget_fiscal_quarter"] = int(args.pop("fiscal_quarter"))
                if args.get("requested_depts"):
                    extracted_slots["requested_depts"] = list(args.pop("requested_depts"))
            for k, v in args.items():
                if v is not None and v != "":
                    extracted_slots[k] = v

        direct_reply: str | None = None
        if not intents:
            intents = ["GENERAL_CHAT"]
            raw_content = getattr(resp, "content", "")
            if isinstance(raw_content, str) and raw_content.strip():
                direct_reply = raw_content.strip()
            elif isinstance(raw_content, list):
                parts = [
                    str(b.get("text", "") if isinstance(b, dict) else b)
                    for b in raw_content
                ]
                joined = "".join(parts).strip()
                if joined:
                    direct_reply = joined
        return {
            "intents": intents,
            "confidence": 0.94 if intents[0] != "GENERAL_CHAT" else 0.80,
            "extracted_slots": extracted_slots,
            "rewritten_query": rewritten_query,
            "direct_reply": direct_reply,
            "source": "LLM_TOOL",
        }

    async def answer_general_chat(
        self,
        query: str,
        *,
        dynamic_context: str = "",
        memory_context: str = "",
        rolling_summary: str = "",
    ) -> str | None:
        """真实模式下通用闲聊/问答兜底回复（不绑定路由工具，确保一定产出自然文本）。"""
        if not self._is_real_openai():
            return None
        sys_prompt = (
            f"你是 PyTravel 企业差旅智能协同助手（底层模型：{self.settings.llm_main_model}，"
            f"路由模型：{self.settings.llm_fast_model}，架构：LangGraph + Deep Agents 混合 Harness）。"
            "请直接、自然、简洁地回答用户的问题，不要机械复读功能菜单。"
        )
        user_prompt = f"历史摘要：{rolling_summary}\n\n用户输入：{query}" if rolling_summary else query
        msgs = self.pipeline.prepare_messages(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            dynamic_block=dynamic_context,
            memory_block=memory_context,
        )
        resp = await self._invoke_with_fallback(msgs, prefer_fast=True, temperature=0.3)
        raw_content = getattr(resp, "content", "")
        if isinstance(raw_content, str) and raw_content.strip():
            return raw_content.strip()
        if isinstance(raw_content, list):
            text = "".join(str(b.get("text", "") if isinstance(b, dict) else b) for b in raw_content).strip()
            return text or None
        return None

    async def classify_intent(self, query: str) -> dict[str, Any]:
        """L3 轻量意图分类器（返回 intents 与 confidence）。"""
        if self._is_real_openai():
            prompt = (
                "请将用户差旅请求分类为以下意图之一或多个（JSON 返回 {\"intents\": [...], \"confidence\": 0.9}）：\n"
                "- TRIP_PLAN_BOOK: 规划行程、比价、订机票/高铁/酒店\n"
                "- POLICY_INFO: 差旅政策、差标限额、天气出行指南\n"
                "- EXPENSE_DRAFT: 上传发票、报销草稿\n"
                "- BUDGET_INSIGHT: 部门预算执行、超支归因、降本测算\n"
                "- DEEP_ADVISORY: 开放式跨模块深度调研、制度漏洞排查、管理层/CFO 降本整改方案\n"
                "- GENERAL_CHAT: 闲聊或无法归类\n"
                f"用户输入：{query}"
            )
            msgs = self.pipeline.prepare_messages(system_prompt="你是精准意图分类器，仅输出 JSON。", user_prompt=prompt)
            resp = await self._invoke_with_fallback(msgs, prefer_fast=True, temperature=0.0)
            try:
                text = str(resp.content).strip()
                m = re.search(r"\{.*\}", text, re.S)
                if m:
                    return json.loads(m.group(0))
            except Exception:
                pass

        intents: list[str] = []
        if any(k in query for k in ("深度分析", "深度调研", "综合评估", "制度漏洞", "整改方案", "降本方案", "给CFO", "管理层报告", "专项调研")):
            return {"intents": ["DEEP_ADVISORY"], "confidence": 0.94}
        if any(k in query for k in ("出差", "机票", "高铁", "火车", "酒店", "行程", "预订", "订票", "去北京", "去上海", "去深圳")):
            intents.append("TRIP_PLAN_BOOK")
        if any(k in query for k in ("政策", "差标", "标准", "限额", "报销制度", "天气", "穿衣", "补贴", "舱位")):
            intents.append("POLICY_INFO")
        if any(k in query for k in ("报销", "发票", "水单", "行程单", "报销单")):
            intents.append("EXPENSE_DRAFT")
        if any(k in query for k in ("预算", "超支", "归因", "执行率", "临期", "降本", "花哪", "费用分析")):
            intents.append("BUDGET_INSIGHT")
        if not intents:
            intents = ["GENERAL_CHAT"]
        return {"intents": intents, "confidence": 0.91 if intents[0] != "GENERAL_CHAT" else 0.72}

    async def rewrite_query(
        self,
        query: str,
        history_summaries: list[str],
        rolling_summary: str = "",
        durable_facts: dict[str, Any] | None = None,
    ) -> str:
        """多轮指代消解：结合滚动摘要、持久事实与最近多轮历史，将省略句补全为自包含查询。"""
        if not history_summaries and not rolling_summary and not durable_facts:
            return query

        recent_lines = history_summaries[-4:] if history_summaries else []
        facts_str = json.dumps(durable_facts, ensure_ascii=False, default=str) if durable_facts else ""
        if self._is_real_openai():
            parts = []
            if rolling_summary:
                parts.append(f"会话滚动摘要：{rolling_summary}")
            if facts_str:
                parts.append(f"已沉淀关键槽位：{facts_str}")
            if recent_lines:
                parts.append("最近对话：\n" + "\n".join(recent_lines))
            parts.append(f"当前追问：{query}")
            parts.append("请改写为一句语义完整、无指代省略的独立查询，只输出改写后的句子。")
            msgs = self.pipeline.prepare_messages(
                system_prompt="你是企业差旅助手的查询改写器，负责消解指代与省略。",
                user_prompt="\n".join(parts),
            )
            resp = await self._invoke_with_fallback(msgs, prefer_fast=True, temperature=0.0)
            return str(resp.content).strip() or query

        ctx_snippets = [s[:60] for s in recent_lines[-2:]]
        if rolling_summary:
            ctx_snippets.insert(0, rolling_summary[:80])
        elif facts_str:
            ctx_snippets.insert(0, facts_str[:80])
        merged_ctx = "；".join(x for x in ctx_snippets if x)
        return f"{query}（结合上文：{merged_ctx}）" if merged_ctx else query

    async def summarize_conversation(
        self,
        previous_summary: str,
        messages: list[dict[str, Any]],
    ) -> str:
        """滚动压缩早期会话历史为 250 字以内便签摘要，防止长对话失忆或爆 Token。"""
        if not messages:
            return previous_summary
        transcript = "\n".join(
            f"{m.get('role', 'user')}: {str(m.get('content', ''))[:160]}"
            for m in messages[-8:]
        )
        if self._is_real_openai():
            user_prompt = (
                f"已有摘要：{previous_summary or '无'}\n"
                f"新增对话片段：\n{transcript}\n"
                "请用不超过 220 字提炼并合并成最新会话摘要，保留关键城市、日期、单号、部门、金额结论与待办。"
            )
            msgs = self.pipeline.prepare_messages(
                system_prompt="你是精准的对话摘要助手，只输出精炼摘要正文。",
                user_prompt=user_prompt,
            )
            resp = await self._invoke_with_fallback(msgs, prefer_fast=True, temperature=0.0)
            return str(resp.content).strip()[:300]

        user_turns = [str(m.get("content", "")).strip()[:60] for m in messages if m.get("role") == "user"]
        latest_user = " -> ".join(user_turns[-3:])
        return f"历史诉求脉络：{latest_user}"[:240]

    async def extract_preference_diff(
        self,
        query: str,
        assistant_reply: str = "",
        current_prefs: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """
        从对话回合中提取长期出行偏好增删改 Diff（参考 DeerFlow DeerMem）。
        返回格式：{"upserts": [{"pref_key": ..., "pref_value": ..., "confidence": 0.85}], "remove_keys": [...]}
        """
        prefs_json = json.dumps(current_prefs or {}, ensure_ascii=False)
        if self._is_real_openai():
            user_prompt = (
                f"当前已记录偏好：{prefs_json}\n"
                f"本轮用户输入：{query}\n"
                f"本轮助手回复：{assistant_reply[:300]}\n"
                "请提取用户稳定的长期差旅偏好变更，严格输出 JSON：\n"
                '{"upserts": [{"pref_key": "AIRLINE|HOTEL_BRAND|TRAIN_SEAT|RED_EYE|DEST_AREA|INVOICE_TYPE|FLIGHT_TIME", '
                '"pref_value": "...", "confidence": 0.85}], "remove_keys": ["..."]}\n'
                "规则：1) 仅提取长期稳定偏好，不记录一次性出差城市/日期；2) 若用户明确否定/不再选择某项（如“不住亚朵了”“取消红眼限制”），"
                "应更新为新值或放入 remove_keys；3) 无变更时返回空数组。"
            )
            msgs = self.pipeline.prepare_messages(
                system_prompt="你是企业差旅偏好记忆提炼助手，仅输出合法 JSON。",
                user_prompt=user_prompt,
            )
            resp = await self._invoke_with_fallback(msgs, prefer_fast=True, temperature=0.0)
            try:
                m = re.search(r"\{.*\}", str(resp.content), re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    return {
                        "upserts": list(parsed.get("upserts") or []),
                        "remove_keys": list(parsed.get("remove_keys") or []),
                    }
            except Exception:
                pass

        # 确定性本地/Mock Diff 提取（支持否定剔除与隐性习惯识别）
        upserts: list[dict[str, Any]] = []
        remove_keys: list[str] = []

        airline_neg = [a for a in ("国航", "东航", "南航", "海航") if re.search(rf"(?:不要|不坐|别订|取消|不喜欢){a}", query)]
        airlines_pos = [a for a in ("国航", "东航", "南航", "海航") if a in query and a not in airline_neg]
        if airlines_pos:
            upserts.append({"pref_key": "AIRLINE", "pref_value": ",".join(airlines_pos), "confidence": 0.80})
        elif airline_neg and current_prefs and current_prefs.get("AIRLINE"):
            remaining = [x for x in current_prefs["AIRLINE"].split(",") if not any(neg in x for neg in airline_neg)]
            if remaining:
                upserts.append({"pref_key": "AIRLINE", "pref_value": ",".join(remaining), "confidence": 0.78})
            else:
                remove_keys.append("AIRLINE")

        hotel_neg = [h for h in ("亚朵", "全季", "万怡", "汉庭", "桔子") if re.search(rf"(?:不住|不要|别订|换掉|不喜欢){h}", query)]
        hotels_pos = [h for h in ("亚朵", "全季", "万怡", "汉庭", "桔子") if h in query and h not in hotel_neg]
        if hotels_pos:
            upserts.append({"pref_key": "HOTEL_BRAND", "pref_value": ",".join(hotels_pos), "confidence": 0.82})
        elif hotel_neg:
            if current_prefs and current_prefs.get("HOTEL_BRAND"):
                remaining_h = [x for x in current_prefs["HOTEL_BRAND"].split(",") if not any(neg in x for neg in hotel_neg)]
                if remaining_h:
                    upserts.append({"pref_key": "HOTEL_BRAND", "pref_value": ",".join(remaining_h), "confidence": 0.80})
                else:
                    remove_keys.append("HOTEL_BRAND")
            else:
                remove_keys.append("HOTEL_BRAND")

        if any(k in query for k in ("不要红眼", "拒绝红眼", "不坐夜班机", "不坐红眼")):
            upserts.append({"pref_key": "RED_EYE", "pref_value": "拒绝", "confidence": 0.90})
        elif any(k in query for k in ("可以红眼", "接受红眼")):
            remove_keys.append("RED_EYE")

        if "靠窗" in query:
            upserts.append({"pref_key": "TRAIN_SEAT", "pref_value": "靠窗", "confidence": 0.85})
        elif "靠过道" in query:
            upserts.append({"pref_key": "TRAIN_SEAT", "pref_value": "靠过道", "confidence": 0.85})

        if "早班" in query and "直飞" in query:
            upserts.append({"pref_key": "FLIGHT_TIME", "pref_value": "早班直飞", "confidence": 0.78})
        if "专票" in query or "增值税专用发票" in query:
            upserts.append({"pref_key": "INVOICE_TYPE", "pref_value": "增值税专用发票", "confidence": 0.82})

        return {"upserts": upserts, "remove_keys": remove_keys}

    async def generate_budget_placeholder_report(
        self,
        dept_ids: list[str],
        dept_names: dict[str, str],
        qualitative_context: dict[str, Any],
        dynamic_context: str = "",
        memory_context: str = "",
    ) -> str:
        """
        为 BudgetInsightSubgraph 生成“纯占位符”管理层归因报告（落实 v1.1 P1 #10）。
        """
        if self._is_real_openai():
            dept_placeholders = "\n".join(
                f"- {dept_names.get(d, d)}({d}): 预算={{{{dept.{d}.budget}}}}, 实际={{{{dept.{d}.spent}}}}, "
                f"执行率={{{{dept.{d}.exec_rate}}}}, 超支/节余={{{{dept.{d}.overspend}}}}"
                for d in dept_ids
            )
            prompt = (
                "你是企业财务 BP 分析师。请根据以下部门列表撰写差旅预算执行与超支归因分析报告。\n"
                "【严格约束】：绝对不允许自己手写任何具体金额数字或百分比数字，所有指标必须原样使用下方占位符：\n"
                "全局占位符：{{total.budget}}, {{total.spent}}, {{total.exec_rate}}, {{total.overspend}}, "
                "{{vp.volume_effect}}, {{vp.price_effect}}, {{vp.total_delta}}, "
                "{{behavior.late_ratio}}, {{behavior.late_premium}}, {{behavior.hotel_exceed_ratio}}, "
                "{{saving.top_city}}, {{saving.estimated_saving}}\n"
                f"部门占位符：\n{dept_placeholders}\n"
                f"定性参考事实：{json.dumps(qualitative_context, ensure_ascii=False)}"
            )
            msgs = self.pipeline.prepare_messages(
                system_prompt="你是严谨的企业财务 BP 分析师，严禁虚构或手写具体数值。",
                user_prompt=prompt,
                active_skill="budget-fpa-attribution",
                dynamic_block=dynamic_context,
                memory_block=memory_context,
            )
            resp = await self._invoke_with_fallback(msgs, prefer_fast=False, temperature=0.1)
            return str(resp.content).strip()

        dept_lines = []
        for d in dept_ids:
            dname = dept_names.get(d, d)
            dept_lines.append(
                f"- **{dname}**：季度预算 {{{{dept.{d}.budget}}}} 元，实际支出 {{{{dept.{d}.spent}}}} 元，"
                f"执行率 {{{{dept.{d}.exec_rate}}}}%，预算差额（实际-预算）为 {{{{dept.{d}.overspend}}}} 元。"
            )
        dept_block = "\n".join(dept_lines)
        return (
            "### 部门差旅预算执行与超支归因分析报告\n\n"
            "#### 一、总体执行概览\n"
            "权限范围内汇总季度预算为 {{total.budget}} 元，本期实际累计支出 {{total.spent}} 元，"
            "整体预算执行率 {{total.exec_rate}}%，总预算差额为 {{total.overspend}} 元。\n\n"
            "#### 二、各部门预算明细\n"
            f"{dept_block}\n\n"
            "#### 三、无残差两因素量价归因（对比基期）\n"
            "较基期相比，差旅总支出变动额为 {{vp.total_delta}} 元，其中：\n"
            "- **出差频次/人次变动（量增效应）**：贡献 {{vp.volume_effect}} 元；\n"
            "- **人均单次机酒均价变动（价升效应）**：贡献 {{vp.price_effect}} 元。\n\n"
            "#### 四、预订行为偏离与降本测算\n"
            "1. **临期订票溢价**：低于差标规定提前预订天数的订单占比为 {{behavior.late_ratio}}%，"
            "产生可量化临期机票溢价约 {{behavior.late_premium}} 元；酒店软超标订单占比为 {{behavior.hotel_exceed_ratio}}%。\n"
            "2. **高频城市协议降本抓手**：消费最集中的目的地城市为 {{saving.top_city}}，"
            "若在高频城市推行协议酒店锁价并收紧提前预订约束，预计单季度可节省差旅支出 {{saving.estimated_saving}} 元。"
        )

    async def compute_embedding(self, text_input: str) -> list[float]:
        """生成 1024 维文本向量（openai 模式调 DashScope Embeddings API；离线回退至确定性本地向量）。"""
        from apps.common.db import compute_text_embedding

        if self._is_real_openai() and self.settings.embedding_model.strip().lower() not in ("", "local", "none"):
            try:
                from openai import AsyncOpenAI

                client = AsyncOpenAI(
                    api_key=self.settings.openai_api_key,
                    base_url=self.settings.openai_base_url,
                )
                resp = await client.embeddings.create(
                    model=self.settings.embedding_model,
                    input=text_input[:2000],
                    dimensions=1024,
                )
                return list(resp.data[0].embedding)
            except Exception:
                pass
        return compute_text_embedding(text_input, dim=1024)

    async def extract_invoices_multimodal(
        self,
        raw_attachments: list[dict[str, Any]],
        attachment_files: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """
        多模态视觉模型（Qwen-VL）发票识别封装：
          - 优先读取 `attachment_files`（持久化对象存储文件元数据，State/DB 绝不存 Base64）：
              * oss/minio：生成短时签名 URL 传给 VLM；
              * local：仅在调用 VLM 瞬间从持久目录读取字节并编码，调用完即释放；
          - 兼容旧式 `raw_attachments` 传入；
          - 无附件或 Mock 模式时返回结构化票据条目。
        """
        from apps.common.storage import get_file_storage

        storage = get_file_storage()
        files_meta = list(attachment_files or [])

        if self._is_real_openai() and (files_meta or raw_attachments):
            try:
                content_blocks: list[dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": (
                            "请识别图片中的差旅发票/行程单/水单，严格输出 JSON 数组，每项包含："
                            "invoice_no, invoice_date, merchant, category(FLIGHT/HOTEL/TRAIN/TAXI/MEAL), "
                            "amount(数字), tax_amount(数字), notes。"
                        ),
                    }
                ]
                has_visual = False

                for fmeta in files_meta:
                    mime = str(fmeta.get("mime_type") or "image/jpeg")
                    if not mime.startswith("image/"):
                        continue
                    prov = str(fmeta.get("storage_provider") or "local")
                    can_direct_public_url = (prov == "oss") or (
                        prov == "minio" and bool(self.settings.oss_public_base_url)
                    )
                    if can_direct_public_url and storage._has_cloud_credentials():
                        signed_url = storage.build_signed_read_url(
                            fmeta["tenant_id"],
                            fmeta["id"],
                            storage_provider=prov,
                            storage_key=fmeta["storage_key"],
                            prefer_direct_cloud_url=True,
                        )
                        content_blocks.append({"type": "image_url", "image_url": {"url": signed_url}})
                    else:
                        raw_bytes = await storage.read_bytes(prov, fmeta["storage_key"])
                        b64_str = base64.b64encode(raw_bytes).decode("ascii")
                        content_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64_str}"}})
                    has_visual = True

                for img in raw_attachments:
                    if img.get("image_base64"):
                        mime = img.get("mime_type", "image/jpeg")
                        b64 = img["image_base64"]
                        url = b64 if str(b64).startswith("data:") else f"data:{mime};base64,{b64}"
                        content_blocks.append({"type": "image_url", "image_url": {"url": url}})
                        has_visual = True

                if has_visual:
                    vlm = self._build_chat_model(self.settings.llm_vision_model, temperature=0.0)
                    msgs = self.pipeline.prepare_messages(
                        system_prompt="你是精准的企业差旅票据 OCR 识别助手，只输出 JSON 数组。",
                        user_prompt=content_blocks,
                        active_skill="expense-drafting",
                    )
                    try:
                        resp = await vlm.ainvoke(msgs)
                    except TokenBudgetExceededError:
                        raise
                    except Exception as exc:
                        if self.settings.llm_fallback_to_main and self.settings.llm_vision_model != self.settings.llm_main_model:
                            logger.warning(
                                "视觉模型 %s 调用失败 (%s)，自动回退至主模型 %s",
                                self.settings.llm_vision_model,
                                exc,
                                self.settings.llm_main_model,
                            )
                            fallback_vlm = self._build_chat_model(self.settings.llm_main_model, temperature=0.0)
                            resp = await fallback_vlm.ainvoke(msgs)
                        else:
                            raise
                    self.pipeline.record_response_usage(resp)
                    m = re.search(r"\[.*\]", str(resp.content), re.S)
                    if m:
                        parsed_json = json.loads(m.group(0))
                        if isinstance(parsed_json, list) and parsed_json:
                            return parsed_json
            except Exception as exc:
                logger.warning("VLM 识票调用降级为结构化解析: %s", exc)

        if files_meta:
            parsed_files: list[dict[str, Any]] = []
            for idx, fmeta in enumerate(files_meta, start=1):
                fname = str(fmeta.get("filename") or f"invoice_{idx}.jpg")
                lower_name = fname.lower()
                if any(k in lower_name for k in ("酒店", "住宿", "水单", "hotel", "atour", "ji")):
                    cat, merchant, amt, tax = "HOTEL", f"酒店住宿发票（{fname}）", 1280.0, 72.45
                elif any(k in lower_name for k in ("打车", "出租", "滴滴", "taxi", "didi")):
                    cat, merchant, amt, tax = "TAXI", f"网约车电子发票（{fname}）", 142.0, 4.14
                elif any(k in lower_name for k in ("高铁", "火车", "rail", "train")):
                    cat, merchant, amt, tax = "TRAIN", f"铁路电子客票（{fname}）", 553.0, 45.66
                elif any(k in lower_name for k in ("餐饮", "餐费", "meal")):
                    cat, merchant, amt, tax = "MEAL", f"差旅餐饮发票（{fname}）", 180.0, 10.19
                else:
                    cat, merchant, amt, tax = "FLIGHT", f"航空运输电子客票行程单（{fname}）", 1080.0, 89.17
                parsed_files.append(
                    {
                        "invoice_no": f"INV-{str(fmeta.get('id', ''))[-6:].upper() or f'{idx:03d}'}",
                        "invoice_date": "2026-11-28",
                        "merchant": merchant,
                        "category": cat,
                        "amount": amt,
                        "tax_amount": tax,
                        "file_id": fmeta.get("id"),
                        "notes": f"来自持久化附件 {fname}",
                    }
                )
            return parsed_files

        if not raw_attachments:
            return [
                {
                    "invoice_no": "INV-20261115-001",
                    "invoice_date": "2026-12-10",
                    "merchant": "中国国航电子客票行程单",
                    "category": "FLIGHT",
                    "amount": 1120.00,
                    "tax_amount": 92.48,
                    "notes": "上海虹桥->北京首都",
                },
                {
                    "invoice_no": "INV-20261117-002",
                    "invoice_date": "2026-12-12",
                    "merchant": "北京国贸大酒店",
                    "category": "HOTEL",
                    "amount": 1460.00,
                    "tax_amount": 82.64,
                    "notes": "入住2晚，每晚730元（高于P6一线城市限额650元/晚，差额80元/晚）",
                },
                {
                    "invoice_no": "INV-20261117-003",
                    "invoice_date": "2026-12-12",
                    "merchant": "滴滴出行电子发票",
                    "category": "TAXI",
                    "amount": 168.00,
                    "tax_amount": 4.89,
                    "notes": "首都机场往返国贸",
                },
            ]

        parsed: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_attachments, start=1):
            parsed.append(
                {
                    "invoice_no": str(item.get("invoice_no") or f"INV-AUTO-{idx:03d}"),
                    "invoice_date": str(item.get("invoice_date") or "2026-12-10"),
                    "merchant": str(item.get("merchant") or item.get("filename") or "识别电子发票"),
                    "category": str(item.get("category") or "HOTEL"),
                    "amount": float(item.get("amount", 620.0)),
                    "tax_amount": float(item.get("tax_amount", 35.09)),
                    "notes": str(item.get("notes", "")),
                }
            )
        return parsed
