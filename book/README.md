# 全书阅读导览 · 6 卷体系地图

[返回首页](../README.md)

《AI Agent 应用开发体系大全》以 **四层 12 模块生产架构** 为核心主干，配套 **生产故障排障手册**、**求职简历与面试通关** 以及 **零依赖免 Key 可跑代码底座**，把大厂生产架构与一线踩坑拆成「一读就懂、拿来即抄、克隆能跑」的常青中文工程手册。

## 全书 6 卷全景

| 卷次 | 主题范围 | 核心解决什么问题 | 本卷入口 |
| :--- | :--- | :--- | :--- |
| **卷首 · 全局入场** | 四层 12 模块全景、概念消歧、3 条速通路线 | 10 分钟建立全局心智，分清老后端复用边界与 AI 增量能力 | [进入卷首](00-start/README.md) |
| **第一卷 · 输入与知识层** | Context & KV Cache、企业级 RAG、Memory 长期记忆 | 控制长任务 Token 账单、杜绝 RAG 越权与高召回低正确率、防记忆投毒 | [进入第一卷](01-input-and-knowledge/README.md) |
| **第二卷 · 编排与模型层** | 运行全流程与编排模式、Multi-Agent 边界、Model Router | 选对 Workflow / Agent / 多智能体形态，做好多模型路由与流式切备 | [进入第二卷](02-orchestration-and-model/README.md) |
| **第三卷 · 交互与安全层** | Streaming 断连与 HITL、Tools & MCP 协议、Security 与沙箱 | 止损 SSE 空跑与静默截断，用代码层审批与幂等锁兜住高危写库与 NL2SQL | [进入第三卷](03-interaction-and-safety/README.md) |
| **第四卷 · 运行与评测层** | Harness 工程 4 层、Observability 观测成本、Eval Harness | 让长任务崩溃可续跑、账单可追踪、改 Prompt 发版不把老场景改崩 | [进入第四卷](04-runtime-and-evals/README.md) |
| **第五卷 · 生产排障与导读** | 上线底线清单、症状排障手册、真实开源 PR 防坑实证 | 线上出事故按症状 1 分钟定位根因，直接复制标准防坑代码与回归测试 | [进入第五卷](05-troubleshooting-and-reading/README.md) |
| **第六卷 · 求职与面试通关** | 简历红黑逐行改写、4 组架构选型、高频连环追问与 STAR 骨架 | 把项目写成面试官认账的工程表述，接住一二面底层与生产追问 | [进入第六卷](06-career-and-interview/README.md) |

## 配套可执行底座（零第三方依赖）

- **3 分钟可跑模板**：[模板 01 · RAG 混合检索与 SQL 权限硬隔离](../starters/01-rag-hybrid-acl/README.md) · [模板 02 · 人工确认暂停与并发幂等防重](../starters/02-agent-hitl-idempotent/README.md)
- **可直接复制的生产防坑代码**：[12 段开源 PR 防坑封装](../snippets/README.md)
- **完整图鉴画廊**：[生产级 12 模块图鉴（15 张）](../diagrams/system-design-12-modules/README.md) · [简历红黑改写（7 张）](../diagrams/resume-rewrite/README.md)
