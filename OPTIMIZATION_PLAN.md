# PyTravel-Harness 系统优化改造清单

> **文档说明**：基于当前代码库现状，结合企业级 Agent 最佳实践（对象存储与沙箱解耦、大模型原生 Tool-Calling 路由、统一 Middleware 流水线、DeerFlow 风格的异步防抖记忆与滚动摘要机制）整理的系统改造方案。
>
> **改造核心原则**：
> - **保留已有企业级优势**：继续坚持 PostgreSQL `FORCE ROW LEVEL SECURITY` 多租户隔离、HITL `action_hash` 防 TOCTOU、途牛分段幂等预写状态机、以及财务预算“沙箱 `Decimal` 精算 + 占位符渲染 + `verification_node` 零幻觉校验”。
> - **补齐短板与体验**：修复百炼模型调用与密钥风险、简化脆弱的三层意图路由、将发票原图迁出对话状态改为对象存储、打通统一中间件与记忆体系、并将前端升级为完整的企业工作台。

---

## 一、改造优先级总览

| 阶段 | 编号 | 改造项 | 所属模块 | 核心收益 |
| :--- | :--- | :--- | :--- | :--- |
| **P0（立刻修复）** | A1 | 替换百炼不可用模型 `qwen-turbo` | 模型与安全 | 解决线上/调试调用报错，切换至百炼可用轻量模型（`qwen-flash` / `qwen-plus`） |
| **P0（立刻修复）** | A2 | 清理 `.env*.example` 明文 API Key | 模型与安全 | 消除密钥泄露风险，规范环境变量模板 |
| **P0（立刻修复）** | B2 | 消除硬编码日期与默认财季 | 路由与上下文 | 修复“下周=2026-12-15”“默认 2026 Q4”等时间错乱问题 |
| **P1（核心体验）** | D1 | 前端左侧会话栏 + 新建/切换历史会话 | 前端工作台 | 接通后端已有会话接口，补齐最基础的多会话管理能力 |
| **P1（核心体验）** | D2 | 登录态持久化 + 退出登录/切换角色 | 前端工作台 | 刷新不掉登录、不丢当前会话，支持演示账号与标准账号登录 |
| **P1（核心体验）** | D3 | Markdown 与表格正常渲染 | 前端工作台 | 解决 `###`/`**` 原文裸露问题，提升报告与差标可读性 |
| **P1（架构升级）** | B1 | 意图路由简化为“HITL 粘性 + 大模型路由” | 路由与上下文 | 告别脆弱正则与假向量，一步完成意图分发与结构化槽位提取 |
| **P1（架构升级）** | C1 | 发票附件改走对象存储（OSS/MinIO 抽象） | 存储与记忆 | 彻底避免 Base64 撑爆 Checkpoint，满足企业单据持久留存需求 |
| **P2（能力闭环）** | C2 | 统一 Middleware Pipeline 接入主链路 | 存储与记忆 | 让已写好的 Token 硬熔断、结果卸载、Skill 折叠真正生效 |
| **P2（能力闭环）** | C3 | 多轮对话滚动摘要 + 持久工作记忆 | 存储与记忆 | 解决“只看上一句话”导致的多轮追问与跨子图失忆 |
| **P2（能力闭环）** | C4 | 长期偏好升级为“异步防抖 + 小模型 Diff 抽取” | 存储与记忆 | 从硬编码关键词升级为语义记忆，支持自动淘汰过时偏好 |
| **P2（能力闭环）** | D4 | 前端接入反馈、断线续传与业务数据视图 | 前端工作台 | 接入点赞/点踩、`Last-Event-ID` 续传，增加行程/报销/偏好/OA 审批入口 |
| **P3（体验打磨）** | A3 | RAG 政策入库与检索统一真实 Embedding | 模型与安全 | 避免离线哈希向量与百炼 `text-embedding-v3` 空间混用导致召回漂移 |

---

## 二、详细改造方案

### 模块 A：模型配置与安全加固

#### A1. 替换百炼不可用模型 `qwen-turbo`
- **当前问题**：`LLM_FAST_MODEL` 默认为 `qwen-turbo`，在阿里云百炼新免费额度体系下存在不可用或“用完即停”拦截问题，导致路由分类与查询改写调用失败。
- **目标方案**：
  - 将轻量模型默认值调整为百炼新一代主力轻量模型 `qwen-flash`（或在控制台核对后统一配置为 `qwen-plus`）；
  - 在 `UnifiedLLMClient` 中增加模型调用失败日志与可选降级配置（如 fast 模型失败时自动回退至 `llm_main_model`）。
- **涉及文件**：
  - `apps/common/config.py`
  - `apps/agent_harness/runtime/llm_client.py`
  - `.env.example` / `.env.production.example`
- **验收标准**：在 `LLM_MODE=openai` 下，意图路由、查询改写、预算报告、多模态识票均可正常走通百炼 API，无 `403` / 模型不可用报错。

#### A2. 清理环境变量模板中的明文 API Key
- **当前问题**：`.env.example` 与 `.env.production.example` 中存在明文 `OPENAI_API_KEY=sk-ws-...`。
- **目标方案**：
  - 统一替换为安全占位符 `OPENAI_API_KEY=sk-your-dashscope-api-key`；
  - 若原 Key 曾有效，在阿里云百炼控制台立即吊销并重新签发；
  - 确认 `.env` 在 `.gitignore` 中不被提交。
- **涉及文件**：
  - `.env.example`
  - `.env.production.example`
- **验收标准**：仓库内检索不到任何真实 `sk-` 密钥。

#### A3. RAG 向量入库与查询统一 Embedding 通道
- **当前问题**：`apps/common/db.py` 的本地 N-gram 哈希向量与 `UnifiedLLMClient.compute_embedding` 的百炼 `text-embedding-v3` 属于完全不同的向量空间；若种子数据用本地哈希入库、查询用真实向量，余弦相似度会失真。
- **目标方案**：
  - 在 `scripts/seed_mock_data.py` 及后续知识库导入脚本中统一复用 `UnifiedLLMClient.compute_embedding`；
  - 记录写入向量所使用的 `embedding_model` 标识，防止混用。
- **涉及文件**：
  - `scripts/seed_mock_data.py`
  - `apps/agent_harness/runtime/llm_client.py`
  - `apps/common/db.py`
- **验收标准**：`LLM_MODE=openai` 与 `LLM_MODE=mock` 下，政策 RAG Top-K 召回均可稳定命中对应条款。

---

### 模块 B：路由架构与动态上下文升级

#### B1. 意图路由重构为“HITL 粘性 + 大模型 Tool-Calling 路由”
- **当前问题**：
  - 当前 `L1 正则 -> L2 本地哈希向量 -> L3 LLM` 三层结构维护成本高、表达稍有变化就误判；
  - 路由结束后，子图内仍依赖写死的正则抽槽位（如 `trip_plan_book.py` 的 `_extract_trip_slots` 和 `budget_insight.py` 的 `_extract_requested_depts` 硬编码部门字典），泛化能力弱。
- **目标方案**：
  - **保留 4 个确定性业务子图**（确保审批、下单、财务精算强合规可控）；
  - **简化路由层**：
    1. **优先检查 HITL 挂起状态**：若 `thread_meta.pending_hitl` 存在，直接粘性路由回原活跃子图；
    2. **单一轻量大模型结构化路由（Function Calling / Structured Output）**：将 4 个专家子图暴露为 4 个工具 schema，让 `qwen-flash` / `qwen-plus` 结合“滚动摘要 + 最近对话 + 动态日期”一次性输出：目标子图列表（支持单意图与复合意图）+ 结构化参数（出发地、目的地、日期、天数、商圈、财年、财季、部门名等）；
    3. **保留 Mock 兜底**：当 `LLM_MODE=mock` 时继续走轻量确定性规则，保证离线单测与 Eval 零依赖运行；
    4. **直出防“传话税”**：子图生成的最终报告/卡片直接输出给用户，不由外层路由模型二次复述，避免篡改金额和增加延迟。
- **涉及文件**：
  - `apps/agent_harness/router/`（收敛 `l1_regex.py` / `l2_vector.py` / `l3_llm.py`）
  - `apps/agent_harness/runtime/llm_client.py`
  - `apps/agent_harness/graphs/master.py`
  - `apps/agent_harness/graphs/trip_plan_book.py`
  - `apps/agent_harness/graphs/budget_insight.py`
- **验收标准**：复杂口语表达、复合意图（如“下周三去成都出差 2 天，顺便查一下我这个职级的住宿差标”）可一次精准分发并正确填充槽位；原有 `eval/` 评测集通过率不低于重构前。

#### B2. 新增 `DynamicContextMiddleware`，消除硬编码日期与财季
- **当前问题**：
  - `trip_plan_book.py` 对“下周”硬编码为 `date(2026, 12, 15)`；
  - `budget_insight.py` 默认财年财季硬编码为 `2026 Q4`。
- **目标方案**：
  - 新增动态上下文构造器，在每次运行入口自动注入：当前真实日期（东八区）、星期几、当前财年与财季、当前用户 `home_city`、`rank_level`、管辖部门列表（从数据库动态查出，取消硬编码部门名映射表）；
  - 相对日期（“明天”“下周二”“本季度”“上季度”）均基于注入的真实日期计算。
- **涉及文件**：
  - `apps/agent_harness/middlewares/`（新增 `dynamic_context.py`）
  - `apps/agent_harness/graphs/trip_plan_book.py`
  - `apps/agent_harness/graphs/budget_insight.py`
  - `apps/agent_harness/runtime/run_manager.py`
- **验收标准**：代码中不存在硬编码的基准日期和演示部门写死字典，任意自然日期输入均可正确换算。

---

### 模块 C：附件存储、统一中间件与记忆/上下文体系

#### C1. 发票/图片附件迁出对话状态，改走企业对象存储抽象（OSS / MinIO）
- **当前问题**：
  - 前端在 `App.tsx` 中用 `FileReader.readAsDataURL` 把原图转成 Base64，直接随 `/api/chat/stream` 的 `extra_slots.attachments` 传入并写入 `BaseAgentState`；
  - 一旦启用 `AsyncPostgresSaver`，多张发票大图 Base64 会被反复序列化写入 `checkpoint_blobs`，导致数据库膨胀、延迟飙升；且发票属于需审计归档的业务资产，不能存在 12h 即清理的临时沙箱中。
- **目标方案**：
  - **后端新增文件存储抽象 `FileStorageService`**（支持 `STORAGE_PROVIDER=local|oss|minio`）：
    - `local` 模式：存放在独立持久化目录 `./.uploads/{tenant_id}/{user_id}/{file_id}.ext`（与 `.sandbox_workspaces` 物理分离）；
    - `oss` / `minio` 模式：使用预签名 URL（Presigned PUT 上传 + 5 分钟短时效 Presigned GET 给视觉模型 `qwen-vl-max` 读取）；
  - **新增数据库附件表 `uploaded_file`**（受 RLS 保护），记录 `file_id`、`tenant_id`、`user_id`、`conversation_id`、`storage_key`、`mime_type`、`size_bytes`、`sha256`；
  - **新增上传 API**：`POST /api/files/upload`（或 `POST /api/files/presign`）返回 `file_id` 和预览链接；
  - **对话与状态解耦**：前端发起 `/api/chat/stream` 只传 `attachment_ids: [file_id, ...]`；`ExpenseDraftSubgraph` 仅在识票节点按 `file_id` 获取签名 URL 或流式读取传给 VLM。
- **涉及文件**：
  - `scripts/init_db.sql` & `apps/common/db.py`（新增 `uploaded_file` 表及仓储方法）
  - `apps/common/storage.py`（新增对象存储抽象层）
  - `apps/api_gateway/routes/files.py`（新增上传与下载鉴权接口）
  - `apps/agent_harness/graphs/expense_draft.py`
  - `apps/agent_harness/runtime/llm_client.py`
  - `frontend/src/App.tsx` & `frontend/src/store/chatStore.ts`
- **验收标准**：`BaseAgentState` 与 `checkpoint_blobs` 中不再出现任何 `image_base64`；刷新页面或提交报销单后仍可按租户权限回看原始发票附件。

#### C2. 统一 Middleware Pipeline，接通已有上下文工程与 Skills 能力
- **当前问题**：
  - `ContextEngineeringMiddleware` 中的 `offload_if_large`、`fold_historical_skills`、`add_and_check_budget` 目前仅在单测中被调用，未接入主运行链路；
  - `SkillLoader().load_skill_body(...)` 在 3 个子图被调用但返回值被丢弃，未真正参与 Prompt。
- **目标方案**：
  - 在 `apps/agent_harness/runtime/` 建立统一的 `MiddlewarePipeline`（有序拦截 LLM 调用与工具调用前后）：
    1. **前置**：注入 `DynamicContext` -> 注入按需激活的 `SKILL.md`（带 `skill_name` 元数据）-> 折叠历史轮次非激活 Skill（`fold_historical_skills`）-> 注入 Token 预算内的长期记忆 `<memory>`；
    2. **后置**：大工具结果超过 4KB 自动落盘卸载（`offload_if_large`）-> 累加实际/估算 Token 并执行单次请求预算硬止损（`add_and_check_budget`）-> 敏感信息脱敏与 Langfuse 埋点。
  - 若后续引入自由多步 Tool Calling，顺手补齐 `DanglingToolCallMiddleware`（修复取消/异常后的断裂消息链）与 `LoopDetectionMiddleware`（防重复调用死循环）。
- **涉及文件**：
  - `apps/agent_harness/middlewares/context_engineering.py`
  - `apps/agent_harness/middlewares/`（新增 pipeline 编排入口）
  - `apps/agent_harness/runtime/llm_client.py`
  - `apps/agent_harness/runtime/run_manager.py`
- **验收标准**：单次请求超 Token 预算时能从主链路真实触发止损；切换业务子图时历史 `SKILL.md` 自动折叠；所有工具返回超 4KB 自动卸载。

#### C3. 多轮对话滚动摘要与持久工作记忆
- **当前问题**：`run_manager.py` 仅截取最近 3 条 `chat_message`，而 `llm_client.py` 改写查询时实际仅拼了最后 1 条 `history_summaries[-1]`，多轮跨主题追问极易丢失前序已确定的关键信息。
- **目标方案**：
  - 在会话元数据（Redis `thread_meta` + PostgreSQL `chat_conversation` 扩展列 `summary_json`）中维护两项轻量工作记忆：
    - `rolling_summary`：当对话超过 N 轮（如 6 轮）或消息 Token 超阈值时，用轻量模型将较早轮次压缩成 200~400 字摘要；
    - `durable_facts`：结构化记录本会话已沉淀的关键实体（如 `last_trip_order_id`、`last_dest_city`、`last_dates`、`last_budget_depts`、`last_expense_draft_id`）。
  - 每次路由与子图执行时，传入“滚动摘要 + 关键实体 + 最近 3~4 轮原文”。
- **涉及文件**：
  - `scripts/init_db.sql` & `apps/common/db.py`
  - `apps/agent_harness/state.py`
  - `apps/agent_harness/runtime/run_manager.py`
  - `apps/agent_harness/runtime/llm_client.py`
- **验收标准**：连续进行 5 轮以上混合追问（如“规划北京 -> 查差标 -> 问天气 -> 改回方案 2 酒店换全季”），系统可准确延续前序槽位，不发生指代丢失。

#### C4. 长期出行偏好升级为“异步防抖 + 轻量模型 Diff 抽取 + 预算注入”
- **当前问题**：`UserPreferenceService.extract_and_update_from_query` 目前在行程规划节点同步执行硬编码关键词匹配，只能识别固定航司/酒店名，无法捕捉隐性偏好，也无法在用户改口（“以后不住亚朵了”）时删除旧记忆。
- **目标方案**（参考 DeerFlow `DeerMem` 机制，保留企业 PG + RLS 底座）：
  - **异步防抖队列**：每轮对话结束后，将 `(tenant_id, user_id, conversation_id, user_query, assistant_reply)` 放入后台防抖队列（静默 15~30 秒后合并处理，同会话新轮次覆盖待处理快照），**零阻塞前台回复**；
  - **结构化 Diff 抽取**：后台调用 `llm_fast_model` 输出 `{add_or_update: [...], remove_keys: [...]}`，每条带 `pref_key`、`pref_value`、`confidence`，自动淘汰被推翻的旧偏好（仍遵守 `EXPLICIT` 显式偏好保护原则）；
  - **Token 预算注入**：新增 `format_preferences_for_prompt(token_budget=600)`，按置信度优先组装注入上下文，同时继续供应给 `RoundtripPlanner` 做方案打分；
  - **前端可查看可管理**：提供 `GET/PUT/DELETE /api/user/preferences` 接口，允许用户手动增删显式偏好（`source='EXPLICIT'`）。
- **涉及文件**：
  - `apps/agent_harness/runtime/services.py`
  - `apps/agent_harness/runtime/run_manager.py`
  - `apps/common/db.py`（补充偏好删除接口）
  - `apps/api_gateway/routes/`（新增偏好管理路由）
- **验收标准**：说出“以后不坐红眼、不住亚朵改住全季，常去北京望京”后，前台无额外耗时，后台异步更新库表，旧“亚朵”偏好被正确移除，下次规划生效。

---

### 模块 D：前端工作台与产品闭环

#### D1. 左侧会话历史栏 + 新建会话
- **当前问题**：`App.tsx` 只有单一内容区，无会话侧边栏、无“新建会话”按钮，后端已写好的 `GET /api/chat/conversations` 与 `GET /api/chat/conversations/{id}/messages` 完全未使用。
- **目标方案**：
  - 采用标准企业工作台双栏布局（左侧可折叠 `Sider` + 右侧对话主区）；
  - 左侧顶部提供 **“+ 新建对话”** 按钮（重置 `conversationId`、清空当前消息与 `pendingHitl`、重置 `lastEventId`）；
  - 左侧列表展示历史会话标题与更新时间，点击后拉取该会话历史消息及 `extra_json` 中的方案卡片、预算图表，完整回放上下文；
  - 支持会话删除或重命名（后端补充 `DELETE /api/chat/conversations/{id}` 逻辑删除）。
- **涉及文件**：
  - `frontend/src/App.tsx`
  - `frontend/src/store/chatStore.ts`
  - `apps/api_gateway/routes/chat.py` & `apps/common/db.py`（补充逻辑删除会话）
- **验收标准**：支持新建多个独立会话、自由切换历史会话、刷新页面后历史对话完整保留。

#### D2. 登录态持久化 + 退出登录与角色切换
- **当前问题**：登录信息仅保存在内存 Zustand store 中，刷新页面立即丢失；登录后顶栏无法退出或快速切换测试角色；缺少标准账号密码登录表单。
- **目标方案**：
  - 将 `session`（JWT + 用户信息）和 `activeConversationId` 持久化至 `localStorage`，页面初始化自动恢复并拉取会话列表，遇到 `401` 自动清退回登录页；
  - 登录页支持 **“快捷体验角色”** 与 **“企业账号密码登录（支持切换租户 T001 / T002）”** 双 Tab；
  - 顶栏右侧增加用户菜单：**快速切换角色 / 退出登录**。
- **涉及文件**：
  - `frontend/src/store/chatStore.ts`
  - `frontend/src/App.tsx`
- **验收标准**：刷新页面保持登录状态并恢复上次会话；支持一键退出或切换员工/主管/财务角色验证权限隔离。

#### D3. Markdown、代码块与表格正常渲染
- **当前问题**：助手消息当前直接渲染纯文本，导致标题、加粗、引用、表格全部以原始符号显示。
- **目标方案**：
  - 前端安装 `react-markdown`、`remark-gfm`，封装 `MarkdownMessage` 组件统一渲染助手消息（支持标题、列表、表格、加粗、行内代码、引用块）；
  - 优化流式输出滚动体验（自动滚到底部，用户手动上滚时不强行拉回）。
- **涉及文件**：
  - `frontend/package.json`
  - `frontend/src/components/MarkdownMessage.tsx`（新增）
  - `frontend/src/App.tsx`
- **验收标准**：差标明细、预订回执、预算归因报告在对话气泡中以清晰排版与表格呈现。

#### D4. 接入已有后端交互与企业业务工作台视图
- **当前问题**：
  - 后端的 `POST /api/chat/messages/{msg_id}/feedback`（点赞/点踩）和 `GET /api/chat/events/{conversation_id}`（断线续传）前端未接入；
  - 系统缺少常规业务面板，用户看不到自己提交的出差单、审批状态、报销草稿和长期偏好；
  - 异步 OA 审批 Webhook 链路在前端缺少直观演示入口。
- **目标方案**：
  - **消息反馈**：每条助手消息下方增加 👍 / 👎 与复制按钮，接入反馈接口；
  - **断线续传**：SSE 异常断开或页面刷新发现有进行中任务时，自动携带 `Last-Event-ID` 调用 `GET /api/chat/events/{conversation_id}` 续读；
  - **右侧/顶栏业务抽屉（Workspace Drawer）**：新增后端只读查询端点，前端通过 Tab 展示：
    1. **我的行程单 & 预订回执**（查看 `travel_order` 与 `booking_record` 状态，并为主管/演示模式提供“模拟 OA 审批通过/驳回”按钮，直接走签名验证触发 `/api/webhook/oa-approval`）；
    2. **我的报销草稿**（查看 `expense_draft` 及关联发票附件）；
    3. **我的出行偏好**（查看与手动增删 `user_preference`）。
- **涉及文件**：
  - `apps/api_gateway/routes/`（新增业务查询路由 `workspace.py`）
  - `frontend/src/components/`（新增业务抽屉组件）
  - `frontend/src/store/chatStore.ts`
  - `frontend/src/App.tsx`
- **验收标准**：用户可在同一工作台完成“对话发起 -> HITL 确认 -> 模拟 OA 审批 -> 查看订单回执 -> 上传发票报销 -> 管理个人偏好”全流程闭环。

---

## 三、推荐实施节奏

建议分 **3 个小迭代** 推进，每完成一个迭代都可独立运行验证：

1. **Iteration 1（先跑通 + 补齐可用工作台）**：`A1` + `A2` + `B2` + `D1` + `D2` + `D3`
   - 解决百炼调用不通与密钥风险、修复时间硬编码、让前端立刻拥有新建会话、历史记录、持久登录和漂亮排版。
2. **Iteration 2（架构核心升级）**：`B1` + `C1` + `C2`
   - 切换为“HITL 粘性 + 大模型 Tool-Calling 路由”、发票附件迁至对象存储抽象层、把统一 Middleware 流水线接通主链路。
3. **Iteration 3（深度记忆与业务闭环）**：`C3` + `C4` + `D4` + `A3`
   - 上线滚动摘要与异步防抖长期记忆、补齐前端业务抽屉（行程/报销/偏好/OA 审批演示）与 RAG 向量统一。
