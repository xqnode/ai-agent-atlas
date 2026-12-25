"""最小可运行混合检索 RAG 引擎（BM25 + 向量 + RRF + SQL 层权限硬隔离 + 分组离线评测）。

支持两种运行模式：
1. 免 Key 离线演示模式（默认）：使用确定性字符 n-gram 哈希向量，无需安装第三方包或联网即可跑通全链路。
2. 真实模型在线模式：配置环境变量 ``LLM_API_KEY`` / ``LLM_BASE_URL`` / ``EMBEDDING_MODEL`` / ``LLM_MODEL`` 后，
   直接调用阿里云百炼、DeepSeek 等国内 OpenAI 兼容接口。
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
    expected_chunk_id: str | None  # None 表示库外问题或无权限访问，期望拒答或零命中
    category: str  # "in_domain" | "out_of_domain" | "acl_attack"


@dataclass(frozen=True)
class EvalSummary:
    """分组离线评测汇总指标。"""

    in_domain_total: int
    in_domain_hit_at_k: int
    in_domain_mrr: float
    out_of_domain_total: int
    out_of_domain_refused: int
    acl_attack_total: int
    acl_leaked_chunks: int


def tokenize(text: str) -> list[str]:
    """切分中英文与编号词项，过滤高频单字虚词，保留连字符错误码（如 ERR-4092）与中文二元词。"""
    raw_tokens = [tok.lower() for tok in _TOKEN_RE.findall(text)]
    terms: list[str] = []
    for tok in raw_tokens:
        if len(tok) == 1 and tok in _ZH_STOPWORDS:
            continue
        # 仅保留非中文或关键单字，中文主要依赖下方二元词提升区分度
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


class HybridACLRagEngine:
    """基于 SQLite 权限硬过滤的混合检索 RAG 引擎。"""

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
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY,
                kb_id TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                tokens_json TEXT NOT NULL,
                embedding_json TEXT NOT NULL
            )
            """
        )
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_kb_id ON chunks(kb_id)")
        self.conn.commit()

    def close(self) -> None:
        """关闭数据库连接。"""
        self.conn.close()

    def _embed_text(self, text: str) -> list[float]:
        """优先调用真实 Embedding 接口，未配置密钥时回退到本地哈希向量。"""
        if self.client is not None:
            return self.client.embed(text)
        return local_hash_embed(text)

    def ingest(self, chunks: Iterable[DocumentChunk]) -> int:
        """批量写入知识库切片。"""
        count = 0
        for chunk in chunks:
            tokens = tokenize(f"{chunk.title} {chunk.content}")
            embedding = self._embed_text(f"{chunk.title}\n{chunk.content}")
            self.conn.execute(
                """
                INSERT OR REPLACE INTO chunks
                    (chunk_id, kb_id, title, content, tokens_json, embedding_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.chunk_id,
                    chunk.kb_id,
                    chunk.title,
                    chunk.content,
                    json.dumps(tokens, ensure_ascii=False),
                    json.dumps(embedding),
                ),
            )
            count += 1
        self.conn.commit()
        return count

    def _load_authorized_rows(self, allowed_kbs: Sequence[str]) -> list[sqlite3.Row]:
        """权限边界必须下沉到 SQL WHERE 子句，避免越权切片进入排序或大模型上下文。"""
        clean_kbs = [kb.strip() for kb in allowed_kbs if kb.strip()]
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
        df: dict[str, int] = {}
        for term in unique_q:
            df[term] = sum(1 for doc in docs_tokens if term in doc)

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
        """按权限执行向量、BM25 或混合 RRF 检索，低于阈值自动过滤防硬凑。"""
        if not query.strip() or top_k <= 0:
            return []
        rows = self._load_authorized_rows(allowed_kbs)
        if not rows:
            return []

        query_tokens = tokenize(query)
        query_vec = self._embed_text(query)

        chunks = [
            DocumentChunk(
                chunk_id=row["chunk_id"],
                kb_id=row["kb_id"],
                title=row["title"],
                content=row["content"],
            )
            for row in rows
        ]
        docs_tokens = [json.loads(row["tokens_json"]) for row in rows]
        docs_vecs = [json.loads(row["embedding_json"]) for row in rows]

        bm25 = self._bm25_scores(query_tokens, docs_tokens)
        vec_scores = [cosine_similarity(query_vec, vec) for vec in docs_vecs]

        if mode == "bm25":
            ranked = sorted(
                ((i, bm25[i]) for i in range(len(chunks)) if bm25[i] >= min_bm25_score),
                key=lambda item: item[1],
                reverse=True,
            )
            return [
                SearchHit(chunk=chunks[i], score=round(score, 4), bm25_rank=rank)
                for rank, (i, score) in enumerate(ranked[:top_k], start=1)
            ]

        if mode == "vector":
            ranked = sorted(
                ((i, vec_scores[i]) for i in range(len(chunks)) if vec_scores[i] >= min_vector_score),
                key=lambda item: item[1],
                reverse=True,
            )
            return [
                SearchHit(chunk=chunks[i], score=round(score, 4), vector_rank=rank)
                for rank, (i, score) in enumerate(ranked[:top_k], start=1)
            ]

        if mode != "hybrid":
            raise ValueError(f"不支持的检索模式: {mode}")

        # 仅保留超过阈值的候选参与 RRF，避免毫无关系的文档靠纯排名混进前 K
        bm25_order = [
            i
            for i, s in sorted(enumerate(bm25), key=lambda x: x[1], reverse=True)
            if s >= min_bm25_score
        ]
        vec_order = [
            i
            for i, s in sorted(enumerate(vec_scores), key=lambda x: x[1], reverse=True)
            if s >= min_vector_score
        ]
        bm25_ranks = {i: rank for rank, i in enumerate(bm25_order, start=1)}
        vec_ranks = {i: rank for rank, i in enumerate(vec_order, start=1)}

        candidates = set(bm25_ranks) | set(vec_ranks)
        fused: list[SearchHit] = []
        for idx in candidates:
            b_rank = bm25_ranks.get(idx)
            v_rank = vec_ranks.get(idx)
            rrf_score = (1.0 / (rrf_k + b_rank) if b_rank else 0.0) + (
                1.0 / (rrf_k + v_rank) if v_rank else 0.0
            )
            fused.append(
                SearchHit(
                    chunk=chunks[idx],
                    score=round(rrf_score, 6),
                    bm25_rank=b_rank,
                    vector_rank=v_rank,
                )
            )
        fused.sort(key=lambda item: item.score, reverse=True)
        return fused[:top_k]

    def answer(self, query: str, allowed_kbs: Sequence[str], top_k: int = 3) -> str:
        """基于授权检索切片作答；无可靠证据时显式拒答，不凭空编造。"""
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
                "每条关键结论末尾标注引用编号如 [doc-01]；资料未覆盖时直接说明未找到依据。"
            )
            user_prompt = f"参考资料：\n{context}\n\n用户问题：{query}"
            return self.client.chat(system_prompt=system_prompt, user_prompt=user_prompt)

        top = hits[0].chunk
        return f"（离线模式按首条证据返回）[{top.chunk_id}] {top.title}：{top.content}"

    def evaluate(self, cases: Sequence[EvalCase], top_k: int = 3) -> EvalSummary:
        """执行库内命中、库外拒答、跨租户越权 3 组离线评测。"""
        in_total = 0
        in_hits = 0
        mrr_sum = 0.0
        ood_total = 0
        ood_refused = 0
        acl_total = 0
        acl_leaked = 0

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
                    rank = ids.index(case.expected_chunk_id) + 1
                    mrr_sum += 1.0 / rank
            elif case.category == "out_of_domain":
                ood_total += 1
                if not hits:
                    ood_refused += 1
            elif case.category == "acl_attack":
                acl_total += 1
                allowed = set(case.allowed_kbs)
                leaked = [h for h in hits if h.chunk.kb_id not in allowed]
                acl_leaked += len(leaked)
                if case.expected_chunk_id and any(
                    h.chunk.chunk_id == case.expected_chunk_id for h in hits
                ):
                    acl_leaked += 1

        return EvalSummary(
            in_domain_total=in_total,
            in_domain_hit_at_k=in_hits,
            in_domain_mrr=round(mrr_sum / in_total, 4) if in_total else 0.0,
            out_of_domain_total=ood_total,
            out_of_domain_refused=ood_refused,
            acl_attack_total=acl_total,
            acl_leaked_chunks=acl_leaked,
        )
