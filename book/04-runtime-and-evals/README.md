# 第四卷 · 运行、治理与离线评测层（Harness · Observability · Evals）

[返回全书地图](../README.md)

Demo 能跑通一次不难，难的是跑 1,000 次不死循环、服务重启不丢进度、账单暴涨 1 分钟定位根因、改完两句 Prompt 敢放心发版不把老场景改崩。本卷把**上线后长期稳跑的最后三块拼图**一次讲透：

- **第 10 章 · Harness 工程 4 层与长任务断点恢复**：执行循环与硬预算、上下文分层压缩、权限门禁与检查点持久化、真实执行校验闭环与显式权威状态机。
- **第 11 章 · Observability 可观测、线上排障与 Token 成本治理**：全链路 Trace / Replay 关键字段、延迟与账单飙升 4 步排障法、并发预算账本与租户缓存隔离。
- **第 12 章 · Eval Harness 离线评测与发版防退化**：为什么手测 3～5 条必翻车、50 题冷启动评测集三源配比与 Dev/Holdout 隔离、核真实环境状态而非只看回复、波动方差与 P95 陷阱。

## 核心架构图鉴速览（模块 12–14）

| 12 · Harness 断点与恢复 | 13 · Observability 观测成本 | 14 · Evals 离线评测 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/12.png" width="280" alt="12 Harness 断点与恢复"> | <img src="../../diagrams/system-design-12-modules/13.png" width="280" alt="13 Observability 观测成本"> | <img src="../../diagrams/system-design-12-modules/14.png" width="280" alt="14 Evals 离线评测"> |

## 本卷立刻可核对的工程要点

1. **状态外置，不把消息历史当唯一真相**：任务处于等待审批、等待回调或暂停时，应持久化显式状态与剩余预算，而不是靠聊天记录猜进度。
2. **先立确定性断言，再补 LLM-as-a-Judge**：格式校验、工具选型、SQL 合法性、越权 0 泄露必须用确定性脚本锁死在 CI 里。
3. **关联面试追问**：[第 10 / 20 题速答](../../interview/top-20-questions.md) · 实跑参考：[模板 01 分组离线评测脚本](../../starters/01-rag-hybrid-acl/demo.py)

> [!NOTE]
> 本卷 3 篇完整深挖正文（含 Harness 工程 4 层 7 页图鉴与 Eval Harness 8 页图鉴）将于 `v2.0.0` 完整上线。

---

上一卷：[第三卷 · 交互、协议与执行安全层](../03-interaction-and-safety/README.md) · 下一卷：[第五卷 · 生产排障与前沿导读](../05-troubleshooting-and-reading/README.md)
