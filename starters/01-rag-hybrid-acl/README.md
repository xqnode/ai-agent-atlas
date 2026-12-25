# 模板 01：RAG 混合检索 + SQL 权限硬隔离 + 分组离线评测

[返回仓库首页](../../README.md)

用零第三方依赖的纯 Python 跑通一套真正带**权限底线**和**离线评测**的最小 RAG 闭环，解决简历和落地中最常见的 3 个坑：

1. **精准编号搜不到**：纯向量检索容易漏掉报错码（如 `ERR-4092`、`SLA-9995`），这里直接实现 `BM25 + 向量相似度 + RRF 倒数排名融合`。
2. **靠提示词防跨库越权**：权限过滤必须下沉到 SQL `WHERE kb_id IN (...)`，在进排序和进上下文之前做物理隔离，测试同时覆盖 SQL 注入风格脏输入。
3. **没有评测脚本拍脑袋说准确率**：内置 10 题检索层分组离线评测，拆开统计**库内 Top-3 命中率与 MRR**、**库外问题空召回率**、以及**跨租户越权问题数与泄露切片数（目标恒为 0）**。

## 3 分钟运行

```bash
# 在仓库根目录执行（未配密钥时默认离线可跑；终端已有 LLM_API_KEY 时可加 --offline 强制离线）
python starters/01-rag-hybrid-acl/demo.py --offline
```

如需接入阿里云百炼（单供应商同时提供对话与向量接口）真跑 Embedding 与带引用回答，先在当前终端导出环境变量（脚本不自动加载 `.env` 文件）：

```bash
export LLM_API_KEY="你的密钥"
export LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export LLM_MODEL="qwen3.7-flash"
export EMBEDDING_MODEL="qwen3.7-text-embedding-flash"

python starters/01-rag-hybrid-acl/demo.py
```

## 核心代码结构

- [rag_engine.py](rag_engine.py)：SQLite 切片存储、SQL 权限过滤（`_load_authorized_rows`）、BM25 + 向量 + RRF 检索、阈值拒答与分组离线评测（`evaluate`）。
- [llm_client.py](llm_client.py)：零第三方依赖的 OpenAI 兼容模型客户端（统一读取 `LLM_*` 环境变量）。
- [demo.py](demo.py)：6 份跨部门模拟文档（`kb_public` / `kb_finance` / `kb_hr`）+ 10 条分组评测用例。

## 生产级能力边界

本模板刻意保留零依赖单文件体验，以下生产治理能力需按业务规模补齐：

- 向量索引升级为 PostgreSQL `pgvector`（HNSW）配合全文倒排索引，替代内存遍历计算；
- 复杂文档解析需补 PDF 表格与版面坐标保留，以及文档删改时的增量内容哈希失效；
- 检索结果进生成前可引入 Cross-Encoder 重排（附超时自动降级）与句级原文核引校验。

延伸完整企业级实现参考：[企业级 AI 知识库平台 AnchorKB](https://ai.codenice.cn/courses/anchorkb?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
