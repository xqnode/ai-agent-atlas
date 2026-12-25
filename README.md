# AI Agent & RAG 实战与面试指南（2026）

面向准备 **AI 应用开发求职（校招 / 实习 / 后端转岗）** 与 **业务落地** 的中文工程手册。不讲空泛概念科普，只放**打开就能存、复制就能用、克隆 3 分钟就能跑通**的现成资料与代码模板。

- **12 模块系统设计图鉴**：15 张高清架构与上线检查清单图，直接覆盖从 Demo 到生产的关键工程取舍。
- **简历红黑逐行改写**：7 张对比图 + 投前 1 分钟自检 5 问，把空泛套话改成面试官认账的工程表述。
- **2 套零重依赖可跑模板**：混合检索 + SQL 权限硬隔离 RAG、人工确认暂停 + 幂等防重 Agent，**免 API Key 即可离线秒跑**，在终端配置国内单供应商环境变量（默认阿里云百炼）可直连真跑。
- **3 段生产防坑代码**：SSE 流式断连与截断处理、工具调用幂等防重锁、Prompt Cache 断点预算控制，附真实开源项目修复出处。
- **20 道高频面试速答**：覆盖基础原理、RAG、编排、MCP、安全与生产追问，按一二面追问节奏整理。

<p align="center">
  <img src="diagrams/system-design-12-modules/01.png" width="760" alt="AI Agent 生产级系统设计：12 个核心模块，从 Demo 到上线">
</p>

## 目录索引（拿来直接用）

| 模块 | 内容清单 | 适合立刻解决什么问题 |
| :--- | :--- | :--- |
| [系统设计 12 模块图鉴](diagrams/system-design-12-modules/README.md) | 15 张高清图：输入知识、编排路由、流式安全、运行评测与上线清单 | 面试被问「企业级 Agent 架构怎么设计」，一图讲清全貌 |
| [简历红黑逐行改写](diagrams/resume-rewrite/README.md) | 7 张逐行对比图 + [投前自检清单](interview/resume-checklist.md) | 改写简历里的 RAG / Agent / 并发描述，避免一面被问穿 |
| [模板 01：RAG 混合检索与权限隔离](starters/01-rag-hybrid-acl/README.md) | BM25 + 向量 + RRF + SQL 层权限过滤 + 10 题分组离线评测 | 3 分钟跑通带越权拦截和评测脚本的 RAG 最小工程闭环 |
| [模板 02：Agent 人工确认与幂等防重](starters/02-agent-hitl-idempotent/README.md) | 代码层暂停审批 + 过期证据复核 + 8 线程并发幂等防重测试 | 搞懂为什么不能靠提示词防误写，跑通真实状态机与事务防重 |
| [3 段可复制生产防坑代码](snippets/README.md) | SSE 断连截断清理、工具幂等锁、Prompt Cache 4 断点预算控制 | 直接复制进自己的项目，对应 LightRAG / Vercel AI / DeerFlow 真实修复 |
| [20 道高频面试速答](interview/top-20-questions.md) | 10 道基础与机制必考题 + 10 道生产故障与系统设计高频追问 | 面试前快速过一遍核心口径与连环追问 |

## 3 分钟本机跑通（零第三方包，免 Key 可跑）

只需本机安装 **Python 3.10+**，无需 Docker、无需向量数据库服务，克隆后直接运行：

```bash
git clone https://github.com/xqnode/ai-agent-handbook.git
cd ai-agent-handbook

# 1. 运行 RAG 混合检索 + SQL 权限硬隔离 + 10 题分组离线评测
python starters/01-rag-hybrid-acl/demo.py

# 2. 运行 Agent 人工确认暂停（HITL）+ 8 线程并发幂等防重演示
python starters/02-agent-hitl-idempotent/demo.py

# 3. 运行全仓自动化回归测试（覆盖模板、防坑代码与脏输入）
python -m unittest discover -s tests -v
```

### 接入国产大模型真跑（可选）

模板零第三方依赖，**不会自动读取 `.env` 文件**，而是直接读取当前终端的 `LLM_*` 环境变量（参数说明见 [.env.example](.env.example)）。因模板 01 同时需要对话与向量接口，默认推荐**阿里云百炼（DashScope）**单供应商方案。

> 提示：若你的终端本就配过 `LLM_API_KEY`，模板 01 会自动进入在线模式；想显式走免 Key 离线演示，追加 `--offline` 即可（`python starters/01-rag-hybrid-acl/demo.py --offline`）。

```bash
# Linux / macOS 示例（阿里云百炼）
export LLM_API_KEY="你的密钥"
export LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export LLM_MODEL="qwen3.7-flash"
export EMBEDDING_MODEL="qwen3.7-text-embedding-flash"

python starters/01-rag-hybrid-acl/demo.py
```

```powershell
# Windows PowerShell 示例（阿里云百炼）
$env:LLM_API_KEY = "你的密钥"
$env:LLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
$env:LLM_MODEL = "qwen3.7-flash"
$env:EMBEDDING_MODEL = "qwen3.7-text-embedding-flash"

python starters/01-rag-hybrid-acl/demo.py
```

## 快速预览：上线前 12 模块核对清单与简历红黑改写

<p align="center">
  <img src="diagrams/system-design-12-modules/15.png" width="48%" alt="生产级 Agent 上线前 12 模块工程底线清单">
  <img src="diagrams/resume-rewrite/01.png" width="48%" alt="Agent 简历红黑逐行改写示例">
</p>

查看全部高清图：[15 张系统设计全景图鉴](diagrams/system-design-12-modules/README.md) · [7 张简历红黑改写对照](diagrams/resume-rewrite/README.md)

## 能力边界说明

本仓库定位为**零门槛、本机 3 分钟可跑的公开学习与防坑手册**，为了让任何人不用配复杂环境就能直接跑通核心机制，刻意做了以下简化边界：

- **存储与并发**：模板 01 使用单连接内存 SQLite 演示 SQL 权限过滤与离线检索；模板 02 使用 SQLite 显式 `BEGIN IMMEDIATE` 事务 + 进程内锁演示审批检查点与多连接并发幂等（默认 `:memory:`，传入文件路径可跨重启恢复）。真实多副本生产环境需要迁移到 PostgreSQL（`pgvector` + 行级锁 `SELECT FOR UPDATE` + 独立连接池）。
- **文档解析与检索深度**：模板 01 使用结构化短切片和轻量混合检索，未包含 PDF 表格/版面坐标还原、增量内容寻址失效、图谱检索（GraphRAG）及跨文档核引校验。
- **长任务与运行时治理**：模板 02 聚焦核心状态机暂停恢复与幂等落库，未包含异步后台 Worker 队列、真实多供应商流式网关熔断、以及基于原子扣减的 Token 预算风控。

## 架构拆解与延伸实战

如果你想在跑通本仓库最小闭环后，进一步看完整的前后端企业级项目源码、全量面试题库或真实开源故障实验：

- **系统教程与在线题库**：[青戈AI小栈](https://ai.codenice.cn/?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [基础教程](https://ai.codenice.cn/tutorials?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [AI 应用开发面试题库](https://ai.codenice.cn/interview?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
- **完整企业级项目**：[电商数据分析 Agent](https://ai.codenice.cn/courses/ecom-analysis-agent?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [智能供应链协同 Agent](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [企业级知识库 AnchorKB](https://ai.codenice.cn/courses/anchorkb?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [企业级 AI 网关 AegisGate](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
- **开源工程补充**：[Awesome AI Bugs（真实开源 AI 故障复现实验）](https://github.com/xqnode/awesome-ai-bugs) · [作者主页与外部高星 PR 列表](https://github.com/xqnode)

本仓库采用 [MIT 协议](LICENSE) 开源，内容会随一线工程实践持续更新。由 [程序员青戈](https://github.com/xqnode) 维护（B 站：[程序员青戈](https://space.bilibili.com/402779077) · 微信公众号：程序员青戈）。
