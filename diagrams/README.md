# 高清工程架构图鉴总目录（共 14 套 · 107 张）

[返回首页](../README.md) · [全书 6 卷地图](../book/README.md)

全仓所有图鉴均按统一高对比工程视觉规范整理，并已完成常青合规清洗与宽 `1600px` 无损优化（总体积控制在 25 MB 以内，兼顾 2× 高清屏锐利细节与秒级克隆体验）。点击任意套图即可进入完整画廊，在 [在线阅读站](https://xqnode.github.io/ai-agent-atlas/) 中点击图片支持全屏灯箱放大。

## 全局总览与架构分层

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**生产级 12 模块系统设计图鉴**](system-design-12-modules/README.md) | 15 | 四层 12 模块架构全景、12 项核心设计决策与上线前底线核对清单 | [卷首 · 全局入场](../book/00-start/README.md) |
| [**AI 应用完整技术架构分层**](architecture-layers/README.md) | 6 | 拆清哪些能力直接复用老后端底座，哪些是 AI 专属新增层 | [卷首 · 全局入场](../book/00-start/README.md) |

## 第一卷 · 输入与知识层

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**Context 上下文工程与 KV Cache 降本防线**](context-kv-cache/README.md) | 8 | 前缀缓存击穿排雷、`messages[-10:]` 双雷、原子组与双水位滞回折叠、集群亲和路由与 4 步排障 | [**第 01 章正文（已完稿）**](../book/01-input-and-knowledge/01-context-and-kv-cache.md) |
| [**RAG 召回近 100% 为何仍答错**](rag-high-recall-pitfalls/README.md) | 6 | 同题消融分母陷阱、越权 0 泄露、Wiki 导航回源与严格句级引用核验 | [第一卷导览](../book/01-input-and-knowledge/README.md) |
| [**Agent 长期记忆 4 层架构与防投毒**](memory-4-layers/README.md) | 8 | 跨会话记忆边界、实时记笔记失焦陷阱、离线巩固、跨会话投毒与多租户撤权隔离 | [第一卷导览](../book/01-input-and-knowledge/README.md) |

## 第二卷 · 编排与模型层

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**Agent 运行全流程（过 3 道工程闸门）**](agent-lifecycle/README.md) | 8 | 拆解需求、组织上下文、选择动作、工具/MCP/Skills 协同与交付停止 | [第二卷导览](../book/02-orchestration-and-model/README.md) |
| [**Agent 面试必考 8 种核心编排模式**](agent-8-patterns/README.md) | 9 | 确定性编排（串行/路由/并行分治）+ 自主控制流（ReAct/规划/反思）+ 协作 + 人工护栏 | [第二卷导览](../book/02-orchestration-and-model/README.md) |

## 第三卷 · 交互与安全层

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**SSE 断连与流式静默截断 · 开源 PR 拆解**](sse-disconnect-prs/README.md) | 6 | 基于 LightRAG / TanStack/ai / CowAgent 真实 PR 拆解断连关流与 `max_tokens` 静默截断 | [第三卷导览](../book/03-interaction-and-safety/README.md) |

## 第四卷 · 运行与评测层

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**Agent Harness 工程 4 层架构**](harness-4-layers/README.md) | 7 | 执行循环硬预算、上下文分层压缩、权限门禁检查点与真实执行校验闭环 | [第四卷导览](../book/04-runtime-and-evals/README.md) |
| [**Agent 离线评测（Eval Harness）4 关**](eval-harness/README.md) | 8 | 50 题冷启动三源配比、核状态而非只看回复、波动方差与 P95 陷阱、CI 防退化 | [第四卷导览](../book/04-runtime-and-evals/README.md) |

## 第五卷 · 生产排障与经典导读

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**Agent 上线必防 6 大事故流程图**](production-6-pitfalls/README.md) | 8 | NL2SQL 瞎猜数、多租户 RAG 越权、写库双写、长任务丢态、流式脏拼与预算穿仓 | [第五卷导览](../book/05-troubleshooting-and-reading/README.md) |
| [**工业级 Agent 工程导读与上线 4 块拼图**](engineering-reading/README.md) | 3 | 工程导读全景、业务上线必补 4 块真实拼图与四阶段实操验证路线 | [第五卷导览](../book/05-troubleshooting-and-reading/README.md) |

## 第六卷 · 求职简历与面试通关

| 专题图鉴 | 张数 | 核心内容 | 对应全书落位 |
| :--- | :---: | :--- | :--- |
| [**AI Agent 简历红黑逐行改写**](resume-rewrite/README.md) | 7 | 核心 3 处逐行对比、4 要素改写公式、3 天最小补救与投前 5 问 | [第六卷导览](../book/06-career-and-interview/README.md) |
| [**Agent 面试必考 4 组架构选型题**](interview-4-tradeoffs/README.md) | 8 | 上下文 4 层、API/MCP/Script/CLI、Skill vs Workflow、单/子/多 Agent 决策树 | [第六卷导览](../book/06-career-and-interview/README.md) |
