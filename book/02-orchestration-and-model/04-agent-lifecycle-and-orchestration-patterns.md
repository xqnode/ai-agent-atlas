# 第 04 章：Agent 运行全流程与 8 种核心编排模式

[返回第二卷导览](README.md) · [手机端：运行全流程 8 张图鉴](../../diagrams/agent-lifecycle/README.md) · [手机端：8 种核心模式 9 张图鉴](../../diagrams/agent-8-patterns/README.md) · [源码：运行闭环与硬熔断](../../snippets/agent_loop_circuit_breaker.py) · [源码：路由并发与回滚护栏](../../snippets/orchestration_router_fanout_guard.py)

在 LangGraph 的上游演进记录里，默认递归步数上限曾从 `25` 一步抬升到 `10000` 以上，还出现过调用方显式传入的步数上限因撞上默认哨兵值而被配置合并静默丢弃的故障。OpenAI Agents SDK 的 Codex 运行时默认取消了模型调用轮数限制，且步数触顶后的降级出口曾绕过输出护栏直接返回。

在 DeerFlow、PydanticAI 与 AgentScope 的真实修复记录中，同类失控故障也在反复出现。重复调用工具因预览文本附带每次落盘路径而绕过检环，并行子任务各自计费在汇总前击穿父级总预算。同步超时节点无法强停后台线程，被取消的命令还会留下孤儿进程继续写工作区（对应上游修复细节与直链见后文各节）。

根因在于把需要探索的查数排障和必须确定的业务流程混进了同一条无界循环，同时把步数上限、超时取消和状态落盘寄托在框架默认行为或提示词嘱咐上。一旦工具报错反复返回、模型路由输出非法标签或某条并行分支卡死，链路就会持续烧钱空转，或把半成品写脏共享状态。

工程上的解法是采用「外硬内柔」结构：用确定性代码固定主流程、权限边界、阶段回滚和人工审批点，只把路径无法穷举的探索放进受控单节点。业务代码还要显式写死步数、工具数、耗时和费用四项硬上限，用原始输出指纹判停滞，并让所有终态都经过输出护栏与检查点落盘。

## Agent 运行全生命周期：从定口径到三态停机

给大模型挂上几个查询函数，只能算带工具的问答脚本，离生产可用还差三道工程闸门。先用「查询昨天卖得最好的商品并同步群聊」这个经典需求对照（完整案例分步见[运行全流程 8 张图鉴](../../diagrams/agent-lifecycle/README.md)）：

同一批订单数据里，按支付件数排第一的是白色杯子，按实收金额排第一的是黑色水壶。如果不先追问口径就盲目查库，算出来的结果天然偏题。查出并列结果或漏项后，模型决定补查，但权限核验和工具调用配额仍由应用代码把关。最后生成简报时，必须停在草稿态等人工拍板，严禁跳过审批直接发群。

<p align="center">
  <img src="assets/10-agent-lifecycle-state-machine.png" width="760" alt="Agent 运行全生命周期状态机与三态停机硬闸门">
</p>

把这套闭环落成服务端状态机后，整个生命周期收敛为 5 个受控阶段和 3 个互斥终态出口：

| 生命周期阶段 / 出口 | 核心动作 | 代码层硬约束 |
| :--- | :--- | :--- |
| **1. 定口径与组上下文** | 识别口径歧义、加载租户权限、组装状态与工具清单 | 缺关键口径直接走 `Blocked` 问人，未授权工具不进清单 |
| **2. 预扣预算、决策与结算** | 调用模型前原子预占步数与在途费用上界，返回后先释放预占按实结算并统一裁决超限与取消，再分派 `final` / `ask_user` / `tool_calls` | 超步数、超费用、超耗时、无计费可观测性或收到取消信号时，直接拦截并拒绝放行 |
| **3. 鉴权与受控工具** | 校验参数 Schema、执行权限与剩余工具次数，按需挂载 Skill | 写库与外发操作暂停落盘待审；审批放行工具同样计入次数上限，等锁取消不执行副作用 |
| **4. 代码验真与检环** | 用单测或业务规则验收结果，对原始输出与业务进度凭据算指纹 | 不信模型自评「已修复」；启发式判停滞，先告警纠偏再触发熔断 |
| **5. 本轮落盘与续跑准入** | 记录本轮运行检查点并核验剩余四维预算，决定是否进入下一轮推理 | 未达标且预算有余才回步骤 2；同步调用须透传剩余超时给底层客户端 |
| **三态出口：`Done` / `Blocked` / `Limit Stopped`** | 验真交付、缺依据暂停或护栏拦截、预算/异常/检环强停 | **全部终态与受控异常收敛均先过 `output_guardrail`，再触发 `on_checkpoint` 回调交给接入方持久化** |

## 为什么不能靠框架默认上限：四类真实失控现场与检环机制

线上跑出死循环和天价账单，最常见的原因是默认把安全边界交给了框架。近期的多个高星 Agent 编排框架都修过与上限、检环和计费上卷相关的真实缺陷：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **默认步数飙升与显式配置被吞**<br>[langchain-ai/langgraph PR #6676](https://github.com/langchain-ai/langgraph/pull/6676) · [#7355](https://github.com/langchain-ai/langgraph/pull/7355) · [#9417](https://github.com/langchain-ai/langgraph/pull/9417)（关 [#9416](https://github.com/langchain-ai/langgraph/issues/9416)） | 默认 `recursion_limit` 从 `25` 抬到 `10000`（后改 `10007`），维护者明确上限由应用方自担；`merge_configs` 曾用值相等判默认值，导致显式传值撞默认值时被静默丢弃 | 业务代码封装独立 `RunBudget`，禁止省略或依赖框架默认值，显式写死步数、工具数、耗时与费用四维上限 |
| **默认无上限与熔断出口绕过护栏**<br>[openai/openai-agents-python PR #6541](https://github.com/openai/openai-agents-python/pull/6541) · [#4412](https://github.com/openai/openai-agents-python/pull/4412)（关 [#4393](https://github.com/openai/openai-agents-python/issues/4393)）· [langgraph PR #9409](https://github.com/langchain-ai/langgraph/pull/9409) | Codex 运行时默认 `max_turns` 改为 `None`；触达 `max_turns` 后的降级输出曾绕过输出护栏与会话持久语义；LangGraph 停在中断或步数上限时曾漏发最后一份检查点 | 统一收口 `_finalize()`：熔断降级与受控异常收敛均先过 `output_guardrail`（生产开严格模式必传），再触发 `on_checkpoint` 回调交给接入方持久化，落盘报错直接暴露不静默吞掉 |
| **频次误杀有效任务 vs 路径绕过检环**<br>[bytedance/deer-flow PR #8248](https://github.com/bytedance/deer-flow/pull/8248)（关 [#8225](https://github.com/bytedance/deer-flow/issues/8225) / [#8228](https://github.com/bytedance/deer-flow/issues/8228)）· [#8531](https://github.com/bytedance/deer-flow/pull/8531)（关 [#8530](https://github.com/bytedance/deer-flow/issues/8530)） | 仅按单个工具调用总次数强停，会误杀多轮持续修改不同版本文件的有效任务；改为比对 `ToolMessage.content` 后，外置大输出预览自带每次随机文件路径（如 `output saved to ...`），相同结果的死循环又全数漏网 | 对 `(tool_name, canonical(args), canonical(raw_output), progress_token)` 算 SHA-256 指纹，剥离临时路径预览；有进展归零，重复 2 次告警、3 次硬熔断（返回固定回执的批量工具须附带游标或版本号） |
| **子任务与审批工具逃逸父级预算**<br>[pydantic/pydantic-ai PR #19671](https://github.com/pydantic/pydantic-ai/pull/19671)（关 [#19659](https://github.com/pydantic/pydantic-ai/issues/19659)）· [#16261](https://github.com/pydantic/pydantic-ai/pull/16261)（关 [#6886](https://github.com/pydantic/pydantic-ai/issues/6886)）· [#19723](https://github.com/pydantic/pydantic-ai/pull/19723) | 子 Agent 或 Temporal/DBOS 子工作流各自计费，并行在途请求合谋击穿父级 `request_limit` 与 `cost_limit`；实时会话里人工审批放行的工具也曾漏计 `tool_calls_limit` | 父子共享层级预算池，按「根到叶」顺次加锁原子预占步数与在途费用上界，完成后按实结算；审批放行工具同样先扣配额再执行，超限 0 增量截停 |

这里有两处容易踩反的边界。第一，无进展检环属启发式判断，不能只盯连续同工具，还要拦住 `read_file` 与 `run_test` 来回切换的 A-B-A-B 乒乓循环。若批量清理工具每次同参数都返回固定回执（如 `{"deleted": 100}`），须附带分页游标、版本号或区间进度凭据 `progress_token` 减少误杀。

第二，费用熔断按信息完整度分三档：调用前传入单步费用上界并记入在途预占（`reserved_cost`），可守住并行硬上限，客户端超时或模型缺计费时保守按上界扣减。若无上界但模型回传实费，则按调用后事后熔断兜底；若两者皆无，默认按 `billing_unknown` 停机防监控盲区，确认免费时须显式传 `cost_usd=0.0`。

下面给出父子共享预算原子预占与按实结算的核心封装：

```python
from contextlib import ExitStack
import math, threading, time

def _num(v: object, *, positive: bool = False) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)): raise ValueError(f"预算数值非法: {v!r}")
    try: out = float(v)
    except OverflowError as exc: raise ValueError(f"预算数值越界: {v!r}") from exc
    if not math.isfinite(out) or (out <= 0 if positive else out < 0): raise ValueError(f"预算数值越界: {v!r}")
    return out

class SharedUsageTracker:
    """父子共享预算池：固定根到叶祖先链，ExitStack 安全加锁防部分中断泄漏，凭证预占结算。"""
    def __init__(self, max_steps: int, max_wall_s: float, max_cost: float, parent: "SharedUsageTracker | None" = None) -> None:
        if type(max_steps) is not int or max_steps <= 0: raise ValueError(f"max_steps 须为正整数: {max_steps!r}")
        if parent is not None and not isinstance(parent, SharedUsageTracker): raise TypeError("parent 须为 SharedUsageTracker")
        self.limits = (max_steps, _num(max_wall_s, positive=True), _num(max_cost, positive=True))
        self._chain = (parent._chain if parent is not None else ()) + (self,)  # 固定祖先链，防运行期换父与死锁
        self._lock, self._started, self._tokens = threading.Lock(), time.monotonic(), {}
        self.steps, self.cost, self.reserved_cost = 0, 0.0, 0.0

    def reserve_step_ticket(self, est_cost: float = 0.0) -> tuple[object | None, str | None]:
        est = _num(est_cost)
        with ExitStack() as stack:
            for n in self._chain: stack.enter_context(n._lock)
            now = time.monotonic()  # 持锁后再取时，防等锁期间越过截止线
            for n in self._chain:
                max_steps, max_wall_s, max_cost = n.limits
                spent = n.cost + n.reserved_cost
                if now - n._started >= max_wall_s: return None, "wall_timeout"
                if n.steps + 1 > max_steps or spent >= max_cost - 1e-12 or spent + est > max_cost + 1e-12:
                    return None, "budget_exceeded"
            token = object(); self._tokens[token] = est  # 仅本池登记签发凭证，防越权释放
            for n in self._chain: n.steps, n.reserved_cost = n.steps + 1, n.reserved_cost + est
            return token, None

    def settle_step(self, token: object, actual: float | None = None) -> str | None:
        checked = None if actual is None else _num(actual)  # 消费凭证前先校验金额
        with ExitStack() as stack:
            for n in self._chain: stack.enter_context(n._lock)
            if token not in self._tokens: raise ValueError("无效或已结算的预占凭证")
            res = self._tokens.pop(token)
            act = res if checked is None else checked  # 缺计费时保守按预占上界记账
            now = time.monotonic()
            for n in self._chain: n.reserved_cost, n.cost = max(0.0, n.reserved_cost - res), n.cost + act
            for n in self._chain:  # 结算后立刻做当步事后熔断裁决
                if now - n._started >= n.limits[1]: return "wall_timeout"
                if n.cost + n.reserved_cost > n.limits[2] + 1e-12: return "budget_exceeded"
            return None
```

> 完整生产版见 [snippets/agent_loop_circuit_breaker.py](../../snippets/agent_loop_circuit_breaker.py)，进一步补齐了不可伪造的 `StepReservation` 内部账本凭证、只读父链防改挂、无预占且缺计费默认 `billing_unknown` 停机、`ProgressLoopDetector`（`ensure_ascii=True` 防孤立代理字符、`progress_token` 游标与 A-B-A-B 检环）、严格布尔 `output_guardrail` 与面向用户交付（`done` / `ask_user`）前超时复检，运行 `python snippets/agent_loop_circuit_breaker.py` 即可验证。

## 8 种核心编排模式：按四层职责选对控制流

面试和架构评审常把 8 种编排模式背成一串零散名词。真正落地时，按「控制权归代码还是归模型」拆成 4 层，选型边界一眼就能分清。单模式详细步骤卡片另见[8 种核心模式 9 张图鉴](../../diagrams/agent-8-patterns/README.md)。

<p align="center">
  <img src="assets/11-eight-orchestration-patterns-matrix.png" width="760" alt="8 种核心编排模式分层图谱与「外硬内柔」选型阶梯">
</p>

| 职责分层与模式 | 核心运行机制 | 优先适用场景 | 高发失效点 | 必配代码护栏 |
| :--- | :--- | :--- | :--- | :--- |
| **确定性编排 · 01 串行工作流** | 固定顺序分步处理，上步过检再喂下步 | 抽取 → 校验 → 模板生成等固定流水线 | 上游漏字段未被拦住，错误滚雪球传到终点 | 每步出口加 Schema 校验，失败仅限次局部重跑 |
| **确定性编排 · 02 条件路由** | 先判意图、风险或难度，分发专属模型与工具 | 客服分流、读写隔离、轻重模型分层 | 模型输出未注册标签，或路由内调空字段报错 | 白名单集合 + 置信度门槛，异常一律退回兜底分支 |
| **确定性编排 · 03 并行分治** | 无依赖子任务并发跑（分片或投票）再汇总 | 批量合规审稿、多源检索、多路共识投票 | 单条慢分支拖死整单，或高并发打垮下游接口 | 信号量并发上限 + 单路/全局超时 + 致命快停封锁排队 |
| **自主控制流 · 04 ReAct 推理行动** | 交替「思考 → 调工具 → 观察反馈」动态推进 | 故障排查、动态查数等路径难穷举的任务 | 遇报错反复重试同一工具，上下文滚雪球烧钱 | 显式四维预算预占 + 原始结果指纹启发式检环 |
| **自主控制流 · 05 计划与执行** | 先列完整步骤清单，再分步执行与局部重规划 | 多步调研报告、跨系统数据核对与对账 | 执行到一半原计划失效，从头重来引发重复写库 | 保留已完成产物与写库状态，设重规划次数硬上限 |
| **自主控制流 · 06 评估反思环** | 生成器起草，独立规则或评测器打分并带错改写 | SQL / 代码生成、高准确度合规文档 | 模型自评敷衍放过硬伤，或尾轮改写反而退化 | 独立确定性校验优先，增益停滞早停且全程保最高分 |
| **多智能体协作 · 07 主控分发协作** | 主控动态拆单，多 Worker 隔离上下文并行汇总 | 单窗装不下、需独立权限或异构模型分工 | 拆得过碎导致交接失真、Token 翻倍与写库冲突 | 写库收口到主控，子任务预算实时上卷（详见第 05 章） |
| **生产治理兜底 · 08 人工确认与硬护栏** | 代码层先拦越权与超预算，高危写操作暂停等人 | 下单、扣库存、退款、发外部通知等不可逆动作 | 仅靠内存挂起重启丢失，或等审批期间库存变价 | 检查点持久化 + 并发幂等键 + 快照版本复核（详见模板 02） |

### 确定性编排与自主控制流的核心取舍

确定性编排（01～03）的优势在于每一步的提示词极短、输入输出边界清楚。哪一步准确率掉下来，直接对单节点做离线评测和替换即可，排查成本接近常规后端服务。

自主控制流（04～06）的价值在于处理「先看第一步结果，才知道第二步查什么」的开放问题。但它有两项明确代价：总步数和延迟波动大，且历史工具返回会持续累积在上下文里。这类长程循环需要配合第 01 章双水位折叠治理，控制首字耗时与账单。

在 04 ReAct 与 05 Plan-and-Execute 之间做选择时，不能只看「有没有规划步骤」。任务只有 2～4 步且强依赖即时线索时，ReAct 更直接。任务超过 5 步且结构可提前拆清时，Plan-and-Execute 能把目标锚定在待办状态里减少走神。重规划时必须把已完成步骤与已落库副作用传入，防止重复扣款或重发通知。

至于 06 评估反思环，线上最容易做成「同一模型自己夸自己」的无效循环。只要业务存在可计算的硬标准（SQL 语法 AST、JSON Schema、单元测试、数字核引），就必须用确定性代码打分。只有风格与完整性维度再补充独立评测模型，同时保留每一轮的历史最佳草稿，避免第 3 轮改写反而把第 1 轮写对的字段改丢。

## 确定性骨架怎么守底线：白名单路由、异步快停与阶段回滚

即便选了第 1 层的确定性编排，代码细节一旦写松，依然会在路由越界、并行超时和中途失败这三处出生产事故。下面四组真实上游 PR 直接对应这三道关口：

<p align="center">
  <img src="assets/12-loop-breaker-and-fanout-rollback.png" width="760" alt="无进展指纹检环、有界并发快停与阶段回滚机制">
</p>

| 上游真实修复与直链 | 故障触发机制 | 代码级硬防线 |
| :--- | :--- | :--- |
| **条件路由白名单与脏置信度回退**<br>[crewAIInc/crewAI PR #9437](https://github.com/crewAIInc/crewAI/pull/9437)（关 [#8067](https://github.com/crewAIInc/crewAI/issues/8067)） | 把裸字符串当 `allowed_routes` 会退化成子串匹配；上游工具失败时返回缺路由字段的非字典 `ToolFailure` 模型，路由器直接调 `decision.get("choice")` 当场崩溃；`bool`、`NaN`、`Inf` 或超大整数置信度也会击穿判断 | 入口禁止 `str`/`bytes` 白名单、强校验 `fallback in allowed_routes`；先于 `float()` 截断越界整数，异常、缺字段、属性读取抛错及非法值退回 `fallback`（带有效路由字段的自定义失败包装对象由适配层先转换） |
| **同步超时无法强停与宽并行快停**<br>[langchain-ai/langgraph PR #10205](https://github.com/langchain-ai/langgraph/pull/10205) · [#9630](https://github.com/langchain-ai/langgraph/pull/9630) | 同步 `invoke()`/`stream()` 无法强行终止已启动的工作线程，`step_timeout` 只能等卡死节点自己返回后才抛 `TimeoutError`（官方已废弃同步超时）；宽并行超步原实现每次完成都重扫全部 Future，拖慢致命报错唤醒 | 并行超时统一走异步协程取消并冻结分支列表快照；`fail_fast` 必选分支报错时须在释放信号量前置位停止标记封锁排队任务，再立刻取消在途兄弟（同步阻塞事件循环只能待交回控制权后事后判超时，无法准时中断） |
| **超时哨兵被吞与取消漏清子进程**<br>[agentscope-ai/agentscope PR #4593](https://github.com/agentscope-ai/agentscope/pull/4593)（关 [#4592](https://github.com/agentscope-ai/agentscope/issues/4592)）· [#4698](https://github.com/agentscope-ai/agentscope/pull/4698)（关 [#4688](https://github.com/agentscope-ai/agentscope/issues/4688)） | 沙箱超时异常落进通用 `except Exception` 被当成普通 stderr，导致上游误判重试；取消或超时本地命令时只杀掉根 Shell，子进程仍留在后台继续写工作区 | 先复核完成时刻再分类成功或异常，明确区分 `timed_out`、`failed` 与 `cancelled`，防协程吞取消或超时后抛错吞掉超时事实；`on_cancel` 放入独立有界清理任务，自行取消、同步阻塞超限或失败显式记入 `cleanup_errors` |
| **检查点按 ID 字典序回溯丢父态**<br>[langchain-ai/langgraph PR #8557](https://github.com/langchain-ai/langgraph/pull/8557)（关 [#8550](https://github.com/langchain-ai/langgraph/issues/8550)） | SQLite 增量历史用 `id <= target_id` 范围扫描，跨进程生成的非单调父检查点 ID 若大于子 ID 会被静默跳过，导致状态水合残缺；重复写入同 ID 还会造成环链 | 顶层 `Mapping` 归一化为内置字典，内部状态仅允许精确内置纯数据结构（拒绝自定义对象、带可变属性的标量/容器子类及共享结构炸弹），锁外暂存、锁内 CAS 校验 `head_id` 与 ID 唯一性；回溯沿 `parent_checkpoint_id` 防环并返回独立快照 |

下面分别给出白名单安全路由的核心实现，以及调用配套生产护栏完成有界并发快停与阶段回滚的用法（注意：收到 `timed_out` 返回与底层副作用彻底停止是两个独立状态，并发超时取消、幂等防重复打断清理与未退出 Worker 托管统一由完整版 `run_bounded_fanout` 承接）：

```python
import inspect, math
from collections.abc import Collection, Mapping
from typing import Any

_MISSING = object()

def _read_attr(obj: Any, name: str) -> Any:
    return object.__getattribute__(obj, name) if inspect.getattr_static(obj, name, _MISSING) is not _MISSING else getattr(obj, name, _MISSING)

def select_safe_route(decision: Any, *, allowed: Collection[str], fallback: str, min_conf: float = 0.7) -> str:
    """白名单 + 置信度路由：拒裸字符串、非法门槛与不可哈希子类，统一缺失哨兵防字段错读。"""
    if isinstance(allowed, (str, bytes)) or fallback not in allowed:
        raise ValueError("allowed 须为路由集合且必须包含 fallback")
    if isinstance(min_conf, bool) or not isinstance(min_conf, (int, float)):
        raise ValueError("min_conf 须为 [0, 1] 数值")
    try: thresh = float(min_conf)
    except OverflowError as exc: raise ValueError("min_conf 越界") from exc
    if not math.isfinite(thresh) or not (0.0 <= thresh <= 1.0):
        raise ValueError("min_conf 须在 [0, 1] 范围内")
    if isinstance(decision, BaseException) or decision is None:
        return fallback
    try:
        if isinstance(decision, Mapping):
            route = decision["route"] if "route" in decision else decision.get("choice", _MISSING)
            conf = decision.get("confidence", _MISSING)
        else:
            route = _read_attr(decision, "route")
            if route is _MISSING: route = _read_attr(decision, "choice")
            conf = _read_attr(decision, "confidence")
    except Exception:
        return fallback
    if type(route) is not str or route not in allowed or isinstance(conf, bool):
        return fallback
    if isinstance(conf, int):  # 先于 float() 截断 10**400 等超大整数防 OverflowError
        return route if (0 <= conf <= 1 and conf >= thresh) else fallback
    return route if (isinstance(conf, float) and math.isfinite(conf) and thresh <= conf <= 1.0) else fallback
```

```python
import asyncio, sys
sys.path.insert(0, "snippets")  # 加载配套零依赖完整护栏实现
from orchestration_router_fanout_guard import FanoutBranch, TransactionalStateStore, run_bounded_fanout

async def run_order_checks() -> None:
    """生产调用示例：有界并发快停（区分超时与退场残留）+ 阶段失败原子回滚。"""
    cleaned = False

    async def check_inventory() -> dict[str, int]:
        await asyncio.sleep(0.01)
        return {"stock": 20}

    async def slow_risk_check() -> dict[str, str]:
        await asyncio.sleep(1.0)
        return {"risk": "ok"}

    def release_conn() -> None:
        nonlocal cleaned
        cleaned = True

    # 1. 有界并发分治：超时仅发一次取消并给足退场宽限，不打断清理；未退出 Worker 标 succeeded=False 并记 cleanup_errors
    report = await run_bounded_fanout(
        [
            FanoutBranch("inventory", check_inventory, required=True),
            FanoutBranch("risk", slow_risk_check, required=False, on_cancel=release_conn),
        ],
        max_concurrency=2,
        branch_timeout=0.05,
        total_timeout=0.50,
        cleanup_timeout=0.10,
        policy="partial_ok",
    )
    assert report.succeeded and cleaned and report.outcomes["risk"].status == "timed_out"

    # 2. 阶段暂存与原子回滚：校验未通过自动丢弃暂存态，已提交检查点零污染
    store = TransactionalStateStore({"items": []})
    res = store.run_stage(
        "commit_order",
        lambda s: s["items"].append("sku-1") or s,
        validator=lambda s: (len(s["items"]) <= 0, "exceeds_limit"),
    )
    assert (not res.committed) and res.rolled_back and store.current_state() == {"items": []}

asyncio.run(run_order_checks())
```

> 完整生产版见 [snippets/orchestration_router_fanout_guard.py](../../snippets/orchestration_router_fanout_guard.py)，涵盖入口冻结分支快照、启动前全局截止线拦截、先复核超时再分类异常、并发槽位绑定真实 Worker 生命周期、幂等单次取消不打断异步清理、每条清理钩子独立限时及防二次取消收尾、顶层 `Mapping` 归一化配精确内置纯数据乐观锁 `TransactionalStateStore`，以及带浮点容差并保最高分的 `run_evaluator_optimizer`（需硬抢占隔离时应交由独立子进程或沙箱容器）；运行 `python snippets/orchestration_router_fanout_guard.py` 即可验证。

## 生产选型原则：外硬内柔（Workflow + Skill）与按症状排障

企业级项目落地时，选编排复杂度有一条从左到右逐档升级的阶梯：**L1 单次调用 → L2 链式与路由 → L3 有界状态图（外硬内柔，生产首选）→ L4 受控自由循环**。

能用一次调用加检索解决的问答，直接停在 L1。步骤固定或意图清晰的业务（如客服分流、工单解析），优先用 L2。绝大多数核心业务链路（如供应链询价比价下单、数据查询与异常排障）最稳的形态是 L3「外硬内柔」：

- **外硬（确定性工作流骨架）**：用显式状态图和普通代码写死阶段流转、租户权限过滤、并发上限、失败回滚与高危审批停顿。任何不可逆写库都不交给模型自主决定时机。
- **内柔（单节点受控自主 + Skill 技能包）**：只在需要动态查数、补充证据或按规则起草的局部节点里，按需加载领域 Skill（核对清单、口径文档与受控脚本）并开放有界循环。步数与费用一触顶，立刻交回外层状态图收敛。
- **升级铁律**：每次决定从 L2 升到 L3，或从 L3 升到 L4，都要用固定离线评测集跑前后对照（见第四卷），核对任务通过率、P95 延迟与单次费用三笔账。只有实测收益明显超过额外延迟与账单，才放行升档。

线上编排链路出现异常时，按症状直查第一落点：

| 线上症状 | 第一排查落点 | 重点检查项 |
| :--- | :--- | :--- |
| **任务长时间不返回或账单突增** | 查单次运行步数、工具调用轨迹与父子预算快照 | 是否依赖了框架默认步数（`langgraph #6676` / `openai-agents #6541`）、是否仅按外置文件路径判重导致检环失效（`deer-flow #8531`）、子任务消耗是否实时上卷父级（`pydantic-ai #19671`） |
| **正常多步任务跑到一半被误杀** | 查检环日志与停机原因码 `stop_reason` | 是否用「单工具总次数」替代了原始结果进展判重（`deer-flow #8248`），或 `max_steps` 显式配置与默认哨兵碰撞被吞（`langgraph #9417`） |
| **并行节点超时拖垮整单或写脏工作区** | 查异步取消链与超时事件类型 | 是否在同步路径依赖 `step_timeout`（`langgraph #10205`）、超时异常是否被通用 `except` 吞成普通失败（`agentscope #4593`）、取消时是否清理了子进程树（`#4698`） |
| **路由偶发崩溃、状态残缺或改写退化** | 查路由入参类型、检查点父链与反思轮次分值 | 路由是否未拦 `ToolFailure` 非字典对象或 `NaN` 置信度（`crewAI #9437`）、检查点是否按 ID 排序扫描丢父态（`langgraph #8557`）、评估环是否覆盖了历史最高分草稿 |

## 面试深挖与上线核对

### 1. ReAct、Plan-and-Execute 和确定性 Workflow 怎么选？什么时候该用「外硬内柔」？

先看步骤能不能提前写死，再看容错成本有多高。能用串行、路由和并行把固定链路写清楚的，直接用确定性 Workflow，每个交接点都能插 Schema 校验与回滚，成本和延迟最稳。

遇到路径未知、需要边查边看的场景再上自主控制流。2～4 步短程探索直接用 ReAct。超过 5 步且目标可拆清的任务用 Plan-and-Execute，但重规划必须带入已完成产物与写库状态，并限制最大重规划次数。生产核心业务通常选「外硬内柔」：外层状态图管权限、审批和回滚，局部查数节点再按需挂领域 Skill 和受控循环。

### 2. 怎么防 Agent 陷入死循环或烧光预算？只靠最大步数或工具调用次数够吗？

不够。LangGraph 与 OpenAI Agents 的上游变更都说明框架默认值可能被放宽到上万步甚至取消。只数单个工具调用次数还会误杀多轮有效编辑，而纯等最大步数跑满早已烧掉大量 Token。

- **业务代码写死四项共享预算**：显式限制步数、工具次数（含审批放行工具）、耗时与费用。存在子任务时通过父子共享预算池按根到叶加锁，原子预占步数与单步费用上界，结算后再按实扣减；模型末步返回后先统一裁决超限与取消，再决定能否交付 `done`。
- **启发式原始输出指纹检环**：按 `(工具名, 规范化参数, 原始结果或错误, progress_token)` 算哈希，剥离每次落盘的临时路径预览。有新进展就归零计数，重复 2 次注入纠偏提示、3 次硬熔断，连同 A-B-A-B 乒乓空转一起拦住；固定回执的批量工具须附带游标或版本号。

触达上限、受控异常或检环熔断后，降级总结文本也要先过 `output_guardrail`，再触发 `on_checkpoint` 回调交给接入方持久化，避免异常出口泄露敏感字段或丢失停止现场。

### 3. 并行分治节点里有一条分支超时或报错，怎么保证不拖垮整条链路、也不把共享状态写脏？

不能把并行超时寄托在同步阻塞线程上，因为 Python 线程无法被强行中断。异步协程层要做好并发取消、清理隔离和乐观锁提交：

- **异步限流与精准超时**：用 `asyncio.Semaphore` 限流并冻结分支快照，设单路与全局超时并先复核完成时刻再分类异常，明确区分 `timed_out`、`failed` 与 `cancelled`。`fail_fast` 下必选分支失败先置位停止标记封锁排队任务，再取消在途兄弟；`on_cancel` 放在独立有界清理任务中，自行取消、阻塞超限或失败均记入 `cleanup_errors`（同步阻塞事件循环属事后识别）。
- **锁外暂存与精确纯数据乐观锁提交**：顶层 `Mapping` 先归一化为内置字典，内部状态仅允许精确内置纯数据结构（拒绝自定义对象、带可变属性的标量/容器子类及共享结构炸弹），每阶段在锁外对深拷贝暂存态执行与校验，进锁做 `head_id` 与 ID 唯一性 CAS 校验后再提交；回溯沿 `parent_checkpoint_id` 返回独立快照，异常或冲突自动回滚，已提交状态零污染。

### 上线前核对清单

- [ ] 业务代码已显式写死 `max_steps`、`max_tool_calls`、`max_wall_seconds` 与 `max_cost_usd` 四维上限；调用前预占单步费用上界可守并行硬上限，无上界但有实费走事后熔断，两者皆无默认 `billing_unknown` 停机（免费须显式传 `cost_usd=0.0`；见 [agent_loop_circuit_breaker.py](../../snippets/agent_loop_circuit_breaker.py)）。
- [ ] 启发式无进展检环基于 `(工具名, 规范化参数, 原始输出, progress_token)` 算指纹，剥离临时文件路径预览，覆盖连续同工具与 A-B-A-B 乒乓空转，并对批量工具附带游标或版本号减少误杀。
- [ ] 子 Agent、子工作流与审批放行工具的步数与在途费用已通过只读固定父链实时上卷父级共享预算池；同步调用已透传剩余超时，模型末步返回及护栏验收后先统一裁决超限与取消再放行用户交付（`done` / `ask_user`）。
- [ ] 生产模式启用 `require_output_guardrail=True`，确保三态出口与受控异常收敛均先过输出护栏，并通过 `on_checkpoint` 回调持久化 `parent_checkpoint_id` 终态（持久化失败显式暴露不静默）。
- [ ] 条件路由已校验白名单集合（拒裸字符串）与合法 `fallback`，对已识别异常、缺有效路由/置信度字段、属性读取抛错及 `bool`/`NaN`/`Inf`/`10**400` 等脏值一律回退，自定义失败包装对象由适配层转换（见 [orchestration_router_fanout_guard.py](../../snippets/orchestration_router_fanout_guard.py)）。
- [ ] 并行分治已冻结分支快照并采用异步有界并发，启动前与异常前复核截止线防漏判超时、`fail_fast` 释放信号量前先封锁排队任务、`on_cancel` 独立有界清理并暴露自行取消/超时/失败至 `cleanup_errors`；已排除同步阻塞 `step_timeout`。
- [ ] 阶段提交将顶层 `Mapping` 归一化为内置字典，内部状态限定为精确内置纯数据结构（拒绝带可变属性的标量/容器子类与共享结构炸弹），采用锁外暂存、锁内 `head_id` 乐观锁校验与深拷贝防污染，回溯沿 `parent_checkpoint_id` 返回独立快照并防环；评估反思环已加最大轮次、增益停滞早停与历史最高分保留。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸编排与审批状态机实战见 [智能供应链协同 Agent 实战专题](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=chapter04&utm_campaign=ai-agent-atlas)）。

继续阅读：[第二卷 · 编排、协作与模型层导览](README.md) · [上一章：Memory 长期记忆 4 层架构与防投毒](../01-input-and-knowledge/03-memory-4-layers-and-poisoning-defense.md) · [下一章：Multi-Agent 多智能体协作与拆分红线](05-multi-agent-collaboration-and-boundaries.md) · [手机端：运行全流程 8 张图鉴](../../diagrams/agent-lifecycle/README.md) · [手机端：8 种核心模式 9 张图鉴](../../diagrams/agent-8-patterns/README.md)
