"""可直接复制的工具调用去重与幂等防重锁。

真实上游参考：
- vercel/ai PR #26514（同一轮流式输出收到重复 finish 事件时，未清空待执行队列导致工具重复执行）

同时兜住两层重复执行风险：
1. 批内分发防重：用 ``pop_pending_batch`` 原子取出并清空当前队列（等价于 JS 的 ``splice(0)``），
   杜绝重复结束事件把同一批工具调用执行两遍。
2. 跨重试业务幂等：按 ``idempotency_key`` 缓存首次执行结果；同参数重放直接返回原结果，
   同键但参数被篡改直接抛 ``ValueError`` 拦截。
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


def _fingerprint(payload: dict[str, Any]) -> str:
    """对业务参数做稳定哈希，用于检测同幂等键是否被篡改参数复用。"""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
        if not idempotency_key.strip():
            raise ValueError("idempotency_key 不能为空")
        fp = _fingerprint(payload)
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
                    value=saved_value,
                )
            value = action(payload)
            self._executed[idempotency_key] = (fp, value)
            return ToolDispatchResult(
                idempotency_key=idempotency_key,
                replayed=False,
                value=value,
            )


if __name__ == "__main__":
    guard = ToolIdempotencyGuard()
    stock = {"phone": 10}

    def reserve(params: dict[str, Any]) -> dict[str, Any]:
        stock[params["sku"]] -= params["qty"]
        return {"remaining": stock[params["sku"]]}

    r1 = guard.execute_once("req-001", {"sku": "phone", "qty": 1}, reserve)
    r2 = guard.execute_once("req-001", {"sku": "phone", "qty": 1}, reserve)
    print(f"首次执行：{r1} | 重试回放：{r2} | 最终库存：{stock['phone']}")
