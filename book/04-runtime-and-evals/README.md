# 第四卷 · 运行、治理与离线评测层（Harness · Observability · Evals）

[返回全书地图](../README.md)

Demo 能跑通一次不难，难的是跑 1,000 次不死循环、服务重启不丢进度、账单暴涨 1 分钟定位根因、改完两句 Prompt 敢放心发版不把老场景改崩。本卷把**上线后长期稳跑的最后三块拼图**一次讲透：

| 章节 | 标题与核心拆解 | 状态 | 配套图鉴与代码 |
| :--- | :--- | :---: | :--- |
| [**第 10 章**](10-harness-engineering-and-checkpoint-recovery.md) | **Harness 工程 4 层与长任务断点恢复**<br>Harness 4 层生产底座收敛与三组边界、为什么不能把 `messages` 当进度真相、版本化持久化检查点与围栏租约接管、写前副作用账本与 `unknown_outcome` 崩溃对账、确定性执行校验闭环与外置 `ProgressLedger` 防漂移 | **已完稿** | [Harness 4 层 7 张图鉴](../../diagrams/harness-4-layers/README.md) · [断点恢复速览](../../diagrams/system-design-12-modules/12.png) · [持久化检查点守卫](../../snippets/harness_durable_checkpoint_guard.py) · [真实执行校验闭环](../../snippets/execution_verification_loop_guard.py) |
| **第 11 章** | **Observability 可观测、线上排障与 Token 成本治理**<br>全链路 Trace / Replay 关键字段、延迟与账单飙升 4 步排障法、并发预算账本与租户缓存隔离 | 规划中 | [观测成本速览](../../diagrams/system-design-12-modules/13.png) |
| **第 12 章** | **Eval Harness 离线评测与发版防退化**<br>为什么手测 3～5 条必翻车、50 题冷启动评测集三源配比与 Dev/Holdout 隔离、核真实环境状态而非只看回复、波动方差与 P95 陷阱 | 规划中 | [Eval 离线评测 8 张图鉴](../../diagrams/eval-harness/README.md) · [离线评测速览](../../diagrams/system-design-12-modules/14.png) |

## 核心架构图鉴速览（模块 12–14）

| 12 · Harness 断点与恢复 | 13 · Observability 观测成本 | 14 · Evals 离线评测 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/12.png" width="280" alt="12 Harness 断点与恢复"> | <img src="../../diagrams/system-design-12-modules/13.png" width="280" alt="13 Observability 观测成本"> | <img src="../../diagrams/system-design-12-modules/14.png" width="280" alt="14 Evals 离线评测"> |

## 本卷立刻可跑的代码资产

- **可直接复制的生产防坑代码**：
  - [长任务显式权威状态机、SQLite 持久化检查点、围栏租约与崩溃副作用对账守卫](../../snippets/harness_durable_checkpoint_guard.py)（对齐 `pydantic-ai #11406/#11413/#13670/#14164/#14642/#14787/#15577/#16459/#16814/#16826/#17852/#17874/#18372/#18818/#19093/#19741`、`langgraph #7582/#8548/#9290/#9315/#9772/#10097`、`openai-agents-python #5628/#6976/#7020`、`deer-flow #6876/#7093`、`dify #47716`、`OpenHands #14637`、`temporalio/sdk-python #1643`）
  - [真实执行校验闭环、外置进度账本（ProgressLedger）、产物哈希清单与防误杀停滞降级守卫](../../snippets/execution_verification_loop_guard.py)（对齐 `pydantic-ai #13733/#13745/#15601/#16472/#18985`、`deer-flow #9413`）
- **专题架构图鉴**：[Agent Harness 工程 4 层架构图鉴（7 张）](../../diagrams/harness-4-layers/README.md) · [Agent 离线评测（Eval Harness）4 关图鉴（8 张）](../../diagrams/eval-harness/README.md)
- **关联面试追问**：[第 10 / 20 题速答](../../interview/top-20-questions.md) · 实跑参考：[模板 01 分组离线评测脚本](../../starters/01-rag-hybrid-acl/demo.py) · [模板 02 人工确认暂停与幂等落库](../../starters/02-agent-hitl-idempotent/README.md)

> [!NOTE]
> 第 10 章《Harness 工程 4 层与长任务断点恢复》已完稿上线（配齐 3 张专属工程机制图与 2 段零依赖生产防坑守卫代码）；第 11、12 章将于后续里程碑补齐。

---

上一卷：[第三卷 · 交互、协议与执行安全层](../03-interaction-and-safety/README.md) · 精读：[第 10 章](10-harness-engineering-and-checkpoint-recovery.md) · 下一卷：[第五卷 · 生产排障与前沿导读](../05-troubleshooting-and-reading/README.md)
