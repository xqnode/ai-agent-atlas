"""Agent 运行全生命周期状态机、共享硬预算预占与无进展检环熔断护栏（零第三方依赖）。

解决四类真实 Agent 编排线上失控事故：
1. 框架默认步数上限不断放宽或取消（如 langchain-ai/langgraph PR #6676 将默认 recursion_limit
   从 25 抬升至 10000，PR #9417 修复显式传入等于默认值时被静默丢弃；openai/openai-agents-python
   PR #6541 将 Codex 运行时默认 max_turns 改为 None）—— 生产步数、耗时、工具次数与费用上限必须由业务代码显式写死；
2. 单靠工具调用频次熔断易误杀持续推进的有效长任务（bytedance/deer-flow PR #8248），而直接哈希
   包含每次落盘路径的预览文本又会让重复无进展工具调用绕过检环（bytedance/deer-flow PR #8531）——
   必须对原始工具输出与可选业务进度凭据（游标/版本号）算规范化指纹，剥离落盘路径预览噪音；
3. 子任务/派生 Agent 各自持有独立预算或只查不预占费用时，并行子任务可合谋击穿父级总预算（pydantic/pydantic-ai
   PR #19671 / #16261 / #19723）—— 必须通过父子共享预算树在锁内读取时钟并原子预占步数与在途费用上界，
   仅凭预算池签发凭证结算；请求异常且计费未知时保守按预占上界扣减，防止兄弟任务重复消费同一额度；
4. 触达步数上限时的降级输出绕过输出护栏、护栏执行期间越过截止时间、模型/工具/检环异常逃逸无终态，
   或停在上限/中断点时丢失最后一份检查点（openai/openai-agents-python PR #4412；langchain-ai/langgraph PR #9409）——
   所有终态出口与受控异常收敛必须严格验证布尔护栏回执、复检截止时间并触发终态检查点回调。

能力边界说明：
- 费用熔断分三档明确边界：① 传入可信单步预估上界（`estimated_step_cost_usd > 0`）→ 调用前硬预算（异常或模型未回传计费时保守按上界扣减）；② 未传预估上界但模型回传实费（`cost_usd` 为有限非负数，确认免费须显式传 `cost_usd=0.0`）→ 调用后事后熔断；③ 两者皆无（`estimated_step_cost_usd == 0.0` 且 `cost_usd is None`）→ 默认按 `billing_unknown` 收敛停机防监控盲区（仅显式设 `allow_unbilled_steps=True` 才放行无计费调试模式）。
- 同步 step_fn / tool_executor 属协作式超时与取消控制，调用方需将 tracker.remaining_wall_seconds() 透传给底层客户端超时，并在不可逆写操作执行端保留幂等与取消复核；检查点持久化回调发生在终态裁决后，落盘失败显式向外抛错。

直接运行内置自检：
    python snippets/agent_loop_circuit_breaker.py
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

LifecycleState = Literal["init", "running", "done", "blocked", "limit_stopped"]


def _require_non_empty_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须为非空字符串，当前值: {value!r}")
    return value.strip()


def _require_positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} 必须为正整数，当前值: {value!r}")
    return value


def _require_positive_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} 必须为实数，当前值: {value!r}")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} 超出有限浮点范围: {value!r}") from exc
    if not math.isfinite(out) or out <= 0.0:
        raise ValueError(f"{label} 必须为正有限数值，当前值: {value!r}")
    return out


def _require_non_negative_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} 必须为实数，当前值: {value!r}")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} 超出有限浮点范围: {value!r}") from exc
    if not math.isfinite(out) or out < 0.0:
        raise ValueError(f"{label} 必须为非负有限数值，当前值: {value!r}")
    return out


def _canonicalize(
    value: Any,
    _depth: int = 0,
    _seen: set[int] | None = None,
    _budget: list[int] | None = None,
) -> Any:
    """将任意 Python 值规整为可确定性 JSON 序列化的结构，检测循环引用并限制总节点数防 DAG 指数级展开。"""
    budget = [4096] if _budget is None else _budget
    budget[0] -= 1
    if budget[0] < 0:
        raise ValueError("指纹载荷节点总数超过 4096 上限，拒绝继续展开")
    if _depth > 32:
        return {"__depth_limit__": type(value).__name__}
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, str):
        return str(value)
    if isinstance(value, float):
        fval = float(value)
        if math.isnan(fval):
            return {"__float__": "nan"}
        if math.isinf(fval):
            return {"__float__": "inf" if fval > 0 else "-inf"}
        return fval
    if isinstance(value, bytes):
        return {"__bytes_sha256__": hashlib.sha256(value).hexdigest()}

    seen = set() if _seen is None else _seen
    obj_id = id(value)
    if obj_id in seen:
        return {"__cycle__": type(value).__name__}

    if isinstance(value, Mapping):
        seen.add(obj_id)
        try:
            items = sorted(
                ((str(k), _canonicalize(v, _depth + 1, seen, budget)) for k, v in value.items()),
                key=lambda kv: kv[0],
            )
            return {"__map__": items}
        finally:
            seen.discard(obj_id)
    if isinstance(value, tuple):
        seen.add(obj_id)
        try:
            return {"__tuple__": [_canonicalize(v, _depth + 1, seen, budget) for v in value]}
        finally:
            seen.discard(obj_id)
    if isinstance(value, (set, frozenset)):
        seen.add(obj_id)
        try:
            encoded = [_canonicalize(v, _depth + 1, seen, budget) for v in value]
            encoded.sort(key=lambda item: json.dumps(item, ensure_ascii=True, sort_keys=True))
            return {"__set__": encoded}
        finally:
            seen.discard(obj_id)
    if isinstance(value, Sequence):
        seen.add(obj_id)
        try:
            return [_canonicalize(v, _depth + 1, seen, budget) for v in value]
        finally:
            seen.discard(obj_id)
    return {"__repr__": f"{type(value).__qualname__}:{value!r}"}


def canonical_fingerprint(value: Any) -> str:
    """计算结构化载荷的稳定 SHA-256 指纹（ensure_ascii=True 免疫孤立 Unicode 代理码位编码异常）。"""
    raw = json.dumps(_canonicalize(value), ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class RunBudget:
    """业务代码显式写死的四维硬熔断预算（绝不依赖框架默认无上限或 10000 步）。"""

    max_steps: int = 12
    max_tool_calls: int = 20
    max_wall_seconds: float = 60.0
    max_cost_usd: float = 0.50
    warn_no_progress_repeats: int = 2
    max_no_progress_repeats: int = 3

    def __post_init__(self) -> None:
        _require_positive_int(self.max_steps, "max_steps")
        _require_positive_int(self.max_tool_calls, "max_tool_calls")
        _require_positive_float(self.max_wall_seconds, "max_wall_seconds")
        _require_positive_float(self.max_cost_usd, "max_cost_usd")
        _require_positive_int(self.warn_no_progress_repeats, "warn_no_progress_repeats")
        _require_positive_int(self.max_no_progress_repeats, "max_no_progress_repeats")
        if self.warn_no_progress_repeats > self.max_no_progress_repeats:
            raise ValueError("warn_no_progress_repeats 不能大于 max_no_progress_repeats")


@dataclass(frozen=True)
class UsageSnapshot:
    """单次或父级运行累计消耗与在途预占的只读快照。"""

    steps: int
    tool_calls: int
    cost_usd: float
    reserved_cost_usd: float
    elapsed_seconds: float


class StepReservation:
    """由预算池签发的不透明单步预占凭证（真实预占金额仅保存在预算池内部账本，防外部伪造或篡改）。"""

    __slots__ = ("_owner", "_token", "_reserved_cost_usd")

    def __init__(self, owner: SharedUsageTracker, token: object, reserved_cost_usd: float) -> None:
        object.__setattr__(self, "_owner", owner)
        object.__setattr__(self, "_token", token)
        object.__setattr__(self, "_reserved_cost_usd", reserved_cost_usd)

    @property
    def reserved_cost_usd(self) -> float:
        return self._reserved_cost_usd

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("StepReservation 不可篡改")


class SharedUsageTracker:
    """线程安全的层级共享预算池：锁内取时、凭证登记预占与按实结算，防止并行子任务击穿总预算。"""

    def __init__(
        self,
        budget: RunBudget,
        *,
        parent: SharedUsageTracker | None = None,
        clock: Callable[[], float] | None = None,
        name: str = "root",
    ) -> None:
        if not isinstance(budget, RunBudget):
            raise TypeError("budget 必须为 RunBudget 实例")
        if parent is not None and not isinstance(parent, SharedUsageTracker):
            raise TypeError("parent 必须为 SharedUsageTracker 或 None")
        self.name = _require_non_empty_str(name, "name")
        self.budget = budget
        self._parent = parent
        # 构造期固定不可变根到叶祖先链，禁止运行期换挂父池导致错释其他预算池的在途预占
        self._chain: tuple[SharedUsageTracker, ...] = (parent._chain if parent is not None else ()) + (self,)
        if parent is not None:
            if clock is not None and clock is not parent._clock:
                raise ValueError("子预算池必须与父级共享同一时钟源，禁止注入不一致的 clock")
            self._clock = parent._clock
        else:
            self._clock = clock or time.monotonic
        self._started_at = _require_non_negative_float(self._clock(), "clock()")
        self._lock = threading.Lock()
        self._steps = 0
        self._tool_calls = 0
        self._cost_usd = 0.0
        self._reserved_cost_usd = 0.0
        # 仅登记本池签发的在途凭证，防止伪造凭证或兄弟任务越权释放他人预占
        self._active_reservations: dict[object, float] = {}
        self._settled_tokens: set[object] = set()

    @property
    def parent(self) -> SharedUsageTracker | None:
        """只读父预算池引用，构造后不可改挂。"""
        return self._parent

    def _acquire_lineage(self) -> tuple[SharedUsageTracker, ...]:
        """严格按构造期固定的根到叶祖先链加锁，保证多层并发子任务零死锁且结算与预占始终命中同一预算链。"""
        acquired: list[SharedUsageTracker] = []
        try:
            for node in self._chain:
                node._lock.acquire()
                acquired.append(node)
        except BaseException:
            for node in reversed(acquired):
                node._lock.release()
            raise
        return self._chain

    @staticmethod
    def _release_lineage(nodes: Sequence[SharedUsageTracker]) -> None:
        for node in reversed(nodes):
            node._lock.release()

    def _resolve_now_locked(self) -> float:
        """统一在获取整条父子链锁之后读取根时钟，禁止外部传入过期时间戳绕过墙钟上限。"""
        return _require_non_negative_float(self._clock(), "clock()")

    def _check_unlocked(
        self,
        now: float,
        *,
        add_steps: int = 0,
        add_tools: int = 0,
        add_cost: float = 0.0,
        is_new_action: bool = False,
    ) -> str | None:
        elapsed = max(0.0, now - self._started_at)
        if elapsed >= self.budget.max_wall_seconds:
            return f"wall_timeout:{self.name}"
        if self._steps + add_steps > self.budget.max_steps:
            return f"max_steps_exceeded:{self.name}"
        if self._tool_calls + add_tools > self.budget.max_tool_calls:
            return f"max_tool_calls_exceeded:{self.name}"
        committed_and_reserved = self._cost_usd + self._reserved_cost_usd
        # 预算已耗尽时，禁止再以 estimated_cost_usd=0 放行新一轮模型调用或工具调用
        if is_new_action and committed_and_reserved >= self.budget.max_cost_usd - 1e-12:
            return f"max_cost_exceeded:{self.name}"
        if committed_and_reserved + add_cost > self.budget.max_cost_usd + 1e-12:
            return f"max_cost_exceeded:{self.name}"
        return None

    def remaining_wall_seconds(self) -> float:
        """返回整条父子预算链剩余最短墙钟时间，供同步/异步客户端与护栏透传请求超时。"""
        nodes = self._acquire_lineage()
        try:
            ts = self._resolve_now_locked()
            return min(max(0.0, node.budget.max_wall_seconds - max(0.0, ts - node._started_at)) for node in nodes)
        finally:
            self._release_lineage(nodes)

    def reserve_step_ticket(
        self,
        *,
        estimated_cost_usd: float = 0.0,
    ) -> tuple[StepReservation | None, str | None]:
        """执行模型步骤前在整条父子预算链上原子预占步数与在途费用上界，签发不可伪造结算凭证。"""
        est_cost = _require_non_negative_float(estimated_cost_usd, "estimated_cost_usd")
        nodes = self._acquire_lineage()
        try:
            ts = self._resolve_now_locked()
            for node in nodes:
                reason = node._check_unlocked(ts, add_steps=1, add_cost=est_cost, is_new_action=True)
                if reason is not None:
                    return None, reason
            token = object()
            self._active_reservations[token] = est_cost
            for node in nodes:
                node._steps += 1
                node._reserved_cost_usd += est_cost
            return StepReservation(self, token, est_cost), None
        finally:
            self._release_lineage(nodes)

    def reserve_step(self, *, estimated_cost_usd: float = 0.0) -> str | None:
        """简写接口：预占步数与费用（若需释放未用预占请使用 reserve_step_ticket + settle_step）。"""
        _ticket, reason = self.reserve_step_ticket(estimated_cost_usd=estimated_cost_usd)
        return reason

    def settle_step(
        self,
        reservation: StepReservation,
        *,
        actual_cost_usd: float | None = None,
        billing_unknown: bool = False,
    ) -> str | None:
        """凭已签发凭证释放预占并按实结算（幂等防重；计费未知时保守按预占上界扣减，防止兄弟击穿父预算）。"""
        if not isinstance(reservation, StepReservation) or reservation._owner is not self:
            raise ValueError("reservation 非当前 SharedUsageTracker 签发的有效凭证")
        if not isinstance(billing_unknown, bool):
            raise TypeError("billing_unknown 必须为 bool")
        explicit_actual = None if actual_cost_usd is None else _require_non_negative_float(actual_cost_usd, "actual_cost_usd")

        nodes = self._acquire_lineage()
        try:
            ts = self._resolve_now_locked()
            token = reservation._token
            if token in self._active_reservations:
                recorded_reserved = self._active_reservations.pop(token)
                self._settled_tokens.add(token)
                # 计费状态未知时（如客户端超时/断连，服务端可能已完成推理）保守按预占上界记账
                settled_cost = recorded_reserved if (billing_unknown or explicit_actual is None) else explicit_actual
                for node in nodes:
                    node._reserved_cost_usd = max(0.0, node._reserved_cost_usd - recorded_reserved)
                    node._cost_usd += settled_cost
            elif token not in self._settled_tokens:
                raise ValueError("reservation 未在本预算池登记（禁止伪造凭证）")

            for node in nodes:
                reason = node._check_unlocked(ts)
                if reason is not None:
                    return reason
            return None
        finally:
            self._release_lineage(nodes)

    def reserve_tool_call(self, *, count: int = 1) -> str | None:
        """执行工具前（含审批放行工具）原子扣减父子链 tool_calls 预算（对齐 pydantic-ai #19723）。"""
        n = _require_positive_int(count, "count")
        nodes = self._acquire_lineage()
        try:
            ts = self._resolve_now_locked()
            for node in nodes:
                reason = node._check_unlocked(ts, add_tools=n, is_new_action=True)
                if reason is not None:
                    return reason
            for node in nodes:
                node._tool_calls += n
            return None
        finally:
            self._release_lineage(nodes)

    def record_cost(self, cost_usd: float) -> str | None:
        """仅用于追加已确认的真实费用到整条父子预算链（严禁按裸金额释放他人预占）。"""
        delta = _require_non_negative_float(cost_usd, "cost_usd")
        nodes = self._acquire_lineage()
        try:
            ts = self._resolve_now_locked()
            for node in nodes:
                node._cost_usd += delta
            for node in nodes:
                reason = node._check_unlocked(ts)
                if reason is not None:
                    return reason
            return None
        finally:
            self._release_lineage(nodes)

    def check_limits(self) -> str | None:
        """检查当前父子链是否已触及任一硬上限（耗时/步数/工具数/费用）。"""
        nodes = self._acquire_lineage()
        try:
            ts = self._resolve_now_locked()
            for node in nodes:
                reason = node._check_unlocked(ts)
                if reason is not None:
                    return reason
            return None
        finally:
            self._release_lineage(nodes)

    def snapshot(self) -> UsageSnapshot:
        with self._lock:
            ts = self._resolve_now_locked()
            return UsageSnapshot(
                steps=self._steps,
                tool_calls=self._tool_calls,
                cost_usd=round(self._cost_usd, 6),
                reserved_cost_usd=round(self._reserved_cost_usd, 6),
                elapsed_seconds=round(max(0.0, ts - self._started_at), 6),
            )


@dataclass(frozen=True)
class LoopObservation:
    """单次工具调用后的启发式停滞检环判定结果。"""

    verdict: Literal["progress", "warn", "hard_stop"]
    no_progress_streak: int
    signature: str


class ProgressLoopDetector:
    """基于原始载荷指纹与可选业务进度凭据的启发式无进展检环器。

    - 对原始返回 raw_output（而非含每次临时文件路径的 display_preview）算指纹，堵死外置路径绕过检环（对齐 deer-flow #8531）；
    - 同一工具只要参数、原始返回或业务进度凭据 progress_token（如分页游标/版本号/已处理区间）推进，即清零停滞计数（对齐 deer-flow #8248）；
    - 同时捕获单工具连调死循环（A->A->A）与双工具乒乓死循环（A->B->A->B）。
    """

    def __init__(self, *, warn_repeats: int = 2, hard_repeats: int = 3) -> None:
        self.warn_repeats = _require_positive_int(warn_repeats, "warn_repeats")
        self.hard_repeats = _require_positive_int(hard_repeats, "hard_repeats")
        if self.warn_repeats > self.hard_repeats:
            raise ValueError("warn_repeats 不能大于 hard_repeats")
        self._seen_signatures: set[str] = set()
        self.no_progress_streak: int = 0

    def observe(
        self,
        tool_name: str,
        args: Any,
        *,
        raw_output: Any = None,
        error: str | None = None,
        display_preview: str | None = None,
        progress_token: Any = None,
    ) -> LoopObservation:
        """记录单次工具执行结果；刻意忽略 display_preview 中的每次随机/临时路径噪音。"""
        _ = display_preview  # 仅显式接收以便调用方对照，严禁参与指纹哈希
        clean_name = _require_non_empty_str(tool_name, "tool_name")
        outcome = ("error", error.strip()) if isinstance(error, str) else (("error", repr(error)) if error is not None else ("ok", raw_output))
        sig = canonical_fingerprint(
            {
                "tool": clean_name,
                "args_hash": canonical_fingerprint(args),
                "outcome_hash": canonical_fingerprint(outcome),
                "progress_token": progress_token,
            }
        )
        if sig not in self._seen_signatures:
            self._seen_signatures.add(sig)
            self.no_progress_streak = 0
            return LoopObservation(verdict="progress", no_progress_streak=0, signature=sig)

        self.no_progress_streak += 1
        if self.no_progress_streak >= self.hard_repeats:
            return LoopObservation(verdict="hard_stop", no_progress_streak=self.no_progress_streak, signature=sig)
        if self.no_progress_streak >= self.warn_repeats:
            return LoopObservation(verdict="warn", no_progress_streak=self.no_progress_streak, signature=sig)
        return LoopObservation(verdict="progress", no_progress_streak=self.no_progress_streak, signature=sig)


@dataclass(frozen=True)
class ToolAction:
    tool_name: str
    args: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        clean = _require_non_empty_str(self.tool_name, "tool_name")
        object.__setattr__(self, "tool_name", clean)
        if not isinstance(self.args, Mapping):
            raise TypeError("ToolAction.args 必须为 Mapping")


@dataclass(frozen=True)
class ModelStepDecision:
    """模型单步决策：最终交付、缺少依据请求追问，或发起受控工具调用。

    cost_usd 默认为 None（表示适配器未返回计费信息），结算时保守按预占上界扣减；
    仅确认免费时显式传 cost_usd=0.0。
    """

    kind: Literal["final", "ask_user", "tool_calls"]
    output: str = ""
    tool_calls: tuple[ToolAction, ...] = ()
    cost_usd: float | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("final", "ask_user", "tool_calls"):
            raise ValueError(f"非法决策类型: {self.kind!r}")
        if not isinstance(self.output, str):
            raise TypeError(f"ModelStepDecision.output 必须为 str，当前类型: {type(self.output).__name__}")
        if self.cost_usd is not None:
            _require_non_negative_float(self.cost_usd, "cost_usd")
        if self.kind == "tool_calls":
            if not isinstance(self.tool_calls, Sequence) or isinstance(self.tool_calls, (str, bytes, bytearray)):
                raise TypeError("tool_calls 必须为 ToolAction 序列")
            actions = tuple(self.tool_calls)
            if not actions or not all(isinstance(a, ToolAction) for a in actions):
                raise ValueError("kind='tool_calls' 时必须提供至少一个合法 ToolAction")
            object.__setattr__(self, "tool_calls", actions)


@dataclass(frozen=True)
class ToolExecutionResult:
    """工具执行回执：显式拆分原始载荷 raw_output、可选落盘预览 display_preview 与业务进度凭据 progress_token。"""

    raw_output: Any = None
    display_preview: str | None = None
    error: str | None = None
    progress_token: Any = None


@dataclass(frozen=True)
class RunCheckpoint:
    """每步及终态必出的不可变检查点，串联 parent_checkpoint_id 供外部持久化与审计回溯。"""

    checkpoint_id: str
    parent_checkpoint_id: str | None
    step: int
    state: LifecycleState
    stop_reason: str | None
    output_preview: str


@dataclass(frozen=True)
class RunResult:
    """有界运行闭环的结构化终态结果。"""

    state: LifecycleState
    output: str
    stop_reason: str
    usage: UsageSnapshot
    checkpoints: tuple[RunCheckpoint, ...]
    steering_notes: tuple[str, ...]
    guardrail_rejected: bool = False


class BoundedAgentRunner:
    """生产级有界 Agent 运行器：强制三态出口、共享预算预占、启发式检环、严格护栏与终态检查点回调。"""

    SAFE_REDACTED_OUTPUT = "任务输出未通过安全与合规护栏，已中止交付并记录审计轨迹。"

    def __init__(
        self,
        budget: RunBudget | None = None,
        *,
        tracker: SharedUsageTracker | None = None,
        output_guardrail: Callable[[str], tuple[bool, str | None]] | None = None,
        require_output_guardrail: bool = False,
        fallback_builder: Callable[[str, list[dict[str, Any]]], str] | None = None,
        on_checkpoint: Callable[[RunCheckpoint], None] | None = None,
        estimated_step_cost_usd: float = 0.0,
        allow_unbilled_steps: bool = False,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if tracker is not None:
            if budget is not None and budget != tracker.budget:
                raise ValueError("同时传入 budget 与 tracker 时两者预算必须一致")
            self.tracker = tracker
            self.budget = tracker.budget
        else:
            if budget is None:
                raise ValueError("必须显式传入 RunBudget 或 SharedUsageTracker（禁止默认无上限）")
            self.budget = budget
            self.tracker = SharedUsageTracker(budget, clock=clock or time.monotonic)
        if not isinstance(require_output_guardrail, bool):
            raise TypeError("require_output_guardrail 必须为 bool")
        if not isinstance(allow_unbilled_steps, bool):
            raise TypeError("allow_unbilled_steps 必须为 bool")
        if require_output_guardrail and output_guardrail is None:
            raise ValueError("生产严格模式下必须提供 output_guardrail 回调")
        if on_checkpoint is not None:
            if not callable(on_checkpoint) or inspect.iscoroutinefunction(on_checkpoint):
                raise TypeError("on_checkpoint 必须为同步可调用函数，禁止传入 async 协程函数")
        self.output_guardrail = output_guardrail
        self.fallback_builder = fallback_builder
        self.on_checkpoint = on_checkpoint
        self.estimated_step_cost_usd = _require_non_negative_float(estimated_step_cost_usd, "estimated_step_cost_usd")
        self.allow_unbilled_steps = allow_unbilled_steps

    def _safe_fallback(
        self,
        reason: str,
        history: list[dict[str, Any]],
        default_msg: str,
        *,
        checkpoints: list[RunCheckpoint],
        step: int,
    ) -> str:
        """安全构造降级文案：普通异常退回默认文案；遇 CancelledError 先用安全文案落盘终态检查点再传播取消。"""
        if self.fallback_builder is None:
            return default_msg
        try:
            built = self.fallback_builder(reason, history)
            return built if isinstance(built, str) else default_msg
        except asyncio.CancelledError:
            self._emit_checkpoint(
                checkpoints,
                step=step,
                state="limit_stopped",
                stop_reason=f"fallback_cancelled:{reason}",
                output="降级文案构造被异步取消，已使用安全文案记录终态检查点。",
            )
            raise
        except Exception:
            return default_msg

    def _emit_checkpoint(
        self,
        checkpoints: list[RunCheckpoint],
        *,
        step: int,
        state: LifecycleState,
        stop_reason: str | None,
        output: str,
    ) -> None:
        """构造检查点并调用持久化回调；若回调抛错直接向上暴露，绝不静默宣称已落盘。"""
        parent_id = checkpoints[-1].checkpoint_id if checkpoints else None
        ckpt = RunCheckpoint(
            checkpoint_id=f"ckpt-{len(checkpoints) + 1:04d}",
            parent_checkpoint_id=parent_id,
            step=step,
            state=state,
            stop_reason=stop_reason,
            output_preview=output[:120],
        )
        if self.on_checkpoint is not None:
            cb_res = self.on_checkpoint(ckpt)
            if inspect.isawaitable(cb_res):
                if inspect.iscoroutine(cb_res):
                    cb_res.close()
                raise TypeError("on_checkpoint 返回了未等待的 Awaitable，必须同步完成持久化")
        checkpoints.append(ckpt)

    def _finalize(
        self,
        *,
        target_state: LifecycleState,
        raw_output: str,
        stop_reason: str,
        step: int,
        checkpoints: list[RunCheckpoint],
        steering_notes: list[str],
        cancel_event: threading.Event | None = None,
    ) -> RunResult:
        """所有终态出口先严格校验布尔护栏，对面向用户的交付（done 与 ask_user）复检护栏耗时与取消信号，最后触发终态检查点回调。"""
        final_state = target_state
        final_output = raw_output
        final_reason = stop_reason
        rejected = False

        if self.output_guardrail is not None:
            try:
                guard_res = self.output_guardrail(raw_output)
                if not isinstance(guard_res, tuple) or len(guard_res) != 2:
                    ok, reject_reason = False, "guardrail_invalid_return"
                else:
                    ok, reject_reason = guard_res
            except asyncio.CancelledError:
                self._emit_checkpoint(
                    checkpoints,
                    step=step,
                    state="limit_stopped",
                    stop_reason=f"guardrail_cancelled:{stop_reason}",
                    output="输出护栏校验被异步取消，已中止交付并记录终态检查点。",
                )
                raise
            except Exception as exc:
                ok, reject_reason = False, f"guardrail_error:{type(exc).__name__}"

            # 仅严格布尔 True 才放行，拒绝字符串 "false" 等 truthy 脏值，且强校验拒绝原因防不可格式化对象抛错
            if ok is not True:
                rejected = True
                final_state = "blocked"
                final_output = self.SAFE_REDACTED_OUTPUT
                if not isinstance(ok, bool):
                    final_reason = f"output_guardrail_blocked:invalid_bool_{type(ok).__name__}"
                elif reject_reason is not None and type(reject_reason) is not str:
                    final_reason = "output_guardrail_blocked:invalid_reason_type"
                else:
                    final_reason = f"output_guardrail_blocked:{(reject_reason[:200] if reject_reason else stop_reason)}"

        # 交付给用户（done 或未拦截的 ask_user 追问）前再次复检取消与预算/截止时间（含等预算锁期间收到的取消信号）
        if final_state == "done" or (final_state == "blocked" and not rejected and final_reason == "needs_user_input"):
            if cancel_event is not None and cancel_event.is_set():
                final_state = "limit_stopped"
                final_output = "输出护栏验收期间收到取消信号，已中止交付。"
                final_reason = "cancelled_during_finalize"
            else:
                post_guard_limit = self.tracker.check_limits()
                if cancel_event is not None and cancel_event.is_set():
                    final_state = "limit_stopped"
                    final_output = "终态预算复检等锁期间收到取消信号，已中止交付。"
                    final_reason = "cancelled_during_finalize"
                elif post_guard_limit is not None:
                    final_state = "limit_stopped"
                    final_output = f"输出护栏验收期间触达预算或耗时上限（{post_guard_limit}），已中止交付。"
                    final_reason = post_guard_limit

        self._emit_checkpoint(
            checkpoints,
            step=step,
            state=final_state,
            stop_reason=final_reason,
            output=final_output,
        )
        return RunResult(
            state=final_state,
            output=final_output,
            stop_reason=final_reason,
            usage=self.tracker.snapshot(),
            checkpoints=tuple(checkpoints),
            steering_notes=tuple(steering_notes),
            guardrail_rejected=rejected,
        )

    def run(
        self,
        task: str,
        *,
        step_fn: Callable[[list[dict[str, Any]], int], ModelStepDecision],
        tool_executor: Callable[[ToolAction], ToolExecutionResult],
        cancel_event: threading.Event | None = None,
    ) -> RunResult:
        """运行完整「预占预算 -> 决策 -> 统一切断裁决 -> 受控工具 -> 检环 -> 终态护栏」有界闭环。"""
        clean_task = _require_non_empty_str(task, "task")
        history: list[dict[str, Any]] = [{"role": "user", "content": clean_task}]
        detector = ProgressLoopDetector(
            warn_repeats=self.budget.warn_no_progress_repeats,
            hard_repeats=self.budget.max_no_progress_repeats,
        )
        checkpoints: list[RunCheckpoint] = []
        steering_notes: list[str] = []
        step_num = 0
        self._emit_checkpoint(checkpoints, step=0, state="init", stop_reason=None, output="")

        while True:
            if cancel_event is not None and cancel_event.is_set():
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output="任务收到外部取消信号，已停止后续执行。",
                    stop_reason="cancelled",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            ticket, limit_reason = self.tracker.reserve_step_ticket(estimated_cost_usd=self.estimated_step_cost_usd)
            if limit_reason is not None or ticket is None:
                reason = limit_reason or "budget_rejected"
                fallback = self._safe_fallback(
                    reason,
                    history,
                    f"已触达运行预算上限（{reason}），停止继续探索并保留已有上下文。",
                    checkpoints=checkpoints,
                    step=step_num,
                )
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output=fallback,
                    stop_reason=reason,
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            # 等预算锁期间收到取消信号时，模型尚未发起调用，先按 0 释放预占凭证再停机
            if cancel_event is not None and cancel_event.is_set():
                self.tracker.settle_step(ticket, actual_cost_usd=0.0)
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output="等待预算锁期间收到外部取消信号，已释放预占并停止模型调用。",
                    stop_reason="cancelled",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            step_num += 1
            try:
                decision = step_fn(history, step_num)
                if not isinstance(decision, ModelStepDecision):
                    raise TypeError(f"step_fn 必须返回 ModelStepDecision，当前: {type(decision).__name__}")
            except asyncio.CancelledError:
                self.tracker.settle_step(ticket, actual_cost_usd=None, billing_unknown=True)
                self._finalize(
                    target_state="limit_stopped",
                    raw_output="模型步骤被异步取消，已保守结算预占并落盘终态检查点。",
                    stop_reason="cancelled_error",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )
                raise
            except Exception as exc:
                # 仅当客户端显式标明 confirmed_unbilled=True（请求未发出）才按 0 结算；属性抛 CancelledError 亦须保守结算并落终态
                try:
                    confirmed_unbilled = getattr(exc, "confirmed_unbilled", False) is True
                except asyncio.CancelledError:
                    self.tracker.settle_step(ticket, actual_cost_usd=None, billing_unknown=True)
                    self._finalize(
                        target_state="limit_stopped",
                        raw_output="异常计费属性读取期间被异步取消，已保守结算预占并落盘终态检查点。",
                        stop_reason="cancelled_error",
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )
                    raise
                except Exception:
                    confirmed_unbilled = False
                self.tracker.settle_step(
                    ticket,
                    actual_cost_usd=0.0 if confirmed_unbilled else None,
                    billing_unknown=not confirmed_unbilled,
                )
                err_reason = f"step_error:{type(exc).__name__}"
                fallback = self._safe_fallback(
                    err_reason,
                    history,
                    f"模型步骤执行异常（{type(exc).__name__}），已保守记账并收敛停机。",
                    checkpoints=checkpoints,
                    step=step_num,
                )
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output=fallback,
                    stop_reason=err_reason,
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            # 1. 模型返回后先核对计费可观测性再按实结算：既无预占上界又缺实际计费时默认 fail-closed（防费用盲区）
            unaccounted_billing = (
                self.estimated_step_cost_usd == 0.0
                and decision.cost_usd is None
                and not self.allow_unbilled_steps
            )
            post_limit_reason = self.tracker.settle_step(
                ticket,
                actual_cost_usd=decision.cost_usd,
                billing_unknown=(decision.cost_usd is None),
            )
            if cancel_event is not None and cancel_event.is_set():
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output="模型返回期间收到外部取消信号，已停止交付并收敛。",
                    stop_reason="cancelled",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )
            if post_limit_reason is not None:
                fallback = self._safe_fallback(
                    post_limit_reason,
                    history,
                    f"模型步结算后触达预算或耗时上限（{post_limit_reason}），已中止交付。",
                    checkpoints=checkpoints,
                    step=step_num,
                )
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output=fallback,
                    stop_reason=post_limit_reason,
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )
            if unaccounted_billing:
                fallback = self._safe_fallback(
                    "billing_unknown",
                    history,
                    "本步既未配置单步费用预估上界，模型也未返回实际计费，无法执行费用熔断，已中止交付（免费调用请显式传 cost_usd=0.0）。",
                    checkpoints=checkpoints,
                    step=step_num,
                )
                return self._finalize(
                    target_state="limit_stopped",
                    raw_output=fallback,
                    stop_reason="billing_unknown",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            # 2. 预算与取消全部通过后再分派终态或工具调用
            if decision.kind == "final":
                return self._finalize(
                    target_state="done",
                    raw_output=decision.output,
                    stop_reason="completed",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            if decision.kind == "ask_user":
                return self._finalize(
                    target_state="blocked",
                    raw_output=decision.output,
                    stop_reason="needs_user_input",
                    step=step_num,
                    checkpoints=checkpoints,
                    steering_notes=steering_notes,
                    cancel_event=cancel_event,
                )

            # 3. 执行受控工具调用：先预扣工具额度，将工具执行、结果解析与检环异常统一纳入终态收敛
            for action in decision.tool_calls:
                if cancel_event is not None and cancel_event.is_set():
                    return self._finalize(
                        target_state="limit_stopped",
                        raw_output="工具调度前收到取消信号，已中止执行。",
                        stop_reason="cancelled",
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )

                tool_limit = self.tracker.reserve_tool_call()
                if tool_limit is not None:
                    fallback = self._safe_fallback(
                        tool_limit,
                        history,
                        f"工具调用次数或预算触达上限（{tool_limit}），已停机收敛。",
                        checkpoints=checkpoints,
                        step=step_num,
                    )
                    return self._finalize(
                        target_state="limit_stopped",
                        raw_output=fallback,
                        stop_reason=tool_limit,
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )

                # 等工具预算锁期间收到取消信号时，严禁继续执行工具副作用
                if cancel_event is not None and cancel_event.is_set():
                    return self._finalize(
                        target_state="limit_stopped",
                        raw_output=f"等待工具预算锁期间收到取消信号，已中止工具 {action.tool_name} 执行。",
                        stop_reason="cancelled",
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )

                try:
                    # 执行工具前先对参数做规范化快照，防止 tool_executor 就地注入 trace_id 等元数据绕过检环或污染历史
                    args_snapshot = _canonicalize(action.args)
                    tool_res = tool_executor(action)
                    if not isinstance(tool_res, ToolExecutionResult):
                        raise TypeError(f"tool_executor 必须返回 ToolExecutionResult，当前: {type(tool_res).__name__}")
                    obs = detector.observe(
                        action.tool_name,
                        args_snapshot,
                        raw_output=tool_res.raw_output,
                        error=tool_res.error,
                        display_preview=tool_res.display_preview,
                        progress_token=tool_res.progress_token,
                    )
                except asyncio.CancelledError:
                    self._finalize(
                        target_state="limit_stopped",
                        raw_output=f"工具 {action.tool_name} 执行被异步取消，已记录终态检查点。",
                        stop_reason=f"tool_cancelled:{action.tool_name}",
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )
                    raise
                except Exception as exc:
                    err_reason = f"tool_error:{action.tool_name}:{type(exc).__name__}"
                    fallback = self._safe_fallback(
                        err_reason,
                        history,
                        f"工具 {action.tool_name} 执行或检环异常（{type(exc).__name__}），已收敛停机。",
                        checkpoints=checkpoints,
                        step=step_num,
                    )
                    return self._finalize(
                        target_state="limit_stopped",
                        raw_output=fallback,
                        stop_reason=err_reason,
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )

                history.append(
                    {
                        "role": "tool",
                        "tool_name": action.tool_name,
                        "args": args_snapshot,
                        "preview": tool_res.display_preview if tool_res.display_preview is not None else tool_res.raw_output,
                        "error": tool_res.error,
                    }
                )
                if obs.verdict == "warn":
                    note = f"[LOOP_WARN] 工具 {action.tool_name} 连续 {obs.no_progress_streak} 次无新进展，请更换策略或收敛作答。"
                    steering_notes.append(note)
                    history.append({"role": "system", "content": note})
                elif obs.verdict == "hard_stop":
                    reason = f"no_progress_loop:{action.tool_name}"
                    fallback = self._safe_fallback(
                        reason,
                        history,
                        f"检测到工具 {action.tool_name} 连续 {obs.no_progress_streak} 次原地空转，已触发无进展硬熔断。",
                        checkpoints=checkpoints,
                        step=step_num,
                    )
                    return self._finalize(
                        target_state="limit_stopped",
                        raw_output=fallback,
                        stop_reason=reason,
                        step=step_num,
                        checkpoints=checkpoints,
                        steering_notes=steering_notes,
                        cancel_event=cancel_event,
                    )

            self._emit_checkpoint(checkpoints, step=step_num, state="running", stop_reason=None, output="")


def _self_check() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # 1. 在途费用预占 + 未知计费异常保守扣减：子任务 A 超时后保留 0.6 记账，兄弟 B 无法再预占 0.6 击穿 1.0 父上限
    parent = SharedUsageTracker(RunBudget(max_steps=10, max_cost_usd=1.0), name="parent")
    ca = SharedUsageTracker(RunBudget(max_steps=5, max_cost_usd=1.0), parent=parent, name="a")
    cb = SharedUsageTracker(RunBudget(max_steps=5, max_cost_usd=1.0), parent=parent, name="b")
    res_a = BoundedAgentRunner(tracker=ca, estimated_step_cost_usd=0.6).run(
        "超时计费未知",
        step_fn=lambda _h, _s: (_ for _ in ()).throw(TimeoutError("client_timeout_after_billing")),
        tool_executor=lambda _a: ToolExecutionResult(),
    )
    assert res_a.state == "limit_stopped" and parent.snapshot().cost_usd == 0.6
    t_b, err_b = cb.reserve_step_ticket(estimated_cost_usd=0.6)
    assert t_b is None and err_b == "max_cost_exceeded:parent"

    # 2. 原始输出相同但每次落盘预览路径不同（对齐 deer-flow #8531）：仍准确触发无进展硬熔断
    call_idx = 0
    runner = BoundedAgentRunner(
        RunBudget(max_steps=10, max_tool_calls=10, max_wall_seconds=30.0, max_cost_usd=1.0, warn_no_progress_repeats=2, max_no_progress_repeats=3)
    )

    def spin_step(_history: list[dict[str, Any]], _step: int) -> ModelStepDecision:
        return ModelStepDecision(kind="tool_calls", tool_calls=(ToolAction("web_fetch", {"url": "https://example.com"}),), cost_usd=0.01)

    def externalized_tool(_action: ToolAction) -> ToolExecutionResult:
        nonlocal call_idx
        call_idx += 1
        return ToolExecutionResult(
            raw_output={"status": 200, "body": "identical payload"},
            display_preview=f"output saved to /tmp/fetch_{call_idx}.txt",
        )

    spin_res = runner.run("抓取页面并汇总", step_fn=spin_step, tool_executor=externalized_tool)
    assert spin_res.state == "limit_stopped" and spin_res.stop_reason == "no_progress_loop:web_fetch"
    assert spin_res.checkpoints[-1].state == "limit_stopped"

    # 3. 触达 max_steps 后的降级输出触发输出护栏（对齐 openai-agents-python #4412）：改判 blocked 并脱敏
    guard_runner = BoundedAgentRunner(
        RunBudget(max_steps=1, max_tool_calls=2, max_wall_seconds=30.0, max_cost_usd=1.0),
        output_guardrail=lambda text: ("SECRET_KEY" not in text, "contains_secret"),
        require_output_guardrail=True,
        fallback_builder=lambda _reason, _hist: "降级草稿误带 SECRET_KEY=123",
    )
    guard_res = guard_runner.run(
        "查询报表",
        step_fn=lambda _h, _s: ModelStepDecision(kind="tool_calls", tool_calls=(ToolAction("query", {"id": 1}),), cost_usd=0.0),
        tool_executor=lambda _a: ToolExecutionResult(raw_output="rows=1"),
    )
    assert guard_res.state == "blocked" and guard_res.guardrail_rejected
    assert "SECRET_KEY" not in guard_res.output

    # 4. 既无预估上界又缺实际计费时默认 fail-closed（billing_unknown），防止费用监控盲区
    unbilled_res = BoundedAgentRunner(RunBudget(max_cost_usd=0.01)).run(
        "无计费测试",
        step_fn=lambda _h, _s: ModelStepDecision(kind="final", output="ok"),
        tool_executor=lambda _a: ToolExecutionResult(),
    )
    assert unbilled_res.state == "limit_stopped" and unbilled_res.stop_reason == "billing_unknown"

    print(
        f"自检通过：未知计费保守拦截={err_b} | 外置路径检环={spin_res.stop_reason} | "
        f"熔断出口护栏={guard_res.state}({guard_res.stop_reason})"
    )


if __name__ == "__main__":
    _self_check()
