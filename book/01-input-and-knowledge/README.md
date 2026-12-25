# 第一卷 · 输入与知识层（Context · RAG · Memory）

[返回全书地图](../README.md)

决定 Agent 回答准不准、账单贵不贵、数据会不会串库泄露的第一道生死线，都在**输入与知识层**。这一卷把模型真正“看得到什么”拆成三个紧密配合的模块：

| 章节 | 标题与核心拆解 | 状态 | 配套图鉴与代码 |
| :--- | :--- | :---: | :--- |
| [**第 01 章**](01-context-and-kv-cache.md) | **上下文工程与 KV Cache 缓存机制**<br>因果注意力 K/V 复用原理、前缀失效诱因、原子分组与双水位折叠实现、DeerFlow 4 断点案例、外置卸载与多副本路由 | **已完稿** | [8 张专题图鉴](../../diagrams/context-kv-cache/README.md) · [双水位折叠](../../snippets/context_hysteresis_compact.py) · [断点预算控制](../../snippets/prompt_cache_budget.py) |
| [**第 02 章**](02-enterprise-rag-and-grounding.md) | **企业级 RAG 架构与防错治理**<br>BM25 + 向量 + RRF 混合检索、SQL `WHERE` 查询层多租户硬隔离、为什么召回接近 100% 仍答错、Wiki 导航回源与句级核引 | **已完稿** | [6 张实证图鉴](../../diagrams/rag-high-recall-pitfalls/README.md) · [模板 01](../../starters/01-rag-hybrid-acl/README.md) · [RRF 重排护栏](../../snippets/rag_rrf_rerank_guard.py) · [句级核引](../../snippets/rag_citation_verifier.py) |
| [**第 03 章**](03-memory-4-layers-and-poisoning-defense.md) | **Memory 长期记忆 4 层架构与防投毒**<br>跨会话记忆边界、实时记笔记为何会崩、离线副本与三条件 CAS 巩固、跨会话投毒与多租户撤权隔离 | **已完稿** | [8 张架构图鉴](../../diagrams/memory-4-layers/README.md) · [离线巩固 CAS](../../snippets/memory_consolidation_cas.py) · [防投毒与隔离](../../snippets/memory_poisoning_acl_guard.py) |

## 核心架构图鉴速览（模块 03–05）

| 03 · Context 上下文工程 | 04 · RAG 检索增强与隔离 | 05 · Memory 长期记忆 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/03.png" width="280" alt="03 Context 上下文工程"> | <img src="../../diagrams/system-design-12-modules/04.png" width="280" alt="04 RAG 检索增强与隔离"> | <img src="../../diagrams/system-design-12-modules/05.png" width="280" alt="05 Memory 长期记忆"> |

## 本卷立刻可跑的代码资产

- **零依赖 3 分钟模板**：[模板 01 · RAG 混合检索 + SQL 权限硬隔离 + 10 题分组离线评测](../../starters/01-rag-hybrid-acl/README.md)
- **生产防坑代码**：[原子分组与双水位折叠](../../snippets/context_hysteresis_compact.py)（对齐 `vercel/eve #8244` / `vllm #66683`）· [Prompt Cache 4 断点预算控制](../../snippets/prompt_cache_budget.py)（附 [bytedance/deer-flow #2448](https://github.com/bytedance/deer-flow/issues/2448) 上游出处）· [RRF 阈值与重排降级护栏](../../snippets/rag_rrf_rerank_guard.py)（对齐 `infiniflow/ragflow #14084` / `#15429`）· [先草稿后句级引用核验](../../snippets/rag_citation_verifier.py) · [离线巩固三条件 CAS 护栏](../../snippets/memory_consolidation_cas.py)（对齐 `getzep/graphiti #2025` / `#2030` · `mem0 #4505`）· [跨会话防投毒与作用域隔离](../../snippets/memory_poisoning_acl_guard.py)（对齐 `mem0 #6797` / `#5981` · `mcp-memory-service #2372`）
- **高频面试关联**：[第 6 / 7 / 11 / 12 / 17 题速答](../../interview/top-20-questions.md)

上一卷：[卷首 · 全局入场](../00-start/README.md) · 精读：[第 01 章 · 上下文工程与 KV Cache](01-context-and-kv-cache.md) · [第 02 章 · 企业级 RAG 架构与防错治理](02-enterprise-rag-and-grounding.md) · [第 03 章 · Memory 长期记忆 4 层架构与防投毒](03-memory-4-layers-and-poisoning-defense.md) · 下一卷：[第二卷 · 编排、协作与模型层](../02-orchestration-and-model/README.md)
