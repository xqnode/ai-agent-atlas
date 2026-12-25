# 卷首 · 全局入场：10 分钟建立 AI Agent 工程全景

[返回全书地图](../README.md)

学 AI Agent 最容易掉进两个极端：要么沉溺在几十个框架名词里只见树木不见森林，要么照着玩具 Demo 调通一次函数调用就以为能上线。真实企业级 AI Agent 系统的核心公式只有一句：

> **生产级 AI Agent = Model（模型推理内核） + Harness（上下文、知识、编排、安全、状态与评测外壳）**

模型决定单步推理下限，**工程体系（Harness）决定系统能不能真正跑进生产环境**。

## 四层 12 模块全景与核心设计决策

点击任意图片可在在线阅读站放大查看细节：

| 01 · 四层 12 模块架构全景 | 02 · 12 项核心工程设计决策 |
| :---: | :---: |
| <img src="../../diagrams/system-design-12-modules/01.png" width="440" alt="AI Agent 四层 12 模块架构全景"> | <img src="../../diagrams/system-design-12-modules/02.png" width="440" alt="12 项核心工程设计决策"> |

查看全部 15 张系统设计高清图鉴：[生产级 12 模块系统设计图鉴](../../diagrams/system-design-12-modules/README.md)。

## 为什么不把 RAG 和 AI Agent 并列？

在很多零散教程里，RAG 和 Agent 常被写成两件平行甚至割裂的事；而在生产架构中，**RAG 是 Agent 第一层「输入与知识」的核心子系统之一**——与 Context 上下文预算、Memory 跨会话记忆共同决定模型每一轮能看到什么真实证据。把它归位到体系内部，检索权限隔离、上下文裁剪与引用核验才能放进同一条工程链路里统一治理。

## 按你的目标选择 3 条速通路线

| 目标人群 | 推荐直接走的路线 | 预计耗时 |
| :--- | :--- | :---: |
| **校招 / 实习 / 跳槽突击** | ① [简历红黑改写](../../diagrams/resume-rewrite/README.md) + [投前自检 5 问](../../interview/resume-checklist.md) → ② [高频 20 题速答](../../interview/top-20-questions.md) → ③ 实跑 2 套模板给简历补实测数据 | 1～2 小时 |
| **后端转 AI 应用工程落地** | ① 顺读第一卷～第四卷导览与 12 模块图鉴 → ② 本机跑通 [模板 01](../../starters/01-rag-hybrid-acl/README.md) 与 [模板 02](../../starters/02-agent-hitl-idempotent/README.md) → ③ 复用 [3 段防坑代码](../../snippets/README.md) | 半天 |
| **上线前排雷 / 二面防问穿** | ① 逐项过 [第五卷上线底线清单](../05-troubleshooting-and-reading/README.md) → ② 重点核对 SQL 权限隔离、SSE 断连清理、幂等防重与缓存断点预算 | 30 分钟 |

---

下一步：[第一卷 · 输入与知识层（Context · RAG · Memory）](../01-input-and-knowledge/README.md)
