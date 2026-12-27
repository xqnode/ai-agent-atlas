# 第二卷 · 编排、协作与模型层（Orchestration · Multi-Agent · Model Router）

[返回全书地图](../README.md)

有了干净的上下文和可靠的知识检索之后，真正决定 Agent 是「能稳定交差的数字员工」还是「失控烧钱的死循环脚本」的，是**编排控制流与模型调度层**。

| 章节 | 标题与核心拆解 | 状态 | 配套图鉴与代码 |
| :--- | :--- | :---: | :--- |
| [**第 04 章**](04-agent-lifecycle-and-orchestration-patterns.md) | **Agent 运行全流程与 8 种核心编排模式**<br>全生命周期 5 步受控状态机与三态出口、四维共享硬预算与原始输出指纹检环、确定性编排（串行/路由/并行）vs 自主控制流（ReAct/Plan-and-Execute/反思）、外硬内柔选型与阶段回滚 | **已完稿** | [运行全流程 8 图](../../diagrams/agent-lifecycle/README.md) · [8 种核心模式 9 图](../../diagrams/agent-8-patterns/README.md) · [运行闭环硬熔断](../../snippets/agent_loop_circuit_breaker.py) · [路由并发与回滚](../../snippets/orchestration_router_fanout_guard.py) |
| [**第 05 章**](05-multi-agent-collaboration-and-boundaries.md) | **Multi-Agent 多智能体协作与拆分红线**<br>什么时候绝不该拆多 Agent（四笔隐性成本）；单 Agent / Sub-Agent / 多 Agent 三选一决策树；三大协作拓扑、最小交接契约、权限单调收窄与单点写库仲裁 | **已完稿** | [Multi-Agent 核心架构图](../../diagrams/system-design-12-modules/07.png) · [4 组架构选型图鉴](../../diagrams/interview-4-tradeoffs/README.md) · [委派防环与权限护栏](../../snippets/multi_agent_delegation_guard.py) · [单点写库仲裁器](../../snippets/multi_agent_write_arbiter.py) |
| [**第 06 章**](06-model-router-structured-output-and-failover.md) | **Model Router 模型路由、结构化输出与容灾**<br>统一 `LLM_*` 抽象层与按难度成本分层路由、Strict Schema 规范化与客户端强校验、有界安全自修正、流式首包前容灾切备与三态熔断器 | **已完稿** | [Model Router 架构速览](../../diagrams/system-design-12-modules/08.png) · [路由与流式容灾护栏](../../snippets/model_router_failover_guard.py) · [结构化输出与自修正](../../snippets/structured_output_schema_guard.py) |

## 核心架构图鉴速览（模块 06–08）

| 06 · Orchestration 编排循环 | 07 · Multi-Agent 多智能体 | 08 · Model Router 模型路由 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/06.png" width="280" alt="06 Orchestration 编排循环"> | <img src="../../diagrams/system-design-12-modules/07.png" width="280" alt="07 Multi-Agent 多智能体"> | <img src="../../diagrams/system-design-12-modules/08.png" width="280" alt="08 Model Router 模型路由"> |

## 本卷立刻可核对的工程要点与代码资产

1. **优先确定性编排**：能用固定步骤 + 条件分支写清的业务流程，不要硬上全自主循环，减少不可控步数与延迟。
2. **多 Agent 拆分要有硬理由**：只在需要上下文隔离、独立权限边界、不同规格模型分工或并行探索时再拆，写库必须收口到主控或确定性服务。
3. **生产防坑代码**：[Agent 运行闭环与四维硬熔断](../../snippets/agent_loop_circuit_breaker.py)（对齐 `langgraph #6676/#9417`、`openai-agents-python #6541/#4412`、`deer-flow #8248/#8531`、`pydantic-ai #19671`）· [白名单路由、异步快停与阶段回滚](../../snippets/orchestration_router_fanout_guard.py)（对齐 `crewAI #9437`、`langgraph #10205/#9630/#8557`、`agentscope #4593/#4698`）· [多智能体委派防环与权限护栏](../../snippets/multi_agent_delegation_guard.py)（对齐 `opencode #71074`、`crewAI #8369`、`pydantic-ai #16826/#19432/#19733`、`gptme #6607`、`deer-flow #9610/#9729/#9776`、`openai-agents-python #6883/#6950/#5418`、`langgraph #9400`、`DS-Bot #4638`）· [单点写库仲裁与异步协调](../../snippets/multi_agent_write_arbiter.py)（对齐 `deer-flow #9466`、`langgraph #9315/#10088`、`pydantic-ai #19671`）· [模型路由与流式容灾护栏](../../snippets/model_router_failover_guard.py)（对齐 `litellm #48701/#50741/#51176/#51953/#52913/#56487/#56907/#57803/#58124/#58488/#59438/#59713/#59719/#60425/#60682/#60686/#61509/#61511/#61518`、`pydantic-ai #14766/#15409/#15494/#16465/#19342/#20145`、`TanStack/ai #2305`）· [结构化输出与有界自修正](../../snippets/structured_output_schema_guard.py)（对齐 `pydantic-ai #14145/#14456/#15188/#19547`、`openai-agents-python #5272/#6251/#6830/#6913`、`TanStack/ai #1500/#2079`、`vercel/ai #26521/#26731`）
4. **关联面试追问**：[第 1 / 2 / 3 / 4 / 16 / 18 题速答](../../interview/top-20-questions.md)

上一卷：[第一卷 · 输入与知识层](../01-input-and-knowledge/README.md) · 精读：[第 04 章 · Agent 运行全流程与 8 种核心编排模式](04-agent-lifecycle-and-orchestration-patterns.md) · [第 05 章 · Multi-Agent 多智能体协作与拆分红线](05-multi-agent-collaboration-and-boundaries.md) · [第 06 章 · Model Router 模型路由、结构化输出与容灾](06-model-router-structured-output-and-failover.md) · 下一卷：[第三卷 · 交互、协议与执行安全层](../03-interaction-and-safety/README.md)
