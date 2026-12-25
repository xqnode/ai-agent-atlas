"""混合检索 RRF 阈值融合 + 范围感知重排归一化与超限降级护栏（零第三方依赖）。

解决四类真实 RAG 生产事故：
1. 无阈值纯排名 RRF 把库外无关切片强行排进 Top-K（对齐 starters/01-rag-hybrid-acl 与 ragflow #22865）；
2. 异步索引更新期间同一 chunk_id 在授权范围内携带不同正文版本（即使一侧低于阈值）被静默放行旧版；
3. 重排候选数超过上游接口上限直接报 HTTP 400（对齐 infiniflow/ragflow PR #14084，64 条硬上限）；
4. 线性混合融合混入无界原始 logits 破坏检索排序（对齐 infiniflow/ragflow PR #15429，范围感知归一化）。

说明：
- 本护栏的超时降级依赖调用方在重排客户端回调中配置请求超时（超时时抛出 TimeoutError），
  护栏本身同步调用回调并在捕获异常、长度失配或非有限数值时回退完整 RRF 列表。
- 单批原始分数恰好落在 [0, 1] 并不能证明供应商已校准；仅当调用方显式声明
  ``reranker_scores_calibrated=True`` 且本批原始分均处于 [0, 1] 时才允许应用绝对重排下限过滤。

直接运行内置自检：
    python snippets/rag_rrf_rerank_guard.py
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class ScoredChunk:
    """单路检索（BM25 或向量）输出的候选切片。"""

    chunk_id: str
    kb_id: str
    content: str
    score: float


@dataclass(frozen=True)
class FusedCandidate:
    """RRF 融合与可选重排后的统一候选结果（保留 raw_rrf_score 供重排阶段无损承接精度）。"""

    chunk_id: str
    kb_id: str
    content: str
    rrf_score: float
    final_score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None
    rerank_score: float | None = None
    rerank_applied: bool = False
    fallback_reason: str | None = None
    raw_rrf_score: float | None = None


def _require_finite_float(value: object, label: str) -> float:
    """拒绝 bool、非数值以及 NaN/Inf，避免脏分值污染排序与归一化。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} 必须为实数，当前值: {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} 必须为有限数值，当前值: {value!r}")
    return out


def _normalize_allowed_kbs(allowed_kbs: Sequence[str]) -> set[str]:
    """显式校验服务端可信授权知识库集合，拒绝裸字符串与含首尾空白的脏标识。"""
    if isinstance(allowed_kbs, (str, bytes)):
        raise TypeError("allowed_kbs 必须是知识库 ID 序列，不能直接传字符串")
    clean: set[str] = set()
    for item in allowed_kbs:
        if not isinstance(item, str) or not item or item != item.strip():
            raise ValueError(f"allowed_kbs 包含非法知识库标识: {item!r}")
        clean.add(item)
    return clean


def _filter_authorized_and_validate(
    hits: Sequence[ScoredChunk],
    allowed: set[str],
    identity_registry: dict[str, tuple[str, str]],
) -> list[ScoredChunk]:
    """先过滤未授权切片并校验全量授权候选的同 ID 版本一致性，再进入相关性阈值判断。"""
    authorized: list[ScoredChunk] = []
    for hit in hits:
        score = _require_finite_float(hit.score, f"score({hit.chunk_id})")
        if hit.kb_id not in allowed:
            continue
        prev = identity_registry.get(hit.chunk_id)
        if prev is not None and prev != (hit.kb_id, hit.content):
            raise ValueError(
                f"同一 chunk_id={hit.chunk_id!r} 在授权范围内存在冲突的 kb_id 或正文版本，拒绝静默混拼"
            )
        identity_registry[hit.chunk_id] = (hit.kb_id, hit.content)
        authorized.append(ScoredChunk(hit.chunk_id, hit.kb_id, hit.content, score))
    return authorized


def _rank_above_threshold(
    authorized_hits: Sequence[ScoredChunk],
    threshold: float,
) -> tuple[dict[str, int], dict[str, ScoredChunk]]:
    """在已验证版本一致的授权候选上按绝对阈值过滤，重复项取最高分后生成确定性排名。"""
    best_by_id: dict[str, ScoredChunk] = {}
    for hit in authorized_hits:
        if hit.score < threshold:
            continue
        prev = best_by_id.get(hit.chunk_id)
        if prev is None or hit.score > prev.score:
            best_by_id[hit.chunk_id] = hit
    ordered = sorted(best_by_id.values(), key=lambda c: (-c.score, c.chunk_id))
    ranks = {chunk.chunk_id: rank for rank, chunk in enumerate(ordered, start=1)}
    return ranks, best_by_id


def fuse_rrf_with_thresholds(
    bm25_hits: Sequence[ScoredChunk],
    vector_hits: Sequence[ScoredChunk],
    *,
    allowed_kbs: Sequence[str],
    min_bm25_score: float = 1.2,
    min_vector_score: float = 0.22,
    rrf_k: int = 60,
    top_k: int = 10,
) -> list[FusedCandidate]:
    """顺序：显式权限过滤 -> 全量授权候选版本一致性校验 -> 单路阈值过滤 -> 全精度 RRF 排序。"""
    if isinstance(rrf_k, bool) or not isinstance(rrf_k, int) or rrf_k <= 0:
        raise ValueError("rrf_k 必须为正整数")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 0:
        raise ValueError("top_k 必须为非负整数")
    min_b = _require_finite_float(min_bm25_score, "min_bm25_score")
    min_v = _require_finite_float(min_vector_score, "min_vector_score")
    allowed = _normalize_allowed_kbs(allowed_kbs)
    if top_k == 0 or not allowed:
        return []

    # 1. 阈值过滤前先跨两路检查所有授权候选的同 ID 正文/归属一致性，防低分新版被提前踢出
    registry: dict[str, tuple[str, str]] = {}
    auth_bm25 = _filter_authorized_and_validate(bm25_hits, allowed, registry)
    auth_vec = _filter_authorized_and_validate(vector_hits, allowed, registry)

    # 2. 各自按绝对门槛过滤后再排 rank
    bm25_ranks, bm25_map = _rank_above_threshold(auth_bm25, min_b)
    vec_ranks, vec_map = _rank_above_threshold(auth_vec, min_v)

    # 3. 保留未舍入全精度浮点排序并写入 raw_rrf_score，防下游重排阶段精度回退
    raw_fused: list[tuple[float, str, ScoredChunk, int | None, int | None]] = []
    for cid in sorted(set(bm25_ranks) | set(vec_ranks)):
        ref = bm25_map.get(cid) or vec_map.get(cid)
        assert ref is not None
        r_b = bm25_ranks.get(cid)
        r_v = vec_ranks.get(cid)
        raw_score = (1.0 / (rrf_k + r_b) if r_b is not None else 0.0) + (
            1.0 / (rrf_k + r_v) if r_v is not None else 0.0
        )
        raw_fused.append((raw_score, cid, ref, r_b, r_v))

    raw_fused.sort(key=lambda item: (-item[0], item[1]))
    results: list[FusedCandidate] = []
    for raw_score, _cid, ref, r_b, r_v in raw_fused[:top_k]:
        rounded = round(raw_score, 6)
        results.append(
            FusedCandidate(
                chunk_id=ref.chunk_id,
                kb_id=ref.kb_id,
                content=ref.content,
                rrf_score=rounded,
                final_score=rounded,
                bm25_rank=r_b,
                vector_rank=r_v,
                raw_rrf_score=raw_score,
            )
        )
    return results


def _safe_sigmoid(x: float) -> float:
    """防指数溢出的 Logistic 映射，用于全等无界 logits 平批时保留正负语义。"""
    if x >= 0.0:
        z = math.exp(-min(x, 60.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(x, -60.0))
    return z / (1.0 + z)


def normalize_rerank_scores(raw_scores: Sequence[float]) -> list[float]:
    """范围感知归一化（对齐 infiniflow/ragflow PR #15429），防极端大浮点数相减上溢 NaN。"""
    if not raw_scores:
        return []
    vals = [_require_finite_float(s, f"raw_scores[{i}]") for i, s in enumerate(raw_scores)]
    min_s, max_s = min(vals), max(vals)
    if 0.0 <= min_s and max_s <= 1.0:
        return vals
    if max_s == min_s:
        return [round(_safe_sigmoid(v), 6) for v in vals]

    span = max_s - min_s
    if not math.isfinite(span):
        half_min, half_max = min_s / 2.0, max_s / 2.0
        half_span = half_max - half_min
        out = [round(((v / 2.0) - half_min) / half_span, 6) for v in vals]
    else:
        out = [round((v - min_s) / span, 6) for v in vals]

    for idx, val in enumerate(out):
        if not math.isfinite(val) or not (0.0 <= val <= 1.0):
            raise ValueError(f"归一化输出越界或非法: out[{idx}]={val!r}")
    return out


def _exact_rrf(cand: FusedCandidate) -> float:
    return cand.raw_rrf_score if cand.raw_rrf_score is not None else cand.rrf_score


def rerank_with_fallback(
    query: str,
    candidates: Sequence[FusedCandidate],
    reranker: Callable[[str, list[str]], Sequence[float]],
    *,
    top_k: int = 5,
    provider_max_docs: int = 64,
    rerank_weight: float = 0.7,
    reranker_scores_calibrated: bool = False,
    min_calibrated_rerank_score: float | None = None,
) -> list[FusedCandidate]:
    """受控重排护栏：硬封顶送审数量、全精度 RRF 承接、显式校准声明与异常完整降级。"""
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 0:
        raise ValueError("top_k 必须为非负整数")
    if isinstance(provider_max_docs, bool) or not isinstance(provider_max_docs, int) or provider_max_docs <= 0:
        raise ValueError("provider_max_docs 必须为正整数")
    w_rerank = _require_finite_float(rerank_weight, "rerank_weight")
    if not (0.0 <= w_rerank <= 1.0):
        raise ValueError("rerank_weight 必须在 [0.0, 1.0] 范围内")
    if not isinstance(reranker_scores_calibrated, bool):
        raise TypeError("reranker_scores_calibrated 必须为 bool")

    min_rr: float | None = None
    if min_calibrated_rerank_score is not None:
        if not reranker_scores_calibrated:
            raise ValueError("仅当显式声明 reranker_scores_calibrated=True 时才允许启用绝对重排下限过滤")
        min_rr = _require_finite_float(min_calibrated_rerank_score, "min_calibrated_rerank_score")
        if not (0.0 <= min_rr <= 1.0):
            raise ValueError("min_calibrated_rerank_score 必须在 [0.0, 1.0] 范围内")
    if top_k == 0 or not candidates:
        return []

    window = list(candidates[:provider_max_docs])
    texts = [c.content for c in window]

    def _fallback(reason: str) -> list[FusedCandidate]:
        return [
            FusedCandidate(
                chunk_id=c.chunk_id,
                kb_id=c.kb_id,
                content=c.content,
                rrf_score=c.rrf_score,
                final_score=c.rrf_score,
                bm25_rank=c.bm25_rank,
                vector_rank=c.vector_rank,
                rerank_score=None,
                rerank_applied=False,
                fallback_reason=reason,
                raw_rrf_score=c.raw_rrf_score,
            )
            for c in candidates[:top_k]
        ]

    try:
        raw_scores = [_require_finite_float(s, f"raw_scores[{i}]") for i, s in enumerate(reranker(query, texts))]
        if len(raw_scores) != len(window):
            return _fallback(f"reranker_length_mismatch:{len(raw_scores)}!={len(window)}")
        if reranker_scores_calibrated and not all(0.0 <= s <= 1.0 for s in raw_scores):
            return _fallback("calibrated_reranker_out_of_unit_range")
        norm_rerank = normalize_rerank_scores(raw_scores)
    except Exception as exc:
        return _fallback(f"{type(exc).__name__}:{exc}")

    # 使用未舍入 raw_rrf_score 计算融合基线，并以 (-final_exact, -exact_rrf, orig_idx) 稳定保序
    max_rrf = max((_exact_rrf(c) for c in window), default=0.0)
    blended_raw: list[tuple[float, float, int, FusedCandidate]] = []
    for orig_idx, (cand, rr_score) in enumerate(zip(window, norm_rerank)):
        if min_rr is not None and rr_score < min_rr:
            continue
        exact_r = _exact_rrf(cand)
        base_norm = (exact_r / max_rrf) if max_rrf > 0.0 else 0.0
        final_exact = (1.0 - w_rerank) * base_norm + w_rerank * rr_score
        blended_raw.append(
            (
                final_exact,
                exact_r,
                orig_idx,
                FusedCandidate(
                    chunk_id=cand.chunk_id,
                    kb_id=cand.kb_id,
                    content=cand.content,
                    rrf_score=cand.rrf_score,
                    final_score=round(final_exact, 6),
                    bm25_rank=cand.bm25_rank,
                    vector_rank=cand.vector_rank,
                    rerank_score=round(rr_score, 6),
                    rerank_applied=True,
                    fallback_reason=None,
                    raw_rrf_score=exact_r,
                ),
            )
        )

    blended_raw.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [item[3] for item in blended_raw[:top_k]]


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    bm25_sample = [
        ScoredChunk("pub-01", "kb_public", "错误码 ERR-4092 处理指南", 3.4),
        ScoredChunk("pub-noise", "kb_public", "无关行政公告", 0.3),
        ScoredChunk("fin-01", "kb_finance", "大客户 62 折底价", 4.1),
    ]
    vec_sample = [
        ScoredChunk("pub-02", "kb_public", "报销发票税号校验规则", 0.78),
        ScoredChunk("pub-01", "kb_public", "错误码 ERR-4092 处理指南", 0.65),
        ScoredChunk("pub-noise", "kb_public", "无关行政公告", 0.11),
    ]
    fused_hits = fuse_rrf_with_thresholds(
        bm25_sample, vec_sample, allowed_kbs=("kb_public",), top_k=5
    )
    assert [h.chunk_id for h in fused_hits] == ["pub-01", "pub-02"]

    # 自检 2：阈值前即拦截同 ID 正文版本冲突（即便向量新版分数低于 0.22 门槛）
    try:
        fuse_rrf_with_thresholds(
            [ScoredChunk("x", "kb_public", "旧版限流 2000", 3.0)],
            [ScoredChunk("x", "kb_public", "新版限流 5000", 0.21)],
            allowed_kbs=("kb_public",),
        )
        raise AssertionError("低分新版与高分旧版同 ID 冲突应抛 ValueError")
    except ValueError:
        pass

    # 自检 3：极端浮点无 NaN；降级保留完整 70 条 RRF 列表
    assert normalize_rerank_scores([-1e308, 1e308]) == [0.0, 1.0]
    many_cands = [
        FusedCandidate(f"c-{i:03d}", "kb_public", f"doc {i}", round(1.0 / (61 + i), 6), round(1.0 / (61 + i), 6), raw_rrf_score=1.0 / (61 + i))
        for i in range(80)
    ]
    degraded_large = rerank_with_fallback(
        "q",
        many_cands,
        lambda _q, _d: (_ for _ in ()).throw(TimeoutError("rerank rpc timeout")),
        top_k=70,
        provider_max_docs=64,
    )
    assert len(degraded_large) == 70 and all(not h.rerank_applied for h in degraded_large)

    print(
        f"自检通过：阈值前版本冲突拦截=OK | RRF={len(fused_hits)} 条 | "
        f"极端浮点无 NaN | 超时降级保留完整 RRF({len(degraded_large)} 条)"
    )
