"""离线记忆巩固 Copy-on-Write 与三条件 CAS 切版护栏（零第三方依赖）。

解决四类真实长期记忆生产事故：
1. 离线巩固直接原地改写线上记忆索引引发读写撕裂，或分布式锁过期后慢任务醒来盲目覆写新版本；
2. 管理员/用户撤权删档后，在途离线巩固或滞后缓存重放旧候选，把已删除的敏感记忆「复活」；
3. 顶层预加载索引无限膨胀稀释系统指令（硬控 200 行与 25 KB 先到为准），或异常巩固大幅替换清空有效记忆；
4. 混淆业务失效时间 invalid_at 与事务失效时间 expired_at（关联 getzep/graphiti #2012 与文档澄清 PR #2175），
   以及删除 episode 后未同步清理衍生摘要或误删后续已重述事实（对齐 getzep/graphiti PR #2025/#2030 与 mem0 #4505）。

直接运行内置自检：
    python snippets/memory_consolidation_cas.py
"""

from __future__ import annotations

import math
import re
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone

_TOP_LINE_FACT_REF_RE = re.compile(r"^\[([^\[\]\s]+)\]\s+\S")
_VALID_TRUST_TIERS = frozenset({"verified_user", "verified_tool", "untrusted_external"})


def _require_non_empty_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} 必须为不含首尾空白的非空字符串，当前值: {value!r}")
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        raise ValueError(f"{label} 不能包含换行或控制字符: {value!r}")
    return value


def _require_positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} 必须为正整数，当前值: {value!r}")
    return value


def _require_finite_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} 必须为实数，当前值: {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} 必须为有限数值，当前值: {value!r}")
    return out


def _parse_iso_utc(raw: str | None, label: str) -> datetime | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} 必须为 ISO-8601 时间字符串或 None，当前值: {raw!r}")
    norm = raw.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    dt = datetime.fromisoformat(norm)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class TopIndexBudget:
    """顶层预加载索引的确定性体积与防误清空门禁（对齐 200 行 / 25 KB 工程预算）。"""

    max_lines: int = 200
    max_bytes: int = 25 * 1024
    max_drop_ratio: float = 0.50

    def __post_init__(self) -> None:
        _require_positive_int(self.max_lines, "max_lines")
        _require_positive_int(self.max_bytes, "max_bytes")
        ratio = _require_finite_float(self.max_drop_ratio, "max_drop_ratio")
        if not (0.0 <= ratio <= 1.0):
            raise ValueError("max_drop_ratio 必须在 [0.0, 1.0] 范围内")


@dataclass(frozen=True)
class MemoryFact:
    """带双时间轴与来源血缘的结构化记忆事实。

    - valid_at / invalid_at：事实在真实业务世界中的生效与终止时间；
    - expired_at：系统事务层将本条记录标废的时间（不可把未来的 invalid_at 提前标成已过期）。
    """

    fact_id: str
    tenant_id: str
    scope_id: str
    summary: str
    source_episode_ids: tuple[str, ...]
    valid_at: str | None = None
    invalid_at: str | None = None
    expired_at: str | None = None
    trust_tier: str = "verified_user"

    def __post_init__(self) -> None:
        _require_non_empty_id(self.fact_id, "fact_id")
        _require_non_empty_id(self.tenant_id, "tenant_id")
        _require_non_empty_id(self.scope_id, "scope_id")
        if self.trust_tier not in _VALID_TRUST_TIERS:
            raise ValueError(f"fact {self.fact_id!r} 的 trust_tier 非法: {self.trust_tier!r}")
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValueError(f"fact {self.fact_id!r} 的 summary 不能为空")
        if not isinstance(self.source_episode_ids, Sequence) or isinstance(
            self.source_episode_ids, (str, bytes, bytearray)
        ):
            raise TypeError(f"fact {self.fact_id!r} 的 source_episode_ids 必须为序列，不能传字符串/映射/迭代器")
        seen: list[str] = []
        for ep in self.source_episode_ids:
            clean_ep = _require_non_empty_id(ep, "source_episode_id")
            if clean_ep not in seen:
                seen.append(clean_ep)
        if not seen:
            raise ValueError(f"fact {self.fact_id!r} 必须保留至少一条来源 episode 血缘（防删档漏清）")
        object.__setattr__(self, "source_episode_ids", tuple(seen))

        v_dt = _parse_iso_utc(self.valid_at, "valid_at")
        inv_dt = _parse_iso_utc(self.invalid_at, "invalid_at")
        _parse_iso_utc(self.expired_at, "expired_at")
        if v_dt is not None and inv_dt is not None and inv_dt < v_dt:
            raise ValueError(f"fact {self.fact_id!r} 的 invalid_at 早于 valid_at")

    def is_active_at(self, at_iso: str) -> bool:
        """按双时间轴判定事实在指定时刻是否仍然有效。"""
        if self.expired_at is not None:
            return False
        at_dt = _parse_iso_utc(at_iso, "at_iso")
        assert at_dt is not None
        v_dt = _parse_iso_utc(self.valid_at, "valid_at")
        inv_dt = _parse_iso_utc(self.invalid_at, "invalid_at")
        if v_dt is not None and at_dt < v_dt:
            return False
        if inv_dt is not None and at_dt >= inv_dt:
            return False
        return True


@dataclass(frozen=True)
class MemoryStoreSnapshot:
    """线上查询只读的不可变记忆快照。"""

    tenant_id: str
    scope_id: str
    version: int
    revocation_gen: int
    facts: tuple[MemoryFact, ...]
    top_index_lines: tuple[str, ...]
    derived_summary: str


@dataclass(frozen=True)
class ConsolidationLease:
    """离线巩固租约：携带单调递增围栏令牌与起跑快照版本/撤权代次。"""

    tenant_id: str
    scope_id: str
    worker_id: str
    fencing_token: int
    base_version: int
    base_revocation_gen: int
    expires_at: float

    def __post_init__(self) -> None:
        _require_non_empty_id(self.tenant_id, "tenant_id")
        _require_non_empty_id(self.scope_id, "scope_id")
        _require_non_empty_id(self.worker_id, "worker_id")
        _require_positive_int(self.fencing_token, "fencing_token")
        _require_positive_int(self.base_version, "base_version")
        _require_positive_int(self.base_revocation_gen, "base_revocation_gen")
        _require_finite_float(self.expires_at, "expires_at")


@dataclass(frozen=True)
class CommitResult:
    """三条件 CAS 切版回执。"""

    committed: bool
    version: int
    revocation_gen: int
    reason: str | None = None


def validate_candidate_index(
    lines: Sequence[str],
    *,
    previous_active_ids: Sequence[str] | set[str] | frozenset[str],
    candidate_active_ids: Sequence[str] | set[str] | frozenset[str],
    budget: TopIndexBudget,
    allow_large_drop: bool = False,
) -> tuple[str, ...]:
    """切版前确定性门禁：校验行数/字节、归属标签 `[fact_id]`、禁内嵌换行及原有活跃 ID 流失熔断。"""
    if not isinstance(lines, Sequence) or isinstance(lines, (str, bytes, bytearray)):
        raise TypeError("top_index_lines 必须为行序列，不能直接传字符串或非序列对象")
    if not isinstance(allow_large_drop, bool):
        raise TypeError("allow_large_drop 必须为 bool")

    prev_ids = set(previous_active_ids)
    next_ids = set(candidate_active_ids)
    cleaned: list[str] = []
    for idx, line in enumerate(lines):
        if not isinstance(line, str):
            raise TypeError(f"top_index_lines[{idx}] 必须为 str")
        if "\n" in line or "\r" in line:
            raise ValueError(f"top_index_lines[{idx}] 包含换行符，易绕过行数上限检查")
        stripped = line.strip()
        if not stripped:
            continue
        ref_match = _TOP_LINE_FACT_REF_RE.match(stripped)
        if ref_match is None or ref_match.group(1) not in next_ids:
            raise ValueError(
                f"top_index_lines[{idx}] 必须以活跃事实标签 `[fact_id] ...` 开头（防撤权后残留孤儿行）"
            )
        cleaned.append(stripped)

    if len(cleaned) > budget.max_lines:
        raise ValueError(f"顶层索引行数超限: {len(cleaned)} > {budget.max_lines}")
    payload_bytes = len("\n".join(cleaned).encode("utf-8"))
    if payload_bytes > budget.max_bytes:
        raise ValueError(f"顶层索引字节数超限: {payload_bytes} > {budget.max_bytes}")

    # 按原有活跃 fact_id 流失率判断，防止「删光旧 ID 再填等量新 ID」绕过防清空熔断
    if prev_ids and not allow_large_drop:
        dropped = len(prev_ids - next_ids)
        drop_ratio = dropped / len(prev_ids)
        if drop_ratio > budget.max_drop_ratio:
            raise ValueError(
                f"单次巩固既有活跃事实流失过大({dropped}/{len(prev_ids)}={drop_ratio:.0%} "
                f"> {budget.max_drop_ratio:.0%})，已熔断防误清空"
            )
    return tuple(cleaned)


def _default_summary_rebuilder(facts: Sequence[MemoryFact], *, at_iso: str | None = None) -> str:
    if at_iso is not None:
        active = [f.summary for f in facts if f.is_active_at(at_iso)]
    else:
        active = [f.summary for f in facts if f.expired_at is None]
    return "；".join(active) if active else ""


class _ScopeState:
    def __init__(self, tenant_id: str, scope_id: str) -> None:
        self.snapshot = MemoryStoreSnapshot(
            tenant_id=tenant_id,
            scope_id=scope_id,
            version=1,
            revocation_gen=1,
            facts=(),
            top_index_lines=(),
            derived_summary="",
        )
        self.active_fencing_token: int = 0
        self.lease_worker_id: str | None = None
        self.lease_expires_at: float = -math.inf
        self.revoked_episodes: set[str] = set()


class ConsolidationStore:
    """线程安全的 Copy-on-Write + 三条件 CAS 离线巩固与联动撤权存储。"""

    def __init__(self) -> None:
        # 使用 RLock 防止 summary_rebuilder 回调内重入 read_snapshot 引发自死锁
        self._lock = threading.RLock()
        self._scopes: dict[tuple[str, str], _ScopeState] = {}

    def _get_or_create_unlocked(self, tenant_id: str, scope_id: str) -> _ScopeState:
        key = (
            _require_non_empty_id(tenant_id, "tenant_id"),
            _require_non_empty_id(scope_id, "scope_id"),
        )
        state = self._scopes.get(key)
        if state is None:
            state = _ScopeState(key[0], key[1])
            self._scopes[key] = state
        return state

    def read_snapshot(self, tenant_id: str, scope_id: str) -> MemoryStoreSnapshot:
        """线上查询全程只读不可变快照，绝不读到巩固中的半成品。"""
        with self._lock:
            return self._get_or_create_unlocked(tenant_id, scope_id).snapshot

    def acquire_lease(
        self,
        tenant_id: str,
        scope_id: str,
        *,
        worker_id: str,
        ttl_seconds: float = 30.0,
        now: float | None = None,
    ) -> ConsolidationLease | None:
        """申请单作用域离线巩固租约；旧租约未过期时返回 None，过期后递增围栏令牌接管。"""
        clean_worker = _require_non_empty_id(worker_id, "worker_id")
        ttl = _require_finite_float(ttl_seconds, "ttl_seconds")
        if ttl <= 0.0:
            raise ValueError("ttl_seconds 必须大于 0")
        explicit_now = None if now is None else _require_finite_float(now, "now")

        with self._lock:
            ts = time.monotonic() if explicit_now is None else explicit_now
            state = self._get_or_create_unlocked(tenant_id, scope_id)
            if state.lease_worker_id is not None and ts < state.lease_expires_at:
                return None
            expires_at = ts + ttl
            if not math.isfinite(expires_at):
                raise ValueError("租约过期时间戳溢出（非有限值）")
            # 租约空闲或已超时：单调递增围栏令牌，自动废止上一任滞后 Worker 的写权限
            state.active_fencing_token += 1
            state.lease_worker_id = clean_worker
            state.lease_expires_at = expires_at
            snap = state.snapshot
            return ConsolidationLease(
                tenant_id=snap.tenant_id,
                scope_id=snap.scope_id,
                worker_id=clean_worker,
                fencing_token=state.active_fencing_token,
                base_version=snap.version,
                base_revocation_gen=snap.revocation_gen,
                expires_at=state.lease_expires_at,
            )

    def commit_consolidation(
        self,
        lease: ConsolidationLease,
        candidate_facts: Sequence[MemoryFact],
        candidate_top_lines: Sequence[str],
        *,
        derived_summary: str | None = None,
        budget: TopIndexBudget | None = None,
        now: float | None = None,
        at_iso: str | None = None,
        allow_large_drop: bool = False,
    ) -> CommitResult:
        """先在候选副本上执行确定性门禁，再在同一临界区内做三条件 CAS 原子切版。"""
        explicit_now = None if now is None else _require_finite_float(now, "now")
        active_budget = budget or TopIndexBudget()
        effective_at_iso = datetime.now(timezone.utc).isoformat() if at_iso is None else at_iso
        check_dt = _parse_iso_utc(effective_at_iso, "at_iso")
        assert check_dt is not None
        if derived_summary is not None and not isinstance(derived_summary, str):
            raise TypeError(f"derived_summary 必须为 str 或 None，当前类型: {type(derived_summary).__name__}")
        if not isinstance(candidate_facts, Sequence) or isinstance(candidate_facts, (str, bytes, bytearray)):
            raise TypeError("candidate_facts 必须为 MemoryFact 序列")

        # 1. 候选副本强校验（归属一致、fact_id 唯一、双时间轴未把未来 invalid_at 错标已过期）
        fact_tuple = tuple(candidate_facts)
        seen_ids: set[str] = set()
        for fact in fact_tuple:
            if not isinstance(fact, MemoryFact):
                raise TypeError(f"candidate_facts 元素必须为 MemoryFact，当前: {type(fact).__name__}")
            if fact.tenant_id != lease.tenant_id or fact.scope_id != lease.scope_id:
                raise ValueError(
                    f"候选事实 {fact.fact_id!r} 越界归属 ({fact.tenant_id}:{fact.scope_id})，"
                    f"预期 ({lease.tenant_id}:{lease.scope_id})"
                )
            if fact.fact_id in seen_ids:
                raise ValueError(f"候选副本包含重复 fact_id: {fact.fact_id!r}")
            seen_ids.add(fact.fact_id)
            if fact.invalid_at is not None and fact.expired_at is not None:
                inv_dt = _parse_iso_utc(fact.invalid_at, "invalid_at")
                exp_dt = _parse_iso_utc(fact.expired_at, "expired_at")
                assert inv_dt is not None and exp_dt is not None
                if inv_dt > check_dt and exp_dt <= check_dt:
                    raise ValueError(
                        f"fact {fact.fact_id!r} 的业务失效时间 invalid_at 位于未来({fact.invalid_at})，"
                        "不可提前标为事务过期 expired_at"
                    )

        with self._lock:
            # 进锁后再读单调时钟，防止锁竞争阻塞导致租约已过期却沿用锁外旧时间提交
            ts = time.monotonic() if explicit_now is None else explicit_now
            state = self._get_or_create_unlocked(lease.tenant_id, lease.scope_id)
            snap = state.snapshot

            # 2. 三条件 CAS：先查撤权代次，再查围栏令牌/租约有效期与现行版本
            if snap.revocation_gen != lease.base_revocation_gen:
                return CommitResult(False, snap.version, snap.revocation_gen, "revocation_gen_changed")
            if lease.fencing_token != state.active_fencing_token or state.lease_worker_id != lease.worker_id:
                return CommitResult(False, snap.version, snap.revocation_gen, "stale_fencing_token")
            if ts >= state.lease_expires_at:
                return CommitResult(False, snap.version, snap.revocation_gen, "lease_expired")
            if snap.version != lease.base_version:
                return CommitResult(False, snap.version, snap.revocation_gen, "version_conflict")

            # 2.5 拦截滞后缓存重放已撤权 episode（即便新申请了租约也绝不复活已删会话）
            for fact in fact_tuple:
                if any(ep in state.revoked_episodes for ep in fact.source_episode_ids):
                    return CommitResult(False, snap.version, snap.revocation_gen, "revoked_episode_present")

            # 3. 确定性门禁校验（行数、字节、活跃 `[fact_id]` 归属、外部不可信零提权、既有活跃 ID 流失熔断）
            prev_active = {f.fact_id for f in snap.facts if f.is_active_at(effective_at_iso)}
            next_active_map = {f.fact_id: f for f in fact_tuple if f.is_active_at(effective_at_iso)}

            clean_lines = validate_candidate_index(
                candidate_top_lines,
                previous_active_ids=prev_active,
                candidate_active_ids=set(next_active_map),
                budget=active_budget,
                allow_large_drop=allow_large_drop,
            )
            # 防止夜间离线巩固把外部不可信来源（untrusted_external）提权写入顶层预加载索引
            for line in clean_lines:
                ref_match = _TOP_LINE_FACT_REF_RE.match(line)
                assert ref_match is not None
                if next_active_map[ref_match.group(1)].trust_tier == "untrusted_external":
                    raise ValueError(
                        f"外部不可信来源事实 [{ref_match.group(1)}] 严禁经离线巩固写入顶层预加载索引"
                    )
            final_summary = (
                _default_summary_rebuilder(fact_tuple, at_iso=effective_at_iso)
                if derived_summary is None
                else derived_summary.strip()
            )

            # 4. 原子切换不可变快照并释放租约
            state.snapshot = MemoryStoreSnapshot(
                tenant_id=snap.tenant_id,
                scope_id=snap.scope_id,
                version=snap.version + 1,
                revocation_gen=snap.revocation_gen,
                facts=fact_tuple,
                top_index_lines=clean_lines,
                derived_summary=final_summary,
            )
            state.lease_worker_id = None
            state.lease_expires_at = -math.inf
            return CommitResult(True, state.snapshot.version, state.snapshot.revocation_gen, None)

    def revoke_episode(
        self,
        tenant_id: str,
        scope_id: str,
        episode_id: str,
        *,
        at_iso: str | None = None,
        summary_rebuilder: Callable[[Sequence[MemoryFact]], str] | None = None,
    ) -> MemoryStoreSnapshot:
        """按来源血缘撤权删除：保留后续重述事实、同步重建衍生摘要、递增 revocation_gen 并永久拉黑该 episode。"""
        target_ep = _require_non_empty_id(episode_id, "episode_id")
        effective_at_iso = datetime.now(timezone.utc).isoformat() if at_iso is None else at_iso
        _parse_iso_utc(effective_at_iso, "at_iso")
        rebuilder = summary_rebuilder or (lambda fs: _default_summary_rebuilder(fs, at_iso=effective_at_iso))

        with self._lock:
            state = self._get_or_create_unlocked(tenant_id, scope_id)
            snap = state.snapshot

            surviving: list[MemoryFact] = []
            removed_fact_ids: set[str] = set()
            for fact in snap.facts:
                remaining_eps = tuple(ep for ep in fact.source_episode_ids if ep != target_ep)
                if remaining_eps:
                    # 仍被其他活跃 episode 重述的事实须保留并仅剥离已删血缘（对齐 graphiti #2025）
                    surviving.append(replace(fact, source_episode_ids=remaining_eps))
                else:
                    removed_fact_ids.add(fact.fact_id)

            # 传入不可变 tuple，防止回调篡改或塞入跨租户事实；若重建失败直接抛错保持原子回滚
            surviving_tuple = tuple(surviving)
            rebuilt_summary = rebuilder(surviving_tuple)
            if not isinstance(rebuilt_summary, str):
                raise TypeError("summary_rebuilder 必须返回字符串")

            surviving_lines = tuple(
                line for line in snap.top_index_lines
                if not any(line.startswith(f"[{fid}]") for fid in removed_fact_ids)
            )

            # 记录已撤权 episode、递增 revocation_gen 与 version，并废止当前在途租约防复活
            state.revoked_episodes.add(target_ep)
            state.active_fencing_token += 1
            state.lease_worker_id = None
            state.lease_expires_at = -math.inf
            state.snapshot = MemoryStoreSnapshot(
                tenant_id=snap.tenant_id,
                scope_id=snap.scope_id,
                version=snap.version + 1,
                revocation_gen=snap.revocation_gen + 1,
                facts=surviving_tuple,
                top_index_lines=surviving_lines,
                derived_summary=rebuilt_summary.strip(),
            )
            return state.snapshot


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    store = ConsolidationStore()
    lease1 = store.acquire_lease("t_acme", "proj_a", worker_id="w1", ttl_seconds=10.0, now=100.0)
    assert lease1 is not None

    # 1. 首次巩固：含未来 invalid_at 的有效事实，不提前标为 expired_at
    f1 = MemoryFact("f1", "t_acme", "proj_a", "生产接口超时上限 300ms", ("ep-1", "ep-2"))
    f2 = MemoryFact(
        "f2",
        "t_acme",
        "proj_a",
        "临时限流阈值 2000 req/s",
        ("ep-1",),
        valid_at="2025-01-01T00:00:00Z",
        invalid_at="2030-01-01T00:00:00Z",
    )
    res1 = store.commit_consolidation(
        lease1,
        [f1, f2],
        ["[f1] 生产接口超时上限 300ms", "[f2] 临时限流阈值 2000 req/s"],
        now=102.0,
        at_iso="2025-06-01T00:00:00Z",
    )
    assert res1.committed and res1.version == 2
    assert f2.is_active_at("2025-06-01T00:00:00Z")

    # 2. 在途慢任务遇到管理员撤权 ep-1：f1 被 ep-2 重述须保留，f2 删除且摘要重建，慢任务 CAS 被拦截
    slow_lease = store.acquire_lease("t_acme", "proj_a", worker_id="w_slow", ttl_seconds=30.0, now=110.0)
    assert slow_lease is not None
    after_revoke = store.revoke_episode("t_acme", "proj_a", "ep-1")
    assert [f.fact_id for f in after_revoke.facts] == ["f1"]
    assert after_revoke.facts[0].source_episode_ids == ("ep-2",)
    assert "2000 req/s" not in after_revoke.derived_summary
    assert all(not line.startswith("[f2]") for line in after_revoke.top_index_lines)

    stale_commit = store.commit_consolidation(
        slow_lease,
        [f1, f2],
        ["[f1] 生产接口超时上限 300ms", "[f2] 临时限流阈值 2000 req/s"],
        now=115.0,
    )
    assert not stale_commit.committed and stale_commit.reason == "revocation_gen_changed"

    # 3. 即便滞后管道新申请租约试图重放已撤权 ep-1，仍被 revoked_episode_present 拦截防复活
    replay_lease = store.acquire_lease("t_acme", "proj_a", worker_id="w_replay", ttl_seconds=30.0, now=120.0)
    assert replay_lease is not None
    replay_commit = store.commit_consolidation(
        replay_lease,
        [f1, f2],
        ["[f1] 生产接口超时上限 300ms", "[f2] 临时限流阈值 2000 req/s"],
        now=121.0,
    )
    assert not replay_commit.committed and replay_commit.reason == "revoked_episode_present"

    print(
        f"自检通过：版本={after_revoke.version} | 撤权代次={after_revoke.revocation_gen} | "
        f"重述保留={[f.fact_id for f in after_revoke.facts]} | 慢任务拦截={stale_commit.reason} | "
        f"重放拦截={replay_commit.reason}"
    )
