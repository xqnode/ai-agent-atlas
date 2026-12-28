<div align="center">

<img src="assets/banner.png" width="100%" alt="AI Agent 应用开发体系大全 · 实战架构、生产排障、简历改写与 3 分钟可跑代码模板">

<h1>AI Agent 应用开发体系大全</h1>

<p><strong>实战 · 架构 · 求职 · 面试｜把大厂生产架构与前沿踩坑嚼碎，配高清图鉴与 3 分钟可跑代码</strong></p>

<p>面向 AI 应用开发学习、求职（校招 / 实习 / 后端转岗）与企业级业务落地的常青中文工程手册。<br>不讲空泛概念科普，只放<strong>一读就懂、拿来即抄、克隆 3 分钟跑通</strong>的体系资料与经过验证的代码模板。</p>

<p>
  <a href="https://atlas.codenice.cn/"><img src="https://img.shields.io/badge/在线阅读站-atlas.codenice.cn-3B5588?style=flat-square&logo=bookstack&logoColor=white" alt="在线阅读站"></a>
  <a href="https://github.com/xqnode/ai-agent-atlas/stargazers"><img src="https://img.shields.io/github/stars/xqnode/ai-agent-atlas?style=flat-square&logo=github&color=2C5E66" alt="GitHub Stars"></a>
  <a href="https://github.com/xqnode/ai-agent-atlas/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/xqnode/ai-agent-atlas/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="llms.txt"><img src="https://img.shields.io/badge/AI_可读-llms.txt-524482?style=flat-square" alt="llms.txt"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3B5588?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Deps-零重依赖-2C634A?style=flat-square" alt="Zero Heavy Dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-55524C?style=flat-square" alt="MIT License"></a>
  <a href="https://ai.codenice.cn/?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas"><img src="https://img.shields.io/badge/延伸实战-ai.codenice.cn-181817?style=flat-square" alt="青戈AI小栈"></a>
</p>

<p>
  <a href="https://atlas.codenice.cn/">在线阅读站</a> ·
  <a href="book/README.md">全书 6 卷地图</a> ·
  <a href="diagrams/README.md">14 套图鉴（107 张）</a> ·
  <a href="snippets/README.md">21 段防坑源码</a> ·
  <a href="starters/01-rag-hybrid-acl/README.md">3 分钟模板</a> ·
  <a href="interview/top-20-questions.md">面试与简历</a> ·
  <a href="llms.txt">llms.txt</a>
</p>

</div>

> [!TIP]
> **怎么用最省时间？** 本手册按 **四层 12 模块生产架构** 组织（涵盖 Context、RAG、Memory、编排、多智能体、模型路由、流式审批、Tools & MCP、安全沙箱、Harness、观测成本与离线评测，RAG 归位到知识体系内部）。推荐使用 [**在线阅读站（支持中文分词锚点搜索、21 段站内源码高亮直读、一键复制 Markdown 喂给 AI 与全屏图鉴灯箱）**](https://atlas.codenice.cn/)；如果使用 Claude Code / Codex / Cursor，可直接喂入 [`llms.txt`](llms.txt) 快速索引全仓。

## 速通路线

| 你的当前目标 | 推荐直接走的路线 | 预计耗时 |
| :--- | :--- | :---: |
| **校招 / 实习 / 跳槽突击** | ① [简历红黑改写](diagrams/resume-rewrite/README.md) + [投前自检 5 问](interview/resume-checklist.md) → ② [20 道高频面试速答](interview/top-20-questions.md) → ③ 实跑 2 套模板给项目补评测与防重实据 | 1～2 小时 |
| **后端转 AI 应用工程落地** | ① 读 [卷首全景](book/00-start/README.md) 与 [12 模块图鉴](diagrams/system-design-12-modules/README.md) → ② 实跑 [检索隔离模板](starters/01-rag-hybrid-acl/README.md) 与 [审批幂等模板](starters/02-agent-hitl-idempotent/README.md) → ③ 复制 [21 段防坑代码](snippets/README.md) | 半天 |
| **上线前排雷 / 二面防问穿** | ① 逐项核对 [第五卷上线底线清单](book/05-troubleshooting-and-reading/README.md) → ② 重点检查 SQL 权限隔离、SSE 断连取消、幂等防重与缓存断点预算 | 30 分钟 |

## 全书 6 卷体系目录

| 卷次 / 模块 | 覆盖范围 | 配套图鉴与可执行资产 |
| :--- | :--- | :--- |
| [**卷首 · 全局入场**](book/00-start/README.md) | 四层 12 模块全景、概念边界与 3 条速通路线 | [12 模块系统设计图鉴（15 张）](diagrams/system-design-12-modules/README.md) |
| [**第一卷 · 输入与知识层**](book/01-input-and-knowledge/README.md) | Context & KV Cache、企业级 RAG、Memory 长期记忆（3 章全完稿） | [模板 01：混合检索 + SQL 权限硬隔离](starters/01-rag-hybrid-acl/README.md) · [双水位折叠](snippets/context_hysteresis_compact.py) · [RRF 重排护栏](snippets/rag_rrf_rerank_guard.py) · [句级核引](snippets/rag_citation_verifier.py) · [离线巩固 CAS](snippets/memory_consolidation_cas.py) · [防投毒与隔离](snippets/memory_poisoning_acl_guard.py) |
| [**第二卷 · 编排与模型层**](book/02-orchestration-and-model/README.md) | 运行全流程与 8 模式、Multi-Agent 边界、Model Router 容灾（3 章全完稿） | [运行全流程 8 图](diagrams/agent-lifecycle/README.md) · [8 种核心模式 9 图](diagrams/agent-8-patterns/README.md) · [循环硬熔断](snippets/agent_loop_circuit_breaker.py) · [路由并发回滚](snippets/orchestration_router_fanout_guard.py) · [委派防环护栏](snippets/multi_agent_delegation_guard.py) · [单点写库仲裁](snippets/multi_agent_write_arbiter.py) · [模型路由容灾](snippets/model_router_failover_guard.py) · [结构化校验自修](snippets/structured_output_schema_guard.py) |
| [**第三卷 · 交互与安全层**](book/03-interaction-and-safety/README.md) | Streaming 与 HITL、Tools/MCP 与协议、Security 纵深防御与沙箱（3 章全完稿） | [模板 02：人工审批暂停 + 并发幂等](starters/02-agent-hitl-idempotent/README.md) · [SSE 断连止损](snippets/sse_cancel_and_truncation.py) · [HITL 检查点守卫](snippets/hitl_approval_checkpoint_guard.py) · [工具目录与技能守卫](snippets/tool_catalog_acl_and_skills_guard.py) · [三协议线守卫](snippets/mcp_a2a_agui_protocol_guard.py) · [纵深防御与 NL2SQL 守卫](snippets/security_defense_and_nl2sql_guard.py) · [代码沙箱边界守卫](snippets/code_sandbox_boundary_guard.py) |
| [**第四卷 · 运行与评测层**](book/04-runtime-and-evals/README.md) | Harness 4 层与断点恢复（第 10 章已完稿）、Observability 成本、Eval Harness | [Harness 4 层 7 图](diagrams/harness-4-layers/README.md) · [持久化检查点守卫](snippets/harness_durable_checkpoint_guard.py) · [真实执行校验闭环](snippets/execution_verification_loop_guard.py) · 分组离线评测与发版防退化 |
| [**第五卷 · 生产排障与导读**](book/05-troubleshooting-and-reading/README.md) | 上线前 12 模块底线清单、真实开源 PR 防坑实证 | [21 段可直接复制的生产防坑代码](snippets/README.md) |
| [**第六卷 · 求职与面试通关**](book/06-career-and-interview/README.md) | 简历红黑改写、投前自检 5 问、高频面试连环追问 | [简历改写图鉴（7 张）](diagrams/resume-rewrite/README.md) · [20 题速答](interview/top-20-questions.md) |

## 核心图鉴预览

<table>
  <tr>
    <td align="center" width="25%">
      <a href="diagrams/system-design-12-modules/README.md"><img src="diagrams/system-design-12-modules/01.png" alt="AI Agent 四层 12 模块架构全景"></a><br>
      <sub><b>12 模块全景</b>（<a href="diagrams/system-design-12-modules/README.md">共 15 张</a>）</sub>
    </td>
    <td align="center" width="25%">
      <a href="diagrams/system-design-12-modules/README.md"><img src="diagrams/system-design-12-modules/02.png" alt="12 项核心工程设计决策"></a><br>
      <sub><b>12 项设计决策</b>（<a href="diagrams/system-design-12-modules/README.md">点击查看</a>）</sub>
    </td>
    <td align="center" width="25%">
      <a href="book/05-troubleshooting-and-reading/README.md"><img src="diagrams/system-design-12-modules/15.png" alt="上线前 12 模块工程底线核对清单"></a><br>
      <sub><b>上线前核对清单</b>（<a href="book/05-troubleshooting-and-reading/README.md">点击查看</a>）</sub>
    </td>
    <td align="center" width="25%">
      <a href="diagrams/resume-rewrite/README.md"><img src="diagrams/resume-rewrite/01.png" alt="AI Agent 简历红黑逐行改写"></a><br>
      <sub><b>简历红黑改写</b>（<a href="diagrams/resume-rewrite/README.md">共 7 张</a>）</sub>
    </td>
  </tr>
</table>

## 3 分钟本机跑通

只需本机安装 **Python 3.10 及以上版本**，无需 Docker、无需安装第三方包，克隆后直接执行：

```bash
git clone https://github.com/xqnode/ai-agent-atlas.git
cd ai-agent-atlas

# 1. 运行知识检索（BM25 + 向量 + RRF）+ SQL 权限硬隔离 + 10 题分组离线评测
python starters/01-rag-hybrid-acl/demo.py --offline

# 2. 运行 Agent 人工确认暂停（HITL）+ 8 线程并发首次提交幂等防重演示
python starters/02-agent-hitl-idempotent/demo.py

# 3. 运行全仓自动化反例回归测试与文档合规校验
python -m unittest discover -s tests -v
python scripts/build_indexes.py --check
```

<details>
<summary><strong>点击查看真实终端输出预览（不用先克隆，先看跑出来什么样）</strong></summary>

```text
=== Starter 01 · RAG 混合检索 + SQL 权限硬隔离 [免 Key 离线演示模式] ===
1) 精准编号查询对比（查询：ERR-4092 报错处理）
   - vector -> pub-01(0.2774)
   - bm25   -> pub-01(2.815)
   - hybrid -> pub-01(0.032787)
3) 跨租户越权查询拦截
   - 提问：核心大客户年度协议底价是多少折？
     回答：未在当前账号有权限访问的知识库中找到相关依据，无法回答该问题。
4) 10 题检索层分组离线评测结果
   - 库内问答 Hit@3   : 5/5 (MRR=1.0)
   - 库外问题空召回率 : 2/2
   - 跨库越权泄露统计 : 越权题 0/3 | 泄露切片 0（目标恒为 0）

=== Starter 02 · Agent 人工确认暂停（HITL）与幂等防重演示 ===
1) 发起采购请求（代码层暂停，审批前业务表 0 写入）
   - 状态：waiting_approval | 订单表行数：0
2) 模拟网络抖动：8 个并发线程同时触发首次审批提交
   - 8 次并发提交：首次落单 1 次 | 幂等重放 7 次 | 剩余库存：8（版本 v2）
3) 脏输入校验：沿用原幂等键但把采购数量从 2 改成 5
   - 已拦截：幂等键冲突：req-0001 已绑定其他业务参数，拒绝复用
4) 过期证据拦截：审批挂起期间外部改动库存，恢复时拒绝盲目提交
   - 状态：aborted_stale | 拒绝沿用过期审批，请重新确认后再提交。
```

</details>

<details>
<summary><strong>可选：接入阿里云百炼等兼容模型真跑在线模式（统一 LLM_* 环境变量）</strong></summary>

模板零第三方依赖，**不会自动读取 `.env` 文件**，直接读取当前终端的 `LLM_*` 环境变量（说明见 [.env.example](.env.example)）。因模板 01 同时需要对话与向量接口，默认推荐**阿里云百炼（DashScope）**单供应商方案：

```bash
# Linux / macOS
export LLM_API_KEY="你的密钥"
export LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export LLM_MODEL="qwen3.7-flash"
export EMBEDDING_MODEL="qwen3.7-text-embedding-flash"
python starters/01-rag-hybrid-acl/demo.py
```

```powershell
# Windows PowerShell
$env:LLM_API_KEY = "你的密钥"
$env:LLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
$env:LLM_MODEL = "qwen3.7-flash"
$env:EMBEDDING_MODEL = "qwen3.7-text-embedding-flash"
python starters/01-rag-hybrid-acl/demo.py
```

</details>

## 能力边界说明

本仓库定位为**零门槛、本机 3 分钟可跑的公开体系手册与参考模板**，刻意保持轻量边界：

- **存储与并发**：模板 01 使用单连接内存 SQLite 演示 SQL 权限过滤与离线检索；模板 02 使用 SQLite 显式 `BEGIN IMMEDIATE` 事务与进程内锁演示审批检查点及并发幂等。多副本生产环境需迁移至 PostgreSQL（`pgvector` + `SELECT FOR UPDATE` 行锁 + 独立连接池）。
- **文档解析与检索深度**：模板 01 聚焦短切片混合检索与分组评测，未包含 PDF 表格版面坐标还原、增量内容寻址失效、图谱检索与跨文档句级核引。
- **长任务与运行时治理**：模板 02 聚焦状态机暂停恢复与幂等落库，未包含异步后台 Worker 队列、多供应商流式切备与原子预算扣减。

## 持续更新路线图

本仓库随一线工程实践持续迭代，欢迎右上角 **Star** 关注后续里程碑发布（变更明细见 [CHANGELOG.md](CHANGELOG.md)）：

- [x] `v1.0.0` **（已发布）**：6 卷目录体系 + `llms.txt` 与 CI 自动化门禁 + 2 套零依赖免 Key 模板 + 20 题高频面试速答
- [x] `v1.5.0` **（已完成）**：第 01～10 章完整生产级深度正文（30 张手绘工程图）+ 21 段真实开源 PR 防坑源码 + 独立 VitePress 在线阅读站（`atlas.codenice.cn`，中文分词锚点搜索 / 站内源码高亮 / 一键复制 Markdown）+ 14 套共 107 张统一矿物编辑风高清图鉴全量重绘
- [ ] `v2.0.0` **（推进中）**：补齐第 11～12 章完整正文（可观测追踪与 Token 成本治理、离线评测 Eval Harness），达成 12 篇核心章节全完稿
- [ ] `v2.1.0` **（规划中）**：按症状速查《生产故障排障手册》、即抄生产模板库（`templates/`）、扩充版模块化高频面试追问与 `llms-full.txt`

## 架构拆解与延伸实战

跑通本仓库最小闭环后，如需进一步系统阅读完整前后端企业级项目源码、全量在线题库或真实开源故障复现实验：

- **系统教程与在线题库**：[青戈AI小栈](https://ai.codenice.cn/?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas) · [基础教程](https://ai.codenice.cn/tutorials?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas) · [AI 应用开发面试题库](https://ai.codenice.cn/interview?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas)
- **完整企业级项目**：[电商数据分析 Agent](https://ai.codenice.cn/courses/ecom-analysis-agent?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas) · [智能供应链协同 Agent](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas) · [企业级知识库 AnchorKB](https://ai.codenice.cn/courses/anchorkb?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas) · [企业级 AI 网关 AegisGate](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas)
- **开源工程补充**：[Awesome AI Bugs（真实开源故障复现实验）](https://github.com/xqnode/awesome-ai-bugs) · [作者主页与全部已合入外部 PR](https://github.com/xqnode)

<details>
<summary><strong>Star History</strong></summary>

[![Star History Chart](https://api.star-history.com/svg?repos=xqnode/ai-agent-atlas&type=Date)](https://star-history.com/#xqnode/ai-agent-atlas&Date)

</details>

<p align="center">
  <a href="https://ai.codenice.cn/?utm_source=github&utm_medium=atlas&utm_campaign=ai-agent-atlas"><img src="assets/codenice.svg" alt="青戈AI小栈"></a><br>
  <sub>由 <a href="https://github.com/xqnode">程序员青戈</a> 维护 · <a href="https://space.bilibili.com/402779077">B 站主页</a> · 微信公众号「程序员青戈」 · <a href="CONTRIBUTING.md">参与贡献</a> · <a href="LICENSE">MIT License</a></sub>
</p>
