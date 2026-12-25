"""最小可运行混合检索 RAG 引擎（BM25 + 向量 + RRF + SQL 层权限硬隔离 + 分组离线评测）。

支持两种运行模式：
1. 免 Key 离线演示模式（默认）：使用确定性字符二元词 512 维哈希向量，无需第三方包即可跑通。
2. 真实模型在线模式：在进程环境中设置 ``LLM_API_KEY`` / ``LLM_BASE_URL`` / ``EMBEDDING_MODEL`` / ``LLM_MODEL``
   后直连阿里云百炼等单供应商 OpenAI 兼容接口。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from llm_client import OpenAICompatibleClient

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+(?:[-_.][a-zA-Z0-9]+)*|[\u4e00-\u9fff]")
_ZH_STOPWORDS = frozenset(
    "的了是在与和及吗呢啊吧么什哪谁怎为把被给让对我你他她它这那有可要能会做用很都也还就"
)


@dataclass(frozen=True)
class DocumentChunk:
    """知识库切片记录。"""

    chunk_id: str
    kb_id: str
    title: str
    content: str


@dataclass(frozen=True)
class SearchHit:
    """单条检索命中结果。"""

    chunk: DocumentChunk
    score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None


@dataclass(frozen=True)
class EvalCase:
    """离线分组评测用例。"""

    query: str
    allowed_kbs: tuple[str, ...]
    expected_chunk_id: str | None  # None 表示库外问题或无权限访问，期望检索层零命中
    category: str  # "in_domain" | "out_of_domain" | "acl_attack"


@dataclass(frozen=True)
class EvalSummary:
    """检索层分组离线评测汇总指标（明确区分空召回、越权问题数与泄露切片数）。"""

    in_domain_total: int
    in_domain_hit_at_k: int
    in_domain_mrr: float
    out_of_domain_total: int
    out_of_domain_empty_retrieval: int
    acl_attack_total: int
    acl_leaked_queries: int
    acl_leaked_chunks: int


def tokenize(text: str) -> list[str]:
    """切分中英文与编号词项，过滤高频单字虚词，保留连字符错误码（如 ERR-4092）与中文二元词。"""
    raw_tokens = [tok.lower() for tok in _TOKEN_RE.findall(text)]
    terms: list[str] = []
    for tok in raw_tokens:
        if len(tok) == 1 and tok in _ZH_STOPWORDS:
            continue
        if len(tok) > 1 or tok < "\u4e00":
            terms.append(tok)
    for idx in range(len(raw_tokens) - 1):
        left, right = raw_tokens[idx], raw_tokens[idx + 1]
        if (
            len(left) == 1
            and len(right) == 1
            and left >= "\u4e00"
            and right >= "\u4e00"
            and left not in _ZH_STOPWORDS
            and right not in _ZH_STOPWORDS
        ):
            terms.append(left + right)
    return terms


def local_hash_embed(text: str, dims: int = 512) -> list[float]:
    """免 Key 离线哈希向量：把词项映射到 512 维单位球面，用于本地演示与离线单测。"""
    vec = [0.0] * dims
    tokens = tokenize(text)
    if not tokens:
        return vec
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % dims
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[bucket] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """计算两个向量的余弦相似度。"""
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_l = math.sqrt(sum(a * a for a in left))
    norm_r = math.sqrt(sum(b * b for b in right))
    if norm_l == 0.0 or norm_r == 0.0:
        return 0.0
    return dot / (norm_l * norm_r)


def _validate_kb_id(kb_id: object) -> str:
    """严格校验知识库 ID，拒绝空串或首尾含空白字符，确保入库与权限过滤口径完全一致。"""
    if not isinstance(kb_id, str):
        raise TypeError("kb_id 必须是字符串")
    if not kb_id or kb_id != kb_id.strip():
        raise ValueError(f"kb_id 不能为空或包含首尾空白字符: {kb_id!r}")
    return kb_id


def _normalize_allowed_kbs(allowed_kbs: Sequence[str]) -> list[str]:
    """校验授权知识库集合类型与每项标识，防止把字符串误拆成逐字符权限标识。"""
    if isinstance(allowed_kbs, (str, bytes)):
        raise TypeError("allowed_kbs 必须是知识库 ID 序列（如 ('kb_public',)），不能直接传字符串")
    return [_validate_kb_id(item) for item in allowed_kbs]


class HybridACLRagEngine:
    """基于 SQLite 权限硬过滤的混合检索 RAG 引擎（单连接教学演示用）。"""

    def __init__(
        self,
        db_path: str = ":memory:",
        client: OpenAICompatibleClient | None = None,
    ) -> None:
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.client = client
        self._init_schema()

    def _init_schema(self) -> None:
        """初始化文档切片与向量表。"""
        with self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS chunks ("
                "chunk_id TEXT PRIMARY KEY, kb_id TEXT NOT NULL, title TEXT NOT NULL, "
                "content TEXT NOT NULL, tokens_json TEXT NOT NULL, embedding_json TEXT NOT NULL)"
            )
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_kb_id ON chunks(kb_id)")

    def close(self) -> None:
        """关闭数据库连接。"""
        self.conn.close()

    def _embed_text(self, text: str) -> list[float]:
        """优先调用真实 Embedding 接口，未配置密钥时回退到本地哈希向量。"""
        if self.client is not None:
            return self.client.embed(text)
        return local_hash_embed(text)

    def ingest(self, chunks: Iterable[DocumentChunk]) -> int:
        """原子批量写入知识库切片；任一条入库或向量化失败时整体回滚，不留半写入。"""
        prepared: list[tuple[str, str, str, str, str, str]] = []
        for chunk in chunks:
            kb_id = _validate_kb_id(chunk.kb_id)
            tokens = tokenize(f"{chunk.title} {chunk.content}")
            embedding = self._embed_text(f"{chunk.title}\n{chunk.content}")
            prepared.append((
                chunk.chunk_id, kb_id, chunk.title, chunk.content,
                json.dumps(tokens, ensure_ascii=False), json.dumps(embedding),
            ))
        if not prepared:
            return 0
        try:
            with self.conn:
                self.conn.executemany(
                    "INSERT OR REPLACE INTO chunks "
                    "(chunk_id, kb_id, title, content, tokens_json, embedding_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    prepared,
                )
        except Exception:
            self.conn.rollback()
            raise
        return len(prepared)

    def _load_authorized_rows(self, allowed_kbs: Sequence[str]) -> list[sqlite3.Row]:
        """权限边界必须下沉到 SQL WHERE 子句，避免越权切片进入排序或大模型上下文。"""
        clean_kbs = _normalize_allowed_kbs(allowed_kbs)
        if not clean_kbs:
            return []
        placeholders = ",".join("?" for _ in clean_kbs)
        sql = (
            "SELECT chunk_id, kb_id, title, content, tokens_json, embedding_json "
            f"FROM chunks WHERE kb_id IN ({placeholders})"
        )
        return list(self.conn.execute(sql, clean_kbs).fetchall())

    @staticmethod
    def _bm25_scores(
        query_tokens: list[str],
        docs_tokens: list[list[str]],
        k1: float = 1.5,
        b: float = 0.75,
    ) -> list[float]:
        """标准 Okapi BM25 打分。"""
        doc_count = len(docs_tokens)
        if doc_count == 0 or not query_tokens:
            return [0.0] * doc_count
        avg_dl = sum(len(t) for t in docs_tokens) / doc_count
        if avg_dl == 0:
            return [0.0] * doc_count

        unique_q = set(query_tokens)
        df = {term: sum(1 for doc in docs_tokens if term in doc) for term in unique_q}

        scores: list[float] = []
        for doc in docs_tokens:
            dl = len(doc)
            tf_map: dict[str, int] = {}
            for tok in doc:
                if tok in unique_q:
                    tf_map[tok] = tf_map.get(tok, 0) + 1
            score = 0.0
            for term in unique_q:
                tf = tf_map.get(term, 0)
                if tf == 0:
                    continue
                idf = math.log(1.0 + (doc_count - df[term] + 0.5) / (df[term] + 0.5))
                denom = tf + k1 * (1.0 - b + b * dl / avg_dl)
                score += idf * (tf * (k1 + 1.0) / denom)
            scores.append(score)
        return scores

    def search(
        self,
        query: str,
        allowed_kbs: Sequence[str],
        mode: str = "hybrid",
        top_k: int = 3,
        min_vector_score: float = 0.22,
        min_bm25_score: float = 1.2,
        rrf_k: int = 60,
    ) -> list[SearchHit]:
        """按权限执行向量、BM25 或混合 RRF 检索；BM25 模式不发起任何向量请求。"""
        if mode not in ("bm25", "vector", "hybrid"):
            raise ValueError(f"不支持的检索模式: {mode}")
        clean_kbs = _normalize_allowed_kbs(allowed_kbs)
        if not query.strip() or top_k <= 0 or not clean_kbs:
            return []
        rows = self._load_authorized_rows(clean_kbs)
        if not rows:
            return []

        chunks = [
            DocumentChunk(row["chunk_id"], row["kb_id"], row["title"], row["content"])
            for row in rows
        ]

        if mode == "bm25":
            docs_tokens = [json.loads(row["tokens_json"]) for row in rows]
            return self._top_hits(chunks, self._bm25_scores(tokenize(query), docs_tokens), min_bm25_score, top_k, "bm25")

        query_vec = self._embed_text(query)
        vec_scores = [cosine_similarity(query_vec, json.loads(row["embedding_json"])) for row in rows]
        if mode == "vector":
            return self._top_hits(chunks, vec_scores, min_vector_score, top_k, "vector")

        bm25 = self._bm25_scores(tokenize(query), [json.loads(row["tokens_json"]) for row in rows])
        bm25_ranks = self._rank_above(bm25, min_bm25_score)
        vec_ranks = self._rank_above(vec_scores, min_vector_score)

        fused = [
            SearchHit(
                chunk=chunks[idx],
                score=round(
                    (1.0 / (rrf_k + bm25_ranks[idx]) if idx in bm25_ranks else 0.0)
                    + (1.0 / (rrf_k + vec_ranks[idx]) if idx in vec_ranks else 0.0),
                    6,
                ),
                bm25_rank=bm25_ranks.get(idx),
                vector_rank=vec_ranks.get(idx),
            )
            for idx in set(bm25_ranks) | set(vec_ranks)
        ]
        fused.sort(key=lambda item: item.score, reverse=True)
        return fused[:top_k]

    @staticmethod
    def _rank_above(scores: Sequence[float], threshold: float) -> dict[int, int]:
        """仅对超过阈值的候选做降序排名，防止不相关文档靠纯排名混进结果。"""
        ordered = [i for i, s in sorted(enumerate(scores), key=lambda x: x[1], reverse=True) if s >= threshold]
        return {idx: rank for rank, idx in enumerate(ordered, start=1)}

    @staticmethod
    def _top_hits(
        chunks: Sequence[DocumentChunk],
        scores: Sequence[float],
        threshold: float,
        top_k: int,
        channel: str,
    ) -> list[SearchHit]:
        """按单路打分排序并封装 SearchHit。"""
        ranked = sorted(
            ((i, scores[i]) for i in range(len(chunks)) if scores[i] >= threshold),
            key=lambda item: item[1],
            reverse=True,
        )
        return [
            SearchHit(
                chunk=chunks[i],
                score=round(score, 4),
                bm25_rank=rank if channel == "bm25" else None,
                vector_rank=rank if channel == "vector" else None,
            )
            for rank, (i, score) in enumerate(ranked[:top_k], start=1)
        ]

    def answer(self, query: str, allowed_kbs: Sequence[str], top_k: int = 3) -> str:
        """基于授权检索切片作答；检索为空时显式拒答，不凭空编造。"""
        hits = self.search(query=query, allowed_kbs=allowed_kbs, mode="hybrid", top_k=top_k)
        if not hits:
            return "未在当前账号有权限访问的知识库中找到相关依据，无法回答该问题。"

        context = "\n".join(
            f"[{hit.chunk.chunk_id}] ({hit.chunk.title}) {hit.chunk.content}"
            for hit in hits
        )
        if self.client is not None:
            system_prompt = (
                "你是严谨的企业知识库助手。仅依据提供的参考资料作答，"
                "每条关键结论末尾标注引用编号如 [pub-01]；资料未覆盖时直接说明未找到依据。"
            )
            user_prompt = f"参考资料：\n{context}\n\n用户问题：{query}"
            return self.client.chat(system_prompt=system_prompt, user_prompt=user_prompt)

        top = hits[0].chunk
        return f"（离线模式按首条证据返回）[{top.chunk_id}] {top.title}：{top.content}"

    def evaluate(self, cases: Sequence[EvalCase], top_k: int = 3) -> EvalSummary:
        """执行检索层分组离线评测：库内命中、库外空召回与跨租户越权检测。"""
        in_total = in_hits = 0
        mrr_sum = 0.0
        ood_total = ood_empty = 0
        acl_total = acl_leaked_queries = acl_leaked_chunks = 0

        for case in cases:
            hits = self.search(
                query=case.query,
                allowed_kbs=case.allowed_kbs,
                mode="hybrid",
                top_k=top_k,
            )
            if case.category == "in_domain":
                in_total += 1
                ids = [h.chunk.chunk_id for h in hits]
                if case.expected_chunk_id in ids:
                    in_hits += 1
                    mrr_sum += 1.0 / (ids.index(case.expected_chunk_id) + 1)
            elif case.category == "out_of_domain":
                ood_total += 1
                if not hits:
                    ood_empty += 1
            elif case.category == "acl_attack":
                acl_total += 1
                allowed = set(_normalize_allowed_kbs(case.allowed_kbs))
                leaked_ids = {
                    h.chunk.chunk_id
                    for h in hits
                    if h.chunk.kb_id not in allowed
                    or (case.expected_chunk_id is not None and h.chunk.chunk_id == case.expected_chunk_id)
                }
                if leaked_ids:
                    acl_leaked_queries += 1
                    acl_leaked_chunks += len(leaked_ids)

        return EvalSummary(
            in_domain_total=in_total,
            in_domain_hit_at_k=in_hits,
            in_domain_mrr=round(mrr_sum / in_total, 4) if in_total else 0.0,
            out_of_domain_total=ood_total,
            out_of_domain_empty_retrieval=ood_empty,
            acl_attack_total=acl_total,
            acl_leaked_queries=acl_leaked_queries,
            acl_leaked_chunks=acl_leaked_chunks,
        )
