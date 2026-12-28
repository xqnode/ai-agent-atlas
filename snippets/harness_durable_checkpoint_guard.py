"""Harness 长任务显式权威状态机、持久化检查点、租约围栏与崩溃恢复守卫（零第三方依赖，兼容 Python 3.10+）。

解决长任务 Agent 跨进程崩溃、超时抢占与挂起恢复时的六类真实线上事故：
1. 仅靠对话历史 `messages` 推断任务进度，或在恢复时重建运行导致 Token/步数/费用预算归零，以及单进程内存计数
   在分布式重放中丢失（对齐 pydantic/pydantic-ai PR #16826 / #11413 / #11406 / #18372）；
2. 检查点反序列化未做 Schema 版本演进与完整性校验，版本升级后老线程恢复直接崩溃或格式失配，或保存时
   重序列化整段消息历史拖垮延迟（对齐 langchain-ai/langgraph PR #7582 / #9772 / #10097，
   openai/openai-agents-python PR #5628，pydantic/pydantic-ai PR #15577）；
3. 检查点数据库落在 Agent 可写工作区内，模型调 `edit_file` 篡改自己的断点恢复账本
   （对齐 pydantic/pydantic-ai PR #17874）；
4. 崩溃发生在已派发写工具但未落盘回执的窗口，恢复时盲目重跑导致重复扣款或遗漏并发乱序事件幂等键，
   或派生分支误重放废弃分支/同一步更晚提交的副作用（对齐 pydantic/pydantic-ai PR #18818 / #19741 / #14642 / #16814，
   openai/openai-agents-python PR #6976 / #7020，langchain-ai/langgraph PR #8548 / #9315）；
5. Worker 崩溃或网络分区后留下孤儿任务锁死，失联旧 Worker 或裁剪后复用的同 ID 旧租约覆写新进度，以及跨网络
   I/O 长持数据库事务引发连接池 `idle in transaction`（对齐 bytedance/deer-flow PR #7093 / #6876，
   langgenius/dify PR #47716，OpenHands/OpenHands PR #14637，temporalio/sdk-python PR #1643）；
6. 过期挂起句柄被无限盲目重试，触达预算边界时直接抛异常丢弃前序工作，或清理脚本误删被复用的活跃 `run_id`
   （对齐 pydantic/pydantic-ai PR #14787 / #13670 / #14164 / #16459 / #19093，langchain-ai/langgraph PR #9290）。

与 ``snippets/agent_loop_circuit_breaker.py``、``snippets/hitl_approval_checkpoint_guard.py`` 互补定位：
- ``agent_loop_circuit_breaker.py`` 负责并发运行内的在途费用/步数原子预占与检环；
- ``hitl_approval_checkpoint_guard.py`` 负责高危写操作人工审批暂停、过期证据复核与单事务审批提交；
- 本模块提供跨进程/跨重启的持久化状态底座：SQLite 隔离存储、Schema v1->v2 迁移与载荷完整性校验、
  跨裁剪持续递增的单调围栏令牌（fencing token）+ 运行代次（run_generation）防 ABA 覆写、短事务锁内取时、
  单调非降累积预算与收尾判定、无歧义哈希副作用预写账本与崩溃 ``unknown_outcome`` 对账恢复、按单调提交序号
  精确分叉（同租户隔离）及安全终态裁剪。

能力边界说明：
- 本守卫提供持久化状态机、围栏租约与副作用账本原语；调用方需在业务层接入：并发在途预算预占（配合第 04 章
  ``SharedUsageTracker``）、收尾轮禁用业务工具但保留工具 Schema 的模型请求装配、审批通过后的显式恢复入口
  ``resume_after_hitl_approval``，以及多副本集群迁移至 PostgreSQL（行锁 + 服务端时钟）或 Temporal。
- 载荷与 SHA-256 校验和同库存放，用于可靠发现存储损坏与非同步改写（防可信存储外的恶意篡改需额外 KMS/HMAC）。

直接运行内置自检：
    python snippets/harness_durable_checkpoint_guard.py
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Literal

CHECKPOINT_SCHEMA_VERSION = 2

RunStatus = Literal[
    "pending",
    "running",
    "paused_hitl",
    "needs_reconcile",
    "failed_retryable",
    "verified_done",
    "degraded_unverified",
    "limit_wrapped_up",
    "failed_terminal",
    "cancelled",
]

TERMINAL_RUN_STATUSES: frozenset[str] = frozenset(
    {"verified_done", "degraded_unverified", "limit_wrapped_up", "failed_terminal", "cancelled"}
)
ACTIVE_RUN_STATUSES: frozenset[str] = frozenset(
    {"pending", "running", "paused_hitl", "needs_reconcile", "failed_retryable"}
)
NON_RETRYABLE_ERROR_KINDS: frozenset[str] = frozenset(
    {
        "suspended_response_expired",
        "budget_exhausted",
        "schema_corrupted",
        "lease_fenced",
        "policy_denied",
        "unsafe_cancel_state",
        "invalid_input",
    }
)

ALLOWED_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"running", "cancelled", "failed_terminal"}),
    "running": frozenset(
        {
            "running",
            "paused_hitl",
            "needs_reconcile",
            "failed_retryable",
            "verified_done",
            "degraded_unverified",
            "limit_wrapped_up",
            "failed_terminal",
            "cancelled",
        }
    ),
    # paused_hitl 不能经普通 save_checkpoint 跳回 running，须走显式 resume_after_hitl_approval
    "paused_hitl": frozenset({"cancelled", "failed_terminal", "limit_wrapped_up"}),
    "needs_reconcile": frozenset({"running", "degraded_unverified", "limit_wrapped_up", "failed_terminal", "cancelled"}),
    "failed_retryable": frozenset(
        {"running", "needs_reconcile", "degraded_unverified", "failed_terminal", "cancelled", "limit_wrapped_up"}
    ),
    "verified_done": frozenset(),
    "degraded_unverified": frozenset(),
    "limit_wrapped_up": frozenset(),
    "failed_terminal": frozenset(),
    "cancelled": frozenset(),
}


class DurableCheckpointError(RuntimeError):
    """持久化检查点、租约围栏或状态机错误基类。"""


class LeaseFencedError(DurableCheckpointError):
    """旧 Worker 持有的租约、围栏令牌或运行代次已过期/被接管，拒绝覆盖新状态。"""


class CheckpointIntegrityError(DurableCheckpointError):
    """检查点校验和损坏、元数据失配、不支持的 Schema 版本或非法状态迁移。"""


class NonRetryableRunError(DurableCheckpointError):
    """不可通过盲目重试恢复的运行错误（如过期挂起句柄、超预算或损坏状态）。"""


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_json(obj: Any) -> str:
    return _sha256_text(_canonical_json(obj))


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须为非空字符串")
    if value != value.strip():
        raise ValueError(f"{label} 不允许包含首尾空白")
    return value


def _require_non_negative_int(value: Any, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} 必须为非负整数")
    return value


def _require_positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} 必须为正整数")
    return value


def _require_non_negative_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须为非负有限数值")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} 超出有限浮点范围") from exc
    if not math.isfinite(out) or out < 0.0:
        raise ValueError(f"{label} 必须为非负有限数值")
    return out


def _require_positive_float(value: Any, label: str) -> float:
    out = _require_non_negative_float(value, label)
    if out <= 0.0:
        raise ValueError(f"{label} 必须为正有限数值")
    return out


@dataclass(frozen=True)
class HarnessRuntimeConfig:
    """统一的 LLM_* + HARNESS_* 运行时配置（禁止硬编码密钥或旧前缀）。"""

    llm_base_url: str
    llm_model: str
    llm_api_key_present: bool
    lease_ttl_seconds: float = 30.0
    max_steps: int = 20
    max_tool_calls: int = 30
    max_cost_usd: float = 1.0
    max_wall_seconds: float = 300.0


def load_harness_runtime_config_from_env(
    env: Mapping[str, str] | None = None,
) -> HarnessRuntimeConfig:
    """从环境变量加载 Harness 与 LLM_* 配置，并对数值上下限做严格校验。"""
    source = os.environ if env is None else env
    base_url = (source.get("LLM_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
    model = (source.get("LLM_MODEL") or "qwen3.7-flash").strip()
    api_key = (source.get("LLM_API_KEY") or "").strip()

    def _parse_int(key: str, default: int) -> int:
        raw = source.get(key)
        if raw is None or not raw.strip():
            return default
        try:
            val = int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"{key} 必须为正整数，当前值: {raw!r}") from exc
        return _require_positive_int(val, key)

    def _parse_float(key: str, default: float) -> float:
        raw = source.get(key)
        if raw is None or not raw.strip():
            return default
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"{key} 必须为正有限数值，当前值: {raw!r}") from exc
        return _require_positive_float(val, key)

    return HarnessRuntimeConfig(
        llm_base_url=base_url,
        llm_model=model,
        llm_api_key_present=bool(api_key),
        lease_ttl_seconds=_parse_float("HARNESS_LEASE_TTL_SECONDS", 30.0),
        max_steps=_parse_int("HARNESS_MAX_STEPS", 20),
        max_tool_calls=_parse_int("HARNESS_MAX_TOOL_CALLS", 30),
        max_cost_usd=_parse_float("HARNESS_MAX_COST_USD", 1.0),
        max_wall_seconds=_parse_float("HARNESS_MAX_WALL_SECONDS", 300.0),
    )


def assert_protected_checkpoint_path(
    db_path: str | Path,
    *,
    agent_writable_workspace: str | Path | None = None,
) -> Path:
    """确保检查点数据库位于 Agent 可写工作区之外（对齐 pydantic-ai #17874）。"""
    if str(db_path) == ":memory:":
        return Path(":memory:")
    resolved_db = Path(db_path).resolve()
    if agent_writable_workspace is not None:
        resolved_ws = Path(agent_writable_workspace).resolve()
        try:
            resolved_db.relative_to(resolved_ws)
        except ValueError:
            return resolved_db
        raise CheckpointIntegrityError(
            "检查点数据库禁止放在 Agent 可写工作区目录内，防止模型调用文件写入工具篡改恢复账本"
        )
    return resolved_db


def derive_deterministic_run_id(task_id: str, agent_name: str, invocation_index: int = 0) -> str:
    """由外层任务 ID 派生无歧义稳定 run_id，防分隔符碰撞与崩溃重入脱离原账本（对齐 pydantic-ai #14642）。"""
    tid = _require_non_empty_str(task_id, "task_id")
    aname = _require_non_empty_str(agent_name, "agent_name")
    idx = _require_non_negative_int(invocation_index, "invocation_index")
    digest = _sha256_json([tid, aname, idx])[:24]
    return f"run_{digest}"


def build_deterministic_effect_key(run_id: str, step_index: int, tool_call_id: str) -> str:
    """用规范 JSON 元组哈希构造无歧义、与并行完成顺序无关的副作用身份键（对齐 pydantic-ai #19741）。"""
    rid = _require_non_empty_str(run_id, "run_id")
    sidx = _require_non_negative_int(step_index, "step_index")
    cid = _require_non_empty_str(tool_call_id, "tool_call_id")
    digest = _sha256_json([rid, sidx, cid])[:32]
    return f"eff_{digest}"


def is_error_retryable(error_kind: str) -> bool:
    """区分可重试瞬态故障与不可重试终态错误（对齐 pydantic-ai #14787）。"""
    cleaned = _require_non_empty_str(error_kind, "error_kind").lower()
    return cleaned not in NON_RETRYABLE_ERROR_KINDS


@dataclass(frozen=True)
class PersistentBudgetState:
    """跨进程重启持续累积的四维硬预算账本（上限冻结、已用量单调不降）。"""

    max_steps: int
    max_tool_calls: int
    max_tokens: int
    max_cost_usd: float
    max_wall_seconds: float
    used_steps: int = 0
    used_tool_calls: int = 0
    used_tokens: int = 0
    used_cost_usd: float = 0.0
    used_wall_seconds: float = 0.0

    def __post_init__(self) -> None:
        _require_positive_int(self.max_steps, "max_steps")
        _require_positive_int(self.max_tool_calls, "max_tool_calls")
        _require_positive_int(self.max_tokens, "max_tokens")
        _require_positive_float(self.max_cost_usd, "max_cost_usd")
        _require_positive_float(self.max_wall_seconds, "max_wall_seconds")
        _require_non_negative_int(self.used_steps, "used_steps")
        _require_non_negative_int(self.used_tool_calls, "used_tool_calls")
        _require_non_negative_int(self.used_tokens, "used_tokens")
        _require_non_negative_float(self.used_cost_usd, "used_cost_usd")
        _require_non_negative_float(self.used_wall_seconds, "used_wall_seconds")

    @property
    def remaining_steps(self) -> int:
        return max(0, self.max_steps - self.used_steps)

    @property
    def remaining_tool_calls(self) -> int:
        return max(0, self.max_tool_calls - self.used_tool_calls)

    @property
    def remaining_tokens(self) -> int:
        return max(0, self.max_tokens - self.used_tokens)

    @property
    def remaining_cost_usd(self) -> float:
        return max(0.0, round(self.max_cost_usd - self.used_cost_usd, 8))

    @property
    def remaining_wall_seconds(self) -> float:
        return max(0.0, round(self.max_wall_seconds - self.used_wall_seconds, 6))

    def is_exhausted(self) -> tuple[bool, str | None]:
        if self.used_steps >= self.max_steps:
            return True, "step_limit"
        if self.used_tool_calls >= self.max_tool_calls:
            return True, "tool_calls_limit"
        if self.used_tokens >= self.max_tokens:
            return True, "token_limit"
        if self.used_cost_usd >= self.max_cost_usd:
            return True, "cost_limit"
        if self.used_wall_seconds >= self.max_wall_seconds:
            return True, "wall_time_limit"
        return False, None

    def should_wrap_up(
        self,
        *,
        projected_step_tokens: int = 0,
        projected_step_cost_usd: float = 0.0,
        projected_step_wall_seconds: float = 0.0,
        compaction_steps_already_charged: int = 0,
    ) -> tuple[bool, str | None]:
        """判断是否已耗尽或仅剩最后一轮收尾额度，返回收尾判定供调用方装配无业务工具请求（对齐 pydantic-ai #13670/#14164/#16459）。"""
        _require_non_negative_int(projected_step_tokens, "projected_step_tokens")
        _require_non_negative_float(projected_step_cost_usd, "projected_step_cost_usd")
        _require_non_negative_float(projected_step_wall_seconds, "projected_step_wall_seconds")
        _require_non_negative_int(compaction_steps_already_charged, "compaction_steps_already_charged")

        exhausted, ex_reason = self.is_exhausted()
        if exhausted:
            return True, ex_reason

        effective_steps = self.used_steps + compaction_steps_already_charged
        if self.max_steps - effective_steps <= 1:
            return True, "step_limit"
        if self.remaining_tool_calls <= 0:
            return True, "tool_calls_limit"
        if projected_step_tokens > 0 and self.remaining_tokens <= projected_step_tokens:
            return True, "token_limit"
        if projected_step_cost_usd > 0 and self.remaining_cost_usd <= projected_step_cost_usd:
            return True, "cost_limit"
        if projected_step_wall_seconds > 0 and self.remaining_wall_seconds <= projected_step_wall_seconds:
            return True, "wall_time_limit"
        return False, None

    def assert_monotonic_from(self, previous: PersistentBudgetState) -> None:
        """校验预算上限不可被普通检查点改写，且累计消耗单调非降（防止旧快照覆写归零）。"""
        if (
            self.max_steps != previous.max_steps
            or self.max_tool_calls != previous.max_tool_calls
            or self.max_tokens != previous.max_tokens
            or self.max_cost_usd != previous.max_cost_usd
            or self.max_wall_seconds != previous.max_wall_seconds
        ):
            raise CheckpointIntegrityError("普通检查点保存禁止篡改预算上限")
        if (
            self.used_steps < previous.used_steps
            or self.used_tool_calls < previous.used_tool_calls
            or self.used_tokens < previous.used_tokens
            or self.used_cost_usd < previous.used_cost_usd
            or self.used_wall_seconds < previous.used_wall_seconds
        ):
            raise CheckpointIntegrityError("检查点已消耗预算禁止回退，拒绝覆盖为更小历史值")

    def charge(
        self,
        *,
        steps: int = 0,
        tool_calls: int = 0,
        tokens: int = 0,
        cost_usd: float = 0.0,
        wall_seconds: float = 0.0,
    ) -> PersistentBudgetState:
        return PersistentBudgetState(
            max_steps=self.max_steps,
            max_tool_calls=self.max_tool_calls,
            max_tokens=self.max_tokens,
            max_cost_usd=self.max_cost_usd,
            max_wall_seconds=self.max_wall_seconds,
            used_steps=self.used_steps + _require_non_negative_int(steps, "steps"),
            used_tool_calls=self.used_tool_calls + _require_non_negative_int(tool_calls, "tool_calls"),
            used_tokens=self.used_tokens + _require_non_negative_int(tokens, "tokens"),
            used_cost_usd=round(self.used_cost_usd + _require_non_negative_float(cost_usd, "cost_usd"), 8),
            used_wall_seconds=round(
                self.used_wall_seconds + _require_non_negative_float(wall_seconds, "wall_seconds"),
                6,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "max_tool_calls": self.max_tool_calls,
            "max_tokens": self.max_tokens,
            "max_cost_usd": self.max_cost_usd,
            "max_wall_seconds": self.max_wall_seconds,
            "used_steps": self.used_steps,
            "used_tool_calls": self.used_tool_calls,
            "used_tokens": self.used_tokens,
            "used_cost_usd": self.used_cost_usd,
            "used_wall_seconds": self.used_wall_seconds,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PersistentBudgetState:
        if not isinstance(data, Mapping):
            raise CheckpointIntegrityError("budget 载荷必须为字典")
        try:
            return cls(
                max_steps=data["max_steps"],
                max_tool_calls=data["max_tool_calls"],
                max_tokens=data["max_tokens"],
                max_cost_usd=data["max_cost_usd"],
                max_wall_seconds=data["max_wall_seconds"],
                used_steps=data.get("used_steps", 0),
                used_tool_calls=data.get("used_tool_calls", 0),
                used_tokens=data.get("used_tokens", 0),
                used_cost_usd=data.get("used_cost_usd", 0.0),
                used_wall_seconds=data.get("used_wall_seconds", 0.0),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointIntegrityError(f"budget 载荷字段非法: {exc}") from exc


@dataclass(frozen=True)
class WorkerLease:
    """带单调递增围栏令牌（fencing token）与不可复用运行代次（run_generation）的 Worker 租约。"""

    run_id: str
    run_generation: str
    worker_id: str
    fencing_token: int
    expires_at: float


@dataclass(frozen=True)
class DurableCheckpoint:
    """显式外置权威检查点快照（含单调 commit_seq、指针化消息摘要、步骤、产物哈希与累积预算）。"""

    checkpoint_id: str
    run_id: str
    parent_checkpoint_id: str | None
    schema_version: int
    commit_seq: int
    step_index: int
    status: RunStatus
    fencing_token: int
    budget: PersistentBudgetState
    transcript_head_seq: int
    transcript_sha256: str
    completed_steps: tuple[str, ...] = ()
    artifact_digests: Mapping[str, str] = field(default_factory=dict)
    pending_hitl_id: str | None = None
    last_error_kind: str | None = None
    ledger_state: Mapping[str, Any] | None = None
    created_at: float = 0.0


@dataclass(frozen=True)
class SideEffectRecord:
    """工具副作用预写账本记录。"""

    effect_key: str
    run_id: str
    step_index: int
    tool_call_id: str
    tool_name: str
    idempotency_key: str
    args_sha256: str
    status: Literal["in_flight", "committed", "unknown_outcome", "failed_no_effect"]
    fencing_token: int
    committed_seq: int | None = None
    result_payload: Any = None
    error_message: str | None = None


@dataclass(frozen=True)
class ReconcileDecision:
    """崩溃恢复后对 ``in_flight`` 未知副作用的外部真态核查结论。"""

    outcome: Literal["already_committed", "not_applied", "still_uncertain"]
    receipt: Any = None
    note: str = ""


@dataclass(frozen=True)
class ResumePlan:
    """崩溃恢复加载结果：明确租约、可复用副作用、待对账/待审批阻断项与剩余预算。"""

    checkpoint: DurableCheckpoint
    lease: WorkerLease | None
    committed_effects: dict[str, SideEffectRecord]
    unknown_outcome_effects: tuple[SideEffectRecord, ...]
    can_continue_immediately: bool
    wrap_up_required: bool
    wrap_up_reason: str | None
    awaiting_hitl_id: str | None = None


def migrate_checkpoint_payload(raw_payload: Mapping[str, Any]) -> dict[str, Any]:
    """将历史 Schema 检查点安全迁移至当前版本，字段缺失或未知版本一律以 CheckpointIntegrityError 拒绝（对齐 langgraph #7582）。"""
    if not isinstance(raw_payload, Mapping):
        raise CheckpointIntegrityError("检查点载荷必须为 JSON 对象")
    version = raw_payload.get("schema_version")
    if type(version) is not int:
        raise CheckpointIntegrityError(f"检查点缺少合法整型 schema_version: {version!r}")

    try:
        if version == CHECKPOINT_SCHEMA_VERSION:
            data = dict(raw_payload)
        elif version == 1:
            legacy_budget = raw_payload.get("budget")
            if not isinstance(legacy_budget, Mapping):
                raise CheckpointIntegrityError("v1 检查点缺少 budget 字段，无法迁移")
            max_steps = _require_positive_int(legacy_budget["max_steps"], "budget.max_steps")
            migrated_budget = {
                "max_steps": max_steps,
                "max_tool_calls": legacy_budget.get("max_tool_calls", max_steps * 2),
                "max_tokens": legacy_budget.get("max_tokens", 128000),
                "max_cost_usd": legacy_budget.get("max_cost_usd", 1.0),
                "max_wall_seconds": legacy_budget.get("max_wall_seconds", 300.0),
                "used_steps": legacy_budget.get("used_steps", 0),
                "used_tool_calls": legacy_budget.get("used_tool_calls", 0),
                "used_tokens": legacy_budget.get("used_tokens", 0),
                "used_cost_usd": legacy_budget.get("used_cost_usd", 0.0),
                "used_wall_seconds": legacy_budget.get("used_wall_seconds", 0.0),
            }
            messages_snapshot = raw_payload.get("messages", [])
            if not isinstance(messages_snapshot, list):
                raise CheckpointIntegrityError("v1 检查点 messages 字段必须为列表")
            data = {
                "schema_version": CHECKPOINT_SCHEMA_VERSION,
                "step_index": raw_payload["step_index"],
                "status": raw_payload["status"],
                "budget": migrated_budget,
                "transcript_head_seq": len(messages_snapshot),
                "transcript_sha256": _sha256_json(messages_snapshot),
                "completed_steps": list(raw_payload.get("completed_steps", [])),
                "artifact_digests": dict(raw_payload.get("artifact_digests", {})),
                "pending_hitl_id": raw_payload.get("pending_hitl_id"),
                "last_error_kind": raw_payload.get("last_error_kind"),
                "ledger_state": raw_payload.get("ledger_state"),
            }
        else:
            raise CheckpointIntegrityError(
                f"不支持的检查点 schema_version={version}（仅支持 v1 迁移与当前 v{CHECKPOINT_SCHEMA_VERSION}）"
            )

        status = data["status"]
        if status not in ALLOWED_STATUS_TRANSITIONS:
            raise CheckpointIntegrityError(f"检查点包含非法权威状态: {status!r}")
        pending_hitl_id = data.get("pending_hitl_id")
        if pending_hitl_id is not None:
            _require_non_empty_str(pending_hitl_id, "pending_hitl_id")
        if status == "paused_hitl" and pending_hitl_id is None:
            raise CheckpointIntegrityError("paused_hitl 检查点缺少 pending_hitl_id")
        if status != "paused_hitl" and pending_hitl_id is not None:
            raise CheckpointIntegrityError(f"非 paused_hitl 状态（{status!r}）不允许携带 pending_hitl_id")
        PersistentBudgetState.from_dict(data["budget"])
        _require_non_negative_int(data["step_index"], "step_index")
        _require_non_negative_int(data["transcript_head_seq"], "transcript_head_seq")
        _require_non_empty_str(data["transcript_sha256"], "transcript_sha256")
        if not isinstance(data.get("completed_steps", []), list):
            raise CheckpointIntegrityError("completed_steps 必须为列表")
        if not isinstance(data.get("artifact_digests", {}), Mapping):
            raise CheckpointIntegrityError("artifact_digests 必须为字典")
        ledger_state = data.get("ledger_state")
        if ledger_state is not None and not isinstance(ledger_state, Mapping):
            raise CheckpointIntegrityError("ledger_state 必须为字典或 None")
        return data
    except CheckpointIntegrityError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise CheckpointIntegrityError(f"检查点载荷结构非法: {exc}") from exc


class DurableHarnessStore:
    """基于 SQLite 短事务的长任务持久化检查点、围栏租约与副作用账本存储。"""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        agent_writable_workspace: str | Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._resolved_path = assert_protected_checkpoint_path(
            db_path, agent_writable_workspace=agent_writable_workspace
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(self._resolved_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        try:
            if str(self._resolved_path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._init_schema()
        except BaseException:
            self._conn.close()
            raise

    def __enter__(self) -> DurableHarnessStore:
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        """短事务写锁：仅用于极速元数据落盘，绝不跨模型或工具网络 I/O 持有（对齐 OpenHands #14637）。"""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def _init_schema(self) -> None:
        ddl_statements = (
            # 跨裁剪永不删除的围栏高水位表，彻底杜绝裁剪后复用 run_id 触发旧租约 ABA 复活
            """
            CREATE TABLE IF NOT EXISTS run_epoch_watermarks (
                run_id TEXT PRIMARY KEY,
                max_epoch INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                run_generation TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                status TEXT NOT NULL,
                fencing_token INTEGER NOT NULL DEFAULT 0,
                commit_seq INTEGER NOT NULL DEFAULT 0,
                lease_owner TEXT,
                lease_expires_at REAL NOT NULL DEFAULT 0.0,
                latest_checkpoint_id TEXT,
                latest_step_index INTEGER NOT NULL DEFAULT 0,
                pending_hitl_id TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                parent_checkpoint_id TEXT,
                schema_version INTEGER NOT NULL,
                commit_seq INTEGER NOT NULL,
                step_index INTEGER NOT NULL,
                status TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_checkpoints_run_seq
                ON checkpoints(run_id, commit_seq DESC)
            """,
            """
            CREATE TABLE IF NOT EXISTS side_effects (
                effect_key TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                step_index INTEGER NOT NULL,
                tool_call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                args_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                committed_seq INTEGER,
                result_json TEXT,
                error_message TEXT,
                updated_at REAL NOT NULL,
                UNIQUE(run_id, step_index, tool_call_id),
                UNIQUE(run_id, idempotency_key)
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_side_effects_run
                ON side_effects(run_id, step_index)
            """,
        )
        with self._write_tx() as conn:
            for stmt in ddl_statements:
                conn.execute(stmt)

    def _allocate_next_epoch_locked(self, conn: sqlite3.Connection, run_id: str, current_epoch: int = 0) -> int:
        row = conn.execute(
            "SELECT max_epoch FROM run_epoch_watermarks WHERE run_id = ?", (run_id,)
        ).fetchone()
        base = max(current_epoch, int(row["max_epoch"]) if row is not None else 0)
        next_epoch = base + 1
        conn.execute(
            """
            INSERT INTO run_epoch_watermarks(run_id, max_epoch) VALUES (?, ?)
            ON CONFLICT(run_id) DO UPDATE SET max_epoch = excluded.max_epoch
            """,
            (run_id, next_epoch),
        )
        return next_epoch

    def _assert_lease_valid_locked(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        lease: WorkerLease,
        now: float,
    ) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise DurableCheckpointError(f"运行记录不存在: {run_id!r}")
        if lease.run_id != run_id:
            raise LeaseFencedError(f"租约 run_id={lease.run_id!r} 与目标 {run_id!r} 不匹配")
        if str(row["run_generation"]) != lease.run_generation:
            raise LeaseFencedError(
                f"运行代次不匹配（旧租约 gen={lease.run_generation!r}，当前 gen={row['run_generation']!r}），"
                "拒绝复用已裁剪旧任务的过期租约"
            )
        if int(row["fencing_token"]) != lease.fencing_token or row["lease_owner"] != lease.worker_id:
            raise LeaseFencedError(
                f"围栏令牌失效：当前权威 epoch={row['fencing_token']} (owner={row['lease_owner']!r})，"
                f"拒绝旧 Worker {lease.worker_id!r} (epoch={lease.fencing_token}) 写入"
            )
        if now > float(row["lease_expires_at"]):
            raise LeaseFencedError(
                f"Worker {lease.worker_id!r} 的租约已过期（expires_at={row['lease_expires_at']} < now={now}），"
                "请先续约或重新接管后再写入"
            )
        return row

    def _count_unresolved_effects_locked(self, conn: sqlite3.Connection, run_id: str) -> tuple[int, int]:
        row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN status = 'in_flight' THEN 1 ELSE 0 END) AS inflight_cnt,
                SUM(CASE WHEN status = 'unknown_outcome' THEN 1 ELSE 0 END) AS unknown_cnt
            FROM side_effects
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        return int(row["inflight_cnt"] or 0), int(row["unknown_cnt"] or 0)

    def _row_to_checkpoint(
        self,
        row: sqlite3.Row,
        *,
        expected_run_id: str | None = None,
    ) -> DurableCheckpoint:
        if expected_run_id is not None and str(row["run_id"]) != expected_run_id:
            raise CheckpointIntegrityError(
                f"检查点 {row['checkpoint_id']!r} 归属 run_id={row['run_id']!r} 与目标 {expected_run_id!r} 不匹配"
            )
        raw_json = str(row["payload_json"])
        expected_sha = str(row["payload_sha256"])
        actual_sha = _sha256_text(raw_json)
        if actual_sha != expected_sha:
            raise CheckpointIntegrityError(
                f"检查点 {row['checkpoint_id']!r} 校验和损坏：expected={expected_sha[:12]} actual={actual_sha[:12]}"
            )
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise CheckpointIntegrityError(f"检查点 JSON 损坏: {exc}") from exc

        if not isinstance(parsed, Mapping) or parsed.get("schema_version") != int(row["schema_version"]):
            raise CheckpointIntegrityError("检查点行元数据 schema_version 与载荷不一致")

        migrated = migrate_checkpoint_payload(parsed)
        if str(row["status"]) != str(migrated["status"]) or int(row["step_index"]) != int(migrated["step_index"]):
            raise CheckpointIntegrityError("检查点行元数据 status/step_index 与载荷不一致")

        return DurableCheckpoint(
            checkpoint_id=str(row["checkpoint_id"]),
            run_id=str(row["run_id"]),
            parent_checkpoint_id=row["parent_checkpoint_id"],
            schema_version=migrated["schema_version"],
            commit_seq=int(row["commit_seq"]),
            step_index=migrated["step_index"],
            status=migrated["status"],
            fencing_token=int(row["fencing_token"]),
            budget=PersistentBudgetState.from_dict(migrated["budget"]),
            transcript_head_seq=migrated["transcript_head_seq"],
            transcript_sha256=migrated["transcript_sha256"],
            completed_steps=tuple(migrated.get("completed_steps", ())),
            artifact_digests=dict(migrated.get("artifact_digests", {})),
            pending_hitl_id=migrated.get("pending_hitl_id"),
            last_error_kind=migrated.get("last_error_kind"),
            ledger_state=dict(migrated["ledger_state"]) if migrated.get("ledger_state") is not None else None,
            created_at=float(row["created_at"]),
        )

    def _load_latest_checkpoint_locked(self, conn: sqlite3.Connection, run_id: str) -> DurableCheckpoint:
        run_row = conn.execute(
            "SELECT latest_checkpoint_id, status, latest_step_index, commit_seq, pending_hitl_id FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if run_row is None or not run_row["latest_checkpoint_id"]:
            raise DurableCheckpointError(f"未找到任务 {run_id!r} 的检查点")
        ckpt_row = conn.execute(
            "SELECT * FROM checkpoints WHERE checkpoint_id = ? AND run_id = ?",
            (run_row["latest_checkpoint_id"], run_id),
        ).fetchone()
        if ckpt_row is None:
            raise CheckpointIntegrityError(
                f"任务 {run_id!r} 指向的检查点 {run_row['latest_checkpoint_id']!r} 丢失或跨运行错指"
            )
        ckpt = self._row_to_checkpoint(ckpt_row, expected_run_id=run_id)
        if (
            ckpt.status != str(run_row["status"])
            or ckpt.step_index != int(run_row["latest_step_index"])
            or ckpt.pending_hitl_id != run_row["pending_hitl_id"]
        ):
            raise CheckpointIntegrityError("runs 权威状态、步骤或审批单号元数据与最新检查点快照不一致")
        max_seq_row = conn.execute(
            "SELECT MAX(commit_seq) AS max_seq FROM checkpoints WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        max_ckpt_seq = (
            int(max_seq_row["max_seq"])
            if max_seq_row is not None and max_seq_row["max_seq"] is not None
            else 0
        )
        if ckpt.commit_seq != max_ckpt_seq or ckpt.commit_seq > int(run_row["commit_seq"]):
            raise CheckpointIntegrityError(
                f"runs.latest_checkpoint_id 指向历史或非法检查点"
                f"（commit_seq={ckpt.commit_seq}, max={max_ckpt_seq}, run_seq={run_row['commit_seq']}）"
            )
        return ckpt

    def load_latest_checkpoint(self, run_id: str) -> DurableCheckpoint:
        """读取指定任务的最新权威检查点（校验归属、元数据一致性、SHA-256 与 v1->v2 迁移）。"""
        rid = _require_non_empty_str(run_id, "run_id")
        with self._lock:
            return self._load_latest_checkpoint_locked(self._conn, rid)

    def create_run(
        self,
        *,
        run_id: str,
        tenant_id: str,
        budget: PersistentBudgetState,
        worker_id: str,
        lease_ttl_seconds: float = 30.0,
        transcript_sha256: str = "",
        ledger_state: Mapping[str, Any] | None = None,
    ) -> tuple[DurableCheckpoint, WorkerLease]:
        """创建持久化长任务、签发跨裁剪递增的围栏租约与独立运行代次，并落盘初始检查点。"""
        rid = _require_non_empty_str(run_id, "run_id")
        tid = _require_non_empty_str(tenant_id, "tenant_id")
        wid = _require_non_empty_str(worker_id, "worker_id")
        ttl = _require_positive_float(lease_ttl_seconds, "lease_ttl_seconds")
        t_hash = transcript_sha256 or _sha256_json([])
        clean_ledger = dict(ledger_state) if ledger_state is not None else None
        run_gen = secrets.token_hex(12)

        with self._write_tx() as conn:
            now = float(self._clock())
            expires_at = now + ttl
            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (rid,)).fetchone()
            if exists is not None:
                raise DurableCheckpointError(f"run_id 已存在: {rid!r}")

            epoch = self._allocate_next_epoch_locked(conn, rid)
            commit_seq = 1
            ckpt_id = f"{rid}:ckpt:{commit_seq}:e{epoch}"
            payload = {
                "schema_version": CHECKPOINT_SCHEMA_VERSION,
                "step_index": 0,
                "status": "running",
                "budget": budget.to_dict(),
                "transcript_head_seq": 0,
                "transcript_sha256": t_hash,
                "completed_steps": [],
                "artifact_digests": {},
                "pending_hitl_id": None,
                "last_error_kind": None,
                "ledger_state": clean_ledger,
            }
            payload_json = _canonical_json(payload)
            payload_sha = _sha256_text(payload_json)

            conn.execute(
                """
                INSERT INTO runs(
                    run_id, run_generation, tenant_id, status, fencing_token, commit_seq,
                    lease_owner, lease_expires_at, latest_checkpoint_id, latest_step_index,
                    pending_hitl_id, created_at, updated_at
                ) VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?, 0, NULL, ?, ?)
                """,
                (rid, run_gen, tid, epoch, commit_seq, wid, expires_at, ckpt_id, now, now),
            )
            conn.execute(
                """
                INSERT INTO checkpoints(
                    checkpoint_id, run_id, parent_checkpoint_id, schema_version, commit_seq,
                    step_index, status, fencing_token, payload_json, payload_sha256, created_at
                ) VALUES (?, ?, NULL, ?, ?, 0, 'running', ?, ?, ?, ?)
                """,
                (ckpt_id, rid, CHECKPOINT_SCHEMA_VERSION, commit_seq, epoch, payload_json, payload_sha, now),
            )

        lease = WorkerLease(
            run_id=rid,
            run_generation=run_gen,
            worker_id=wid,
            fencing_token=epoch,
            expires_at=expires_at,
        )
        ckpt = DurableCheckpoint(
            checkpoint_id=ckpt_id,
            run_id=rid,
            parent_checkpoint_id=None,
            schema_version=CHECKPOINT_SCHEMA_VERSION,
            commit_seq=commit_seq,
            step_index=0,
            status="running",
            fencing_token=epoch,
            budget=budget,
            transcript_head_seq=0,
            transcript_sha256=t_hash,
            ledger_state=clean_ledger,
            created_at=now,
        )
        return ckpt, lease

    def renew_lease(self, lease: WorkerLease, *, lease_ttl_seconds: float = 30.0) -> WorkerLease:
        """健康 Worker 心跳续租（在写事务内取时校验；若已超时或被接管立刻抛 LeaseFencedError）。"""
        ttl = _require_positive_float(lease_ttl_seconds, "lease_ttl_seconds")
        with self._write_tx() as conn:
            now = float(self._clock())
            new_expiry = now + ttl
            self._assert_lease_valid_locked(conn, lease.run_id, lease, now)
            conn.execute(
                "UPDATE runs SET lease_expires_at = ?, updated_at = ? WHERE run_id = ?",
                (new_expiry, now, lease.run_id),
            )
        return WorkerLease(
            run_id=lease.run_id,
            run_generation=lease.run_generation,
            worker_id=lease.worker_id,
            fencing_token=lease.fencing_token,
            expires_at=new_expiry,
        )

    def claim_or_steal_lease(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_ttl_seconds: float = 30.0,
    ) -> WorkerLease:
        """接管无主或租约确实过期的任务并递增围栏令牌（严禁抢占未过期有效租约，且拒绝接管终态或待审任务）。"""
        rid = _require_non_empty_str(run_id, "run_id")
        wid = _require_non_empty_str(worker_id, "worker_id")
        ttl = _require_positive_float(lease_ttl_seconds, "lease_ttl_seconds")

        with self._write_tx() as conn:
            now = float(self._clock())
            new_expiry = now + ttl
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (rid,)).fetchone()
            if row is None:
                raise DurableCheckpointError(f"运行记录不存在: {rid!r}")
            status = str(row["status"])
            if status in TERMINAL_RUN_STATUSES:
                raise DurableCheckpointError(f"任务已处于终态 {status!r}，拒绝再次领取租约")
            if status == "paused_hitl":
                raise DurableCheckpointError(
                    "任务正处于人工审批挂起态 paused_hitl，必须经 resume_after_hitl_approval 验签后恢复"
                )

            current_owner = row["lease_owner"]
            current_expiry = float(row["lease_expires_at"])
            lease_available = current_owner is None or now > current_expiry
            if not lease_available:
                raise LeaseFencedError(
                    f"任务 {rid!r} 正由活跃 Worker {current_owner!r} 持有（到期时间 {current_expiry}），拒绝抢占"
                )

            next_epoch = self._allocate_next_epoch_locked(conn, rid, int(row["fencing_token"]))
            run_gen = str(row["run_generation"])
            conn.execute(
                """
                UPDATE runs
                SET fencing_token = ?, lease_owner = ?, lease_expires_at = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (next_epoch, wid, new_expiry, now, rid),
            )
            # 接管租约的同一写事务内，把旧围栏代次遗留的 in_flight 副作用原子升级为 unknown_outcome，
            # 堵死直接调用 claim_or_steal_lease() 绕过崩溃对账门禁的路径（当前代次并行派发不受影响）
            conn.execute(
                """
                UPDATE side_effects
                SET status = 'unknown_outcome', updated_at = ?
                WHERE run_id = ? AND status = 'in_flight' AND fencing_token < ?
                """,
                (now, rid, next_epoch),
            )

        return WorkerLease(
            run_id=rid,
            run_generation=run_gen,
            worker_id=wid,
            fencing_token=next_epoch,
            expires_at=new_expiry,
        )

    def _save_checkpoint_locked(
        self,
        conn: sqlite3.Connection,
        *,
        run_row: sqlite3.Row,
        lease: WorkerLease,
        now: float,
        step_index: int,
        status: RunStatus,
        budget: PersistentBudgetState,
        transcript_head_seq: int,
        transcript_sha256: str,
        completed_steps: tuple[str, ...],
        artifact_digests: Mapping[str, str],
        pending_hitl_id: str | None,
        last_error_kind: str | None,
        ledger_state: Mapping[str, Any] | None,
        expected_checkpoint_id: str | None,
        allow_hitl_unlock: bool = False,
    ) -> DurableCheckpoint:
        current_status = str(run_row["status"])
        if not (allow_hitl_unlock and current_status == "paused_hitl" and status == "running"):
            if status not in ALLOWED_STATUS_TRANSITIONS[current_status]:
                raise CheckpointIntegrityError(f"非法状态迁移：{current_status!r} -> {status!r}")

        prev_ckpt = self._load_latest_checkpoint_locked(conn, lease.run_id)
        if expected_checkpoint_id is not None and prev_ckpt.checkpoint_id != expected_checkpoint_id:
            raise CheckpointIntegrityError(
                f"CAS 检查点版本冲突：expected={expected_checkpoint_id!r}, actual={prev_ckpt.checkpoint_id!r}"
            )
        if step_index < prev_ckpt.step_index:
            raise CheckpointIntegrityError(
                f"检查点步骤序号禁止回退：current={prev_ckpt.step_index}, incoming={step_index}"
            )
        budget.assert_monotonic_from(prev_ckpt.budget)

        inflight_cnt, unknown_cnt = self._count_unresolved_effects_locked(conn, lease.run_id)
        unresolved_cnt = inflight_cnt + unknown_cnt
        if status in TERMINAL_RUN_STATUSES and unresolved_cnt > 0:
            raise CheckpointIntegrityError(
                f"存在未决副作用（in_flight={inflight_cnt}, unknown_outcome={unknown_cnt}），"
                f"禁止直接进入终态 {status!r}，请先转入 needs_reconcile 完成对账并保留原意图"
            )
        if status == "paused_hitl" and unresolved_cnt > 0:
            raise CheckpointIntegrityError(
                f"存在未决副作用（in_flight={inflight_cnt}, unknown_outcome={unknown_cnt}），禁止带脏现场进入 paused_hitl"
            )
        if status == "running" and unknown_cnt > 0:
            raise CheckpointIntegrityError(
                f"仍有 {unknown_cnt} 笔 unknown_outcome 未对账副作用，禁止推进或恢复为 running"
            )
        if current_status != "running" and status == "running" and unresolved_cnt > 0:
            raise CheckpointIntegrityError(
                f"仍有 {unresolved_cnt} 笔未决副作用，禁止从 {current_status!r} 恢复为 running"
            )

        next_commit_seq = int(run_row["commit_seq"]) + 1
        ckpt_id = f"{lease.run_id}:ckpt:{next_commit_seq}:s{step_index}:e{lease.fencing_token}"
        clean_ledger = dict(ledger_state) if ledger_state is not None else (
            dict(prev_ckpt.ledger_state) if prev_ckpt.ledger_state is not None else None
        )
        payload = {
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "step_index": step_index,
            "status": status,
            "budget": budget.to_dict(),
            "transcript_head_seq": transcript_head_seq,
            "transcript_sha256": transcript_sha256,
            "completed_steps": list(completed_steps),
            "artifact_digests": dict(artifact_digests),
            "pending_hitl_id": pending_hitl_id,
            "last_error_kind": last_error_kind,
            "ledger_state": clean_ledger,
        }
        payload_json = _canonical_json(payload)
        payload_sha = _sha256_text(payload_json)

        conn.execute(
            """
            INSERT INTO checkpoints(
                checkpoint_id, run_id, parent_checkpoint_id, schema_version, commit_seq,
                step_index, status, fencing_token, payload_json, payload_sha256, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ckpt_id,
                lease.run_id,
                prev_ckpt.checkpoint_id,
                CHECKPOINT_SCHEMA_VERSION,
                next_commit_seq,
                step_index,
                status,
                lease.fencing_token,
                payload_json,
                payload_sha,
                now,
            ),
        )
        release_owner = status in TERMINAL_RUN_STATUSES or status in (
            "paused_hitl",
            "needs_reconcile",
            "failed_retryable",
        )
        if release_owner:
            conn.execute(
                """
                UPDATE runs
                SET status = ?, commit_seq = ?, latest_checkpoint_id = ?, latest_step_index = ?,
                    pending_hitl_id = ?, lease_owner = NULL, lease_expires_at = 0.0, updated_at = ?
                WHERE run_id = ?
                """,
                (status, next_commit_seq, ckpt_id, step_index, pending_hitl_id, now, lease.run_id),
            )
        else:
            conn.execute(
                """
                UPDATE runs
                SET status = ?, commit_seq = ?, latest_checkpoint_id = ?, latest_step_index = ?,
                    pending_hitl_id = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (status, next_commit_seq, ckpt_id, step_index, pending_hitl_id, now, lease.run_id),
            )

        return DurableCheckpoint(
            checkpoint_id=ckpt_id,
            run_id=lease.run_id,
            parent_checkpoint_id=prev_ckpt.checkpoint_id,
            schema_version=CHECKPOINT_SCHEMA_VERSION,
            commit_seq=next_commit_seq,
            step_index=step_index,
            status=status,
            fencing_token=lease.fencing_token,
            budget=budget,
            transcript_head_seq=transcript_head_seq,
            transcript_sha256=transcript_sha256,
            completed_steps=completed_steps,
            artifact_digests=dict(artifact_digests),
            pending_hitl_id=pending_hitl_id,
            last_error_kind=last_error_kind,
            ledger_state=clean_ledger,
            created_at=now,
        )

    def save_checkpoint(
        self,
        *,
        lease: WorkerLease,
        step_index: int,
        status: RunStatus,
        budget: PersistentBudgetState,
        transcript_head_seq: int,
        transcript_sha256: str,
        completed_steps: tuple[str, ...] = (),
        artifact_digests: Mapping[str, str] | None = None,
        pending_hitl_id: str | None = None,
        last_error_kind: str | None = None,
        ledger_state: Mapping[str, Any] | None = None,
        expected_checkpoint_id: str | None = None,
    ) -> DurableCheckpoint:
        """带围栏令牌校验、预算单调性校验与未决副作用防线的检查点落盘。"""
        _require_non_negative_int(step_index, "step_index")
        _require_non_negative_int(transcript_head_seq, "transcript_head_seq")
        _require_non_empty_str(transcript_sha256, "transcript_sha256")
        if status not in ALLOWED_STATUS_TRANSITIONS:
            raise CheckpointIntegrityError(f"非法目标状态: {status!r}")
        clean_hitl_id: str | None = None
        if status == "paused_hitl":
            try:
                clean_hitl_id = _require_non_empty_str(pending_hitl_id, "pending_hitl_id")
            except ValueError as exc:
                raise CheckpointIntegrityError(f"进入 paused_hitl 状态必须提供合法 pending_hitl_id: {exc}") from exc
        elif pending_hitl_id is not None:
            raise CheckpointIntegrityError(f"仅 paused_hitl 状态允许携带 pending_hitl_id，当前目标状态为 {status!r}")
        if status == "failed_retryable" and last_error_kind and not is_error_retryable(last_error_kind):
            raise NonRetryableRunError(
                f"错误类型 {last_error_kind!r} 不可重试，禁止写入 failed_retryable，请转为 failed_terminal"
            )
        clean_artifacts = {
            _require_non_empty_str(k, "artifact_key"): _require_non_empty_str(v, "artifact_digest")
            for k, v in (artifact_digests or {}).items()
        }
        clean_steps = tuple(_require_non_empty_str(s, "completed_step") for s in completed_steps)

        with self._write_tx() as conn:
            now = float(self._clock())
            run_row = self._assert_lease_valid_locked(conn, lease.run_id, lease, now)
            return self._save_checkpoint_locked(
                conn,
                run_row=run_row,
                lease=lease,
                now=now,
                step_index=step_index,
                status=status,
                budget=budget,
                transcript_head_seq=transcript_head_seq,
                transcript_sha256=transcript_sha256,
                completed_steps=clean_steps,
                artifact_digests=clean_artifacts,
                pending_hitl_id=clean_hitl_id,
                last_error_kind=last_error_kind,
                ledger_state=ledger_state,
                expected_checkpoint_id=expected_checkpoint_id,
            )

    def resume_after_hitl_approval(
        self,
        run_id: str,
        *,
        expected_hitl_id: str,
        worker_id: str,
        lease_ttl_seconds: float = 30.0,
    ) -> tuple[DurableCheckpoint, WorkerLease]:
        """人工审批通过后的唯一显式恢复入口：核对 paused_hitl 与审批单号一致后签发新围栏租约并转 running。"""
        rid = _require_non_empty_str(run_id, "run_id")
        hid = _require_non_empty_str(expected_hitl_id, "expected_hitl_id")
        wid = _require_non_empty_str(worker_id, "worker_id")
        ttl = _require_positive_float(lease_ttl_seconds, "lease_ttl_seconds")

        with self._write_tx() as conn:
            now = float(self._clock())
            new_expiry = now + ttl
            run_row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (rid,)).fetchone()
            if run_row is None:
                raise DurableCheckpointError(f"运行记录不存在: {rid!r}")
            if str(run_row["status"]) != "paused_hitl":
                raise CheckpointIntegrityError(
                    f"任务 {rid!r} 当前状态为 {run_row['status']!r}，非 paused_hitl 不可调用审批恢复"
                )
            # 先加载并交叉核验最新检查点（含 SHA-256、commit_seq 与 runs.pending_hitl_id == payload.pending_hitl_id）
            prev = self._load_latest_checkpoint_locked(conn, rid)
            if str(run_row["pending_hitl_id"] or "") != hid or prev.pending_hitl_id != hid:
                raise CheckpointIntegrityError(
                    f"审批单号不匹配：runs={run_row['pending_hitl_id']!r}, payload={prev.pending_hitl_id!r}, provided={hid!r}"
                )
            inflight_cnt, unknown_cnt = self._count_unresolved_effects_locked(conn, rid)
            if inflight_cnt > 0 or unknown_cnt > 0:
                raise CheckpointIntegrityError("存在未决副作用，审批恢复前必须先完成对账")

            next_epoch = self._allocate_next_epoch_locked(conn, rid, int(run_row["fencing_token"]))
            run_gen = str(run_row["run_generation"])
            conn.execute(
                """
                UPDATE runs
                SET fencing_token = ?, lease_owner = ?, lease_expires_at = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (next_epoch, wid, new_expiry, now, rid),
            )
            lease = WorkerLease(
                run_id=rid,
                run_generation=run_gen,
                worker_id=wid,
                fencing_token=next_epoch,
                expires_at=new_expiry,
            )
            refreshed_row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (rid,)).fetchone()
            ckpt = self._save_checkpoint_locked(
                conn,
                run_row=refreshed_row,
                lease=lease,
                now=now,
                step_index=prev.step_index,
                status="running",
                budget=prev.budget,
                transcript_head_seq=prev.transcript_head_seq,
                transcript_sha256=prev.transcript_sha256,
                completed_steps=prev.completed_steps,
                artifact_digests=prev.artifact_digests,
                pending_hitl_id=None,
                last_error_kind=None,
                ledger_state=prev.ledger_state,
                expected_checkpoint_id=prev.checkpoint_id,
                allow_hitl_unlock=True,
            )
            return ckpt, lease

    def begin_side_effect(
        self,
        *,
        lease: WorkerLease,
        step_index: int,
        tool_call_id: str,
        tool_name: str,
        idempotency_key: str,
        args: Mapping[str, Any],
    ) -> tuple[Literal["execute", "replay", "reconcile_required"], SideEffectRecord]:
        """调用外部有副作用工具前的预写账本登记（WAL）：仅在 running 且无未决对账项时放行。"""
        effect_key = build_deterministic_effect_key(lease.run_id, step_index, tool_call_id)
        tname = _require_non_empty_str(tool_name, "tool_name")
        ikey = _require_non_empty_str(idempotency_key, "idempotency_key")
        args_sha = _sha256_json(dict(args))

        with self._write_tx() as conn:
            now = float(self._clock())
            run_row = self._assert_lease_valid_locked(conn, lease.run_id, lease, now)
            if str(run_row["status"]) != "running":
                raise CheckpointIntegrityError(
                    f"任务处于 {run_row['status']!r} 状态，禁止派发新的业务副作用写入"
                )
            _, unknown_cnt = self._count_unresolved_effects_locked(conn, lease.run_id)
            if unknown_cnt > 0:
                raise CheckpointIntegrityError("当前任务存在未解决的 unknown_outcome 副作用，禁止继续派发写入")

            # 严格限定所属 run_id，杜绝跨运行检索
            rows = conn.execute(
                """
                SELECT * FROM side_effects
                WHERE run_id = ? AND (effect_key = ? OR idempotency_key = ?)
                """,
                (lease.run_id, effect_key, ikey),
            ).fetchall()
            if len(rows) > 1:
                raise CheckpointIntegrityError("事件键与业务幂等键命中不同历史副作用记录，拒绝执行")
            if len(rows) == 1:
                row = rows[0]
                if (
                    str(row["effect_key"]) != effect_key
                    or str(row["idempotency_key"]) != ikey
                    or str(row["args_sha256"]) != args_sha
                    or str(row["tool_name"]) != tname
                ):
                    raise CheckpointIntegrityError(
                        f"副作用事件键或幂等键 {ikey!r} 与历史绑定不一致，拒绝复用"
                    )
                existing = self._row_to_side_effect(row)
                if existing.status == "committed":
                    return "replay", existing
                if existing.status == "failed_no_effect":
                    conn.execute(
                        """
                        UPDATE side_effects
                        SET status = 'in_flight', fencing_token = ?, error_message = NULL, updated_at = ?
                        WHERE run_id = ? AND effect_key = ?
                        """,
                        (lease.fencing_token, now, lease.run_id, existing.effect_key),
                    )
                    refreshed = SideEffectRecord(
                        effect_key=existing.effect_key,
                        run_id=existing.run_id,
                        step_index=existing.step_index,
                        tool_call_id=existing.tool_call_id,
                        tool_name=existing.tool_name,
                        idempotency_key=existing.idempotency_key,
                        args_sha256=existing.args_sha256,
                        status="in_flight",
                        fencing_token=lease.fencing_token,
                    )
                    return "execute", refreshed
                return "reconcile_required", existing

            conn.execute(
                """
                INSERT INTO side_effects(
                    effect_key, run_id, step_index, tool_call_id, tool_name,
                    idempotency_key, args_sha256, status, fencing_token,
                    committed_seq, result_json, error_message, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'in_flight', ?, NULL, NULL, NULL, ?)
                """,
                (effect_key, lease.run_id, step_index, tool_call_id, tname, ikey, args_sha, lease.fencing_token, now),
            )
            record = SideEffectRecord(
                effect_key=effect_key,
                run_id=lease.run_id,
                step_index=step_index,
                tool_call_id=tool_call_id,
                tool_name=tname,
                idempotency_key=ikey,
                args_sha256=args_sha,
                status="in_flight",
                fencing_token=lease.fencing_token,
            )
            return "execute", record

    def commit_side_effect(
        self,
        *,
        lease: WorkerLease,
        effect_key: str,
        result_payload: Any,
        allow_from_unknown: bool = False,
    ) -> SideEffectRecord:
        """在围栏保护下把 in_flight（或显式对账中的 unknown_outcome）副作用不可变地提交为 committed。"""
        ekey = _require_non_empty_str(effect_key, "effect_key")
        result_json = _canonical_json(result_payload)

        with self._write_tx() as conn:
            now = float(self._clock())
            run_row = self._assert_lease_valid_locked(conn, lease.run_id, lease, now)
            row = conn.execute(
                "SELECT * FROM side_effects WHERE run_id = ? AND effect_key = ?",
                (lease.run_id, ekey),
            ).fetchone()
            if row is None:
                raise DurableCheckpointError(f"副作用记录不存在: {ekey!r}")
            if int(row["fencing_token"]) > lease.fencing_token:
                raise LeaseFencedError(f"副作用 {ekey!r} 已被更高围栏令牌接管")

            cur_status = str(row["status"])
            if cur_status == "committed":
                if str(row["result_json"]) == result_json:
                    return self._row_to_side_effect(row)
                raise CheckpointIntegrityError(f"已提交副作用 {ekey!r} 的回执不可被覆盖篡改")
            allowed_prev = {"in_flight", "unknown_outcome"} if allow_from_unknown else {"in_flight"}
            if cur_status not in allowed_prev:
                raise CheckpointIntegrityError(
                    f"副作用 {ekey!r} 当前状态为 {cur_status!r}，不允许直接提交为 committed"
                )

            next_seq = int(run_row["commit_seq"]) + 1
            conn.execute(
                "UPDATE runs SET commit_seq = ?, updated_at = ? WHERE run_id = ?",
                (next_seq, now, lease.run_id),
            )
            conn.execute(
                """
                UPDATE side_effects
                SET status = 'committed', fencing_token = ?, committed_seq = ?,
                    result_json = ?, error_message = NULL, updated_at = ?
                WHERE run_id = ? AND effect_key = ?
                """,
                (lease.fencing_token, next_seq, result_json, now, lease.run_id, ekey),
            )
            updated = conn.execute(
                "SELECT * FROM side_effects WHERE run_id = ? AND effect_key = ?",
                (lease.run_id, ekey),
            ).fetchone()
            return self._row_to_side_effect(updated)

    def mark_side_effect_failed_no_effect(
        self,
        *,
        lease: WorkerLease,
        effect_key: str,
        error_message: str,
    ) -> SideEffectRecord:
        """仅当明确确认未触发远端副作用（如前置校验失败或对账未落库）时标记可按原键安全重试。"""
        ekey = _require_non_empty_str(effect_key, "effect_key")
        msg = _require_non_empty_str(error_message, "error_message")
        with self._write_tx() as conn:
            now = float(self._clock())
            self._assert_lease_valid_locked(conn, lease.run_id, lease, now)
            row = conn.execute(
                "SELECT * FROM side_effects WHERE run_id = ? AND effect_key = ?",
                (lease.run_id, ekey),
            ).fetchone()
            if row is None:
                raise DurableCheckpointError(f"副作用记录不存在: {ekey!r}")
            if str(row["status"]) == "committed":
                raise CheckpointIntegrityError(f"已提交副作用 {ekey!r} 禁止回退为失败")
            conn.execute(
                """
                UPDATE side_effects
                SET status = 'failed_no_effect', fencing_token = ?, error_message = ?, updated_at = ?
                WHERE run_id = ? AND effect_key = ?
                """,
                (lease.fencing_token, msg, now, lease.run_id, ekey),
            )
            updated = conn.execute(
                "SELECT * FROM side_effects WHERE run_id = ? AND effect_key = ?",
                (lease.run_id, ekey),
            ).fetchone()
            return self._row_to_side_effect(updated)

    def _row_to_side_effect(self, row: sqlite3.Row) -> SideEffectRecord:
        payload = json.loads(row["result_json"]) if row["result_json"] is not None else None
        return SideEffectRecord(
            effect_key=str(row["effect_key"]),
            run_id=str(row["run_id"]),
            step_index=int(row["step_index"]),
            tool_call_id=str(row["tool_call_id"]),
            tool_name=str(row["tool_name"]),
            idempotency_key=str(row["idempotency_key"]),
            args_sha256=str(row["args_sha256"]),
            status=row["status"],
            fencing_token=int(row["fencing_token"]),
            committed_seq=int(row["committed_seq"]) if row["committed_seq"] is not None else None,
            result_payload=payload,
            error_message=row["error_message"],
        )

    def resume_after_crash(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_ttl_seconds: float = 30.0,
        reconciler: Callable[[SideEffectRecord], ReconcileDecision] | None = None,
    ) -> ResumePlan:
        """崩溃恢复总入口：保留人工审批门禁 → 领新围栏租约 → 残留 in_flight 标 unknown_outcome → 短事务外先查真态对账。"""
        rid = _require_non_empty_str(run_id, "run_id")
        # 1. 若任务正处于人工审批挂起态，普通崩溃恢复绝不跳过审批（必须走 resume_after_hitl_approval）
        ckpt_probe = self.load_latest_checkpoint(rid)
        if ckpt_probe.status == "paused_hitl":
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM side_effects WHERE run_id = ? ORDER BY step_index, effect_key",
                    (rid,),
                ).fetchall()
                committed = {
                    str(r["effect_key"]): self._row_to_side_effect(r)
                    for r in rows
                    if str(r["status"]) == "committed"
                }
            return ResumePlan(
                checkpoint=ckpt_probe,
                lease=None,
                committed_effects=committed,
                unknown_outcome_effects=(),
                can_continue_immediately=False,
                wrap_up_required=False,
                wrap_up_reason=None,
                awaiting_hitl_id=ckpt_probe.pending_hitl_id,
            )

        lease = self.claim_or_steal_lease(
            rid,
            worker_id=worker_id,
            lease_ttl_seconds=lease_ttl_seconds,
        )

        # 短事务 1：把所有崩溃遗留的 in_flight 副作用原子升级为 unknown_outcome
        with self._write_tx() as conn:
            now = float(self._clock())
            self._assert_lease_valid_locked(conn, rid, lease, now)
            conn.execute(
                """
                UPDATE side_effects
                SET status = 'unknown_outcome', updated_at = ?
                WHERE run_id = ? AND status = 'in_flight'
                """,
                (now, rid),
            )
            rows = conn.execute(
                "SELECT * FROM side_effects WHERE run_id = ? ORDER BY step_index, effect_key",
                (rid,),
            ).fetchall()
            all_effects = [self._row_to_side_effect(r) for r in rows]

        # 短事务外执行外部真态查询（严禁在数据库锁内做网络 I/O）
        unknowns = [e for e in all_effects if e.status == "unknown_outcome"]
        if unknowns and reconciler is not None:
            for item in unknowns:
                decision = reconciler(item)
                if decision.outcome == "already_committed":
                    self.commit_side_effect(
                        lease=lease,
                        effect_key=item.effect_key,
                        result_payload=decision.receipt,
                        allow_from_unknown=True,
                    )
                elif decision.outcome == "not_applied":
                    self.mark_side_effect_failed_no_effect(
                        lease=lease,
                        effect_key=item.effect_key,
                        error_message=decision.note or "reconciled_not_applied",
                    )

        # 短事务 2：对账结束后在同一写事务内重验运行代次、围栏令牌、租约归属与到期时间，
        # 彻底杜绝慢对账期间租约已过期/被新 Worker 接管却仍返回可执行 ResumePlan
        with self._write_tx() as conn:
            now = float(self._clock())
            run_row = self._assert_lease_valid_locked(conn, rid, lease, now)
            ckpt = self._load_latest_checkpoint_locked(conn, rid)
            rows = conn.execute(
                "SELECT * FROM side_effects WHERE run_id = ? ORDER BY step_index, effect_key",
                (rid,),
            ).fetchall()
            refreshed = [self._row_to_side_effect(r) for r in rows]

            committed = {e.effect_key: e for e in refreshed if e.status == "committed"}
            remaining_unknowns = tuple(
                e for e in refreshed if e.status in ("unknown_outcome", "in_flight")
            )

            if remaining_unknowns:
                if ckpt.status != "needs_reconcile":
                    ckpt = self._save_checkpoint_locked(
                        conn,
                        run_row=run_row,
                        lease=lease,
                        now=now,
                        step_index=ckpt.step_index,
                        status="needs_reconcile",
                        budget=ckpt.budget,
                        transcript_head_seq=ckpt.transcript_head_seq,
                        transcript_sha256=ckpt.transcript_sha256,
                        completed_steps=ckpt.completed_steps,
                        artifact_digests=ckpt.artifact_digests,
                        pending_hitl_id=None,
                        last_error_kind="unknown_side_effect_outcome",
                        ledger_state=ckpt.ledger_state,
                        expected_checkpoint_id=ckpt.checkpoint_id,
                    )
                else:
                    # 已处于 needs_reconcile 且仍无法对账：显式释放本次临时租约，与返回的 lease=None 契约一致
                    conn.execute(
                        "UPDATE runs SET lease_owner = NULL, lease_expires_at = 0.0, updated_at = ? WHERE run_id = ?",
                        (now, rid),
                    )
                return ResumePlan(
                    checkpoint=ckpt,
                    lease=None,
                    committed_effects=committed,
                    unknown_outcome_effects=remaining_unknowns,
                    can_continue_immediately=False,
                    wrap_up_required=False,
                    wrap_up_reason=None,
                )

            if ckpt.status != "running":
                ckpt = self._save_checkpoint_locked(
                    conn,
                    run_row=run_row,
                    lease=lease,
                    now=now,
                    step_index=ckpt.step_index,
                    status="running",
                    budget=ckpt.budget,
                    transcript_head_seq=ckpt.transcript_head_seq,
                    transcript_sha256=ckpt.transcript_sha256,
                    completed_steps=ckpt.completed_steps,
                    artifact_digests=ckpt.artifact_digests,
                    pending_hitl_id=None,
                    last_error_kind=None,
                    ledger_state=ckpt.ledger_state,
                    expected_checkpoint_id=ckpt.checkpoint_id,
                )

        exhausted, ex_reason = ckpt.budget.is_exhausted()
        if exhausted:
            return ResumePlan(
                checkpoint=ckpt,
                lease=lease,
                committed_effects=committed,
                unknown_outcome_effects=(),
                can_continue_immediately=False,
                wrap_up_required=True,
                wrap_up_reason=ex_reason,
            )

        wrap_up, wrap_reason = ckpt.budget.should_wrap_up()
        return ResumePlan(
            checkpoint=ckpt,
            lease=lease,
            committed_effects=committed,
            unknown_outcome_effects=(),
            can_continue_immediately=True,
            wrap_up_required=wrap_up,
            wrap_up_reason=wrap_reason,
        )

    def fork_from_checkpoint(
        self,
        *,
        source_checkpoint_id: str,
        new_run_id: str,
        tenant_id: str,
        worker_id: str,
        lease_ttl_seconds: float = 30.0,
    ) -> tuple[DurableCheckpoint, WorkerLease]:
        """从历史检查点派生同租户新分支：按 commit_seq 精确继承当时已提交副作用，拒绝跨租户与跳过审批分叉（对齐 langgraph #8548）。"""
        src_id = _require_non_empty_str(source_checkpoint_id, "source_checkpoint_id")
        new_rid = _require_non_empty_str(new_run_id, "new_run_id")
        tid = _require_non_empty_str(tenant_id, "tenant_id")
        wid = _require_non_empty_str(worker_id, "worker_id")
        ttl = _require_positive_float(lease_ttl_seconds, "lease_ttl_seconds")
        run_gen = secrets.token_hex(12)

        with self._write_tx() as conn:
            now = float(self._clock())
            expires_at = now + ttl
            src_row = conn.execute(
                """
                SELECT c.*, r.tenant_id AS source_tenant_id
                FROM checkpoints c
                JOIN runs r ON c.run_id = r.run_id
                WHERE c.checkpoint_id = ?
                """,
                (src_id,),
            ).fetchone()
            if src_row is None:
                raise DurableCheckpointError(f"源检查点不存在: {src_id!r}")
            if str(src_row["source_tenant_id"]) != tid:
                raise CheckpointIntegrityError(
                    f"禁止跨租户分叉检查点：source_tenant={src_row['source_tenant_id']!r}, target_tenant={tid!r}"
                )
            src_ckpt = self._row_to_checkpoint(src_row)
            if src_ckpt.status in ("paused_hitl", "needs_reconcile"):
                raise CheckpointIntegrityError(
                    f"源检查点处于 {src_ckpt.status!r} 挂起/待对账态，禁止分叉绕过审批或对账门禁"
                )

            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (new_rid,)).fetchone()
            if exists is not None:
                raise DurableCheckpointError(f"目标分支 run_id 已存在: {new_rid!r}")

            epoch = self._allocate_next_epoch_locked(conn, new_rid)
            commit_seq = 1
            new_ckpt_id = f"{new_rid}:ckpt:{commit_seq}:s{src_ckpt.step_index}:e{epoch}"
            fork_payload = {
                "schema_version": CHECKPOINT_SCHEMA_VERSION,
                "step_index": src_ckpt.step_index,
                "status": "running",
                "budget": src_ckpt.budget.to_dict(),
                "transcript_head_seq": src_ckpt.transcript_head_seq,
                "transcript_sha256": src_ckpt.transcript_sha256,
                "completed_steps": list(src_ckpt.completed_steps),
                "artifact_digests": dict(src_ckpt.artifact_digests),
                "pending_hitl_id": None,
                "last_error_kind": None,
                "ledger_state": dict(src_ckpt.ledger_state) if src_ckpt.ledger_state is not None else None,
            }
            payload_json = _canonical_json(fork_payload)
            payload_sha = _sha256_text(payload_json)

            conn.execute(
                """
                INSERT INTO runs(
                    run_id, run_generation, tenant_id, status, fencing_token, commit_seq,
                    lease_owner, lease_expires_at, latest_checkpoint_id, latest_step_index,
                    pending_hitl_id, created_at, updated_at
                ) VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (new_rid, run_gen, tid, epoch, commit_seq, wid, expires_at, new_ckpt_id, src_ckpt.step_index, now, now),
            )
            conn.execute(
                """
                INSERT INTO checkpoints(
                    checkpoint_id, run_id, parent_checkpoint_id, schema_version, commit_seq,
                    step_index, status, fencing_token, payload_json, payload_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)
                """,
                (
                    new_ckpt_id,
                    new_rid,
                    src_id,
                    CHECKPOINT_SCHEMA_VERSION,
                    commit_seq,
                    src_ckpt.step_index,
                    epoch,
                    payload_json,
                    payload_sha,
                    now,
                ),
            )

            # 精确按 commit_seq 继承当时已提交副作用，同一步更晚提交或废弃分支挂起写入均不泄漏
            committed_rows = conn.execute(
                """
                SELECT * FROM side_effects
                WHERE run_id = ? AND status = 'committed'
                  AND committed_seq IS NOT NULL AND committed_seq <= ?
                """,
                (src_ckpt.run_id, src_ckpt.commit_seq),
            ).fetchall()
            for r in committed_rows:
                fork_ekey = build_deterministic_effect_key(
                    new_rid, int(r["step_index"]), str(r["tool_call_id"])
                )
                conn.execute(
                    """
                    INSERT INTO side_effects(
                        effect_key, run_id, step_index, tool_call_id, tool_name,
                        idempotency_key, args_sha256, status, fencing_token,
                        committed_seq, result_json, error_message, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'committed', ?, ?, ?, NULL, ?)
                    """,
                    (
                        fork_ekey,
                        new_rid,
                        int(r["step_index"]),
                        str(r["tool_call_id"]),
                        str(r["tool_name"]),
                        str(r["idempotency_key"]),
                        str(r["args_sha256"]),
                        epoch,
                        commit_seq,
                        r["result_json"],
                        now,
                    ),
                )

        lease = WorkerLease(
            run_id=new_rid,
            run_generation=run_gen,
            worker_id=wid,
            fencing_token=epoch,
            expires_at=expires_at,
        )
        ckpt = DurableCheckpoint(
            checkpoint_id=new_ckpt_id,
            run_id=new_rid,
            parent_checkpoint_id=src_id,
            schema_version=CHECKPOINT_SCHEMA_VERSION,
            commit_seq=commit_seq,
            step_index=src_ckpt.step_index,
            status="running",
            fencing_token=epoch,
            budget=src_ckpt.budget,
            transcript_head_seq=src_ckpt.transcript_head_seq,
            transcript_sha256=src_ckpt.transcript_sha256,
            completed_steps=src_ckpt.completed_steps,
            artifact_digests=src_ckpt.artifact_digests,
            ledger_state=src_ckpt.ledger_state,
            created_at=now,
        )
        return ckpt, lease

    def prune_terminal_runs(self, *, finished_before: float) -> int:
        """仅清理最新权威状态为终态、早于阈值且无未决副作用的旧运行（高水位表永久保留防复用 run_id 复活旧租约）。"""
        cutoff = _require_non_negative_float(finished_before, "finished_before")
        with self._write_tx() as conn:
            placeholders = ",".join("?" for _ in TERMINAL_RUN_STATUSES)
            params: list[Any] = [*sorted(TERMINAL_RUN_STATUSES), cutoff]
            cursor = conn.execute(
                f"""
                DELETE FROM runs
                WHERE status IN ({placeholders})
                  AND updated_at < ?
                  AND NOT EXISTS (
                      SELECT 1 FROM side_effects s
                      WHERE s.run_id = runs.run_id
                        AND s.status IN ('in_flight', 'unknown_outcome')
                  )
                """,
                params,
            )
            return int(cursor.rowcount)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    now_box = [1000.0]
    external_refund_ledger: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "agent_workspace"
        ws.mkdir()
        db_file = Path(tmp) / "protected_runtime" / "checkpoints.db"
        db_file.parent.mkdir()
        run_id = derive_deterministic_run_id("ord-9042", "refund_agent")

        # 进程 A：写前登记副作用、外部真实入账后未提交回执即关闭数据库（模拟崩溃重启）
        with DurableHarnessStore(db_file, agent_writable_workspace=ws, clock=lambda: now_box[0]) as store_a:
            budget = PersistentBudgetState(
                max_steps=6, max_tool_calls=8, max_tokens=16000, max_cost_usd=0.5, max_wall_seconds=120.0
            )
            ckpt0, lease_a = store_a.create_run(
                run_id=run_id, tenant_id="t-a", budget=budget, worker_id="worker-a", lease_ttl_seconds=30.0
            )
            b1 = ckpt0.budget.charge(steps=2, tool_calls=1, tokens=2400, cost_usd=0.08, wall_seconds=4.5)
            store_a.save_checkpoint(
                lease=lease_a,
                step_index=1,
                status="running",
                budget=b1,
                transcript_head_seq=4,
                transcript_sha256=_sha256_json(["msg1", "msg2"]),
                completed_steps=("fetch_order", "check_logistics"),
            )
            action, eff = store_a.begin_side_effect(
                lease=lease_a,
                step_index=2,
                tool_call_id="call_refund_1",
                tool_name="refund_line",
                idempotency_key="idem_ORD9042_line2",
                args={"order_id": "ORD-9042", "amount": 80},
            )
            assert action == "execute"
            # 模拟外部网关已按幂等键入账，但进程 A 在 commit_side_effect 前宕机
            external_refund_ledger["idem_ORD9042_line2"] = {"refund_id": "RF-80", "amount": 80}

        # 进程 B 重新打开同一 SQLite 文件接管恢复，并先查外部真账复用回执，0 重复扣款
        now_box[0] += 35.0
        with DurableHarnessStore(db_file, agent_writable_workspace=ws, clock=lambda: now_box[0]) as store_b:
            plan = store_b.resume_after_crash(
                run_id,
                worker_id="worker-b",
                lease_ttl_seconds=30.0,
                reconciler=lambda rec: (
                    ReconcileDecision(outcome="already_committed", receipt=external_refund_ledger[rec.idempotency_key])
                    if rec.idempotency_key in external_refund_ledger
                    else ReconcileDecision(outcome="not_applied")
                ),
            )
            assert plan.can_continue_immediately and plan.lease is not None and plan.lease.fencing_token == 2
            assert plan.checkpoint.budget.remaining_steps == 4
            assert plan.committed_effects[eff.effect_key].result_payload["refund_id"] == "RF-80"

            try:
                store_b.save_checkpoint(
                    lease=lease_a,
                    step_index=2,
                    status="verified_done",
                    budget=b1,
                    transcript_head_seq=5,
                    transcript_sha256=_sha256_json(["stale"]),
                )
                raise AssertionError("旧 Worker 必须被围栏令牌拒绝")
            except LeaseFencedError:
                pass
            print(
                f"自检通过：重开库恢复 epoch={plan.lease.fencing_token} | 剩余步数={plan.checkpoint.budget.remaining_steps}/6 | "
                f"已对账复用副作用={len(plan.committed_effects)}"
            )
