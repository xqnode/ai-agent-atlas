# 第一卷 · 输入与知识层（Context · RAG · Memory）

[返回全书地图](../README.md)

决定 Agent 回答准不准、账单贵不贵、数据会不会串库泄露的第一道生死线，都在**输入与知识层**。这一卷把模型真正「看得到什么」拆成三个紧密配合的模块：

- **第 01 章 · Context 上下文工程与 KV Cache 降本防线**：固定前缀防缓存击穿、原子交互组与双水位滞回折叠、Prompt Cache 断点预算防 HTTP 400、上下文腐烂治理。
- **第 02 章 · 企业级 RAG 架构与防错治理**：BM25 + 向量 + RRF 混合检索、SQL `WHERE` 层多租户物理隔离、为什么召回接近 100% 依然会答错、Wiki 导航回源与句级引用核验。
- **第 03 章 · Memory 长期记忆 4 层架构与防投毒**：当前窗口与跨会话记忆边界、实时写笔记为何会崩、离线巩固机制、防跨会话记忆投毒与多租户隔离。

## 核心架构图鉴速览（模块 03–05）

| 03 · Context 上下文工程 | 04 · RAG 检索增强与隔离 | 05 · Memory 长期记忆 |
| :---: | :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/03.png" width="280" alt="03 Context 上下文工程"> | <img src="../../diagrams/system-design-12-modules/04.png" width="280" alt="04 RAG 检索增强与隔离"> | <img src="../../diagrams/system-design-12-modules/05.png" width="280" alt="05 Memory 长期记忆"> |

## 本卷立刻可跑的代码资产

- **零依赖 3 分钟模板**：[模板 01 · RAG 混合检索 + SQL 权限硬隔离 + 10 题分组离线评测](../../starters/01-rag-hybrid-acl/README.md)
- **50 行生产防坑代码**：[Prompt Cache 4 断点预算控制](../../snippets/prompt_cache_budget.py)（附 [bytedance/deer-flow #2448](https://github.com/bytedance/deer-flow/issues/2448) 上游出处）
- **高频面试关联**：[第 6 / 7 / 11 / 12 / 17 题速答](../../interview/top-20-questions.md)

> [!NOTE]
> 本卷 3 篇完整深挖正文（含 KV Cache 8 页专题图鉴、RAG 高召回低忠实 6 页实证图鉴与 Memory 4 层 8 页图鉴）将于 `v2.0.0` 完整上线。

---

上一卷：[卷首 · 全局入场](../00-start/README.md) · 下一卷：[第二卷 · 编排、协作与模型层](../02-orchestration-and-model/README.md)
