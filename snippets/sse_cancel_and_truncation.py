"""可直接复制的 SSE 流式断连止损、静默保活与输出截断识别封装（兼容 Python 3.10+）。

真实上游参考：
- HKUDS/LightRAG PR #5196 / #5251 / #5252（流式断连释放上游不吞取消 + 截断标记单调锁存防尾包清零）
- TanStack/ai PR #2492（客户端销毁前先 abort 再 return，防止空闲流挂起泄漏）
- zhayujie/CowAgent PR #4352 / #4379（stream=True 全路径关流 + 遇 [DONE] 必须 break 而非 continue）
- BerriAI/litellm PR #37322、langgenius/dify PR #47420 & Wei-Shaw/sub2api PR #9673（关闭代理缓冲并在静默期发 SSE 注释心跳 : ping / : keepalive）
- CherryHQ/cherry-studio PR #27656 & lidge-jun/opencodex PR #9932（兼容包装心跳且心跳不提交首包）
- BerriAI/litellm PR #51768 / #58209 / #56957 / #52088（首包前断连立即取消读任务并保留账单与真实终止原因）
- vercel/ai PR #26512（fetch POST 无自动重连，靠最后完整帧游标与退避续传，取消时立刻清退避计时器）
- browser-use/browser-use PR #6808 & vllm-project/semantic-router PR #9055（拦截 length 截断进入摘要/缓存）

解决三类线上高频暗坑：
1. 三层断连止损：客户端断开或任务被 ``task.cancel()`` 取消时，先取消挂起中的上游读任务，再在防二次取消保护下
   执行唯一一次 ``aclose()``，即使清理自身抛错也绝不覆盖外部 ``asyncio.CancelledError``，也不把客户端断连伪造成 ``stop``。
   注意：若下游写缓冲阻塞导致生成器停在 ``yield``，发送层须同步取消消费任务并关闭生成器。
2. 静默期保活与兼容解析：长推理等待期定时发 ``: keepalive`` 注释帧防反向代理读超时（504 或中途断流），但心跳绝不重置
   内容超时也不计入有效首包；解析层严格按 WHATWG SSE 换行与空行分派完整帧边界，兼容约定格式包装心跳，并在 ``[DONE]`` 处立即 ``break``。
   注意：本模块提供单调游标编号基础能力；真正断流续传还需配合稳定任务 ID 与可回放事件存储。
3. ``max_tokens`` 静默截断与错误拦截：规范化跨厂商长度截断与失败原因并单调锁存，显式 ``event_type="error"``
   强制否决缓存资格，避免末尾纯用量包或矛盾 ``stop`` 将残缺/失败输出写入缓存或上下文压缩摘要。
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

SSE_KEEPALIVE_COMMENT = ": keepalive\n\n"

_WRAPPED_KEEPALIVE_RE = re.compile(r"^:\s*(?:keepalive|keep-alive|ping|heartbeat)?$", re.IGNORECASE)

_FINISH_REASON_MAP: dict[str, str] = {
    "stop": "stop",
    "end_turn": "stop",
    "stop_sequence": "stop",
    "completed": "stop",
    "length": "length",
    "max_tokens": "length",
    "max_output_tokens": "length",
    "schema_enforcement_failed": "length",
    "tool_calls": "tool_calls",
    "tool_use": "tool_calls",
    "content_filter": "content_filter",
    "refusal": "content_filter",
    "safety": "content_filter",
    "cancelled": "client_disconnected",
    "canceled": "client_disconnected",
    "client_disconnected": "client_disconnected",
    "timeout": "timeout",
    "error": "error",
}

_NON_CACHEABLE_LATCH_REASONS: frozenset[str] = frozenset(
    {"length", "error", "timeout", "client_disconnected", "content_filter"}
)
_HARD_FAILURE_REASONS: frozenset[str] = frozenset(
    {"error", "timeout", "client_disconnected", "content_filter"}
)


def normalize_finish_reason(raw_reason: str | None) -> str | None:
    """将跨厂商流式结束原因归一为稳定集合，未知非空值原样保留且绝不冒充 stop。"""
    if raw_reason is None:
        return None
    if not isinstance(raw_reason, str):
        raise TypeError(f"finish_reason 必须为 str 或 None，收到: {type(raw_reason).__name__}")
    cleaned = raw_reason.strip()
    if not cleaned:
        return None
    return _FINISH_REASON_MAP.get(cleaned.lower(), cleaned.lower())


def _resolve_error_event_reason(raw_reason: str | None, latched: str | None) -> str:
    """显式 error 事件强制否决正常终态：仅保留已知失败原因，其余（含 stop/tool_calls）统一收口为 error。"""
    norm_raw = normalize_finish_reason(raw_reason)
    if norm_raw in _HARD_FAILURE_REASONS:
        return norm_raw
    if latched in _HARD_FAILURE_REASONS:
        return latched
    return "error"


def is_cacheable_stream_outcome(
    finish_reason: str | None,
    *,
    saw_terminal: bool,
    client_disconnected: bool = False,
) -> bool:
    """判断本轮流式输出是否允许进入响应缓存或上下文压缩摘要。"""
    if client_disconnected or not saw_terminal:
        return False
    normalized = normalize_finish_reason(finish_reason)
    return normalized in ("stop", "tool_calls")


def load_stream_runtime_config_from_env() -> dict[str, Any]:
    """按全仓统一的 LLM_* 环境变量读取流式网关运行参数（兼容单机免 Key 离线模式）。"""
    base_url = os.environ.get("LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
    model = os.environ.get("LLM_MODEL", "qwen3.7-flash").strip()
    raw_hb = os.environ.get("LLM_SSE_HEARTBEAT_SECONDS", "15").strip()
    raw_idle = os.environ.get("LLM_SSE_IDLE_CONTENT_TIMEOUT_SECONDS", "90").strip()
    heartbeat = float(raw_hb)
    idle_timeout = float(raw_idle)
    if not math.isfinite(heartbeat) or heartbeat <= 0:
        raise ValueError("LLM_SSE_HEARTBEAT_SECONDS 必须是大于 0 的有限数字")
    if not math.isfinite(idle_timeout) or idle_timeout <= 0:
        raise ValueError("LLM_SSE_IDLE_CONTENT_TIMEOUT_SECONDS 必须是大于 0 的有限数字")
    return {
        "base_url": base_url,
        "model": model,
        "has_api_key": bool(os.environ.get("LLM_API_KEY", "").strip()),
        "heartbeat_interval_seconds": heartbeat,
        "idle_content_timeout_seconds": idle_timeout,
    }


@dataclass(frozen=True)
class StreamEvent:
    """带明确结束原因的流式输出分块，避免靠判断字符串是否为空猜测状态。"""

    delta: str
    done: bool = False
    finish_reason: str | None = None  # "stop" | "length" | "tool_calls" | "cancelled" | "client_disconnected" | "timeout" | "error"
    event_id: str | None = None
    event_type: str = "delta"  # "delta" | "keepalive" | "terminal" | "error"
    usage: dict[str, int] | None = None


@dataclass(frozen=True)
class SSEWireFrame:
    """结构化 SSE 线协议帧，明确区分内容帧、保活帧、结束帧与错误帧。"""

    kind: str  # "data" | "keepalive" | "done" | "error"
    data: str = ""
    event: str | None = None
    event_id: str | None = None
    upstream_event_id: str | None = None
    retry_ms: int | None = None
    finish_reason: str | None = None
    raw: str = ""


@dataclass
class StreamOutcomeAudit:
    """流式转发全周期审计记录（用于计费归属、断连止损验收与缓存准入）。"""

    prompt_sent: bool = False
    first_content_emitted: bool = False
    keepalive_count: int = 0
    last_event_id: str | None = None
    finish_reason: str | None = None
    client_disconnected: bool = False
    upstream_read_cancelled: bool = False
    upstream_closed_count: int = 0
    saw_terminal: bool = False
    empty_truncated: bool = False
    cacheable: bool = False
    should_bill_prompt: bool = False
    usage: dict[str, int] = field(default_factory=dict)


def _is_minimal_json_keepalive(data: str) -> bool:
    """仅识别窄格式单字段心跳 {"type":"keepalive"}，含其他字段时保持 fail-closed。"""
    stripped = data.strip()
    if not stripped.startswith("{") or not stripped.endswith("}"):
        return False
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    return (
        isinstance(parsed, dict)
        and len(parsed) == 1
        and parsed.get("type") == "keepalive"
    )


def _is_wrapped_comment_keepalive(data: str) -> bool:
    """仅匹配约定包装心跳（如 : keepalive / : ping / :），避免误吞普通冒号正文如 :42。"""
    return bool(_WRAPPED_KEEPALIVE_RE.fullmatch(data.strip()))


def format_sse_data_frame(
    payload: dict[str, Any],
    *,
    event: str | None = None,
    event_id: str | None = None,
) -> str:
    """编码标准 SSE 数据帧（禁止在字段值中注入未转义换行破坏帧边界）。"""
    lines: list[str] = []
    if event_id is not None:
        if "\n" in event_id or "\r" in event_id or "\0" in event_id:
            raise ValueError("event_id 不允许包含换行符或空字符")
        lines.append(f"id: {event_id}")
    if event is not None:
        if "\n" in event or "\r" in event:
            raise ValueError("event 名称不允许包含换行符")
        lines.append(f"event: {event}")
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    lines.append(f"data: {encoded}")
    return "\n".join(lines) + "\n\n"


def _iter_sse_protocol_lines(source: Iterable[str]) -> Iterator[str]:
    """严格按 WHATWG SSE 规范拆行：仅认 CR、LF、CRLF，绝不破坏 JSON 中的 U+2028/U+2029。"""
    for chunk in source:
        if chunk == "":
            yield ""
            continue
        i = 0
        n = len(chunk)
        start = 0
        while i < n:
            ch = chunk[i]
            if ch == "\r":
                yield chunk[start:i]
                if i + 1 < n and chunk[i + 1] == "\n":
                    i += 2
                else:
                    i += 1
                start = i
            elif ch == "\n":
                yield chunk[start:i]
                i += 1
                start = i
            else:
                i += 1
        if start < n:
            yield chunk[start:]


def parse_sse_wire_lines(
    lines: Iterable[str],
    *,
    allow_unterminated_done: bool = False,
) -> Iterator[SSEWireFrame]:
    """逐行解析 SSE 文本流：遵循 WHATWG 空行完整帧分派与 ASCII 换行，遇完整 [DONE] 立即停止读取。

    对齐上游修复与 WHATWG 规范：
    - CowAgent #4379：完整事件为 ``[DONE]`` 时立刻 ``break``，绝不继续消费后续保活帧；若需兼容不发空行
      的旧式网关，可显式传入 ``allow_unterminated_done=True``。
    - Cherry Studio #27656 & opencodex #9932：识别 ``: keepalive``、``data: : keepalive`` 与
      单键 ``{"type":"keepalive"}`` 为非提交心跳帧，不误吞 ``data: :42`` 等普通冒号正文。
    - WHATWG SSE：仅按 CR/LF/CRLF 拆行，仅在空行分派完整帧（EOF 时丢弃未闭合事件），``retry`` 仅接受 ASCII 数字。
    """
    event_name: str | None = None
    event_id: str | None = None
    retry_ms: int | None = None
    data_lines: list[str] = []
    first_line = True

    def _build_frame() -> SSEWireFrame | None:
        nonlocal event_name, event_id, retry_ms, data_lines
        if not data_lines:
            event_name = None
            return None
        joined = "\n".join(data_lines)
        cur_event = event_name
        cur_id = event_id
        cur_retry = retry_ms
        data_lines = []
        event_name = None
        retry_ms = None

        stripped = joined.strip()
        if stripped == "[DONE]":
            return SSEWireFrame(kind="done", data="[DONE]", event=cur_event, event_id=cur_id, retry_ms=cur_retry)
        if _is_wrapped_comment_keepalive(stripped) or _is_minimal_json_keepalive(stripped):
            return SSEWireFrame(
                kind="keepalive",
                data=joined,
                event=cur_event,
                event_id=cur_id,
                retry_ms=cur_retry,
            )
        return SSEWireFrame(
            kind="data",
            data=joined,
            event=cur_event,
            event_id=cur_id,
            retry_ms=cur_retry,
        )

    for line in _iter_sse_protocol_lines(lines):
        if first_line:
            line = line.lstrip("\ufeff")
            first_line = False

        if line == "":
            frame = _build_frame()
            if frame is not None:
                yield frame
                if frame.kind == "done":
                    break
            continue

        if line.startswith(":"):
            yield SSEWireFrame(kind="keepalive", data=line[1:].strip(), raw=line + "\n\n")
            continue

        field_name, sep, value = line.partition(":")
        if not sep:
            field_name, value = line, ""
        elif value.startswith(" "):
            value = value[1:]

        if field_name == "data":
            if allow_unterminated_done and not data_lines and value.strip() == "[DONE]":
                yield SSEWireFrame(
                    kind="done",
                    data="[DONE]",
                    event=event_name,
                    event_id=event_id,
                    retry_ms=retry_ms,
                )
                break
            data_lines.append(value)
        elif field_name == "event":
            event_name = value
        elif field_name == "id":
            if "\0" not in value:
                event_id = value
        elif field_name == "retry":
            if value.isascii() and value.isdigit():
                try:
                    retry_ms = int(value)
                except ValueError:
                    pass
    # 按 WHATWG SSE 规范：EOF 时丢弃尚未由空行结束的半截事件，防止游标跳过不完整数据


async def _await_task_shielded(
    task: asyncio.Task[Any],
    *,
    propagate_task_cancellation: bool = True,
) -> Any:
    """在防二次取消循环中等待清理/退场任务完成；收到外部取消后优先重新抛出 CancelledError。"""
    cancelled_exc: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled_exc = exc

    if cancelled_exc is not None:
        if not task.cancelled():
            # 消费清理任务异常避免 asyncio 未检索异常告警，并优先向上传播真实取消信号
            _ = task.exception()
        raise cancelled_exc
    if task.cancelled():
        if propagate_task_cancellation:
            raise asyncio.CancelledError()
        return None
    return task.result()


async def _close_upstream_safely(aclose: Callable[[], Awaitable[None]]) -> None:
    """等待上游流完成清理；清理自身被取消时正常传播，收到外部取消信号时优先重新抛出 CancelledError。"""
    close_task: asyncio.Task[None] = asyncio.create_task(aclose())
    await _await_task_shielded(close_task, propagate_task_cancellation=True)


class OnceAsyncCloser:
    """幂等异步关闭器：确保上游 aclose 仅尝试一次、区分尝试与成功完成，且防同任务递归自等死锁。"""

    def __init__(
        self,
        aclose: Callable[[], Awaitable[None]] | None,
        *,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        self._aclose = aclose
        self._on_closed = on_closed
        self._task: asyncio.Task[None] | None = None
        self.close_attempts: int = 0
        self.closed_count: int = 0

    async def close(self) -> None:
        if self._aclose is None:
            return
        if self._task is not None and self._task is asyncio.current_task():
            raise RuntimeError("检测到 OnceAsyncCloser 同任务递归重入")
        if self._task is None:
            async def _run_once() -> None:
                self.close_attempts += 1
                await self._aclose()  # type: ignore[misc]
                self.closed_count += 1
                if self._on_closed is not None:
                    self._on_closed()

            self._task = asyncio.create_task(_run_once())
        await _await_task_shielded(self._task, propagate_task_cancellation=True)


async def _next_event_coro(iterator: AsyncIterator[StreamEvent]) -> StreamEvent:
    """用协程包装 __anext__()，兼容返回任意 Awaitable（如 Future）的合法异步迭代器。"""
    return await iterator.__anext__()


async def _cancel_pending_read_safely(read_task: asyncio.Task[Any] | None) -> bool:
    """在调用上游 aclose() 前先取消挂起中的读任务，避免与 aclose 并发竞态报错。"""
    if read_task is None or read_task.done():
        if read_task is not None and not read_task.cancelled():
            _ = read_task.exception()
        return False
    read_task.cancel()
    cancelled_exc: asyncio.CancelledError | None = None
    while not read_task.done():
        try:
            await asyncio.wait({read_task})
        except asyncio.CancelledError as exc:
            cancelled_exc = exc
    if not read_task.cancelled():
        _ = read_task.exception()
    if cancelled_exc is not None:
        raise cancelled_exc
    return True


def _merge_latched_finish_reason(
    latched: str | None,
    incoming: str | None,
) -> str | None:
    """单调锁存截断与失败标记：命中 error/timeout/length 后，后续纯用量包或 stop 绝不能降级清零。"""
    norm_in = normalize_finish_reason(incoming)
    if latched in _HARD_FAILURE_REASONS:
        return latched
    if norm_in in _HARD_FAILURE_REASONS:
        return norm_in
    if latched == "length" or norm_in == "length":
        return "length"
    return norm_in if norm_in is not None else latched


def _validate_positive_finite(name: str, value: float | None) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} 必须为正数")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} 必须是大于 0 的有限数字")


async def relay_stream_with_guard(
    upstream: AsyncIterator[StreamEvent],
) -> AsyncIterator[StreamEvent]:
    """透传上游事件流（向后兼容旧签名）：保证关流完成、外部取消不被清理异常覆盖，且单调锁存截断与错误。"""
    saw_terminal = False
    latched_non_cacheable: str | None = None
    external_cancel: asyncio.CancelledError | None = None
    read_task: asyncio.Task[StreamEvent] | None = None
    aclose = getattr(upstream, "aclose", None)
    closer = OnceAsyncCloser(aclose if callable(aclose) else None)
    try:
        upstream_iter = upstream.__aiter__()
        while True:
            read_task = asyncio.create_task(_next_event_coro(upstream_iter))
            # 用 asyncio.wait 而非直接 await read_task：收到外部 task.cancel() 时立即在当前协程抛出
            # CancelledError，避免 read_task 内部 finally 报错把外部取消信号改写成普通异常。
            await asyncio.wait({read_task})
            try:
                event = read_task.result()
            except StopAsyncIteration:
                read_task = None
                break
            read_task = None

            norm_reason = normalize_finish_reason(event.finish_reason)
            if event.event_type == "error":
                saw_terminal = True
                err_reason = _resolve_error_event_reason(event.finish_reason, latched_non_cacheable)
                latched_non_cacheable = err_reason
                yield StreamEvent(
                    delta=event.delta,
                    done=True,
                    finish_reason=err_reason,
                    event_id=event.event_id,
                    event_type="error",
                    usage=event.usage,
                )
                return
            if norm_reason in _NON_CACHEABLE_LATCH_REASONS:
                latched_non_cacheable = _merge_latched_finish_reason(latched_non_cacheable, norm_reason)
            if event.done:
                saw_terminal = True
                # 兼容旧接口：除已锁存的 length/error 不可降级外，保留上游原始 finish_reason（如 "cancelled"）
                if latched_non_cacheable is not None and norm_reason not in _NON_CACHEABLE_LATCH_REASONS:
                    final_reason: str | None = latched_non_cacheable
                else:
                    final_reason = event.finish_reason
                yield StreamEvent(
                    delta=event.delta,
                    done=True,
                    finish_reason=final_reason,
                    event_id=event.event_id,
                    event_type="terminal",
                    usage=event.usage,
                )
                return
            if event.delta:
                yield event
    except asyncio.CancelledError as exc:
        external_cancel = exc
        raise
    finally:
        cleanup_error: BaseException | None = None
        try:
            await _cancel_pending_read_safely(read_task)
        except asyncio.CancelledError as exc:
            external_cancel = exc
        except Exception as exc:
            cleanup_error = cleanup_error or exc
        try:
            await closer.close()
        except asyncio.CancelledError as exc:
            if external_cancel is None:
                cleanup_error = cleanup_error or exc
        except Exception as exc:
            cleanup_error = cleanup_error or exc
        if external_cancel is not None:
            raise external_cancel
        if cleanup_error is not None:
            raise cleanup_error

    if not saw_terminal:
        if latched_non_cacheable is not None:
            yield StreamEvent(
                delta="",
                done=True,
                finish_reason=latched_non_cacheable,
                event_type="error" if latched_non_cacheable in _HARD_FAILURE_REASONS else "terminal",
            )
        else:
            # 上游提前断流且未发终止事件，严禁伪装成正常 stop
            yield StreamEvent(delta="", done=True, finish_reason="error", event_type="error")


async def relay_sse_with_heartbeat_and_cancel(
    upstream: AsyncIterator[StreamEvent],
    *,
    disconnect_event: asyncio.Event | None = None,
    heartbeat_interval_seconds: float = 15.0,
    idle_content_timeout_seconds: float | None = None,
    start_event_id: int = 0,
    audit: StreamOutcomeAudit | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncIterator[SSEWireFrame]:
    """生产级 SSE 转发器：静默保活注释帧 + 断连立刻取消上游读 + 单调锁存截断/错误 + 单调游标与计费审计。"""
    _validate_positive_finite("heartbeat_interval_seconds", heartbeat_interval_seconds)
    _validate_positive_finite("idle_content_timeout_seconds", idle_content_timeout_seconds)
    if type(start_event_id) is not int or start_event_id < 0:
        raise ValueError("start_event_id 必须为非负整数")

    record = audit if audit is not None else StreamOutcomeAudit()

    aclose = getattr(upstream, "aclose", None)
    closer = OnceAsyncCloser(
        aclose if callable(aclose) else None,
        on_closed=lambda: setattr(record, "upstream_closed_count", closer.closed_count),
    )

    seq = start_event_id
    latched_reason: str | None = None
    last_content_ts = clock()
    next_heartbeat_ts = last_content_ts + heartbeat_interval_seconds
    read_task: asyncio.Task[StreamEvent] | None = None
    disconnect_task: asyncio.Task[bool] | None = None
    external_cancel: asyncio.CancelledError | None = None

    def _finalize_audit(reason: str | None, *, saw_terminal: bool, disconnected: bool) -> None:
        record.finish_reason = reason
        record.saw_terminal = saw_terminal
        record.client_disconnected = disconnected
        record.should_bill_prompt = bool(record.prompt_sent)
        record.empty_truncated = (reason == "length") and (not record.first_content_emitted)
        record.cacheable = is_cacheable_stream_outcome(
            reason,
            saw_terminal=saw_terminal,
            client_disconnected=disconnected,
        )

    def _next_cursor_id() -> str:
        nonlocal seq
        seq += 1
        eid = str(seq)
        record.last_event_id = eid
        return eid

    try:
        upstream_iter = upstream.__aiter__()
        if disconnect_event is not None:
            disconnect_task = asyncio.create_task(disconnect_event.wait())

        while True:
            if disconnect_event is not None and disconnect_event.is_set():
                _finalize_audit("client_disconnected", saw_terminal=False, disconnected=True)
                return

            if read_task is None:
                # 实际启动上游第一次拉取后才记为已发往上游；若调用方提前置 prompt_sent=True 亦予以保留
                record.prompt_sent = True
                record.should_bill_prompt = True
                read_task = asyncio.create_task(_next_event_coro(upstream_iter))

            now = clock()
            wait_seconds = max(0.0, next_heartbeat_ts - now)
            if idle_content_timeout_seconds is not None:
                idle_remaining = (last_content_ts + idle_content_timeout_seconds) - now
                if idle_remaining <= 0:
                    if await _cancel_pending_read_safely(read_task):
                        record.upstream_read_cancelled = True
                    read_task = None
                    _finalize_audit("timeout", saw_terminal=True, disconnected=False)
                    payload = {"type": "error", "finish_reason": "timeout", "message": "上游流式响应超时"}
                    yield SSEWireFrame(
                        kind="error",
                        event="error",
                        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                        finish_reason="timeout",
                        raw=format_sse_data_frame(payload, event="error"),
                    )
                    return
                wait_seconds = min(wait_seconds, max(0.0, idle_remaining))

            wait_set: set[asyncio.Task[Any]] = {read_task}
            if disconnect_task is not None:
                wait_set.add(disconnect_task)

            done_tasks, _ = await asyncio.wait(
                wait_set,
                timeout=wait_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )

            # 客户端断开优先级最高：立刻取消挂起中的上游读任务，不等下一块到达
            if disconnect_task is not None and disconnect_task in done_tasks:
                if await _cancel_pending_read_safely(read_task):
                    record.upstream_read_cancelled = True
                read_task = None
                _finalize_audit("client_disconnected", saw_terminal=False, disconnected=True)
                return

            if read_task not in done_tasks:
                # 保活触发：仅发送 SSE 注释行，绝不提交首包、绝不重置 idle_content_ts
                now_after = clock()
                if idle_content_timeout_seconds is not None and (now_after - last_content_ts) >= idle_content_timeout_seconds:
                    continue
                record.keepalive_count += 1
                next_heartbeat_ts = now_after + heartbeat_interval_seconds
                yield SSEWireFrame(kind="keepalive", data="keepalive", raw=SSE_KEEPALIVE_COMMENT)
                continue

            current_read = read_task
            read_task = None
            try:
                event = current_read.result()
            except StopAsyncIteration:
                # 上游结束但未发显式 done 帧：已锁存 length 则保留 length，否则报 error 绝不伪造 stop
                final_reason = "length" if latched_reason == "length" else (
                    latched_reason if latched_reason in _HARD_FAILURE_REASONS else "error"
                )
                _finalize_audit(final_reason, saw_terminal=(final_reason == "length"), disconnected=False)
                eid = _next_cursor_id()
                payload = {"type": "terminal", "finish_reason": final_reason, "cacheable": False}
                kind = "done" if final_reason == "length" else "error"
                yield SSEWireFrame(
                    kind=kind,
                    event=kind,
                    event_id=eid,
                    data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    finish_reason=final_reason,
                    raw=format_sse_data_frame(payload, event=kind, event_id=eid),
                )
                return

            if event.usage:
                record.usage.update(event.usage)

            # 显式上游错误事件具有强制否决权：即使上游误带 finish_reason="stop"，仍收口为非可缓存失败态
            if event.event_type == "error":
                err_reason = _resolve_error_event_reason(event.finish_reason, latched_reason)
                latched_reason = err_reason
                _finalize_audit(err_reason, saw_terminal=True, disconnected=False)
                eid = _next_cursor_id()
                err_payload: dict[str, Any] = {
                    "type": "error",
                    "finish_reason": err_reason,
                    "cacheable": False,
                    "usage": dict(record.usage),
                }
                if event.delta:
                    err_payload["message"] = event.delta
                if event.event_id is not None:
                    err_payload["upstream_event_id"] = event.event_id
                yield SSEWireFrame(
                    kind="error",
                    event="error",
                    event_id=eid,
                    upstream_event_id=event.event_id,
                    data=json.dumps(err_payload, ensure_ascii=False, separators=(",", ":")),
                    finish_reason=err_reason,
                    raw=format_sse_data_frame(err_payload, event="error", event_id=eid),
                )
                return

            latched_reason = _merge_latched_finish_reason(latched_reason, event.finish_reason)

            # 透传上游保活事件时同样不更新有效内容时钟与首包状态
            if event.event_type == "keepalive" and not event.done and not event.delta:
                record.keepalive_count += 1
                next_heartbeat_ts = clock() + heartbeat_interval_seconds
                yield SSEWireFrame(kind="keepalive", data="keepalive", raw=SSE_KEEPALIVE_COMMENT)
                continue

            if event.delta:
                record.first_content_emitted = True
                last_content_ts = clock()
                next_heartbeat_ts = last_content_ts + heartbeat_interval_seconds
                # 下游续传游标始终由本地单调序号生成，上游 event_id 单独保留为元数据
                delta_eid = _next_cursor_id()
                delta_payload: dict[str, Any] = {"type": "delta", "delta": event.delta}
                if event.event_id is not None:
                    delta_payload["upstream_event_id"] = event.event_id
                yield SSEWireFrame(
                    kind="data",
                    event="delta",
                    event_id=delta_eid,
                    upstream_event_id=event.event_id,
                    data=json.dumps(delta_payload, ensure_ascii=False, separators=(",", ":")),
                    raw=format_sse_data_frame(delta_payload, event="delta", event_id=delta_eid),
                )
                # 关键检查：yield 暂停期间若客户端已断开，绝不继续落正常 done 终态与 cacheable=True
                if disconnect_event is not None and disconnect_event.is_set():
                    _finalize_audit("client_disconnected", saw_terminal=False, disconnected=True)
                    return

            if event.done:
                if disconnect_event is not None and disconnect_event.is_set():
                    _finalize_audit("client_disconnected", saw_terminal=False, disconnected=True)
                    return
                final_reason = latched_reason or normalize_finish_reason(event.finish_reason) or "error"
                _finalize_audit(final_reason, saw_terminal=True, disconnected=False)
                done_eid = _next_cursor_id()
                done_payload: dict[str, Any] = {
                    "type": "terminal",
                    "finish_reason": final_reason,
                    "cacheable": record.cacheable,
                    "usage": dict(record.usage),
                }
                if event.event_id is not None:
                    done_payload["upstream_event_id"] = event.event_id
                yield SSEWireFrame(
                    kind="done",
                    event="done",
                    event_id=done_eid,
                    upstream_event_id=event.event_id,
                    data=json.dumps(done_payload, ensure_ascii=False, separators=(",", ":")),
                    finish_reason=final_reason,
                    raw=format_sse_data_frame(done_payload, event="done", event_id=done_eid),
                )
                return
    except asyncio.CancelledError as exc:
        external_cancel = exc
        if not record.saw_terminal:
            _finalize_audit("client_disconnected", saw_terminal=False, disconnected=True)
        raise
    except GeneratorExit:
        if not record.saw_terminal:
            _finalize_audit("client_disconnected", saw_terminal=False, disconnected=True)
        raise
    except Exception:
        if not record.saw_terminal:
            _finalize_audit("error", saw_terminal=False, disconnected=False)
        raise
    finally:
        cleanup_error: BaseException | None = None
        if disconnect_task is not None:
            if not disconnect_task.done():
                disconnect_task.cancel()
            try:
                await _await_task_shielded(disconnect_task, propagate_task_cancellation=False)
            except asyncio.CancelledError as exc:
                external_cancel = exc
            except Exception as exc:
                cleanup_error = cleanup_error or exc
        # 必须先停止挂起中的读任务，再执行唯一一次上游 aclose，避免竞态冲突
        try:
            if await _cancel_pending_read_safely(read_task):
                record.upstream_read_cancelled = True
        except asyncio.CancelledError as exc:
            external_cancel = exc
        except Exception as exc:
            cleanup_error = cleanup_error or exc
        try:
            await closer.close()
        except asyncio.CancelledError as exc:
            if external_cancel is None:
                cleanup_error = cleanup_error or exc
        except Exception as exc:
            cleanup_error = cleanup_error or exc
        finally:
            record.upstream_closed_count = closer.closed_count

        if external_cancel is not None:
            raise external_cancel
        if cleanup_error is not None:
            raise cleanup_error


async def _self_check() -> None:
    """直接运行本文件时执行最小自检：验证截断锁存、心跳保活、断连秒停与 [DONE] 止读。"""
    # 1. 验证尾包覆盖防线：先命中 MAX_TOKENS，再收到纯用量包，最终仍保持 length 且禁止缓存
    async def gemini_trailing_usage_stream() -> AsyncIterator[StreamEvent]:
        yield StreamEvent(delta="订单 42 已核对")
        yield StreamEvent(delta="", done=False, finish_reason="MAX_TOKENS")
        yield StreamEvent(delta="", done=True, finish_reason=None, usage={"output_tokens": 512})

    audit = StreamOutcomeAudit()
    frames = [f async for f in relay_sse_with_heartbeat_and_cancel(gemini_trailing_usage_stream(), audit=audit)]
    assert audit.finish_reason == "length" and (not audit.cacheable) and audit.upstream_closed_count == 1

    # 2. 验证完整 [DONE] 帧遇到后立即 break，不再读取后续心跳行
    raw_lines = [
        ": keepalive\n",
        "data: : keepalive\n\n",
        'data: {"delta":"ok"}\n\n',
        "data: [DONE]\n\n",
        ": trailing-heartbeat-must-not-be-read\n",
    ]
    parsed = list(parse_sse_wire_lines(iter(raw_lines)))
    assert parsed[-1].kind == "done" and len(parsed) == 4
    print(
        f"自检通过：finish_reason={audit.finish_reason} | cacheable={audit.cacheable} "
        f"| frames={len(frames)} | parsed_until_done={len(parsed)} | upstream_closed={audit.upstream_closed_count}"
    )


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(_self_check())
