"""多智能体写库收口、并发冲突仲裁与高精度异步协调器（零第三方依赖）。

解决四类真实 Multi-Agent 并发写入与状态失控故障：
1. 多个子 Agent 直接并发改同一业务记录导致后者静默覆写前者，或无锁先查后写击穿容量/版本约束
   （对齐 bytedance/deer-flow PR #9466）—— 写库权限物理收口至主控/确定性服务，子 Agent 仅能向隔离草稿区
   提交只读 `WriteProposal`，由 `SingleWriterArbiter` 执行版本乐观锁 CAS 与字段级冲突检测；
2. 并行子图或子任务中断恢复后重跑已完成兄弟节点的副作用操作导致重复扣减/重复写库
   （对齐 langchain-ai/langgraph PR #9315 / #10088）—— 每份写提案绑定 `(tenant_id, idempotency_key)`
   与规范化载荷摘要，重复提交幂等重放，改参复用同一幂等键直接拦截；
3. 子 Agent 自行宣称「已审批」绕过高危人工确认，或跨租户资源误写 —— 强制按 `(tenant_id, resource_id)`
   物理隔离资源账本，高危提案拒绝子 Agent 自审并在审批落地前对正式表保持 0 写入；
4. 并行多子 Agent 协调器在 Windows Python 3.10/3.12 粗粒度事件循环时钟（15.625ms）下提前误判超时，
   或慢/卡死子 Agent 占满并发槽位、击穿父级共享预算（对齐 pydantic/pydantic-ai PR #19671）——
   统一基于高精度单调时钟 `time.perf_counter()` 控制单路与全局截止线，并发槽位严格绑定真实 Worker 生命周期，
   并支持无缝挂接第 04 章 `SharedUsageTracker` 上卷父级预算。

能力边界说明：
- 本模块采用进程内互斥锁与内存账本演示单点写库仲裁、版本 CAS 与幂等防重；多副本分布式部署时，
  需将资源版本 CAS、幂等键唯一索引与审批状态迁移到数据库事务（如 PostgreSQL `SELECT ... FOR UPDATE`
  或 `UPDATE ... WHERE version = :expected` + `UNIQUE(tenant_id, idempotency_key)`）；
- 异步取消属协作式机制，对吞掉 `CancelledError` 或同步阻塞事件循环的子任务仅能在宽限期满后托管残留并
  记入 `cleanup_errors`、保守返回 `succeeded=False`；强抢占隔离需使用独立子进程或容器沙箱。

直接运行内置自检：
    python snippets/multi_agent_write_arbiter.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import sys
import threading
import time
import types
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

CallerRole = Literal["worker", "subagent", "supervisor"]
CommitStatus = Literal[
    "committed",
    "waiting_approval",
    "conflict_stale_version",
    "conflict_field_overlap",
    "idempotency_conflict",
    "validation_failed",
    "not_found",
]
SubagentStatus = Literal["ok", "timed_out", "failed", "cancelled", "budget_denied", "invalid_output"]
ConflictPolicy = Literal["reject_overlap", "reject_any_shared_key"]

# 托管超时宽限后仍未退出的失控协程引用，避免 GC 告警且不阻塞主控返回
_ORPHAN_TASKS: set[asyncio.Task[Any]] = set()
MAX_PATCH_NODES = 2048
MAX_STATE_NODES = 4096


def _require_clean_id(value: object, label: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{label} 必须为不含首尾空白的非空精确字符串，当前值: {value!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{label} 禁止包含控制字符: {value!r}")
    return value


def _require_positive_int(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} 必须为正整数，当前值: {value!r}")
    return value


def _require_non_negative_int(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} 必须为非负整数，当前值: {value!r}")
    return value


def _require_positive_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} 必须为正有限实数，当前值: {value!r}")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} 超出有限浮点范围: {value!r}") from exc
    if not math.isfinite(out) or out <= 0.0:
        raise ValueError(f"{label} 必须为正有限数值，当前值: {value!r}")
    return out


def _require_non_negative_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} 必须为非负有限实数，当前值: {value!r}")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} 超出有限浮点范围: {value!r}") from exc
    if not math.isfinite(out) or out < 0.0:
        raise ValueError(f"{label} 必须为非负有限数值，当前值: {value!r}")
    return out


def _safe_error(exc: BaseException) -> str:
    try:
        msg = str(exc)
    except Exception:
        msg = "<unformattable error>"
    return f"{type(exc).__name__}: {msg[:400]}"


def _clone_pure_json(
    value: Any,
    *,
    max_depth: int = 32,
    max_nodes: int = 4096,
    _depth: int = 0,
    _seen: set[int] | None = None,
    _budget: list[int] | None = None,
) -> Any:
    """递归校验并深拷贝严格 JSON 安全的精确内置数据结构，拦截 NaN/Inf、循环引用、DAG 炸弹与可变子类。"""
    budget = [max_nodes] if _budget is None else _budget
    budget[0] -= 1
    if budget[0] < 0:
        raise ValueError(f"载荷节点总数超过 {max_nodes} 上限")
    if _depth > max_depth:
        raise ValueError(f"载荷嵌套深度超过 {max_depth} 上限")

    vtype = type(value)
    if value is None or vtype in (bool, int, str):
        return value
    if vtype is float:
        if not math.isfinite(value):
            raise ValueError(f"禁止非有限浮点数: {value!r}")
        return value

    seen = set() if _seen is None else _seen
    obj_id = id(value)
    if obj_id in seen:
        raise ValueError("检测到循环引用")

    if vtype is dict:
        seen.add(obj_id)
        try:
            out: dict[str, Any] = {}
            for k, v in value.items():
                if type(k) is not str:
                    raise TypeError(f"字典键必须为精确 str，当前: {type(k).__name__}")
                out[k] = _clone_pure_json(
                    v,
                    max_depth=max_depth,
                    max_nodes=max_nodes,
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=budget,
                )
            return out
        finally:
            seen.discard(obj_id)
    if vtype is list:
        seen.add(obj_id)
        try:
            return [
                _clone_pure_json(
                    item,
                    max_depth=max_depth,
                    max_nodes=max_nodes,
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=budget,
                )
                for item in value
            ]
        finally:
            seen.discard(obj_id)
    if vtype is tuple:
        seen.add(obj_id)
        try:
            return [
                _clone_pure_json(
                    item,
                    max_depth=max_depth,
                    max_nodes=max_nodes,
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=budget,
                )
                for item in value
            ]
        finally:
            seen.discard(obj_id)

    raise TypeError(f"仅允许精确内置 JSON 纯数据，拒绝: {vtype.__name__}")


def _freeze_pure_json(value: Any) -> Any:
    vtype = type(value)
    if vtype is dict:
        return types.MappingProxyType({k: _freeze_pure_json(v) for k, v in value.items()})
    if vtype is list:
        return tuple(_freeze_pure_json(item) for item in value)
    return value


def _canonical_hash(value: Any, *, max_nodes: int = MAX_STATE_NODES) -> str:
    cloned = _clone_pure_json(value, max_nodes=max_nodes)
    raw = json.dumps(cloned, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _is_task_cancelling(task: asyncio.Task[Any] | None) -> bool:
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
    """统一用高精度单调时钟 time.perf_counter() 等待截止线，抵御 Windows Python 3.10/3.12 15.625ms 粗时钟坑。"""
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


@dataclass(frozen=True)
class WriteProposal:
    """子 Agent 产出的只读变更提案：仅能提交到隔离草稿区，禁止直接改写正式业务表。"""

    proposal_id: str
    worker_id: str
    tenant_id: str
    target_resource: str
    base_version: int
    idempotency_key: str
    patch: Mapping[str, Any]
    evidence_refs: tuple[str, ...] = ()
    requires_approval: bool = False
    _digest: str = field(init=False, repr=False, compare=False)
    _draft_identity: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        pid = _require_clean_id(self.proposal_id, "proposal_id")
        wid = _require_clean_id(self.worker_id, "worker_id")
        tid = _require_clean_id(self.tenant_id, "tenant_id")
        rid = _require_clean_id(self.target_resource, "target_resource")
        _require_non_negative_int(self.base_version, "base_version")
        ikey = _require_clean_id(self.idempotency_key, "idempotency_key")
        object.__setattr__(self, "proposal_id", pid)
        object.__setattr__(self, "worker_id", wid)
        object.__setattr__(self, "tenant_id", tid)
        object.__setattr__(self, "target_resource", rid)
        object.__setattr__(self, "idempotency_key", ikey)
        if type(self.requires_approval) is not bool:
            raise TypeError("requires_approval 必须为 bool")
        if not isinstance(self.patch, Mapping) or len(self.patch) == 0:
            raise ValueError("WriteProposal.patch 必须为非空 Mapping")
        # 统一补丁容量上限并在构造期预计算业务摘要与完整草稿身份摘要，避免提交阶段因包装节点数越界抛错
        cloned_patch = _clone_pure_json(dict(self.patch), max_nodes=MAX_PATCH_NODES)
        object.__setattr__(self, "patch", _freeze_pure_json(cloned_patch))
        if isinstance(self.evidence_refs, (str, bytes, bytearray)) or not isinstance(self.evidence_refs, Sequence):
            raise TypeError("evidence_refs 必须为字符串序列")
        clean_refs = tuple(_require_clean_id(ref, "evidence_ref") for ref in self.evidence_refs)
        object.__setattr__(self, "evidence_refs", clean_refs)
        op_digest = _canonical_hash({"target_resource": rid, "patch": cloned_patch}, max_nodes=MAX_PATCH_NODES + 16)
        draft_id = _canonical_hash(
            {
                "proposal_id": pid,
                "worker_id": wid,
                "tenant_id": tid,
                "target_resource": rid,
                "base_version": self.base_version,
                "idempotency_key": ikey,
                "digest": op_digest,
                "evidence_refs": list(clean_refs),
                "requires_approval": self.requires_approval,
            },
            max_nodes=MAX_PATCH_NODES + 64,
        )
        object.__setattr__(self, "_digest", op_digest)
        object.__setattr__(self, "_draft_identity", draft_id)

    def patch_copy(self) -> dict[str, Any]:
        """返回可变纯 JSON 补丁副本，供仲裁器在暂存快照上安全合并。"""
        return _clone_pure_json(_unfreeze(self.patch), max_nodes=MAX_PATCH_NODES)

    def digest(self) -> str:
        """返回业务幂等摘要（目标资源 + 补丁），用于同参重放与改参拦截。"""
        return self._digest

    def draft_identity(self) -> str:
        """返回完整提案身份摘要（含审批属性、作者、幂等键与证据），防止草稿重放绕过高危审批。"""
        return self._draft_identity


def _unfreeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _unfreeze(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_unfreeze(v) for v in value]
    return value


@dataclass(frozen=True)
class ResourceSnapshot:
    tenant_id: str
    resource_id: str
    version: int
    data: dict[str, Any]
    last_commit_id: str | None


@dataclass(frozen=True)
class DraftSubmissionReceipt:
    proposal_id: str
    tenant_id: str
    status: Literal["staged"]
    replayed: bool = False


@dataclass(frozen=True)
class CommitReceipt:
    """主控单点提交回执：明确区分首次提交、幂等重放、版本冲突、字段重叠与待人工审批。"""

    status: CommitStatus
    committed: bool
    replayed: bool
    tenant_id: str
    resource_id: str
    current_version: int
    commit_id: str | None = None
    conflict_keys: tuple[str, ...] = ()
    error: str | None = None


@dataclass
class _ResourceRecord:
    data: dict[str, Any]
    version: int
    last_commit_id: str | None = None


@dataclass(frozen=True)
class _IdempotencyEntry:
    digest: str
    commit_id: str
    resource_id: str
    committed_version: int


class SingleWriterArbiter:
    """线程安全的单点写库仲裁器：写库严格归口主控，隔离草稿区 + 乐观锁 CAS + 幂等键 + 字段冲突检测。"""

    def __init__(
        self,
        *,
        approval_policy: Callable[[WriteProposal], bool] | None = None,
    ) -> None:
        if approval_policy is not None and not callable(approval_policy):
            raise TypeError("approval_policy 必须为可调用函数或 None")
        self._approval_policy = approval_policy
        self._lock = threading.Lock()
        self._resources: dict[tuple[str, str], _ResourceRecord] = {}
        self._drafts: dict[tuple[str, str], WriteProposal] = {}
        self._idempotency: dict[tuple[str, str], _IdempotencyEntry] = {}
        self._commit_log: list[dict[str, Any]] = []

    def _needs_approval(self, proposal: WriteProposal) -> tuple[bool, str | None]:
        """高危审批判定（须在锁外调用，防策略回读资源死锁）：策略抛错时保守拒收。"""
        if proposal.requires_approval:
            return True, None
        if self._approval_policy is not None:
            try:
                return bool(self._approval_policy(proposal)), None
            except Exception as exc:
                return False, f"approval_policy_error:{_safe_error(exc)}"
        return False, None

    def seed_resource(
        self,
        tenant_id: str,
        resource_id: str,
        initial_data: Mapping[str, Any],
        *,
        version: int = 1,
    ) -> ResourceSnapshot:
        """首次创建租户隔离资源快照（禁止覆盖已存在资源破坏 CAS；受控重置请调用 reset_resource）。"""
        tid = _require_clean_id(tenant_id, "tenant_id")
        rid = _require_clean_id(resource_id, "resource_id")
        ver = _require_positive_int(version, "version")
        if not isinstance(initial_data, Mapping):
            raise TypeError("initial_data 必须为 Mapping")
        clean_data = _clone_pure_json(dict(initial_data), max_nodes=MAX_STATE_NODES)
        with self._lock:
            if (tid, rid) in self._resources:
                raise ValueError(f"资源 ({tid!r}, {rid!r}) 已存在，禁止用 seed_resource 覆盖同版本破坏 CAS；请使用 reset_resource")
            self._resources[(tid, rid)] = _ResourceRecord(data=clean_data, version=ver, last_commit_id=None)
            return ResourceSnapshot(tid, rid, ver, _clone_pure_json(clean_data, max_nodes=MAX_STATE_NODES), None)

    def reset_resource(
        self,
        tenant_id: str,
        resource_id: str,
        new_data: Mapping[str, Any],
    ) -> ResourceSnapshot:
        """受控重置已有资源快照并单调递增版本号，确保任何在途旧版本 CAS 自动失效。"""
        tid = _require_clean_id(tenant_id, "tenant_id")
        rid = _require_clean_id(resource_id, "resource_id")
        if not isinstance(new_data, Mapping):
            raise TypeError("new_data 必须为 Mapping")
        clean_data = _clone_pure_json(dict(new_data), max_nodes=MAX_STATE_NODES)
        with self._lock:
            rec = self._resources.get((tid, rid))
            if rec is None:
                raise KeyError(f"租户 {tid!r} 下不存在资源 {rid!r}")
            rec.data = clean_data
            rec.version += 1
            rec.last_commit_id = None
            return ResourceSnapshot(tid, rid, rec.version, _clone_pure_json(clean_data, max_nodes=MAX_STATE_NODES), None)

    def read_resource(self, tenant_id: str, resource_id: str) -> ResourceSnapshot:
        """按租户读取资源独立深拷贝，防止调用方就地篡改正式表状态。"""
        tid = _require_clean_id(tenant_id, "tenant_id")
        rid = _require_clean_id(resource_id, "resource_id")
        with self._lock:
            rec = self._resources.get((tid, rid))
            if rec is None:
                raise KeyError(f"租户 {tid!r} 下不存在资源 {rid!r}")
            return ResourceSnapshot(tid, rid, rec.version, _clone_pure_json(rec.data, max_nodes=MAX_STATE_NODES), rec.last_commit_id)

    def submit_draft(
        self,
        proposal: WriteProposal,
        *,
        caller_role: CallerRole = "worker",
    ) -> DraftSubmissionReceipt:
        """将子 Agent 变更提案写入隔离草稿区，对正式业务表保持 0 写入（重放比对完整提案含审批属性）。"""
        if caller_role not in ("worker", "subagent", "supervisor"):
            raise ValueError(f"非法 caller_role: {caller_role!r}")
        if not isinstance(proposal, WriteProposal):
            raise TypeError("proposal 必须为 WriteProposal 实例")
        key = (proposal.tenant_id, proposal.proposal_id)
        with self._lock:
            if (proposal.tenant_id, proposal.target_resource) not in self._resources:
                raise KeyError(f"租户 {proposal.tenant_id!r} 下不存在目标资源 {proposal.target_resource!r}")
            existing = self._drafts.get(key)
            if existing is not None:
                if existing.draft_identity() == proposal.draft_identity():
                    return DraftSubmissionReceipt(proposal.proposal_id, proposal.tenant_id, "staged", replayed=True)
                raise ValueError(f"草稿 proposal_id 已存在且元数据或内容不一致（禁止覆盖）: {proposal.proposal_id!r}")
            self._drafts[key] = proposal
            return DraftSubmissionReceipt(proposal.proposal_id, proposal.tenant_id, "staged", replayed=False)

    def submit_drafts_atomic(
        self,
        proposals: Sequence[WriteProposal],
        *,
        caller_role: CallerRole = "worker",
        deadline: float | None = None,
    ) -> tuple[DraftSubmissionReceipt, ...]:
        """原子批量暂存草稿：整批预检完整提案身份与可选截止线全部合法后再写入草稿区，避免部分失败或超时遗留脏草稿。"""
        if caller_role not in ("worker", "subagent", "supervisor"):
            raise ValueError(f"非法 caller_role: {caller_role!r}")
        if isinstance(proposals, (str, bytes, bytearray)) or not isinstance(proposals, Sequence):
            raise TypeError("proposals 必须为 WriteProposal 序列")
        prop_list = tuple(proposals)
        for prop in prop_list:
            if not isinstance(prop, WriteProposal):
                raise TypeError("proposals 元素必须为 WriteProposal 实例")
        with self._lock:
            if deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("deadline_exceeded_before_staging")
            seen_batch: dict[tuple[str, str], str] = {}
            replayed_flags: list[bool] = []
            for prop in prop_list:
                if (prop.tenant_id, prop.target_resource) not in self._resources:
                    raise KeyError(f"租户 {prop.tenant_id!r} 下不存在目标资源 {prop.target_resource!r}")
                key = (prop.tenant_id, prop.proposal_id)
                ident = prop.draft_identity()
                prev_in_batch = seen_batch.get(key)
                if prev_in_batch is not None and prev_in_batch != ident:
                    raise ValueError(f"同批存在冲突的 proposal_id: {prop.proposal_id!r}")
                existing = self._drafts.get(key)
                if existing is not None:
                    if existing.draft_identity() != ident:
                        raise ValueError(f"草稿 proposal_id 已存在且元数据或内容不一致（禁止覆盖）: {prop.proposal_id!r}")
                    replayed_flags.append(True)
                else:
                    replayed_flags.append(prev_in_batch is not None)
                seen_batch[key] = ident
            receipts: list[DraftSubmissionReceipt] = []
            for prop, is_replay in zip(prop_list, replayed_flags):
                key = (prop.tenant_id, prop.proposal_id)
                if key not in self._drafts:
                    self._drafts[key] = prop
                receipts.append(DraftSubmissionReceipt(prop.proposal_id, prop.tenant_id, "staged", replayed=is_replay))
            return tuple(receipts)

    @staticmethod
    def _validate_approver(approver_id: str | None, worker_ids: Sequence[str]) -> str | None:
        if approver_id is None:
            return None
        clean = _require_clean_id(approver_id, "approver_id")
        if clean in worker_ids or clean.lower().startswith(("worker:", "subagent:")):
            raise PermissionError(f"禁止由子 Agent 或提案作者自审高危写库: {clean!r}")
        return clean

    @staticmethod
    def _run_validator(
        validator: Callable[[Mapping[str, Any]], tuple[bool, str | None]] | None,
        staged_data: dict[str, Any],
    ) -> tuple[bool, str | None]:
        if validator is None:
            return True, None
        try:
            res = validator(_clone_pure_json(staged_data))
        except Exception as exc:
            return False, f"validator_error:{_safe_error(exc)}"
        if not isinstance(res, tuple) or len(res) != 2:
            return False, "validator_invalid_return"
        ok, err = res
        if ok is not True:
            return False, (err if type(err) is str and err else "validation_rejected")
        return True, None

    def commit_proposal(
        self,
        tenant_id: str,
        proposal_id: str,
        *,
        caller_role: CallerRole,
        approver_id: str | None = None,
        validator: Callable[[Mapping[str, Any]], tuple[bool, str | None]] | None = None,
    ) -> CommitReceipt:
        """主控单点提交单份草稿：强制 role=supervisor、幂等防重、高危审批、乐观锁版本 CAS 与校验回滚。"""
        if caller_role != "supervisor":
            raise PermissionError(f"写库已收口至主控/确定性服务，拒绝角色 {caller_role!r} 直接提交")
        tid = _require_clean_id(tenant_id, "tenant_id")
        pid = _require_clean_id(proposal_id, "proposal_id")

        with self._lock:
            proposal = self._drafts.get((tid, pid))
            if proposal is None:
                return CommitReceipt("not_found", False, False, tid, "", 0, error="proposal_not_found")
            rec = self._resources.get((tid, proposal.target_resource))
            if rec is None:
                return CommitReceipt("not_found", False, False, tid, proposal.target_resource, 0, error="resource_not_found")

            digest = proposal.digest()
            idem = self._idempotency.get((tid, proposal.idempotency_key))
            if idem is not None:
                if idem.digest == digest:
                    return CommitReceipt(
                        "committed",
                        True,
                        True,
                        tid,
                        proposal.target_resource,
                        idem.committed_version,
                        commit_id=idem.commit_id,
                    )
                return CommitReceipt(
                    "idempotency_conflict",
                    False,
                    False,
                    tid,
                    proposal.target_resource,
                    rec.version,
                    error="idempotency_key_reused_with_different_payload",
                )

            if rec.version != proposal.base_version:
                return CommitReceipt(
                    "conflict_stale_version",
                    False,
                    False,
                    tid,
                    proposal.target_resource,
                    rec.version,
                    conflict_keys=tuple(sorted(proposal.patch.keys())),
                    error=f"expected_version={proposal.base_version}, actual_version={rec.version}",
                )

            staged = _clone_pure_json(rec.data, max_nodes=MAX_STATE_NODES)
            staged.update(proposal.patch_copy())
            try:
                staged = _clone_pure_json(staged, max_nodes=MAX_STATE_NODES)
            except (TypeError, ValueError) as exc_lim:
                return CommitReceipt(
                    "validation_failed",
                    False,
                    False,
                    tid,
                    proposal.target_resource,
                    rec.version,
                    error=f"merged_state_limit_exceeded:{_safe_error(exc_lim)}",
                )

        # 锁外执行宿主审批策略与业务校验，防止策略回调回读资源死锁并避免长校验阻塞并发读
        needs_app, policy_err = self._needs_approval(proposal)
        if policy_err is not None:
            with self._lock:
                cur_ver = self._resources[(tid, proposal.target_resource)].version
            return CommitReceipt("validation_failed", False, False, tid, proposal.target_resource, cur_ver, error=policy_err)
        if needs_app:
            valid_approver = self._validate_approver(approver_id, (proposal.worker_id,))
            if valid_approver is None:
                with self._lock:
                    cur_ver = self._resources[(tid, proposal.target_resource)].version
                return CommitReceipt(
                    "waiting_approval",
                    False,
                    False,
                    tid,
                    proposal.target_resource,
                    cur_ver,
                    error="human_approval_required",
                )

        ok, err = self._run_validator(validator, staged)
        if not ok:
            with self._lock:
                cur_ver = self._resources[(tid, proposal.target_resource)].version
            return CommitReceipt("validation_failed", False, False, tid, proposal.target_resource, cur_ver, error=err)

        # 锁内二次 CAS 校验版本与幂等账本，防校验期间并发竞态覆写（对齐 deer-flow #9466）
        with self._lock:
            rec = self._resources[(tid, proposal.target_resource)]
            idem = self._idempotency.get((tid, proposal.idempotency_key))
            if idem is not None:
                if idem.digest == digest:
                    return CommitReceipt(
                        "committed",
                        True,
                        True,
                        tid,
                        proposal.target_resource,
                        idem.committed_version,
                        commit_id=idem.commit_id,
                    )
                return CommitReceipt(
                    "idempotency_conflict",
                    False,
                    False,
                    tid,
                    proposal.target_resource,
                    rec.version,
                    error="idempotency_key_reused_with_different_payload",
                )
            if rec.version != proposal.base_version:
                return CommitReceipt(
                    "conflict_stale_version",
                    False,
                    False,
                    tid,
                    proposal.target_resource,
                    rec.version,
                    conflict_keys=tuple(sorted(proposal.patch.keys())),
                    error=f"concurrent_version_drift:{proposal.base_version}->{rec.version}",
                )

            commit_id = f"cmt-{uuid.uuid4().hex[:8]}"
            rec.data = _clone_pure_json(staged)
            rec.version += 1
            rec.last_commit_id = commit_id
            self._idempotency[(tid, proposal.idempotency_key)] = _IdempotencyEntry(
                digest=digest,
                commit_id=commit_id,
                resource_id=proposal.target_resource,
                committed_version=rec.version,
            )
            self._commit_log.append(
                {
                    "commit_id": commit_id,
                    "tenant_id": tid,
                    "resource_id": proposal.target_resource,
                    "proposal_ids": [pid],
                    "version": rec.version,
                    "approver_id": approver_id,
                }
            )
            return CommitReceipt("committed", True, False, tid, proposal.target_resource, rec.version, commit_id=commit_id)

    def merge_worker_drafts(
        self,
        tenant_id: str,
        proposal_ids: Sequence[str],
        *,
        caller_role: CallerRole,
        conflict_policy: ConflictPolicy = "reject_overlap",
        approver_id: str | None = None,
        validator: Callable[[Mapping[str, Any]], tuple[bool, str | None]] | None = None,
    ) -> CommitReceipt:
        """主控批量裁决同一资源的多 Worker 草稿：无冲突字段原子合入，同键冲突整批拒收不静默覆盖。"""
        if caller_role != "supervisor":
            raise PermissionError(f"批量合并写库已收口至主控，拒绝角色 {caller_role!r} 直接提交")
        if conflict_policy not in ("reject_overlap", "reject_any_shared_key"):
            raise ValueError(f"不支持的冲突策略: {conflict_policy!r}")
        if isinstance(proposal_ids, (str, bytes, bytearray)) or not isinstance(proposal_ids, Sequence) or not proposal_ids:
            raise ValueError("proposal_ids 必须为非空字符串序列")
        tid = _require_clean_id(tenant_id, "tenant_id")
        clean_pids = tuple(_require_clean_id(p, "proposal_id") for p in proposal_ids)
        if len(set(clean_pids)) != len(clean_pids):
            raise ValueError("proposal_ids 包含重复提案 ID")

        with self._lock:
            proposals: list[WriteProposal] = []
            for pid in clean_pids:
                prop = self._drafts.get((tid, pid))
                if prop is None:
                    return CommitReceipt("not_found", False, False, tid, "", 0, error=f"proposal_not_found:{pid}")
                proposals.append(prop)

            resources = {p.target_resource for p in proposals}
            if len(resources) != 1:
                raise ValueError(f"批量合并仅支持同一目标资源，当前跨资源: {sorted(resources)!r}")
            rid = proposals[0].target_resource
            rec = self._resources.get((tid, rid))
            if rec is None:
                return CommitReceipt("not_found", False, False, tid, rid, 0, error="resource_not_found")

            # 幂等预检（同一批次不得包含互相矛盾的幂等键，且不允许混合未提交与已提交半截重放）
            seen_batch_idem: dict[str, str] = {}
            all_replayed_commits: set[str] = set()
            replayed_versions: set[int] = set()
            has_fresh = False
            for p in proposals:
                dig = p.digest()
                prev_in_batch = seen_batch_idem.get(p.idempotency_key)
                if prev_in_batch is not None and prev_in_batch != dig:
                    return CommitReceipt("idempotency_conflict", False, False, tid, rid, rec.version, error="duplicate_key_in_batch")
                seen_batch_idem[p.idempotency_key] = dig
                idem = self._idempotency.get((tid, p.idempotency_key))
                if idem is not None:
                    if idem.digest != dig:
                        return CommitReceipt("idempotency_conflict", False, False, tid, rid, rec.version, error="idempotency_key_conflict")
                    all_replayed_commits.add(idem.commit_id)
                    replayed_versions.add(idem.committed_version)
                else:
                    has_fresh = True
            if not has_fresh and len(all_replayed_commits) == 1:
                return CommitReceipt(
                    "committed",
                    True,
                    True,
                    tid,
                    rid,
                    next(iter(replayed_versions)),
                    commit_id=next(iter(all_replayed_commits)),
                )
            if has_fresh and all_replayed_commits:
                return CommitReceipt("idempotency_conflict", False, False, tid, rid, rec.version, error="mixed_replayed_and_fresh_batch")

            # 版本对齐检查
            stale = [p for p in proposals if p.base_version != rec.version]
            if stale:
                keys = tuple(sorted({k for p in stale for k in p.patch.keys()}))
                return CommitReceipt(
                    "conflict_stale_version",
                    False,
                    False,
                    tid,
                    rid,
                    rec.version,
                    conflict_keys=keys,
                    error="one_or_more_drafts_stale",
                )

            # 字段级并发冲突检测：用规范化 JSON 指纹比对值（区分 True 与 1），同键冲突整批拒收
            merged_patch: dict[str, Any] = {}
            merged_hashes: dict[str, str] = {}
            conflict_keys: set[str] = set()
            for p in proposals:
                for k, v in p.patch_copy().items():
                    v_hash = _canonical_hash(v)
                    if k in merged_patch:
                        if conflict_policy == "reject_any_shared_key" or merged_hashes[k] != v_hash:
                            conflict_keys.add(k)
                    else:
                        merged_patch[k] = v
                        merged_hashes[k] = v_hash
            if conflict_keys:
                return CommitReceipt(
                    "conflict_field_overlap",
                    False,
                    False,
                    tid,
                    rid,
                    rec.version,
                    conflict_keys=tuple(sorted(conflict_keys)),
                    error="multiple_workers_wrote_conflicting_fields",
                )

            expected_ver = rec.version
            staged = _clone_pure_json(rec.data, max_nodes=MAX_STATE_NODES)
            staged.update(merged_patch)
            try:
                staged = _clone_pure_json(staged, max_nodes=MAX_STATE_NODES)
            except (TypeError, ValueError) as exc_lim:
                return CommitReceipt(
                    "validation_failed",
                    False,
                    False,
                    tid,
                    rid,
                    rec.version,
                    error=f"merged_state_limit_exceeded:{_safe_error(exc_lim)}",
                )

        # 锁外执行宿主审批策略（防重入死锁）与业务规则校验
        batch_needs_app = False
        for p in proposals:
            p_need, p_err = self._needs_approval(p)
            if p_err is not None:
                with self._lock:
                    cur_ver = self._resources[(tid, rid)].version
                return CommitReceipt("validation_failed", False, False, tid, rid, cur_ver, error=p_err)
            if p_need:
                batch_needs_app = True
        if batch_needs_app:
            valid_approver = self._validate_approver(approver_id, [p.worker_id for p in proposals])
            if valid_approver is None:
                with self._lock:
                    cur_ver = self._resources[(tid, rid)].version
                return CommitReceipt("waiting_approval", False, False, tid, rid, cur_ver, error="human_approval_required")

        ok, err = self._run_validator(validator, staged)
        if not ok:
            with self._lock:
                cur_ver = self._resources[(tid, rid)].version
            return CommitReceipt("validation_failed", False, False, tid, rid, cur_ver, error=err)

        with self._lock:
            rec = self._resources[(tid, rid)]
            replayed_commits_2: set[str] = set()
            replayed_vers_2: set[int] = set()
            has_fresh_2 = False
            for p in proposals:
                dig = p.digest()
                idem = self._idempotency.get((tid, p.idempotency_key))
                if idem is not None:
                    if idem.digest != dig:
                        return CommitReceipt("idempotency_conflict", False, False, tid, rid, rec.version, error="concurrent_idempotency_race")
                    replayed_commits_2.add(idem.commit_id)
                    replayed_vers_2.add(idem.committed_version)
                else:
                    has_fresh_2 = True
            if not has_fresh_2 and len(replayed_commits_2) == 1:
                return CommitReceipt(
                    "committed",
                    True,
                    True,
                    tid,
                    rid,
                    next(iter(replayed_vers_2)),
                    commit_id=next(iter(replayed_commits_2)),
                )
            if replayed_commits_2:
                return CommitReceipt("idempotency_conflict", False, False, tid, rid, rec.version, error="concurrent_idempotency_race")
            if rec.version != expected_ver:
                return CommitReceipt(
                    "conflict_stale_version",
                    False,
                    False,
                    tid,
                    rid,
                    rec.version,
                    conflict_keys=tuple(sorted(merged_patch.keys())),
                    error=f"concurrent_version_drift:{expected_ver}->{rec.version}",
                )
            commit_id = f"cmt-{uuid.uuid4().hex[:8]}"
            rec.data = _clone_pure_json(staged)
            rec.version += 1
            rec.last_commit_id = commit_id
            for p in proposals:
                self._idempotency[(tid, p.idempotency_key)] = _IdempotencyEntry(
                    digest=p.digest(),
                    commit_id=commit_id,
                    resource_id=rid,
                    committed_version=rec.version,
                )
            self._commit_log.append(
                {
                    "commit_id": commit_id,
                    "tenant_id": tid,
                    "resource_id": rid,
                    "proposal_ids": list(clean_pids),
                    "version": rec.version,
                    "approver_id": approver_id,
                }
            )
            return CommitReceipt("committed", True, False, tid, rid, rec.version, commit_id=commit_id)

    def commit_log(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(_clone_pure_json(item) for item in self._commit_log)


@dataclass(frozen=True)
class SubagentTask:
    """并行子 Agent 执行单元定义：可选挂载单路超时、预估费用与取消清理钩子。"""

    task_id: str
    agent_id: str
    worker: Callable[[], Awaitable[Mapping[str, Any]]]
    required: bool = True
    timeout_seconds: float | None = None
    estimated_cost_usd: float = 0.0
    on_cancel: Callable[[], Awaitable[None] | None] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _require_clean_id(self.task_id, "task_id"))
        object.__setattr__(self, "agent_id", _require_clean_id(self.agent_id, "agent_id"))
        if not callable(self.worker):
            raise TypeError(f"子任务 {self.task_id!r} 的 worker 必须可调用")
        if type(self.required) is not bool:
            raise TypeError("required 必须为 bool")
        if self.timeout_seconds is not None:
            _require_positive_float(self.timeout_seconds, "timeout_seconds")
        _require_non_negative_float(self.estimated_cost_usd, "estimated_cost_usd")


@dataclass(frozen=True)
class SubagentOutcome:
    task_id: str
    agent_id: str
    status: SubagentStatus
    required: bool
    summary: str | None = None
    artifacts: Mapping[str, Any] = field(default_factory=dict)
    staged_proposal_ids: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class SubagentCoordinationReport:
    succeeded: bool
    total_timed_out: bool
    outcomes: dict[str, SubagentOutcome]
    staged_proposal_ids: tuple[str, ...]
    cleanup_errors: dict[str, str] = field(default_factory=dict)


async def run_coordinated_subagents(
    tasks: Sequence[SubagentTask],
    *,
    arbiter: SingleWriterArbiter | None = None,
    tenant_id: str | None = None,
    budget_tracker: Any | None = None,
    max_concurrency: int = 3,
    default_task_timeout: float = 10.0,
    total_timeout: float = 20.0,
    cleanup_timeout: float = 1.0,
    fail_fast: bool = False,
) -> SubagentCoordinationReport:
    """有界异步子 Agent 协调器：高精度 perf_counter 超时、父子预算联动、租户绑定且子提案仅落草稿区。

    - 传入 `arbiter` 时必须由可信宿主显式传入 `tenant_id`，逐项拦截跨租户或伪造 `worker_id` 的草稿提案；
    - 若传入第 04 章 `SharedUsageTracker`（或同契约对象）作为 `budget_tracker`，每个子任务启动前自动原子预占
      步数与费用上界，结束/超时/异常时按实或保守上界结算并核对超限回执，超预算结果禁止暂存写提案（pydantic-ai #19671）；
    - 正常完成路径在结果裁决、预算结算与 `stop_event` 更新全部完成后才释放并发槽位；失控 Worker 槽位继续绑定真实退场回调。
    """
    if isinstance(tasks, (str, bytes, bytearray)) or not isinstance(tasks, Sequence):
        raise ValueError("tasks 必须为非空 SubagentTask 序列")
    task_list = tuple(tasks)
    if not task_list:
        raise ValueError("tasks 必须为非空 SubagentTask 序列")
    if type(fail_fast) is not bool:
        raise TypeError("fail_fast 必须为 bool")
    bound_tenant: str | None = None
    if arbiter is not None:
        if tenant_id is None:
            raise ValueError("传入 arbiter 时必须显式绑定可信 tenant_id，防止子 Agent 跨租户暂存草稿")
        bound_tenant = _require_clean_id(tenant_id, "tenant_id")
    elif tenant_id is not None:
        bound_tenant = _require_clean_id(tenant_id, "tenant_id")

    limit = _require_positive_int(max_concurrency, "max_concurrency")
    def_timeout = _require_positive_float(default_task_timeout, "default_task_timeout")
    overall_timeout = _require_positive_float(total_timeout, "total_timeout")
    clean_limit = _require_positive_float(cleanup_timeout, "cleanup_timeout")

    seen_ids: set[str] = set()
    for t in task_list:
        if not isinstance(t, SubagentTask):
            raise TypeError("tasks 元素必须为 SubagentTask")
        if t.task_id in seen_ids:
            raise ValueError(f"存在重复 task_id: {t.task_id!r}")
        seen_ids.add(t.task_id)

    semaphore = asyncio.Semaphore(limit)
    stop_event = asyncio.Event()
    outcomes: dict[str, SubagentOutcome] = {}
    cleanup_errors: dict[str, str] = {}
    cleanup_tasks: dict[str, asyncio.Task[None]] = {}
    leaked_workers: set[str] = set()
    staged_all: list[str] = []
    running_map: dict[asyncio.Task[SubagentOutcome], SubagentTask] = {}
    global_deadline = time.perf_counter() + overall_timeout
    global_timed_out_flag = [False]
    budget_exceeded_flag = [False]

    def _record_clean_err(tid: str, msg: str) -> None:
        prev = cleanup_errors.get(tid)
        if prev is None:
            cleanup_errors[tid] = msg
        elif msg not in prev.split("; "):
            cleanup_errors[tid] = f"{prev}; {msg}"

    def _schedule_cleanup(spec: SubagentTask) -> asyncio.Task[None] | None:
        if spec.on_cancel is None or spec.task_id in cleanup_tasks:
            return cleanup_tasks.get(spec.task_id)

        async def _run_clean() -> None:
            c_deadline = time.perf_counter() + clean_limit
            clean_finished_at = [0.0]

            async def _invoke() -> None:
                assert spec.on_cancel is not None
                try:
                    res = spec.on_cancel()
                    if res is not None:
                        await res
                finally:
                    clean_finished_at[0] = time.perf_counter()

            inner = asyncio.create_task(_invoke(), name=f"subagent-clean-inner:{spec.task_id}")
            try:
                done_i, _ = await _wait_until({inner}, c_deadline)
                if inner not in done_i:
                    _record_clean_err(spec.task_id, f"cleanup_timeout:{clean_limit}s")
                    inner.cancel()
                    fin_i, stuck_i = await _wait_until({inner}, time.perf_counter() + min(clean_limit, 0.05))
                    for item in fin_i:
                        _track_orphan_task(item)
                    if stuck_i:
                        _record_clean_err(spec.task_id, f"cleanup_unresponsive:{clean_limit}s")
                        _track_orphan_task(inner)
                    return
                completed_c = clean_finished_at[0] or time.perf_counter()
                if inner.cancelled():
                    if completed_c > c_deadline:
                        _record_clean_err(spec.task_id, f"cleanup_timeout:{clean_limit}s(cancelled)")
                    else:
                        _record_clean_err(spec.task_id, "cleanup_cancelled")
                else:
                    exc = inner.exception()
                    if completed_c > c_deadline:
                        suffix = f"(after_{type(exc).__name__})" if exc is not None else ""
                        _record_clean_err(spec.task_id, f"cleanup_timeout:{clean_limit}s{suffix}")
                    elif exc is not None:
                        _record_clean_err(spec.task_id, f"cleanup_error:{_safe_error(exc)}")
            except asyncio.CancelledError:
                inner.cancel()
                _track_orphan_task(inner)
                _record_clean_err(spec.task_id, "cleanup_cancelled")
                raise

        ct = asyncio.create_task(_run_clean(), name=f"subagent-clean:{spec.task_id}")
        cleanup_tasks[spec.task_id] = ct
        return ct

    def _settle_ticket_with_retry(
        ticket: Any,
        *,
        actual_cost: float | None = None,
        billing_unknown: bool = False,
    ) -> tuple[bool, str | None]:
        """调用幂等结算并有限重试；返回 (settled_ok, budget_limit_reason)。"""
        if budget_tracker is None or ticket is None:
            return True, None
        last_exc: Exception | None = None
        for _ in range(3):
            try:
                limit_reason = budget_tracker.settle_step(
                    ticket,
                    actual_cost_usd=actual_cost,
                    billing_unknown=billing_unknown,
                )
                return True, (limit_reason if isinstance(limit_reason, str) and limit_reason else None)
            except Exception as exc:
                last_exc = exc
        assert last_exc is not None
        _record_clean_err("__budget__", f"budget_settle_error:{_safe_error(last_exc)}")
        return False, f"budget_settle_error:{_safe_error(last_exc)}"

    async def _run_one(spec: SubagentTask) -> SubagentOutcome:
        if time.perf_counter() >= global_deadline:
            global_timed_out_flag[0] = True
            stop_event.set()
            return SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=f"total_timeout:{overall_timeout}s")
        if stop_event.is_set():
            return SubagentOutcome(spec.task_id, spec.agent_id, "cancelled", spec.required, error="cancelled_before_start")

        await semaphore.acquire()
        slot_released = False

        def _release_slot_once() -> None:
            nonlocal slot_released
            if not slot_released:
                slot_released = True
                semaphore.release()

        if time.perf_counter() >= global_deadline:
            global_timed_out_flag[0] = True
            stop_event.set()
            _release_slot_once()
            return SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=f"total_timeout:{overall_timeout}s")
        if stop_event.is_set():
            _release_slot_once()
            return SubagentOutcome(spec.task_id, spec.agent_id, "cancelled", spec.required, error="cancelled_before_start")

        ticket: Any = None
        if budget_tracker is not None:
            ticket, deny_reason = budget_tracker.reserve_step_ticket(estimated_cost_usd=spec.estimated_cost_usd)
            if deny_reason is not None or ticket is None:
                out = SubagentOutcome(
                    spec.task_id,
                    spec.agent_id,
                    "budget_denied",
                    spec.required,
                    error=deny_reason or "budget_rejected",
                )
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                _release_slot_once()
                return out

        per_limit = spec.timeout_seconds if spec.timeout_seconds is not None else def_timeout
        task_deadline = min(time.perf_counter() + per_limit, global_deadline)
        finished_at = [0.0]

        async def _invoke_worker() -> Mapping[str, Any]:
            try:
                res = await spec.worker()
                if _is_task_cancelling(asyncio.current_task()):
                    raise asyncio.CancelledError()
                return res
            finally:
                finished_at[0] = time.perf_counter()

        worker_task = asyncio.create_task(_invoke_worker(), name=f"subagent-worker:{spec.task_id}")
        settled = False
        slot_delegated_to_leak = False

        def _settle_once(*, actual_cost: float | None = None, billing_unknown: bool = False) -> tuple[bool, str | None]:
            """统一结算入口：覆盖正常/异常/超时/取消全部退出路径，任何结算失败或越界立即封锁后续准入。"""
            nonlocal settled
            if settled:
                return True, None
            ok, limit_reason = _settle_ticket_with_retry(
                ticket,
                actual_cost=actual_cost,
                billing_unknown=billing_unknown,
            )
            if ok:
                settled = True
            if (not ok) or (limit_reason is not None):
                budget_exceeded_flag[0] = True
                stop_event.set()
            return ok, limit_reason

        async def _cancel_worker() -> None:
            nonlocal slot_delegated_to_leak
            if not worker_task.done():
                worker_task.cancel()
            _schedule_cleanup(spec)
            done_w, _ = await _wait_until({worker_task}, time.perf_counter() + clean_limit)
            if worker_task not in done_w:
                leaked_workers.add(spec.task_id)
                stop_event.set()
                _record_clean_err(spec.task_id, f"worker_cancel_timeout:{clean_limit}s")
                # 失控 Worker 仍占用并发槽位，仅在其真正退出时释放一次
                slot_delegated_to_leak = True
                worker_task.add_done_callback(lambda _t: _release_slot_once())
                _track_orphan_task(worker_task)
            else:
                try:
                    if not worker_task.cancelled():
                        exc_w = worker_task.exception()
                        if exc_w is not None:
                            _record_clean_err(spec.task_id, f"worker_exit_error:{_safe_error(exc_w)}")
                except Exception:
                    pass
            _settle_once(billing_unknown=True)

        try:
            await _wait_until({worker_task}, task_deadline)
            if not worker_task.done():
                is_global = time.perf_counter() >= global_deadline
                if is_global:
                    global_timed_out_flag[0] = True
                err = f"total_timeout:{overall_timeout}s" if is_global else f"task_timeout:{per_limit}s"
                out = SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=err)
                outcomes.setdefault(spec.task_id, out)
                if is_global or (fail_fast and spec.required):
                    stop_event.set()
                await _cancel_worker()
                return out

            completed_at = finished_at[0] or time.perf_counter()
            if completed_at > global_deadline or completed_at > task_deadline:
                is_global = completed_at > global_deadline
                if is_global:
                    global_timed_out_flag[0] = True
                err = f"total_timeout:{overall_timeout}s" if is_global else f"task_timeout:{per_limit}s"
                out = SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=err)
                outcomes.setdefault(spec.task_id, out)
                _settle_once(billing_unknown=True)
                _schedule_cleanup(spec)
                if is_global or (fail_fast and spec.required):
                    stop_event.set()
                return out

            if worker_task.cancelled():
                _settle_once(billing_unknown=True)
                _schedule_cleanup(spec)
                out = SubagentOutcome(spec.task_id, spec.agent_id, "cancelled", spec.required, error="worker_cancelled")
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                return out

            exc = worker_task.exception()
            if exc is not None:
                _settle_once(billing_unknown=True)
                if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                    out = SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=f"downstream_timeout:{_safe_error(exc)}")
                    _schedule_cleanup(spec)
                else:
                    out = SubagentOutcome(spec.task_id, spec.agent_id, "failed", spec.required, error=_safe_error(exc))
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                return out

            raw_res = worker_task.result()
            if not isinstance(raw_res, Mapping):
                _settle_once(billing_unknown=True)
                out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error="worker_result_not_mapping")
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                return out

            raw_cost = raw_res.get("cost_usd")
            if raw_cost is not None:
                try:
                    actual_cost = _require_non_negative_float(raw_cost, "cost_usd")
                    settle_ok, settle_limit = _settle_once(actual_cost=actual_cost, billing_unknown=False)
                except (TypeError, ValueError):
                    settle_ok, settle_limit = _settle_once(billing_unknown=True)
            else:
                settle_ok, settle_limit = _settle_once(
                    billing_unknown=(spec.estimated_cost_usd > 0.0),
                    actual_cost=(0.0 if spec.estimated_cost_usd == 0.0 else None),
                )

            # 事后结算触发预算越界或结算异常：停止新任务准入、拒绝暂存写提案并标本轮未成功
            if (not settle_ok) or (settle_limit is not None):
                out = SubagentOutcome(
                    spec.task_id,
                    spec.agent_id,
                    "budget_denied",
                    spec.required,
                    error=settle_limit or "budget_settle_failed",
                )
                outcomes.setdefault(spec.task_id, out)
                return out

            # 同步预算结算本身若跨过全局截止线，直接判超时并禁止继续暂存草稿
            if time.perf_counter() >= global_deadline:
                global_timed_out_flag[0] = True
                stop_event.set()
                out = SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=f"total_timeout:{overall_timeout}s")
                outcomes.setdefault(spec.task_id, out)
                return out

            raw_summary = raw_res.get("summary")
            if type(raw_summary) is not str or not raw_summary.strip():
                out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error="missing_or_empty_summary")
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                return out

            raw_artifacts = raw_res.get("artifacts", {})
            if not isinstance(raw_artifacts, Mapping):
                out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error="invalid_artifacts")
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                return out
            try:
                safe_artifacts = _freeze_pure_json(_clone_pure_json(dict(raw_artifacts)))
            except (TypeError, ValueError) as exc_art:
                out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error=f"unsafe_artifacts:{_safe_error(exc_art)}")
                outcomes.setdefault(spec.task_id, out)
                if fail_fast and spec.required:
                    stop_event.set()
                return out

            # 子 Agent 若附带写库提案，先强校验可信 tenant_id 与 worker_id，再原子落入隔离草稿区
            staged_ids: list[str] = []
            raw_proposals = raw_res.get("proposals", ())
            if raw_proposals:
                if isinstance(raw_proposals, (str, bytes, bytearray, Mapping)) or not isinstance(raw_proposals, Sequence):
                    out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error="invalid_proposals_container")
                    outcomes.setdefault(spec.task_id, out)
                    if fail_fast and spec.required:
                        stop_event.set()
                    return out
                if arbiter is None:
                    out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error="proposals_without_arbiter")
                    outcomes.setdefault(spec.task_id, out)
                    if fail_fast and spec.required:
                        stop_event.set()
                    return out
                try:
                    checked_props: list[WriteProposal] = []
                    for prop in raw_proposals:
                        if not isinstance(prop, WriteProposal):
                            raise TypeError("proposals 元素必须为 WriteProposal")
                        if prop.worker_id != spec.agent_id:
                            raise ValueError(f"提案 worker_id={prop.worker_id!r} 与当前子 Agent {spec.agent_id!r} 不一致")
                        if prop.tenant_id != bound_tenant:
                            raise ValueError(f"提案跨租户越界：期望 {bound_tenant!r}，实际 {prop.tenant_id!r}")
                        checked_props.append(prop)
                    arbiter.submit_drafts_atomic(checked_props, caller_role="subagent", deadline=global_deadline)
                    staged_ids.extend(prop.proposal_id for prop in checked_props)
                except TimeoutError:
                    global_timed_out_flag[0] = True
                    stop_event.set()
                    out = SubagentOutcome(spec.task_id, spec.agent_id, "timed_out", spec.required, error=f"total_timeout:{overall_timeout}s")
                    outcomes.setdefault(spec.task_id, out)
                    return out
                except Exception as exc_prop:
                    out = SubagentOutcome(spec.task_id, spec.agent_id, "invalid_output", spec.required, error=f"draft_staging_failed:{_safe_error(exc_prop)}")
                    outcomes.setdefault(spec.task_id, out)
                    if fail_fast and spec.required:
                        stop_event.set()
                    return out

            staged_all.extend(staged_ids)
            return SubagentOutcome(
                spec.task_id,
                spec.agent_id,
                "ok",
                spec.required,
                summary=raw_summary.strip(),
                artifacts=safe_artifacts,
                staged_proposal_ids=tuple(staged_ids),
            )
        except asyncio.CancelledError:
            await _cancel_worker()
            raise
        finally:
            # 正常退出与已退场取消路径在完成裁决、结算和 stop_event 更新后才释放槽位，避免串行队列抢跑
            if not slot_delegated_to_leak:
                _release_slot_once()

    for spec in task_list:
        t = asyncio.create_task(_run_one(spec), name=f"subagent:{spec.task_id}")
        running_map[t] = spec

    pending: set[asyncio.Task[SubagentOutcome]] = set(running_map)
    stop_waiter = asyncio.create_task(stop_event.wait(), name="subagent-stop-waiter")
    total_timed_out = False

    async def _teardown() -> None:
        stop_event.set()
        if not stop_waiter.done():
            stop_waiter.cancel()
        to_cancel: set[asyncio.Task[SubagentOutcome]] = set()
        for t in pending:
            spec = running_map[t]
            if t.done():
                if spec.task_id not in outcomes and not t.cancelled() and t.exception() is None:
                    outcomes[spec.task_id] = t.result()
            else:
                t.cancel()
                to_cancel.add(t)
        if to_cancel:
            done_c, stuck_c = await _wait_until(to_cancel, time.perf_counter() + clean_limit)
            for stuck in stuck_c:
                sid = running_map[stuck].task_id
                leaked_workers.add(sid)
                _record_clean_err(sid, f"task_cancel_timeout:{clean_limit}s")
                _track_orphan_task(stuck)
            for fin in done_c:
                spec = running_map[fin]
                if spec.task_id not in outcomes and not fin.cancelled() and fin.exception() is None:
                    outcomes[spec.task_id] = fin.result()
        for t in pending:
            spec = running_map[t]
            if spec.task_id not in outcomes:
                st: SubagentStatus = "timed_out" if total_timed_out else "cancelled"
                err = f"total_timeout:{overall_timeout}s" if total_timed_out else "cancelled_by_fail_fast"
                outcomes[spec.task_id] = SubagentOutcome(spec.task_id, spec.agent_id, st, spec.required, error=err)

        active_cleans = [ct for ct in cleanup_tasks.values() if not ct.done()]
        if active_cleans:
            _, hung_c = await _wait_until(set(active_cleans), time.perf_counter() + clean_limit + 0.05)
            for ct in hung_c:
                ct.cancel()
                _track_orphan_task(ct)

    try:
        while pending:
            if time.perf_counter() >= global_deadline:
                total_timed_out = True
                stop_event.set()
                break
            wait_set: set[asyncio.Task[Any]] = set(pending)
            if not stop_waiter.done():
                wait_set.add(stop_waiter)
            done, _ = await _wait_until(wait_set, global_deadline, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                total_timed_out = True
                stop_event.set()
                break
            for fin in done:
                if fin is stop_waiter:
                    continue
                pending.discard(fin)
                spec = running_map[fin]
                out = SubagentOutcome(spec.task_id, spec.agent_id, "cancelled", spec.required, error="cancelled") if fin.cancelled() else fin.result()
                outcomes[spec.task_id] = out
                if fail_fast and spec.required and out.status != "ok":
                    stop_event.set()
            if stop_event.is_set():
                if pending and time.perf_counter() >= global_deadline:
                    total_timed_out = True
                break
    finally:
        stop_event.set()
        td = asyncio.create_task(_teardown(), name="subagent-teardown")
        _track_orphan_task(td)
        await asyncio.shield(td)
        if not stop_waiter.done():
            stop_waiter.cancel()
        _track_orphan_task(stop_waiter)

    total_timed_out = (
        total_timed_out
        or global_timed_out_flag[0]
        or any(o.status == "timed_out" and (o.error or "").startswith("total_timeout:") for o in outcomes.values())
    )
    missing_req = [t.task_id for t in task_list if t.required and outcomes[t.task_id].status != "ok"]
    # 全局超时、必需任务未成功、事后超预算、存在失控 Worker 或清理/预算结算报错，一律保守判本轮失败
    succeeded = (
        (not total_timed_out)
        and (not budget_exceeded_flag[0])
        and (not missing_req)
        and (not leaked_workers)
        and (not cleanup_errors)
    )
    return SubagentCoordinationReport(
        succeeded=succeeded,
        total_timed_out=total_timed_out,
        outcomes=outcomes,
        staged_proposal_ids=tuple(staged_all),
        cleanup_errors=cleanup_errors,
    )


def _self_test() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    arbiter = SingleWriterArbiter()
    arbiter.seed_resource("tenant_a", "order:PO-100", {"status": "draft", "qty": 50, "risk": "unknown"}, version=1)

    # 1. 并行子 Agent 仅产出草稿提案，运行期间正式表 0 写入
    async def run_workers() -> SubagentCoordinationReport:
        async def inventory_worker() -> dict[str, Any]:
            await asyncio.sleep(0.01)
            return {
                "summary": "华东仓库存核查完成",
                "artifacts": {"warehouse": "ec-1"},
                "proposals": [
                    WriteProposal(
                        proposal_id="prop-inv",
                        worker_id="inv_agent",
                        tenant_id="tenant_a",
                        target_resource="order:PO-100",
                        base_version=1,
                        idempotency_key="idem-inv-1",
                        patch={"warehouse": "ec-1"},
                        evidence_refs=("sql:inv-1",),
                    )
                ],
            }

        async def risk_worker() -> dict[str, Any]:
            await asyncio.sleep(0.01)
            return {
                "summary": "风控评分通过",
                "artifacts": {"score": 92},
                "proposals": [
                    WriteProposal(
                        proposal_id="prop-risk",
                        worker_id="risk_agent",
                        tenant_id="tenant_a",
                        target_resource="order:PO-100",
                        base_version=1,
                        idempotency_key="idem-risk-1",
                        patch={"risk": "low"},
                        evidence_refs=("rule:risk-92",),
                    )
                ],
            }

        return await run_coordinated_subagents(
            [
                SubagentTask("t-inv", "inv_agent", inventory_worker),
                SubagentTask("t-risk", "risk_agent", risk_worker),
            ],
            arbiter=arbiter,
            tenant_id="tenant_a",
            max_concurrency=2,
            default_task_timeout=1.0,
            total_timeout=2.0,
        )

    rep = asyncio.run(run_workers())
    assert rep.succeeded and len(rep.staged_proposal_ids) == 2
    assert arbiter.read_resource("tenant_a", "order:PO-100").version == 1  # 子 Agent 运行后正式表仍未改动

    # 2. 禁止子 Agent 直接写库
    try:
        arbiter.commit_proposal("tenant_a", "prop-inv", caller_role="subagent")
        raise AssertionError("应拒绝 subagent 直接写库")
    except PermissionError:
        pass

    # 3. 主控无冲突字段原子合并，版本升至 v2；重复提交幂等重放不二次升版
    merged = arbiter.merge_worker_drafts("tenant_a", ["prop-inv", "prop-risk"], caller_role="supervisor")
    assert merged.committed and not merged.replayed and merged.current_version == 2
    replayed = arbiter.merge_worker_drafts("tenant_a", ["prop-inv", "prop-risk"], caller_role="supervisor")
    assert replayed.committed and replayed.replayed and replayed.current_version == 2

    # 4. 两个 Worker 对同一字段写不同值被冲突拦截，0 静默覆盖
    p_a = WriteProposal("prop-qa", "w_a", "tenant_a", "order:PO-100", 2, "idem-qa", {"qty": 60})
    p_b = WriteProposal("prop-qb", "w_b", "tenant_a", "order:PO-100", 2, "idem-qb", {"qty": 80})
    arbiter.submit_draft(p_a, caller_role="worker")
    arbiter.submit_draft(p_b, caller_role="worker")
    clash = arbiter.merge_worker_drafts("tenant_a", ["prop-qa", "prop-qb"], caller_role="supervisor")
    assert (not clash.committed) and clash.status == "conflict_field_overlap" and clash.conflict_keys == ("qty",)
    assert arbiter.read_resource("tenant_a", "order:PO-100").data["qty"] == 50

    # 5. 过期版本号乐观锁拦截（deer-flow #9466）
    p_stale = WriteProposal("prop-stale", "w_c", "tenant_a", "order:PO-100", 1, "idem-stale", {"qty": 99})
    arbiter.submit_draft(p_stale, caller_role="worker")
    stale_res = arbiter.commit_proposal("tenant_a", "prop-stale", caller_role="supervisor")
    assert (not stale_res.committed) and stale_res.status == "conflict_stale_version"

    print("multi_agent_write_arbiter.py 自检全部通过！")


if __name__ == "__main__":
    _self_test()
