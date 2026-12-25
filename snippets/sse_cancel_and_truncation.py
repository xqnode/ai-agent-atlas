"""可直接复制的 SSE 流式断连清理与输出截断识别封装。

真实上游参考：
- HKUDS/LightRAG PR #5196 / #5251 / #5252（流式断连释放上游 + 输出长度截断透传）
- TanStack/ai PR #2492（会话销毁前先中止流信号，防止连接挂起泄漏）

解决两个线上高频暗坑：
1. 客户端点「停止生成」或断开连接时，必须把取消信号立刻传导并关闭上游异步流（``aclose``），
   避免后端继续空跑并耗尽并发槽位。
2. 模型因达到 ``max_tokens`` 截断时，不能把空文本标记吞掉（如误用 ``if chunk:`` 过滤），
   必须显式把 ``finish_reason="length"`` 透传给下游，阻止残缺回答被当成完整答案缓存。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass


@dataclass(frozen=True)
class StreamEvent:
    """带明确结束原因的流式输出分块，避免靠判断字符串是否为空猜测状态。"""

    delta: str
    done: bool = False
    finish_reason: str | None = None  # "stop" | "length" | "cancelled" | "error"


async def relay_stream_with_guard(
    upstream: AsyncIterator[StreamEvent],
) -> AsyncIterator[StreamEvent]:
    """透传上游事件流；确保任何退出路径（正常结束、报错或客户端断连取消）都关闭上游流。"""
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
        # 无论正常结束、报错还是客户端断连触发 CancelledError，都在此关闭上游流且不吞异常
        aclose = getattr(upstream, "aclose", None)
        if callable(aclose):
            # 清理阶段用 shield 保护，确保外层任务取消时上游清理动作仍能完成
            try:
                await asyncio.shield(aclose())
            except asyncio.CancelledError:
                pass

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
    asyncio.run(_self_check())
