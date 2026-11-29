# 01｜Python 与 AI 工程名词白话速查手册

> **为什么先看这一篇？**
> 很多同学熟悉 Java 或其他语言，刚看 Python AI 项目时，容易被一堆英文缩写和 Python 特有语法卡住（比如 `ContextVar`、`async/await`、`TypedDict`、`Reducer`、`Checkpointer`、`MCP`、`RLS`、`TOCTOU`）。
> 这一篇专门用**大白话 + Java/生活类比**，把本项目里所有高频技术名词一次性讲透。后面看每个模块时，遇到不熟的词随时回来翻一眼即可。

---

## 一、 Python 核心机制（对比 Java 一秒秒懂）

| Python 术语 / 写法 | Java 里的对应概念 | 通俗大白话解释 | 在本项目里用在哪？ |
| :--- | :--- | :--- | :--- |
| **`async def` / `await`** | 异步非阻塞（类似 CompletableFuture / 虚拟线程） | 遇到查数据库、调大模型这种“等网络回信”的操作时，先腾出手去干别的活，等回信到了再继续，不用傻等。 | 几乎所有后端接口、图节点、数据库查询（FastAPI 全异步）。 |
| **`FastAPI`** | Spring Boot (Spring WebFlux) | Python 最火的现代 Web 后端框架，自动生成 Swagger 接口文档，自带数据校验和高性能异步支持。 | [apps/api_gateway/main.py](../apps/api_gateway/main.py) |
| **`Pydantic` (`BaseModel`)** | Lombok `@Data` + Bean Validation (`@NotNull`等) | 定义数据结构（DTO）的工具。前端或大模型传过来一段 JSON，Pydantic 自动帮你检查字段类型对不对、值合不合法，不对直接报错。 | [apps/agent_harness/state.py](../apps/agent_harness/state.py) 里的 `IntentResult`、`HitlPayload` 等 |
| **`@dataclass(frozen=True)`** | Java `record` / `final` 不可变对象 | 定义一个轻量数据类，`frozen=True` 表示**一旦创建就绝对不能修改里面的字段**，防止后面代码不小心把“当前用户租户 ID”给改坏了。 | `TenantContext`（多租户安全上下文） |
| **`ContextVar`** | `ThreadLocal`（但专为异步协程设计） | 每个请求进门时，给当前协程挂一个“专属口袋”，里面放着当前是谁登录的（`TenantContext`）。后面不管调用多深的函数，随时能从口袋里掏出身份，不用每层函数都传 `tenant_id` 参数。 | [apps/agent_harness/middlewares/tenant_context.py](../apps/agent_harness/middlewares/tenant_context.py) |
| **`TypedDict`** | 强类型的 `Map<String, Object>` | 本质上还是 Python 字典（`dict`），但提前声明好里面有哪些 key 和对应类型，方便 IDE 提示和 LangGraph 管理状态。 | `BaseAgentState`（整个 Agent 运行时的共享白板） |
| **`Annotated[list, operator.add]`** | 并发归并器（Reducer） | 告诉 LangGraph：“如果同时有 3 个并行任务往同一个字段里写数据，**不要互相覆盖，而是把结果追加/合并到一起**。”（`operator.add` 就是列表拼接/数字累加，`merge_dicts` 就是字典合并）。 | [apps/agent_harness/state.py](../apps/agent_harness/state.py) |
| **`Decimal` 与 `int64` 分** | Java `BigDecimal` | 电脑用普通小数（`float`）算钱会有精度误差（比如 `0.1 + 0.2 = 0.30000000000000004`）。本项目算财务报表时，先把元乘 100 变成整数“分”高速计算，最后用 `Decimal` 精确保留两位小数，保证**一分钱不差**。 | [apps/agent_harness/skills/budget-fpa-attribution/scripts/budget_calc.py](../apps/agent_harness/skills/budget-fpa-attribution/scripts/budget_calc.py) |
| **`@contextmanager` + `with`** | `try-with-resources` | 进 `with` 代码块时自动帮你“绑定资源/上下文”，出 `with` 代码块时不管有没有报错，一定自动帮你“清理归位”，防内存和上下文泄漏。 | `with bind_tenant_context(ctx):` |

---

## 二、 AI Agent 与 LangGraph 核心名词

| 名词 | 通俗大白话解释 | 它解决了什么问题？ |
| :--- | :--- | :--- |
| **Agent Harness（智能体工程底座）** | Harness 原意是“安全带/挽具”。大模型像一匹很聪明但偶尔会跑偏的野马，**Harness 就是给它套上的安全带、护栏、记忆库和工具箱**，让它能在企业里安全、可控地干活。 | 解决纯大模型“爱胡说八道、容易越权、管不住花钱、无法审计”的问题。 |
| **LangGraph (`StateGraph`)** | 把 AI 干活的流程画成一张**有向流程图（节点 + 边）**。每个节点是一个 Python 函数，大家共享一张白板（`BaseAgentState`），条件满足走哪条路、什么时候暂停等人确认，全部由代码精确控制。 | 避免让大模型自由发挥陷入死循环，把关键业务（审批、下单、算账）锁死在确定性流程里。 |
| **Checkpointer (`AsyncPostgresSaver`)** | 类似游戏的**“随时存档器”**。流程每走完一个节点，就把当前白板状态存进 PostgreSQL 数据库。哪怕用户关掉网页、或者等老板 2 天后才点 OA 审批、甚至服务器重启了，都能从断点精准“读档续玩”。 | 解决长耗时异步业务（等用户确认、等 OA 审批）跨天恢复的难题。 |
| **HITL (`Human-in-the-Loop`) & `interrupt()`** | **“人在回路”机制**。遇到花钱下单、推送报销单、发全员预警等高危操作时，代码调用 `interrupt()` **主动按下暂停键**，把确认卡片发给前端；等用户点“确认”后，再通过 `Command(resume=...)` 继续往下跑。 | 防止 AI 未经允许擅自帮员工扣款或误发邮件。 |
| **Send API（并行扇出）** | 类似多线程并行派单。在预算分析时，主节点通过 `Send` 一次性把任务派给 **3 个沙箱 Worker 同时开工**（一个算量价、一个算行为溢价、一个算节流空间），算完自动汇总。 | 把串行 3 倍耗时压缩成并行 1 倍耗时。 |
| **MCP (`FastMCP`)** | **Model Context Protocol（模型上下文协议）**，可以理解为 **AI 界的 USB-C 统一接口**。把途牛、OA、ERP、天气这些外部系统分别包装成独立的微服务，AI 网关通过标准协议调用它们，互不耦合。 | 以后公司换了 OA 系统或差旅供应商，只改对应的 MCP 服务，AI 主脑代码一行不用动。 |
| **RAG（检索增强生成）** | 考试时允许“翻书作答”。先把公司差旅制度文档切块变成数学向量（Embedding）存进数据库；员工提问时，先找出最相关的 2 段原文，再让大模型看着原文回答。 | 解决大模型不知道本公司内部规章制度、瞎编政策的问题。 |
| **SKILL.md（渐进式技能包）** | 把“怎么规划行程”“怎么分析预算”写成一份份操作手册（Markdown 文件）。平时不塞进大模型，**只有真正进入对应业务时才临时翻开这本手册**，切换业务后自动把旧手册合上（折叠）。 | 极大节省 Token 费用，防止不同业务的提示词互相干扰。 |

---

## 三、 企业级安全、高可用与通信名词

| 名词 | 通俗大白话解释 | 在本项目里的作用 |
| :--- | :--- | :--- |
| **RLS (`FORCE ROW LEVEL SECURITY`)** | PostgreSQL 数据库自带的**“行级防串库保险锁”**。每个 SQL 事务执行前声明“我是租户 T001”，数据库底层自动只吐出 T001 的行；哪怕程序员写 SQL 忘了加 `WHERE tenant_id = ...`，数据库也绝不会吐出 T002 的数据。 | 多租户 SaaS 系统的终极物理隔离防线。 |
| **TOCTOU 攻击 & `action_hash`** | TOCTOU = “检查时和执行时不一致”。比如前端弹窗让用户确认“订 800 元机票”，用户点确认后，如果坏人或大模型暗中把参数改成“订 8000 元头等舱”去下单，就出大事了。**`action_hash`** 就是把“工具名 + 参数”算一个 SHA-256 指纹锁死，执行前重新算一遍指纹，对不上直接拒绝对接！ | 杜绝审批/确认后参数被篡改的资金安全隐患。 |
| **SSE (`Server-Sent Events`) & `Last-Event-ID`** | 服务器向浏览器**单向持续推送文字流**的技术（ChatGPT 打字机效果就是它）。本项目把事件流先写进 Redis Stream，每条带一个序号（`Event-ID`），如果用户刷新页面或断网重连，只要带上 `Last-Event-ID` 就能接着上次断点继续收字，不会丢内容。 | 解决长对话断网重连丢进度的问题。 |
| **三态熔断器（Redis Lua 原子脚本）** | 像家里的空气开关：**闭合（正常通电）-> 断开（外部接口老报错，直接拉闸 60 秒别再白等）-> 半开（60 秒后只放 1 个探路请求去试试好没好）**。用 Redis Lua 脚本保证高并发下多个容器同时判断也不会乱套。 | 防止途牛接口宕机时，拖垮整个公司差旅系统。 |
| **幂等性（Idempotency）** | 同一个下单请求，不管因为网络卡顿重试了 1 次还是 5 次，最终**只生成 1 张机票订单、只扣 1 次钱**。本项目用 `SHA256(租户|订单号|行程段号|方案指纹)` 做唯一幂等键。 | 保障资金交易绝对不重复下单。 |
| **Presigned URL（预签名短时链接）** | 类似“5 分钟有效的临时访客通行证”。发票原图存在 MinIO / 阿里云 OSS 里，不把永久密码给大模型，而是临时签发一个 5 分钟后自动作废的链接让视觉大模型去看图识票。 | 既不把大图塞进对话状态，又保证企业财务票据绝对安全。 |

---

> 掌握上面这些词后，就可以正式进入第一块核心业务底座：[02-多租户安全隔离与认证授权底座](./02-多租户安全隔离与认证授权底座.md)！
