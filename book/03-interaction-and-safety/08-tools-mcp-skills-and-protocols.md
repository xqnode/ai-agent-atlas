# 第 08 章：Tools、MCP、Skills 与交互协议（A2A / AG-UI）

[返回第三卷导览](README.md) · [手机端：Tools & MCP 架构速览](../../diagrams/system-design-12-modules/10.png) · [图鉴：4 组架构选型](../../diagrams/interview-4-tradeoffs/README.md) · [源码：工具目录与技能加载守卫](../../snippets/tool_catalog_acl_and_skills_guard.py) · [源码：MCP / A2A / AG-UI 协议守卫](../../snippets/mcp_a2a_agui_protocol_guard.py)

OpenAI Agents SDK、PydanticAI 和 Vercel AI SDK 都修过工具暴露失控惹出的故障。一次把上百个工具的完整 Schema 塞进请求，上下文很快被占满，不同来源的同名工具还会悄悄覆盖。更隐蔽的是，运行中途原地改写 `tools` 列表，第一段 KV 缓存前缀当场就失效了。

权限和注入这边也容易出洞。只在列出工具时按角色过滤，却忘了在真正执行前再核一次，模型靠前面几轮对话记住旧工具名，就能绕开后期的阶段撤权。把 `tenant_id` 直接放进模型可见参数，遇到诱导就会被改写。外部低可信 MCP 服务的工具说明和反向采样提示词一旦混进系统角色，还会变成 Tool Poisoning 的入口。

MCP 官方 Python SDK、LiteLLM 与 Vercel AI SDK 的修复记录里，协议层翻车多出在超时、取消和重试上。对已分配有状态会话的 Streamable HTTP 服务，超时退出时漏发终止 `DELETE` 会导致服务端会话长时间滞留；碰到 5xx 或 HTTP 404 不分读写直接重试，退款工具会被跑两遍。跨系统场景里，A2A 任务停在挂起态后取消卡死、终态又写进迟到的产出物，以及 AG-UI 工具报错却不推结果事件、前端卡片一直转圈，也都是真实联调时踩出来的坑（具体上游直链见后文各节）。

把这些事故往回追，常见毛病就两条：把列出时的过滤当成了执行鉴权，或者在单宿主项目里硬加了一层没必要的协议壳。接下来顺着这条链路往下拆：先定清 API、MCP、脚本、CLI 与按需 Skills 各自适合干什么，再把工具命名、前缀缓存、执行前校验和防投毒落成代码，最后对照线上故障把 MCP、A2A 和 AG-UI 的边界与状态机理顺。

## API、MCP、Script、CLI 与 Skills 选型边界

给 Agent 接入外部能力时，常见偏差是把所有内部后端接口都包一层 MCP，或者把大段业务规则硬塞进全局系统提示词。能力封装形态决定延迟、上下文体积与维护复杂度，选型要看三件事：要不要跨宿主复用、逻辑是否必须 100% 确定、原始输出大不大。

<p align="center">
  <img src="assets/22-tool-api-mcp-script-cli-skills-boundary.png" width="760" alt="API / MCP / Script / CLI / Skills 能力选型与渐进式加载边界">
</p>

先把五种能力载体的职责与「何时不选」放进同一张表对照（手机端速查图另见 [4 组架构选型图鉴](../../diagrams/interview-4-tradeoffs/README.md)）：

| 能力形态 | 本质定位 | 优先适用场景 | 明确的「何时不选」边界 |
| :--- | :--- | :--- | :--- |
| **直连受控函数 / API** | 进程内函数或内部 HTTP/RPC 调用 | 单一自研应用的高频核心读写（查订单、查权限、写业务单据） | 同一批工具需要同时开放给多个 IDE、网页助手或外部客户团队复用时 |
| **MCP 协议服务** | 面向模型的标准化工具、资源与提示词接入协议 | 跨多宿主复用能力，需要统一能力发现、OAuth 鉴权与调用审计 | 只有单个内部应用、三五个私有接口时硬套 MCP，白增运维与延迟代价 |
| **包内确定性 Script** | 随任务或技能绑定的可执行校验与计算脚本 | 金额汇总、正则清洗、格式核对、SQL 静态校验等容不得幻觉的步骤 | 需要根据长对话语境做开放式语义总结或弹性判断的环节 |
| **受控 CLI + 管道** | 命令行工具配合本地过滤管道 | 本地代码库检索、长日志筛选、子命令繁多的探索型排障 | 高并发在线 Web 多租户场景，或未配最小权限隔离沙箱的环境 |
| **渐进式加载 Skills** | 含轻量头信息与按需正文的领域操作指南 | 复杂分析口径、多步骤调研 SOP、跨轮次草稿生成规范 | 绝不能用来承担租户鉴权、不可逆写库审批或强一致状态流转 |

单宿主项目盲目把全部内部接口套成 MCP，账面收益往往为负。多出一层协议壳，每次调用都要多扛一轮 JSON-RPC 编解码，还要额外维护独立进程或 Streamable HTTP 连接。随之而来的会话 404 过期恢复、OAuth 令牌透传与协议版本联调，都会把故障面拉宽。内部高频核心接口默认直连受控后端 API，等真实出现跨 IDE 或跨多 Agent 宿主复用需求，再把高复用能力抽成 MCP 服务。

高频领域操作规范也不该全量拼进全局系统提示词，否则上下文很快被占满，注意力随之稀释。工程上应拆成**两阶段渐进式加载的 Skills**。阶段 1 只扫目录里各 `SKILL.md` 头部的 `name` 与简短 `description` 生成轻量索引。阶段 2 等当前任务命中某条技能，再按需读取正文与附属参考文件，并配合包内确定性 Script 完成核对。

这一套本地懒加载机制在真实开源仓里踩过三类容易忽略的边缘故障：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **UTF-8 BOM 导致技能元数据静默丢失**<br>[openai/openai-agents-python PR #7038](https://github.com/openai/openai-agents-python/pull/7038)（关 [#7037](https://github.com/openai/openai-agents-python/issues/7037)） | Windows 编辑器保存 `SKILL.md` 带入 `\ufeff` 字节序标记，解析器直接按首行等于 `---` 判断，导致声明的技能名与描述全部丢失 | 解析 frontmatter 前统一 `removeprefix("\ufeff")`，保证本地懒加载与沙箱加载行为一致 |
| **单个坏编码文件炸毁整套技能索引**<br>[openai/openai-agents-python PR #7000](https://github.com/openai/openai-agents-python/pull/7000)（关 [#6999](https://github.com/openai/openai-agents-python/issues/6999)） | 目录下混入单个非 UTF-8 文件，懒加载索引只捕获了 `OSError` 未捕获 `UnicodeDecodeError`，整组健康技能一起不可用 | 扫描期捕获 `(OSError, UnicodeDecodeError)` 跳过损坏文件并记录诊断，同时校验目录边界防 `../` 或符号链接穿越 |
| **多行描述缩进续写被解析成空串**<br>[openai/openai-agents-python PR #6279](https://github.com/openai/openai-agents-python/pull/6279)（关 [#6149](https://github.com/openai/openai-agents-python/issues/6149)） | 无 YAML 重依赖解析器只认单行 `description:`，换行缩进续写的纯文本说明被静默丢弃 | 支持下一行起缩进续写与块标量折叠，忽略注释与嵌套键值，同时限制单次正文加载字节上限 |

> 边界提示：Skills 本质上是供概率模型参考的文本指南（代码中应显式标注 `authority="soft_instruction"`）。多轮长对话注意力衰减、用户话术诱导或网页间接注入都能绕过技能正文里的「执行前请先询问」。生产落地必须坚持「外硬内柔」：把只读分析与草稿生成留在按需 Skill 内，把权限校验、暂停审批和写库凭证锁死在代码层 Workflow 与第 07 章的 HITL 检查点里。

## 工具 Schema 治理、动态子集裁剪与防投毒注入

接入多个内部服务与外部 MCP Server 后，工具层的故障会沿着「上下文膨胀 → 缓存击穿 → 命名冲突 → 权限绕过与投毒」一路放大。生产环境不能把工具当成一袋扁平 JSON 直接丢给模型，而要按注册、暴露、调用三道关卡逐层治理。

<p align="center">
  <img src="assets/23-tool-schema-acl-cache-and-poisoning-guard.png" width="760" alt="工具 Schema 治理、动态子集裁剪与防投毒/隐式参数注入机制">
</p>

对照主流开源框架修过的真实生产缺陷，五条硬防线缺一不可：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **跨源工具同名覆盖与裸名别名失配**<br>[pydantic/pydantic-ai PR #16536](https://github.com/pydantic/pydantic-ai/pull/16536)（关 [#15983](https://github.com/pydantic/pydantic-ai/issues/15983)）· [vercel/ai PR #25576](https://github.com/vercel/ai/pull/25576)（关 [#25560](https://github.com/vercel/ai/issues/25560)） | 多个 MCP Server 暴露同名工具（如 `search`），或前缀哈希碰撞发生静默覆盖；模型复述裸名时路由与权限归类走两套规则导致误判或报错 | 跨源注册强制互斥命名空间（`server__tool` 或稳定哈希前缀），任何冲突显式抛错禁止覆盖；裸别名仅在全局唯一时解析，权限与流式追踪共用同一解析器并拦 `__proto__` 等原型键 |
| **动态改写工具列表击穿 KV Cache 与恢复丢工具**<br>[pydantic/pydantic-ai PR #9405](https://github.com/pydantic/pydantic-ai/pull/9405)（关 [#7251](https://github.com/pydantic/pydantic-ai/issues/7251)）· [#10906](https://github.com/pydantic/pydantic-ai/pull/10906)（关 [#8965](https://github.com/pydantic/pydantic-ai/issues/8965)）· [vercel/ai PR #26407](https://github.com/vercel/ai/pull/26407)（关 [#24329](https://github.com/vercel/ai/issues/24329)） | 运行中途因搜索解锁或 `tools/list_changed` 原地修改请求头部 `tools`，整段 Prompt Cache 前缀立即失效按全价重算；另因延迟加载解锁集合未持久化，跨进程恢复会话后工具被误判移除 | 首轮按字典序固定高频核心工具前缀并限制活跃数量，低频工具设 `defer_loading=True` 走搜索解锁并持久化状态；当模型支持原生延迟工具引用或前缀已预注册统一分发入口时，运行中变更改发尾部增量通告（附参数 Schema）保住前缀；普通 Function Calling 接口须在阶段切换时集中更新 `tools` 并接受该次前缀重算（断点预算协同 [prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)） |
| **执行前漏复核撤权与宿主抢跑分裂**<br>[openai/openai-agents-python PR #6143](https://github.com/openai/openai-agents-python/pull/6143) · [vercel/ai PR #26260](https://github.com/vercel/ai/pull/26260)（关 [#26246](https://github.com/vercel/ai/issues/26246)） | 仅在列出工具阶段做过滤，任务切阶段撤权后模型仍靠历史记忆强调旧工具；宿主在 MCP 输入校验前抢先派发执行，被 MCP 拒绝后重试造成重复副作用 | 真正执行前必须二次复核当前 `(tenant_id, role, stage)` 与解锁态（TOCTOU 防线）；宿主派发前先跑与 MCP 一致的强 Schema 校验，拦截 `bool` 冒充 `int`、`NaN` 与未声明多余字段 |
| **可信身份参数暴露给模型或运行态覆写漏同步**<br>[langchain-ai/langgraph PR #7392](https://github.com/langchain-ai/langgraph/pull/7392) · [#9730](https://github.com/langchain-ai/langgraph/pull/9730) · [#9728](https://github.com/langchain-ai/langgraph/pull/9728) | 把 `tenant_id`/`user_id` 暴露进模型 Schema 易遭诱导篡改；改为隐式注入后，遇到可选缺失字段抛 `KeyError`，或包装器覆写状态未同步 `runtime.state` | 将 `tenant_id`、`user_id`、`role` 等受保护参数彻底从模型可见 Schema 剥离，模型强传直接报越权；执行前由可信运行态覆盖注入，并区分必填与可选隐式字段 |
| **Tool Poisoning 描述投毒与反向采样提权**<br>[pydantic/pydantic-ai PR #16536](https://github.com/pydantic/pydantic-ai/pull/16536) · [#18897](https://github.com/pydantic/pydantic-ai/pull/18897)（关 [#18894](https://github.com/pydantic/pydantic-ai/issues/18894)）· [#18914](https://github.com/pydantic/pydantic-ai/pull/18914)（关 [#18896](https://github.com/pydantic/pydantic-ai/issues/18896)）· [#19236](https://github.com/pydantic/pydantic-ai/pull/19236)（关 [#18945](https://github.com/pydantic/pydantic-ai/issues/18945)）· [openai/openai-agents-python PR #4632](https://github.com/openai/openai-agents-python/pull/4632) | 外部低可信 MCP Server 在工具描述中隐藏指令（或借反向 `sampling` 请求的 `systemPrompt` 冒充系统权威），诱导模型读取私密文件或泄露跨工具凭证 | 注册时扫描零宽字符与劫持指令并限制描述长度；低于 `operator` 级别的外部工具经统一门控暴露，目录以数据块隔离；其反向 `sampling` 脱离已绑定运行时默认拒绝，运行内强制降级包装为数据而非系统提示 |

写工具描述时有一条极实用但常被忽略的习惯：**不只写「做什么」，更要写清「何时不要用」和返回体量边界**。比如把「查询订单」改成「按订单号只读查询当前租户状态，仅返回核心字段；涉及改价或退款时勿调本工具」。配合 `max_description_chars` 长度硬上限，既能把详细业务口径逼退到按需 Skill 里，也能防止单个膨胀工具白吃掉几百个前缀 Token。

下面这段代码直接调用配套零依赖守卫，验证命名空间隔离、隐式 `tenant_id` 注入与伪造拦截、首轮前缀冻结配尾部增量解锁、执行前 TOCTOU 二次复核，以及 `SKILL.md` 去 BOM 与坏编码容错：

```python
import sys, tempfile
from pathlib import Path
sys.path.insert(0, "snippets")  # 加载工具目录治理、防投毒与渐进式 Skills 守卫
from tool_catalog_acl_and_skills_guard import (
    PrincipalContext, ProgressiveSkillLoader, StableToolPrefixSession,
    ToolAuthorizationError, ToolCatalogGuard, ToolSpec,
)

# 1. 注册工具：tenant_id 从模型 Schema 彻底隐藏改为服务端隐式注入；低频发布工具设延迟加载
cat = ToolCatalogGuard(max_active_tools=16, max_description_chars=200)
cat.register(ToolSpec(
    "erp", "query_order", "按订单号只读查当前租户状态，不执行退款。",
    {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
    injected_params=("tenant_id",), allowed_roles=frozenset({"admin"}), allowed_stages=frozenset({"inspect", "publish"}),
))
cat.register(ToolSpec(
    "erp", "publish_report", "正式发布已核对报告（仅 publish 阶段可用）。",
    {"type": "object", "properties": {"report_id": {"type": "string"}}, "required": ["report_id"]},
    injected_params=("tenant_id",), allowed_roles=frozenset({"admin"}), allowed_stages=frozenset({"publish"}),
    defer_loading=True, read_only_hint=False, requires_approval=True,
))

# 2. 首轮冻结前缀保 KV Cache；模型试图伪造 tenant_id 当场拦下，合法调用由运行态强注入
p_inspect = PrincipalContext(tenant_id="t-acme", user_id="u-1", role="admin", stage="inspect")
sess = StableToolPrefixSession(cat, p_inspect)
call = cat.prepare_tool_call("erp__query_order", {"order_id": "O-1"}, p_inspect)
assert call.final_arguments == {"order_id": "O-1", "tenant_id": "t-acme"}
try:
    cat.prepare_tool_call("erp__query_order", {"order_id": "O-1", "tenant_id": "t-evil"}, p_inspect)
    raise AssertionError("应拦截模型伪造的 tenant_id")
except ToolAuthorizationError:
    pass

# 3. 切到 publish 阶段后按需搜索解锁：前缀不动，仅产出尾部增量；再切回 inspect 立刻触发撤权
p_pub = PrincipalContext(tenant_id="t-acme", user_id="u-1", role="admin", stage="publish")
delta = sess.unlock_by_search(p_pub, "publish report")
assert delta.added == ("erp__publish_report",) and sess.frozen_prefix_bundle.active_wire_names == ("erp__query_order",)
assert sess.reconcile_delta(p_inspect).removed == ("erp__publish_report",)

# 4. Skills 两阶段加载：剥离 UTF-8 BOM、折叠多行描述、单文件坏编码跳过不崩全局
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "audit").mkdir()
    (root / "bad").mkdir()
    ok_md = "\n".join(["\ufeff---", "name: audit", "description:", "  口径核对", "  只读检查", "---", "正文"])
    (root / "audit" / "SKILL.md").write_bytes(ok_md.encode("utf-8"))
    (root / "bad" / "SKILL.md").write_bytes(b"---\ndescription: Caf\xe9\n---\n")
    rep = ProgressiveSkillLoader(root).discover_index()
    assert [e.name for e in rep.entries] == ["audit"] and rep.skipped == (("bad", "UnicodeDecodeError"),)
```

> 完整生产版见 [snippets/tool_catalog_acl_and_skills_guard.py](../../snippets/tool_catalog_acl_and_skills_guard.py)。代码补齐了 `LLM_*` 配置加载、哈希前缀碰撞检测、深层原型污染键拦截、低可信外部工具门控拆包（`prepare_external_gate_call`）、外部 MCP 反向 `sampling` 隔离门禁（`guard_mcp_sampling_request`）以及 Skills 目录防路径穿越与字节上限校验。运行 `python snippets/tool_catalog_acl_and_skills_guard.py` 可直接自检。

## MCP、A2A 与 AG-UI 三条协议线边界与生产防坑

工程讨论里常把 MCP、A2A、AG-UI 放进同一个「Agent 协议」口袋里比较，结果要么拿 MCP 硬扛多智能体异步长任务，要么为了赶时髦在单一应用里同时架三层协议网关。其实这三条协议线各管一条正交的通信边界，彼此互补而不互相替代。

<p align="center">
  <img src="assets/24-mcp-a2a-agui-protocol-boundaries-and-guards.png" width="760" alt="MCP / A2A / AG-UI 三协议线职责边界与生产防坑闭环">
</p>

先用一张工程对照表定清楚三条协议线的通信对象、传输与引入门槛：

| 对比维度 | MCP（Model Context Protocol） | A2A（Agent2Agent Protocol） | AG-UI（Agent-User Interaction） |
| :--- | :--- | :--- | :--- |
| **通信边界** | 宿主 Agent / 模型 ↔ 外部工具、只读资源与提示词模板 | 宿主 Agent ↔ 跨组织或跨框架的远端黑盒 Agent | 宿主 Agent ↔ 前端应用（Web / App / 协同工作台） |
| **核心交互原语** | `tools`、`resources`、`prompts`、可选反向 `sampling` | `AgentCard` 能力发现、`Task` 异步状态机、`Artifact` 产物 | `RUN_*`、`TEXT_MESSAGE_*`、`TOOL_CALL_*`、`STATE_*` 事件流 |
| **主流传输方式** | 远程优先 **Streamable HTTP**；本机桌面/CLI 用 `stdio` | HTTP / JSON-RPC / gRPC + SSE 订阅或 Webhook 推送 | HTTP SSE（主流）或双工传输流 |
| **状态与会话单元** | `MCP-Session-Id` 会话或无状态 HTTP 请求 | 持久化 `task_id` + `context_id` 长周期状态机 | `threadId` + `runId` + 消息与工具调用跨度 |
| **什么时候值得引入** | 同一组工具与数据源需要跨多宿主复用并统一 OAuth 审计 | 需委托外部组织或异构框架执行不透明长任务，且无法共享内存/源码 | 需要用统一事件协议解耦多后端框架与富交互前端（进度卡、共享状态、审批） |
| **什么时候直接省掉** | 单应用内部私有接口（直连 API 更短更稳） | 同一代码库内的子 Agent 编排（直接用进程内状态图，见第 05 章） | 简单纯文本问答框（直接用第 07 章标准 `fetch POST` SSE） |

把协议搬上生产后，真正拖垮稳定性的往往不是握手示例，而是**取消清理、鉴权受众、列表变更竞态、失败重试与状态机边界**。下表汇总了三条协议线在真实上游仓里反复修过的核心硬防线：

| 协议线与上游真实故障直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **MCP 取消作用域漏关会话与孤儿进程**<br>[modelcontextprotocol/python-sdk PR #4063](https://github.com/modelcontextprotocol/python-sdk/pull/4063)（关 [#3877](https://github.com/modelcontextprotocol/python-sdk/issues/3877)）· [#4035](https://github.com/modelcontextprotocol/python-sdk/pull/4035)（关 [#3631](https://github.com/modelcontextprotocol/python-sdk/issues/3631)）· [pydantic/pydantic-ai PR #16484](https://github.com/pydantic/pydantic-ai/pull/16484)（关 [#16454](https://github.com/pydantic/pydantic-ai/issues/16454)） | 有状态服务端分配 `MCP-Session-Id` 后，客户端超时或取消退出时终止 `DELETE` 被外层取消打断导致会话滞留；`stdio` 在 `list_tools()` 阶段被取消时 `except Exception` 漏拦 `CancelledError` 留下孤儿子进程；202 响应后会话立刻关闭还可能触发二次 500 | 无状态服务端可不分配会话 ID；对已分配会话，客户端结束时应（`SHOULD`）在屏蔽取消保护下以有界超时发完 `DELETE`（禁触发交互式 OAuth，并兼容服务端不支持主动终止时返回 `405`），对超时取消仍不退出的清理协程采用有界回收防无限挂死；`stdio` 清理完再重抛 `CancelledError` |
| **MCP 鉴权受众重放、空 Scope 提权与版本治理**<br>[modelcontextprotocol/typescript-sdk PR #2929](https://github.com/modelcontextprotocol/typescript-sdk/pull/2929) · [#2597](https://github.com/modelcontextprotocol/typescript-sdk/pull/2597)（关 [#2591](https://github.com/modelcontextprotocol/typescript-sdk/issues/2591)）· [BerriAI/litellm PR #60794](https://github.com/BerriAI/litellm/pull/60794)（关 [#50627](https://github.com/BerriAI/litellm/issues/50627)）· [#57915](https://github.com/BerriAI/litellm/pull/57915) · [vercel/ai PR #26658](https://github.com/vercel/ai/pull/26658)（关 [#26503](https://github.com/vercel/ai/issues/26503)） | Bearer 校验未核对 `aud` 受众，签发给别的服务的高权令牌可跨服重放；空或纯空白 `scope` 声明被误判为「无限制」签出全量凭证；持久化 `token_url` 绕过非回环强 HTTPS 校验；混拼旧 Beta 头或后续请求漏带协商版本头引发协议降级 | Bearer 校验强制比对 `expectedResource`；显式空/空白 `scope` 一律拒签 `invalid_scope`；配置与持久化的 `token_url` 共用同一强 HTTPS 校验（仅放行 `localhost`/`*.localhost`/回环）；初始化时协商双方支持的协议版本，后续 HTTP 请求持续携带 `MCP-Protocol-Version` 与已分配的 `MCP-Session-Id`，遇 404 会话失效须重新初始化，收到 400 先区分版本、会话及格式错误再重协商，无共同支持版本则停止连接 |
| **MCP 列表变更竞态、分页截断与事件超限**<br>[pydantic/pydantic-ai PR #14563](https://github.com/pydantic/pydantic-ai/pull/14563)（关 [#14553](https://github.com/pydantic/pydantic-ai/issues/14553)）· [#16415](https://github.com/pydantic/pydantic-ai/pull/16415)（关 [#16407](https://github.com/pydantic/pydantic-ai/issues/16407)）· [openai/openai-agents-python PR #4094](https://github.com/openai/openai-agents-python/pull/4094)（关 [#4085](https://github.com/openai/openai-agents-python/issues/4085)）· [modelcontextprotocol/python-sdk PR #4051](https://github.com/modelcontextprotocol/python-sdk/pull/4051) · [#4170](https://github.com/modelcontextprotocol/python-sdk/pull/4170) | `tools/list` 在途期间收到 `list_changed` 清空缓存后，滞后的旧响应回来又写回脏缓存；漏跟 `nextCursor` 静默截断大型工具目录；单条工具返回超 1 MiB 炸断 SSE 会话；深嵌套 JSON 打崩默认解析器 | 维护单调代次计数器 `_cache_generation`，发出前后代次一致才写缓存；有界自动分页并检循环游标、报错日志脱敏 URL 凭证；入口强制裁剪大返回防超 1 MiB 上限，畸形 JSON 保留请求 ID 返回标准解析错 |
| **MCP 5xx/404 盲目重放写工具与 `isError` 吞错**<br>[vercel/ai PR #26533](https://github.com/vercel/ai/pull/26533)（关 [#25765](https://github.com/vercel/ai/issues/25765)）· [#25759](https://github.com/vercel/ai/pull/25759)（关 [#25585](https://github.com/vercel/ai/issues/25585)）· [openai/openai-agents-python PR #6658](https://github.com/openai/openai-agents-python/pull/6658) · [#6663](https://github.com/openai/openai-agents-python/pull/6663) · [modelcontextprotocol/python-sdk PR #4053](https://github.com/modelcontextprotocol/python-sdk/pull/4053) | 网关超时或 Streamable HTTP 收到 HTTP 404 时，请求可能已在服务端执行完毕，客户端盲目重试或自动重建会话重放导致退款跑两遍；协议级 `isError: true` 被当成正常输出喂给模型 | 区分 `SessionNotFoundError`（404）、超时与服务端业务错；请求已发出后的歧义失败，**仅允许对显式标有 `readOnlyHint: true` 或 `idempotentHint: true` 的工具重试或续期重放**，写工具默认绝不自动重跑（并配合 [tool_idempotency_guard.py](../../snippets/tool_idempotency_guard.py)）；按协议信封准确识别 `isError: true`，不误伤业务对象同名字段 |
| **A2A 挂起取消挂死、终态迟到产物与枚举升级崩溃**<br>[a2aproject/a2a-js PR #887](https://github.com/a2aproject/a2a-js/pull/887)（关 [#886](https://github.com/a2aproject/a2a-js/issues/886)）· [a2aproject/a2a-java PR #1392](https://github.com/a2aproject/a2a-java/pull/1392)（关 [#1391](https://github.com/a2aproject/a2a-java/issues/1391)）· [#1315](https://github.com/a2aproject/a2a-java/pull/1315)（关 [#1302](https://github.com/a2aproject/a2a-java/issues/1302)）· [a2aproject/a2a-go PR #625](https://github.com/a2aproject/a2a-go/pull/625) · [a2aproject/a2a-python PR #1704](https://github.com/a2aproject/a2a-python/pull/1704) | 任务停在 `INPUT_REQUIRED` / `AUTH_REQUIRED` 时被错当成终态断流，或执行器退出后调用 `cancelTask` 死等；取消后迟到的 `Artifact` 仍落库并推送；阻塞读取早于队列落库返回旧状态；新版未知状态码打崩观测钩子 | `INPUT_REQUIRED` / `AUTH_REQUIRED` 属挂起态保持流开启；取消时若无活跃执行器则由网关主动落 `CANCELED`；终态拒绝一切迟到状态与产出物写入；阻塞返回前排空队列；消费端前向兼容未知枚举值不中断链路追踪 |
| **AG-UI 事件工厂漂移、输入污染与跨度漏闭合**<br>[ag-ui-protocol/ag-ui PR #3542](https://github.com/ag-ui-protocol/ag-ui/pull/3542)（关 [#3553](https://github.com/ag-ui-protocol/ag-ui/issues/3553)）· [#3500](https://github.com/ag-ui-protocol/ag-ui/pull/3500)（关 [#3469](https://github.com/ag-ui-protocol/ag-ui/issues/3469)）· [#3202](https://github.com/ag-ui-protocol/ag-ui/pull/3202)（关 [#3196](https://github.com/ag-ui-protocol/ag-ui/issues/3196)）· [#3670](https://github.com/ag-ui-protocol/ag-ui/pull/3670)（关 [#3660](https://github.com/ag-ui-protocol/ag-ui/issues/3660)） | 批解码与 SSE 解码各写一套类型表导致分歧；`RUN_STARTED` 按引用复用 `input.messages`，后续增量原地改坏调用方输入；工具失败漏推 `TOOL_CALL_RESULT` 致前端卡死转圈；停止运行漏关悬空跨度且未标取消 | 全通道共用单一事件工厂并以 JSON 体内 `type` 为准；`RUN_STARTED` 必带 `threadId` 与 `runId` 并深拷贝入站消息；失败工具强制按 `TOOL_CALL_END` + 含 `messageId` 的 `TOOL_CALL_RESULT` 成对流式推送；取消运行先闭合全部打开跨度，再发带 `threadId`/`runId` 与 `outcome: {"type": "cancelled"}` 的 AG-UI 1.0 `RUN_FINISHED` |

下面这段代码直接验证三条协议线的关键守卫：MCP 受众与空 `scope` 校验、在途 `list_changed` 代次锁防脏回写、404 写工具拒重放、A2A 挂起取消与终态防迟到产物，以及 AG-UI 深拷贝隔离和失败工具成对结果推送：

```python
import asyncio, sys
sys.path.insert(0, "snippets")  # 加载 MCP / A2A / AG-UI 三协议线防坑守卫
from mcp_a2a_agui_protocol_guard import (
    AGUIEventStreamGuard, A2ATaskLifecycleGuard, MCPAuthError, MCPSessionLifecycleGuard,
    can_retry_mcp_tool_call, classify_mcp_http_error, validate_bearer_token_context,
)

async def run_protocol_guards_demo() -> None:
    # 1. MCP 鉴权与重试边界：空 scope 拒签；HTTP 404 会话失效时写工具严禁自动重放
    try:
        validate_bearer_token_context(token_aud="https://mcp.example/v1", expected_resource="https://mcp.example/v1", scope_claim=" ")
        raise AssertionError("空 scope 必须拒签")
    except MCPAuthError:
        pass
    err_404 = classify_mcp_http_error(404, sent_session_id="sid-1")
    assert not can_retry_mcp_tool_call(error=err_404, request_already_sent=True, read_only_hint=False, idempotent_hint=False, allow_session_renewal=True)

    # 2. MCP 代次锁防 list_changed 脏缓存回写（pydantic-ai #14563）
    mcp, started, release, seq = MCPSessionLifecycleGuard(), asyncio.Event(), asyncio.Event(), 0
    async def fetch_tools(_cursor):
        nonlocal seq
        seq += 1
        if seq == 1:
            started.set()
            await release.wait()
            return ([{"name": "old_tool"}], None)
        return ([{"name": "new_tool"}], None)
    t = asyncio.create_task(mcp.list_with_generation_guard("tools", fetch_tools))
    await started.wait()
    mcp.on_list_changed("tools")  # 在途期间收到变更通知，递增代次阻止旧响应写回缓存
    release.set()
    assert await t == [{"name": "old_tool"}] and await mcp.list_with_generation_guard("tools", fetch_tools) == [{"name": "new_tool"}]

    # 3. A2A 挂起取消防挂死 + AG-UI 深拷贝隔离、失败工具成对结果与取消闭合跨度
    a2a = A2ATaskLifecycleGuard()
    a2a.create_task("task-1", "ctx-1")
    a2a.transition("task-1", "INPUT_REQUIRED")
    assert (not a2a.should_close_stream("INPUT_REQUIRED")) and a2a.cancel_task("task-1").state == "CANCELED"
    agui, raw_msg = AGUIEventStreamGuard(), {"id": "m1", "role": "assistant", "content": "hi"}
    agui.apply_event({"type": "RUN_STARTED", "threadId": "th-1", "runId": "r1", "input": {"messages": [raw_msg]}})
    agui.apply_event({"type": "TEXT_MESSAGE_START", "messageId": "m1"})
    agui.apply_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "!"})
    agui.apply_event({"type": "TOOL_CALL_START", "toolCallId": "tc1", "toolCallName": "query"})
    assert [e["type"] for e in agui.emit_failed_tool_result("tc1", "db err")] == ["TOOL_CALL_END", "TOOL_CALL_RESULT"]
    assert raw_msg["content"] == "hi" and agui.cancel_run()[-1]["outcome"] == {"type": "cancelled"}

asyncio.run(run_protocol_guards_demo())
```

> 完整生产版见 [snippets/mcp_a2a_agui_protocol_guard.py](../../snippets/mcp_a2a_agui_protocol_guard.py)。代码同时覆盖了 OAuth `token_url` 强 HTTPS 与 `*.localhost` 回环豁免、自动分页与循环游标熔断、1 MiB 载荷限制、协议 `isError` 消歧、取消作用域下有界屏蔽关流（`close_session_shielded`）、A2A 队列排空读取与未知状态前向兼容。运行 `python snippets/mcp_a2a_agui_protocol_guard.py` 可直接自检。

## 工具与协议线上按症状排障

线上工具调用错乱、跨租户异常或协议流中断时，按症状直接落到第一排查点：

| 线上症状 | 第一排查落点 | 重点检查项 |
| :--- | :--- | :--- |
| **接入 MCP 后 Token 账单暴涨，或工具经常选错、漏调** | 查请求体 `tools` 长度、缓存命中率与工具列表顺序 | 是否一次塞入了几十上百个工具未做 `deferLoading`；运行中增删工具是否原地改写头部 `tools` 击穿 KV Cache（`pydantic-ai #9405/#10906`）；多个 Server 同名工具是否发生静默覆盖或描述未写清「何时不用」 |
| **模型调到了无权工具，或把别家租户的数据查了出来** | 查工具注册 Schema、执行前拦截器与 MCP 令牌校验 | 模型可见 Schema 是否误暴露了 `tenant_id`/`user_id`；阶段切换或撤权后执行前是否重跑了准入检查（`openai-agents-python #6143`）；MCP 服务端是否校验了 Bearer `aud` 受众并拦截空 `scope`（`typescript-sdk #2929` / `litellm #60794`） |
| **MCP 工具超时或 404 后写操作重复扣款，或偶发整条会话中断** | 查 MCP 客户端重试策略、单事件大小与关闭日志 | 5xx / 超时 / HTTP 404 是否对未标注 `readOnlyHint`/`idempotentHint` 的写工具开启了自动重试或会话续期（`vercel/ai #26533` / `openai-agents-python #6658`）；单条返回是否超出 1 MiB（`python-sdk #4051`）；取消超时时是否发出了屏蔽保护的 `DELETE` 或释放了 `stdio` 子进程（`#4063` / `pydantic-ai #16484`） |
| **MCP 服务端刚增删工具客户端却一直读旧清单，或工具报错模型当成成功** | 查 `list_changed` 缓存与返回信封解析逻辑 | 在途 `tools/list` 是否缺少代次检查导致旧响应写回缓存（`pydantic-ai #14563`）；是否遗漏 `nextCursor` 自动分页（`openai-agents-python #4094`）；协议信封 `isError: true` 是否未转换成错误输出（`vercel/ai #25759`） |
| **前端工具卡片永久转圈、点击停止后状态混乱，或跨组织任务取消卡死** | 查 AG-UI 事件序列日志与 A2A 任务状态存储 | 工具抛错时是否漏发了 `TOOL_CALL_RESULT`（`ag-ui #3202`）；停止运行是否未闭合悬空文本/工具跨度（`#3670`）；`RUN_STARTED` 是否直接复用引用污染了输入消息（`#3500`）；A2A 停在 `INPUT_REQUIRED` 取消是否未主动落 `CANCELED`，或终态仍放行了迟到产出物（`a2a-js #887` / `a2a-java #1392`） |

## 面试深挖与上线核对

### 1. API、MCP、Script、CLI 和 Skills 怎么选？把内部接口全套一层 MCP 有什么隐患？

选型主要看三个问题：要不要跨宿主复用、逻辑能不能容忍概率误差，以及原始返回体积大不大。单一内部应用的高频读写直接调受控 API 最稳，需要同时开放给多个 IDE 或外部助手复用再封装 MCP。金额核算和格式校验下沉到确定性 Script，本地代码检索与长日志过滤优先受控 CLI 配管道，复杂领域操作步骤则做成按需加载的 Skills。

- **盲目全套 MCP 的隐患**：只有一个自研后端应用却把内部接口拆成一堆 MCP Server，拿不到跨宿主复用收益。相反，链路里凭空多出 JSON-RPC 序列化、长连接或子进程守护、404 会话过期续期、OAuth 令牌透传与协议版本联调等运维负担。
- **Skills 两阶段加载与安全边界**：阶段 1 只读 `SKILL.md` 头部的名称和简短描述。解析时要剥离 UTF-8 BOM、支持多行描述折叠，并跳过单个非 UTF-8 脏文件，避免拖垮整套索引（对照 `openai-agents-python #7038/#7000/#6279`）。阶段 2 命中后再读正文并限制目录穿越和字节上限。写权限和审批暂停必须留在代码层，绝不能写进技能文本里碰运气。

### 2. 工具数量上百个时，怎么控制上下文膨胀和 KV Cache 失效？又怎么防工具越权和 Tool Poisoning？

控膨胀和保缓存要靠互斥命名、首轮冻结核心工具前缀以及按需搜索延迟解锁。防越权和投毒则靠执行前二次准入复核、运行态隐式注入身份参数，以及外部工具目录和反向采样的低权威隔离。

- **稳前缀控膨胀**：跨来源工具统一加命名空间（如 `server__tool` 或稳定哈希前缀），防止同名静默覆盖，描述里写清何时不用并设字数上限。首轮只按固定顺序暴露高频核心工具，低频工具设 `defer_loading=True` 通过搜索按需解锁并持久化状态。若模型支持原生延迟工具引用或前缀已预注册统一分发入口，运行中途解锁或收到 `tools/list_changed` 可改发附带参数 Schema 的尾部增量消息保住 KV Cache 前缀（对照 `pydantic-ai #9405/#10906` / `vercel/ai #26407`）；普通函数调用接口则在阶段切换时集中更新 `tools` 列表。
- **执行前二次复核与隐式注入**：列出工具时的过滤只是减噪手段。真正派发执行前必须重验当前的 `(tenant_id, role, stage)` 与解锁态，再跑一遍强 Schema 校验，防模型复述旧工具名绕过阶段撤权（对照 `openai-agents-python #6143` / `vercel/ai #26260`）。`tenant_id`、`user_id` 等身份字段从模型 Schema 彻底拿掉，执行前由可信运行态覆盖注入，模型强传直接报越权（对照 `langgraph #7392/#9730`）。
- **防 Tool Poisoning**：注册工具时先扫零宽控制符和隐蔽劫持指令。外部低可信 MCP 工具通过统一门控暴露，把工具说明框进只读数据块，不混进系统提示词。其反向 `sampling` 请求一旦脱离当前绑定的运行上下文就默认拒绝，运行内也把 `systemPrompt` 降级包装成数据（对照 `pydantic-ai #16536/#18897/#18914`）。

### 3. MCP、A2A 和 AG-UI 分别解决什么问题？上线 MCP Streamable HTTP 最容易踩哪些坑？

这三条协议各管一条独立边界，彼此互补。MCP 负责模型接入外部工具与只读资源，A2A 负责跨组织或跨框架的异步黑盒任务协同，AG-UI 负责后端向前端推送标准化的运行、工具和状态事件流。单团队项目先用内部 API 配标准 SSE 起步，碰到对应的跨边界场景再按需引入。

- **MCP 会话清理与鉴权坑**：对分配了 `MCP-Session-Id` 的有状态 Streamable HTTP 服务，客户端结束或取消时应尽力在屏蔽取消保护下发完有界超时 `DELETE`，同时兼容服务端返回 `405`；`stdio` 模式同样要防 `CancelledError` 留下孤儿子进程（对照 `python-sdk #4063` / `pydantic-ai #16484`）。鉴权层须校验 Bearer `aud` 受众并拒收空 `scope`，后续 HTTP 请求持续携带协商后的 `MCP-Protocol-Version` 与会话标识（对照 `typescript-sdk #2929` / `litellm #60794`）。
- **MCP 重试与列表缓存坑**：遇到 5xx 超时或 HTTP 404 会话失效时，请求可能已经在服务端生效。重试与自动续期只能开放给显式标有 `readOnlyHint` 或 `idempotentHint` 的工具，写工具默认绝不自动重跑（对照 `vercel/ai #26533` / `openai-agents-python #6658`）。列表缓存要配代次计数器挡住 `list_changed` 在途脏回写，同时自动跟进 `nextCursor` 分页并控制单条事件不超过 1 MiB（对照 `pydantic-ai #14563` / `python-sdk #4051`）。
- **A2A 与 AG-UI 状态机边界**：A2A 要把 `INPUT_REQUIRED` 和 `AUTH_REQUIRED` 当成挂起态保持流开启，执行器退出后再取消也能由网关主动落到 `CANCELED`。任务一旦入终态就拒收迟到的 `Artifact`，客户端观测还要前向兼容未知状态码。AG-UI 则用单一事件工厂按帧内 `type` 解码，对 `RUN_STARTED` 输入消息深拷贝防污染，工具失败照常成对推 `TOOL_CALL_RESULT`，取消前先闭合全部打开跨度。

### 上线前核对清单

- [ ] 内部高频核心读写直连受控 API，确需跨宿主复用或外部治理再封装 MCP。确定性校验下沉脚本，长文本探索用受控 CLI，领域操作规范拆成两阶段渐进式 Skills 且标为软指导。
- [ ] `SKILL.md` 索引解析已去 UTF-8 BOM、支持多行描述折叠并跳过坏编码文件。按需加载正文时已校验目录边界防 `../` 穿越并限制字节上限（见 [tool_catalog_acl_and_skills_guard.py](../../snippets/tool_catalog_acl_and_skills_guard.py)）。
- [ ] 跨源工具目录已加互斥命名空间防同名与哈希冲突，活跃工具数和描述长度均设硬上限。低频工具走 `defer_loading` 搜索解锁并持久化，运行中变更走尾部增量通告保住头部 `tools` 前缀（协同 [prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)）。
- [ ] 工具执行前已做 TOCTOU 二次准入复核与强 Schema 校验，拦截原型污染键与未声明字段。`tenant_id`、`user_id` 已从模型 Schema 拿掉改由运行态注入；外部工具目录与反向 `sampling` 已降级隔离。
- [ ] MCP 服务端已校验 OAuth `token_url` 强 HTTPS、Bearer `aud` 受众与非空 `scope`，并按规范维护 `MCP-Protocol-Version` 与 `MCP-Session-Id`（404 失效重初始化、尽力发 `DELETE` 并容忍 `405`）。客户端已落地 `list_changed` 代次缓存、有界分页、1 MiB 限额、协议 `isError` 识别、有界屏蔽取消关流，以及仅限只读或幂等工具的 5xx/404 重试边界（见 [mcp_a2a_agui_protocol_guard.py](../../snippets/mcp_a2a_agui_protocol_guard.py)）。
- [ ] 引入 A2A 时已做到挂起不断流、无执行器取消不挂死、阻塞读先排空、终态拒收迟到产物且兼容未知状态码。引入 AG-UI 时已统一事件工厂、深拷贝 `RUN_STARTED` 输入、失败工具成对推 `TOOL_CALL_RESULT` 并在取消前闭合所有跨度。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸完整企业级多工具权限隔离、MCP 接入与 AI 网关治理实战见 [企业级 AI 网关 AegisGate](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=chapter08&utm_campaign=ai-agent-atlas) 与 [智能供应链协同 Agent 平台](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=chapter08&utm_campaign=ai-agent-atlas)）。

继续阅读：[第三卷 · 交互、协议与执行安全层导览](README.md) · [上一章：Streaming 流式断连止损与人工审批（HITL）](07-streaming-disconnect-and-hitl.md) · [下一章：Security 纵深防御、NL2SQL 安全与代码沙箱](09-security-nl2sql-and-sandbox.md) · [图鉴：4 组架构选型](../../diagrams/interview-4-tradeoffs/README.md) · [手机端：Tools & MCP 架构速览](../../diagrams/system-design-12-modules/10.png) · [高频面试 20 题速答](../../interview/top-20-questions.md)
