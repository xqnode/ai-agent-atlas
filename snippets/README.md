# 8 段可直接复制的生产防坑代码

[返回仓库首页](../README.md)

从真实高星开源项目 PR 修复与生产评测排障中提炼出的最小防坑封装，零第三方依赖，可以直接复制到你的 Python 项目里，或直接运行脚本查看自检结果。

| 文件 | 解决什么线上事故 | 真实上游修复与实证参考 | 直接运行自检 |
| :--- | :--- | :--- | :--- |
| [sse_cancel_and_truncation.py](sse_cancel_and_truncation.py) | 客户端点「停止生成」后上游流仍在空跑；或输出达到 `max_tokens` 截断却被当成正常结束 | [HKUDS/LightRAG #5196](https://github.com/HKUDS/LightRAG/pull/5196) · [#5251](https://github.com/HKUDS/LightRAG/pull/5251) · [TanStack/ai #2492](https://github.com/TanStack/ai/pull/2492) | `python snippets/sse_cancel_and_truncation.py` |
| [tool_idempotency_guard.py](tool_idempotency_guard.py) | 同一轮收到重复结束信号导致工具执行两次；或重试导致业务写入重复扣减 | [vercel/ai #26514](https://github.com/vercel/ai/pull/26514) | `python snippets/tool_idempotency_guard.py` |
| [prompt_cache_budget.py](prompt_cache_budget.py) | 系统提示、多块消息和工具定义叠加导致缓存断点超过 4 个上限，请求报 HTTP 400 | [bytedance/deer-flow #2448](https://github.com/bytedance/deer-flow/issues/2448) · [#2449](https://github.com/bytedance/deer-flow/pull/2449) | `python snippets/prompt_cache_budget.py` |
| [context_hysteresis_compact.py](context_hysteresis_compact.py) | `messages[-10:]` 切散工具调用配对报 400，或滑动窗口每轮左移导致 KV 缓存命中崩塌 | [vercel/eve #8244](https://github.com/vercel/eve/pull/8244) · [vllm #66683](https://github.com/vllm-project/vllm/pull/66683) | `python snippets/context_hysteresis_compact.py` |
| [rag_rrf_rerank_guard.py](rag_rrf_rerank_guard.py) | 无阈值 RRF 混入库外噪声、重排超 64 条上限报 400、或无界 logits 混拼破坏检索排序 | [infiniflow/ragflow #14084](https://github.com/infiniflow/ragflow/pull/14084) · [#15429](https://github.com/infiniflow/ragflow/pull/15429) · [#22865](https://github.com/infiniflow/ragflow/pull/22865) | `python snippets/rag_rrf_rerank_guard.py` |
| [rag_citation_verifier.py](rag_citation_verifier.py) | 文件名/版本号误分句、引用伪造/已删切片，或模型挂真角标篡改原文数字 | [第 02 章 · 企业级 RAG 架构与防错治理](../book/01-input-and-knowledge/02-enterprise-rag-and-grounding.md) | `python snippets/rag_citation_verifier.py` |
| [memory_consolidation_cas.py](memory_consolidation_cas.py) | 离线巩固慢任务覆写新版或复活已删记忆、外部不可信来源提权进顶层、未来失效事实双时间轴混淆、删档漏清衍生摘要 | [getzep/graphiti #2025](https://github.com/getzep/graphiti/pull/2025) · [#2030](https://github.com/getzep/graphiti/pull/2030) · [#2012](https://github.com/getzep/graphiti/issues/2012) / [#2175](https://github.com/getzep/graphiti/pull/2175) · [mem0ai/mem0 #4505](https://github.com/mem0ai/mem0/pull/4505) | `python snippets/memory_consolidation_cas.py` |
| [memory_poisoning_acl_guard.py](memory_poisoning_acl_guard.py) | 外部网页/工单借离线巩固两步提权投毒、共享 `filters` 跨用户串写、空白通配、过滤注入、UUID 越权与长会话挤爆槽位 | [mem0ai/mem0 #6797](https://github.com/mem0ai/mem0/pull/6797) · [#7581](https://github.com/mem0ai/mem0/pull/7581) · [#5981](https://github.com/mem0ai/mem0/pull/5981) · [getzep/graphiti #2178](https://github.com/getzep/graphiti/pull/2178) · [#2081](https://github.com/getzep/graphiti/pull/2081) · [mcp-memory-service #2372](https://github.com/doobidoo/mcp-memory-service/pull/2372) · [claude-mem #6699](https://github.com/thedotmack/claude-mem/pull/6699) · [zeroclaw #13276](https://github.com/zeroclaw-labs/zeroclaw/pull/13276) | `python snippets/memory_poisoning_acl_guard.py` |

想看这些上游故障的原版源码复现实验与互动演示，可另看姊妹仓库 [xqnode/awesome-ai-bugs](https://github.com/xqnode/awesome-ai-bugs)。
