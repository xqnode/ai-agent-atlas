"""最小可运行有界状态机 + 人工确认暂停恢复（HITL）+ 幂等防重落库模板。

聚焦业务 Agent 上线最容易翻车的 3 个写操作边界：
1. 读写分离 + 代码层人工确认暂停：高危写入前持久化检查点并挂起，确认前绝不写业务表。
2. 审批恢复前复核现场：若挂起期间库存快照版本已变更，拒绝盲目提交，要求重新发起。
3. 业务幂等键 + 唯一约束：并发重试返回原单号不重复扣库存；同幂等键篡改参数直接拦截。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class RunResult:
    """工作流单次执行或恢复结果。"""

    thread_id: str
    status: str  # "waiting_approval" | "committed" | "rejected" | "aborted_stale"
    message: str
    order_id: str | None = None
    replayed: bool = False
    steps_used: int = 0


def _payload_hash(sku: str, quantity: int, buyer: str) -> str:
    """计算业务参数摘要，防止同一幂等键被不同参数复用。"""
    canonical = json.dumps(
        {"sku": sku, "quantity": quantity, "buyer": buyer},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotentApprovalWorkflow:
    """带 SQLite 持久化检查点与幂等事务的采购审批工作流。"""

    def __init__(self, db_path: str = ":memory:", max_steps: int = 5) -> None:
        self.max_steps = max_steps
        self._lock = threading.Lock()
        # check_same_thread=False 仅用于本示例在单进程多线程并发测试共享同一 SQLite 连接，
        # 配合 self._lock 模拟数据库行锁与唯一索引事务提交。
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        """初始化库存表、采购订单表（含幂等唯一约束）与检查点表。"""
        with self._lock:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS inventory (
                    sku TEXT PRIMARY KEY,
                    stock INTEGER NOT NULL CHECK(stock >= 0),
                    version INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS purchase_orders (
                    order_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    payload_hash TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    buyer TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS checkpoints (
                    thread_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    buyer TEXT NOT NULL,
                    expected_version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    steps_used INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self.conn.commit()

    def close(self) -> None:
        """关闭数据库连接。"""
        with self._lock:
            self.conn.close()

    def seed_inventory(self, sku: str, stock: int) -> None:
        """初始化或重置某个 SKU 的库存与版本号。"""
        if stock < 0:
            raise ValueError("库存不能为负数")
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO inventory (sku, stock, version) VALUES (?, ?, 1)",
                (sku, stock),
            )
            self.conn.commit()

    def get_inventory(self, sku: str) -> tuple[int, int]:
        """读取当前库存与版本号。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT stock, version FROM inventory WHERE sku = ?",
                (sku,),
            ).fetchone()
            if row is None:
                raise KeyError(f"SKU 不存在: {sku}")
            return int(row["stock"]), int(row["version"])

    def mutate_inventory_externally(self, sku: str, delta: int) -> tuple[int, int]:
        """模拟挂起等待审批期间，外部系统修改了库存并递增版本号。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT stock, version FROM inventory WHERE sku = ?",
                (sku,),
            ).fetchone()
            if row is None:
                raise KeyError(f"SKU 不存在: {sku}")
            new_stock = int(row["stock"]) + delta
            if new_stock < 0:
                raise ValueError("外部扣减后库存不能为负数")
            new_ver = int(row["version"]) + 1
            self.conn.execute(
                "UPDATE inventory SET stock = ?, version = ? WHERE sku = ?",
                (new_stock, new_ver, sku),
            )
            self.conn.commit()
            return new_stock, new_ver

    def list_orders(self) -> list[dict[str, Any]]:
        """列出全部已落库订单，供验收核对副作用数量。"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT order_id, idempotency_key, sku, quantity, buyer, created_at "
                "FROM purchase_orders ORDER BY created_at ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def start_purchase(
        self,
        sku: str,
        quantity: int,
        buyer: str,
        idempotency_key: str,
        thread_id: str | None = None,
    ) -> RunResult:
        """第 1 阶段：只读查库并校验预算/步数上限，在高危写库前暂停等待人工审批。"""
        if quantity <= 0:
            raise ValueError("采购数量必须大于 0")
        if not idempotency_key.strip():
            raise ValueError("高危写操作必须携带非空幂等键")

        steps = 0
        # 步数硬上限写在代码里，避免模型陷入死循环
        steps += 1
        if steps > self.max_steps:
            raise RuntimeError("超过状态机最大步数限制")

        stock, version = self.get_inventory(sku)
        if stock < quantity:
            raise ValueError(f"库存不足：当前 {stock}，请求 {quantity}")

        steps += 1
        tid = thread_id or f"thr-{uuid.uuid4().hex[:8]}"
        now = datetime.now(UTC).isoformat()

        # 仅写入检查点表，不碰业务订单表与库存表
        with self._lock:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO checkpoints
                    (thread_id, idempotency_key, sku, quantity, buyer, expected_version, status, steps_used, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'waiting_approval', ?, ?)
                """,
                (tid, idempotency_key, sku, quantity, buyer, version, steps, now),
            )
            self.conn.commit()

        return RunResult(
            thread_id=tid,
            status="waiting_approval",
            message=(
                f"已暂停等待人工审批：准备为 {buyer} 预留 {sku} × {quantity} "
                f"（当前库存 {stock}，快照版本 v{version}，业务表尚未写入）"
            ),
            steps_used=steps,
        )

    def resume_approval(self, thread_id: str, approved: bool) -> RunResult:
        """第 2 阶段：根据人工审批结论恢复检查点，在单事务内校验版本与幂等键后提交。"""
        now = datetime.now(UTC).isoformat()
        with self._lock:
            cp = self.conn.execute(
                "SELECT * FROM checkpoints WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if cp is None:
                raise KeyError(f"检查点不存在: {thread_id}")

            steps = int(cp["steps_used"]) + 1
            if steps > self.max_steps:
                raise RuntimeError("超过状态机最大步数限制")

            if not approved:
                self.conn.execute(
                    "UPDATE checkpoints SET status = 'rejected', steps_used = ?, updated_at = ? WHERE thread_id = ?",
                    (steps, now, thread_id),
                )
                self.conn.commit()
                return RunResult(
                    thread_id=thread_id,
                    status="rejected",
                    message="审批已驳回，未产生任何业务写库操作。",
                    steps_used=steps,
                )

            return self._commit_idempotent_locked(
                thread_id=thread_id,
                idempotency_key=str(cp["idempotency_key"]),
                sku=str(cp["sku"]),
                quantity=int(cp["quantity"]),
                buyer=str(cp["buyer"]),
                expected_version=int(cp["expected_version"]),
                steps=steps,
                now=now,
            )

    def submit_approved_with_key(
        self,
        idempotency_key: str,
        sku: str,
        quantity: int,
        buyer: str,
    ) -> RunResult:
        """直接验证同幂等键的并发重试与参数篡改防线（供多线程并发自测）。"""
        now = datetime.now(UTC).isoformat()
        with self._lock:
            row = self.conn.execute(
                "SELECT version FROM inventory WHERE sku = ?",
                (sku,),
            ).fetchone()
            if row is None:
                raise KeyError(f"SKU 不存在: {sku}")
            return self._commit_idempotent_locked(
                thread_id="direct-retry",
                idempotency_key=idempotency_key,
                sku=sku,
                quantity=quantity,
                buyer=buyer,
                expected_version=int(row["version"]),
                steps=1,
                now=now,
            )

    def _commit_idempotent_locked(
        self,
        *,
        thread_id: str,
        idempotency_key: str,
        sku: str,
        quantity: int,
        buyer: str,
        expected_version: int,
        steps: int,
        now: str,
    ) -> RunResult:
        """在锁保护的同一数据库事务里完成幂等检查、乐观锁复核、扣库存与落单。"""
        req_hash = _payload_hash(sku, quantity, buyer)

        # 1. 先按幂等键查是否已提交：同参数直接返回原结果，参数被改直接报错
        existing = self.conn.execute(
            "SELECT order_id, payload_hash FROM purchase_orders WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            if str(existing["payload_hash"]) != req_hash:
                raise ValueError(
                    f"幂等键冲突：{idempotency_key} 已绑定其他业务参数，拒绝复用"
                )
            return RunResult(
                thread_id=thread_id,
                status="committed",
                order_id=str(existing["order_id"]),
                replayed=True,
                message=f"命中幂等记录，直接返回已有订单 {existing['order_id']}，未重复扣库存。",
                steps_used=steps,
            )

        # 2. 复核挂起期间库存证据版本是否被外部改动，防止基于过期证据盲目扣减
        inv = self.conn.execute(
            "SELECT stock, version FROM inventory WHERE sku = ?",
            (sku,),
        ).fetchone()
        if inv is None:
            raise KeyError(f"SKU 不存在: {sku}")
        if int(inv["version"]) != expected_version:
            self.conn.execute(
                "UPDATE checkpoints SET status = 'aborted_stale', steps_used = ?, updated_at = ? WHERE thread_id = ?",
                (steps, now, thread_id),
            )
            self.conn.commit()
            return RunResult(
                thread_id=thread_id,
                status="aborted_stale",
                message=(
                    f"挂起期间库存快照已由 v{expected_version} 变为 v{inv['version']}，"
                    "拒绝沿用过期审批，请重新确认后再提交。"
                ),
                steps_used=steps,
            )

        if int(inv["stock"]) < quantity:
            raise ValueError(f"库存不足：当前 {inv['stock']}，请求 {quantity}")

        # 3. 同一事务内扣库存、写订单、更新检查点状态
        order_id = f"PO-{uuid.uuid4().hex[:8].upper()}"
        try:
            self.conn.execute(
                "UPDATE inventory SET stock = stock - ?, version = version + 1 "
                "WHERE sku = ? AND version = ? AND stock >= ?",
                (quantity, sku, expected_version, quantity),
            )
            self.conn.execute(
                """
                INSERT INTO purchase_orders
                    (order_id, idempotency_key, payload_hash, sku, quantity, buyer, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (order_id, idempotency_key, req_hash, sku, quantity, buyer, now),
            )
            if thread_id != "direct-retry":
                self.conn.execute(
                    "UPDATE checkpoints SET status = 'committed', steps_used = ?, updated_at = ? WHERE thread_id = ?",
                    (steps, now, thread_id),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        return RunResult(
            thread_id=thread_id,
            status="committed",
            order_id=order_id,
            replayed=False,
            message=f"审批通过并完成单事务提交，订单号 {order_id}。",
            steps_used=steps,
        )
