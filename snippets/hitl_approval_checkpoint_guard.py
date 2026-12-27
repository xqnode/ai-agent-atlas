"""可直接复制的 HITL 代码层暂停审批、过期证据复核与单事务幂等守卫（兼容 Python 3.10+）。

真实上游参考：
- langchain-ai/langgraph PR #9315 / #9103 / #9406 / #10088（并行中断兄弟节点防重跑、多中断禁标量恢复、
  暂停信号不误报 tool-error、子图 drain 不绕过静态断点）
- openai/openai-agents-python PR #7023 / #6862（有待审批项时阻断上下文压缩、记录已投递结果摘要防恢复重放）
- pydantic/pydantic-ai PR #18518 / #19723 / #18446 / #17176（分支切换保留待审批、审批通过扣减工具预算、
  验证状态持久化不放内存字段、审计审批决策）
- vercel/ai PR #26514（单事务幂等防重与参数摘要校验）

与 ``starters/02-agent-hitl-idempotent/`` 互补定位：
- Starter 02 以具体采购下单业务演示 4 道防线；
- 本模块提供通用、可复用的 SQLite 持久化 HITL 检查点守卫，补齐多中断显式 ID 绑定、分支检查点隔离、
  整会话审批预算上限（按 ``thread_id`` 统计，防切分支绕过）、阻断压缩、审批人权限隔离、写锁内 TTL 校验、
  受限事务句柄防回调提前提交、防回调重入死锁与参数深隔离。
- 事务与投递边界说明：
  1. ``resume_approvals`` 按单个 ``approval_id`` 逐项开启独立 ``BEGIN IMMEDIATE`` 事务提交，非跨多条审批的整批原子回滚；
  2. ``collect_undelivered_results`` + ``mark_results_delivered`` 为单消费者至少一次（at-least-once）投递契约，
     接收端应按 ``approval_id`` / ``result_digest`` 去重，多消费者场景需额外引入领取租约（claim/lease）。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

ALLOWED_HUMAN_ROLES: frozenset[str] = frozenset({"human", "reviewer", "admin", "operator"})
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"committed", "rejected", "aborted_stale", "aborted_expired", "aborted_budget_exceeded"}
)
_TX_CONTROL_SQL_RE = re.compile(
    r"^\s*(?:BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE|DETACH)\b",
    re.IGNORECASE,
)


def _canonical_json(obj: Any) -> str:
    """序列化规范 JSON（禁止 NaN/Infinity），用于参数与证据摘要计算。"""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha256_json(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _require_non_empty_str(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须为非空字符串")
    if value != value.strip():
        raise ValueError(f"{name} 不允许包含首尾空白字符")
    return value


class ScopedTxConnection:
    """受限事务操作视图：仅允许回调执行 SQL，禁止 commit/rollback/with/executescript 破坏外层单事务。"""

    __slots__ = ("_conn",)

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def _guard_sql(self, sql: str) -> None:
        if not isinstance(sql, str):
            raise TypeError("SQL 必须为字符串")
        if _TX_CONTROL_SQL_RE.match(sql):
            raise PermissionError("禁止在审批事务回调内手动执行 BEGIN/COMMIT/ROLLBACK 等事务控制语句")

    def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
        self._guard_sql(sql)
        return self._conn.execute(sql, parameters)

    def executemany(self, sql: str, seq_of_parameters: Any) -> sqlite3.Cursor:
        self._guard_sql(sql)
        return self._conn.executemany(sql, seq_of_parameters)

    def __enter__(self) -> Any:
        raise TypeError("禁止在审批事务回调内使用 with conn 上下文管理器提前提交外层事务")

    def __exit__(self, *_args: Any) -> None:
        return None


@dataclass(frozen=True)
class EvidenceSnapshot:
    """审批前捕获的业务现场证据快照（版本号 + 关键字段规范摘要）。"""

    version: int
    fields: dict[str, Any]

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version < 0:
            raise ValueError("evidence.version 必须为非负整数")
        if not isinstance(self.fields, dict):
            raise TypeError("evidence.fields 必须为 dict")
        # 构造阶段即校验可规范化序列化，拦截 NaN/Infinity 等脏值
        _canonical_json(self.fields)

    def digest(self) -> str:
        return _sha256_json(self.fields)


@dataclass(frozen=True)
class ApprovalRequest:
    """高危写操作进入人工审批前的冻结申请单。"""

    approval_id: str
    tool_name: str
    payload: dict[str, Any]
    idempotency_key: str
    evidence: EvidenceSnapshot
    requester_id: str
    ttl_seconds: float = 3600.0

    def __post_init__(self) -> None:
        _require_non_empty_str("approval_id", self.approval_id)
        _require_non_empty_str("tool_name", self.tool_name)
        _require_non_empty_str("idempotency_key", self.idempotency_key)
        _require_non_empty_str("requester_id", self.requester_id)
        if not isinstance(self.payload, dict):
            raise TypeError("payload 必须为 dict")
        _canonical_json(self.payload)
        if not isinstance(self.evidence, EvidenceSnapshot):
            raise TypeError("evidence 必须为 EvidenceSnapshot")
        if isinstance(self.ttl_seconds, bool) or not isinstance(self.ttl_seconds, (int, float)):
            raise TypeError("ttl_seconds 必须为正数")
        if not math.isfinite(self.ttl_seconds) or self.ttl_seconds <= 0:
            raise ValueError("ttl_seconds 必须是大于 0 的有限数字")


@dataclass(frozen=True)
class ApprovalPauseEvent:
    """结构化暂停信号：明确区分「等待人工审批」与「工具执行报错」（对齐 LangGraph #9406）。"""

    thread_id: str
    branch_id: str
    pending_approval_ids: tuple[str, ...]
    kind: str = "approval_interrupt"
    is_tool_error: bool = False


@dataclass(frozen=True)
class ApprovalDecision:
    """人工审批指令：必须显式绑定 approval_id、审批人身份与严格布尔值。"""

    approval_id: str
    approved: bool
    approver_id: str
    approver_role: str = "human"
    reason: str = ""

    def __post_init__(self) -> None:
        _require_non_empty_str("approval_id", self.approval_id)
        if type(self.approved) is not bool:
            raise TypeError("approved 必须为严格布尔值 True 或 False")
        _require_non_empty_str("approver_id", self.approver_id)
        _require_non_empty_str("approver_role", self.approver_role)


@dataclass(frozen=True)
class ResumeOutcome:
    """单条审批恢复结果。"""

    approval_id: str
    status: str  # "committed" | "rejected" | "aborted_stale" | "aborted_expired" | "aborted_budget_exceeded"
    idempotency_key: str
    replayed: bool
    result: Any = None
    result_digest: str | None = None
    message: str = ""


EvidenceVerifier = Callable[[dict[str, Any], ScopedTxConnection], EvidenceSnapshot]
TransactionalExecutor = Callable[[ScopedTxConnection, dict[str, Any], str], Any]


class HitlApprovalCheckpointGuard:
    """带显式事务、多中断绑定、过期证据复核与单事务幂等账本的 HITL 持久化守卫。"""

    def __init__(
        self,
        db_path: str = ":memory:",
        *,
        max_approved_calls: int = 10,
        require_distinct_approver: bool = True,
        allow_cross_scope_idempotency_replay: bool = False,
        allowed_approver_roles: frozenset[str] = ALLOWED_HUMAN_ROLES,
        clock: Callable[[], float] = time.time,
        uri: bool = False,
        busy_timeout_ms: int = 5000,
    ) -> None:
        if type(max_approved_calls) is not int or max_approved_calls < 1:
            raise ValueError("max_approved_calls 必须为大于等于 1 的整数")
        self.max_approved_calls = max_approved_calls
        self.require_distinct_approver = require_distinct_approver
        self.allow_cross_scope_idempotency_replay = allow_cross_scope_idempotency_replay
        self.allowed_approver_roles = frozenset(r.lower() for r in allowed_approver_roles)
        self._clock = clock
        # RLock 支持回调内同线程只读查询，同时通过 _tx_owner_tid 显式拦截嵌套写事务与中途 close()
        self._lock = threading.RLock()
        self._tx_owner_tid: int | None = None
        self.conn = sqlite3.connect(
            db_path,
            check_same_thread=False,
            isolation_level=None,
            uri=uri,
            timeout=busy_timeout_ms / 1000.0,
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        self._init_schema()

    @contextmanager
    def _write_tx(self) -> Iterator[None]:
        current_tid = threading.get_ident()
        with self._lock:
            if self._tx_owner_tid == current_tid:
                raise RuntimeError("禁止在审批事务回调内嵌套开启写事务")
            self._tx_owner_tid = current_tid
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
            finally:
                self._tx_owner_tid = None

    def _init_schema(self) -> None:
        with self._write_tx():
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS approval_checkpoints ("
                "approval_id TEXT PRIMARY KEY, "
                "thread_id TEXT NOT NULL, "
                "branch_id TEXT NOT NULL, "
                "tool_name TEXT NOT NULL, "
                "idempotency_key TEXT NOT NULL, "
                "payload_json TEXT NOT NULL, "
                "payload_hash TEXT NOT NULL, "
                "evidence_version INTEGER NOT NULL, "
                "evidence_digest TEXT NOT NULL, "
                "evidence_json TEXT NOT NULL, "
                "requester_id TEXT NOT NULL, "
                "status TEXT NOT NULL, "
                "approver_id TEXT, "
                "approver_role TEXT, "
                "decision_reason TEXT, "
                "result_json TEXT, "
                "result_digest TEXT, "
                "delivered INTEGER NOT NULL DEFAULT 0, "
                "created_at_ts REAL NOT NULL, "
                "expires_at_ts REAL NOT NULL, "
                "updated_at_ts REAL NOT NULL)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_hitl_thread_branch "
                "ON approval_checkpoints (thread_id, branch_id, status)"
            )
            # 审批执行预算按整会话 thread_id 绑定，防止新建分支绕过会话总额度上限
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS thread_budgets ("
                "thread_id TEXT PRIMARY KEY, "
                "approved_calls_used INTEGER NOT NULL DEFAULT 0)"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS idempotency_ledger ("
                "idempotency_key TEXT PRIMARY KEY, "
                "thread_id TEXT NOT NULL, "
                "branch_id TEXT NOT NULL, "
                "tool_name TEXT NOT NULL, "
                "payload_hash TEXT NOT NULL, "
                "approval_id TEXT NOT NULL, "
                "result_json TEXT NOT NULL, "
                "result_digest TEXT NOT NULL, "
                "created_at_ts REAL NOT NULL)"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS approval_audit_log ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "approval_id TEXT NOT NULL, "
                "thread_id TEXT NOT NULL, "
                "branch_id TEXT NOT NULL, "
                "event_type TEXT NOT NULL, "
                "actor_id TEXT NOT NULL, "
                "actor_role TEXT NOT NULL, "
                "detail_json TEXT NOT NULL, "
                "ts REAL NOT NULL)"
            )

    def close(self) -> None:
        current_tid = threading.get_ident()
        with self._lock:
            if self._tx_owner_tid == current_tid:
                raise RuntimeError("禁止在审批事务回调内关闭数据库连接")
            self.conn.close()

    def _record_audit_in_tx(
        self,
        *,
        approval_id: str,
        thread_id: str,
        branch_id: str,
        event_type: str,
        actor_id: str,
        actor_role: str,
        detail: dict[str, Any],
        ts: float,
    ) -> None:
        self.conn.execute(
            "INSERT INTO approval_audit_log "
            "(approval_id, thread_id, branch_id, event_type, actor_id, actor_role, detail_json, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (approval_id, thread_id, branch_id, event_type, actor_id, actor_role, _canonical_json(detail), ts),
        )

    def pause_for_approvals(
        self,
        thread_id: str,
        requests: Sequence[ApprovalRequest],
        *,
        branch_id: str = "main",
    ) -> ApprovalPauseEvent:
        """阶段 1：将一批高危写操作原子落入检查点并挂起，审批前绝不执行副作用。"""
        tid = _require_non_empty_str("thread_id", thread_id)
        bid = _require_non_empty_str("branch_id", branch_id)
        if not requests:
            raise ValueError("requests 不能为空")

        seen_ids: set[str] = set()
        seen_keys: dict[str, tuple[str, str]] = {}
        for req in requests:
            if not isinstance(req, ApprovalRequest):
                raise TypeError("requests 元素必须为 ApprovalRequest")
            if req.approval_id in seen_ids:
                raise ValueError(f"同批请求存在重复 approval_id: {req.approval_id}")
            seen_ids.add(req.approval_id)
            p_hash = _sha256_json(req.payload)
            if req.idempotency_key in seen_keys and seen_keys[req.idempotency_key] != (req.tool_name, p_hash):
                raise ValueError(f"同批请求中幂等键 {req.idempotency_key!r} 绑定了不同工具或参数")
            seen_keys[req.idempotency_key] = (req.tool_name, p_hash)

        pending_ids: list[str] = []
        with self._write_tx():
            # 在成功持有写锁后再读取时钟，防止等锁耗时吞掉审批有效期
            now = float(self._clock())
            for req in requests:
                payload_json = _canonical_json(req.payload)
                payload_hash = _sha256_json(req.payload)
                ev_json = _canonical_json(req.evidence.fields)
                ev_digest = req.evidence.digest()
                existing = self.conn.execute(
                    "SELECT * FROM approval_checkpoints WHERE approval_id = ?",
                    (req.approval_id,),
                ).fetchone()
                if existing is not None:
                    if (
                        str(existing["thread_id"]) != tid
                        or str(existing["branch_id"]) != bid
                        or str(existing["tool_name"]) != req.tool_name
                        or str(existing["idempotency_key"]) != req.idempotency_key
                        or str(existing["payload_hash"]) != payload_hash
                        or int(existing["evidence_version"]) != req.evidence.version
                        or str(existing["evidence_digest"]) != ev_digest
                        or str(existing["requester_id"]) != req.requester_id
                    ):
                        raise ValueError(f"检查点 {req.approval_id!r} 已存在且内容不同，禁止覆盖待审批参数")
                    if str(existing["status"]) == "waiting_approval":
                        pending_ids.append(req.approval_id)
                    continue

                self.conn.execute(
                    "INSERT INTO approval_checkpoints "
                    "(approval_id, thread_id, branch_id, tool_name, idempotency_key, "
                    "payload_json, payload_hash, evidence_version, evidence_digest, evidence_json, "
                    "requester_id, status, created_at_ts, expires_at_ts, updated_at_ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting_approval', ?, ?, ?)",
                    (
                        req.approval_id,
                        tid,
                        bid,
                        req.tool_name,
                        req.idempotency_key,
                        payload_json,
                        payload_hash,
                        req.evidence.version,
                        ev_digest,
                        ev_json,
                        req.requester_id,
                        now,
                        now + float(req.ttl_seconds),
                        now,
                    ),
                )
                self._record_audit_in_tx(
                    approval_id=req.approval_id,
                    thread_id=tid,
                    branch_id=bid,
                    event_type="paused",
                    actor_id=req.requester_id,
                    actor_role="requester",
                    detail={"tool_name": req.tool_name, "evidence_version": req.evidence.version},
                    ts=now,
                )
                pending_ids.append(req.approval_id)

        return ApprovalPauseEvent(
            thread_id=tid,
            branch_id=bid,
            pending_approval_ids=tuple(pending_ids),
        )

    def get_pending_approvals(self, thread_id: str, *, branch_id: str = "main") -> list[dict[str, Any]]:
        """仅返回仍处于 waiting_approval 的待审项，绝不把已答复项继续报告为待审（对齐 LangGraph #9103）。"""
        tid = _require_non_empty_str("thread_id", thread_id)
        bid = _require_non_empty_str("branch_id", branch_id)
        with self._lock:
            rows = self.conn.execute(
                "SELECT approval_id, tool_name, idempotency_key, payload_json, "
                "evidence_version, evidence_digest, requester_id, expires_at_ts "
                "FROM approval_checkpoints "
                "WHERE thread_id = ? AND branch_id = ? AND status = 'waiting_approval' "
                "ORDER BY created_at_ts ASC, approval_id ASC",
                (tid, bid),
            ).fetchall()
            return [
                {
                    "approval_id": str(r["approval_id"]),
                    "tool_name": str(r["tool_name"]),
                    "idempotency_key": str(r["idempotency_key"]),
                    "payload": json.loads(str(r["payload_json"])),
                    "evidence_version": int(r["evidence_version"]),
                    "evidence_digest": str(r["evidence_digest"]),
                    "requester_id": str(r["requester_id"]),
                    "expires_at_ts": float(r["expires_at_ts"]),
                }
                for r in rows
            ]

    def can_compact_history(self, thread_id: str, *, branch_id: str = "main") -> bool:
        """若当前分支仍有待审批调用，必须阻断历史压缩防孤立调用（对齐 openai-agents-python #7023）。"""
        return len(self.get_pending_approvals(thread_id, branch_id=branch_id)) == 0

    def resume_approvals(
        self,
        thread_id: str,
        decisions: Mapping[str, ApprovalDecision],
        *,
        branch_id: str = "main",
        evidence_verifier: EvidenceVerifier,
        transactional_executor: TransactionalExecutor,
    ) -> list[ResumeOutcome]:
        """阶段 2：按 approval_id 逐项在独立 BEGIN IMMEDIATE 事务中完成权限/TTL/预算/证据复核与幂等写库。"""
        tid = _require_non_empty_str("thread_id", thread_id)
        bid = _require_non_empty_str("branch_id", branch_id)
        if not isinstance(decisions, Mapping) or not decisions:
            raise TypeError("decisions 必须是非空的 {approval_id: ApprovalDecision} 映射，禁止裸标量恢复")

        ordered_items: list[tuple[str, ApprovalDecision]] = []
        for key_id, dec in decisions.items():
            if not isinstance(dec, ApprovalDecision):
                raise TypeError(f"decisions[{key_id!r}] 必须为 ApprovalDecision")
            if key_id != dec.approval_id:
                raise ValueError(f"映射键 {key_id!r} 与 ApprovalDecision.approval_id={dec.approval_id!r} 不一致")
            role_low = dec.approver_role.strip().lower()
            if role_low not in self.allowed_approver_roles:
                raise PermissionError(f"审批角色 {dec.approver_role!r} 无人工审批权限")
            ordered_items.append((key_id, dec))

        outcomes: list[ResumeOutcome] = []
        for approval_id, decision in ordered_items:
            with self._write_tx():
                # 关键防线：必须在获得写锁后读取时钟，避免等锁期间过期仍放行
                now = float(self._clock())
                outcomes.append(
                    self._resume_single_in_tx(
                        thread_id=tid,
                        branch_id=bid,
                        approval_id=approval_id,
                        decision=decision,
                        evidence_verifier=evidence_verifier,
                        transactional_executor=transactional_executor,
                        now=now,
                    )
                )
        return outcomes

    def _resume_single_in_tx(
        self,
        *,
        thread_id: str,
        branch_id: str,
        approval_id: str,
        decision: ApprovalDecision,
        evidence_verifier: EvidenceVerifier,
        transactional_executor: TransactionalExecutor,
        now: float,
    ) -> ResumeOutcome:
        row = self.conn.execute(
            "SELECT * FROM approval_checkpoints WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"审批检查点不存在: {approval_id}")
        if str(row["thread_id"]) != thread_id or str(row["branch_id"]) != branch_id:
            raise ValueError(f"审批检查点 {approval_id!r} 不属于当前会话分支 ({thread_id}, {branch_id})")

        status = str(row["status"])
        idem_key = str(row["idempotency_key"])
        payload_hash = str(row["payload_hash"])

        # 终态严防倒流；已提交兄弟节点再次触达时只回放结果，绝不重跑副作用（对齐 LangGraph #9315）
        if status == "committed":
            if not decision.approved:
                raise ValueError(f"审批单 {approval_id!r} 已提交，不可改为驳回")
            saved_result = json.loads(str(row["result_json"])) if row["result_json"] is not None else None
            return ResumeOutcome(
                approval_id=approval_id,
                status="committed",
                idempotency_key=idem_key,
                replayed=True,
                result=saved_result,
                result_digest=row["result_digest"],
                message="命中已提交检查点，直接回放结果且未重跑副作用。",
            )
        if status == "rejected":
            if decision.approved:
                raise ValueError(f"审批单 {approval_id!r} 已驳回，不可重新审批提交")
            return ResumeOutcome(
                approval_id=approval_id,
                status="rejected",
                idempotency_key=idem_key,
                replayed=True,
                message="审批单已处于驳回终态。",
            )
        if status in TERMINAL_STATUSES:
            raise ValueError(f"审批单 {approval_id!r} 已处于终态 {status}，请基于最新现场重新发起审批")

        requester_id = str(row["requester_id"])
        if decision.approved and self.require_distinct_approver and decision.approver_id == requester_id:
            raise PermissionError(f"高危操作禁止自审：申请人 {requester_id!r} 不能批准自己的请求")

        if not decision.approved:
            self.conn.execute(
                "UPDATE approval_checkpoints "
                "SET status = 'rejected', approver_id = ?, approver_role = ?, decision_reason = ?, updated_at_ts = ? "
                "WHERE approval_id = ?",
                (decision.approver_id, decision.approver_role, decision.reason, now, approval_id),
            )
            self._record_audit_in_tx(
                approval_id=approval_id,
                thread_id=thread_id,
                branch_id=branch_id,
                event_type="rejected",
                actor_id=decision.approver_id,
                actor_role=decision.approver_role,
                detail={"reason": decision.reason},
                ts=now,
            )
            return ResumeOutcome(
                approval_id=approval_id,
                status="rejected",
                idempotency_key=idem_key,
                replayed=False,
                message="人工审批已驳回，未执行写操作且未扣减审批预算。",
            )

        # 1. TTL 过期检查（写锁内实测时间，now >= expires_at_ts 即判过期）
        if now >= float(row["expires_at_ts"]):
            self.conn.execute(
                "UPDATE approval_checkpoints "
                "SET status = 'aborted_expired', approver_id = ?, approver_role = ?, decision_reason = ?, updated_at_ts = ? "
                "WHERE approval_id = ?",
                (decision.approver_id, decision.approver_role, decision.reason, now, approval_id),
            )
            self._record_audit_in_tx(
                approval_id=approval_id,
                thread_id=thread_id,
                branch_id=branch_id,
                event_type="aborted_expired",
                actor_id=decision.approver_id,
                actor_role=decision.approver_role,
                detail={"expires_at_ts": float(row["expires_at_ts"]), "now": now},
                ts=now,
            )
            return ResumeOutcome(
                approval_id=approval_id,
                status="aborted_expired",
                idempotency_key=idem_key,
                replayed=False,
                message="审批已超过有效期，已中止执行。",
            )

        # 2. 核对全局幂等账本：保留唯一防重，但默认禁止跨会话/跨分支窃取回放结果
        existing_ledger = self.conn.execute(
            "SELECT thread_id, branch_id, tool_name, payload_hash, result_json, result_digest "
            "FROM idempotency_ledger WHERE idempotency_key = ?",
            (idem_key,),
        ).fetchone()
        if existing_ledger is not None:
            if (
                str(existing_ledger["tool_name"]) != str(row["tool_name"])
                or str(existing_ledger["payload_hash"]) != payload_hash
            ):
                raise ValueError(f"幂等键 {idem_key!r} 已绑定不同工具或业务参数，拒绝复用")
            same_scope = (
                str(existing_ledger["thread_id"]) == thread_id
                and str(existing_ledger["branch_id"]) == branch_id
            )
            if not same_scope and not self.allow_cross_scope_idempotency_replay:
                raise PermissionError(
                    f"幂等键 {idem_key!r} 归属于其他会话分支，默认禁止跨分支回放执行结果"
                )
            saved_json = str(existing_ledger["result_json"])
            saved_digest = str(existing_ledger["result_digest"])
            self.conn.execute(
                "UPDATE approval_checkpoints "
                "SET status = 'committed', approver_id = ?, approver_role = ?, decision_reason = ?, "
                "result_json = ?, result_digest = ?, updated_at_ts = ? "
                "WHERE approval_id = ?",
                (decision.approver_id, decision.approver_role, decision.reason, saved_json, saved_digest, now, approval_id),
            )
            self._record_audit_in_tx(
                approval_id=approval_id,
                thread_id=thread_id,
                branch_id=branch_id,
                event_type="replayed_idempotent",
                actor_id=decision.approver_id,
                actor_role=decision.approver_role,
                detail={"idempotency_key": idem_key},
                ts=now,
            )
            return ResumeOutcome(
                approval_id=approval_id,
                status="committed",
                idempotency_key=idem_key,
                replayed=True,
                result=json.loads(saved_json),
                result_digest=saved_digest,
                message="命中单事务幂等账本，返回原执行结果且未重复写库。",
            )

        # 3. 整会话审批预算硬上限校验（按 thread_id 绑定，防新建分支绕过；对齐 pydantic-ai #19723）
        budget_row = self.conn.execute(
            "SELECT approved_calls_used FROM thread_budgets WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        used_calls = int(budget_row["approved_calls_used"]) if budget_row is not None else 0
        if used_calls >= self.max_approved_calls:
            self.conn.execute(
                "UPDATE approval_checkpoints "
                "SET status = 'aborted_budget_exceeded', approver_id = ?, approver_role = ?, "
                "decision_reason = ?, updated_at_ts = ? WHERE approval_id = ?",
                (decision.approver_id, decision.approver_role, decision.reason, now, approval_id),
            )
            self._record_audit_in_tx(
                approval_id=approval_id,
                thread_id=thread_id,
                branch_id=branch_id,
                event_type="aborted_budget_exceeded",
                actor_id=decision.approver_id,
                actor_role=decision.approver_role,
                detail={"used": used_calls, "limit": self.max_approved_calls},
                ts=now,
            )
            return ResumeOutcome(
                approval_id=approval_id,
                status="aborted_budget_exceeded",
                idempotency_key=idem_key,
                replayed=False,
                message=f"已达当前会话审批执行上限 ({self.max_approved_calls})，拒绝执行副作用。",
            )

        # 4. 过期证据复核：向回调仅暴露受限事务句柄 ScopedTxConnection，参数独立反序列化防篡改
        tx_conn = ScopedTxConnection(self.conn)
        frozen_payload_json = str(row["payload_json"])
        expected_version = int(row["evidence_version"])
        expected_digest = str(row["evidence_digest"])
        checkpoint_view = {
            "approval_id": approval_id,
            "thread_id": thread_id,
            "branch_id": branch_id,
            "tool_name": str(row["tool_name"]),
            "payload": json.loads(frozen_payload_json),
            "evidence_version": expected_version,
            "evidence_digest": expected_digest,
            "evidence_fields": json.loads(str(row["evidence_json"])),
        }
        live_evidence = evidence_verifier(checkpoint_view, tx_conn)
        if not self.conn.in_transaction:
            raise RuntimeError("事务完整性被破坏：证据校验回调意外结束了外层事务")
        if not isinstance(live_evidence, EvidenceSnapshot):
            raise TypeError("evidence_verifier 必须返回 EvidenceSnapshot")
        if live_evidence.version != expected_version or live_evidence.digest() != expected_digest:
            self.conn.execute(
                "UPDATE approval_checkpoints "
                "SET status = 'aborted_stale', approver_id = ?, approver_role = ?, decision_reason = ?, updated_at_ts = ? "
                "WHERE approval_id = ?",
                (decision.approver_id, decision.approver_role, decision.reason, now, approval_id),
            )
            self._record_audit_in_tx(
                approval_id=approval_id,
                thread_id=thread_id,
                branch_id=branch_id,
                event_type="aborted_stale",
                actor_id=decision.approver_id,
                actor_role=decision.approver_role,
                detail={
                    "expected_version": expected_version,
                    "live_version": live_evidence.version,
                    "digest_changed": live_evidence.digest() != expected_digest,
                },
                ts=now,
            )
            return ResumeOutcome(
                approval_id=approval_id,
                status="aborted_stale",
                idempotency_key=idem_key,
                replayed=False,
                message=(
                    f"挂起期间业务现场已漂移（期望版本 v{expected_version}，当前 v{live_evidence.version}），"
                    "拒绝沿用过期审批。"
                ),
            )

        # 5. 从冻结 JSON 重新构建执行参数并复核摘要，在同一事务内写业务表、幂等账本、预算与检查点终态
        exec_payload = json.loads(frozen_payload_json)
        if _sha256_json(exec_payload) != payload_hash:
            raise ValueError(f"审批单 {approval_id!r} 冻结参数摘要校验失败")
        result = transactional_executor(tx_conn, exec_payload, idem_key)
        if not self.conn.in_transaction:
            raise RuntimeError("事务完整性被破坏：执行回调意外结束了外层事务")
        result_json = _canonical_json(result)
        result_digest = hashlib.sha256(result_json.encode("utf-8")).hexdigest()
        self.conn.execute(
            "INSERT INTO idempotency_ledger "
            "(idempotency_key, thread_id, branch_id, tool_name, payload_hash, approval_id, result_json, result_digest, created_at_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (idem_key, thread_id, branch_id, str(row["tool_name"]), payload_hash, approval_id, result_json, result_digest, now),
        )
        self.conn.execute(
            "INSERT INTO thread_budgets (thread_id, approved_calls_used) VALUES (?, 1) "
            "ON CONFLICT(thread_id) DO UPDATE SET approved_calls_used = approved_calls_used + 1",
            (thread_id,),
        )
        self.conn.execute(
            "UPDATE approval_checkpoints "
            "SET status = 'committed', approver_id = ?, approver_role = ?, decision_reason = ?, "
            "result_json = ?, result_digest = ?, updated_at_ts = ? "
            "WHERE approval_id = ?",
            (decision.approver_id, decision.approver_role, decision.reason, result_json, result_digest, now, approval_id),
        )
        self._record_audit_in_tx(
            approval_id=approval_id,
            thread_id=thread_id,
            branch_id=branch_id,
            event_type="committed",
            actor_id=decision.approver_id,
            actor_role=decision.approver_role,
            detail={"idempotency_key": idem_key, "result_digest": result_digest},
            ts=now,
        )
        return ResumeOutcome(
            approval_id=approval_id,
            status="committed",
            idempotency_key=idem_key,
            replayed=False,
            result=result,
            result_digest=result_digest,
            message="证据复核通过并完成单事务幂等提交。",
        )

    def collect_undelivered_results(
        self,
        thread_id: str,
        *,
        branch_id: str = "main",
    ) -> list[dict[str, Any]]:
        """取出尚未回传给模型的终态审批结果（单消费者至少一次语义，接收端按 approval_id 去重）。"""
        tid = _require_non_empty_str("thread_id", thread_id)
        bid = _require_non_empty_str("branch_id", branch_id)
        with self._lock:
            rows = self.conn.execute(
                "SELECT approval_id, tool_name, status, result_json, result_digest "
                "FROM approval_checkpoints "
                "WHERE thread_id = ? AND branch_id = ? AND status != 'waiting_approval' AND delivered = 0 "
                "ORDER BY updated_at_ts ASC, approval_id ASC",
                (tid, bid),
            ).fetchall()
            return [
                {
                    "approval_id": str(r["approval_id"]),
                    "tool_name": str(r["tool_name"]),
                    "status": str(r["status"]),
                    "result": json.loads(str(r["result_json"])) if r["result_json"] is not None else None,
                    "result_digest": r["result_digest"],
                }
                for r in rows
            ]

    def mark_results_delivered(
        self,
        thread_id: str,
        approval_ids: Sequence[str],
        *,
        branch_id: str = "main",
    ) -> int:
        """在模型成功接收终态结果后按会话与分支标记已投递；禁止传入裸字符串或提前标记待审记录。"""
        tid = _require_non_empty_str("thread_id", thread_id)
        bid = _require_non_empty_str("branch_id", branch_id)
        if isinstance(approval_ids, (str, bytes, bytearray)):
            raise TypeError("approval_ids 必须是审批 ID 列表或集合，禁止传入单个字符串或字节串")
        if not approval_ids:
            return 0
        cleaned = [_require_non_empty_str("approval_id", aid) for aid in approval_ids]
        placeholders = ",".join("?" for _ in cleaned)
        with self._write_tx():
            cur = self.conn.execute(
                f"UPDATE approval_checkpoints SET delivered = 1 "
                f"WHERE thread_id = ? AND branch_id = ? AND status != 'waiting_approval' "
                f"AND delivered = 0 AND approval_id IN ({placeholders})",
                [tid, bid, *cleaned],
            )
            return int(cur.rowcount)

    def list_audit_log(self, thread_id: str) -> list[dict[str, Any]]:
        """返回按时间序排列的完整审批审计轨迹。"""
        tid = _require_non_empty_str("thread_id", thread_id)
        with self._lock:
            rows = self.conn.execute(
                "SELECT seq, approval_id, branch_id, event_type, actor_id, actor_role, detail_json, ts "
                "FROM approval_audit_log WHERE thread_id = ? ORDER BY seq ASC",
                (tid,),
            ).fetchall()
            return [
                {
                    "seq": int(r["seq"]),
                    "approval_id": str(r["approval_id"]),
                    "branch_id": str(r["branch_id"]),
                    "event_type": str(r["event_type"]),
                    "actor_id": str(r["actor_id"]),
                    "actor_role": str(r["actor_role"]),
                    "detail": json.loads(str(r["detail_json"])),
                    "ts": float(r["ts"]),
                }
                for r in rows
            ]


def _self_check() -> None:
    """直接运行本文件时执行最小自检：暂停阻断压缩 -> 多审批显式恢复 -> 过期证据拒单。"""
    guard = HitlApprovalCheckpointGuard(max_approved_calls=2)
    try:
        guard.conn.execute(
            "CREATE TABLE refunds (refund_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount_cents INTEGER NOT NULL)"
        )
        live_state = {"version": 1, "payable_cents": 19900}
        pause = guard.pause_for_approvals(
            "thr-1",
            [
                ApprovalRequest(
                    approval_id="apr-1",
                    tool_name="issue_refund",
                    payload={"order_id": "ORD-1", "amount_cents": 19900},
                    idempotency_key="refund:ORD-1:v1",
                    evidence=EvidenceSnapshot(version=1, fields={"payable_cents": 19900}),
                    requester_id="alice",
                ),
                ApprovalRequest(
                    approval_id="apr-2",
                    tool_name="issue_refund",
                    payload={"order_id": "ORD-2", "amount_cents": 9900},
                    idempotency_key="refund:ORD-2:v1",
                    evidence=EvidenceSnapshot(version=1, fields={"payable_cents": 19900}),
                    requester_id="alice",
                ),
            ],
        )
        assert not pause.is_tool_error and not guard.can_compact_history("thr-1")

        def verify_live(_cp: dict[str, Any], _conn: ScopedTxConnection) -> EvidenceSnapshot:
            return EvidenceSnapshot(version=live_state["version"], fields={"payable_cents": live_state["payable_cents"]})

        def exec_refund(conn: ScopedTxConnection, payload: dict[str, Any], key: str) -> dict[str, Any]:
            rid = f"RF-{payload['order_id']}"
            conn.execute(
                "INSERT INTO refunds (refund_id, order_id, amount_cents) VALUES (?, ?, ?)",
                (rid, payload["order_id"], payload["amount_cents"]),
            )
            return {"refund_id": rid, "key": key}

        out1 = guard.resume_approvals(
            "thr-1",
            {"apr-1": ApprovalDecision("apr-1", True, approver_id="bob")},
            evidence_verifier=verify_live,
            transactional_executor=exec_refund,
        )[0]
        # 挂起期间业务快照发生变更，第二笔审批必须因过期证据中止
        live_state["version"] = 2
        out2 = guard.resume_approvals(
            "thr-1",
            {"apr-2": ApprovalDecision("apr-2", True, approver_id="bob")},
            evidence_verifier=verify_live,
            transactional_executor=exec_refund,
        )[0]
        assert out1.status == "committed" and out2.status == "aborted_stale"
        assert guard.can_compact_history("thr-1")
        print(
            f"自检通过：apr-1={out1.status} | apr-2={out2.status} "
            f"| can_compact={guard.can_compact_history('thr-1')} | audits={len(guard.list_audit_log('thr-1'))}"
        )
    finally:
        guard.close()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _self_check()
