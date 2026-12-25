# 第三卷 · 交互、协议与执行安全层（Streaming · Tools & MCP · Security）

[返回全书地图](../README.md)

只要 Agent 开始真正「动手」——查生产数据库、调外部 API、执行代码、向前端流式推送或触发下单与退款，工程风险就会呈指数级放大。本卷聚焦所有**接触真实外部世界与业务写库的安全闸门**：

- **第 07 章 · Streaming 流式断连止损与人工审批（HITL）**：SSE vs WebSocket 选型、`fetch POST` 无自动重连真相、服务端/客户端/调用层断连止损与 `max_tokens` 静默截断识别、代码层暂停审批 + 过期证据复核 + 单事务幂等键防重。
- **第 08 章 · Tools、MCP、Skills 与交互协议（A2A / AG-UI）**：API / MCP / Script / CLI 四选一决策表、工具 Schema 互斥命名与按权限子集裁剪、MCP / A2A / AG-UI 三条协议线边界。
- **第 09 章 · Security 纵深防御、NL2SQL 安全与代码沙箱**：直接注入与间接注入隔离、为什么绝不能靠 Prompt 防删库、只读数据库账号 + AST 白名单 + 强制 `LIMIT`、代码沙箱最小权限边界。

## 核心架构图鉴速览（模块 09–11）

| 09 · Streaming 流式与审批 | 10 · Tools & MCP 工具边界 | 11 · Security 护栏与沙箱 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/09.png" width="280" alt="09 Streaming 流式与审批"> | <img src="../../diagrams/system-design-12-modules/10.png" width="280" alt="10 Tools and MCP 工具边界"> | <img src="../../diagrams/system-design-12-modules/11.png" width="280" alt="11 Security 护栏与沙箱"> |

## 本卷立刻可跑的代码资产

- **零依赖 3 分钟模板**：[模板 02 · 代码层人工确认暂停（HITL）+ 8 线程并发幂等防重 + 过期证据拦截](../../starters/02-agent-hitl-idempotent/README.md)
- **50 行生产防坑代码**：
  - [SSE 断连上游清理与 `max_tokens` 截断识别](../../snippets/sse_cancel_and_truncation.py)（附 LightRAG `#5196`/`#5251`、TanStack/ai `#2492` 上游出处）
  - [工具调用重复结束信号与幂等重放守卫](../../snippets/tool_idempotency_guard.py)（附 vercel/ai `#26514` 上游出处）
- **高频面试关联**：[第 2 / 5 / 8 / 9 / 13 / 14 / 15 / 16 / 19 题速答](../../interview/top-20-questions.md)

> [!NOTE]
> 本卷 3 篇完整深挖正文（含 SSE 流式断连开源 PR 6 页专题图鉴）将于 `v2.0.0` 完整上线。

---

上一卷：[第二卷 · 编排、协作与模型层](../02-orchestration-and-model/README.md) · 下一卷：[第四卷 · 运行、治理与离线评测层](../04-runtime-and-evals/README.md)
