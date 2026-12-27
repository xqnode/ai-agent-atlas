# 第 05 章：Multi-Agent 多智能体协作与拆分红线

[返回第二卷导览](README.md) · [手机端：Multi-Agent 架构速览](../../diagrams/system-design-12-modules/07.png) · [手机端：4 组架构选型图鉴](../../diagrams/interview-4-tradeoffs/README.md) · [源码：委派防环与权限护栏](../../snippets/multi_agent_delegation_guard.py) · [源码：单点写库仲裁器](../../snippets/multi_agent_write_arbiter.py)

在 OpenAI Agents SDK 的移交修复记录里，一个工具刚查完内部数据、另一个工具还在等审批时，恢复移交曾绕过消息过滤器，把本该隐藏的工具结果直接送给下游 Agent。过滤后遗留的孤立工具调用还会触发下游接口报错。在 OpenCode、CrewAI 与 PydanticAI 的真实上游修复中，还出现过子 Agent 反向回呼根父会话、主管 Agent 重复启动时委派给自己的环路故障。更有甚者，父模型写出的「用户已批准删除」被直接当成终端用户原话下发给子 Agent，造成越权风险。

在 DeerFlow、LangGraph 与多个多智能体编排仓里，并发写脏与空转循环同样反复发生。两个并发 Worker 在无行锁的 SQLite 上同时抢占任务槽位，直接击穿并发上限。并行子图恢复单个中断点时重跑已完成兄弟节点的外部写库，跨角色移交还在无新进展时一夜循环拆出三千多条空会话段（对应上游修复细节与直链见后文各节）。

根因在于把单 Agent 配上确定性状态图就能跑稳的链路，硬拆成了多角色接力，却没在代码层管住谁能派给谁、能拿哪些权限、该传什么上下文以及由谁落库。多加一层委派，延迟变长、缓存变碎，原本可控的权限和并发小漏洞也会被顺着调用链放大。

解法要从少拆开始：单 Agent 能跑稳就绝不硬拆。真要上主从 Sub-Agent 或多 Agent 时，用协调代码锁死委派深度、防环和权限边界。传给下游的上下文先做白名单裁剪再发，子 Agent 只回字段受限的结构化回执和变更提案，正式写库统一收口给主控或确定性服务。

## 什么时候绝不该拆多 Agent：四笔隐性账与三选一决策树

日常说的「Sub-Agent」和多 Agent 并不是互斥概念，它本质上是**主从协作型多智能体**，由一个主控负责拆单和收口，多个子 Agent 在独立窗口跑完回报。做架构选型时，直接看单 Agent 有没有碰到真实的工程瓶颈，不用在名词上纠结。

在单 Agent 加上按需 Skill 和有界状态图（见第 04 章）就能稳定达标的场景下，硬拆多 Agent 会立刻付出四笔隐性成本：

- **通信税与尾延迟叠加**：每多一次派单和回传就多一轮模型推理，串行链路 P95 耗时成倍拉长。
- **Token 翻倍与前缀缓存碎裂**：每个子角色都要重读系统提示、规则约束与任务背景，静态前缀难以复用（对照第 01 章缓存布局）。
- **传话失真与同质盲区**：上下文经过二次转述，关键数字、约束口径和原始报错极易丢漏。同家族模型在共享群聊里按顺序发言，后发言者还会被前一位结论锚定，彼此附和放过明显硬伤。
- **排障黑盒与写库竞态**：运行轨迹分散在多条子会话里，线上出错很难单链复现。多个 Worker 同时写同一份业务记录，更是直接引入覆盖与死锁风险。

<p align="center">
  <img src="assets/13-multi-agent-split-decision-tree.png" width="760" alt="单 Agent、Sub-Agent 与多 Agent 三选一硬决策树">
</p>

做技术选型时，先拿单 Agent 跑通固定离线评测集定下基线。只有实测遇到下面四类具体瓶颈里的至少一种，才按隔离需求逐档升级：

| 拆分瓶颈 | 单 Agent 的真实卡点 | 对应升级档位与收益 | 必须核对的反面代价 |
| :--- | :--- | :--- | :--- |
| **瓶颈 1 · 上下文窗口污染** | 扫几十个源码文件、翻长日志或深检索时，海量中间原文挤爆主对话注意力 | 升档 **主从 Sub-Agent**：子窗口吞掉原始噪音，只向主控回传精炼摘要与出处 | 若子任务只需 1～2 次工具查询，拆子 Agent 反而多花初始化 Token |
| **瓶颈 2 · 权限与沙箱隔离** | 读不可信外部网页/工单与核心写库工具混在同一会话，间接注入可诱导越权 | 升档 **主从 Sub-Agent** 或 **多 Agent**：外部读取放只读隔离沙箱，写库凭证只留主控 | 必须由代码层强制收窄权限，不能只靠提示词嘱咐子 Agent 别写库 |
| **瓶颈 3 · 异构模型分层降本** | 全程用高价强推理模型跑十几轮重复检索与机械扫描，单次账单不可承受 | 升档 **异构分工**：强模型拆解规划，高频重复子任务交给低价快模型执行 | 优先「强模型定方向 → 弱模型续跑」省缓存写费；若弱模型连续失败可受控回退一次，切忌无上限来回切换（见 [semantic-router #10110](https://github.com/vllm-project/semantic-router/pull/10110)） |
| **瓶颈 4 · 独立并行与隔离盲审** | 多路无依赖查证串行太慢，或高危代码/架构方案需要打破单模型自恋盲区 | 升档 **并行 Sub-Agent** 或 **跨家族多 Agent 盲审**：并发提速、首轮完全隔离防附和 | 严禁同家族多角色共享群聊投票，能用单测或静态检查裁决的直接用代码定案 |

> 升级铁律：每多引入一层 Sub-Agent 或独立角色，都要拿同一套离线评测集跑消融对照。退回单 Agent 后通过率不降、延迟和账单更低，就立刻砍掉多余角色（手机端速查另见[4 组架构选型图鉴](../../diagrams/interview-4-tradeoffs/README.md)）。

## 三大协作拓扑与状态边界：Supervisor、Handoff 与 Swarm

确认必须拆多 Agent 之后，先定死控制权归谁管、状态怎么交接，再去选编排框架。生产中常见的多智能体拓扑归结为三类：

<p align="center">
  <img src="assets/14-multi-agent-topologies-and-handoff-contract.png" width="760" alt="三大协作拓扑对照与最小交接契约">
</p>

| 协作拓扑 | 控制权与状态流向 | 优先适用场景 | 高发失效点 | 必配确定性收敛护栏 |
| :--- | :--- | :--- | :--- | :--- |
| **01 Supervisor 主控分发**（生产首选） | 主控统一拆单、控预算与收口汇总，子 Agent 只拿子任务并在独立窗口执行 | 供应链比价核验、企业多源数据分析、长代码仓并行调研 | 主控重复委派自己、子级反向回呼父级、子任务耗尽全局预算 | 深度上限（通常 `<= 2`）、祖先链防环、集中 `max_calls` 配额、写库只归主控 |
| **02 Handoff 控制权移交** | 当前 Agent 将会话主控权交接给专岗 Agent，由接手方直接面向用户或下一节点 | 客服分诊转退款/售后专席、多阶段工单、工作就绪后单向降配续跑 | 过滤漏掉敏感工具结果、裁剪后留孤立 `tool_call` 报 400、两角色来回乒乓 | 白名单 `input_filter`、孤立调用配对裁剪、空推进与总跳数熔断、非法参数可恢复反馈 |
| **03 Swarm 共享板协作** | 多角色并行围绕受控共享板发帖质证，靠硬规则收口而不靠自由群聊投票 | 高危架构/代码跨家族独立盲审、复杂排障多视角交叉取证 | 同家族群聊互相附和放过硬伤、轮次无界空转、多角色抢写同一状态 | 首轮零共享盲跑只喂一手证据、跨家族异构、单测/规则优先裁决、限 1～2 轮未决转人工 |

三种拓扑里，**企业业务系统默认选 Supervisor 主控分发**。它的状态所有权最单一，全局进度、预算账本、租户身份和最终写库都握在主控手里。无论哪个子 Agent 失败、超时或输出脏数据，主控都能局部重试、降级或安全中止，不会把整条会话交丢。

使用 Handoff 时，最容易被忽略的是「移交时机与方向」。在 `vllm-project/semantic-router` 的计划移交实现（[PR #10110](https://github.com/vllm-project/semantic-router/pull/10110) 与 [PR #10153](https://github.com/vllm-project/semantic-router/pull/10153)）里，维护者专门收紧了触发条件。只有确认强模型已经产生实质编辑动作、且运行验证无报错，才把后续工具循环交给低价模型续跑。若弱模型连续失败达到阈值（默认 3 次），只允许受控回退原强模型一次，禁止来回横跳。还没产出实质进展就盲目移交，只会白付交接税。

至于 Swarm 共享板或多人评审场景，**绝对不要做成「三个同款模型进群聊三轮再少数服从多数」**。正确落地依赖四条硬约束：

- **首轮完全盲跑**：各评审员互不可见，只喂原始代码、Diff 或日志一手证据，禁塞执行方自辩词。
- **跨家族异构分工**：生成与审查尽量跨模型家族分离，打破同源模型的共同盲区。
- **确定性工具优先裁决**：能跑单测、AST 校验或离线回放的分歧直接由执行结果定案，不做模型投票。
- **硬控轮次与人工收口**：交叉质证严格限 1～2 轮，未决高危分歧连同双方实据直接转交人工拍板。

## 最小交接契约、权限收窄与防环熔断：上游真实现场与代码防线

把多智能体跑上生产环境后，故障大多出在跨 Agent 的交接处。下面四组已合入上游 PR 都是实打实的线上坑：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **反向回呼祖先、自委派与分布式配额击穿**<br>[anomalyco/opencode PR #71074](https://github.com/anomalyco/opencode/pull/71074)（关 [#71072](https://github.com/anomalyco/opencode/issues/71072)）· [crewAIInc/crewAI PR #8369](https://github.com/crewAIInc/crewAI/pull/8369)（关 [#8368](https://github.com/crewAIInc/crewAI/issues/8368)）· [pydantic/pydantic-ai PR #16826](https://github.com/pydantic/pydantic-ai/pull/16826)（关 [#16809](https://github.com/pydantic/pydantic-ai/issues/16809)） | `opencode` 仅拦截带 `parentID` 的目标，而根父会话无 `parentID`，导致子 Agent 反向回呼父级成环；`crewAI` 重复 `kickoff` 时主管残留委派工具委派给自己；`pydantic-ai` 把 `max_calls` 记在单 Worker 内存里，分布式下配额失效 | 协调层集中维护不可伪造的 `DelegationEnvelope` 与祖先血缘链 `lineage`：拦截 `target == current` 与 `target in lineage`，显式锁死 `max_depth`、`max_fanout` 与集中原子 `max_calls` |
| **委派文本冒充用户审批与无人值守越权**<br>[pydantic/pydantic-ai PR #19432](https://github.com/pydantic/pydantic-ai/pull/19432)（关 [#19406](https://github.com/pydantic/pydantic-ai/issues/19406)）· [#19733](https://github.com/pydantic/pydantic-ai/pull/19733)（关 [#19667](https://github.com/pydantic/pydantic-ai/issues/19667)）· [gptme/gptme PR #6607](https://github.com/gptme/gptme/pull/6607) · [bytedance/deer-flow PR #9610](https://github.com/bytedance/deer-flow/pull/9610)（关 [#9609](https://github.com/bytedance/deer-flow/issues/9609)）· [#9729](https://github.com/bytedance/deer-flow/pull/9729)（关 [#9728](https://github.com/bytedance/deer-flow/issues/9728)） | 父模型写的任务文本被当成 `UserPromptPart` 传给子 Agent，可伪造「用户已批准删除」；无人值守后台子 Agent 曾默认选「允许」放行工具；主控被拒的操作转给子 Agent 后，既没重核实时权限，父级日志也看不到子 Agent 的拒绝记录 | 权限按 `parent ∩ requested` 缩小，宿主提供实时策略快照后同步取交集（敏感或写权限场景开 `require_live_policy=True` 缺快照直接拒绝）；强制降级 `authority_source=delegated_agent` 并锁死 `tenant_id/user_id/run_id`；默认子 Agent 只读、无人值守写权限 fail-closed，所有拒收带 `is_subagent=True` 写回父账本 |
| **移交泄露敏感结果、留孤立调用与标签膨胀**<br>[openai/openai-agents-python PR #6883](https://github.com/openai/openai-agents-python/pull/6883)（关 [#6881](https://github.com/openai/openai-agents-python/issues/6881)）· [#6950](https://github.com/openai/openai-agents-python/pull/6950)（关 [#6947](https://github.com/openai/openai-agents-python/issues/6947)）· [#5418](https://github.com/openai/openai-agents-python/pull/5418)（关 [#5392](https://github.com/openai/openai-agents-python/issues/5392)）· [langchain-ai/langgraph PR #9400](https://github.com/langchain-ai/langgraph/pull/9400)（关 [#9084](https://github.com/langchain-ai/langgraph/issues/9084)） | 审批恢复后的移交把已完成查询误归为历史，绕过 `input_filter` 泄露给下游；过滤工具输出后遗留孤立 `tool_call`；非法移交参数直接炸毁整条运行；多层子图重复合并父配置导致标签按 `2^depth` 复制 | 按白名单过滤历史并按紧随连续轮次做 `(call_id, tool_name)` 配对裁剪（拒收 `name` 与 `function.name` 冲突、禁跨普通消息配对、清掉空壳 `assistant` 轮次）；标签继承保序去重并限上限；模型侧非法委派参数统一返回可恢复反馈而不扣配额 |
| **脏数值崩库与无进展空移交死循环**<br>[bytedance/deer-flow PR #9776](https://github.com/bytedance/deer-flow/pull/9776)（关 [#9760](https://github.com/bytedance/deer-flow/issues/9760)）· [Fei-Craft/DS-Bot PR #4638](https://github.com/Fei-Craft/DS-Bot/pull/4638)（关 [#4627](https://github.com/Fei-Craft/DS-Bot/issues/4627)）· [vllm-project/semantic-router PR #10153](https://github.com/vllm-project/semantic-router/pull/10153)（关 [#10152](https://github.com/vllm-project/semantic-router/issues/10152)） | 子 Agent 步骤参数带 `NaN` / `Inf` / `1e400` 导致历史接口 JSON 编码崩溃；群聊成员在重记忆触发阈值时反复空交接，一夜刷出 3718 段无消息空分片；未产生实质修改就提前移交引发来回退回 | 最小回执 `HandoffReceipt` 强制核对 `(task_id, agent_id, tenant_id)`、限长摘要并递归拒收非有限浮点与循环引用；`HandoffLoopBreaker` 对产物状态算指纹，连续空移交或无进展乒乓立即熔断 |

跨 Agent 交接时不要把整段聊天记录直接灌给下游。更稳的做法是在协调入口签发一份带血缘链和权限边界的信封，并要求子 Agent 返回字段受限的结构化回执。下面直接调用配套护栏验证这套准入与清洗逻辑：

```python
import sys
sys.path.insert(0, "snippets")  # 加载配套零依赖委派拓扑与权限收窄护栏
from multi_agent_delegation_guard import DelegationLedger, DelegationPolicy, HandoffLoopBreaker, PrincipalContext

# 1. 主控初始化委派总账：锁死深度<=2、单 Agent 调用配额与默认只读子 Agent 红线
ledger = DelegationLedger(DelegationPolicy(max_depth=2, max_total_delegations=4, max_calls_per_agent={"sql_analyst": 1}))
root = ledger.create_root(
    agent_id="supervisor",
    principal=PrincipalContext("tenant_a", "u_1001", "run_01", frozenset({"read:orders", "write:orders"}), write_allowed=True),
    task_brief="核查华东仓缺货风险",
    tags=["supply-chain"],
)

# 2. 拦截自委派与后台无人值守向子 Agent 下发写权限（自动带 is_subagent=True 记入父审计）
assert ledger.request_delegation(root, target_agent_id="supervisor", requested_scopes={"read:orders"}, task_brief="self").reason == "self_delegation_blocked"
assert ledger.request_delegation(root, target_agent_id="sql_analyst", requested_scopes={"write:orders"}, task_brief="改库存").reason == "unattended_or_disallowed_write_scope"

# 3. 合法只读派单：敏感工具结果按白名单过滤并自动裁剪孤立 tool_call，标签去重防 2^depth 膨胀
raw_msgs = [
    {"role": "user", "content": "查华东仓库存"},
    {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "secret_cost", "arguments": "{}"}]},
    {"role": "tool", "tool_call_id": "c1", "name": "secret_cost", "content": "底价 62 折"},
    {"role": "assistant", "content": "转交数据分析员核查缺货量。"},
]
granted = ledger.request_delegation(
    root,
    target_agent_id="sql_analyst",
    requested_scopes={"read:orders"},
    live_policy_scopes={"read:orders"},
    task_brief="统计缺货 SKU",
    tags=["supply-chain", "readonly"],
    context_messages=raw_msgs,
    keep_tool_messages=False,
)
assert granted.allowed and granted.envelope is not None
child = granted.envelope
assert child.principal.authority_source == "delegated_agent" and child.tags == ("supply-chain", "readonly")
assert [m["role"] for m in child.context_messages] == ["user", "assistant"]  # 敏感工具与空壳调用已清零

# 4. 拦截子 Agent 反向回呼祖先、拦截带 NaN 的脏回执，以及拦截无进展乒乓移交
assert ledger.request_delegation(child, target_agent_id="supervisor", requested_scopes={"read:orders"}, task_brief="回呼父级").reason == "ancestor_cycle_blocked"
bad = ledger.validate_receipt(child, {"task_id": child.task_id, "agent_id": "sql_analyst", "tenant_id": "tenant_a", "status": "ok", "summary": "ok", "artifacts": {"ratio": float("nan")}})
assert (not bad.valid) and bad.reason == "unsafe_or_non_json_payload"
hb = HandoffLoopBreaker(max_hops=4, max_empty_handoffs=2, max_ping_pong_repeats=2)
assert hb.record_handoff("triage", "analyst", artifact_state={"step": 1}).allowed
assert hb.record_handoff("analyst", "triage", artifact_state={"step": 1}).stop_reason == "handoff_ping_pong_detected"
```

> 完整生产版见 [snippets/multi_agent_delegation_guard.py](../../snippets/multi_agent_delegation_guard.py)。代码补齐了不可伪造 `DelegationEnvelope` 内部登记、大小写无关写权限前缀识别、交互式特例防孙级扩散、`filter_handoff_messages` 配对裁剪与全量父级审计上卷。运行 `python snippets/multi_agent_delegation_guard.py` 即可验证。

## 写库归口与并发冲突防脏写：父子共享预算和单点仲裁

解决了「谁能派给谁、能看什么数据」之后，多智能体上线的最后一道生死线是**并发预算与写库一致性**。

在 [bytedance/deer-flow PR #9466](https://github.com/bytedance/deer-flow/pull/9466)（关 [#9459](https://github.com/bytedance/deer-flow/issues/9459)）中，两个并发子任务抢占器在无行锁的 SQLite 上先后读取运行中计数，结果同时抢占成功、击穿 `max_running_items=1` 上限。在 [langchain-ai/langgraph PR #9315](https://github.com/langchain-ai/langgraph/pull/9315)（关 [#9106](https://github.com/langchain-ai/langgraph/issues/9106)）与 [#10088](https://github.com/langchain-ai/langgraph/pull/10088) 中，并行子图逐个恢复中断时曾重跑已完成兄弟节点。一旦节点后方挂着直接写库或外部扣款，就会造成重复副作用。

<p align="center">
  <img src="assets/15-delegation-limits-and-single-writer-arbiter.png" width="760" alt="委派防环熔断、权限收窄与单点写库仲裁机制">
</p>

要把这两类并发写脏拦下来，代码层需要补齐下面四件事：

1. **用父级预算池提前占座**：直接复用第 04 章的 `SharedUsageTracker`（在 [pydantic/pydantic-ai PR #19671](https://github.com/pydantic/pydantic-ai/pull/19671) 上卷父级预算基础上，本章代码进一步补强了调用前费用预占）。并行子 Agent 启动前先由可信调用层按单步预估上界 `estimated_cost_usd` 在父预算池里占座，超时或报错按上界保守记账。无论正常完成还是异常退出，只要结算触发预算越界或重试失败，都会立即停止后续排队任务准入、拒存写提案并把本轮判为失败。
2. **高精度时钟控超时，槽位跟紧 Worker**：异步协调器统一用 `time.perf_counter()` 算单路和全局截止线，覆盖子任务执行、预算结算与草稿暂存全链路，避开 Windows 低版本事件循环 15.625ms 粗时钟提前误判。正常完成的任务等裁决、结算和停止标记全落定后再放开并发槽位；卡住的失控协程则继续绑定真实退出回调。同步阻塞的清理钩子超时同样记入 `cleanup_errors`，只要触发全局超时、清理失败或结算异常，报告一律记为失败。
3. **子 Agent 只写草稿区，不碰正式表**：子 Agent 不拿正式业务表的写连接，只产出不可变 `WriteProposal`，由协调器核对可信 `tenant_id` 与 `worker_id` 后经 `submit_drafts_atomic` 写进隔离草稿区（草稿重放比对完整提案含审批标记）。只要 `worker` 或 `subagent` 角色试图调提交接口，代码直接抛 `PermissionError`。高危审批在锁外受宿主 `approval_policy` 兜底，审批人身份须由可信宿主认证注入（代码层另拦截提案作者与 `worker:`/`subagent:` 前缀自审），人工审批前正式表保持 0 写入。
4. **主控统一提交：查幂等、拦冲突、核版本**：所有子 Agent 跑完后，由主控单点落库。提交前先按 `(tenant_id, idempotency_key)` 比对参数摘要，相同就重放、改参就拒收。合并多份并行草稿时用规范化 JSON 指纹核对字段值（区分 `True` 与 `1`），改同一字段且值不同直接整批退回 `conflict_field_overlap`。最后锁外跑业务规则校验，锁内做 `version == base_version` 乐观锁比对，受控重置同样递增版本号防同版本击穿。

下面这段示例把第 04 章的共享预算池接进多子 Agent 协调器，验证超预算拦截和无冲突草稿合并：

```python
import asyncio, sys
sys.path.insert(0, "snippets")  # 联动第 04 章共享预算池与本章单点写库仲裁器
from agent_loop_circuit_breaker import RunBudget, SharedUsageTracker
from multi_agent_write_arbiter import SingleWriterArbiter, SubagentTask, WriteProposal, run_coordinated_subagents

async def run_supply_chain_council() -> None:
    arbiter = SingleWriterArbiter()
    arbiter.seed_resource("tenant_a", "order:PO-100", {"qty": 50, "warehouse": "pending", "risk": "unknown"}, version=1)
    parent_budget = SharedUsageTracker(RunBudget(max_steps=2, max_tool_calls=10, max_wall_seconds=10.0, max_cost_usd=0.10))

    async def inv_worker() -> dict:
        await asyncio.sleep(0.01)
        prop = WriteProposal("p-inv", "inv_agent", "tenant_a", "order:PO-100", 1, "idem-inv", {"warehouse": "ec-1"})
        return {"summary": "华东仓库存充足", "cost_usd": 0.03, "proposals": [prop]}

    async def risk_worker() -> dict:
        await asyncio.sleep(0.01)
        prop = WriteProposal("p-risk", "risk_agent", "tenant_a", "order:PO-100", 1, "idem-risk", {"risk": "low"})
        return {"summary": "风控校验通过", "cost_usd": 0.02, "proposals": [prop]}

    async def extra_worker() -> dict:
        return {"summary": "超出父步数预算不会被执行", "cost_usd": 0.02}

    # 1. 并行子 Agent 绑定可信 tenant_id 并受父预算约束，提案仅进隔离草稿区，正式表版本仍停在 v1
    report = await run_coordinated_subagents(
        [
            SubagentTask("t-inv", "inv_agent", inv_worker, estimated_cost_usd=0.04),
            SubagentTask("t-risk", "risk_agent", risk_worker, estimated_cost_usd=0.04),
            SubagentTask("t-extra", "extra_agent", extra_worker, required=False, estimated_cost_usd=0.04),
        ],
        arbiter=arbiter,
        tenant_id="tenant_a",
        budget_tracker=parent_budget,
        max_concurrency=2,
        default_task_timeout=1.0,
        total_timeout=2.0,
    )
    assert report.succeeded and report.outcomes["t-extra"].status == "budget_denied"
    assert arbiter.read_resource("tenant_a", "order:PO-100").version == 1

    # 2. 主控单点原子合并互不冲突的草稿升至 v2；重复提交幂等重放不二次升版
    merged = arbiter.merge_worker_drafts("tenant_a", ["p-inv", "p-risk"], caller_role="supervisor")
    replayed = arbiter.merge_worker_drafts("tenant_a", ["p-inv", "p-risk"], caller_role="supervisor")
    assert merged.committed and merged.current_version == 2 and replayed.replayed and replayed.current_version == 2

asyncio.run(run_supply_chain_council())
```

> 完整生产版见 [snippets/multi_agent_write_arbiter.py](../../snippets/multi_agent_write_arbiter.py)。代码补齐了 `submit_drafts_atomic` 原子草稿暂存、高危审批防子 Agent 自审、8 线程并发幂等与 CAS 竞态验证及失控协程回收。多副本部署时将 CAS 与幂等键迁移到 PostgreSQL 唯一约束与行锁即可，运行 `python snippets/multi_agent_write_arbiter.py` 可直接自检。

## 多智能体线上按症状排障

线上多智能体链路出现异常时，按症状直查第一落点：

| 线上症状 | 第一排查落点 | 重点检查项 |
| :--- | :--- | :--- |
| **任务无限空转、延迟飙升或账单翻倍** | 查调用血缘树 `lineage`、移交跳数与子任务预算快照 | 是否出现子 Agent 反向回呼根父级（`opencode #71074`）、主管自委派（`crewAI #8369`）、分布式 `max_calls` 逃逸（`pydantic-ai #16826`）或无进展空移交循环（`DS-Bot #4638`） |
| **子 Agent 越权写库或拿到不该看的数据** | 查去程信封 `granted_scopes`、`authority_source` 与父级审计流 | 是否把委派文本误作用户原话（`pydantic-ai #19432`）、后台子 Agent 是否默认放行权限（`gptme #6607`）、移交恢复是否绕过 `input_filter`（`openai-agents #6883`） |
| **移交后下游模型直接报 HTTP 400 或历史接口 500** | 查移交清洗后的消息对与持久化步骤参数 | 过滤工具结果后是否遗留孤立 `tool_call`（`openai-agents #6950`）、子 Agent 参数或回执是否夹带 `NaN` / `Inf`（`deer-flow #9776`）、标签是否按 `2^depth` 膨胀（`langgraph #9400`） |
| **同一条订单/工单出现数据被覆盖或重复扣减** | 查写库入口角色、版本号 CAS 日志与幂等键表 | 是否放任多个 Worker 直接写业务表、无行锁库是否先查后写击穿上限（`deer-flow #9466`）、并行子图中断恢复是否重跑已完成兄弟节点副作用（`langgraph #9315`） |
| **多 Agent 评审跑完依然放过明显 Bug** | 查首轮上下文输入与评审模型配置 | 是否让同家族模型共享群聊互相附和、是否把执行方自辩词喂给了盲审员、能否用单测/静态检查直接裁决而非模型投票 |

## 面试深挖与上线核对

### 1. 什么时候绝不该拆多 Agent？单 Agent、Sub-Agent 和多 Agent 怎么选？

单 Agent 配上按需 Skill 和有界状态图就能跑稳的任务，绝不硬拆。每多拆一层角色，首字延迟和 Token 开销都会涨上去，上下文转述容易丢数，出了问题也得跨多条会话翻日志。

实际选型先说明白：Sub-Agent 本质上就是主从式的多智能体，并不是独立第三类。默认先拿单 Agent 跑通固定离线评测集。只有碰到主窗口被长日志或源码塞满、需要并发查证时，再拆出只回摘要的子 Agent。要是业务要读不可信外部网页、得用贵模型规划配便宜模型跑长循环，或者高危代码需要跨模型独立审查，才上严格隔离的多 Agent。拆完一定跑消融对照，退回单 Agent 效果不掉还更省钱，就立刻删掉多余角色。

### 2. 为什么「多角色群聊评审」跑两轮经常集体放过明显漏洞？怎么改？

同家族模型共享同一段群聊历史按顺序发言，后发言的模型会被前一位结论带偏，越聊越倾向给现成假设补理由，最后花几倍 Token 换来一份彼此附和的误判。

- **首轮完全盲跑**：各评审员首轮互不可见，只给原始代码、Diff 或报错日志，不塞执行方的自辩词和别家的草稿。
- **跨模型分工 + 工具先定案**：尽量让不同模型家族分别写和审。凡是能跑单测、AST 校验或回放脚本的分歧，直接看执行结果，不靠模型投票。
- **限轮收口**：交叉质证最多跑 1～2 轮，还定不下来的高危分歧带着双方一手证据直接交给人拍板。

### 3. 多 Agent 并行执行时，怎么防递归委派失控、子 Agent 越权提权和并发写脏数据？

这三件事都得靠编排代码硬拦，不能指望系统提示词口头嘱咐：

- **防环与限流**：协调入口给每次派单签发不可伪造的 `DelegationEnvelope`，挡掉自委派和回呼祖先，把 `max_depth`、`max_fanout` 和集中 `max_calls` 写死，并行子任务全部挂到父级的 `SharedUsageTracker` 预算池。
- **权限只减不增**：子 Agent 权限必须是父级和宿主实时策略的子集，默认只读且无人值守拒绝写操作。去程标清 `authority_source=delegated_agent`，防止模型伪造「用户已批准」，子 Agent 的拒收记录统一带 `is_subagent=True` 写回父级日志。
- **单点落库仲裁**：子 Agent 只往租户隔离的草稿区交 `WriteProposal`，由主控统一查幂等键、拦截同字段冲突（区分 `True` 和 `1`）并做版本号乐观锁提交，高危改动禁止子 Agent 自审。

### 上线前核对清单

- [ ] 已跑单 Agent + Skill 离线基线对照，确认碰到上下文污染、权限隔离、异构模型分层降本或并行盲审至少一类瓶颈后才拆多 Agent。
- [ ] 委派入口由集中协调器签发不可伪造信封，显式锁死 `max_depth`、`max_total_delegations`、`max_fanout` 与 `max_calls_per_agent`，物理拦截自委派与反向回呼祖先（见 [multi_agent_delegation_guard.py](../../snippets/multi_agent_delegation_guard.py)）。
- [ ] 子 Agent 权限按父级集合与宿主实时策略交集缩小（敏感或写权限场景开启 `require_live_policy=True` 缺策略即拒），默认只读且无人值守写权限 fail-closed。去程标明 `authority_source=delegated_agent`，所有拒收事件带 `is_subagent=True` 写回父级审计。
- [ ] 移交上下文按白名单过滤敏感工具输出并按紧随连续轮次做 `(call_id, tool_name)` 配对裁剪，拒绝名称冲突与跨轮次配对，标签保序去重限上限。模型非法委派参数统一返回可恢复反馈且不消耗配额，空推进与乒乓移交已接入 `HandoffLoopBreaker`。
- [ ] 回程回执强制核对 `(task_id, agent_id, tenant_id)`，提案若声明 `tenant_id` 须与信封一致（实际暂存草稿时再由协调器按宿主可信租户强校验），限长摘要并递归拒收 `NaN` / `Inf` 与循环引用，杜绝跨租户串单或历史落盘崩溃。
- [ ] 异步多子 Agent 协调器已显式绑定可信 `tenant_id` 并挂接第 04 章 `SharedUsageTracker`。正常完成先落定裁决、结算与停止标记再放槽位，所有退出路径的结算超限与全局超时都会拒存提案，全程用 `time.perf_counter()` 控超时且清理报错不报成功（见 [multi_agent_write_arbiter.py](../../snippets/multi_agent_write_arbiter.py)）。
- [ ] 所有正式业务写库已收口至主控或确定性服务单点提交。子 Agent 仅能原子写入隔离草稿区（草稿重放校验完整提案含审批属性），提交前在锁外核验宿主 `approval_policy` 与可信宿主认证注入的审批身份，锁内校验 `(tenant_id, idempotency_key)`、字段重叠冲突与版本乐观锁 CAS。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸多角色协作与人工审批闭环实战见 [智能供应链协同 Agent 实战专题](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=chapter05&utm_campaign=ai-agent-atlas)）。

继续阅读：[第二卷 · 编排、协作与模型层导览](README.md) · [上一章：Agent 运行全流程与 8 种核心编排模式](04-agent-lifecycle-and-orchestration-patterns.md) · [下一章：Model Router 模型路由、结构化输出与容灾](06-model-router-structured-output-and-failover.md) · [手机端：4 组架构选型图鉴](../../diagrams/interview-4-tradeoffs/README.md) · [高频面试 20 题速答](../../interview/top-20-questions.md)
