# 更新日志（CHANGELOG）

本仓库遵循语义化版本号（SemVer）记录每个阶段的重要内容升级、工程模板扩充与质量门禁变更。

## [v1.0.0] — 体系底座与在线阅读站基线

### 新增
- **全书 6 卷体系骨架（`book/`）**：建立卷首全景、输入与知识、编排与模型、交互与安全、运行与评测、生产排障与导读、求职与面试通关完整分层导航。
- **Docsify 零构建在线书架**：新增 `index.html`、`_sidebar.md`、`_navbar.md`、`.nojekyll`，配定制松绿主题、深浅色切换、中文全文搜索、图鉴灯箱放大、代码一键复制、Mermaid 渲染与 SEO / OpenGraph / JSON-LD 元数据。
- **AI 时代原生机读入口与 CI 门禁**：新增 `llms.txt` 与零依赖自动化脚本 `scripts/build_indexes.py`，在 GitHub Actions 跨平台 CI（Windows + Linux，Python 3.10 / 3.12）中自动校验索引同步、侧边栏完整、全仓 0 死链与内容红线合规。
- **门面与社区协作标配**：新增 1280×640 专属分享卡片 `assets/social-preview.png`、网站图标 `assets/favicon.svg`、`CONTRIBUTING.md` 与 GitHub Issue 模板。

### 基线资产
- 生产级 12 模块系统设计图鉴（15 张高清图）与简历红黑逐行改写图鉴（7 张高清图）。
- 2 套零第三方依赖、免 Key 3 分钟可跑模板（`01-rag-hybrid-acl`、`02-agent-hitl-idempotent`）与 15 项自动化反例回归测试。
- 3 段源于真实高星开源项目 PR 的可复制生产防坑代码（`sse_cancel_and_truncation.py`、`tool_idempotency_guard.py`、`prompt_cache_budget.py`）。
- 投前 1 分钟自检清单与 20 道高频面试速答（含连环追问）。
