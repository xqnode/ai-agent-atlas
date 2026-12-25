<div align="center">

<img src="assets/banner.png" width="100%" alt="AI Agent 应用开发体系大全 · 实战架构、简历改写、面试追问与 3 分钟可跑代码模板">

<h1>AI Agent 应用开发体系大全</h1>

<p><strong>实战架构 · 简历改写 · 面试追问 · 3 分钟可跑代码模板</strong></p>

<p>面向 AI 应用开发学习、求职（校招 / 实习 / 后端转岗）与业务落地的开源中文工程手册。<br>不讲空泛概念科普，只放<strong>打开就能存、复制就能用、克隆 3 分钟跑通</strong>的体系资料与可运行代码。</p>

<p>
  <a href="https://github.com/xqnode/ai-agent-handbook/stargazers"><img src="https://img.shields.io/github/stars/xqnode/ai-agent-handbook?style=flat-square&logo=github&color=144334" alt="GitHub Stars"></a>
  <a href="https://github.com/xqnode/ai-agent-handbook/actions/workflows/ci.yml"><img src="https://github.com/xqnode/ai-agent-handbook/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-144334?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Dependencies-Zero%20Heavy%20Deps-2A6451?style=flat-square" alt="Zero Heavy Dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-C57A29?style=flat-square" alt="MIT License"></a>
  <a href="https://ai.codenice.cn/?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook"><img src="https://img.shields.io/badge/在线阅读-ai.codenice.cn-102837?style=flat-square" alt="青戈AI小栈"></a>
</p>

<p>
  <a href="#按你的目标3-条速通路线">速通路线</a> ·
  <a href="#体系目录拿来直接用">体系目录</a> ·
  <a href="#核心图鉴预览点击看全集">图鉴画廊</a> ·
  <a href="#3-分钟本机跑通免-key-零依赖">3 分钟上手</a> ·
  <a href="#持续更新路线图">更新路线</a> ·
  <a href="#架构拆解与延伸实战">延伸实战</a>
</p>

</div>

> [!TIP]
> **怎么用最省时间？** 本仓库按 AI Agent 生产级 12 模块体系组织（涵盖 Context、RAG、Memory、编排、多智能体、模型路由、流式审批、MCP、安全沙箱、持久恢复、观测成本与离线评测）。先看图建全局，再跑本地 3 分钟模板，求职前对照简历自检和 20 道高频追问查漏补缺。

## 按你的目标：3 条速通路线

| 你的当前目标 | 推荐直接走的路线 | 预计耗时 |
| :--- | :--- | :---: |
| **校招 / 实习 / 跳槽突击** | ① 看 [简历红黑改写](diagrams/resume-rewrite/README.md) + [投前自检 5 问](interview/resume-checklist.md) → ② 过 [20 道高频面试速答](interview/top-20-questions.md) → ③ 跑通 2 套模板给项目补评测与防重实据 | 1～2 小时 |
| **后端转 AI 应用工程落地** | ① 通览 [12 模块系统设计图鉴](diagrams/system-design-12-modules/README.md) → ② 克隆实跑 [检索隔离模板](starters/01-rag-hybrid-acl/README.md) 与 [审批幂等模板](starters/02-agent-hitl-idempotent/README.md) → ③ 按需复制 [3 段防坑代码](snippets/README.md) | 半天 |
| **项目上线前排雷 / 二面防问穿** | ① 逐项核对 [上线前 12 模块底线清单](diagrams/system-design-12-modules/README.md#15--上线前-12-模块工程底线核对清单) → ② 重点检查权限隔离、流式断连取消、幂等防重与缓存断点预算 | 30 分钟 |

## 体系目录（拿来直接用）

| 模块 | 内容清单 | 解决什么具体问题 |
| :--- | :--- | :--- |
| [**01 · 系统设计 12 模块图鉴**](diagrams/system-design-12-modules/README.md) | 15 张高清图：输入知识、编排路由、流式安全、运行评测与上线核对清单 | 面试被问「企业级 AI Agent 架构怎么设计」，一图讲透四层全貌 |
| [**02 · 简历红黑逐行改写**](diagrams/resume-rewrite/README.md) | 7 张逐行对比图 + [投前 1 分钟自检清单](interview/resume-checklist.md) | 把空泛的百分比和框架堆砌，改成面试官认账的代码级工程表述 |
| [**03 · 模板 01：混合检索与权限隔离**](starters/01-rag-hybrid-acl/README.md) | BM25 + 向量 + RRF 融合 + SQL 层权限硬过滤 + 10 题分组离线评测 | 3 分钟跑通带越权 0 泄露和评测脚本的知识检索闭环 |
| [**04 · 模板 02：人工确认与幂等防重**](starters/02-agent-hitl-idempotent/README.md) | 代码层暂停审批 + 过期证据复核 + 8 线程并发首次提交幂等测试 | 搞懂为什么不能靠提示词防误写，跑通状态机终态与显式事务防重 |
| [**05 · 3 段可复制生产防坑代码**](snippets/README.md) | SSE 断连截断清理、工具幂等锁、Prompt Cache 4 断点预算控制 | 直接复制进项目使用，附 LightRAG / Vercel AI / DeerFlow 真实上游修复出处 |
| [**06 · 20 道高频面试速答**](interview/top-20-questions.md) | 10 道核心机制必考题 + 10 道生产故障与系统设计连环追问 | 面试前快速校准核心口径，避开高频追问死穴 |

## 核心图鉴预览（点击看全集）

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
      <a href="diagrams/system-design-12-modules/README.md#15--上线前-12-模块工程底线核对清单"><img src="diagrams/system-design-12-modules/15.png" alt="上线前 12 模块工程底线核对清单"></a><br>
      <sub><b>上线前核对清单</b>（<a href="diagrams/system-design-12-modules/README.md#15--上线前-12-模块工程底线核对清单">点击查看</a>）</sub>
    </td>
    <td align="center" width="25%">
      <a href="diagrams/resume-rewrite/README.md"><img src="diagrams/resume-rewrite/01.png" alt="AI Agent 简历红黑逐行改写"></a><br>
      <sub><b>简历红黑改写</b>（<a href="diagrams/resume-rewrite/README.md">共 7 张</a>）</sub>
    </td>
  </tr>
</table>

## 3 分钟本机跑通（免 Key 零依赖）

只需本机安装 **Python 3.10+**，无需 Docker、无需安装任何第三方包，克隆后直接执行：

```bash
git clone https://github.com/xqnode/ai-agent-handbook.git
cd ai-agent-handbook

# 1. 运行知识检索（BM25 + 向量 + RRF）+ SQL 权限硬隔离 + 10 题分组离线评测
python starters/01-rag-hybrid-acl/demo.py

# 2. 运行 Agent 人工确认暂停（HITL）+ 8 线程并发首次提交幂等防重演示
python starters/02-agent-hitl-idempotent/demo.py

# 3. 运行全仓 15 项自动化反例回归测试（含双连接并发、真实任务取消、锁重入与脏输入）
python -m unittest discover -s tests -v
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
<summary><strong>可选：接入阿里云百炼等国内兼容模型真跑在线模式</strong></summary>

模板零第三方依赖，**不会自动读取 `.env` 文件**，直接读取当前终端的 `LLM_*` 环境变量（参数说明见 [.env.example](.env.example)）。因模板 01 同时需要对话与向量接口，默认推荐**阿里云百炼（DashScope）**单供应商方案；若终端已有 `LLM_API_KEY` 但想先走离线演示，追加 `--offline` 即可。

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

本仓库定位为**零门槛、本机 3 分钟可跑的公开体系手册与参考模板**，刻意做了以下轻量边界：

- **存储与并发**：模板 01 使用单连接内存 SQLite 演示 SQL 权限过滤与离线检索；模板 02 使用 SQLite 显式 `BEGIN IMMEDIATE` 事务与进程内锁演示审批检查点及多连接并发幂等（默认 `:memory:`，传入文件路径可跨重启恢复）。多副本生产环境需迁移到 PostgreSQL（`pgvector` + 行级锁 `SELECT FOR UPDATE` + 独立连接池）。
- **文档解析与检索深度**：模板 01 使用结构化短切片与轻量混合检索，未包含 PDF 表格/版面坐标还原、增量内容寻址失效、图谱检索（GraphRAG）及跨文档句级核引校验。
- **长任务与运行时治理**：模板 02 聚焦状态机暂停恢复与幂等落库，未包含异步后台 Worker 队列、真实多供应商流式网关熔断与原子预算扣减。

## 持续更新路线图

本仓库随一线工程实践持续迭代，欢迎点击右上角 **Star** 收藏关注后续更新：

- [x] **第一期（已发布）**：生产级 12 模块系统设计图鉴（15 张）+ 简历红黑逐行改写（7 张）+ 2 套零依赖可跑模板 + 3 段开源 PR 防坑代码 + 20 道高频速答
- [ ] **下一期（陆续补充）**：上下文工程与 KV Cache 降本 4 道防线图鉴、Agent 记忆 4 层架构图鉴、检索高召回低正确率排障专题、以及更多可一键运行的极简工程模板

## 架构拆解与延伸实战

如果你在跑通本仓库最小闭环后，想进一步系统看完整前后端企业级项目源码、全量在线题库或真实开源故障实验：

- **系统教程与在线题库**：[青戈AI小栈](https://ai.codenice.cn/?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [基础教程](https://ai.codenice.cn/tutorials?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [AI 应用开发面试题库](https://ai.codenice.cn/interview?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
- **完整企业级项目**：[电商数据分析 Agent](https://ai.codenice.cn/courses/ecom-analysis-agent?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [智能供应链协同 Agent](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [企业级知识库 AnchorKB](https://ai.codenice.cn/courses/anchorkb?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook) · [企业级 AI 网关 AegisGate](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
- **开源工程补充**：[Awesome AI Bugs（真实开源故障复现实验）](https://github.com/xqnode/awesome-ai-bugs) · [作者主页与全部已合入外部 PR](https://github.com/xqnode)

<details>
<summary><strong>Star History</strong></summary>

[![Star History Chart](https://api.star-history.com/svg?repos=xqnode/ai-agent-handbook&type=Date)](https://star-history.com/#xqnode/ai-agent-handbook&Date)

</details>

<p align="center">
  <a href="https://ai.codenice.cn/?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook"><img src="assets/codenice.svg" alt="青戈AI小栈"></a><br>
  <sub>由 <a href="https://github.com/xqnode">程序员青戈</a> 维护 · <a href="https://space.bilibili.com/402779077">B 站主页</a> · 微信公众号「程序员青戈」 · <a href="LICENSE">MIT License</a></sub>
</p>
