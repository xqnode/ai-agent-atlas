# 第 10 章：Harness 工程 4 层与长任务断点恢复

[返回第四卷导览](README.md) · [手机端：Harness 4 层 7 张图鉴](../../diagrams/harness-4-layers/README.md) · [手机端：断点恢复速览](../../diagrams/system-design-12-modules/12.png) · [源码：持久化检查点守卫](../../snippets/harness_durable_checkpoint_guard.py) · [源码：真实执行校验闭环](../../snippets/execution_verification_loop_guard.py)

PydanticAI 在接入 Temporal 持久执行时修过一类高频线上事故。子 Agent 的调用次数上限只存在 Worker 内存里，进程重放或切节点后计数直接丢失。超额触发停机时，已计费的最后一轮回复曾漏进恢复历史，重启续跑又会把步数和费用预算清零重算。更隐蔽的是，默认持久化数据库曾落在工作区外围保护之外，模型调文件编辑工具就能改写自己的恢复账本。

LangGraph 与 OpenAI Agents SDK 的修复记录则暴露了断点恢复的另一面。序列化白名单收紧后，历史版本检查点反序列化直接报错。纯文本回复经检查点往返序列化后，恢复调用模型接口被格式转换器拒收。工具调用还没来得及回写会话存储就失败或进程宕机，重启后同一个写操作被再执行一遍。

长任务无人值守跑久了，还会撞上假完成与进程失联。DeerFlow 曾因图执行刚结束就提前发成功事件，把后续校验失败的任务错标成正常完成，也遇到过生产者进程崩溃导致下游流式消费者永久挂死。OpenHands 甚至在轮询远程沙箱期间长持数据库事务，直接把数据库连接池拖进空闲事务阻塞状态（具体上游直链见后文各节）。

模型本身没有持久状态，也管不住进程重启、网络超时和并发抢占，光换更强的模型治不了这些线上故障。本章把前三卷的运行守卫收拢成四层 Harness 底座，重点用两份零依赖 Python 代码落稳断点持久化恢复和外部真实校验。

## Harness 工程 4 层生产底座与三组高频边界

把「模型更聪明就能少写工程代码」当成默认前提，长任务一上生产就会露底。推理能力只决定单步规划的上限，而步数和费用不超支、长对话不丢红线、写库不重扣、崩了能接着跑以及交差前真核账，全部属于确定性系统工程问题。

<p align="center">
  <img src="assets/28-harness-4-layers-and-runtime-convergence.png" width="760" alt="Harness 工程 4 层生产底座全景与三组高频边界辨析">
</p>

工程上可以把完整系统拆成一句公式：**Agent = 大模型（推理大脑）+ Harness（模型绕不过去的确定性运行底座）**。前三卷已经给出单点守卫代码，这一章直接复用它们，按四层补上跨重启恢复和外部校验（手机端拆解见 [Harness 工程 4 层 7 张图鉴](../../diagrams/harness-4-layers/README.md)）：

| Harness 层级 | 核心防线 | 复用的前三卷资产 | 本章补齐的长任务增量 |
| :--- | :--- | :--- | :--- |
| **L1 · 执行循环与硬预算** | 跑稳不失控、不烧穿账单 | 第 04 章 [agent_loop_circuit_breaker.py](../../snippets/agent_loop_circuit_breaker.py)（并发在途步数/费用原子预占与检环） | 跨重启单调累积预算账本 `PersistentBudgetState` 与 `should_wrap_up()` 收尾判定（调用方据此在收尾轮禁用业务工具并保留工具定义稳住前缀缓存） |
| **L2 · 上下文分层与压缩** | 省钱不失忆、防目标漂移 | 第 01 章 [prompt_cache_budget.py](../../snippets/prompt_cache_budget.py) 与 [context_hysteresis_compact.py](../../snippets/context_hysteresis_compact.py) | 可序列化外置 `ProgressLedger` 硬事实卡（支持 `to_dict()/from_dict()` 随检查点恢复）；先结算压缩步数再判收尾，消息历史改按指针落盘 |
| **L3 · 权限门禁与持久化检查点** | 不捅资损窟窿、崩了能续跑 | 第 07 章 [hitl_approval_checkpoint_guard.py](../../snippets/hitl_approval_checkpoint_guard.py)、[模板 02](../../starters/02-agent-hitl-idempotent/README.md) 与第 09 章纵深防御/沙箱守卫 | 跨进程显式权威状态机 `DurableHarnessStore`、单调围栏租约与运行代次防 ABA、写前副作用账本与 `unknown_outcome` 崩溃对账 |
| **L4 · 真实执行校验与权威终态** | 账实一致、不信嘴上汇报 | 第 06 章结构化输出校验与第 02 章句级核引思路 | 外部确定性校验闸门 `ExecutionVerificationGate`、改测不误杀停滞检测与锁定终态 `verified_done` / `degraded_unverified` |

这四层在运行时互相咬合，漏掉一层就会拖垮相邻防线。主流开源框架最近合入的修复正好钉住了这几处跨层衔接坑：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **内存计数在持久重放中丢失，并发预占击穿上限**<br>[pydantic/pydantic-ai PR #16826](https://github.com/pydantic/pydantic-ai/pull/16826)（关 [#16809](https://github.com/pydantic/pydantic-ai/issues/16809)）· [#17852](https://github.com/pydantic/pydantic-ai/pull/17852)（关 [#9255](https://github.com/pydantic/pydantic-ai/issues/9255)）· [#18372](https://github.com/pydantic/pydantic-ai/pull/18372)（关 [#10142](https://github.com/pydantic/pydantic-ai/issues/10142)） | 子任务调用上限存在 Worker 内存里，Temporal 跨节点重放时计数归零；并发工具与模型请求只查不预占，合谋打穿共享 `tool_calls_limit` 与 `request_limit` | 预算账本随检查点外置落库，请求发起前原子预占额度，禁止把限额计数器仅放进程内存 |
| **超限停机丢最后回复，重启恢复预算归零**<br>[pydantic/pydantic-ai PR #11413](https://github.com/pydantic/pydantic-ai/pull/11413)（关 [#11397](https://github.com/pydantic/pydantic-ai/issues/11397)）· [#11406](https://github.com/pydantic/pydantic-ai/pull/11406)（关 [#11376](https://github.com/pydantic/pydantic-ai/issues/11376)） | 触发 Token 或费用上限的回复先抛异常再写历史，续跑时白白重发同一请求；直接把 `message_history` 喂给新 run 时，新运行的使用量默认从 0 起算 | 已计费响应先提交历史再判超限；续跑从持久化检查点恢复剩余预算，严禁重启即清零 |
| **触顶直接报错丢进度与压缩顺序错位**<br>[pydantic/pydantic-ai PR #13670](https://github.com/pydantic/pydantic-ai/pull/13670)（关 [#11818](https://github.com/pydantic/pydantic-ai/issues/11818)）· [#14164](https://github.com/pydantic/pydantic-ai/pull/14164)（关 [#14163](https://github.com/pydantic/pydantic-ai/issues/14163)）· [#16459](https://github.com/pydantic/pydantic-ai/pull/16459) | 步数、费用或超时将尽时直接抛异常，前几轮已查结果全白费；若摘要压缩跑在收尾判断之后，压缩本身消耗的 1 步会把最后一轮顶爆 | 仅剩 1 步或余量不足时触发无业务工具收尾（保留工具 Schema 稳住前缀缓存），并强制先结算压缩消耗再做收尾判定 |
| **检查点落在工作区内被 Agent 自己改写**<br>[pydantic/pydantic-ai PR #17874](https://github.com/pydantic/pydantic-ai/pull/17874)（关 [#17720](https://github.com/pydantic/pydantic-ai/issues/17720)） | `StepPersistence` 默认路径落在文件工具保护目录之外，Agent 调 `edit_file` 可以直接覆盖恢复数据库 | 检查点数据库物理隔离在 Agent 可写工作区之外，启动时校验路径归属（fail-closed 拒绝落入工作区） |

动手写运行底座前，有三组常见混淆得先划清：

- **Harness ≠ Prompt**：系统提示词只能作为软建议影响生成概率，长对话衰减或间接注入随时会让它失效；Harness 是写在工具与编排外层的确定性代码，模型无法绕过。
- **Harness ≠ Workflow**：Workflow 把每一步跳转写死在代码里（第 04 章）；Harness 既能包住固定流程，也能给自主 ReAct 循环套上预算、检查点和校验护栏。
- **Harness ≠ 越重越好**：权限、预算、写幂等和最终状态校验这四条硬边界必须锁死；至于模型每一步怎么拆解推理、先查哪张表，模型变强后应尽量少写死，否则过厚的外壳反而把模型捆笨。

## 长任务断点持久化、租约围栏与崩溃恢复

把 `messages` 对话历史存进数据库，不等于做好了断点恢复。聊天列表只记录「模型说了什么」，既不含跨重启剩余预算、当前租约归属和产物哈希，也说不清崩在工具执行半空中的那笔写操作到底有没有落库。

<p align="center">
  <img src="assets/29-durable-checkpoint-lease-fencing-and-crash-recovery.png" width="760" alt="显式权威状态机、围栏租约接管与崩溃副作用对账恢复现场解剖">
</p>

对照主流编排框架与持久执行引擎踩出来的生产故障，长任务崩溃恢复必须同时锁死六条底线：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **Schema 升级反序列化崩溃与往返格式失配**<br>[langchain-ai/langgraph PR #7582](https://github.com/langchain-ai/langgraph/pull/7582)（关 [#7498](https://github.com/langchain-ai/langgraph/issues/7498)）· [#9772](https://github.com/langchain-ai/langgraph/pull/9772)（关 [#9757](https://github.com/langchain-ai/langgraph/issues/9757)）· [openai/openai-agents-python PR #5628](https://github.com/openai/openai-agents-python/pull/5628)（关 [#5592](https://github.com/openai/openai-agents-python/issues/5592)） | 收紧反序列化白名单后旧 `lc=2` 检查点变裸字典报错；消息无稳定 ID 重放时每次新造 UUID；`RunState` 往返序列化把纯文本包装成上游接口拒收结构 | 每个检查点写死 `schema_version` 与载荷 SHA-256 完整性校验和，交叉核对行元数据与载荷并支持 `v1 -> v2` 迁移，未知版本与损坏载荷 fail-closed 拒绝；落盘前给消息分配稳定 ID 并做真实续跑回归 |
| **每步全量重序列化历史与清理误删活跃任务**<br>[pydantic/pydantic-ai PR #15577](https://github.com/pydantic/pydantic-ai/pull/15577)（关 [#16493](https://github.com/pydantic/pydantic-ai/issues/16493)）· [#19093](https://github.com/pydantic/pydantic-ai/pull/19093)（关 [#18948](https://github.com/pydantic/pydantic-ai/issues/18948)）· [langgraph PR #10097](https://github.com/langchain-ai/langgraph/pull/10097) · [#9290](https://github.com/langchain-ai/langgraph/pull/9290) | 长会话每步深拷贝并重序列化整份消息列表，单次保存耗时数秒；清理脚本只要见过旧终态事件就把复用的活跃 `run_id` 删光 | 检查点只存追加日志指针 `transcript_head_seq` 与摘要哈希；裁剪仅删除**最新权威状态**为终态且超保留期的旧运行，并跨裁剪保留围栏高水位表防旧租约复活 |
| **崩在工具半空盲目重跑与乱序事件键重复记账**<br>[pydantic/pydantic-ai PR #18818](https://github.com/pydantic/pydantic-ai/pull/18818)（关 [#18404](https://github.com/pydantic/pydantic-ai/issues/18404)）· [#19741](https://github.com/pydantic/pydantic-ai/pull/19741)（关 [#19648](https://github.com/pydantic/pydantic-ai/issues/19648)）· [#14642](https://github.com/pydantic/pydantic-ai/pull/14642) · [#16814](https://github.com/pydantic/pydantic-ai/pull/16814) | 响应已落盘但工具未回执就宕机，重跑导致双倍扣款；按并行完成序号生成事件键，恢复换顺序又记一遍；重入生成随机 `run_id` 或漏包动态工具集脱离账本 | 写操作调用前先写 `in_flight` 预登记账本，用 `(run_id, step_index, tool_call_id)` 规范哈希键消除顺序与分隔符碰撞，`run_id` 由外层任务 ID 确定性派生；崩溃残留一律标 `unknown_outcome`，先查真态对账严禁盲重跑 |
| **保存失败丢回执、取消漏回滚与分支串写**<br>[openai/openai-agents-python PR #6976](https://github.com/openai/openai-agents-python/pull/6976)（关 [#6974](https://github.com/openai/openai-agents-python/issues/6974)）· [#7020](https://github.com/openai/openai-agents-python/pull/7020) · [langgraph PR #8548](https://github.com/langchain-ai/langgraph/pull/8548) · [#9315](https://github.com/langchain-ai/langgraph/pull/9315) | 保存兄弟审批失败时丢掉已完成工具结果导致重跑；立即取消泄漏服务端半截状态致续跑报 400；从断点分叉时重放了废弃分支的挂起写入 | 副作用先落独立预写表再更新检查点；半截取消态列入不可重试类由调用方拒绝续跑；分叉校验同租户、拒绝跳过待审/待对账检查点，并按单调 `commit_seq` 精确继承当时已 `committed` 副作用 |
| **孤儿任务锁死、旧 Worker 覆写与长事务拖垮库**<br>[bytedance/deer-flow PR #7093](https://github.com/bytedance/deer-flow/pull/7093)（关 [#7091](https://github.com/bytedance/deer-flow/issues/7091)）· [#6876](https://github.com/bytedance/deer-flow/pull/6876) · [langgenius/dify PR #47716](https://github.com/langgenius/dify/pull/47716) · [OpenHands PR #14637](https://github.com/OpenHands/OpenHands/pull/14637) · [temporalio/sdk-python PR #1643](https://github.com/temporalio/sdk-python/pull/1643) | 生产者崩溃前未发终态导致下游死等；滚动重启误杀在途后台任务；失联旧 Worker 恢复后覆写新进度；跨网络 I/O 持 DB 事务堵死连接池；心跳拿 GIL 与底层锁互锁死机 | 后台长任务配 `on_disconnect: continue` 与带超时 TTL 的租约，接管时原子递增单调 `fencing_token` 并校验 `run_generation`，写事务内统一取时；严格走「短事务读 → 释放连接做网络 I/O → 围栏短事务写」，避免在持锁或 GIL 回调中阻塞外部心跳 |
| **不可恢复错误被持久引擎无限重试**<br>[pydantic/pydantic-ai PR #14787](https://github.com/pydantic/pydantic-ai/pull/14787)（关 [#14732](https://github.com/pydantic/pydantic-ai/issues/14732)） | 挂起句柄超过上游保留窗口抛 `SuspendedResponseExpired`，Temporal / Prefect 当作普通异常无限重试 | 明确区分瞬态故障与不可重试错误（过期句柄、预算耗尽、校验和损坏、租约失效、半截取消态），守卫拒绝写入 `failed_retryable`，由调用方转 `failed_terminal` |

最容易在生产里引发资损的，是 **Step 2 崩溃窗口**。假设 Worker A 刚发出 80 元退款请求，还没收到网关回执就 OOM 重启了。如果恢复逻辑看到 `messages` 里没有工具回执就直接重跑，钱就会退两遍。如果直接跳过，钱又可能压根没退成。

稳妥做法是把副作用拆成「预写账本 + 外部真态对账」两步走。调用写工具前，先在短事务里落一条 `in_flight` 记录，绑定确定性 `effect_key`、`idempotency_key` 和参数哈希 `args_sha256`。随后释放数据库锁发起远端请求，拿到结果再凭围栏令牌升级为 `committed`。

一旦 Worker A 失联超过租约 TTL，Worker B 调用 `resume_after_crash` 接管任务。它先把 `fencing_token` 从 1 原子递增到 2，哪怕旧 Worker A 稍后恢复，任何写库都会被 `LeaseFencedError` 当场挡回。同时把所有残留 `in_flight` 升级为 `unknown_outcome`，再在短事务外调用 `reconciler` 按原 `idempotency_key` 查下游真账：已入账就补记回执复用，确认未落库才标 `failed_no_effect` 按原键重试，查不明白则停在 `needs_reconcile` 通知人工介入。

下面这段代码直接运行配套零依赖守卫，验证工作区目录隔离、关闭并重开 SQLite 文件模拟跨进程接管、围栏拦截旧 Worker、对外部模拟账本对账不重扣，以及跨重启剩余预算继承：

```python
import sys, tempfile
from pathlib import Path
sys.path.insert(0, "snippets")  # 加载长任务持久化检查点与围栏租约守卫
from harness_durable_checkpoint_guard import (
    CheckpointIntegrityError, DurableHarnessStore, LeaseFencedError,
    PersistentBudgetState, ReconcileDecision, derive_deterministic_run_id,
)

now, external_ledger = [1000.0], {}
with tempfile.TemporaryDirectory() as tmp:
    ws, db = Path(tmp) / "agent_ws", Path(tmp) / "runtime" / "ckpt.db"
    ws.mkdir(); db.parent.mkdir()
    try:  # 1. 检查点库禁止落入 Agent 可写工作区
        DurableHarnessStore(ws / "bad.db", agent_writable_workspace=ws)
        raise AssertionError("应拒绝工作区内检查点库")
    except CheckpointIntegrityError:
        pass

    rid = derive_deterministic_run_id("ord-9042", "refund_agent")
    # 2. 进程 A：先落盘预算与 Step 2 副作用预登记，外部入账后未提交回执即关闭数据库模拟崩溃
    with DurableHarnessStore(db, agent_writable_workspace=ws, clock=lambda: now[0]) as store_a:
        budget = PersistentBudgetState(max_steps=6, max_tool_calls=8, max_tokens=16000, max_cost_usd=0.5, max_wall_seconds=120.0)
        ckpt0, lease_a = store_a.create_run(run_id=rid, tenant_id="t-a", budget=budget, worker_id="worker-a", lease_ttl_seconds=30.0)
        b1 = ckpt0.budget.charge(steps=2, tool_calls=1, tokens=2400, cost_usd=0.08, wall_seconds=4.5)
        store_a.save_checkpoint(lease=lease_a, step_index=1, status="running", budget=b1, transcript_head_seq=4, transcript_sha256="sha-s1")
        act, eff = store_a.begin_side_effect(
            lease=lease_a, step_index=2, tool_call_id="call_refund", tool_name="refund_line",
            idempotency_key="idem_ORD9042_line2", args={"order_id": "ORD-9042", "amount": 80},
        )
        assert act == "execute"
        external_ledger["idem_ORD9042_line2"] = {"refund_id": "RF-80", "amount": 80}

    # 3. 租约过期后进程 B 重新打开同一文件库接管（epoch 1->2），查外部账本复用回执且延续剩余 4 步预算
    now[0] += 35.0
    with DurableHarnessStore(db, agent_writable_workspace=ws, clock=lambda: now[0]) as store_b:
        plan = store_b.resume_after_crash(
            rid, worker_id="worker-b", lease_ttl_seconds=30.0,
            reconciler=lambda r: ReconcileDecision("already_committed", external_ledger[r.idempotency_key]) if r.idempotency_key in external_ledger else ReconcileDecision("not_applied"),
        )
        assert plan.can_continue_immediately and plan.lease is not None and plan.lease.fencing_token == 2
        assert plan.checkpoint.budget.remaining_steps == 4 and plan.committed_effects[eff.effect_key].result_payload["refund_id"] == "RF-80"
        try:  # 4. 旧 Worker A 恢复后试图回写，被围栏令牌当场拦截
            store_b.save_checkpoint(lease=lease_a, step_index=2, status="verified_done", budget=b1, transcript_head_seq=5, transcript_sha256="sha-stale")
            raise AssertionError("旧 Worker 必须被围栏拦截")
        except LeaseFencedError:
            pass
```

> 完整参考守卫见 [snippets/harness_durable_checkpoint_guard.py](../../snippets/harness_durable_checkpoint_guard.py)。代码实现了 `LLM_*`/`HARNESS_*` 配置加载、`v1 -> v2` 迁移与载荷 SHA-256 完整性校验、跨裁剪围栏高水位防旧租约复活、审批专用恢复入口 `resume_after_hitl_approval`、单调预算校验与 `should_wrap_up()` 判定、不可变副作用回执、同租户按 `commit_seq` 精确分叉与终态安全裁剪。生产接入时仍需调用方配合第 04 章 `SharedUsageTracker` 做并发在途预占、在收尾轮禁用业务工具保留工具 Schema，并在多副本集群迁移至 PostgreSQL（行锁 + 服务端时钟）或 Temporal；载荷校验和与数据同库仅防存储损坏与非同步改写，防可信存储外恶意篡改需额外 HMAC/KMS。运行 `python snippets/harness_durable_checkpoint_guard.py` 可直接自检。

## 真实执行校验闭环、进度账本与长程防漂移

能从崩溃里续跑，只解决了「跑得完」。长任务无人值守跑上十几轮，更隐蔽的翻车是「跑歪了」和「嘴上说做完了」。模型读到上万 Token 工具输出触发历史压缩后，容易把最初的金额红线、必填字段或已完成步骤揉丢。临近结束时，又常在测试没跑、文件没落盘或后台任务刚派发的情况下，自信地输出「已全部处理完成」。

<p align="center">
  <img src="assets/30-execution-verification-loop-and-progress-ledger.png" width="760" alt="真实执行校验闭环、外置进度账本与防误杀停滞检测">
</p>

对照主流 Agent 底座在无人值守场景下的真实修复，执行校验闭环需要补齐五道机制：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **无人值守过早停机（Premature Completion）**<br>[pydantic/pydantic-ai PR #13733](https://github.com/pydantic/pydantic-ai/pull/13733)（关 [#8994](https://github.com/pydantic/pydantic-ai/issues/8994)） | 模型只要不调工具直接吐一段文字，循环就以为任务结束了，哪怕代码编译报错或核心目标根本没达成 | 引入调用方定义的确定性 `GoalVerifier` 闸门，未过外部校验绝不放行结束；每次打回严格扣减有界输出重试与总预算 |
| **图结束事件抢跑并掩盖真实失败**<br>[bytedance/deer-flow PR #9413](https://github.com/bytedance/deer-flow/pull/9413)（关 [#5342](https://github.com/bytedance/deer-flow/issues/5342)） | 根图刚返回就通过 `on_chain_end` 发布 `status: success`，随后目标续跑或交付核验失败，前后端看到的状态彻底分裂 | 权威终态只能由执行底座在**全部外部校验通过并完成持久化提交后**统一发布，严禁把模型停答等同于业务成功 |
| **后台任务刚派发就被当成执行完成**<br>[pydantic/pydantic-ai PR #18985](https://github.com/pydantic/pydantic-ai/pull/18985)（关 [#18777](https://github.com/pydantic/pydantic-ai/issues/18777)） | 转入后台运行的工具收到受理回执后，在轨迹里被渲染成绿色成功状态，诱导模型与用户误以为已完成 | 严格区分「派发受理」与「终态结算」；只要存在未结算 `pending_background_tasks`，校验闸门直接拒绝放行 |
| **续跑消费未经后置检查的截断回复**<br>[pydantic/pydantic-ai PR #16472](https://github.com/pydantic/pydantic-ai/pull/16472)（关 [#15779](https://github.com/pydantic/pydantic-ai/issues/15779)） | 流式取消或超额截断的回复为计费留在了历史里，但它从未经过 `after_model_request` 校验，续跑直接拿去执行会跳过安全门禁 | `CandidateCompletion.after_model_checks_passed` 默认 `False`（fail-closed），Gate 与控制器双层拦截未过检查的历史响应 |
| **按调用次数误杀正常改测循环与误吞致命异常**<br>[pydantic/pydantic-ai PR #15601](https://github.com/pydantic/pydantic-ai/pull/15601)（关 [#14722](https://github.com/pydantic/pydantic-ai/issues/14722)）· [#13745](https://github.com/pydantic/pydantic-ai/pull/13745)（关 [#9007](https://github.com/pydantic/pydantic-ai/issues/9007)） | `repeated_call_threshold` 看到连续调 3 次 `pytest` 就判死循环，把正常的「改代码 → 重跑测试」误杀；反之吞掉 `UsageLimitExceeded` 等致命异常又会掩盖边界 | 用 `(产物清单哈希, 稳定失败签名)` 脱离动态日志文本判进展：改文件后重跑测试放行，双不变停滞或回退到任意历史失败态（含 A-B-A 震荡）立即降级；`FatalVerificationError` 直抛不吞 |

对抗长程漂移，靠加长提示词反复强调没用，要靠**可持久化的外置真相账本**。在 `ProgressLedger` 里独立维护任务目标、硬约束红线、里程碑真态和落盘产物 `ArtifactManifest`，逐级拒绝符号链接与路径穿越，记录真实 SHA-256 与字节数，并通过 `to_dict()/from_dict()` 随 `DurableHarnessStore` 检查点跨重启保存。每轮调用模型前，把账本渲染成几十词元的确定性硬事实卡拼进 L2 上下文。就算聊天记录压缩了五轮，订单号、金额守恒公式和未验真里程碑依然纹丝不动。

校验闭环的最后一环是**锁定终态的有界失败降级**。当模型连续多轮改不通过、命中真停滞或回退到历史失败态，或者剩余步数触顶时，控制器立刻停手并锁定权威 `degraded_unverified` 终态（后续调用不可翻盘），由调用方将该终态写入持久化状态机并附差异交接。严禁凑一句「已完成」把坏账推给用户。

下面这段代码在真实内存 SQLite 和临时工作区上运行 `ExecutionVerificationGate` 与 `VerificationLoopController`，验证拦截未检响应、拦截口头假完成与未结算后台任务，以及用聚合 SQL、目标订单号与真实 JSON 文件内容核验放行：

```python
import json, sqlite3, sys, tempfile
from pathlib import Path
sys.path.insert(0, "snippets")  # 加载真实执行校验闭环与进度账本守卫
from execution_verification_loop_guard import (
    CandidateCompletion, ExecutionVerificationGate, ProgressLedger, VerificationLoopController,
    make_json_artifact_verifier, make_required_fields_verifier,
    make_sqlite_state_verifier, snapshot_artifact_manifest,
)

conn = sqlite3.connect(":memory:")
conn.execute("CREATE TABLE refunds (order_id TEXT, amount REAL, status TEXT)")
conn.execute("INSERT INTO refunds VALUES ('ORD-9042', 80.0, 'accepted')")

with tempfile.TemporaryDirectory() as tmp:
    ws = Path(tmp)
    ledger = ProgressLedger(
        goal="完成 ORD-9042 分项退款核账",
        invariants=("自动退款 <= 100 元", "实付 260 = 80 已受理 + 180 待审批"),
        milestones=(("m1", "核实库表单笔 80 元退款流水"), ("m2", "落盘并核验 receipt.json 内容")),
    )
    gate = ExecutionVerificationGate([
        ("db_agg", make_sqlite_state_verifier("db_agg", conn, "SELECT COUNT(*), COALESCE(SUM(amount), 0.0) FROM refunds WHERE order_id = ? AND status = ?", params=("ORD-9042", "accepted"), expect_row=(1, 80.0))),
        ("schema", make_required_fields_verifier("schema", ("order_id", "accepted_amount", "pending_approval_amount"), exact_values={"order_id": "ORD-9042"}, numeric_invariants={"accepted_amount": 80.0, "pending_approval_amount": 180.0})),
        ("receipt_json", make_json_artifact_verifier("receipt_json", ws, "receipt.json", exact_values={"order_id": "ORD-9042"}, numeric_invariants={"accepted_amount": 80.0, "pending_approval_amount": 180.0}, must_match_candidate_keys=("order_id", "accepted_amount", "pending_approval_amount"))),
    ])
    ctrl = VerificationLoopController(gate, max_verify_rounds=3, max_no_progress_rounds=2)

    # 1. 默认 after_model_checks_passed=False 直接拦截；模型口头喊完成但后台未结算、文件未落盘且金额错 → 打回修复
    assert ctrl.evaluate_candidate(CandidateCompletion("done"), artifacts={}, ledger=ledger).status == "blocked_unchecked_response"
    d1 = ctrl.evaluate_candidate(
        CandidateCompletion("已全额退 260 元", {"order_id": "ORD-9042", "accepted_amount": 260.0, "pending_approval_amount": 0.0}, after_model_checks_passed=True, pending_background_tasks=("bg_sync",)),
        artifacts=snapshot_artifact_manifest(ws, ("receipt.json",)), ledger=ledger, remaining_steps_budget=3,
    )
    assert d1.status == "continue_repair" and "bg_sync" in (d1.repair_prompt or "")

    # 2. 落盘合法 JSON、修正金额并核实后标记里程碑 → 聚合真库、结构契约与 JSON 内容全过才放行 verified_done
    (ws / "receipt.json").write_text(json.dumps({"order_id": "ORD-9042", "accepted_amount": 80.0, "pending_approval_amount": 180.0}), encoding="utf-8")
    ledger.update_milestone("m1", "verified", evidence_note="COUNT=1 SUM=80.0"); ledger.update_milestone("m2", "verified", evidence_note="receipt.json 核验一致")
    arts = snapshot_artifact_manifest(ws, ("receipt.json",))
    d2 = ctrl.evaluate_candidate(
        CandidateCompletion("80 元已受理，180 元待审批", {"order_id": "ORD-9042", "accepted_amount": 80.0, "pending_approval_amount": 180.0}, after_model_checks_passed=True),
        artifacts=arts, ledger=ledger, remaining_steps_budget=2,
    )
    assert d2.status == "verified_done"
conn.close()
```

> 完整参考守卫见 [snippets/execution_verification_loop_guard.py](../../snippets/execution_verification_loop_guard.py)。代码实现了 `ProgressLedger` 与 `VerificationLoopController` 的状态导出/恢复（可写入检查点 `ledger_state` 跨重启续接）、`NaN/Inf` 数值拦截、真实 JSON 产物内容校验、脱离动态文本的稳定停滞与历史态回退检测、致命异常直抛不吞，以及首次终态不可逆锁定；调用方需按业务场景按需挂齐单测命令、Schema、数据库与产物校验器。运行 `python snippets/execution_verification_loop_guard.py` 可直接自检。

## 运行底座与断点恢复按症状排障

长任务上线后出现重启重扣、恢复报错、任务僵死或嘴上成功库里没对上时，按症状落到第一排查点：

| 线上症状 | 第一排查落点 | 重点检查项 |
| :--- | :--- | :--- |
| **服务发版或 Worker 重启后，长任务把前面跑过的扣款/发通知又执行了一遍** | 查副作用预写账本、幂等键与崩溃恢复路径 | 写工具前是否落了 `in_flight` 预登记；事件键是否错误依赖并行完成序号而非 `(run_id, step, tool_call_id)`（`pydantic-ai #19741`）；崩溃重入是否新造了随机 `run_id`（`#14642`）；残留 `in_flight` 是否被盲重跑而未先查真态对账（`#18818`） |
| **旧任务挂起几小时或版本升级后无法恢复，直接报反序列化错或 HTTP 400** | 查检查点 Schema 版本、序列化往返与取消留痕 | 检查点是否缺少 `schema_version` 与向后兼容迁移（`langgraph #7582`）；文本消息往返后是否变成接口拒收格式（`openai-agents-python #5628`）；立即取消是否泄漏半截 `previous_response_id`（`#7020`）；历史响应是否跳过后置校验（`pydantic-ai #16472`） |
| **长任务遇到重试或切 Worker 后预算突然放飞，总费用远超配置上限** | 查预算存储位置、并发预占与压缩顺序 | 预算计数是否仍存在单进程内存（`pydantic-ai #16826`）；续跑是否拿 `message_history` 重启新 run 把已用额度清零（`#11406`）；并发子请求是否未在发前预占额度（`#17852/#18372`）；摘要压缩步数是否漏扣在收尾判断之前（`#16459`） |
| **Worker 崩溃后任务永久卡在「运行中」，或数据库连接池报 `idle in transaction`** | 查租约 TTL、围栏令牌与事务边界 | 是否缺少租约过期接管与单调 `fencing_token` 拦截失联旧 Worker（`deer-flow #7093` / `dify #47716`）；后台长任务是否漏设 `on_disconnect: continue`（`deer-flow #6876`）；是否在调用模型或远程沙箱网络 I/O 期间长持 DB 事务（`OpenHands #14637`） |
| **模型汇报「任务已全部完成」，但库里数据没落或单测还是红的** | 查终态发布点、外部校验器与防误杀配置 | 是否在图结束回调里提前发布了 `success` 而非等外部校验通过（`deer-flow #9413`）；是否把未结算后台任务当成了完成（`pydantic-ai #18985`）；是否缺少 `GoalVerifier` 与 `ProgressLedger` 硬事实卡（`#13733`）；校验器触顶时是否漏走 `degraded_unverified` 降级 |

## 面试深挖与上线核对

### 1. 什么是 Agent Harness 工程？为什么换更强模型也替代不了 Harness 4 层底座？

Harness 是包裹在大模型外围的确定性工程运行底座，负责模型绕不过去的预算熔断、上下文分层、权限与断点持久化和真实执行校验。模型能力再强也只是无状态的概率推理函数，既管不住进程崩溃和网络超时，也直接碰不到真实数据库。

- **四层各自管什么**：L1 盯步数、费用和耗时的跨重启上限，见底前留一轮不带工具收尾（对照 `pydantic-ai #13670/#16826`）。L2 管静态前缀缓存、旧日志折叠和每轮注入的硬事实卡。L3 管工具鉴权、人工审批、持久化状态机和写前副作用登记。L4 跑外部校验器，全部通过才发完成状态。
- **三组边界不混淆**：Prompt 是软建议而 Harness 是硬代码；Workflow 固定路径而 Harness 可兜底自主循环；硬边界必须锁死，但模型变强后应精简碎步推理约束，避免厚壳把模型捆笨。

### 2. 长任务 Agent 为什么不能把对话历史当作唯一进度真相？进程崩在写工具中途怎么安全恢复？

对话历史只记录模型说过什么，会被压缩改写，也不含剩余预算、租约归属和远端副作用是否落库的真相。长任务必须外置显式权威状态机与独立受保护检查点库（防止被 Agent 文件工具篡改，对照 `pydantic-ai #17874`），恢复按三道防线兜底。

- **版本化与指针化落盘**：检查点带 `schema_version`、`v1 -> v2` 迁移和 SHA-256 校验和（对照 `langgraph #7582`）。消息历史只存 `transcript_head_seq` 指针并持久化已用预算（对照 `langgraph #10097` / `pydantic-ai #11413`），严禁跨网络 I/O 长持 DB 事务（对照 `OpenHands #14637`）。
- **租约过期接管 + 单调围栏令牌**：健康 Worker 定期续租。超时失联后新 Worker 接管并原子递增 `fencing_token`，旧 Worker 诈尸回写直接被拦截（对照 `deer-flow #7093` / `dify #47716`）。
- **副作用 WAL 预写 + `unknown_outcome` 先查真态**：调用写工具前按确定性键 `run_id:step:tool_call_id` 记 `in_flight`（对照 `pydantic-ai #19741`）。崩溃恢复时，已 `committed` 的跳过复用，残留 `in_flight` 升级 `unknown_outcome` 绝不盲重跑（对照 `pydantic-ai #18818`）。在短事务外先查外部真态，再决定复用、原键重试还是转 `needs_reconcile`。

### 3. 无人值守的长任务怎样防止模型「口头假完成」和长程漂移，又不把正常改测循环误杀？

重点是别让模型自己给自己打勾。完成与否交给外部校验器实测，关键红线挪进外置账本，死循环判定改看产物和错因有没有真变化。

- **硬事实外置防漂移**：在 `ProgressLedger` 中外置目标、金额/规则红线、里程碑与真实产物 SHA-256，每轮向 L2 上下文注入精简硬事实卡，防止多轮压缩把红线压丢。
- **确定性闸门防假完成**：只有单测退出码、Schema 与数值守恒、只读 SQL 真库状态、产物真实落盘全部通过，且无未结算后台任务和未检中断响应时，底座才发布权威 `verified_done`（对照 `pydantic-ai #13733/#16472/#18985` / `deer-flow #9413`）。
- **联合指纹防误杀 + 有界降级**：以 `(artifact_digest, failure_bundle_signature)` 判进展，放行「改代码 → 重跑单测」的正常收敛，只拦截双不变原地空转和 A-B-A 震荡（对照 `pydantic-ai #15601`）。重试或预算耗尽统一收敛为 `degraded_unverified` 附差异交接，绝不伪造成功（离线回归评测衔接 [高频面试第 10 / 20 题](../../interview/top-20-questions.md)）。

### 上线前核对清单

- [ ] 预算、鉴权、写幂等和完成校验已全用代码卡死，不靠提示词口头约束。步数和费用随检查点落库，重启不归零；触顶前先扣掉压缩步数，再留一轮不带业务工具的收尾并保留工具定义稳住前缀缓存。
- [ ] 检查点数据库已物理隔离在 Agent 可写工作区之外。所有检查点均带 `schema_version`、载荷 SHA-256 完整性校验和与向后兼容迁移路径，并在真实文件库关闭重开链路跑通续跑测试（见 [harness_durable_checkpoint_guard.py](../../snippets/harness_durable_checkpoint_guard.py)）。
- [ ] 后台长任务已配置租约 TTL、跨裁剪递增 `fencing_token` 与独立 `run_generation`。数据库仅在极短元数据提交期持有事务，严禁跨模型或沙箱 I/O 持锁，人工审批挂起态只能经专用审批恢复入口解锁。
- [ ] 所有写副作用均按 `(run_id, step_index, tool_call_id)` 规范哈希键做调用前 `in_flight` 预登记。崩溃恢复时已提交项不可变复用，残留 `in_flight` 一律标 `unknown_outcome` 先查真态再决定复用、原键重试或挂起对账，未决副作用存在时严禁直接关闭为任何终态（含 `verified_done` 与 `cancelled`）。
- [ ] 分叉恢复校验同租户、禁止跳过审批/待对账检查点，并按单调 `commit_seq` 精确继承当时已提交副作用；清理作业仅删除最新权威状态为终态且超保留期的旧运行，绝不复活旧租约。
- [ ] 长任务已挂载可持久化的外置 `ProgressLedger` 与产物 SHA-256 清单（逐级拒绝符号链接与路径穿越），每轮向 L2 上下文注入精简硬事实卡防压缩漂移（见 [execution_verification_loop_guard.py](../../snippets/execution_verification_loop_guard.py)）。
- [ ] 无人值守任务已禁用模型口头自判完成。必须按业务挂齐外部确定性校验器（单测、Schema 与目标键、聚合 SQL 真库、JSON 产物内容），且无未结算后台任务和未检中断响应才锁定 `verified_done`，停滞、回退震荡或预算耗尽统一锁定 `degraded_unverified`。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸完整企业级多 Agent 长任务持久化状态机、供应链协同断点恢复与治理网关实战见 [智能供应链协同 Agent 平台](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=chapter10&utm_campaign=ai-agent-atlas) 与 [企业级 AI 网关 AegisGate](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=chapter10&utm_campaign=ai-agent-atlas)）。

继续阅读：[第四卷 · 运行、治理与离线评测层导览](README.md) · [上一章：Security 纵深防御、NL2SQL 安全与代码沙箱](../03-interaction-and-safety/09-security-nl2sql-and-sandbox.md) · [下一章预告：第 11 章 · Observability 可观测、线上排障与 Token 成本治理](README.md) · [手机端：Harness 4 层 7 张图鉴](../../diagrams/harness-4-layers/README.md) · [高频面试 20 题速答](../../interview/top-20-questions.md)
