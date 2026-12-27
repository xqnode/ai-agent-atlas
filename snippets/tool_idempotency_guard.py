"""可直接复制的工具调用去重与幂等防重锁（锁外执行回调，防重入死锁与结果篡改）。

真实上游参考：
- vercel/ai PR #26514（同一轮流式输出收到重复 finish 事件时，未清空待执行队列导致工具重复执行）

同时兜住两层重复执行风险：
1. 批内分发防重：用 ``drain_pending`` 原子取出并清空当前队列（等价于 JS 的 ``splice(0)``），
   杜绝重复结束事件把同一批工具调用执行两遍。
2. 跨重试业务幂等：按 ``idempotency_key`` 在锁内登记执行中状态、冻结参数快照并在锁外执行外部回调，
   避免回调重入死锁、允许无关幂等键并行执行，且对缓存与返回值做深拷贝隔离防外部篡改回放结果。
   注意：进程内内存锁无法判定远程超时（如 ``TimeoutError``）是否已完成下游写入，执行结果未知时应先查询业务状态，
   并配合下游数据库唯一约束实现端到端防重。
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


def _freeze_payload(payload: dict[str, Any]) -> tuple[str, str]:
    """序列化冻结业务参数并计算稳定摘要（拒绝 NaN/Inf），防止校验后参数被外部原地篡改。"""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ToolDispatchResult:
    """工具调用结果包装。"""

    idempotency_key: str
    replayed: bool
    value: Any


class ToolIdempotencyGuard:
    """线程安全的工具队列分发与业务幂等守卫。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: list[dict[str, Any]] = []
        self._executed: dict[str, tuple[str, Any]] = {}
        self._inflight: dict[str, tuple[str, int, threading.Event]] = {}

    def enqueue(self, call: dict[str, Any]) -> None:
        """将模型产出的工具调用放入待分发队列。"""
        with self._lock:
            self._pending.append(call)

    def drain_pending(self) -> list[dict[str, Any]]:
        """取出并立即清空队列，防止重复 finish 事件把同一批调用分发两次。"""
        with self._lock:
            batch = list(self._pending)
            self._pending.clear()
            return batch

    def execute_once(
        self,
        idempotency_key: str,
        payload: dict[str, Any],
        action: Callable[[dict[str, Any]], Any],
    ) -> ToolDispatchResult:
        """按业务幂等键执行带副作用的工具函数；生产环境应配合数据库唯一约束持久化。"""
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key 必须为非空字符串")
        frozen_json, fp = _freeze_payload(payload)
        current_tid = threading.get_ident()

        while True:
            wait_event: threading.Event | None = None
            with self._lock:
                cached = self._executed.get(idempotency_key)
                if cached is not None:
                    saved_fp, saved_value = cached
                    if saved_fp != fp:
                        raise ValueError(
                            f"幂等键 {idempotency_key!r} 已绑定不同参数，拒绝复用"
                        )
                    return ToolDispatchResult(
                        idempotency_key=idempotency_key,
                        replayed=True,
                        value=copy.deepcopy(saved_value),
                    )

                running = self._inflight.get(idempotency_key)
                if running is not None:
                    run_fp, owner_tid, wait_event = running
                    if run_fp != fp:
                        raise ValueError(
                            f"幂等键 {idempotency_key!r} 正在以不同参数执行，拒绝复用"
                        )
                    if owner_tid == current_tid:
                        raise RuntimeError(f"检测到同线程对幂等键 {idempotency_key!r} 的递归重入")
                    if any(tid == current_tid for _, tid, _ in self._inflight.values()):
                        raise RuntimeError(
                            f"禁止在已有执行中的回调内嵌套等待另一线程持有的幂等键 {idempotency_key!r}"
                        )
                else:
                    done = threading.Event()
                    self._inflight[idempotency_key] = (fp, current_tid, done)
                    break

            # 释放锁后等待首个执行者完成，不阻塞无关幂等键和队列操作
            if wait_event is not None:
                wait_event.wait()

        # 关键防线：传入冻结参数副本并在锁外执行回调，结果深拷贝入缓存与返回防原地篡改
        try:
            isolated_payload = json.loads(frozen_json)
            value = action(isolated_payload)
            stored_copy = copy.deepcopy(value)
        except BaseException:
            with self._lock:
                self._inflight.pop(idempotency_key, None)
                done.set()
            raise

        with self._lock:
            self._executed[idempotency_key] = (fp, stored_copy)
            self._inflight.pop(idempotency_key, None)
            done.set()
        return ToolDispatchResult(
            idempotency_key=idempotency_key,
            replayed=False,
            value=copy.deepcopy(stored_copy),
        )


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    guard = ToolIdempotencyGuard()
    stock = {"phone": 10}

    def reserve(params: dict[str, Any]) -> dict[str, Any]:
        stock[params["sku"]] -= params["qty"]
        return {"remaining": stock[params["sku"]]}

    r1 = guard.execute_once("req-001", {"sku": "phone", "qty": 1}, reserve)
    r2 = guard.execute_once("req-001", {"sku": "phone", "qty": 1}, reserve)
    print(f"首次执行：{r1} | 重试回放：{r2} | 最终库存：{stock['phone']}")
