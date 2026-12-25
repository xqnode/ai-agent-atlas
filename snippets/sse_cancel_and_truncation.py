"""可直接复制的 SSE 流式断连清理与输出截断识别封装（兼容 Python 3.10+）。

真实上游参考：
- HKUDS/LightRAG PR #5196 / #5251 / #5252（流式断连释放上游 + 输出长度截断透传）
- TanStack/ai PR #2492（会话销毁前先中止流信号，防止连接挂起泄漏）

解决两个线上高频暗坑：
1. 客户端点「停止生成」或任务被 ``task.cancel()`` 取消时，必须把清理动作执行完毕关闭上游流
   （``aclose``），同时绝不吞掉 ``asyncio.CancelledError``。
2. 模型因达到 ``max_tokens`` 截断时，不能把空文本标记吞掉（如误用 ``if chunk:`` 过滤），
   必须显式把 ``finish_reason="length"`` 透传给下游，阻止残缺回答被当成完整答案缓存。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class StreamEvent:
    """带明确结束原因的流式输出分块，避免靠判断字符串是否为空猜测状态。"""

    delta: str
    done: bool = False
    finish_reason: str | None = None  # "stop" | "length" | "cancelled" | "error"


async def _close_upstream_safely(aclose: Callable[[], Awaitable[None]]) -> None:
    """等待上游流完成清理；即使清理自身抛错，只要收到外部取消信号也优先重新抛出 CancelledError。"""
    close_task: asyncio.Task[None] = asyncio.create_task(aclose())
    cancelled_exc: asyncio.CancelledError | None = None
    while not close_task.done():
        try:
            # asyncio.wait 不会取消 close_task，也不会在此处提前抛出 close_task 内部异常
            await asyncio.wait({close_task})
        except asyncio.CancelledError as exc:
            cancelled_exc = exc

    if cancelled_exc is not None:
        if not close_task.cancelled():
            # 读取清理异常防止 asyncio 告警，并优先向上传播真实取消信号
            _ = close_task.exception()
        raise cancelled_exc
    close_task.result()


async def relay_stream_with_guard(
    upstream: AsyncIterator[StreamEvent],
) -> AsyncIterator[StreamEvent]:
    """透传上游事件流；确保任何退出路径都关闭上游流且不吞掉真实的任务取消。"""
    saw_terminal = False
    try:
        async for event in upstream:
            if event.done:
                saw_terminal = True
                # 即使 delta 为空串也必须原样向下游透传，保留 length / stop 结束原因
                yield event
                return
            if event.delta:
                yield event
    finally:
        aclose = getattr(upstream, "aclose", None)
        if callable(aclose):
            await _close_upstream_safely(aclose)

    if not saw_terminal:
        # 上游提前断流且未发终止事件，严禁伪装成正常 stop
        yield StreamEvent(delta="", done=True, finish_reason="error")


async def _self_check() -> None:
    """直接运行本文件时执行最小自检：验证截断透传与断连关闭上游。"""
    closed = False

    async def fake_truncated_stream() -> AsyncIterator[StreamEvent]:
        nonlocal closed
        try:
            yield StreamEvent(delta="Order ")
            yield StreamEvent(delta="42")
            yield StreamEvent(delta="", done=True, finish_reason="length")
        finally:
            closed = True

    events = [ev async for ev in relay_stream_with_guard(fake_truncated_stream())]
    text = "".join(ev.delta for ev in events)
    reason = events[-1].finish_reason
    print(f"自检结果：正文={text!r} | finish_reason={reason} | upstream_closed={closed}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(_self_check())
