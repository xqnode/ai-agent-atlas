# 4 段可直接复制的生产防坑代码

[返回仓库首页](../README.md)

从真实高星开源项目 PR 修复中提炼出的最小防坑封装，每段核心逻辑控制在 50 行左右、零第三方依赖，可以直接复制到你的 Python 项目里，或直接运行脚本查看自检结果。

| 文件 | 解决什么线上事故 | 真实上游修复参考 | 直接运行自检 |
| :--- | :--- | :--- | :--- |
| [sse_cancel_and_truncation.py](sse_cancel_and_truncation.py) | 客户端点「停止生成」后上游流仍在空跑；或输出达到 `max_tokens` 截断却被当成正常结束 | [HKUDS/LightRAG #5196](https://github.com/HKUDS/LightRAG/pull/5196) · [#5251](https://github.com/HKUDS/LightRAG/pull/5251) · [TanStack/ai #2492](https://github.com/TanStack/ai/pull/2492) | `python snippets/sse_cancel_and_truncation.py` |
| [tool_idempotency_guard.py](tool_idempotency_guard.py) | 同一轮收到重复结束信号导致工具执行两次；或重试导致业务写入重复扣减 | [vercel/ai #26514](https://github.com/vercel/ai/pull/26514) | `python snippets/tool_idempotency_guard.py` |
| [prompt_cache_budget.py](prompt_cache_budget.py) | 系统提示、多块消息和工具定义叠加导致缓存断点超过 4 个上限，请求报 HTTP 400 | [bytedance/deer-flow #2448](https://github.com/bytedance/deer-flow/issues/2448) · [#2449](https://github.com/bytedance/deer-flow/pull/2449) | `python snippets/prompt_cache_budget.py` |
| [context_hysteresis_compact.py](context_hysteresis_compact.py) | `messages[-10:]` 切散工具调用配对报 400，或滑动窗口每轮左移导致 KV 缓存命中崩塌 | [vercel/eve #8244](https://github.com/vercel/eve/pull/8244) · [vllm #66683](https://github.com/vllm-project/vllm/pull/66683) | `python snippets/context_hysteresis_compact.py` |

想看这些上游故障的原版源码复现实验与互动演示，可另看姊妹仓库 [xqnode/awesome-ai-bugs](https://github.com/xqnode/awesome-ai-bugs)。
