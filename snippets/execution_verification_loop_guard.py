"""长任务真实执行校验闭环、外置进度账本（Progress Ledger）与防假完成守卫（零第三方依赖，兼容 Python 3.10+）。

解决长程 Agent 执行中的四类真实线上事故：
1. 模型「嘴上宣称已完成」（premature completion），或仅把异步任务派发到后台就当成成功结束，但数据库账实
   对不上、单测未跑通或关键产物内容不符（对齐 pydantic/pydantic-ai PR #13733 / #18985，bytedance/deer-flow PR #9413）；
2. 多轮上下文压缩后丢失订单号、金额红线、已完成里程碑与真实产物哈希，导致后续决策出现目标漂移（Context Drift），
   或恢复时继续消费未经响应后置校验（after_model_request）的截断回复（对齐 pydantic/pydantic-ai PR #16472）；
3. 简单按工具调用次数判死循环会误杀正常的「改代码 -> 重跑单测」校验修复循环，而只看动态错误文本又抓不住
   「同错因 + 同产物哈希」或回退到历史失败态的震荡停滞（对齐 pydantic/pydantic-ai PR #15601 / #13745）；
4. 校验重试次数或运行预算耗尽后，控制器未锁定终态或误发 ``success`` 把半成品当最终答复返回给用户
   （对齐 bytedance/deer-flow PR #9413，pydantic/pydantic-ai PR #13670）。

核心机制：
- **ProgressLedger & ArtifactManifest（可序列化外置账本）**：独立记录任务目标、硬约束不变量、里程碑状态与真实落盘
  产物 SHA-256 哈希，支持 ``to_dict()/from_dict()`` 随检查点持久恢复，每轮向 L2 生成精简确定性硬事实卡。
- **ExecutionVerificationGate（确定性外部校验闸门）**：内置 ``after_model_checks_passed``（默认 fail-closed）与
  未结算后台任务硬检，串联结构契约（含精确字段与有限数值守恒）、只读 SQL 聚合真态、真实 JSON 产物内容核对等
  校验器；不可重试致命异常（``FatalVerificationError``）直抛不吞，普通异常与非法返回均 fail-closed。
- **VerificationLoopController（锁定终态的有界修复控制器）**：基于 ``(artifact_digest, stable_failure_bundle)``
  （脱离动态时间戳/请求 ID 文本）判别进展，放行正常改测循环，精准捕获原地空转与回退历史失败态震荡，首次进入
  ``verified_done`` 或 ``degraded_unverified`` 即锁定终态并支持状态导出恢复。

直接运行内置自检：
    python snippets/execution_verification_loop_guard.py
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

MilestoneStatus = Literal["pending", "in_progress", "verified", "failed"]
AuthoritativeOutcomeStatus = Literal[
    "continue_repair",
    "verified_done",
    "degraded_unverified",
    "blocked_unchecked_response",
]


class FatalVerificationError(RuntimeError):
    """不可通过模型继续修复解决的致命校验错误（如预算耗尽、策略拒绝或环境不可用）。"""


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须为非空字符串")
    if value != value.strip():
        raise ValueError(f"{label} 不允许包含首尾空白")
    return value


def _require_positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} 必须为正整数")
    return value


def _require_non_negative_int(value: Any, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} 必须为非负整数")
    return value


def _strict_value_equal(actual: Any, expected: Any) -> bool:
    """严格值比较：避免 Python 中 bool 与 int（如 True == 1）发生隐式等价误判。"""
    if (type(actual) is bool) != (type(expected) is bool):
        return False
    return bool(actual == expected)


def _require_finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须为有限数值")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} 超出有限浮点范围") from exc
    if not math.isfinite(out):
        raise ValueError(f"{label} 必须为有限数值（禁止 NaN/Inf）")
    return out


def _resolve_safe_workspace_file(workspace_root: str | Path, raw_rel: str) -> tuple[str, Path]:
    """校验工作区相对路径：拦截路径穿越、绝对路径、盘符路径与逐级符号链接。"""
    root = Path(workspace_root).resolve()
    rel = _require_non_empty_str(raw_rel, "relative_path").replace("\\", "/")
    has_drive = len(rel) >= 2 and rel[1] == ":" and rel[0].isalpha()
    if rel.startswith("/") or has_drive or Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise ValueError(f"非法产物相对路径: {raw_rel!r}")
    probe = root
    for part in Path(rel).parts:
        probe = probe / part
        if probe.is_symlink():
            raise ValueError(f"产物路径包含符号链接，拒绝核验: {raw_rel!r}")
    candidate = root / rel
    if candidate.exists():
        resolved = candidate.resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"产物路径越界工作区: {raw_rel!r}") from exc
        return rel, resolved
    return rel, candidate


@dataclass(frozen=True)
class ArtifactEntry:
    """工作区真实产物的只读指纹快照（拒绝符号链接与越界路径）。"""

    relative_path: str
    sha256: str
    size_bytes: int


def snapshot_artifact_manifest(
    workspace_root: str | Path,
    relative_paths: Sequence[str],
) -> dict[str, ArtifactEntry]:
    """扫描指定产物列表并计算真实内容 SHA-256；缺失文件不记入清单，符号链接或越界路径直接抛错。"""
    manifest: dict[str, ArtifactEntry] = {}
    for raw_rel in relative_paths:
        rel, candidate = _resolve_safe_workspace_file(workspace_root, raw_rel)
        if not candidate.exists():
            continue
        if not candidate.is_file():
            raise ValueError(f"产物路径不是普通文件: {raw_rel!r}")
        raw_bytes = candidate.read_bytes()
        manifest[rel] = ArtifactEntry(
            relative_path=rel,
            sha256=hashlib.sha256(raw_bytes).hexdigest(),
            size_bytes=len(raw_bytes),
        )
    return manifest


def manifest_fingerprint(manifest: Mapping[str, ArtifactEntry]) -> str:
    """计算整个产物清单的稳定指纹，用于区分「已改动产物重跑校验」与「原地空转」。"""
    compact = {
        k: {"sha256": v.sha256, "size_bytes": v.size_bytes}
        for k, v in sorted(manifest.items())
    }
    return _sha256_text(_canonical_json(compact))


@dataclass(frozen=True)
class MilestoneRecord:
    """进度账本中的单个里程碑。"""

    milestone_id: str
    description: str
    status: MilestoneStatus = "pending"
    evidence_note: str = ""


class ProgressLedger:
    """可序列化外置结构化进度账本：独立于对话历史保存目标、硬不变量、里程碑与产物哈希清单。"""

    def __init__(
        self,
        *,
        goal: str,
        invariants: Sequence[str],
        milestones: Sequence[tuple[str, str]],
    ) -> None:
        self.goal = _require_non_empty_str(goal, "goal")
        self.invariants = tuple(_require_non_empty_str(item, "invariant") for item in invariants)
        self._milestones: dict[str, MilestoneRecord] = {}
        for mid, desc in milestones:
            clean_id = _require_non_empty_str(mid, "milestone_id")
            if clean_id in self._milestones:
                raise ValueError(f"重复里程碑 ID: {clean_id!r}")
            self._milestones[clean_id] = MilestoneRecord(
                milestone_id=clean_id,
                description=_require_non_empty_str(desc, "milestone_description"),
            )
        self._artifacts: dict[str, ArtifactEntry] = {}

    def update_milestone(
        self,
        milestone_id: str,
        status: MilestoneStatus,
        *,
        evidence_note: str = "",
    ) -> MilestoneRecord:
        if milestone_id not in self._milestones:
            raise KeyError(f"未知里程碑 ID: {milestone_id!r}")
        if status not in ("pending", "in_progress", "verified", "failed"):
            raise ValueError(f"非法里程碑状态: {status!r}")
        prev = self._milestones[milestone_id]
        updated = MilestoneRecord(
            milestone_id=prev.milestone_id,
            description=prev.description,
            status=status,
            evidence_note=evidence_note.strip(),
        )
        self._milestones[milestone_id] = updated
        return updated

    def sync_artifacts(self, manifest: Mapping[str, ArtifactEntry]) -> str:
        self._artifacts = dict(manifest)
        return manifest_fingerprint(self._artifacts)

    def unverified_milestones(self) -> tuple[MilestoneRecord, ...]:
        return tuple(m for m in self._milestones.values() if m.status != "verified")

    def to_dict(self) -> dict[str, Any]:
        """导出可写入 DurableHarnessStore 检查点的规范化字典，支持跨进程重启恢复。"""
        return {
            "goal": self.goal,
            "invariants": list(self.invariants),
            "milestones": [
                {
                    "milestone_id": m.milestone_id,
                    "description": m.description,
                    "status": m.status,
                    "evidence_note": m.evidence_note,
                }
                for m in self._milestones.values()
            ],
            "artifacts": {
                k: {"relative_path": v.relative_path, "sha256": v.sha256, "size_bytes": v.size_bytes}
                for k, v in sorted(self._artifacts.items())
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProgressLedger:
        milestones_raw = data["milestones"]
        ledger = cls(
            goal=data["goal"],
            invariants=data.get("invariants", ()),
            milestones=[(m["milestone_id"], m["description"]) for m in milestones_raw],
        )
        for m in milestones_raw:
            ledger.update_milestone(
                m["milestone_id"],
                m["status"],
                evidence_note=m.get("evidence_note", ""),
            )
        arts_raw = data.get("artifacts", {})
        ledger.sync_artifacts(
            {
                k: ArtifactEntry(
                    relative_path=v["relative_path"],
                    sha256=v["sha256"],
                    size_bytes=v["size_bytes"],
                )
                for k, v in arts_raw.items()
            }
        )
        return ledger

    def render_hard_fact_card(self) -> str:
        """生成面向 L2 上下文层的精简确定性硬事实卡，防止多轮压缩后目标与红线漂移。"""
        lines = [f"[硬事实账本｜目标] {self.goal}"]
        if self.invariants:
            lines.append("[硬约束红线] " + "；".join(self.invariants))
        lines.append("[里程碑真态]")
        for m in self._milestones.values():
            note = f"（{m.evidence_note}）" if m.evidence_note else ""
            lines.append(f"- {m.milestone_id}: {m.status} | {m.description}{note}")
        if self._artifacts:
            lines.append("[已落盘产物哈希]")
            for rel, entry in sorted(self._artifacts.items()):
                lines.append(f"- {rel}: sha256={entry.sha256[:12]} ({entry.size_bytes}B)")
        return "\n".join(lines)


@dataclass(frozen=True)
class VerificationCheckResult:
    """单个确定性外部校验器的实测结果。

    ``stable_key`` 用于停滞/震荡指纹计算，脱离动态时间戳或请求 ID；``summary`` 仅作诊断与修复提示。
    """

    check_name: str
    passed: bool
    summary: str
    error_code: str | None = None
    stable_key: str | None = None
    observed: Mapping[str, Any] = field(default_factory=dict)

    def failure_signature(self) -> str:
        if self.passed:
            return ""
        identity = self.stable_key if self.stable_key is not None else f"{self.check_name}:{self.error_code or 'failed'}"
        return _sha256_text(_canonical_json({"check": self.check_name, "code": self.error_code or "failed", "key": identity}))[:16]


@dataclass(frozen=True)
class CandidateCompletion:
    """模型宣称完成的候选交付与运行元信息（after_model_checks_passed 默认 False 坚持 fail-closed 且严格限定 bool）。"""

    claim_text: str
    structured_payload: Mapping[str, Any] | None = None
    after_model_checks_passed: bool = False
    pending_background_tasks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.after_model_checks_passed) is not bool:
            raise TypeError(
                f"after_model_checks_passed 必须为严格 bool 类型，当前为 {type(self.after_model_checks_passed).__name__}"
            )


@dataclass(frozen=True)
class VerificationReport:
    """一轮确定性外部校验的完整报告。"""

    all_passed: bool
    results: tuple[VerificationCheckResult, ...]
    artifact_digest: str
    failure_bundle_signature: str

    def build_repair_feedback(self) -> str:
        failed = [r for r in self.results if not r.passed]
        if not failed:
            return "全部确定性校验项均已通过。"
        lines = ["外部校验未通过，禁止宣告完成，请逐项修复以下实测差异："]
        for item in failed:
            code = f"[{item.error_code}] " if item.error_code else ""
            lines.append(f"- {item.check_name}: {code}{item.summary}")
        return "\n".join(lines)


VerifierFn = Callable[[CandidateCompletion, Mapping[str, ArtifactEntry]], VerificationCheckResult]


def make_required_fields_verifier(
    check_name: str,
    required_keys: Sequence[str],
    *,
    exact_values: Mapping[str, Any] | None = None,
    numeric_invariants: Mapping[str, float] | None = None,
) -> VerifierFn:
    """构造确定性结构化契约校验器（核对必填字段、精确业务键值与有限数值守恒，拒绝 NaN/Inf）。"""
    keys = tuple(_require_non_empty_str(k, "required_key") for k in required_keys)
    expected_exact = dict(exact_values or {})
    expected_nums = {
        _require_non_empty_str(k, "numeric_field"): _require_finite_number(v, f"expected[{k}]")
        for k, v in (numeric_invariants or {}).items()
    }

    def _verify(
        candidate: CandidateCompletion,
        _artifacts: Mapping[str, ArtifactEntry],
    ) -> VerificationCheckResult:
        payload = candidate.structured_payload
        if not isinstance(payload, Mapping):
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="missing_payload",
                stable_key="missing_payload",
                summary="缺少结构化交付对象 structured_payload",
            )
        missing = [k for k in keys if k not in payload or payload[k] is None]
        if missing:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="missing_fields",
                stable_key="missing:" + ",".join(sorted(missing)),
                summary=f"缺少必填字段: {', '.join(missing)}",
                observed={"missing": missing},
            )
        for field_name, expected_val in expected_exact.items():
            if field_name not in payload:
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="exact_field_missing",
                    stable_key=f"exact_missing:{field_name}",
                    summary=f"缺少精确核对字段 {field_name}",
                )
            actual = payload[field_name]
            if not _strict_value_equal(actual, expected_val):
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="exact_value_mismatch",
                    stable_key=f"exact:{field_name}:{actual!r}",
                    summary=f"字段 {field_name} 实测={actual!r} 与目标={expected_val!r} 不一致",
                    observed={field_name: actual, "expected": expected_val},
                )
        for field_name, target_val in expected_nums.items():
            raw_actual = payload.get(field_name)
            try:
                actual_num = _require_finite_number(raw_actual, field_name)
            except ValueError:
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="invalid_numeric_field",
                    stable_key=f"invalid_num:{field_name}",
                    summary=f"字段 {field_name} 必须为有限数值，当前为 {raw_actual!r}",
                )
            if abs(actual_num - target_val) > 1e-6:
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="numeric_mismatch",
                    stable_key=f"num:{field_name}:{round(actual_num, 6)}",
                    summary=f"字段 {field_name} 实测={actual_num} 与期望={target_val} 不一致",
                    observed={field_name: actual_num, "expected": target_val},
                )
        return VerificationCheckResult(check_name=check_name, passed=True, summary="结构、业务键与数值守恒通过")

    return _verify


def make_sqlite_state_verifier(
    check_name: str,
    conn: sqlite3.Connection,
    query: str,
    *,
    params: Sequence[Any] = (),
    expect_row: tuple[Any, ...],
) -> VerifierFn:
    """构造数据库真实状态断言器（推荐用 COUNT/SUM 聚合查询核对真账总量与条数，杜绝重复流水漏检）。"""
    clean_sql = _require_non_empty_str(query, "query")
    if ";" in clean_sql.rstrip(";") or not clean_sql.lstrip().upper().startswith("SELECT"):
        raise ValueError("数据库状态校验查询只允许单条只读 SELECT 语句")

    def _verify(
        _candidate: CandidateCompletion,
        _artifacts: Mapping[str, ArtifactEntry],
    ) -> VerificationCheckResult:
        row = conn.execute(clean_sql, tuple(params)).fetchone()
        actual = tuple(row) if row is not None else None
        if actual != expect_row:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="db_state_mismatch",
                stable_key=f"db:{actual!r}",
                summary=f"数据库真实状态不符：actual={actual!r}, expected={expect_row!r}",
                observed={"actual": actual, "expected": expect_row},
            )
        return VerificationCheckResult(
            check_name=check_name,
            passed=True,
            summary=f"数据库真态核对一致：{actual!r}",
            observed={"actual": actual},
        )

    return _verify


def make_artifact_presence_verifier(
    check_name: str,
    required_files: Sequence[str],
    *,
    min_bytes: int = 1,
) -> VerifierFn:
    """构造工作区真实产物存在性核对器（验证文件真实落盘且达到最小字节数）。"""
    files = tuple(_require_non_empty_str(f, "required_file").replace("\\", "/") for f in required_files)

    def _verify(
        _candidate: CandidateCompletion,
        artifacts: Mapping[str, ArtifactEntry],
    ) -> VerificationCheckResult:
        missing = [f for f in files if f not in artifacts]
        if missing:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_missing",
                stable_key="missing:" + ",".join(sorted(missing)),
                summary=f"宣称已交付但以下产物未真实落盘: {', '.join(missing)}",
                observed={"missing": missing},
            )
        too_small = [f for f in files if artifacts[f].size_bytes < min_bytes]
        if too_small:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_empty",
                stable_key="small:" + ",".join(sorted(too_small)),
                summary=f"以下产物字节数小于最小阈值 {min_bytes}: {', '.join(too_small)}",
                observed={"too_small": too_small},
            )
        return VerificationCheckResult(
            check_name=check_name,
            passed=True,
            summary=f"{len(files)} 个产物均已真实落盘并记录哈希",
        )

    return _verify


def make_json_artifact_verifier(
    check_name: str,
    workspace_root: str | Path,
    relative_path: str,
    *,
    exact_values: Mapping[str, Any] | None = None,
    numeric_invariants: Mapping[str, float] | None = None,
    must_match_candidate_keys: Sequence[str] = (),
) -> VerifierFn:
    """读取并解析工作区真实 JSON 产物，核对文件内容与期望业务键值、数值及候选交付一致（拒绝 1 字节空壳文件）。"""
    expected_exact = dict(exact_values or {})
    expected_nums = {
        _require_non_empty_str(k, "numeric_field"): _require_finite_number(v, f"expected[{k}]")
        for k, v in (numeric_invariants or {}).items()
    }
    match_keys = tuple(_require_non_empty_str(k, "match_key") for k in must_match_candidate_keys)

    def _verify(
        candidate: CandidateCompletion,
        artifacts: Mapping[str, ArtifactEntry],
    ) -> VerificationCheckResult:
        rel, resolved = _resolve_safe_workspace_file(workspace_root, relative_path)
        if rel not in artifacts or not resolved.is_file():
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_missing",
                stable_key=f"missing:{rel}",
                summary=f"JSON 产物未真实落盘: {rel}",
            )
        # 一次读取磁盘原始字节，校验与 ArtifactManifest 的大小和 SHA-256 严格一致，再基于同一份字节解析 JSON
        try:
            raw_bytes = resolved.read_bytes()
        except OSError as exc:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_read_error",
                stable_key=f"read_err:{rel}",
                summary=f"读取产物 {rel} 失败: {exc}",
            )
        entry = artifacts[rel]
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if len(raw_bytes) != entry.size_bytes or actual_sha != entry.sha256:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_manifest_drift",
                stable_key=f"manifest_drift:{rel}",
                summary=(
                    f"产物 {rel} 实际字节/哈希与 Manifest 不一致（size={len(raw_bytes)} vs {entry.size_bytes}），"
                    "请重新采样 ArtifactManifest 后再验真"
                ),
            )
        try:
            doc = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_invalid_json",
                stable_key=f"bad_json:{rel}",
                summary=f"产物 {rel} 非合法 JSON: {exc}",
            )
        if not isinstance(doc, Mapping):
            return VerificationCheckResult(
                check_name=check_name,
                passed=False,
                error_code="artifact_invalid_json",
                stable_key=f"not_obj:{rel}",
                summary=f"产物 {rel} 顶层必须为 JSON 对象",
            )
        for field_name, target_val in expected_exact.items():
            if field_name not in doc:
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="artifact_field_missing",
                    stable_key=f"doc_missing:{field_name}",
                    summary=f"产物 {rel} 缺少必填精确核对字段 {field_name}",
                )
            if not _strict_value_equal(doc[field_name], target_val):
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="artifact_field_mismatch",
                    stable_key=f"exact:{field_name}:{doc[field_name]!r}",
                    summary=f"产物 {rel} 字段 {field_name}={doc[field_name]!r} 与期望 {target_val!r} 不符",
                )
        for field_name, target_num in expected_nums.items():
            try:
                actual_num = _require_finite_number(doc.get(field_name), field_name)
            except ValueError:
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="artifact_invalid_number",
                    stable_key=f"bad_num:{field_name}",
                    summary=f"产物 {rel} 字段 {field_name} 非有限数值",
                )
            if abs(actual_num - target_num) > 1e-6:
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="artifact_numeric_mismatch",
                    stable_key=f"num:{field_name}:{round(actual_num, 6)}",
                    summary=f"产物 {rel} 字段 {field_name}={actual_num} 与期望 {target_num} 不符",
                )
        if match_keys:
            cand_payload = candidate.structured_payload
            if not isinstance(cand_payload, Mapping):
                return VerificationCheckResult(
                    check_name=check_name,
                    passed=False,
                    error_code="missing_payload",
                    stable_key="missing_payload",
                    summary=f"缺少候选 structured_payload，无法与产物 {rel} 核对字段一致性",
                )
            for key in match_keys:
                if key not in doc:
                    return VerificationCheckResult(
                        check_name=check_name,
                        passed=False,
                        error_code="artifact_match_key_missing",
                        stable_key=f"doc_match_missing:{key}",
                        summary=f"产物 {rel} 缺少指定核对键 {key}",
                    )
                if key not in cand_payload:
                    return VerificationCheckResult(
                        check_name=check_name,
                        passed=False,
                        error_code="candidate_match_key_missing",
                        stable_key=f"cand_match_missing:{key}",
                        summary=f"候选交付 structured_payload 缺少指定核对键 {key}",
                    )
                if not _strict_value_equal(doc[key], cand_payload[key]):
                    return VerificationCheckResult(
                        check_name=check_name,
                        passed=False,
                        error_code="artifact_candidate_drift",
                        stable_key=f"drift:{key}",
                        summary=f"产物 {rel} 字段 {key}={doc[key]!r} 与候选交付 {cand_payload[key]!r} 不一致",
                    )
        return VerificationCheckResult(check_name=check_name, passed=True, summary=f"JSON 产物 {rel} 内容与指纹核验一致")

    return _verify


class ExecutionVerificationGate:
    """确定性外部校验闸门：串联响应后置核验、后台任务完结检查、里程碑检查与外部校验器。"""

    def __init__(
        self,
        verifiers: Sequence[tuple[str, VerifierFn]],
        *,
        fatal_exception_types: tuple[type[BaseException], ...] = (FatalVerificationError,),
    ) -> None:
        if not verifiers:
            raise ValueError("至少需要注册 1 个确定性外部校验器")
        self._verifiers = tuple(verifiers)
        # 始终保留内置 FatalVerificationError，自定义致命异常仅做追加而不覆盖默认保护
        merged_fatal: list[type[BaseException]] = [FatalVerificationError]
        for exc_cls in fatal_exception_types:
            if not (isinstance(exc_cls, type) and issubclass(exc_cls, BaseException)):
                raise TypeError(f"fatal_exception_types 仅接受异常类型，收到: {exc_cls!r}")
            if exc_cls not in merged_fatal:
                merged_fatal.append(exc_cls)
        self._fatal_types = tuple(merged_fatal)

    def evaluate(
        self,
        candidate: CandidateCompletion,
        *,
        artifacts: Mapping[str, ArtifactEntry],
        ledger: ProgressLedger | None = None,
    ) -> VerificationReport:
        results: list[VerificationCheckResult] = []

        # 0. Gate 自身即拦截未过 after_model_request 后置检查的响应（严格校验 is True，防非布尔真值绕过）
        if candidate.after_model_checks_passed is not True:
            results.append(
                VerificationCheckResult(
                    check_name="after_model_checks_passed",
                    passed=False,
                    error_code="unchecked_model_response",
                    stable_key="unchecked_model_response",
                    summary="模型响应未通过后置安全/预算检查，禁止据此放行完成",
                )
            )
        else:
            results.append(
                VerificationCheckResult(
                    check_name="after_model_checks_passed",
                    passed=True,
                    summary="模型响应已通过后置检查",
                )
            )

        # 1. 仍在后台运行的任务不得被渲染或判作已完成（对齐 pydantic-ai #18985）
        if candidate.pending_background_tasks:
            results.append(
                VerificationCheckResult(
                    check_name="background_tasks_settled",
                    passed=False,
                    error_code="background_still_running",
                    stable_key="bg:" + ",".join(sorted(candidate.pending_background_tasks)),
                    summary=f"仍有后台任务未结算: {', '.join(candidate.pending_background_tasks)}",
                    observed={"pending": list(candidate.pending_background_tasks)},
                )
            )
        else:
            results.append(
                VerificationCheckResult(
                    check_name="background_tasks_settled",
                    passed=True,
                    summary="无未结算后台任务",
                )
            )

        # 2. 若挂载了外置进度账本，要求全部里程碑均已进入 verified
        if ledger is not None:
            pending_ms = ledger.unverified_milestones()
            if pending_ms:
                names = [f"{m.milestone_id}({m.status})" for m in pending_ms]
                results.append(
                    VerificationCheckResult(
                        check_name="progress_ledger_complete",
                        passed=False,
                        error_code="milestones_unverified",
                        stable_key="ms:" + ",".join(sorted(m.milestone_id for m in pending_ms)),
                        summary=f"进度账本仍有未验真里程碑: {', '.join(names)}",
                    )
                )
            else:
                results.append(
                    VerificationCheckResult(
                        check_name="progress_ledger_complete",
                        passed=True,
                        summary="全部里程碑已验真",
                    )
                )

        # 3. 逐项运行外部确定性校验器：致命异常直抛不吞，普通异常与非法返回均 fail-closed
        for name, fn in self._verifiers:
            try:
                res = fn(candidate, artifacts)
                if not isinstance(res, VerificationCheckResult) or type(res.passed) is not bool:
                    res = VerificationCheckResult(
                        check_name=name,
                        passed=False,
                        error_code="invalid_verifier_return",
                        stable_key=f"invalid_return:{name}",
                        summary=f"校验器 {name} 返回了非法的检查对象类型: {type(res).__name__}",
                    )
            except BaseException as exc:
                if isinstance(exc, self._fatal_types) or not isinstance(exc, Exception):
                    raise
                res = VerificationCheckResult(
                    check_name=name,
                    passed=False,
                    error_code="verifier_exception",
                    stable_key=f"exc:{type(exc).__name__}",
                    summary=f"校验器执行异常（{type(exc).__name__}）: {exc}",
                )
            results.append(res)

        all_passed = all(r.passed for r in results)
        art_digest = manifest_fingerprint(artifacts)
        fail_sigs = [r.failure_signature() for r in results if not r.passed]
        bundle_sig = "" if all_passed else _sha256_text("|".join(fail_sigs))[:16]
        return VerificationReport(
            all_passed=all_passed,
            results=tuple(results),
            artifact_digest=art_digest,
            failure_bundle_signature=bundle_sig,
        )


@dataclass(frozen=True)
class VerificationTurnDecision:
    """单轮校验闭环的权威决策：放行完成、带反馈继续修复，或有界降级收口。"""

    status: AuthoritativeOutcomeStatus
    round_index: int
    reason: str
    report: VerificationReport | None
    repair_prompt: str | None = None
    stalled: bool = False
    oscillating: bool = False


class VerificationLoopController:
    """锁定终态的有界校验修复控制器：防假完成、区分正常改测与真停滞/历史态回退震荡，支持跨重启状态导出。"""

    def __init__(
        self,
        gate: ExecutionVerificationGate,
        *,
        max_verify_rounds: int = 3,
        max_no_progress_rounds: int = 2,
    ) -> None:
        self._gate = gate
        self._max_verify_rounds = _require_positive_int(max_verify_rounds, "max_verify_rounds")
        self._max_no_progress_rounds = _require_positive_int(max_no_progress_rounds, "max_no_progress_rounds")
        self._rounds = 0
        self._no_progress_streak = 0
        self._last_state_key: tuple[str, str] | None = None
        self._seen_failed_states: set[tuple[str, str]] = set()
        self._terminal_decision: VerificationTurnDecision | None = None

    def export_state(self) -> dict[str, Any]:
        """导出校验进度供持久化检查点保存，防止进程重启后重置剩余修复次数与震荡历史。"""
        return {
            "rounds": self._rounds,
            "no_progress_streak": self._no_progress_streak,
            "last_state_key": list(self._last_state_key) if self._last_state_key is not None else None,
            "seen_failed_states": sorted([list(item) for item in self._seen_failed_states]),
            "terminal_status": self._terminal_decision.status if self._terminal_decision is not None else None,
            "terminal_reason": self._terminal_decision.reason if self._terminal_decision is not None else None,
        }

    def restore_state(self, state: Mapping[str, Any]) -> None:
        """从持久化检查点恢复校验计数与已见失败态（仅允许向全新未执行控制器恢复，严禁覆写已锁定终态）。"""
        if (
            self._rounds > 0
            or self._terminal_decision is not None
            or self._seen_failed_states
            or self._last_state_key is not None
        ):
            raise RuntimeError("禁止向已执行或已锁定终态的控制器覆写恢复状态，请构造新实例后再恢复")
        if not isinstance(state, Mapping):
            raise ValueError("控制器恢复状态必须为字典")

        rounds = _require_non_negative_int(state.get("rounds", 0), "rounds")
        streak = _require_non_negative_int(state.get("no_progress_streak", 0), "no_progress_streak")
        raw_last = state.get("last_state_key")
        if raw_last is not None:
            if not isinstance(raw_last, (list, tuple)) or len(raw_last) != 2:
                raise ValueError("last_state_key 必须为长度为 2 的字符串序列或 None")
            parsed_last: tuple[str, str] | None = (str(raw_last[0]), str(raw_last[1]))
        else:
            parsed_last = None

        raw_seen = state.get("seen_failed_states", [])
        if not isinstance(raw_seen, (list, tuple)):
            raise ValueError("seen_failed_states 必须为列表")
        parsed_seen: set[tuple[str, str]] = set()
        for item in raw_seen:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("seen_failed_states 元素必须为长度为 2 的字符串序列")
            parsed_seen.add((str(item[0]), str(item[1])))

        term_status = state.get("terminal_status")
        if term_status not in (None, "verified_done", "degraded_unverified"):
            raise ValueError(f"非法的终态恢复值: {term_status!r}")

        self._rounds = rounds
        self._no_progress_streak = streak
        self._last_state_key = parsed_last
        self._seen_failed_states = parsed_seen
        if term_status in ("verified_done", "degraded_unverified"):
            self._terminal_decision = VerificationTurnDecision(
                status=term_status,
                round_index=self._rounds,
                reason=str(state.get("terminal_reason") or "已从检查点恢复锁定终态"),
                report=None,
            )

    def evaluate_candidate(
        self,
        candidate: CandidateCompletion,
        *,
        artifacts: Mapping[str, ArtifactEntry],
        ledger: ProgressLedger | None = None,
        remaining_steps_budget: int = 1,
    ) -> VerificationTurnDecision:
        # 终态一旦锁定（verified_done 或 degraded_unverified），后续调用严禁翻盘
        if self._terminal_decision is not None:
            return self._terminal_decision

        # 未过响应后置检查（如被中断/超预算截断的历史响应）禁止直接消费（严格校验 is True，对齐 pydantic-ai #16472）
        if candidate.after_model_checks_passed is not True:
            return VerificationTurnDecision(
                status="blocked_unchecked_response",
                round_index=self._rounds,
                reason="模型响应在后置安全/预算检查前被中断，拒绝据此放行完成",
                report=None,
            )

        self._rounds += 1
        report = self._gate.evaluate(candidate, artifacts=artifacts, ledger=ledger)
        if report.all_passed:
            decision = VerificationTurnDecision(
                status="verified_done",
                round_index=self._rounds,
                reason="全部确定性外部校验项实测通过，允许发布权威终态",
                report=report,
            )
            self._terminal_decision = decision
            return decision

        # 用 (产物指纹, 稳定失败签名) 联合判进展：改完文件重跑同名测试属于有效推进，不误杀（对齐 pydantic-ai #15601）
        state_key = (report.artifact_digest, report.failure_bundle_signature)
        oscillating = False
        if self._last_state_key == state_key:
            self._no_progress_streak += 1
        elif state_key in self._seen_failed_states:
            # 产物与稳定错因共同回退到任意历史失败态（覆盖 A-B-A 与更长周期回退震荡）
            oscillating = True
            self._no_progress_streak += 1
        else:
            self._no_progress_streak = 0
        self._seen_failed_states.add(state_key)
        self._last_state_key = state_key

        stalled = self._no_progress_streak >= self._max_no_progress_rounds
        out_of_rounds = self._rounds >= self._max_verify_rounds
        out_of_budget = remaining_steps_budget <= 0

        if stalled or oscillating or out_of_rounds or out_of_budget:
            if oscillating:
                reason = "检测到产物与稳定错因回退到历史失败态（震荡），中止重试并降级交接"
            elif stalled:
                reason = f"连续 {self._no_progress_streak} 轮产物与稳定错因均无变化（真停滞），中止重试并降级交接"
            elif out_of_budget:
                reason = "剩余运行步数预算不足以继续修复，按权威降级终态收口（严禁伪造成功）"
            else:
                reason = f"已达最大校验修复轮数 {self._max_verify_rounds} 仍未通过，按权威降级终态收口"
            decision = VerificationTurnDecision(
                status="degraded_unverified",
                round_index=self._rounds,
                reason=reason,
                report=report,
                stalled=stalled,
                oscillating=oscillating,
            )
            self._terminal_decision = decision
            return decision

        return VerificationTurnDecision(
            status="continue_repair",
            round_index=self._rounds,
            reason="外部确定性校验未通过，将结构化差异回注模型继续修复",
            report=report,
            repair_prompt=report.build_repair_feedback(),
        )


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE refunds (order_id TEXT, amount REAL, status TEXT)")
    conn.execute("INSERT INTO refunds VALUES ('ORD-9042', 80.0, 'accepted')")

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        ledger = ProgressLedger(
            goal="处理工单 ORD-9042 分项退款并输出对账回执",
            invariants=("自动退款上限 <= 100 元", "实付 260 = 80 已受理 + 180 待审批"),
            milestones=(
                ("m1", "核实 80 元数据线单笔退款流水"),
                ("m2", "落盘并核验对账摘要 receipt.json"),
            ),
        )
        gate = ExecutionVerificationGate(
            [
                (
                    "db_refund_agg",
                    make_sqlite_state_verifier(
                        "db_refund_agg",
                        conn,
                        "SELECT COUNT(*), COALESCE(SUM(amount), 0.0) FROM refunds WHERE order_id = ? AND status = ?",
                        params=("ORD-9042", "accepted"),
                        expect_row=(1, 80.0),
                    ),
                ),
                (
                    "receipt_schema",
                    make_required_fields_verifier(
                        "receipt_schema",
                        ("order_id", "accepted_amount", "pending_approval_amount"),
                        exact_values={"order_id": "ORD-9042"},
                        numeric_invariants={"accepted_amount": 80.0, "pending_approval_amount": 180.0},
                    ),
                ),
                (
                    "receipt_file_json",
                    make_json_artifact_verifier(
                        "receipt_file_json",
                        ws,
                        "receipt.json",
                        exact_values={"order_id": "ORD-9042"},
                        numeric_invariants={"accepted_amount": 80.0, "pending_approval_amount": 180.0},
                        must_match_candidate_keys=("order_id", "accepted_amount", "pending_approval_amount"),
                    ),
                ),
            ]
        )
        ctrl = VerificationLoopController(gate, max_verify_rounds=3, max_no_progress_rounds=2)

        # 第 1 轮：模型口头宣称“已完成”，但产物未落盘、里程碑未验真 → 被拦截打回
        d1 = ctrl.evaluate_candidate(
            CandidateCompletion(
                claim_text="已全部退款 260 元完成",
                structured_payload={"order_id": "ORD-9042", "accepted_amount": 260.0, "pending_approval_amount": 0.0},
                after_model_checks_passed=True,
            ),
            artifacts=snapshot_artifact_manifest(ws, ("receipt.json",)),
            ledger=ledger,
            remaining_steps_budget=3,
        )
        assert d1.status == "continue_repair" and d1.repair_prompt is not None

        # 第 2 轮：落盘真实 JSON 回执、核实库表汇总后更新里程碑 → 外部校验全通过放行
        (ws / "receipt.json").write_text(
            json.dumps({"order_id": "ORD-9042", "accepted_amount": 80.0, "pending_approval_amount": 180.0}),
            encoding="utf-8",
        )
        ledger.update_milestone("m1", "verified", evidence_note="refunds COUNT=1 SUM=80.0")
        ledger.update_milestone("m2", "verified", evidence_note="receipt.json JSON 核验一致")
        arts = snapshot_artifact_manifest(ws, ("receipt.json",))
        ledger.sync_artifacts(arts)

        d2 = ctrl.evaluate_candidate(
            CandidateCompletion(
                claim_text="子单 2 退款 80 元已受理，子单 1 180 元待人工审批",
                structured_payload={"order_id": "ORD-9042", "accepted_amount": 80.0, "pending_approval_amount": 180.0},
                after_model_checks_passed=True,
            ),
            artifacts=arts,
            ledger=ledger,
            remaining_steps_budget=2,
        )
        assert d2.status == "verified_done"
        print(f"自检通过：第 1 轮拦截假完成({d1.status}) -> 第 2 轮实测通过({d2.status})")
    conn.close()
