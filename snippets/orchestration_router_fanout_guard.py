"""确定性编排护栏：白名单置信度路由、有界并发超时取消、阶段回滚与评估保最佳（零第三方依赖）。

解决四类真实编排控制流线上故障：
1. 条件路由误将裸字符串当作合法路由集合，或模型返回非字典失败对象、布尔/NaN/超大整数/越界置信度与幻觉标签导致路由崩溃或跳进未注册分支
   （对齐 crewAIInc/crewAI PR #9437）；
2. 并行分治无并发上限压垮下游、同步阻塞路径无法真中断超时节点（langchain-ai/langgraph PR #10205），
   或在必选分支速败后排队任务仍借信号量释放空窗启动、协程吞掉取消使超时误判成功、超时 Worker 未退出提前释放信号量击穿并发上限、
   清理钩子吞取消无限挂起或被二次取消打断（对齐 langchain-ai/langgraph PR #9630 与 agentscope-ai/agentscope PR #4593 / #4698）；
3. 多阶段串行/并行写入中途失败、校验回调返回字符串 "false" 误放行、多线程并发提交覆盖历史检查点、调用方保留引用污染已提交态，
   或按 ID 字典序回溯检查点丢失父态（对齐 langchain-ai/langgraph PR #8557）；
4. 评估优化/反思循环无上限空转，或最后一轮改写反而退化却盲目覆盖历史最佳草稿。

能力边界说明：
- asyncio 协程取消属协作式机制，无法强行抢占主动吞掉 CancelledError 或长时间同步阻塞事件循环的协程；本护栏基于高分辨率单调时钟 time.perf_counter() 控制截止线（抵御 Windows 15.625ms 粗粒度事件循环时钟提前唤醒），保证同步阻塞交回控制权后事后识别超时（无法保证准时中断）、不释放未退出 Worker 的并发槽位、立即停止派发排队任务、在有限宽限后返回并将 Worker/清理异常全部记入 cleanup_errors；需要硬抢占隔离时应使用独立子进程或沙箱容器。

直接运行内置自检：
    python snippets/orchestration_router_fanout_guard.py
"""

from __future__ import annotations

import asyncio
import inspect
import math
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

BranchStatus = Literal["ok", "timed_out", "failed", "cancelled"]
FanoutPolicy = Literal["partial_ok", "fail_fast"]

# 托管未能按期退出的残留协程任务引用并静默吸收其延迟异常，避免 GC 告警且绝不阻塞主调用返回
_ORPHAN_TASKS: set[asyncio.Task[Any]] = set()
_MISSING = object()


def _safe_error(exc: BaseException) -> str:
    """安全摘要异常类型与消息，防止大整数等异常在 str(exc) 格式化时二次抛错。"""
    try:
        msg = str(exc)
    except Exception:
        msg = "<unformattable error>"
    return f"{type(exc).__name__}: {msg[:500]}"


def _read_attr_safe(obj: Any, name: str) -> Any:
    """对已声明属性用 object.__getattribute__ 直读；仅字段确实缺失时返回 _MISSING，保持字典与对象一致。"""
    if inspect.getattr_static(obj, name, _MISSING) is not _MISSING:
        return object.__getattribute__(obj, name)
    return getattr(obj, name, _MISSING)


def _is_task_cancelling(task: asyncio.Task[Any] | None) -> bool:
    """跨 Python 3.10+ 同步检测当前任务是否存在待生效取消请求（3.11+ 用 cancelling()，3.10 兼容检查 _must_cancel）。"""
    if task is None:
        return False
    cancelling = getattr(task, "cancelling", None)
    if callable(cancelling):
        return bool(cancelling() > 0)
    return bool(getattr(task, "_must_cancel", False))


async def _wait_until(
    aws: set[asyncio.Task[Any]],
    target_deadline: float,
    *,
    return_when: str = asyncio.ALL_COMPLETED,
) -> tuple[set[asyncio.Task[Any]], set[asyncio.Task[Any]]]:
    """基于高分辨率单调时钟等待至真实截止线，防止 Windows Python 3.10/3.12 粗粒度 loop.time() 提前超时。"""
    pending_set: set[asyncio.Task[Any]] = set(aws)
    done_acc: set[asyncio.Task[Any]] = set()
    while pending_set:
        rem = target_deadline - time.perf_counter()
        if rem <= 0.0:
            break
        done_now, pending_set = await asyncio.wait(pending_set, timeout=rem, return_when=return_when)
        done_acc.update(done_now)
        if done_now and return_when == asyncio.FIRST_COMPLETED:
            break
        if not pending_set:
            break
        if not done_now:
            left = target_deadline - time.perf_counter()
            if left <= 0.0:
                break
            await asyncio.sleep(min(left, 0.005))
    return done_acc, pending_set


def _track_orphan_task(task: asyncio.Task[Any]) -> None:
    if task.done():
        try:
            if not task.cancelled():
                task.exception()
        except Exception:
            pass
        return
    _ORPHAN_TASKS.add(task)

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        _ORPHAN_TASKS.discard(done_task)
        try:
            if not done_task.cancelled():
                done_task.exception()
        except Exception:
            pass

    task.add_done_callback(_on_done)


class _SkippedBeforeStart(Exception):
    """内部哨兵：任务在真正调用业务函数前因停止标记或全局超时被拦截。"""

    def __init__(self, status: BranchStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _clone_pure_state(
    value: Any,
    *,
    _depth: int = 0,
    _seen: set[int] | None = None,
    _budget: list[int] | None = None,
) -> Any:
    """递归校验并深拷贝精确内置纯数据结构（JSON 兼容容器与有限标量），防循环引用、共享子结构 DAG 炸弹与可变子类污染。"""
    budget = [4096] if _budget is None else _budget
    budget[0] -= 1
    if budget[0] < 0:
        raise ValueError("事务状态节点总数超过 4096 上限，拒绝展开共享结构")
    if _depth > 64:
        raise ValueError("状态嵌套深度超过 64 层上限")
    vtype = type(value)
    if value is None or vtype in (bool, int, str):
        return value
    if vtype is float:
        if not math.isfinite(value):
            raise ValueError(f"事务状态禁止包含非有限浮点数: {value!r}")
        return value

    seen = set() if _seen is None else _seen
    obj_id = id(value)
    if obj_id in seen:
        raise ValueError("事务状态检测到循环引用")

    if vtype is dict:
        seen.add(obj_id)
        try:
            out: dict[str, Any] = {}
            for k, v in value.items():
                if type(k) is not str:
                    raise TypeError(f"事务状态字典键必须为精确 str，当前: {type(k).__name__}")
                out[k] = _clone_pure_state(v, _depth=_depth + 1, _seen=seen, _budget=budget)
            return out
        finally:
            seen.discard(obj_id)
    if vtype is list:
        seen.add(obj_id)
        try:
            return [_clone_pure_state(item, _depth=_depth + 1, _seen=seen, _budget=budget) for item in value]
        finally:
            seen.discard(obj_id)
    if vtype is tuple:
        seen.add(obj_id)
        try:
            return tuple(_clone_pure_state(item, _depth=_depth + 1, _seen=seen, _budget=budget) for item in value)
        finally:
            seen.discard(obj_id)

    raise TypeError(
        f"事务状态仅允许精确内置纯数据结构（dict/list/tuple/str/int/float/bool/None），拒绝不可隔离对象或子类: {vtype.__name__}"
    )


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


def _parse_unit_number(value: object) -> tuple[float | None, str | None]:
    """安全解析 [0.0, 1.0] 实数：先拦 bool 与超大整数（如 10**400）防 float() 抛 OverflowError。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "invalid_type"
    if isinstance(value, int):
        if value < 0 or value > 1:
            return None, "out_of_range"
        return float(value), None
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        return None, "out_of_range"
    return float(value), None


def _require_unit_float(value: object, label: str) -> float:
    parsed, err = _parse_unit_number(value)
    if err == "invalid_type":
        raise TypeError(f"{label} 必须为 [0.0, 1.0] 实数，当前值: {value!r}")
    if parsed is None:
        raise ValueError(f"{label} 必须在 [0.0, 1.0] 范围内，当前值: {value!r}")
    return parsed


@dataclass(frozen=True)
class RouteDecision:
    """条件路由白名单门禁裁决回执。"""

    route: str
    used_fallback: bool
    confidence: float | None
    reason: str


def select_safe_route(
    decision: Any,
    *,
    allowed_routes: Collection[str],
    fallback: str,
    min_confidence: float = 0.70,
) -> RouteDecision:
    """确定性白名单 + 置信度路由选择器（对齐 crewAIInc/crewAI PR #9437）。

    - 拒绝将单个字符串/字节串误传为 allowed_routes（避免子串匹配越界）；
    - 对已识别异常、缺少有效路由/置信度字段的对象、属性读取抛错、bool/NaN/Inf/超大整数/越界置信度及未注册标签一律安全回退 fallback；
    - 若上游存在带有效 route/confidence 字段的自定义失败包装对象，须在适配层先显式识别转换。
    """
    if isinstance(allowed_routes, (str, bytes, bytearray)) or not isinstance(allowed_routes, Collection):
        raise TypeError("allowed_routes 必须为路由标签集合，禁止传单个字符串")
    route_set: set[str] = set()
    for item in allowed_routes:
        if not isinstance(item, str) or not item or item != item.strip():
            raise ValueError(f"allowed_routes 包含非法路由名: {item!r}")
        route_set.add(item)
    if not route_set:
        raise ValueError("allowed_routes 不能为空")
    if not isinstance(fallback, str) or fallback not in route_set:
        raise ValueError(f"fallback {fallback!r} 必须属于 allowed_routes {sorted(route_set)!r}")
    threshold = _require_unit_float(min_confidence, "min_confidence")

    if decision is None:
        return RouteDecision(fallback, True, None, "missing_decision")
    if isinstance(decision, BaseException):
        return RouteDecision(fallback, True, None, "decision_exception")

    try:
        if isinstance(decision, Mapping):
            raw_route = decision["route"] if "route" in decision else decision.get("choice", _MISSING)
            raw_conf = decision.get("confidence", _MISSING)
        else:
            # 统一缺失哨兵：仅当 route 字段确实不存在时才兼容读取 choice，且直读已声明属性防 __getattr__ 吞错
            raw_route = _read_attr_safe(decision, "route")
            if raw_route is _MISSING:
                raw_route = _read_attr_safe(decision, "choice")
            raw_conf = _read_attr_safe(decision, "confidence")
    except Exception:
        return RouteDecision(fallback, True, None, "decision_read_error")

    # 精确内置 str 校验：拒绝不可哈希的 str 子类（如 __hash__ = None）触发 TypeError
    if type(raw_route) is not str or raw_route not in route_set:
        return RouteDecision(fallback, True, None, "invalid_route_label")

    conf, conf_err = _parse_unit_number(raw_conf)
    if conf_err == "invalid_type":
        return RouteDecision(fallback, True, None, "invalid_confidence_type")
    if conf is None:
        return RouteDecision(fallback, True, None, "confidence_out_of_range")
    if conf < threshold:
        return RouteDecision(fallback, True, conf, "below_min_confidence")
    return RouteDecision(raw_route, False, conf, "matched")


@dataclass(frozen=True)
class FanoutBranch:
    """并行分治单条子分支定义。"""

    branch_id: str
    worker: Callable[[], Awaitable[Any]]
    required: bool = True
    on_cancel: Callable[[], Awaitable[None] | None] | None = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.branch_id, "branch_id")
        if not callable(self.worker):
            raise TypeError(f"分支 {self.branch_id!r} 的 worker 必须可调用")
        if not isinstance(self.required, bool):
            raise TypeError(f"分支 {self.branch_id!r} 的 required 必须为 bool")


@dataclass(frozen=True)
class BranchOutcome:
    """单条并行分支终态：明确区分 timed_out（含编排器超时与下游主动超时）、failed 与 cancelled（对齐 agentscope #4593）。"""

    branch_id: str
    status: BranchStatus
    required: bool
    value: Any = None
    error: str | None = None


@dataclass(frozen=True)
class FanoutReport:
    """并行分治汇总报告（包含显式清理超时/失败与失控残留记录，不静默宣称已释放）。"""

    succeeded: bool
    policy: FanoutPolicy
    total_timed_out: bool
    outcomes: dict[str, BranchOutcome]
    missing_required: tuple[str, ...]
    degraded_optional: tuple[str, ...]
    cleanup_errors: dict[str, str] = field(default_factory=dict)


async def run_bounded_fanout(
    branches: Sequence[FanoutBranch],
    *,
    max_concurrency: int = 4,
    branch_timeout: float = 10.0,
    total_timeout: float = 20.0,
    cleanup_timeout: float = 2.0,
    policy: FanoutPolicy = "partial_ok",
) -> FanoutReport:
    """有界异步并发分治：实际 Worker 绑定槽位 + 封锁排队 + 防吞取消超时 + 有限宽限独立清理。

    - 信号量槽位严格绑定到真实 worker_task 完成回调，未退出的超时 Worker 绝不提前释放并发槽位；
    - 一旦出现不响应取消的失控 Worker，立即置位 stop_event 停止继续派发排队任务、托管残留并标本轮未完全收敛；
    - worker 工厂调用与任意 Awaitable 统一包在内部协程内执行，同步工厂报错同样触发 fail_fast；
    - 清理任务独立运行且取消后仅做有限宽限等待，即使清理钩子吞掉 CancelledError 也绝不无限挂起。
    """
    if not isinstance(branches, Sequence) or isinstance(branches, (str, bytes, bytearray)):
        raise ValueError("branches 必须为非空 FanoutBranch 序列")
    # 入口立即冻结分支集合快照，防止调用方在 await 期间清空或篡改外部 list 导致假成功或 KeyError
    branch_list: tuple[FanoutBranch, ...] = tuple(branches)
    if not branch_list:
        raise ValueError("branches 必须为非空 FanoutBranch 序列")
    if policy not in ("partial_ok", "fail_fast"):
        raise ValueError(f"不支持的并发策略: {policy!r}")
    limit = _require_positive_int(max_concurrency, "max_concurrency")
    per_timeout = _require_positive_float(branch_timeout, "branch_timeout")
    overall_timeout = _require_positive_float(total_timeout, "total_timeout")
    clean_limit = _require_positive_float(cleanup_timeout, "cleanup_timeout")

    seen_ids: set[str] = set()
    for b in branch_list:
        if not isinstance(b, FanoutBranch):
            raise TypeError("branches 元素必须为 FanoutBranch")
        if b.branch_id in seen_ids:
            raise ValueError(f"存在重复 branch_id: {b.branch_id!r}")
        seen_ids.add(b.branch_id)

    semaphore = asyncio.Semaphore(limit)
    stop_event = asyncio.Event()
    outcomes: dict[str, BranchOutcome] = {}
    cleanup_errors: dict[str, str] = {}
    cleanup_tasks: dict[str, asyncio.Task[None]] = {}
    leaked_workers: set[str] = set()
    tasks: dict[asyncio.Task[BranchOutcome], FanoutBranch] = {}
    deadline = time.perf_counter() + overall_timeout

    def _record_cleanup_error(bid: str, detail: str) -> None:
        """同分支保留多来源异常诊断（如 Worker 退场异常与清理钩子异常并存），禁止后写覆盖先写。"""
        existing = cleanup_errors.get(bid)
        if existing is None:
            cleanup_errors[bid] = detail
        elif detail not in existing.split("; "):
            cleanup_errors[bid] = f"{existing}; {detail}"

    def _schedule_cleanup(branch: FanoutBranch) -> asyncio.Task[None] | None:
        if branch.on_cancel is None or branch.branch_id in cleanup_tasks:
            return cleanup_tasks.get(branch.branch_id)

        async def _run_clean() -> None:
            """每条清理钩子从启动起独立受 cleanup_timeout 限时，识别自行取消与同步阻塞超限，超时取消后仅做极短有限等待防挂起。"""
            clean_deadline = time.perf_counter() + clean_limit
            clean_finished_at = [0.0]

            async def _invoke_clean() -> None:
                assert branch.on_cancel is not None
                try:
                    res = branch.on_cancel()
                    if res is not None:
                        await res
                finally:
                    clean_finished_at[0] = time.perf_counter()

            inner = asyncio.create_task(_invoke_clean(), name=f"fanout-clean-inner:{branch.branch_id}")
            try:
                done_i, _ = await _wait_until({inner}, clean_deadline)
                if inner not in done_i:
                    _record_cleanup_error(branch.branch_id, f"cleanup_timeout:{clean_limit}s")
                    inner.cancel()
                    fin_i, unresp_i = await _wait_until({inner}, time.perf_counter() + min(clean_limit, 0.05))
                    for t in fin_i:
                        _track_orphan_task(t)
                    if unresp_i:
                        _record_cleanup_error(branch.branch_id, f"cleanup_unresponsive:{clean_limit}s")
                        _track_orphan_task(inner)
                    return
                completed_at = clean_finished_at[0] or time.perf_counter()
                if inner.cancelled():
                    if completed_at > clean_deadline:
                        _record_cleanup_error(branch.branch_id, f"cleanup_timeout:{clean_limit}s(cancelled)")
                    else:
                        _record_cleanup_error(branch.branch_id, "cleanup_cancelled")
                    return
                exc = inner.exception()
                if completed_at > clean_deadline:
                    suffix = f"(after_{type(exc).__name__})" if exc is not None else ""
                    _record_cleanup_error(branch.branch_id, f"cleanup_timeout:{clean_limit}s{suffix}")
                elif exc is not None:
                    _record_cleanup_error(branch.branch_id, f"cleanup_error:{_safe_error(exc)}")
            except asyncio.CancelledError:
                inner.cancel()
                _track_orphan_task(inner)
                _record_cleanup_error(branch.branch_id, "cleanup_cancelled")
                raise

        ctask = asyncio.create_task(_run_clean(), name=f"fanout-clean:{branch.branch_id}")
        cleanup_tasks[branch.branch_id] = ctask
        return ctask

    def _abort_before_start_reason() -> tuple[BranchStatus, str] | None:
        if time.perf_counter() >= deadline:
            stop_event.set()
            return "timed_out", f"total_timeout:{overall_timeout}s"
        if stop_event.is_set():
            return "cancelled", "cancelled_before_start"
        return None

    async def _run_one(branch: FanoutBranch) -> BranchOutcome:
        abort = _abort_before_start_reason()
        if abort is not None:
            return BranchOutcome(branch.branch_id, abort[0], branch.required, error=abort[1])

        await semaphore.acquire()
        abort = _abort_before_start_reason()
        if abort is not None:
            semaphore.release()
            return BranchOutcome(branch.branch_id, abort[0], branch.required, error=abort[1])

        # 统一包裹工厂调用与任意 Awaitable；调用业务函数前复检停止标记与全局/单路截止线，异常时先于放锁置位 stop_event
        worker_finished_at = [0.0]
        branch_deadline = min(time.perf_counter() + per_timeout, deadline)

        async def _invoke_worker() -> Any:
            try:
                now_start = time.perf_counter()
                if now_start >= deadline:
                    stop_event.set()
                    raise _SkippedBeforeStart("timed_out", f"total_timeout:{overall_timeout}s")
                if stop_event.is_set():
                    raise _SkippedBeforeStart("cancelled", "cancelled_before_start")
                if now_start >= branch_deadline:
                    raise _SkippedBeforeStart("timed_out", f"branch_timeout:{per_timeout}s")
                res = await branch.worker()
                # 跨 Python 3.10+ 同步检测 worker 调 current_task().cancel() 后未 await 直接 return 的待取消状态
                if _is_task_cancelling(asyncio.current_task()):
                    if policy == "fail_fast" and branch.required:
                        stop_event.set()
                    raise asyncio.CancelledError()
                return res
            except _SkippedBeforeStart:
                raise
            except BaseException:
                if policy == "fail_fast" and branch.required:
                    stop_event.set()
                raise
            finally:
                worker_finished_at[0] = time.perf_counter()

        worker_task = asyncio.create_task(_invoke_worker(), name=f"fanout-worker:{branch.branch_id}")
        # 并发槽位与真实 worker 生命周期绑定：worker 真正退出前绝不释放信号量
        worker_task.add_done_callback(lambda _t: semaphore.release())
        cancel_sent = False
        cancel_deadline = 0.0

        async def _cancel_and_wait_worker() -> None:
            """幂等取消 Worker 并共享单次宽限截止线，避免 fail_fast 收尾重复 cancel() 打断异步清理，并记录退场异常。"""
            nonlocal cancel_sent, cancel_deadline
            was_done_before_cancel = worker_task.done() and not cancel_sent
            if not cancel_sent and not was_done_before_cancel:
                worker_task.cancel()
                cancel_sent = True
                cancel_deadline = time.perf_counter() + clean_limit
            _schedule_cleanup(branch)
            if was_done_before_cancel:
                try:
                    w_exc = None if worker_task.cancelled() else worker_task.exception()
                except Exception:
                    w_exc = None
                if not isinstance(w_exc, _SkippedBeforeStart) and branch.branch_id not in outcomes:
                    completed_at = worker_finished_at[0] or time.perf_counter()
                    if completed_at > deadline or completed_at > branch_deadline:
                        base_tag = f"total_timeout:{overall_timeout}s" if completed_at > deadline else f"branch_timeout:{per_timeout}s"
                        if worker_task.cancelled():
                            err_tag = f"{base_tag}(cancelled)"
                        elif w_exc is not None:
                            err_tag = f"{base_tag}(after_{type(w_exc).__name__})"
                        else:
                            err_tag = base_tag
                        outcomes.setdefault(branch.branch_id, BranchOutcome(branch.branch_id, "timed_out", branch.required, error=err_tag))
                return
            w_done, _ = await _wait_until({worker_task}, cancel_deadline)
            if worker_task not in w_done:
                # Worker 失控拒绝退出：保守封锁后续排队任务并唤醒调度器，防止并发槽位被耗尽或突破语义
                leaked_workers.add(branch.branch_id)
                stop_event.set()
                _record_cleanup_error(branch.branch_id, f"worker_cancel_timeout:{clean_limit}s")
                _track_orphan_task(worker_task)
            else:
                try:
                    if not worker_task.cancelled():
                        w_exc = worker_task.exception()
                        if w_exc is not None:
                            _record_cleanup_error(branch.branch_id, f"worker_exit_error:{_safe_error(w_exc)}")
                except Exception:
                    pass

        try:
            done, _ = await _wait_until({worker_task}, branch_deadline)
            # 既判 wait 超时，也复核事件循环被同步阻塞后的真实完成时刻是否越过单路或全局截止线
            if not worker_task.done():
                # 先固化真实超时终态，再置位 stop_event，防止收尾取消时把超时触发者覆写成 cancelled_by_fail_fast
                timeout_err = f"total_timeout:{overall_timeout}s" if time.perf_counter() >= deadline else f"branch_timeout:{per_timeout}s"
                timeout_outcome = BranchOutcome(branch.branch_id, "timed_out", branch.required, error=timeout_err)
                outcomes.setdefault(branch.branch_id, timeout_outcome)
                if policy == "fail_fast" and branch.required:
                    stop_event.set()
                await _cancel_and_wait_worker()
                return timeout_outcome

            exc = None if worker_task.cancelled() else worker_task.exception()
            if isinstance(exc, _SkippedBeforeStart):
                return BranchOutcome(branch.branch_id, exc.status, branch.required, error=exc.reason)

            # 在分类成功、异常或取消前统一复核真实完成时刻，防止同步阻塞越过全局/单路截止线后抛错吞掉超时事实
            completed_at = worker_finished_at[0] or time.perf_counter()
            if completed_at > deadline or completed_at > branch_deadline:
                base_tag = f"total_timeout:{overall_timeout}s" if completed_at > deadline else f"branch_timeout:{per_timeout}s"
                if worker_task.cancelled():
                    err_tag = f"{base_tag}(cancelled)"
                elif exc is not None:
                    err_tag = f"{base_tag}(after_{type(exc).__name__})"
                else:
                    err_tag = base_tag
                late_outcome = BranchOutcome(branch.branch_id, "timed_out", branch.required, error=err_tag)
                outcomes.setdefault(branch.branch_id, late_outcome)
                if completed_at > deadline or (policy == "fail_fast" and branch.required):
                    stop_event.set()
                _schedule_cleanup(branch)
                return late_outcome

            if worker_task.cancelled():
                cancel_outcome = BranchOutcome(branch.branch_id, "cancelled", branch.required, error="worker_cancelled")
                outcomes.setdefault(branch.branch_id, cancel_outcome)
                if policy == "fail_fast" and branch.required:
                    stop_event.set()
                _schedule_cleanup(branch)
                return cancel_outcome

            if exc is not None:
                if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                    down_outcome = BranchOutcome(
                        branch.branch_id,
                        "timed_out",
                        branch.required,
                        error=f"downstream_timeout:{_safe_error(exc)}",
                    )
                    outcomes.setdefault(branch.branch_id, down_outcome)
                    if policy == "fail_fast" and branch.required:
                        stop_event.set()
                    _schedule_cleanup(branch)
                    return down_outcome
                fail_outcome = BranchOutcome(branch.branch_id, "failed", branch.required, error=_safe_error(exc))
                outcomes.setdefault(branch.branch_id, fail_outcome)
                if policy == "fail_fast" and branch.required:
                    stop_event.set()
                return fail_outcome

            return BranchOutcome(branch.branch_id, "ok", branch.required, value=worker_task.result())
        except asyncio.CancelledError:
            await _cancel_and_wait_worker()
            raise

    for branch in branch_list:
        task = asyncio.create_task(_run_one(branch), name=f"fanout:{branch.branch_id}")
        tasks[task] = branch

    pending: set[asyncio.Task[BranchOutcome]] = set(tasks)
    stop_waiter: asyncio.Task[bool] = asyncio.create_task(stop_event.wait(), name="fanout-stop-waiter")
    total_timed_out = False
    fail_fast_triggered = False

    async def _run_teardown() -> None:
        """独立收尾任务：即使外层被二次取消，仍持有强引用并按有限宽限完成分支与清理取消。"""
        stop_event.set()
        if not stop_waiter.done():
            stop_waiter.cancel()
        clean_deadline = time.perf_counter() + clean_limit
        # 先收割已完成的 pending 任务结果（防止全局超时触发同时恰好完成的分支丢失迟到异常诊断），仅取消未完成任务
        to_cancel: set[asyncio.Task[BranchOutcome]] = set()
        for task in pending:
            branch = tasks[task]
            if task.done():
                if branch.branch_id not in outcomes and not task.cancelled() and task.exception() is None:
                    outcomes[branch.branch_id] = task.result()
            else:
                task.cancel()
                to_cancel.add(task)
        if to_cancel:
            done_cancel, still_stuck = await _wait_until(to_cancel, clean_deadline)
            for stuck in still_stuck:
                bid = tasks[stuck].branch_id
                leaked_workers.add(bid)
                _record_cleanup_error(bid, f"branch_cancel_timeout:{clean_limit}s")
                _track_orphan_task(stuck)
            for finished in done_cancel:
                branch = tasks[finished]
                if branch.branch_id not in outcomes:
                    if not finished.cancelled() and finished.exception() is None:
                        outcomes[branch.branch_id] = finished.result()
        for task in pending:
            branch = tasks[task]
            if branch.branch_id not in outcomes:
                status: BranchStatus = "timed_out" if total_timed_out else "cancelled"
                err = f"total_timeout:{overall_timeout}s" if total_timed_out else "cancelled_by_fail_fast"
                outcomes[branch.branch_id] = BranchOutcome(branch.branch_id, status, branch.required, error=err)

        active_cleanups = [ct for ct in cleanup_tasks.values() if not ct.done()]
        if active_cleanups:
            # 每条清理任务内部已按 clean_limit + 极短宽限自限超时，此处给予充足收敛窗以免被 pending 退场挤占
            wait_clean = clean_limit + min(clean_limit, 0.05) + 0.05
            _done_c, hung_c = await _wait_until(set(active_cleanups), time.perf_counter() + wait_clean)
            if hung_c:
                for bid, ct in cleanup_tasks.items():
                    if ct in hung_c:
                        _record_cleanup_error(bid, f"cleanup_timeout:{clean_limit}s")
                        ct.cancel()
                fin_h, unresponsive = await _wait_until(hung_c, time.perf_counter() + min(clean_limit, 0.05))
                for ct in fin_h:
                    _track_orphan_task(ct)
                for ct in unresponsive:
                    for bid, orig in cleanup_tasks.items():
                        if orig is ct:
                            _record_cleanup_error(bid, f"cleanup_unresponsive:{clean_limit}s")
                    _track_orphan_task(ct)

        # 回收所有已完成清理任务的意外异常，防止静默丢失或产生 Task exception was never retrieved
        for bid, ct in cleanup_tasks.items():
            if ct.done() and not ct.cancelled():
                cexc = ct.exception()
                if cexc is not None:
                    _record_cleanup_error(bid, f"cleanup_error:{_safe_error(cexc)}")

    try:
        while pending:
            if time.perf_counter() >= deadline:
                total_timed_out = True
                stop_event.set()
                break
            wait_set: set[asyncio.Task[Any]] = set(pending)
            if not stop_waiter.done():
                wait_set.add(stop_waiter)
            done, _ = await _wait_until(wait_set, deadline, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                total_timed_out = True
                stop_event.set()
                break
            for finished in done:
                if finished is stop_waiter:
                    continue
                pending.discard(finished)
                branch = tasks[finished]
                if finished.cancelled():
                    outcome = BranchOutcome(branch.branch_id, "cancelled", branch.required, error="cancelled")
                else:
                    outcome = finished.result()
                outcomes[branch.branch_id] = outcome
                if policy == "fail_fast" and branch.required and outcome.status != "ok":
                    fail_fast_triggered = True
                    stop_event.set()
            if any(o.status == "timed_out" and (o.error or "").startswith("total_timeout:") for o in outcomes.values()):
                total_timed_out = True
            # 无论来自 fail_fast 必选分支超时/失败，还是失控 Worker 置位 stop_event，立刻跳出取消在途与排队任务
            if fail_fast_triggered or stop_event.is_set():
                if pending and time.perf_counter() >= deadline:
                    total_timed_out = True
                break
    finally:
        # 创建独立收尾任务前立即同步置位 stop_event，彻底封死外层取消后已入队 Worker 抢先启动的窗口
        stop_event.set()
        teardown_task = asyncio.create_task(_run_teardown(), name="fanout-teardown")
        _track_orphan_task(teardown_task)
        await asyncio.shield(teardown_task)
        if not stop_waiter.done():
            stop_waiter.cancel()
        _track_orphan_task(stop_waiter)

    missing_required = tuple(
        b.branch_id for b in branch_list if b.required and outcomes[b.branch_id].status != "ok"
    )
    degraded_optional = tuple(
        b.branch_id for b in branch_list if (not b.required) and outcomes[b.branch_id].status != "ok"
    )
    # 存在未退出失控 Worker 时保守判定本轮未完全收敛（succeeded=False）
    succeeded = (not total_timed_out) and (not missing_required) and (not leaked_workers)
    return FanoutReport(
        succeeded=succeeded,
        policy=policy,
        total_timed_out=total_timed_out,
        outcomes=outcomes,
        missing_required=missing_required,
        degraded_optional=degraded_optional,
        cleanup_errors=cleanup_errors,
    )


@dataclass(frozen=True)
class StateCheckpoint:
    """显式维护 parent_checkpoint_id 的阶段检查点（对齐 langgraph #8557）。"""

    checkpoint_id: str
    parent_checkpoint_id: str | None
    stage_name: str
    state: dict[str, Any]


@dataclass(frozen=True)
class StageCommitResult:
    """单阶段事务提交回执：失败、校验不通过或并发版本冲突均自动回滚，已提交态零污染。"""

    committed: bool
    checkpoint_id: str
    rolled_back: bool
    error: str | None = None


class TransactionalStateStore:
    """线程安全的阶段暂存与原子回滚存储：乐观锁防并发覆写、深拷贝防引用泄漏、严格布尔校验、按 parent 指针防环回溯。"""

    def __init__(self, initial_state: Mapping[str, Any], *, initial_id: str = "ckpt-init") -> None:
        if not isinstance(initial_state, Mapping):
            raise TypeError("initial_state 必须为 Mapping")
        root_id = _require_non_empty_str(initial_id, "initial_id")
        self._lock = threading.Lock()
        root = StateCheckpoint(root_id, None, "init", _clone_pure_state(dict(initial_state)))
        self._checkpoints: dict[str, StateCheckpoint] = {root_id: root}
        self._head_id: str = root_id

    @property
    def head_id(self) -> str:
        with self._lock:
            return self._head_id

    def current_state(self) -> dict[str, Any]:
        """返回当前已提交状态的纯数据深拷贝，防止调用方就地篡改已提交检查点。"""
        with self._lock:
            return _clone_pure_state(self._checkpoints[self._head_id].state)

    def run_stage(
        self,
        stage_name: str,
        mutator: Callable[[dict[str, Any]], Mapping[str, Any] | None],
        *,
        validator: Callable[[Mapping[str, Any]], tuple[bool, str | None]] | None = None,
        checkpoint_id: str | None = None,
    ) -> StageCommitResult:
        """锁外在纯数据深拷贝暂存态执行 mutator/validator，锁内 CAS 比对 head_id 与 ID 唯一性再提交。"""
        clean_stage = _require_non_empty_str(stage_name, "stage_name")
        new_id = _require_non_empty_str(checkpoint_id, "checkpoint_id") if checkpoint_id is not None else f"ckpt-{uuid.uuid4().hex[:8]}"

        with self._lock:
            if new_id in self._checkpoints:
                raise ValueError(f"checkpoint_id 已存在（禁止覆盖历史节点破坏父链）: {new_id!r}")
            base_head_id = self._head_id
            staging = _clone_pure_state(self._checkpoints[base_head_id].state)

        try:
            returned = mutator(staging)
            if returned is not None and not isinstance(returned, Mapping):
                raise TypeError(f"阶段 {clean_stage!r} 必须返回 Mapping 或 None，当前类型: {type(returned).__name__}")
            candidate = _clone_pure_state(dict(returned)) if returned is not None else _clone_pure_state(staging)
        except Exception as exc:
            return StageCommitResult(False, self.head_id, True, _safe_error(exc))

        if validator is not None:
            try:
                val_res = validator(_clone_pure_state(candidate))
                if not isinstance(val_res, tuple) or len(val_res) != 2:
                    return StageCommitResult(False, self.head_id, True, "validation_failed:invalid_return_tuple")
                ok, reason = val_res
            except Exception as exc:
                return StageCommitResult(False, self.head_id, True, f"validation_error:{_safe_error(exc)}")
            # 仅严格布尔 True 放行，拒绝字符串 "false" 等 truthy 脏值，且强校验拒绝原因防不可格式化对象抛错
            if ok is not True:
                if not isinstance(ok, bool):
                    return StageCommitResult(False, self.head_id, True, f"validation_failed:invalid_bool_{type(ok).__name__}")
                if reason is not None and type(reason) is not str:
                    return StageCommitResult(False, self.head_id, True, "validation_failed:invalid_reason_type")
                return StageCommitResult(False, self.head_id, True, f"validation_failed:{(reason[:200] if reason else 'rejected')}")

        frozen_state = _clone_pure_state(candidate)
        with self._lock:
            if new_id in self._checkpoints:
                return StageCommitResult(False, self._head_id, True, f"checkpoint_id_conflict:{new_id}")
            if self._head_id != base_head_id:
                return StageCommitResult(
                    False,
                    self._head_id,
                    True,
                    f"head_conflict:expected={base_head_id},actual={self._head_id}",
                )
            ckpt = StateCheckpoint(new_id, base_head_id, clean_stage, frozen_state)
            self._checkpoints[new_id] = ckpt
            self._head_id = new_id
            return StageCommitResult(True, new_id, False, None)

    def walk_ancestors(self, checkpoint_id: str | None = None) -> tuple[StateCheckpoint, ...]:
        """严格按 parent_checkpoint_id 防环回溯祖先链，返回独立深拷贝快照防外部污染（对齐 langgraph #8557）。"""
        with self._lock:
            target_id = self._head_id if checkpoint_id is None else _require_non_empty_str(checkpoint_id, "checkpoint_id")
            if target_id not in self._checkpoints:
                raise KeyError(f"未找到检查点: {target_id!r}")
            chain: list[StateCheckpoint] = []
            visited: set[str] = set()
            curr_id: str | None = target_id
            while curr_id is not None:
                if curr_id in visited:
                    break
                ckpt = self._checkpoints.get(curr_id)
                if ckpt is None:
                    break
                visited.add(curr_id)
                chain.append(
                    StateCheckpoint(
                        ckpt.checkpoint_id,
                        ckpt.parent_checkpoint_id,
                        ckpt.stage_name,
                        _clone_pure_state(ckpt.state),
                    )
                )
                curr_id = ckpt.parent_checkpoint_id
            return tuple(chain)


@dataclass(frozen=True)
class OptimizationResult:
    """评估优化有界循环交付结果：始终交付历史最高分版本，防止尾轮改写退化。"""

    best_draft: str
    best_score: float
    best_round: int
    rounds_run: int
    stop_reason: Literal["passed", "stagnated", "max_rounds"]
    history: tuple[tuple[int, float, str], ...]


def run_evaluator_optimizer(
    task_prompt: str,
    *,
    generator: Callable[[str, str | None, int], str],
    evaluator: Callable[[str], tuple[float, str]],
    max_rounds: int = 3,
    pass_score: float = 0.85,
    min_improvement: float = 0.02,
) -> OptimizationResult:
    """有界反思 / 评估优化护栏：独立规则或评测打分、增益停滞早停、全程保最佳。"""
    clean_prompt = _require_non_empty_str(task_prompt, "task_prompt")
    rounds_limit = _require_positive_int(max_rounds, "max_rounds")
    target = _require_unit_float(pass_score, "pass_score")
    min_delta = _require_unit_float(min_improvement, "min_improvement")

    best_draft = ""
    best_score = -1.0
    best_round = 0
    feedback: str | None = None
    history: list[tuple[int, float, str]] = []

    for round_idx in range(1, rounds_limit + 1):
        draft = generator(clean_prompt, feedback, round_idx)
        if not isinstance(draft, str) or not draft.strip():
            raise ValueError(f"第 {round_idx} 轮生成器返回空草稿")
        raw_score, fb = evaluator(draft)
        score = _require_unit_float(raw_score, "evaluator score")
        history.append((round_idx, score, fb))

        prev_best = best_score
        if score > best_score:
            best_score = score
            best_draft = draft
            best_round = round_idx

        if score >= target:
            return OptimizationResult(best_draft, best_score, best_round, round_idx, "passed", tuple(history))
        gain = score - prev_best
        if round_idx >= 2 and gain < min_delta and not math.isclose(gain, min_delta, rel_tol=1e-9, abs_tol=1e-12):
            return OptimizationResult(best_draft, best_score, best_round, round_idx, "stagnated", tuple(history))
        feedback = fb

    return OptimizationResult(best_draft, best_score, best_round, rounds_limit, "max_rounds", tuple(history))


def _self_check() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # 1. 条件路由白名单与脏置信度回退（含 10**400 超大整数防 OverflowError）
    routes = ("order_query", "troubleshoot", "clarify")
    r_ok = select_safe_route({"route": "order_query", "confidence": 0.92}, allowed_routes=routes, fallback="clarify")
    r_big = select_safe_route({"route": "order_query", "confidence": 10**400}, allowed_routes=routes, fallback="clarify")
    r_bool = select_safe_route({"route": "order_query", "confidence": True}, allowed_routes=routes, fallback="clarify")
    assert not r_ok.used_fallback and r_ok.route == "order_query"
    assert r_big.route == "clarify" and r_big.reason == "confidence_out_of_range"
    assert r_bool.route == "clarify" and r_bool.reason == "invalid_confidence_type"

    # 2. 有界并发分治：单槽 fail_fast 速败（含同步工厂报错）封锁排队任务 + 失控清理有限返回
    async def _demo_fanout() -> FanoutReport:
        queued_ran = False

        def sync_bad_factory() -> Awaitable[str]:
            raise RuntimeError("sync_init_failed")

        async def queued_branch() -> str:
            nonlocal queued_ran
            queued_ran = True
            return "should_not_run"

        rep = await run_bounded_fanout(
            [
                FanoutBranch("first_fail", sync_bad_factory, required=True),
                FanoutBranch("queued_second", queued_branch, required=False),
            ],
            max_concurrency=1,
            branch_timeout=1.0,
            total_timeout=2.0,
            policy="fail_fast",
        )
        assert not rep.succeeded and not queued_ran
        assert rep.outcomes["first_fail"].status == "failed"
        assert rep.outcomes["queued_second"].status == "cancelled"
        return rep

    fanout_rep = asyncio.run(_demo_fanout())

    # 3. 阶段失败原子回滚 + 拒字符串 "false" 校验放行 + 深拷贝隔离 + 非单调 ID parent 指针回溯
    store = TransactionalStateStore({"items": ["a"]}, initial_id="ckpt-z-root")
    c_str_false = store.run_stage("bad_val", lambda s: s["items"].append("x") or s, validator=lambda _s: ("false", "reject"))  # type: ignore[arg-type]
    assert not c_str_false.committed and c_str_false.rolled_back
    c1 = store.run_stage("enrich", lambda s: s["items"].append("b") or s, checkpoint_id="ckpt-a-child")
    assert c1.committed and store.current_state()["items"] == ["a", "b"]
    assert [c.checkpoint_id for c in store.walk_ancestors()] == ["ckpt-a-child", "ckpt-z-root"]

    # 4. 评估优化尾轮退化时自动保最佳
    opt = run_evaluator_optimizer(
        "写 SQL 审批说明",
        generator=lambda _p, _fb, r: {1: "v1-清晰完整", 2: "v2-改坏了"}[r],
        evaluator=lambda d: (0.80, "补充回滚说明") if d.startswith("v1") else (0.65, "格式退化"),
        max_rounds=3,
        pass_score=0.90,
        min_improvement=0.05,
    )
    assert opt.best_draft == "v1-清晰完整" and opt.best_round == 1 and opt.stop_reason == "stagnated"

    print(
        f"自检通过：安全路由={r_ok.route}/{r_big.reason} | 同步工厂快停={fanout_rep.outcomes['queued_second'].status} | "
        f"阶段校验={store.current_state()['items']} | 评估保最佳=第{opt.best_round}轮({opt.best_score})"
    )


if __name__ == "__main__":
    _self_check()
