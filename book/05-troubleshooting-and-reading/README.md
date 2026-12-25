# 第五卷 · 生产排障与前沿导读

[返回全书地图](../README.md)

上生产之前逐项对照工程底线，出故障之后按症状快速定位根因——这一卷把一线真实踩过的线上坑和开源上游 PR 修复沉淀成团队可直接复用的排障入口。

## 上线前 12 模块工程底线核对清单

<p align="center">
  <img src="../../diagrams/system-design-12-modules/15.png" width="560" alt="上线前 12 模块工程底线核对清单">
</p>

## 已有真实开源 PR 防坑代码（可直接复制与自检）

| 线上典型故障症状 | 第一排查方向 | 可复制防坑代码与真实上游出处 |
| :--- | :--- | :--- |
| 前端点「停止生成」后，后端和上游模型流仍在空跑扣费 | 检查 `finally` 是否被取消信号打断、上游异步流是否通过 `asyncio.shield` 安全 `aclose()` | [sse_cancel_and_truncation.py](../../snippets/sse_cancel_and_truncation.py)（LightRAG `#5196` / TanStack/ai `#2492`） |
| 回答触及 `max_tokens` 被腰斩，下游却误判成正常 `stop` | 检查流式消费端是否因 `if not chunk: continue` 吞掉了携带 `finish_reason` 的尾包 | [sse_cancel_and_truncation.py](../../snippets/sse_cancel_and_truncation.py)（LightRAG `#5251` / `#5252`） |
| 同一轮收到重复结束事件或网络重试，工具被执行两次 | 检查工具执行前是否按 `(call_id / idempotency_key)` 与参数摘要加唯一锁 | [tool_idempotency_guard.py](../../snippets/tool_idempotency_guard.py)（vercel/ai `#26514`） |
| 系统提示、消息块与工具定义叠加后，接口直接报 HTTP 400 | 检查显式 Prompt Cache 断点总数是否超出服务商上限，在出站前做断点预算裁剪 | [prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)（DeerFlow `#2448` / `#2449`） |

更多上游故障原版复现实验与交互演示见姊妹仓：[xqnode/awesome-ai-bugs](https://github.com/xqnode/awesome-ai-bugs)。

> [!TIP]
> 完整版《Agent 上线必防 6 大事故全景》《按症状速查生产故障排障手册（16～20 条）》与《工业级 Agent 工程经典导读》将按路线图于后续版本补齐。

---

上一卷：[第四卷 · 运行、治理与离线评测层](../04-runtime-and-evals/README.md) · 下一卷：[第六卷 · 求职、简历与面试通关](../06-career-and-interview/README.md)
