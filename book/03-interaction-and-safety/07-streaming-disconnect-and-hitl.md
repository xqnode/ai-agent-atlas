# 第 07 章：Streaming 流式断连止损与人工审批（HITL）

[返回第三卷导览](README.md) · [手机端：流式与审批架构速览](../../diagrams/system-design-12-modules/09.png) · [图鉴：SSE 断连 PR 实证 6 图](../../diagrams/sse-disconnect-prs/README.md) · [模板 02：HITL 审批可跑项目](../../starters/02-agent-hitl-idempotent/README.md) · [源码：流式止损封装](../../snippets/sse_cancel_and_truncation.py) · [源码：HITL 检查点守卫](../../snippets/hitl_approval_checkpoint_guard.py)

LiteLLM、Dify 和 Vercel AI SDK 都修过同一类流式故障：推理模型在首字到达前几十秒零字节输出，负载均衡或反向代理的读空闲超时直接把连接掐断。前端用 `fetch POST` 消费流，断了之后不会像 `EventSource` 那样自己重连，长任务就这么半路报废。

另一边，LightRAG、LiteLLM、TanStack AI 与 CowAgent 的线上事故出在关流和截断上。用户点下停止或切走会话后，网关没有立刻取消挂起中的上游读任务，甚至连 `finally` 里的异步关流也被取消信号打断。模型写到 `max_tokens` 上限截断时，下游一段空块过滤或末尾纯用量包，就能把 `length` 抹成正常 `stop`，残缺正文顺势混进缓存和摘要。

高危写操作的审批同样容易翻车。LangGraph、OpenAI Agents SDK 与 PydanticAI 的修复记录里，并行中断逐个恢复时已答复的兄弟节点会重跑一遍写操作，挂起期误触历史压缩会把待审批的工具调用切碎。Vercel AI SDK 还出现过同一轮收到重复结束信号、导致队列里的工具执行两遍的情况（具体上游直链见后文各节）。

这些故障拆到底并不复杂。流式这边缺静默保活、前端到上游的取消联动，以及能顶住尾包覆写的截断锁存。写操作那边则缺代码层的暂停检查点、恢复前对业务现场的二次核对，还有把幂等校验和业务写入绑在一起的数据库事务。

本章依次拆解这三块工程防线：先定清楚 SSE 与 WebSocket 的选型边界和 `fetch POST` 的保活重连机制，接着打通三层断连止损与 `max_tokens` 截断识别，最后落到持久化 HITL 审批与单事务幂等落库。

## SSE 与 WebSocket 选型边界、fetch POST 断连真相与保活重连

大模型对话接口动辄生成十几秒，流式输出能把用户感知的首字延迟压到亚秒级。工程上最常出现的两个选型偏差，一是聊天场景盲目上 WebSocket 增加有状态网关负担，二是把浏览器原生 `EventSource` 的自动重连当成 `fetch POST` 流自带的能力。

<p align="center">
  <img src="assets/19-sse-vs-ws-and-heartbeat-reconnect.png" width="760" alt="SSE（fetch POST）vs WebSocket 选型与静默保活重连架构">
</p>

先按真实通信方向划清协议边界，不为一个单向文本推送场景背上有状态长连接的运维成本：

| 对比维度 | SSE（Server-Sent Events） | WebSocket |
| :--- | :--- | :--- |
| **通信方向** | 服务端到客户端单向推送 | 双向全双工实时收发 |
| **典型 Agent 场景** | 对话逐字输出、工具进度、审批卡片推送 | 实时语音对讲、双向打断、多人高频协同 |
| **基础设施兼容** | 标准 HTTP/1.1 或 H2，天然穿透网关、鉴权与均衡 | 需维护长连接、心跳与重连；若会话状态仅存于实例内存，重连还需亲和或共享存储 |
| **大模型常见消费方式** | `fetch POST` 读取 `ReadableStream` | 持久全双工帧通道 |
| **自动重连真相** | **仅 `EventSource(GET)` 自带自动重连**；`fetch POST` 默认零重连 | 默认零重连，须客户端自建退避与状态同步 |

把 `EventSource` 和 `fetch POST` 混为一谈，线上必然掉进无重连深坑。浏览器原生 `EventSource` 只支持 `GET` 请求，无法携带大段对话历史 JSON 请求体，也无法按标准方式附加 `Authorization` 请求头。大模型接口实际普遍使用 `fetch POST` 发送请求并手动解析 `text/event-stream` 响应流。一旦连接因代理读超时或移动网络抖动断开，`fetch` 只会抛出网络异常或提前结束读取，不会自动携带 `Last-Event-ID` 重连。

要让 `fetch POST` 流在长推理和排队场景下稳住不断线，必须沿反向代理、网关和客户端补齐四道真实上游验证过的防线：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **静默推理期被代理读空闲掐断**<br>[BerriAI/litellm PR #37322](https://github.com/BerriAI/litellm/pull/37322)（关 [#34819](https://github.com/BerriAI/litellm/issues/34819)）· [langgenius/dify PR #47420](https://github.com/langgenius/dify/pull/47420)（关 [#47222](https://github.com/langgenius/dify/issues/47222)） | 推理模型在首字到达前数十秒零字节输出，AWS ALB 与 Nginx 默认 60 秒读空闲超时直接切断健康流（上游超时表现为首包前 504 或中途 EOF，客户端提前断开则记为 499）；透传路由与代理缓冲未关会进一步放大卡顿 | Nginx 直接配置 `proxy_buffering off`（或由上游返回 `X-Accel-Buffering: no` 与 `Cache-Control: no-cache` 并确认代理未忽略），网关在静默期提前打开 SSE 响应，按间隔在完整帧边界发送标准注释行（如 `: ping\n\n` 或 `: keepalive\n\n`） |
| **跨协议路由错发 JSON 心跳撑爆客户端**<br>[Wei-Shaw/sub2api PR #9673](https://github.com/Wei-Shaw/sub2api/pull/9673)（关 [#7946](https://github.com/Wei-Shaw/sub2api/issues/7946)） | 并发排队等待期向 OpenAI 兼容路由写出了 Anthropic 格式的 `data: {"type":"ping"}`，严格 OpenAI 客户端解析直接崩溃 | 按入站协议路由选择心跳格式：OpenAI 兼容路径一律发 SSE 注释行，不把私有协议事件混进标准流 |
| **中转包装心跳与心跳误提交首包**<br>[CherryHQ/cherry-studio PR #27656](https://github.com/CherryHQ/cherry-studio/pull/27656) · [lidge-jun/opencodex PR #9932](https://github.com/lidge-jun/opencodex/pull/9932)（关 [#9927](https://github.com/lidge-jun/opencodex/issues/9927)） | 部分中转把注释心跳包成 `data: : keepalive` 导致 JSON 解析报错；另有预检逻辑把 `{"type":"keepalive"}` 误当成有效输出提交，挡住了后续 502 切备 | 解析器同时忽略裸 `: keepalive`、`data: : keepalive` 与窄格式单键 `{"type":"keepalive"}`；心跳绝不置 `first_content_emitted`，绝不重置 TTFT 与内容空闲超时 |
| **长任务断流无续传与退避计时器泄漏**<br>[vercel/ai PR #26512](https://github.com/vercel/ai/pull/26512)（关 [#26496](https://github.com/vercel/ai/issues/26496)） | 长连接在 2 分钟处遇到提前 EOF 或读取失败时从未重连；手动补重连若未清退避定时器，取消后会继续重发请求 | 仅对有效内容帧递增单调 `event_id`；真正的断流续传须配合稳定任务 ID 与可回放事件存储，客户端带 `last_event_id` 退避续读、只缓冲完整帧防重放，收到 `abort` 立刻清退避计时器 |

> 边界提示：客户端收到 `: keepalive` 只能证明网关到浏览器之间的 TCP 通道还活着，绝不代表上游模型仍在健康吐字。业务层必须维护独立的内容空闲超时（`idle_content_timeout`），收到心跳绝不顺延这条截止线。

## 三层流式断连止损与 max_tokens 静默截断识别

用户点下「停止生成」、切换对话窗口或直接关掉浏览器标签页后，如果取消信号在任何一层掉链子，上游模型就会继续把剩余几千个 Token 算完并计费，同时占死网关并发槽位。另一端，模型达到 `max_tokens` 输出上限被腰斩时，只要流式适配层或消费端少了一步判断，半截残缺回答就会被当成正常 `stop` 写进缓存或业务库。

<p align="center">
  <img src="assets/20-three-layer-disconnect-and-truncation-guard.png" width="760" alt="三层流式断连止损链路与 max_tokens 静默截断单调锁存">
</p>

完整止损必须把**客户端、服务端网关、上游调用层**三层全部串紧，同时补齐**跨厂商截断单调锁存**（开源 PR 源码复盘见 [SSE 断连实证图鉴](../../diagrams/sse-disconnect-prs/README.md)）：

| 层次 / 故障现场 | 真实上游修复与根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **客户端销毁挂死与切会话未停旧流**<br>[TanStack/ai PR #2492](https://github.com/TanStack/ai/pull/2492) · [vercel/ai PR #20654](https://github.com/vercel/ai/pull/20654)（关 [#13304](https://github.com/vercel/ai/issues/13304)）· [#26571](https://github.com/vercel/ai/pull/26571)（关 [#25875](https://github.com/vercel/ai/issues/25875)） | 订阅 SSE 漏传 `AbortSignal`，JS 异步生成器的 `stream.return()` 排在挂起的 `reader.read()` 后面永久卡死；React 切换 `useChat({ id })` 未调用旧实例 `stop()`；工作流封装层未透传 `abortSignal` | 严格按「置销毁态 → `controller.abort()` 拆断挂起读 → `await stream.return()`」顺序拆卸；切会话或卸载组件立刻停旧流，并把 `abortSignal` 一路透传到底层请求 |
| **服务端关流被二次取消打断**<br>[HKUDS/LightRAG PR #5196](https://github.com/HKUDS/LightRAG/pull/5196) | FastAPI 默认 `StreamingResponse` 在 ASGI 2.3/2.4 下存在背压挂起、异常跳过关闭与 AnyIO 电平取消穿透上游 `finally` 三条漏关路径，受阻的异步 `aclose()` 会被再次取消 | 外层套屏蔽取消作用域（或 `asyncio.wait` 保护环）确保异步 `aclose()` 跑完，用幂等 `OnceAsyncCloser` 锁死只关一次，同时**绝不吞掉外部 `asyncio.CancelledError`** |
| **首包前断连空跑、漏记账与伪造 stop**<br>[BerriAI/litellm PR #51768](https://github.com/BerriAI/litellm/pull/51768)（关 [#51393](https://github.com/BerriAI/litellm/issues/51393)）· [#58209](https://github.com/BerriAI/litellm/pull/58209) · [#56957](https://github.com/BerriAI/litellm/pull/56957)（关 [#56851](https://github.com/BerriAI/litellm/issues/56851)）· [#52088](https://github.com/BerriAI/litellm/pull/52088)（关 [#51978](https://github.com/BerriAI/litellm/issues/51978)） | 客户端在首字到达前断开时，网关继续等下一块到达才关流，白占 GPU 与 API 槽位；另有两个隐蔽账务坑：请求已发往上游后首包前断开漏写提示词账单，中段断开则把残流错记成正常 `stop` | 把上游拉取放进可取消 `read_task`，断连时立刻先取消读任务再关流（若下游写阻塞导致生成器停在 `yield`，响应发送层亦须同步取消消费任务并关闭生成器）；请求已发往上游时照常落提示词账单，终态显式标 `client_disconnected` 禁伪造 `stop` |
| **上游调用层漏关句柄与 `[DONE]` 死等**<br>[zhayujie/CowAgent PR #4352](https://github.com/zhayujie/CowAgent/pull/4352) · [#4379](https://github.com/zhayujie/CowAgent/pull/4379) | `requests.post(stream=True)` 在非 200、重试、提前 `break` 等六路退出中漏关连接；另一处把 `line[6:].strip() == "[DONE]"` 写进 `continue` 分支，导致长连接尾随保活死等 | `stream=True` 全退出路径收口到统一 `finally: resp.close()`，异步消费提前 `break` 必套 `contextlib.aclosing()`；解析层命中 `data: [DONE]` 立刻 `break` 止读 |
| **`max_tokens` 截断被空块或尾包清零**<br>[HKUDS/LightRAG PR #5251](https://github.com/HKUDS/LightRAG/pull/5251) · [#5252](https://github.com/HKUDS/LightRAG/pull/5252) · [browser-use PR #6808](https://github.com/browser-use/browser-use/pull/6808)（关 [#6702](https://github.com/browser-use/browser-use/issues/6702)）· [semantic-router PR #9055](https://github.com/vllm-project/semantic-router/pull/9055)（关 [#8990](https://github.com/vllm-project/semantic-router/issues/8990)）· [BerriAI/litellm PR #60612](https://github.com/BerriAI/litellm/pull/60612) | 消费端用 `if not chunk: continue` 过滤空文本尾包吞掉截断信号；Gemini 末尾纯用量包覆写前序 `MAX_TOKENS`；多路聚合硬写 `stop` 或漏映射 `schema_enforcement_failed`；压缩环节直接复用了截断摘要 | 用结构化 `StreamEvent` 替代裸字符串；把各厂商长度与 Schema 超限原因统一归一为 `length` 并**单调锁存**（永不被尾包降级）；缓存与上下文摘要入口用 `is_cacheable_stream_outcome()` 硬拦截非 `stop`/`tool_calls` 终态 |

下面这段示例直接调用配套零依赖封装，验证首包前断连秒停上游读任务并保留提示词计费、Gemini 尾包无法清零 `length` 锁存，以及 `[DONE]` 立即止读（静默保活不重置内容超时等完整反例见 `tests/test_all.py`）：

```python
import asyncio, sys
sys.path.insert(0, "snippets")  # 加载零依赖 SSE 断连止损、保活与截断锁存封装
from sse_cancel_and_truncation import (
    StreamEvent, StreamOutcomeAudit, parse_sse_wire_lines, relay_sse_with_heartbeat_and_cancel,
)

async def run_stream_guard_demo() -> None:
    # 1. 首包前客户端断开：立即取消挂起读任务并唯一关闭上游，保留提示词账单且不伪造 stop
    disconnect, parked = asyncio.Event(), asyncio.Event()

    async def slow_upstream():
        parked.set()
        await asyncio.sleep(10.0)
        yield StreamEvent(delta="不会发出", done=True, finish_reason="stop")

    audit_disc = StreamOutcomeAudit()
    async def hang_up():
        await parked.wait()
        disconnect.set()

    t = asyncio.create_task(hang_up())
    frames = [f async for f in relay_sse_with_heartbeat_and_cancel(slow_upstream(), disconnect_event=disconnect, audit=audit_disc)]
    await t
    assert frames == [] and audit_disc.upstream_read_cancelled and audit_disc.upstream_closed_count == 1
    assert audit_disc.finish_reason == "client_disconnected" and audit_disc.should_bill_prompt and (not audit_disc.cacheable)

    # 2. Gemini 风格尾包覆盖防线：先命中 MAX_TOKENS，再收到纯用量尾包，单调锁存 length 禁缓存
    async def trailing_usage_stream():
        yield StreamEvent(delta="已核对订单 42")
        yield StreamEvent(delta="", done=False, finish_reason="MAX_TOKENS")
        yield StreamEvent(delta="", done=True, finish_reason="stop", usage={"output_tokens": 512})

    audit_trunc = StreamOutcomeAudit()
    out = [f async for f in relay_sse_with_heartbeat_and_cancel(trailing_usage_stream(), start_event_id=10, audit=audit_trunc)]
    assert out[-1].finish_reason == "length" and audit_trunc.last_event_id == "12" and (not audit_trunc.cacheable)

    # 3. 兼容约定包装心跳且按 WHATWG 完整帧遇 [DONE] 立刻 break，绝不继续消费尾随心跳行（CowAgent #4379）
    parsed = list(parse_sse_wire_lines([": keepalive\n", "data: : keepalive\n\n", "data: [DONE]\n\n", ": never-read\n"]))
    assert [p.kind for p in parsed] == ["keepalive", "keepalive", "done"]

asyncio.run(run_stream_guard_demo())
```

> 完整生产版见 [snippets/sse_cancel_and_truncation.py](../../snippets/sse_cancel_and_truncation.py)。代码补齐了 `LLM_*` 运行配置加载、`OnceAsyncCloser` 防重关与防同任务重入、防 `generator already running` 竞态清理顺序、显式 `error` 事件强制否决缓存、零正文截断识别（`empty_truncated`）与单调 `event_id` 游标编号基础能力（完整断流续传还须配合稳定任务 ID 与可回放事件存储，并区分「用户点停止取消上游」与「网络抖动保留任务回放」）。运行 `python snippets/sse_cancel_and_truncation.py` 可直接自检。

## 代码层暂停审批、过期证据复核与单事务幂等落库

只要 Agent 拿到了创建采购单、退款、改价、删数据等写操作工具，**绝对不能把安全押在系统提示词的一句「执行前请先询问用户」上**。间接提示词注入、上下文遗忘或模型幻觉随时都能绕过软提示。真正扛得住生产事故的方案，是把人工审批做成代码层强制暂停的状态机检查点，并在恢复提交时同时锁死「现场证据未变」与「单事务严格执行一次」。

<p align="center">
  <img src="assets/21-hitl-interrupt-stale-evidence-and-idempotency.png" width="760" alt="HITL 代码层暂停审批、过期证据复核与单事务幂等落库">
</p>

把 HITL（Human-in-the-Loop）真正搬上生产后，开源社区踩出的高频深坑集中在下面五个边界：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **并行中断恢复时重复执行已完成兄弟节点**<br>[langchain-ai/langgraph PR #9315](https://github.com/langchain-ai/langgraph/pull/9315)（关 [#9106](https://github.com/langchain-ai/langgraph/issues/9106)）· [#10088](https://github.com/langchain-ai/langgraph/pull/10088) | 子图同时暂停在多个审批点，逐个恢复时已答复节点重新跑过 `interrupt()` 后的业务写入；子图并发排空还可能绕过静态审批断点 | 已进入 `committed` 终态的审批点再次触达只回放原结果，绝不重跑副作用；写库层同步配合唯一幂等账本兜底 |
| **多中断误收标量恢复与状态错报待审**<br>[langchain-ai/langgraph PR #9103](https://github.com/langchain-ai/langgraph/pull/9103)（关 [#6956](https://github.com/langchain-ai/langgraph/issues/6956) / [#8579](https://github.com/langchain-ai/langgraph/issues/8579)）· [#9406](https://github.com/langchain-ai/langgraph/pull/9406)（关 [#8218](https://github.com/langchain-ai/langgraph/issues/8218)） | `get_state()` 仍把已答复审批报成待审，还允许用单个布尔值恢复多个中断；工具内抛出 `GraphInterrupt` 被当成 `tool-error` 压平丢结构 | 恢复接口拒绝裸标量布尔值，强制按 `{approval_id: Decision}` 显式绑定；暂停信号走独立 `approval_interrupt` 事件，绝不伪装成工具失败 |
| **挂起期压缩切坏审批与恢复重放旧结果**<br>[openai/openai-agents-python PR #7023](https://github.com/openai/openai-agents-python/pull/7023)（关 [#7022](https://github.com/openai/openai-agents-python/issues/7022)）· [#6862](https://github.com/openai/openai-agents-python/pull/6862)（关 [#6843](https://github.com/openai/openai-agents-python/issues/6843)） | 存在未答复的 `function_call` 或托管审批请求时执行强制压缩，拆散调用配对；恢复后续轮次还重复重放了已投递的审批结果 | 只要存在 `waiting_approval` 检查点，`can_compact_history()` 必须返回 `False` 阻断压缩；已回传模型的终态结果记录摘要并标记 `delivered=1` 防止重放 |
| **分支丢失待审、审批绕预算与状态放内存**<br>[pydantic/pydantic-ai PR #18518](https://github.com/pydantic/pydantic-ai/pull/18518)（关 [#14804](https://github.com/pydantic/pydantic-ai/issues/14804)）· [#19723](https://github.com/pydantic/pydantic-ai/pull/19723)（关 [#17401](https://github.com/pydantic/pydantic-ai/issues/17401)）· [#18446](https://github.com/pydantic/pydantic-ai/pull/18446)（关 [#18129](https://github.com/pydantic/pydantic-ai/issues/18129)）· [#17176](https://github.com/pydantic/pydantic-ai/pull/17176) | 切换对话分支再切回时丢失待审批请求；内联批准的延迟工具漏扣 `tool_calls_limit` 预算；验证状态放在进程内存导致恢复重问且缺审计记录 | 检查点按 `(thread_id, branch_id)` 持久化，审批通过时在事务内原子扣减会话预算（驳回不扣），校验人工角色与申请/审批分离，全程落审计轨迹 |
| **重复结束信号与重试导致写库两遍**<br>[vercel/ai PR #26514](https://github.com/vercel/ai/pull/26514) | 同一轮流式输出收到重复 `finish` 事件时，未原子清空待执行队列，同一批写操作工具被分发执行两次 | 内存批分发用 `drain_pending()` 原子弹出清空队列；落库层在同一个写事务内校验 `idempotency_key` 唯一约束、工具名与 `payload_hash` |

这套机制里有两道最容易被漏掉的业务安全闸门，上线前务必逐行核对：

1. **审批前后过期证据复核（Stale Evidence Guard）**：人工点下「同意」可能发生在 2 小时后。挂起期间商品库存、合同单价、账户余额或收款人状态随时可能已被其他系统改过。暂停落检查点时必须冻结证据快照（业务版本号 + 关键字段 SHA-256 摘要），恢复执行时在写事务锁内重新查库核对。只要版本号或任一关键字段摘要发生漂移，立刻把检查点转入 `aborted_stale` 并保持业务表 0 写入，提示操作人基于最新现场重新发起审批。
2. **单事务幂等落库与外部副作用边界**：数据库内写操作（扣库存、建订单、记退款流水）必须把「查幂等账本、校验 `payload_hash`、业务表更新、写幂等账本、更新终态」放进**同一个事务**，且回调只能使用受限事务句柄（禁止手动 `commit()` / `with conn:` 提前提交破坏回滚）。多条审批同时恢复时，每条审批按独立写事务逐项提交；审批结果回传模型后至本地标 `delivered=1` 间属至少一次语义，接收端按 `approval_id` 去重。单机演示用 SQLite `BEGIN IMMEDIATE`，多副本生产换 PostgreSQL `SELECT ... FOR UPDATE` 行锁与唯一约束。调用外部支付或退款 HTTP 接口时，内存锁无法判定远程 `TimeoutError` 是否已扣款。正确做法是先在本地单事务写入事务发件箱（Transactional Outbox），再由后台 Worker 携带同一 `idempotency_key` 发起外呼并反查对账。

下面这段示例同时串起批内队列原子弹出（防重复 `finish`）、暂停阻断压缩、多审批显式绑定防兄弟重跑，以及挂起期间金额漂移的过期证据拦截：

```python
import sqlite3, sys
sys.path.insert(0, "snippets")  # 加载 HITL 检查点守卫与工具队列防重封装
from hitl_approval_checkpoint_guard import (
    ApprovalDecision, ApprovalRequest, EvidenceSnapshot, HitlApprovalCheckpointGuard,
)
from tool_idempotency_guard import ToolIdempotencyGuard

# 1. 流式批内防重复 finish 事件：原子取出清空待分发队列，二次 finish 不再重发（vercel/ai #26514）
queue_guard = ToolIdempotencyGuard()
queue_guard.enqueue({"id": "call-1", "name": "issue_refund"})
assert len(queue_guard.drain_pending()) == 1 and queue_guard.drain_pending() == []

# 2. 代码层暂停检查点：落库挂起、不误报 tool-error、待审批期间阻断历史压缩
guard = HitlApprovalCheckpointGuard(max_approved_calls=2, require_distinct_approver=True)
guard.conn.execute("CREATE TABLE refunds (rid TEXT PRIMARY KEY, oid TEXT, amount INTEGER)")
live = {"ver": 1, "amount": 19900}
snap = EvidenceSnapshot(version=1, fields={"amount": 19900})
pause = guard.pause_for_approvals("thr-9", [
    ApprovalRequest("apr-1", "issue_refund", {"oid": "O1", "amount": 19900}, "rf:O1", snap, "alice"),
    ApprovalRequest("apr-2", "issue_refund", {"oid": "O2", "amount": 9900}, "rf:O2", snap, "alice"),
])
assert (not pause.is_tool_error) and (not guard.can_compact_history("thr-9"))

def verify_live(_cp: dict, _conn) -> EvidenceSnapshot:
    return EvidenceSnapshot(version=live["ver"], fields={"amount": live["amount"]})

def commit_refund(conn, payload: dict, key: str) -> dict:
    conn.execute("INSERT INTO refunds (rid, oid, amount) VALUES (?, ?, ?)", (key, payload["oid"], payload["amount"]))
    return {"refund_id": key}

# 3. 显式按 approval_id 批准 apr-1；再次附带 apr-1 只回放不重跑；挂起期金额漂移拦下 apr-2
r1 = guard.resume_approvals("thr-9", {"apr-1": ApprovalDecision("apr-1", True, approver_id="bob")}, evidence_verifier=verify_live, transactional_executor=commit_refund)[0]
live["amount"] = 25900  # 外部修改了应退金额，现场证据已过期
r_pair = guard.resume_approvals(
    "thr-9",
    {"apr-1": ApprovalDecision("apr-1", True, approver_id="bob"), "apr-2": ApprovalDecision("apr-2", True, approver_id="bob")},
    evidence_verifier=verify_live,
    transactional_executor=commit_refund,
)
assert r1.status == "committed" and r_pair[0].replayed and r_pair[1].status == "aborted_stale"
assert guard.conn.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 1 and guard.can_compact_history("thr-9")
guard.close()
```

> 配套可执行代码分为三层互补。通用持久化 HITL 守卫见 [snippets/hitl_approval_checkpoint_guard.py](../../snippets/hitl_approval_checkpoint_guard.py)。流式队列原子弹出与进程内防重见 [snippets/tool_idempotency_guard.py](../../snippets/tool_idempotency_guard.py)。完整业务演示（含 8 线程并发提交防重）直接运行 `python starters/02-agent-hitl-idempotent/demo.py`（见 [模板 02 说明](../../starters/02-agent-hitl-idempotent/README.md)），跨连接文件库并发竞争等反例回归见 `tests/test_all.py`。

## 流式与审批线上按症状排障

线上流式输出或高危人工审批发生异常时，按现象直接定位第一排查落点：

| 线上症状 | 第一排查落点 | 重点检查项 |
| :--- | :--- | :--- |
| **流式接口等十几秒后一次性整段吐出，或静默 60 秒后报 504、中途 EOF 或日志现 499** | 查反向代理配置、响应头与网关静默心跳日志 | Nginx 是否配了 `proxy_buffering off`（或上游返回 `X-Accel-Buffering: no` 且代理未忽略，见 `dify #47420`）；静默期是否定时输出 SSE 注释心跳（`: ping\n\n` 或 `: keepalive\n\n`，见 `litellm #37322`）；OpenAI 路由是否错发了 Anthropic JSON ping（`sub2api #9673`） |
| **前端点停止或切会话后，模型账单仍在涨且并发槽位不降** | 查客户端 `AbortController`、网关断连清理与上游连接池 | 前端销毁是否先 `abort()` 再 `stream.return()`（`TanStack/ai #2492`），切会话是否调用 `stop()`（`vercel/ai #20654`）；服务端是否立刻取消挂起中的 `read_task`（`litellm #58209`）并在防二次取消保护下 `aclose()`（`LightRAG #5196`） |
| **回答写到一半截断，缓存与前端却显示正常完成** | 查上游原始尾包、`finish_reason` 传递链与缓存准入逻辑 | 消费端是否用 `if not chunk: continue` 过滤了空正文尾包（`LightRAG #5251`）；Gemini 纯用量尾包是否覆写了 `MAX_TOKENS`（`#5252`）；多路聚合或压缩是否忽略了 `length`（`semantic-router #9055` / `browser-use #6808`） |
| **人工审批通过一次，数据库却出现两笔订单或重复扣款** | 查流式事件日志、并行中断恢复逻辑与数据库唯一约束 | 重复 `finish` 事件前是否原子清空了队列（`vercel/ai #26514`）；并行中断恢复是否重跑了已答复兄弟节点（`langgraph #9315`）；幂等键校验与业务写库是否拆成了两个事务，或缺失数据库唯一约束与行锁 |
| **审批恢复报错、按旧价格错单，或压缩后上下文报 400** | 查检查点表、证据快照字段与历史压缩门禁 | 暂停检查点是否漏记证据版本号或关键字段摘要；恢复时是否在写事务内复核实时现场；有 `waiting_approval` 检查点时是否误触发了历史压缩（`openai-agents-python #7023`）；分支切换是否丢掉了待审记录（`pydantic-ai #18518`） |

## 面试深挖与上线核对

### 1. 大模型对话普遍用 SSE 而不是 WebSocket，如果用 `fetch POST` 消费 SSE，断连后会自动重连吗？长推理静默期怎么防代理掐断？

单向推送文本和进度优先选 SSE；只有在实时语音对讲或需要高频双向打断时，才值得上 WebSocket。自动断线重连和自动带 `Last-Event-ID` 只是浏览器原生 `EventSource(GET)` 的特性，大模型常用的 `fetch POST` 流**断了之后不会自己重连**。

- **服务端保活与去缓冲**：Nginx 配置 `proxy_buffering off`，或由上游返回 `X-Accel-Buffering: no` 与 `Cache-Control: no-cache` 并确认代理未忽略（对照 `dify #47420`）。模型推理或排队静默期间，网关提前打开 SSE 响应并按间隔在帧边界发一行标准 SSE 注释（如 `: ping\n\n` 或 `: keepalive\n\n`）保住连接（对照 `litellm #37322`），不要往 OpenAI 兼容路由里混发私有 JSON ping（对照 `sub2api #9673`）。
- **心跳与内容解耦**：解析器要同时跳过裸注释和包装心跳（对照 `cherry-studio #27656`）。心跳包既不递增有效帧编号，也不算作首包到达，更不能顺延内容空闲超时（对照 `opencodex #9932`）。
- **显式游标续传**：给每条有效内容帧分配单调 `event_id`。要实现真正的断流续传（而非从头重跑拼接脏回答），服务端需为后台生成任务分配稳定任务 ID 并保留可回放事件存储，客户端断流后带 `last_event_id` 退避续读、只缓冲完整帧防重放，收到 `abort` 时把待触发退避计时器一起清掉（对照 `vercel/ai #26512`）。

### 2. 用户点「停止生成」或直接关掉页面，怎么保证上游模型立刻止损？如果回答触及 `max_tokens` 被截断，下游为什么常误判成正常结束？

断连止损必须把前端、网关和上游调用层串起来，哪一层漏了上游都会继续空跑；防截断误判则要把各家模型的长度上限统一转成 `length` 并单调锁住。

- **三层断连止损**：前端拆卸流时先调 `abort()` 拆断挂起的读取，再调 `stream.return()`，切换会话时顺手停掉旧流（对照 `TanStack/ai #2492` / `vercel/ai #20654`）。服务端感知断连后立刻取消挂起中的上游读任务，再在屏蔽二次取消的保护环里执行一次 `aclose()`，并且绝不吞掉外部 `CancelledError`（下游写阻塞时响应层亦须同步取消消费任务）。请求已发往上游但首包前断连的，按实际发送记录提示词账单并标成 `client_disconnected`（对照 `LightRAG #5196` / `litellm #51768` / `#52088`）。调用层不论正常结束、非 200 还是提前 `break` 都要收口到 `finally` 关句柄，看到 `data: [DONE]` 立刻 `break` 退出（对照 `CowAgent #4352` / `#4379`）。
- **截断单调锁存**：下游顺手过滤空文本块，或者被 Gemini 末尾的纯用量包覆写状态，都会把 `length` 悄悄抹成 `stop`（对照 `LightRAG #5251` / `#5252`）。把 `max_tokens`、`MAX_TOKENS`、`max_output_tokens` 与 `schema_enforcement_failed` 统一转成 `length` 并单调锁存，后续任何尾包都不能降级改回 `stop`，进缓存和上下文摘要前再核对终态（对照 `browser-use #6808`）。

### 3. 高危写操作（下单、扣库存、退款）如何设计人工审批，避免审批挂起几小时后按旧数据错写，或因网络重试重复执行？

高危写操作不能指望提示词叮嘱模型，必须落到代码里：读写账号分开，执行前落持久化检查点暂停，恢复时在同一个数据库事务里复核现场证据并走唯一幂等键。

- **代码层暂停与隔离**：查库工具只给只读账号。轮到下单、扣库存或退款时，先把冻结参数、业务版本号和关键字段的 SHA-256 摘要存进检查点表挂起，业务表这时保持 0 写入。暂停信号走独立的 `approval_interrupt` 事件不报成 `tool-error`，挂起期间同时阻断历史压缩（对照 `langgraph #9406` / `openai-agents-python #7023`）。
- **显式绑定与预算检查**：一次挂起多个审批点时，恢复接口只认 `{approval_id: Decision}` 映射，拒绝单个布尔值。核对审批人必须是有权限的人工角色且不能自己批自己。已经提交过的兄弟节点再次触发时只回放原结果，绝不再跑一遍写入，同时把通过的调用计入会话预算上限（对照 `langgraph #9103` / `#9315` / `pydantic-ai #19723`）。
- **单事务复核与防重**：在同一个写事务（SQLite `BEGIN IMMEDIATE` 或 PostgreSQL 行锁）内重查实时版本号与字段摘要，只要挂起期间现场有变化，直接转成 `aborted_stale` 停掉。现场未变则在同事务内核对 `idempotency_key` 唯一约束与 `payload_hash`，首次落业务表与幂等账本，网络重试只返回原单号（对照 `vercel/ai #26514` 与 [模板 02](../../starters/02-agent-hitl-idempotent/workflow.py)）。

### 上线前核对清单

- [ ] 聊天与 Agent 进度流按单向推送选用 SSE。Nginx 已配 `proxy_buffering off`（或上游返回 `X-Accel-Buffering: no` 且代理未忽略），网关在推理或排队静默期定时发 `: keepalive\n\n` 注释行，不往 OpenAI 路由混发私有 JSON ping。
- [ ] 客户端与网关解析器能忽略 `: keepalive`、`data: : keepalive` 和单键 `{"type":"keepalive"}`，心跳不提交首包也不重置内容超时。收到完整 `[DONE]` 帧立刻 `break` 停止读取，有效帧带单调 `event_id` 并配合任务事件存储实现断流续传（见 [sse_cancel_and_truncation.py](../../snippets/sse_cancel_and_truncation.py)）。
- [ ] 客户端、网关与上游调用层已打通断连取消。前端先 `abort()` 再 `return()` 并在切会话时停旧流；服务端立刻取消挂起读任务（含背压阻塞取消），在屏蔽二次取消的保护下关闭一次上游流且不吞 `CancelledError`，请求已发往上游且首包前断连时保留提示词账单并标记 `client_disconnected`。
- [ ] 各家模型的长度截断原因已统一转成 `length` 并单调锁存，不会被纯用量尾包或空块过滤清零。响应缓存和上下文摘要入口均接入 `is_cacheable_stream_outcome()`，拦住截断、断连和异常 EOF 的半截结果。
- [ ] 高危写操作实行只读/写入账号隔离和代码层持久化暂停，审批通过前业务表保持 0 写入。暂停信号发独立中断事件不报成 `tool-error`，挂起期间阻断历史压缩，检查点按 `(thread_id, branch_id)` 存储防止切分支丢失（见 [hitl_approval_checkpoint_guard.py](../../snippets/hitl_approval_checkpoint_guard.py)）。
- [ ] 审批恢复只接受 `{approval_id: Decision}` 显式映射，校验人工角色与申请/审批分离，已提交兄弟节点直接回放不重跑并核减预算。单事务内同时完成现场证据版本与摘要复核、幂等键唯一约束和 `payload_hash` 防篡改校验，流式批分发前用 `drain_pending()` 清空队列防重复 `finish` 事件（见 [tool_idempotency_guard.py](../../snippets/tool_idempotency_guard.py) 与 [模板 02](../../starters/02-agent-hitl-idempotent/README.md)）。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸完整企业级高危写操作审批与流式网关实战见 [智能供应链协同 Agent 平台](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=chapter07&utm_campaign=ai-agent-atlas) 与 [企业级 AI 网关 AegisGate](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=chapter07&utm_campaign=ai-agent-atlas)）。

继续阅读：[第三卷 · 交互、协议与执行安全层导览](README.md) · [上一章：Model Router 模型路由、结构化输出与容灾](../02-orchestration-and-model/06-model-router-structured-output-and-failover.md) · [下一章：Tools、MCP、Skills 与交互协议（A2A / AG-UI）](08-tools-mcp-skills-and-protocols.md) · [模板 02：HITL 审批与并发幂等演示](../../starters/02-agent-hitl-idempotent/README.md) · [高频面试 20 题速答](../../interview/top-20-questions.md)
