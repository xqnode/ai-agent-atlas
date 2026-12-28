# 第三卷 · 交互、协议与执行安全层（Streaming · Tools & MCP · Security）

[返回全书地图](../README.md)

只要 Agent 开始真正「动手」——查生产数据库、调外部 API、执行代码、向前端流式推送或触发下单与退款，工程风险就会呈指数级放大。本卷聚焦所有**接触真实外部世界与业务写库的安全闸门**：

| 章节 | 标题与核心拆解 | 状态 | 配套图鉴与代码 |
| :--- | :--- | :---: | :--- |
| [**第 07 章**](07-streaming-disconnect-and-hitl.md) | **Streaming 流式断连止损与人工审批（HITL）**<br>SSE vs WebSocket 选型、`fetch POST` 无自动重连真相与注释心跳续传、客户端/网关/调用层三层断连止损与 `max_tokens` 单调锁存、代码层暂停审批 + 过期证据复核 + 单事务幂等账本 | **已完稿** | [流式与审批架构速览](../../diagrams/system-design-12-modules/09.png) · [SSE 断连开源 PR 6 图](../../diagrams/sse-disconnect-prs/README.md) · [模板 02：HITL 并发幂等](../../starters/02-agent-hitl-idempotent/README.md) · [流式止损与截断封装](../../snippets/sse_cancel_and_truncation.py) · [HITL 检查点守卫](../../snippets/hitl_approval_checkpoint_guard.py) · [工具幂等防重](../../snippets/tool_idempotency_guard.py) |
| [**第 08 章**](08-tools-mcp-skills-and-protocols.md) | **Tools、MCP、Skills 与交互协议（A2A / AG-UI）**<br>API / MCP / Script / CLI / Skills 五载体选型与渐进式加载、工具互斥命名 + 冻结前缀延迟解锁 + TOCTOU 二次复核 + 隐式身份注入与防投毒、MCP / A2A / AG-UI 三条协议线边界与生产防坑 | **已完稿** | [Tools & MCP 架构速览](../../diagrams/system-design-12-modules/10.png) · [4 组架构选型图鉴](../../diagrams/interview-4-tradeoffs/README.md) · [工具目录与技能加载守卫](../../snippets/tool_catalog_acl_and_skills_guard.py) · [MCP / A2A / AG-UI 协议守卫](../../snippets/mcp_a2a_agui_protocol_guard.py) |
| [**第 09 章**](09-security-nl2sql-and-sandbox.md) | **Security 纵深防御、NL2SQL 安全与代码沙箱**<br>直接注入与间接注入隔离、为什么绝不能靠 Prompt 防删库、四道纵深防御与流式滑窗脱敏、只读数据库账号 + AST 白名单 + 租户重写 + 强制 `LIMIT`、代码沙箱最小权限边界与出站 SSRF / 密钥代理隔离 | **已完稿** | [Security 护栏与沙箱](../../diagrams/system-design-12-modules/11.png) · [纵深防御与 NL2SQL 守卫](../../snippets/security_defense_and_nl2sql_guard.py) · [代码沙箱最小权限守卫](../../snippets/code_sandbox_boundary_guard.py) |

## 核心架构图鉴速览（模块 09–11）

| 09 · Streaming 流式与审批 | 10 · Tools & MCP 工具边界 | 11 · Security 护栏与沙箱 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/09.png" width="280" alt="09 Streaming 流式与审批"> | <img src="../../diagrams/system-design-12-modules/10.png" width="280" alt="10 Tools and MCP 工具边界"> | <img src="../../diagrams/system-design-12-modules/11.png" width="280" alt="11 Security 护栏与沙箱"> |

## 本卷立刻可跑的代码资产

- **零依赖 3 分钟模板**：[模板 02 · 代码层人工确认暂停（HITL）+ 8 线程并发幂等防重 + 过期证据拦截](../../starters/02-agent-hitl-idempotent/README.md)
- **可直接复制的生产防坑代码**：
  - [SSE 流式断连止损、静默保活与 `max_tokens` 单调锁存](../../snippets/sse_cancel_and_truncation.py)（对齐 `LightRAG #5196/#5251/#5252`、`TanStack/ai #2492`、`CowAgent #4352/#4379`、`litellm #37322/#51768/#52088/#56957/#58209/#60612`、`dify #47420`、`sub2api #9673`、`cherry-studio #27656`、`opencodex #9932`、`vercel/ai #26512`、`browser-use #6808`、`semantic-router #9055`）
  - [HITL 代码层暂停审批、过期证据复核与单事务幂等守卫](../../snippets/hitl_approval_checkpoint_guard.py)（对齐 `langgraph #9103/#9315/#9406/#10088`、`openai-agents-python #6862/#7023`、`pydantic-ai #17176/#18446/#18518/#19723`、`vercel/ai #26514`）
  - [工具调用重复结束信号与幂等重放守卫](../../snippets/tool_idempotency_guard.py)（对齐 `vercel/ai #26514`）
  - [工具目录治理、动态子集裁剪、隐式参数注入、防 Tool Poisoning 与 Skills 渐进式加载守卫](../../snippets/tool_catalog_acl_and_skills_guard.py)（对齐 `openai-agents-python #4632/#6143/#6279/#7000/#7038`、`pydantic-ai #9405/#10906/#16536/#18897/#18914/#19236`、`vercel/ai #25576/#26260/#26407`、`langgraph #7392/#9728/#9730`）
  - [MCP / A2A / AG-UI 三协议线生命周期、鉴权与状态机守卫](../../snippets/mcp_a2a_agui_protocol_guard.py)（对齐 `modelcontextprotocol/python-sdk #4035/#4051/#4053/#4063/#4170`、`typescript-sdk #2597/#2929`、`litellm #57915/#60794`、`pydantic-ai #14563/#16415/#16484`、`openai-agents-python #4094/#6658/#6663`、`vercel/ai #25759/#26533/#26658`、`a2aproject #625/#887/#1315/#1392/#1704`、`ag-ui #3202/#3500/#3542/#3670`）
  - [纵深防御（注入隔离、动作策略闸门、流式滑窗脱敏）与 NL2SQL 词法白名单/租户重写/物理只读守卫](../../snippets/security_defense_and_nl2sql_guard.py)（对齐 `openai-agents-python #6829/#6880/#6951`、`litellm #58821/#59303/#59320/#59756/#60697/#61708`、`OWASP #3256`、`PayloadsAllTheThings #882`、`awslabs/mcp #4373/#4627/#5231/#5297`、`OneUptime #16520`、`mycli #2610/#2613`、`sq #2236`）
  - [代码执行沙箱最小权限规格、AST 预检、出站 SSRF/IP 钉死、密钥代理占位与产物回传守卫](../../snippets/code_sandbox_boundary_guard.py)（对齐 `dify #39867/#44841/#44880/#46489/#48709`、`deer-flow #9059/#9358/#9723`、`pydantic-ai #17600/#18536/#18544`、`OneUptime #16636`、`e2b-dev/E2B #2189/#2237`、`openai-agents-python #6914/#6983`）
- **专题实证图鉴**：[大模型 SSE 断连与流式静默截断 · 开源 PR 实证图鉴（6 张）](../../diagrams/sse-disconnect-prs/README.md)
- **高频面试关联**：[第 2 / 5 / 8 / 9 / 11 / 13 / 14 / 15 / 16 / 19 题速答](../../interview/top-20-questions.md)

> [!NOTE]
> 第三卷 3 章（第 07、08、09 章）已全部完稿上线，配齐 9 张章节专属工程机制图与 7 段零依赖生产防坑守卫代码，均已纳入跨版本全量回归测试。

---

上一卷：[第二卷 · 编排、协作与模型层](../02-orchestration-and-model/README.md) · 精读：[第 07 章](07-streaming-disconnect-and-hitl.md) · [第 08 章](08-tools-mcp-skills-and-protocols.md) · [第 09 章](09-security-nl2sql-and-sandbox.md) · 下一卷：[第四卷 · 运行、治理与离线评测层](../04-runtime-and-evals/README.md)
