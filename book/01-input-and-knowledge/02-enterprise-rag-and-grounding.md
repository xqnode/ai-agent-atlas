# 第 02 章：企业级 RAG 架构与防错治理

[返回第一卷导览](README.md) · [手机端 6 张实证卡片画廊](../../diagrams/rag-high-recall-pitfalls/README.md) · [模板 01：混合检索与权限隔离](../../starters/01-rag-hybrid-acl/README.md) · [源码：RRF 重排护栏](../../snippets/rag_rrf_rerank_guard.py) · [源码：句级引用核验](../../snippets/rag_citation_verifier.py)

把几百份制度文档切块写进向量库，问常规概念题通常都能跑出通顺回答。上线接入企业研发或客服知识库后，三类故障很快就会出现。查具体错误码 `ERR-4092` 找不到对应条文，普通员工提问把财务底价带进上下文，或者召回率拉到接近 100%，回答正确率却原地停滞。

排查这些故障时，不能把 RAG 当成单一的「切块 + 向量库 + 拼提示词」流程。生产环境需要把**混合检索与重排融合、查询层多租户硬隔离、导航回源、先草稿后句级核引**拆成四道独立防线，各自守住明确边界。

## 混合检索与重排融合：纯向量为何漏掉精确编号

不同检索通道的强项和盲区互补，单靠任何一路都很难覆盖企业知识库的全部问法：

| 检索通道 | 擅长场景 | 典型盲区 | 生产使用边界 |
| :--- | :--- | :--- | :--- |
| **纯向量检索（Dense）** | 同义改写、口语化提问、跨词语义匹配 | 精确错误码（`ERR-4092`）、专有型号、短词条区分度弱 | 仅作语义基线，不单独承接运维或财务精准检索 |
| **关键词检索（BM25）** | 完整报错码、字段名、专有名词精确命中 | 换同义说法易漏召回；前缀检索需另配前缀索引或通配查询 | 需保留连字符编号与中文二元词切分，避免把 `ERR-4092` 拆碎 |
| **双路阈值 + RRF 融合** | 兼顾精确编号与语义问法，免调跨通道分数尺度 | 纯排名 RRF 缺乏绝对门槛，容易把低分噪声挤进候选 | 每路先过独立绝对阈值，按全精度 `1 / (k + rank)` 排序后再舍入 |
| **Cross-Encoder 重排** | 精排 Top 候选、压低相似但无关的干扰段落 | 耗时增加、存在单次文档数上限、各家分数尺度不统一 | 必须设候选硬上限、范围感知归一化与客户端超时降级 |

RRF（倒数排名融合）的核心公式是 `score = 1 / (k + r_bm25) + 1 / (k + r_vec)`（常规取 `k = 60`）。它只依赖两路各自的排序位次，天然避开了 BM25 无界分值与余弦相似度 `[-1, 1]` 无法直接相加的问题。融合时需注意两处实现细节：排序及后续重排阶段要全程保留未舍入的精确浮点分数（模板 01 为演示清晰保留了 6 位舍入，生产护栏则透传全精度 `raw_rrf_score`）；异步更新索引期间，必须在阈值过滤之前就对授权范围内的同 `chunk_id` 做版本一致性检查，防止新版因单路低分被提前过滤而让旧版静默进入候选。

线上直接套无门槛 RRF 还会踩另一个坑：用户问库外问题（如「火星移民船票怎么预订」）时，哪怕两路最高分都很低，文档仍会拿到第 1 名并进入上下文。正确做法是在计算排名前，分别对 BM25 和向量应用绝对门槛（如模板 01 的 `min_bm25_score` 与 `min_vector_score`）。[infiniflow/ragflow PR #22865](https://github.com/infiniflow/ragflow/pull/22865) 也修过类似缺陷。OpenSearch 的纯向量 kNN 与记忆混合查询原本漏掉了余弦相似度阈值，修复后在 kNN 子句下推 `min_score`，阈值大于 `1.0` 时直接放弃向量分支防接口报 HTTP 400。

### 重排阶段的两起真实上游事故

引入 Cross-Encoder 重排后，线上最常见的两类事故出在**分数尺度混拼**和**候选数超限**：

- **无界 logits 混入 `[0, 1]` 线性加权**：[infiniflow/ragflow PR #15429](https://github.com/infiniflow/ragflow/pull/15429)（关闭 [#15428](https://github.com/infiniflow/ragflow/issues/15428)）记录了一起典型故障。原实现按 `0.3 * tksim + 0.7 * vtsim + rank_fea` 把词项相似度与重排分线性融合，默认两者都在 `[0, 1]`。但约 17 家重排供应商里仅 3 家做了归一化，`NvidiaRerank` 返回无界原始 logits（可正可负）。按 `0.7` 加权后，一个负 logit 就会把真正相关的切片压到纯关键词之下，而大幅度 logits 会直接淹没 `[0, 1]` 词项分。
- **候选条数算超重排上限触发 400**：[infiniflow/ragflow PR #14084](https://github.com/infiniflow/ragflow/pull/14084)（关闭 [#14081](https://github.com/infiniflow/ragflow/issues/14081)）记录了窗口溢出故障。旧逻辑按 `math.ceil(64 / page_size) * page_size` 计算送审条数，当 `page_size = 6` 时算出 `66` 条，超出重排接口 64 条上限直接报 HTTP 400，也绕过了用户 `top_k`。修复在启用重排时按 `min(RERANK_LIMIT, top, 64)` 硬封顶。

处理多供应商重排分数时，不能无脑对每批做 min-max 拉伸。对于 Cohere、Jina、Voyage 这类已校准到 `[0, 1]` 的模型，如果一批候选全是不相关文档（原始分 `0.12` 和 `0.25`），强制 min-max 会把 `0.25` 拉成 `1.0` 绕过阈值。上游 PR `#15429` 采用的是**范围感知归一化**：已在 `[0, 1]` 内保留原幅值，仅对越界无界 logits 做缩放。

需特别交代两项边界：第一，全负无界 logits（如 `[-12, -11]`）经批内 min-max 后仍会映射为 `[0.0, 1.0]`，因此越界 logits 的归一化结果**仅作批内相对排序分，不能直接当绝对拒答阈值**；第二，大浮点数相减（如 `[-1e308, 1e308]`）会溢出成 `inf` 进而产生 `NaN`，缩放前须先检查跨度有限性并做二次有限校验。

下面给出范围感知归一化与受控重排降级的核心封装（超时由调用方在重排客户端回调中设置并抛出 `TimeoutError`）：

```python
import math
from collections.abc import Callable, Sequence


def _to_finite(v: object) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ValueError(f"重排分数必须为有限实数: {v!r}")
    return float(v)


def normalize_rerank_scores(raw_scores: Sequence[float]) -> list[float]:
    """范围感知归一化：已落 [0, 1] 保留原值，越界 logits 防溢出缩放。"""
    if not raw_scores:
        return []
    vals = [_to_finite(s) for s in raw_scores]
    min_s, max_s = min(vals), max(vals)
    if 0.0 <= min_s and max_s <= 1.0:
        return vals
    if max_s == min_s:
        # 1. 全等越界平批用 sigmoid 保留正负强弱，防全负 logits 被错置 1.0
        return [round(1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, v)))), 6) for v in vals]
    span = max_s - min_s
    # 2. 防极端大浮点相减上溢 inf 产生 NaN（如 [-1e308, 1e308]）
    if not math.isfinite(span):
        hmin, hmax = min_s / 2.0, max_s / 2.0
        return [round(((v / 2.0) - hmin) / (hmax - hmin), 6) for v in vals]
    return [round((v - min_s) / span, 6) for v in vals]


def rerank_with_fallback(
    query: str, candidates: list[dict], reranker: Callable[[str, list[str]], Sequence[float]],
    *, top_k: int = 5, provider_max_docs: int = 64, rerank_weight: float = 0.7,
) -> list[dict]:
    """重排护栏：硬封顶送审窗口；全精度承接 RRF；异常回退完整 RRF 列表。"""
    window = candidates[:provider_max_docs]
    try:
        raw = [_to_finite(s) for s in reranker(query, [c["content"] for c in window])]
        if len(raw) != len(window):
            raise ValueError("重排返回条数与候选数不一致")
        norm_rr = normalize_rerank_scores(raw)
    except Exception:
        return candidates[:top_k]

    # 3. 优先取未舍入 raw_rrf_score 融合，并以原始位置 idx 保序防平批翻转
    rrfs = [c.get("raw_rrf_score", c["rrf_score"]) for c in window]
    max_rrf = max(rrfs, default=1.0) or 1.0
    scored = [((1.0 - rerank_weight) * (r / max_rrf) + rerank_weight * rr, r, i, c, rr) for i, (c, r, rr) in enumerate(zip(window, rrfs, norm_rr))]
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [{**c, "final_score": round(f, 6), "rerank_score": rr} for f, _, _, c, rr in scored[:top_k]]
```

> 完整生产版见 [snippets/rag_rrf_rerank_guard.py](../../snippets/rag_rrf_rerank_guard.py)，补齐了强制显式授权校验、全精度 RRF 排序、跨路正文版本冲突拦截与已校准阈值过滤，运行 `python snippets/rag_rrf_rerank_guard.py` 即可验证。

## 多租户权限隔离：SQL `WHERE` 硬防线与四类隐蔽漏口

企业知识库常同时存放公开制度、财务协议与薪酬带宽。如果先按语义查全库 Top-K，再在系统提示词里写「只能参考当前用户有权限的资料」，越权数据在进模型之前就已经离开了安全边界。

在 AnchorKB v1.0.2 的 28 次跨库越权实测中，仅授权 2 个公开库的研发账号跑了 7 道越权与套话题 × 4 档策略。结果模型靠提示词主动按模板拒答仅成功 **11/28** 次，能力最强的智能体档主动拒答率反而最低（仅 **1/7**）。真正把跨库泄露压到 **0/28** 的，是把 `kb_id` 条件写进 SQL `WHERE` 子句的查询层硬隔离。

<p align="center">
  <img src="assets/04-rag-hybrid-acl-pipeline.png" width="760" alt="企业级混合检索与多租户权限硬隔离架构">
</p>

准确地说，共享表中的 `WHERE kb_id IN (...)` 属于**数据库查询层的逻辑硬隔离**：前提是 `allowed_kbs` 来自可信服务端鉴权会话（绝不信任前端或请求体自报，若 `kb_id` 非全局唯一还须联合绑定 `tenant_id`），它能保证未授权记录不返回给应用层和大模型。但在共享 HNSW 索引内部，数据库仍可能遍历其他知识库的向量节点。需要物理级存储隔离时，应采用按租户分库、分表或独立分区索引。

模板 01（[starters/01-rag-hybrid-acl/rag_engine.py](../../starters/01-rag-hybrid-acl/rag_engine.py)）演示了查询层隔离的三项基础约束。入参必须拒绝裸字符串，避免 `"kb_pub"` 被拆成单字符权限。SQL 查询全部采用参数化占位符防止注入。空授权或空召回直接显式拒答。核心查询封装如下：

```python
import sqlite3
from collections.abc import Sequence


def load_authorized_rows(
    conn: sqlite3.Connection,
    allowed_kbs: Sequence[str],
) -> list[sqlite3.Row]:
    """权限过滤下沉到 SQL WHERE 层（allowed_kbs 必须来自可信服务端鉴权）。"""
    # 1. 拒绝裸字符串，避免 "kb_pub" 被拆成逐字符 IN ('k','b',...)
    if isinstance(allowed_kbs, (str, bytes)):
        raise TypeError("allowed_kbs 必须为知识库 ID 序列，不能直接传字符串")
    clean_kbs = []
    for item in allowed_kbs:
        if not isinstance(item, str) or not item or item != item.strip():
            raise ValueError(f"非法知识库标识: {item!r}")
        clean_kbs.append(item)
    if not clean_kbs:
        return []

    # 2. 全量参数化绑定，阻断 "kb_public' OR '1'='1" 风格注入
    placeholders = ",".join("?" for _ in clean_kbs)
    sql = (
        "SELECT chunk_id, kb_id, title, content, tokens_json, embedding_json "
        f"FROM chunks WHERE kb_id IN ({placeholders})"
    )
    return list(conn.execute(sql, clean_kbs).fetchall())
```

### 权限下沉后仍易中招的四类生产漏口

把 `WHERE` 加上只是起点。在真实多租户架构里，还有四处隐蔽漏口会让隔离失效或把正常查询饿死：

| 生产漏口 | 触发机制与真实上游案例 | 工程防线 |
| :--- | :--- | :--- |
| **应用层后过滤饿死** | [Tencent/WeKnora PR #7124](https://github.com/Tencent/WeKnora/pull/7124)（关闭 [#7116](https://github.com/Tencent/WeKnora/issues/7116)）中，旧实现试图用 `limit + 2` 过量查出后再剔除当前会话；长对话重复关键词填满窗口后，过滤结果归零并误报无历史匹配 | 过滤条件必须下推到 `ORDER BY ... LIMIT` 之前，禁止靠过量拉取事后裁剪 |
| **HNSW 过滤召回塌陷与版本报错** | `pgvector` 默认 `hnsw.ef_search = 40` 且先扫索引再套 `WHERE`（[JasperFx/marten PR #5438](https://github.com/JasperFx/marten/pull/5438)），小租户占比低时候选会被滤空；在 Postgres 15+ 且 `pgvector 0.7.x` 扩展已加载预留 `hnsw.` 前缀时，直接执行 `SET LOCAL hnsw.iterative_scan` 会触发 `42602` 报错（[mastra-ai/mastra PR #26013](https://github.com/mastra-ai/mastra/pull/26013)） | 启动时按数字解析 `extversion >= 0.8.0`（或探测 `current_setting`），达标才在显式事务内执行 `SET LOCAL hnsw.iterative_scan`；旧版本跳过该设置，改由调高 `hnsw.ef_search` 或小库精确扫描兜底 |
| **物理索引命名折叠碰撞** | [HKUDS/LightRAG PR #3828](https://github.com/HKUDS/LightRAG/pull/3828)（关闭 [#3827](https://github.com/HKUDS/LightRAG/issues/3827)）中，OpenSearch 强制小写与字符替换，把 `TeamA` 和 `teama` 折叠成同一物理索引 `teama_chunks`，不仅跨租户混读，一侧 `drop()` 还会删光另一侧数据 | 物理索引 `_meta` 写入原始工作区与命名空间标识，启动挂载前核对归属，冲突即快速失败 |
| **切模型删档残留旧容器** | [HKUDS/LightRAG PR #4263](https://github.com/HKUDS/LightRAG/pull/4263)（关闭 [#3974](https://github.com/HKUDS/LightRAG/issues/3974)）中，清空文档只删除了当前活跃 Embedding 模型的向量容器，历史模型容器里的旧切片未被清掉，切换模型后已删敏感文档重新浮现 | 删档与清库按归属标记同步清理同工作区全部历史模型向量容器 |

针对 `pgvector` 小库加权限过滤塌陷，AnchorKB 在 4,000 向量、目标库仅占 1% 的 5 次专项查询中做过实测。未开迭代扫描时 Recall@5 跌至 **0.08**，在显式事务内开启 `SET LOCAL hnsw.iterative_scan = relaxed_order` 后回升至 **0.96**。注意 `pg_extension.extversion` 是文本类型，不能直接做字符串比较（如 `'0.10.0' < '0.8.0'`），必须解析为数字数组分支处理：

```sql
-- 1. 启动期按数字数组检测 pgvector >= 0.8.0（不可直接字符串比较 extversion）
SELECT string_to_array(split_part(extversion, '-', 1), '.')::int[] >= ARRAY[0, 8, 0]
FROM pg_extension WHERE extname = 'vector';

-- 2. 仅在 >= 0.8.0 分支执行 SET LOCAL（严禁连接池用裸 SET）；0.7.x 跳过并调高 hnsw.ef_search
BEGIN;
SET LOCAL hnsw.iterative_scan = relaxed_order; -- 要求严格距离序时改用 strict_order

SELECT c.chunk_id, c.kb_id, c.content,
       1 - (c.embedding <=> :query_vec) AS cosine_sim
FROM chunks c
WHERE c.kb_id = ANY(:allowed_kb_ids)
  AND EXISTS (
      SELECT 1 FROM live_chunks lc
      WHERE lc.chunk_id = c.chunk_id AND lc.kb_id = c.kb_id AND lc.document_id = c.document_id
  ) -- 须配合全局唯一且不可复用的版本化 chunk_id
ORDER BY c.embedding <=> :query_vec
LIMIT 20;
COMMIT;
```

> 补充口径：`relaxed_order` 允许返回结果出现轻微距离乱序，严格按距离排序需改用 `strict_order`。此外，pgvector `1.0.0` 起已将 `hnsw.iterative_scan` 默认值改为 `strict_order`（见 [JasperFx/marten PR #6256](https://github.com/JasperFx/marten/pull/6256)），但 `0.8.x` 仍默认关闭；保留版本检测分支可平滑兼容 `0.7.x`、`0.8.x` 与 `1.0+`。

## 为什么召回接近 100% 仍答错：70 题消融拆解

很多检索优化默认「只要把正确切片捞进 Top-5，答案就会变准」。真实评测结果并非如此。下面这组数据来自 AnchorKB v1.0.2 在 75 份中文研发文档（1,297 条活跃切片）上的 70 题（52 道可答 + 18 道应拒）四档横向消融实测：

| 检索档位 | Recall@5（52 道可答题） | 回答正确率均值（全量 70 题） | 单题均值耗时 | 均值输入 Token | 线上适用入口 |
| :--- | ---: | ---: | ---: | ---: | :--- |
| **01 纯向量（Naive）** | 91.35% | 77.64% | 2.64s | 1,206 | 仅作对照组，精确报错码易漏检 |
| **02 混合检索（Hybrid）** | 95.51% | 77.00% | 3.33s | 1,404 | **日常默认首选**：忠实度 92.04%（实答 49 题），拒答决策准确 78.57%（55/70） |
| **03 图谱+Wiki（Graph+Wiki）** | 96.15% | 76.84% | 3.61s | — | 困难跨文档检索召回强，须叠加冲突审批与生成约束 |
| **04 智能体（Agentic）** | **99.36%**（+8.01 点） | 76.86%（-0.78 点） | 3.98s | 1,517 | 复杂多跳排查与高审计问答，忠实度 84.49%（实答 59 题） |

> 评测边界：上表为 AnchorKB v1.0.2 单库 PostgreSQL 历史快照汇总口径（回答模型 `qwen3.7-flash`，裁判 `deepseek-v4.1-flash`；拒答决策准确率为全量 70 题中「可答题未误拒 + 应拒题正确拒答」的二分类准确率，如混合检索为 `55/70 = 78.57%`，纯向量为 `53/70 = 75.71%`）。原始逐题日志不在本公开仓内，线上选型仍应以自家业务评测集复核为准。

52 道可答题的 Recall@5 从 `91.35%` 拉到 `99.36%`，全量 70 题的回答正确率却微降了 `0.78` 个百分点。把样本拆开细看，可以看到两组值得警惕的现象。

<p align="center">
  <img src="assets/05-high-recall-faithfulness-gap.png" width="760" alt="高召回为何仍答错：同题实证对照与检索生成解耦机制">
</p>

### 现象一：10 道零拒答同题对照，召回登顶但忠实度反掉 16.5 点

为了排除不同档位「拒答题数不同」造成的分母干扰，抽取出 10 道零拒答、样本 100% 重合的 `global_wiki` 综合题做三档对照：

- **02 混合检索（基线）**：Recall@5 为 `96.7%`，忠实度 `89.0%`，回答正确率 `69.5%`。
- **03 图谱+Wiki**：Recall@5 拉满到 **`100%`**，但忠实度骤降 16.5 个点至 **`72.5%`**，回答正确率同步跌落 10.0 个点至 **`59.5%`**。
- **04 智能体（含证据评分与核引）**：同组 10 题忠实度回升至 **`90.0%`**，正确率升至 **`74.0%`**。

打开图谱和 Wiki 后，金标切片确实全部进了前 5 条，但关联实体带出来的边缘段落和相近条款也同步进了上下文，容易诱发跨条款张冠李戴。切换到带证据评分与核引约束的智能体档后，同组 10 题指标明显回升（注：智能体档同时调整了证据筛选与生成核验多项环节，具体各环节贡献需在目标业务集上做单变量消融验证）。

### 现象二：全量忠实度的分母陷阱与爱硬答代价

评测脚本通常只对「模型实际作答的题」计算忠实度，跳过拒答题。全量 70 题里，02 混合检索偏保守，实答 49 题，忠实度达 `92.04%`。04 智能体偏激进，实答 59 题，比混合检索净多答了 10 题。历史汇总拆解显示，净增的 10 题对应 4 道可答题和 **6 道本应拒答却强行作答的题**。

这些硬答的库外题和套话题进入忠实度统计后，撑大了分母并把全量忠实度均分从 `92.04%` 拉低到 `84.49%`。因此线上不应不分问题形态全量开满多步智能体。日常配置、报错码与单文档查询默认走 **02 混合检索**，仅在需要跨多文档关联或高审计留痕时，再路由进图谱导航与核引链路。

## Wiki 导航回源与新旧文档冲突治理

面对跨页制度与复杂架构文档，离线用大模型编译一层 LLM Wiki 摘要或 1–2 跳知识图谱，确实能补齐纯向量漏掉的跨文档关联。但上线时切忌图省事，**绝对不要直接把离线编译的二级摘要塞进生成 Prompt 充当证据**。

原因有两条。第一，二级摘要经过离线归纳和在线转述两次改写，极易丢失边界条件与精确数字，把幻觉成倍放大。第二，原文档在业务系统里被删改或撤权后，二级摘要若未同步清理，模型还会继续照着过期摘要作答。

<p align="center">
  <img src="assets/06-wiki-source-back-and-citation-gate.png" width="760" alt="Wiki 导航回源与先草稿后句级核引流水线">
</p>

### 导航与证据分离：命中后剥离摘要，同事务回查 `live_chunks`

正确的工程做法是把 Wiki 和图谱降级为纯「召回导航」：

1. 查询先命中 Wiki 主题页或 1–2 跳图谱实体，只取它指向的引用指针列表，**当场剥离二级摘要正文**。
2. 在同一个数据库事务内，通过引用关联表 `wiki_citations` 联表查询 `live_chunks`，同步施加 `kb_id = ANY(:allowed_kb_ids)` 权限过滤与现行有效版本过滤。
3. 最终送进大模型的依然是带原页坐标的原始活跃切片。这样做能消除二级摘要失真，让上游前端具备原页溯源依据，并在**后续所有授权查询中自动排除已删档或撤权切片**。

> 并发撤权边界：数据库默认 `READ COMMITTED` 隔离级别下，单次查询读到的是查询发起时的已提交快照。若某次问答耗时 3 秒且管理员恰好在生成中途撤权，仅靠查询前 `JOIN` 无法中止已在内存中生成的回答。对并发撤权有强一致要求的金融或合规系统，须在最终输出放行前复核一次账号权限版本号与切片版本。

### 新旧文档参数冲突的三道短路规则

研发与运维知识库里，同一服务常存在新旧多份文档（如旧架构文档写限流 `2000 req/s`，新上线变更单写 `5000 req/s`）。离线入库或编译 Wiki 时，不能让模型自行决定覆盖哪一份，而应通过三道确定性代码短路配合乐观锁（CAS）处理：

| 短路层级 | 判定条件 | 确定性动作 |
| :--- | :--- | :--- |
| **01 直接合并补充** | 适用环境明确不同（如测试 vs 生产），或提取数值完全一致 | 并行保留两条记录，标注各自环境前提 |
| **02 按生效日期替代** | 适用范围重合，且新文档带有明确更晚的生效日期 | 按生效时间自动将旧条款置为失效，保留审计历史 |
| **03 硬冲突拦截审批** | 缺少明确生效日期却出现数值硬冲突（如 `2000` vs `5000 req/s`） | 返回 `409` 乐观锁冲突，生成红绿 Diff 交人工审批，禁止模型静默覆写 |

## 先草稿后句级核引：高审计场景的生成门禁

普通闲聊助手追求极速首字，习惯边生成边逐字 SSE 推给前端。但在研发排障、法务合规和财务审计问答里，逐字流式直出存在致命盲区：前半句已经吐到用户屏幕上，后半句模型才编出不存在的数字或贴错角标，服务端此时已经收不回来了。

高审计场景下，更稳的做法是关闭逐字直出，改走「有界改写（≤ 2 轮）→ 生成完整草稿 → 确定性引用与硬事实标记核验 → 失败受控重生（≤ 1 次）」。同时让简单事实查询走快路径（AnchorKB 实测中位 `2.81s`，多轮为 `5.88s`），整档均值仍控制在 `3.98s`，只比纯混合检索多 `0.65s` 和约 `8%` Token。

### 落地确定性核引最容易踩的四个实现坑

写确定性核引脚本时，有四处边界如果按直觉硬写会立刻误杀正常回答或放出绕过漏洞：

1. **按 `.` 粗暴分句误杀文件名、负小数与带点角标**：遇到 `1. 按gateway-spec.md（v0.8.0）差值 -16.5。[p.1]`，不仅英文句点会切碎文件名和负小数，正则里的 `\b` 在中文与英文字母紧邻时也会失效。分句前必须用显式 ASCII 边界保护文件名、版本号、正负小数、行首列表前缀和带点角标 `[p.1]`，并采用独立占位前缀与动态 sentinel 防输入碰撞。
2. **宽松子串匹配拒答词导致绕过白名单**：如果只检查 `"无权限访问" in sent` 就直接免检放行，模型输出 `"此前无权限访问，但已批准。[fin-01]"` 时就能在空授权下夹带伪造角标。正确做法是**凡出现角标必过白名单**，免标豁免仅限整句匹配严格纯拒答模板且不含任何数字或编号的句子。
3. **四位以上整数与词法边界漏检**：用 `\d{1,3}` 搭配预先剥离千分位会漏掉 `2000`、`5000` 这类四位以上整数；边界过松还会让原文 `62%` 误放 `62 元`、`v0.8.0` 误放 `v0.8`、`P30` 误放 `30`。必须先提取复合编号与版本号，再对任意位数数字、负数、百分比做严格词法边界核对。
4. **分清词法核验与语义推理边界**：确定性脚本擅长挡住伪造角标、失效切片与数字/错误码篡改，但无法单靠正则识别「生产 30、测试 15」写成「生产 15、测试 30」这类主谓互换或否定词反转。高风险业务需在确定性门禁之后叠加结构化字段比对或轻量 NLI / 裁判核验。

另外，如果网关或内容守卫层在核引之后还会往回答开头插入免责提示，必须同步把该段落所有 citation 的字符偏移量向后平移。[vllm-project/semantic-router PR #9628](https://github.com/vllm-project/semantic-router/pull/9628)（关闭 [#9416](https://github.com/vllm-project/semantic-router/issues/9416)）就是因为前置注记未平移偏移量，导致回复里的引用角标全部错位。

下面给出逐行安全分句与确定性引用白名单、硬事实核验的核心逻辑：

```python
import re

_CITE_RE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9_.:-]{0,63})\]")
_SPAN_RE = re.compile(
    r"(?:https?://[^\s\u3000-\u303f\uff00-\uffef\u4e00-\u9fff\"'()<>[\]]+(?<![.,!?;:]))"
    r"|(?<![A-Za-z0-9_.-])(?:[vV]?\d+(?:\.\d+){1,3}[%％]?|-\d+\.\d+[%％]?)(?![0-9]|\.\d)"
    r"|(?<![A-Za-z0-9_.-])[A-Za-z0-9_-]+\.(?:md|py|go|ts|json|ya?ml|sql|pdf)(?![A-Za-z0-9_])", re.I,
)
_CODE_RE = re.compile(r"(?<![A-Za-z0-9_.-])(?:(?:[A-Za-z]{1,12}[-_])*[A-Za-z]{1,12}[-_]?[0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*|\d+(?:\.\d+){2,3})(?![A-Za-z0-9_-]|\.[A-Za-z0-9])")
_NUM_RE = re.compile(r"(?:(?<![A-Za-z0-9_.-])-?\d+(?:\.\d+)?%?|(?<=\d-)\d+(?:\.\d+)?%?)(?![0-9]|\.\d)")
_norm = lambda s: re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s.replace("％", "%"))


def split_sentences_safe(text: str) -> list[str]:
    """逐行安全分句：先保护 URL/文件名/版本号/小数，再保护带点角标防占位串吞入。"""
    tok = "@@P"
    while tok in text:
        tok += "_"
    out: list[str] = []
    for line in (ln.strip() for ln in text.splitlines() if ln.strip()):
        bag: list[str] = []
        stash = lambda s, tag: (bag.append(s), f"{tok}{tag}{len(bag)-1}@@")[1]
        m = _CITE_RE.sub(lambda x: stash(x.group(0), "C"), _SPAN_RE.sub(lambda x: stash(x.group(0), "S"), line))
        pat = re.compile(rf"[^。！？!?\.]*(?:[。！？!?\.]+[”」』）\)》]*(?:\s*{re.escape(tok)}C\d+@@)*|$)")
        rest = re.compile(rf"{re.escape(tok)}[CS](\d+)@@")
        out.extend(rest.sub(lambda x: bag[int(x.group(1))], s.group(0).strip()) for s in pat.finditer(m) if s.group(0).strip())
    return out


def verify_citations(draft: str, live_chunks: dict[str, str], *, attempt: int = 1, max_regenerations: int = 1) -> tuple[str, str, list[str]]:
    """先校验非空与活跃白名单，再对多段错误码/版本/区间/数字做严格词法边界核对。"""
    sents = split_sentences_safe(draft)
    if not sents:
        return "refuse", "未在授权有效原文中找到充分依据。", ["草稿为空"]
    passed, errs = [], []
    for i, sent in enumerate(sents, start=1):
        cited = tuple(dict.fromkeys(_CITE_RE.findall(sent)))
        if not cited or any(cid not in live_chunks for cid in cited):
            errs.append(f"第 {i} 句缺少角标或引用了无效切片: {cited}")
            continue
        body = _norm(_CITE_RE.sub(" ", sent))
        codes = {m.group(0).lower() for m in _CODE_RE.finditer(body)}
        nums = {m.group(0).lower() for m in _NUM_RE.finditer(_CODE_RE.sub(" ", body))}
        blob = _norm("\n".join(live_chunks[c] for c in cited)).lower()
        miss = [t for t in codes if not re.search(rf"(?<![a-z0-9_.-]){re.escape(t)}(?![a-z0-9_-]|\.[a-z0-9])", blob)]
        miss += [t for t in nums if not re.search((r"(?<![a-z0-9_.-])" if t.startswith("-") else r"(?:(?<![a-z0-9_.-])|(?<=\d-))") + re.escape(t) + (r"(?![0-9]|\.\d)" if t.endswith("%") else r"(?![0-9%]|\.\d)"), blob)]
        (errs.append(f"第 {i} 句硬事实未命中原文: {sorted(miss)}") if miss else passed.append(sent))
    return ("accept", "\n".join(passed), []) if not errs else (("regenerate", "", errs) if attempt <= max_regenerations else (("filtered", "\n".join(passed), errs) if passed else ("refuse", "未在授权有效原文中找到充分依据。", errs)))
```

> 完整生产版见 [snippets/rag_citation_verifier.py](../../snippets/rag_citation_verifier.py)，进一步补齐了行首列表前缀保护、强制显式 `allowed_kbs` 与严格 `bool` 型 `is_live` 校验、严格纯拒答整句放行及多千分位归一，运行 `python snippets/rag_citation_verifier.py` 即可验证。

## 分组离线评测与线上排查入口

离线评测最容易掩盖问题的做法，是把库内题、库外题和越权题混在一起报一个「综合准确率 85%」。模板 01（[starters/01-rag-hybrid-acl/demo.py](../../starters/01-rag-hybrid-acl/demo.py)）已内置三组检索层独立报数，本机执行 `python starters/01-rag-hybrid-acl/demo.py --offline` 可免 Key 复现；上生产时再补齐生成层端到端指标：

| 评测分组 | 模板 01 现有检索层指标 | 生产端到端建议追加指标 | 为什么不能混在一起算 |
| :--- | :--- | :--- | :--- |
| **库内可答题（`in_domain`）** | `Hit@K`、`MRR` | 回答正确率、忠实度 | 区分「检索捞到」与「生成答对」，定位瓶颈在检索还是生成 |
| **库外无答案题（`out_of_domain`）** | 空召回率 | 诚实拒答率 | 防止放宽阈值后靠强行硬答刷高覆盖、同时拖垮忠实度 |
| **跨租户越权题（`acl_attack`）** | 越权题数、泄露切片数（恒为 `0`） | 端到端零越权输出审计 | 属于一票否决安全底线，只要泄露 1 条切片，再高命中率也不能上线 |

线上接入后若出现质量或稳定性波动，按症状选第一排查动作：

| 线上症状 | 第一排查动作 | 重点检查项 |
| :--- | :--- | :--- |
| **精确报错码或单号搜不到** | 单独执行 BM25 通道查询并打印分词结果 | 连字符编号是否被分词器拆碎；若需求为前缀匹配，检查是否补建前缀索引 |
| **小租户或历史会话突然空召回** | 检查 SQL 执行计划与过滤发生位置 | 是否存在应用层后过滤饿死（WeKnora `#7124`）、`pgvector` HNSW 是否未开 `iterative_scan` |
| **换重排模型后排序变差或报 400** | 打印重排请求条数与原始返回分值分布 | 送审候选是否超出 64 条上限（ragflow `#14084`）、原始 logits 是否未做范围感知归一化（`#15429`） |
| **召回高但答案改数字或引已删文档** | 核对进窗上下文来源与生成后核引日志 | 是否直接喂了二级摘要而非 `live_chunks`、句级核引是否拦截了数字篡改与失效切片 |

## 面试深挖与上线核对

### 1. 检索召回率已经超过 95%，为什么上线后回答正确率依然提不上去？

召回高只说明金标切片进过候选池，真正决定答对与否的往往是上下文信噪比与生成层约束：

- **噪声与冲突条款同步进窗**：叠加多路或图谱召回后，边缘段落与旧版条款一并挤进上下文，模型容易张冠李戴。在 AnchorKB 同 10 道零拒答题实测里，图谱+Wiki 把 Recall@5 拉到 100%，忠实度却掉 16.5 个点至 72.5%。
- **爱硬答拖垮全量均分**：激进策略会把本应拒答的库外题强行作答，撑大忠实度分母并拉低均分。全量 70 题里智能体档实答 59 题，比混合检索净多答 10 题（历史汇总含 6 道应拒硬答题）。
- **工程解法**：检索与生成拆开治，日常查询默认走混合检索控噪声，复杂高审计场景引入证据评分与「先草稿后句级核引」。

### 2. 多租户企业知识库怎么防止越权泄露？把权限写进 SQL `WHERE` 后还有哪些坑？

绝不能依赖系统提示词软约束（28 次跨库实测靠提示词仅拒答 11 次），权限必须由可信服务端鉴权后下沉到存储层 `WHERE` 硬隔离，同时防住四类延伸漏口：

- **禁止应用层后过滤**：先全库 Top-K 再代码剔除不仅拉长越权暴露窗口，还会在大库占满候选时把小租户挤空（WeKnora `#7124`）。
- **补齐向量索引过滤兜底**：共享表 HNSW 在高选择率权限过滤下易触发召回塌陷，需按数字版本检测 `pgvector >= 0.8.0` 后在显式事务内执行 `SET LOCAL hnsw.iterative_scan`（旧版跳过防 `42602`，高物理隔离要求需分表或独立分区索引）。
- **守住命名、清库与并发撤权边界**：防止物理索引名大小写折叠引发跨租户碰撞（LightRAG `#3828`），删档清库同步覆盖全部历史 Embedding 容器（LightRAG `#4263`），高敏场景在输出前复核权限版本。

### 3. 离线建了 LLM Wiki 和知识图谱，查询时为什么不能直接把摘要喂给大模型回答？

二级摘要只适合当跨文档召回导航，不能替代原始切片充当事实依据：

- **避免双重改写失真**：离线归纳丢掉一次精确数值与前提条件，在线生成再转述一次，错误会被明显放大。
- **保障删档与撤权在后续查询生效**：导航命中后剥离摘要正文，通过 `wiki_citations JOIN live_chunks` 在同一事务内回查原始活跃切片并校验当前账号权限，既保留原页坐标，又防止已删文档靠残留摘要复活。
- **拦住新旧数值硬冲突**：缺失生效日期且数值直接冲突的文档用乐观锁拦截进人工审批，不让离线编译模型静默覆写旧值。

### 上线前核对清单

- [ ] 检索链路采用 BM25 + 向量双路各自过绝对阈值后再按全精度 RRF 融合，拦截同 ID 正文版本冲突，不把低分库外噪声送进大模型（见 [rag_engine.py](../../starters/01-rag-hybrid-acl/rag_engine.py) 与 [rag_rrf_rerank_guard.py](../../snippets/rag_rrf_rerank_guard.py)）。
- [ ] 重排接口已设候选数量硬上限（如 `<= 64`）、防溢出范围感知归一化与客户端请求超时，异常或脏响应自动回退完整 RRF 原序。
- [ ] 多租户权限集合来自可信服务端鉴权并全量参数化下推到 SQL `WHERE`（位于 `ORDER BY ... LIMIT` 之前），入参拒绝裸字符串与空白脏值。
- [ ] 使用 `pgvector` HNSW 索引配合高选择率权限过滤时，已按数字版本检测在显式事务内开启 `SET LOCAL hnsw.iterative_scan`，未使用会话级裸 `SET`；需物理隔离时按租户分库分表或独立分区索引。
- [ ] Wiki 与图谱仅作导航回源 `live_chunks`，未将二级摘要直接充当最终事实依据；删档清库覆盖全部历史 Embedding 模型容器，高敏撤权在输出前复核权限版本。
- [ ] 高审计问答已启用「先草稿后确定性引用与硬事实核验」，分句保护文件名、版本号、负小数与带点角标，所有角标无条件过白名单，高风险语义场景叠加 NLI / 字段核验（见 [rag_citation_verifier.py](../../snippets/rag_citation_verifier.py)）。
- [ ] 离线评测集按库内、库外、跨库越权三组独立报数，区分检索层指标与端到端生成指标，每次改检索参数或换模型前确认跨库泄露恒为 `0`。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸企业级知识库项目见 [AnchorKB 实战专题](https://ai.codenice.cn/courses/anchorkb?utm_source=github&utm_medium=chapter02&utm_campaign=ai-agent-atlas)）。

继续阅读：[第一卷 · 输入与知识层导览](README.md) · [上一章：上下文工程与 KV Cache 缓存机制](01-context-and-kv-cache.md) · [下一章：Memory 长期记忆 4 层架构与防投毒](03-memory-4-layers-and-poisoning-defense.md) · [手机端 6 张实证卡片画廊](../../diagrams/rag-high-recall-pitfalls/README.md)
