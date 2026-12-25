"""最小可运行有界状态机 + 人工确认暂停恢复（HITL）+ 幂等防重落库模板。

聚焦业务 Agent 上线最容易翻车的 4 个写操作边界（兼容 Python 3.10+）：
1. 读写分离 + 代码层人工确认暂停：高危写入前落检查点并挂起，确认前绝不写业务表；
   检查点不可被不同参数覆盖，且仅允许经审批流提交新订单。
2. 严守状态机终态：仅 ``waiting_approval`` 可做审批决策；已提交订单不可改为驳回，
   已驳回单据不可再次通过下单。
3. 显式 ``BEGIN IMMEDIATE`` 事务 + ``rowcount`` 校验：即使多个 SQLite 连接并发竞争同一库存，
   也不会出现两笔订单只扣一次库存。
4. 业务幂等键 + 参数哈希 + 过期证据复核：重复确认返回原单号；挂起期间库存版本变更自动中止。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class RunResult:
    """工作流单次执行、恢复或幂等查询结果。"""

    thread_id: str
    status: str  # "waiting_approval" | "committed" | "rejected" | "aborted_stale"
    message: str
    order_id: str | None = None
    replayed: bool = False
    steps_used: int = 0


def _utc_now_iso() -> str:
    """返回 Python 3.10+ 兼容的 UTC ISO 时间字符串。"""
    return datetime.now(timezone.utc).isoformat()


def _payload_hash(sku: str, quantity: int, buyer: str) -> str:
    """计算业务参数摘要，防止同一幂等键或审批单被不同参数复用。"""
    canonical = json.dumps(
        {"sku": sku, "quantity": quantity, "buyer": buyer},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotentApprovalWorkflow:
    """带显式事务、持久化检查点与严格终态防线的采购审批工作流。"""

    def __init__(
        self,
        db_path: str = ":memory:",
        max_steps: int = 5,
        *,
        uri: bool = False,
        busy_timeout_ms: int = 5000,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps 必须大于等于 1")
        self.max_steps = max_steps
        self._lock = threading.Lock()
        # isolation_level=None 关闭隐式延迟事务，配合 BEGIN IMMEDIATE 串行化多连接写入。
        self.conn = sqlite3.connect(
            db_path, check_same_thread=False, isolation_level=None,
            uri=uri, timeout=busy_timeout_ms / 1000.0,
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        self._init_schema()

    @contextmanager
    def _write_tx(self) -> Iterator[None]:
        """持进程内锁并开启 SQLite BEGIN IMMEDIATE 写事务，异常时可靠回滚。"""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    def _init_schema(self) -> None:
        """初始化库存表、采购订单表（含幂等唯一约束）与检查点表。"""
        with self._write_tx():
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS inventory ("
                "sku TEXT PRIMARY KEY, stock INTEGER NOT NULL CHECK(stock >= 0), "
                "version INTEGER NOT NULL DEFAULT 1)"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS purchase_orders ("
                "order_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, "
                "payload_hash TEXT NOT NULL, sku TEXT NOT NULL, "
                "quantity INTEGER NOT NULL CHECK(quantity > 0), buyer TEXT NOT NULL, "
                "created_at TEXT NOT NULL)"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS checkpoints ("
                "thread_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL, "
                "payload_hash TEXT NOT NULL, sku TEXT NOT NULL, quantity INTEGER NOT NULL, "
                "buyer TEXT NOT NULL, expected_version INTEGER NOT NULL, status TEXT NOT NULL, "
                "order_id TEXT, steps_used INTEGER NOT NULL, updated_at TEXT NOT NULL)"
            )

    def close(self) -> None:
        """关闭数据库连接。"""
        with self._lock:
            self.conn.close()

    def _bump_step(self, current: int) -> int:
        """每次推进状态步数时统一校验硬上限。"""
        nxt = current + 1
        if nxt > self.max_steps:
            raise RuntimeError(f"超过状态机最大步数限制 ({self.max_steps})")
        return nxt

    def seed_inventory(self, sku: str, stock: int, *, overwrite: bool = False) -> None:
        """初始化某个 SKU 的库存；覆盖已有库存时递增版本号，防止旧审批检查点重新生效。"""
        if type(stock) is not int or stock < 0:
            raise ValueError("库存必须是非负整数")
        sql = (
            "INSERT INTO inventory (sku, stock, version) VALUES (?, ?, 1) "
            "ON CONFLICT(sku) DO UPDATE SET stock = excluded.stock, version = inventory.version + 1"
            if overwrite
            else "INSERT OR IGNORE INTO inventory (sku, stock, version) VALUES (?, ?, 1)"
        )
        with self._write_tx():
            self.conn.execute(sql, (sku, stock))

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
        """模拟审批挂起期间外部系统修改库存并递增版本号。"""
        with self._write_tx():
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
        """第 1 阶段：校验库存并落检查点暂停；禁止覆盖已有 thread_id 的待审参数。"""
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("采购数量必须是大于 0 的整数")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("高危写操作必须携带非空字符串幂等键")

        steps = self._bump_step(0)
        req_hash = _payload_hash(sku, quantity, buyer)
        tid = thread_id or f"thr-{uuid.uuid4().hex[:8]}"
        now = _utc_now_iso()

        with self._write_tx():
            existing_cp = self.conn.execute(
                "SELECT * FROM checkpoints WHERE thread_id = ?",
                (tid,),
            ).fetchone()
            if existing_cp is not None:
                if (
                    str(existing_cp["idempotency_key"]) != idempotency_key
                    or str(existing_cp["payload_hash"]) != req_hash
                ):
                    raise ValueError(f"检查点 {tid} 已存在且参数不同，禁止覆盖待审批内容")
                return RunResult(
                    thread_id=tid,
                    status=str(existing_cp["status"]),
                    order_id=existing_cp["order_id"],
                    replayed=True,
                    message=f"检查点 {tid} 已存在，直接返回原状态（{existing_cp['status']}）。",
                    steps_used=int(existing_cp["steps_used"]),
                )

            inv = self.conn.execute(
                "SELECT stock, version FROM inventory WHERE sku = ?",
                (sku,),
            ).fetchone()
            if inv is None:
                raise KeyError(f"SKU 不存在: {sku}")
            stock, version = int(inv["stock"]), int(inv["version"])
            if stock < quantity:
                raise ValueError(f"库存不足：当前 {stock}，请求 {quantity}")

            steps = self._bump_step(steps)
            self.conn.execute(
                "INSERT INTO checkpoints "
                "(thread_id, idempotency_key, payload_hash, sku, quantity, buyer, "
                "expected_version, status, order_id, steps_used, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'waiting_approval', NULL, ?, ?)",
                (tid, idempotency_key, req_hash, sku, quantity, buyer, version, steps, now),
            )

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
        """第 2 阶段：在显式 BEGIN IMMEDIATE 事务内严守类型、状态转换、版本复核与幂等落库。"""
        if type(approved) is not bool:
            raise TypeError("approved 必须为严格的布尔值 True 或 False")
        now = _utc_now_iso()
        with self._write_tx():
            return self._resume_in_tx(thread_id=thread_id, approved=approved, now=now)

    def replay_order_by_key(
        self,
        idempotency_key: str,
        sku: str,
        quantity: int,
        buyer: str,
    ) -> RunResult:
        """仅查询并校验已审批提交的幂等记录，严禁绕过审批直接创建新订单。"""
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("采购数量必须是大于 0 的整数")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key 不能为空")
        req_hash = _payload_hash(sku, quantity, buyer)
        with self._lock:
            row = self.conn.execute(
                "SELECT order_id, payload_hash FROM purchase_orders WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is None:
                raise LookupError(f"未找到幂等键 {idempotency_key!r} 对应的已审批订单，请先走审批流程")
            if str(row["payload_hash"]) != req_hash:
                raise ValueError(f"幂等键冲突：{idempotency_key} 已绑定其他业务参数，拒绝复用")
            return RunResult(
                thread_id="idempotency-replay",
                status="committed",
                order_id=str(row["order_id"]),
                replayed=True,
                message=f"命中已落库幂等记录，直接返回原订单 {row['order_id']}，未重复扣库存。",
                steps_used=0,
            )

    def _resume_in_tx(self, *, thread_id: str, approved: bool, now: str) -> RunResult:
        """在已持有的 BEGIN IMMEDIATE 事务中完成状态机终态校验与条件更新提交。"""
        cp = self.conn.execute(
            "SELECT * FROM checkpoints WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        if cp is None:
            raise KeyError(f"检查点不存在: {thread_id}")

        status = str(cp["status"])
        if status == "committed":
            if not approved:
                raise ValueError(f"检查点 {thread_id} 已提交订单 {cp['order_id']}，不可改为驳回")
            return RunResult(
                thread_id=thread_id, status="committed", order_id=str(cp["order_id"]),
                replayed=True, steps_used=int(cp["steps_used"]),
                message=f"命中幂等检查点，直接返回已有订单 {cp['order_id']}，未重复扣库存。",
            )
        if status == "rejected":
            if approved:
                raise ValueError(f"检查点 {thread_id} 已被驳回，不可重新审批下单")
            return RunResult(
                thread_id=thread_id,
                status="rejected",
                replayed=True,
                message="该审批单已处于驳回终态。",
                steps_used=int(cp["steps_used"]),
            )
        if status != "waiting_approval":
            raise ValueError(f"检查点 {thread_id} 处于终态 {status}，请重新发起审批")

        steps = self._bump_step(int(cp["steps_used"]))
        if not approved:
            self.conn.execute(
                "UPDATE checkpoints SET status = 'rejected', steps_used = ?, updated_at = ? WHERE thread_id = ?",
                (steps, now, thread_id),
            )
            return RunResult(
                thread_id=thread_id,
                status="rejected",
                message="审批已驳回，未产生任何业务写库操作。",
                steps_used=steps,
            )

        idempotency_key, req_hash = str(cp["idempotency_key"]), str(cp["payload_hash"])
        sku, quantity, buyer = str(cp["sku"]), int(cp["quantity"]), str(cp["buyer"])
        expected_version = int(cp["expected_version"])

        existing = self.conn.execute(
            "SELECT order_id, payload_hash FROM purchase_orders WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            if str(existing["payload_hash"]) != req_hash:
                raise ValueError(f"幂等键冲突：{idempotency_key} 已绑定其他业务参数，拒绝复用")
            self.conn.execute(
                "UPDATE checkpoints SET status = 'committed', order_id = ?, steps_used = ?, updated_at = ? "
                "WHERE thread_id = ?",
                (str(existing["order_id"]), steps, now, thread_id),
            )
            return RunResult(
                thread_id=thread_id,
                status="committed",
                order_id=str(existing["order_id"]),
                replayed=True,
                message=f"命中幂等记录，直接返回已有订单 {existing['order_id']}，未重复扣库存。",
                steps_used=steps,
            )

        # 条件 UPDATE 原子校验快照版本与库存余额，必须检查 rowcount == 1 才能落单
        cur = self.conn.execute(
            "UPDATE inventory SET stock = stock - ?, version = version + 1 "
            "WHERE sku = ? AND version = ? AND stock >= ?",
            (quantity, sku, expected_version, quantity),
        )
        if cur.rowcount != 1:
            inv = self.conn.execute("SELECT stock, version FROM inventory WHERE sku = ?", (sku,)).fetchone()
            if inv is None:
                raise KeyError(f"SKU 不存在: {sku}")
            if int(inv["version"]) != expected_version:
                self.conn.execute(
                    "UPDATE checkpoints SET status = 'aborted_stale', steps_used = ?, updated_at = ? WHERE thread_id = ?",
                    (steps, now, thread_id),
                )
                return RunResult(
                    thread_id=thread_id,
                    status="aborted_stale",
                    message=(
                        f"挂起期间库存快照已由 v{expected_version} 变为 v{inv['version']}，"
                        "拒绝沿用过期审批，请重新确认后再提交。"
                    ),
                    steps_used=steps,
                )
            raise ValueError(f"库存不足：当前 {inv['stock']}，请求 {quantity}")

        order_id = f"PO-{uuid.uuid4().hex[:8].upper()}"
        self.conn.execute(
            "INSERT INTO purchase_orders "
            "(order_id, idempotency_key, payload_hash, sku, quantity, buyer, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (order_id, idempotency_key, req_hash, sku, quantity, buyer, now),
        )
        self.conn.execute(
            "UPDATE checkpoints SET status = 'committed', order_id = ?, steps_used = ?, updated_at = ? WHERE thread_id = ?",
            (order_id, steps, now, thread_id),
        )
        return RunResult(
            thread_id=thread_id,
            status="committed",
            order_id=order_id,
            replayed=False,
            message=f"审批通过并完成单事务提交，订单号 {order_id}。",
            steps_used=steps,
        )
