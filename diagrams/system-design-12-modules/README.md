# 生产级 AI Agent 系统设计：12 模块全景图鉴

[返回仓库首页](../../README.md)

这套 15 张高清图把企业级 AI Agent 从 Demo 到上线的关键工程决策拆成 **4 层 × 12 模块**：输入与知识、编排与模型、交互与执行、运行与治理。适合系统搭建前做架构核对，也适合面试前速记每个模块的追问重点。

## 全景总览（01–02）

| 01 · 四层 12 模块全景 | 02 · 12 项核心设计决策 |
| :---: | :---: |
| <img src="01.png" width="420" alt="01 四层12模块全景"> | <img src="02.png" width="420" alt="02 12项核心设计决策"> |

## 第一层：输入与知识（03–05）

| 03 · Context 上下文工程 | 04 · RAG 检索增强与隔离 | 05 · Memory 长期记忆 |
| :---: | :---: | :---: |
| <img src="03.png" width="280" alt="03 Context"> | <img src="04.png" width="280" alt="04 RAG"> | <img src="05.png" width="280" alt="05 Memory"> |

配套代码：[模板 01 · RAG 混合检索与 SQL 权限硬隔离](../../starters/01-rag-hybrid-acl/README.md) · [Prompt Cache 断点预算控制](../../snippets/prompt_cache_budget.py)

## 第二层：编排与模型（06–08）

| 06 · Orchestration 编排循环 | 07 · Multi-agent 多智能体 | 08 · Model Router 模型路由 |
| :---: | :---: | :---: |
| <img src="06.png" width="280" alt="06 Orchestration"> | <img src="07.png" width="280" alt="07 Multi-agent"> | <img src="08.png" width="280" alt="08 Model Router"> |

## 第三层：交互与执行（09–11）

| 09 · Streaming 流式与审批 | 10 · Tools & MCP 工具边界 | 11 · Security 护栏与沙箱 |
| :---: | :---: | :---: |
| <img src="09.png" width="280" alt="09 Streaming"> | <img src="10.png" width="280" alt="10 Tools and MCP"> | <img src="11.png" width="280" alt="11 Security"> |

配套代码：[模板 02 · 人工确认暂停与幂等防重](../../starters/02-agent-hitl-idempotent/README.md) · [SSE 断连清理与截断识别](../../snippets/sse_cancel_and_truncation.py)

## 第四层：运行与治理（12–15）

| 12 · Harness 断点与恢复 | 13 · Observability 观测成本 | 14 · Evals 离线评测 |
| :---: | :---: | :---: |
| <img src="12.png" width="280" alt="12 Harness"> | <img src="13.png" width="280" alt="13 Observability"> | <img src="14.png" width="280" alt="14 Evals"> |

### 15 · 上线前 12 模块工程底线核对清单

<p align="center">
  <img src="15.png" width="520" alt="15 上线前12模块工程底线清单">
</p>
