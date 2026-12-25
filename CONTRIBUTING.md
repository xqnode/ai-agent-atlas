# 参与贡献（CONTRIBUTING）

感谢你关注《AI Agent 应用开发体系大全》（`xqnode/ai-agent-atlas`）！欢迎通过 Issue 或 Pull Request 一起把这份中文工程手册打磨得更扎实、更好读。

## 你可以贡献什么

1. **正文勘误与更通俗的表达**：修正技术事实误差、错别字、失效链接，或补充更贴切的工程类比与选型对比。
2. **一线生产故障排障案例**：分享脱敏后的真实线上事故（需写清：**症状表现 → 第一排查动作 → 根因 → 验证方法**）。
3. **可运行的反例测试与防坑封装**：为 `starters/` 或 `snippets/` 补充边界用例、跨平台兼容性修复或极简无依赖示例。
4. **高频面试追问补充**：补充真实一二面中高频出现的工程追问与代码级答法。

## 提交前必过约定

为保持全仓常青、高密度与单人可长期维护，所有 PR 须满足以下硬要求：

1. **纯中文、常青无年份**：不要在标题、正文或图注中写死年份或时效词，保持资料长期可读。
2. **统一 `LLM_*` 环境变量**：所有涉及模型与向量接口的示例统一读取 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`EMBEDDING_MODEL`，不要引入特定供应商旧前缀。
3. **严格脱敏与零本机路径**：严禁提交任何企业机密、真实密钥、客户数据或个人电脑绝对路径。
4. **零重依赖与可离线验证**：`starters/` 与 `snippets/` 的核心逻辑仅使用 Python 3.10+ 标准库，必须默认可免 Key 运行并附回归测试。
5. **本地跑通全量检查**：提交 PR 前在仓库根目录执行以下命令，确认全部通过：

```bash
# 如增删了正文或图鉴目录，先重新生成 llms.txt
python scripts/build_indexes.py --write

# 校验索引同步、侧边栏完整、0 死链与合规门禁
python scripts/build_indexes.py --check

# 跑通全仓单元测试与离线演示
python -m unittest discover -s tests -v
python starters/01-rag-hybrid-acl/demo.py --offline
python starters/02-agent-hitl-idempotent/demo.py
```

## 许可协议

向本仓库提交的内容默认按仓库根目录的 [MIT License](LICENSE) 开源。
