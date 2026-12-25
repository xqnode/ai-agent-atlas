# 第 01 章：上下文工程与 KV Cache 缓存机制

[返回第一卷导览](README.md) · [手机端 8 张速查卡片画廊](../../diagrams/context-kv-cache/README.md) · [配套防坑代码：Prompt Cache 断点预算控制](../../snippets/prompt_cache_budget.py)

单轮问答一次请求只有几百个 Token，不涉及历史重复计算。换成无状态多轮 Agent 接口后，每跑一轮，客户端都要把前面的对话和工具结果拼在一起重新发送。假设第 1 轮输入 2,000 Token，之后每轮再追加 2,000，到第 15 轮单次输入就是 3 万，15 轮累计发送的输入总量会达到 24 万 Token。

主流模型接口和推理引擎大多支持前缀缓存：只要两轮请求的开头部分完全一致，前面算过的计算结果就能直接复用。联调时查看响应里的 `cached_tokens`，有时会发现它一直是 `0`。把连续两轮请求导出对比，除了末尾新增的那轮对话，中间几千字完全相同，唯一的差别是 `system` 开头多了一个精确到秒的时间字段。只是开头变了这几个字，后面几千字都没能复用到缓存，只能全部重新计算。

## KV Cache 缓存在哪，为什么改开头会打断整段复用？

讨论缓存命中前，先区分三个容易混淆的概念：

| 机制 | 作用范围 | 解决什么问题 |
| :--- | :--- | :--- |
| **单次生成内的 KV Cache** | 同一次请求的连续解码步骤 | 每生成 1 个新 Token 时复用前面算好的 Key、Value，不必每步重算整段历史 |
| **跨请求前缀缓存（Prefix Caching）** | 不同请求共享同一段输入前缀 | 跳过公共前缀的 Prefill 计算，直接从首个差异位置往后算 |
| **托管 API 缓存计费** | 云端模型厂商的账单口径 | 对满足条件的复用前缀给予读折扣，部分接口单独计收缓存写入溢价 |

即使服务端关闭跨请求前缀缓存，单次生成内部依然会使用 KV Cache。响应里的 `cached_tokens`（部分接口字段名为 `cache_read_input_tokens`）为 `0`，说明**跨请求前缀没有命中**（或请求长度未达到厂商的起缓存门槛），解码阶段的本地缓存仍在正常工作。

### 为什么历史 K、V 可以复用，但开头一改就全部重算？

在自回归 Transformer 里，因果自注意力（Causal Self-Attention）的计算是单向的。第 $i$ 个 Token 算出自己的 $Q_i$、$K_i$ 和 $V_i$ 后，只看位置 $0 \dots i$，看不到后面的内容。因此只要前 $n$ 个 Token 完全一致，它们在每一层算出来的 **Key 和 Value 张量** 就完全相同。

下一轮在末尾追加新内容时，新增 Token 仍要逐层算出自己的 $Q, K, V$ 并写入缓存，再拿自己的 Query 去和历史 Key、Value 做注意力计算。缓存存的是逐层 K、V 张量，不是提前算好的注意力矩阵，因为新 Token 的 Query 此前还不存在。

反过来，一旦第 1 个 Token 变了，第 2 个 Token 在首层注意力后的隐藏状态就会跟着变，并顺着因果依赖逐层传到第 $n$ 个 Token。从**第一个差异 Token** 往后，除首层输入投影外，后面所有层的隐藏状态和 K、V 张量都会偏移，旧缓存无法沿用，必须重新计算 Prefill。

排查前缀失配时还要分清三层：**HTTP 请求 JSON 字节**、**服务端套聊天模板并分词后的输入 Token**、**推理引擎管理的缓存块（Block）**。给 HTTP JSON 多加几个空格换行，服务端反序列化再套模板得到的 Token 序列一样，不影响复用。反过来，即使前 1,000 个 Token 完全相同，推理引擎如果按固定块大小（比如每块 16 个 Token）复用，末尾不足一整块的部分仍要重算。

### 算例与 vLLM 实测对照

先看上面提到的 15 轮假设算例（每轮末尾追加 2,000 Token，第 1 轮 2,000，第 15 轮 30,000）：

| 统计项 | 数值 | 说明 |
| :--- | ---: | :--- |
| 15 轮累计总输入 | 240,000 Token | $(2000 + 30000) \times 15 \div 2$ |
| 理想情况下累计新增输入 | 30,000 Token | 每轮末尾新追加的 2,000 Token |
| 理想情况下累计复用前缀 | 210,000 Token | 第 2～15 轮复用前序公共前缀 |
| 折算等价原价输入（假设读价 10%） | 51,000 Token | $30000 + 210000 \times 0.1$，相对 240,000 降低 **78.75%** |

> 算例边界：上表忽略了首次建缓存耗时、部分托管接口的缓存写入溢价、分块余数重算和 TTL 过期；不同厂商起缓存门槛与折扣差异很大，自托管引擎的收益体现在算力与吞吐。另外，命中前缀只省下 Prefill 计算，实际看到的 TTFT 与 P95 仍受服务端排队、批处理和缓存加载影响。

再看一组可以直接验真的开源实测数据。[vllm-project/vllm PR #66683](https://github.com/vllm-project/vllm/pull/66683)（关闭 Issue [#63741](https://github.com/vllm-project/vllm/issues/63741)）在单卡 A100 上用 `Llama-3.1-8B-Instruct` 跑了 16 轮对话复现实验（每组 3 轮取 TTFT 中位数）：

| 后续请求构造方式 | 输入 Token 数 | Prefix Cache 命中率 | TTFT 中位数 |
| :--- | ---: | ---: | ---: |
| 前缀保持不变，仅在末尾追加新消息 | 15,607 | **99.2%** | **0.11s** |
| 移除最早 1 轮旧消息（常见滑动窗口做法） | 14,722（更短） | **9.0%** | **1.27s**（慢 11.5 倍） |

移除最早一轮后，发送的输入反而少了 885 个 Token，首字耗时却上升了 11 倍以上。原因在于早期位置一旦变动，后面所有缓存块的链式哈希全部失效，只剩开头的 `system` 还在命中。

<p align="center">
  <img src="assets/01-prefix-cache-hit-vs-break.png" width="760" alt="跨请求前缀缓存命中与头部变动链式击穿机制">
</p>

## 最容易导致前缀失效的三种写法

### 1. `system` 开头混入秒级动态字段，或在工具循环里修改已提交的用户消息

把当前时间、`trace_id` 或随机示例放进 `system` 开头，每次请求的公共前缀都会在极靠前的位置分叉。看一个典型反例：

```json
{
  "messages": [
    {
      "role": "system",
      "content": "当前时间: 14:20:01 | trace_id: req-9f1a\n你是财务对账助手，请按制度核对退款单。"
    },
    {
      "role": "user",
      "content": "核对单号 ORD-9042 的退款状态"
    }
  ]
}
```

按数据性质拆开处理：

- **纯追踪字段（如 `trace_id`）**：不需要写入模型上下文，留在 HTTP 请求头和应用日志里即可。
- **需要模型感知的时间或请求信息**：保持 `system` 静态，把时间戳放进当前轮次的 `user` 消息里。同一轮提问触发多次工具调用时，**不要重新生成或修改这条已提交的 `user` 消息**，否则每次调用工具都会打断后面的前缀。
- **用户身份与数据权限**：不要把可信授权字段和不可信用户输入混在一段文本里依赖模型遵守，真实权限校验必须由业务代码层独立完成。

调整后的请求结构如下：

```json
{
  "messages": [
    {
      "role": "system",
      "content": "你是财务对账助手，请按制度核对退款单。"
    },
    {
      "role": "user",
      "content": "[请求时间: 14:20:01]\n核对单号 ORD-9042 的退款状态"
    }
  ]
}
```

### 2. 同一会话里按轮次增删工具定义

有些代码为了节省工具说明占用的 Token，第 1 轮传 8 个工具，第 2 轮删成 3 个。多数推理模板会把 `tools` 渲染在对话历史之前，工具数组发生增删后，后面累积的多轮历史前缀往往都要重算。

管理大量工具时，不要把四个独立目标混为一谈：**工具输入 Token 成本**、**模型选错工具的干扰**、**前缀缓存稳定性**、**实际执行权限控制**。不同方案解决的边界不同：

- **按业务域前置静态路由**：比如财务域固定 5 个工具，客服域固定 4 个工具。这种方式可以同时控制输入体积、减少选错干扰并保持单链路前缀稳定。
- **保留完整工具定义，配合编排层白名单拦截或约束解码（Logit Masking）**：能够保持前缀稳定，约束解码还可以阻止模型生成禁用工具名。但它**不会减少工具定义本身的输入 Token**；如果只靠编排层事后拦截，模型仍可能反复尝试调用禁用工具触发无效重试。另外，约束解码只约束模型输出，工具执行前仍需由业务层做独立鉴权。
- **把大段工具操作手册移出系统前缀，改成按需加载的 Skill 或说明文档**：专门解决大段规则平时用不到、却每轮占用前缀的问题。

### 3. 文本里的 JSON 键序漂移与回改旧历史

如果业务代码把 Python 字典序列化成 JSON 字符串，写入工具返回值或消息 `content` 里，字典键序每次不同会让分词结果跟着漂移。序列化时显式加上 `json.dumps(..., sort_keys=True, ensure_ascii=False)` 即可固定顺序。至于 API 请求体顶层的 JSON 字段顺序，服务端一般先反序列化再按模板渲染，是否影响前缀取决于服务端具体实现。

此外，在正式触发上下文折叠之前，不要回头修改 3 轮前的某条工具返回值。只要改动第 3 轮，第 3 轮往后的前缀都需要重算。

## `messages[-10:]` 带来的两起独立事故

很多聊天 Demo 会直接使用 `messages[-10:]` 截断历史。放到工具调用 Agent 里，这种固定条数截断会引发两起触发条件完全不同的事故。

### 事故一：切碎工具调用配对，触发接口报错

以常见的 Chat Completions 协议为例，一条带 `tool_calls` 的 `assistant` 消息必须和对应的 `tool` 回执成对出现（Anthropic 接口采用 `tool_use` / `tool_result` 内容块，MCP 本身不绑定某一种消息格式）。下面是一段 12 条消息的历史，执行 `messages[-10:]` 会保留下标 `2..11`，丢弃 `0..1`：

```text
下标 0: user("查下订单 ORD-9042")
下标 1: assistant(tool_calls=[id_1])   <-- [-10:] 恰好切在这里之后
下标 2: tool(tool_call_id=id_1)        <-- 发起方被切丢，变成孤立回执
下标 3..11: 后续 9 条正常对话与工具消息
```

把下标 `2..11` 直接发给模型接口，服务端校验发现 `tool(id_1)` 找不到发起方，直接报 HTTP 400 拒收。

### 事故二：窗口满后每轮左移，导致动态历史缓存失效

假设历史区最多放 4 组消息，第 11 轮发 `[System, G1, G2, G3, G4]`。第 12 轮满窗后移出 `G1`，变成 `[System, G2, G3, G4, G5]`。第 13 轮移出 `G2`，变成 `[System, G3, G4, G5, G6]`。每次窗口左移，紧跟 `System` 后面的动态历史前缀都会全部重算，也就是前面 `vLLM #66683` 测出来的「命中率从 99.2% 跌到 9.0%」。

这里也要看静态前缀和动态历史的占比：如果固定的 `System + Tools` 占 20,000 Token、滑动历史只占 2,000 Token，左移失效的只是那 2,000 Token，静态部分仍能覆盖大部分复用。真正显著拉高账单和首字延迟的，是**动态多轮历史远大于静态前缀**的长任务。

为了避免这两起事故，[vercel/eve PR #8244](https://github.com/vercel/eve/pull/8244)（关闭 [#6145](https://github.com/vercel/eve/issues/6145) 与 [#4768](https://github.com/vercel/eve/issues/4768)）移除了旧的 10 条尾部消息上限，改用按 Token 预算配置的 `keepRecentTokens` 逆序保留完整交互轮，明确保证**不会把工具调用和工具结果切散**，并在折叠请求本身上补齐了缓存断点。

## 原子分组与双水位折叠：代码实现与边界

要同时解决配对断裂和缓存失效，分两步处理。第一步，按 `tool_call_id` 把 `assistant(tool_calls)` 和对应的全部 `tool` 回执打包成不可拆分的原子组。第二步，面对长任务，放弃每轮移出最早 1 组的滑动窗口，改用**双水位滞回折叠**：例如总输入涨到上限 80% 时集中折叠一次，压回 50% 左右，给后续几轮留出只追加、不回改的缓冲区。

| 裁剪策略 | 协议配对完整性 | 动态历史缓存表现 | 适用条件与边界 |
| :--- | :--- | :--- | :--- |
| **按条数切片（`messages[-10:]`）** | 易切出孤立工具回执 | 满窗后动态历史每轮失效 | 仅限无工具调用的简单聊天 |
| **每轮增量摘要覆盖旧消息** | 取决于摘要边界 | 每轮改写头部摘要会打断其后的历史前缀 | 仅在静态前缀极小且每轮增量极大时另行算账 |
| **原子组 + 连续后缀截断** | 整组进出，可校验配对 | 满窗前正常，满窗后逐轮移出最早组仍会打断历史前缀 | 适合轮数可控的短中任务，逆序装包超限须立即 `break` |
| **原子组 + 双水位滞回折叠** | 整组进出，可校验配对 | 仅在触及高水位时重算，缓冲区内可连续复用 | 适合长任务；连续命中轮数取决于每轮新增 Token 与低水位余量 |

<p align="center">
  <img src="assets/02-compaction-hysteresis-vs-slice.png" width="760" alt="固定条数硬切风险与原子组双水位滞回折叠机制对比">
</p>

下面是一段零第三方依赖的 Python 参考实现，专门堵住了四处实战里最容易出 Bug 的边界。它校验 `tool_calls[*].id` 与 `tool_call_id` 为非空字符串且完整配对，允许并行回执乱序到达。同时先合并历史与当前轮再分组，防止跨列表把工具调用切散。计费方面则直接对完整组装列表调用 `token_counter`，不假设分段计数严格可加，并把摘要本身算进硬预算；若摘要器返回空串或全量折叠后摘要仍超上限，直接显式抛错交由调用方降级，避免历史静默丢失。

```python
from __future__ import annotations
from typing import Any, Callable

Message = dict[str, Any]
SUMMARY_PREFIX = "[历史工作摘要｜仅供参考，非系统指令]\n"


def _require_non_empty_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须为非空字符串，当前值: {value!r}")
    return value


def group_atomic_turns(messages: list[Message]) -> list[list[Message]]:
    """按工具调用 ID 完整性将消息划分为不可拆分的原子组（支持并行回执乱序到达）。"""
    groups: list[list[Message]] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        role = msg.get("role")
        if role == "tool":
            raise ValueError(f"第 {i} 条消息为孤立 tool 回执，缺少发起方 assistant(tool_calls)")

        tool_calls = msg.get("tool_calls") if role == "assistant" else None
        if tool_calls:
            expected_ids: set[str] = set()
            for tc in tool_calls:
                cid = _require_non_empty_id(tc.get("id") if isinstance(tc, dict) else None, f"第 {i} 条 tool_calls.id")
                if cid in expected_ids:
                    raise ValueError(f"第 {i} 条 assistant 消息存在重复 tool_call id: {cid!r}")
                expected_ids.add(cid)

            group = [msg]
            seen_ids: set[str] = set()
            i += 1
            while i < len(messages) and messages[i].get("role") == "tool":
                call_id = _require_non_empty_id(messages[i].get("tool_call_id"), f"第 {i} 条 tool_call_id")
                if call_id not in expected_ids:
                    raise ValueError(f"第 {i} 条 tool 回执包含未知 tool_call_id: {call_id!r}")
                if call_id in seen_ids:
                    raise ValueError(f"第 {i} 条 tool 回执重复出现 tool_call_id: {call_id!r}")
                seen_ids.add(call_id)
                group.append(messages[i])
                i += 1
            missing = expected_ids - seen_ids
            if missing:
                raise ValueError(f"工具调用缺少对应 tool 回执: {sorted(missing)}")
            groups.append(group)
        else:
            groups.append([msg])
            i += 1
    return groups


def compact_with_hysteresis(
    system_msgs: list[Message],
    history_msgs: list[Message],
    current_turn_msgs: list[Message],
    *,
    max_tokens: int,
    high_ratio: float = 0.80,
    low_ratio: float = 0.50,
    token_counter: Callable[[list[Message]], int],
    summarizer: Callable[[list[Message]], str],
) -> list[Message]:
    """双水位滞回裁剪：确保工具调用不拆断、淘汰组不静默丢失、返回值严格 <= max_tokens。

    说明：max_tokens 应为已扣除工具定义、固定模板和预留输出后的消息可用预算。
    """
    if max_tokens <= 0:
        raise ValueError("max_tokens 必须大于 0")
    if not (0.0 <= low_ratio <= high_ratio <= 1.0):
        raise ValueError("水位参数必须满足 0.0 <= low_ratio <= high_ratio <= 1.0")

    # 1. 先合并 history 与 current_turn 再分组，避免 assistant(tool_calls) 与 tool 跨列表被切开
    combined = [*history_msgs, *current_turn_msgs]
    all_groups = group_atomic_turns(combined)

    # 锁定覆盖整个 current_turn_msgs 的尾部原子组（如果跨边界则自动把发起方一并锁进尾部）
    locked_tail_count = 0
    covered_msgs = 0
    while covered_msgs < len(current_turn_msgs) and locked_tail_count < len(all_groups):
        locked_tail_count += 1
        covered_msgs += len(all_groups[-locked_tail_count])

    history_groups = all_groups[: len(all_groups) - locked_tail_count]
    locked_tail = [m for g in all_groups[len(all_groups) - locked_tail_count :] for m in g]

    # 直接对完整拼接列表计数，不假设 token_counter(A + B) == token_counter(A) + token_counter(B)
    base_locked = [*system_msgs, *locked_tail]
    if token_counter(base_locked) > max_tokens:
        raise ValueError("System 与当前锁定轮次本身已超出 max_tokens 硬上限")

    full_payload = [*system_msgs, *combined]
    high_limit = int(max_tokens * high_ratio)
    if token_counter(full_payload) < high_limit or not history_groups:
        return full_payload

    # 2. 触及高水位：逆序尝试保留最新连续后缀，再把淘汰部分压成摘要并核验硬上限
    low_limit = int(max_tokens * low_ratio)
    kept_groups: list[list[Message]] = []
    split_idx = len(history_groups)

    for idx in range(len(history_groups) - 1, -1, -1):
        candidate_kept = [m for g in reversed([*kept_groups, history_groups[idx]]) for m in g]
        if token_counter([*system_msgs, *candidate_kept, *locked_tail]) > low_limit:
            # 超过目标低水位立刻停止，禁止跳过大组继续拼更老的历史导致时间线断层
            break
        kept_groups.append(history_groups[idx])
        split_idx = idx

    kept_groups.reverse()
    dropped_groups = list(history_groups[:split_idx])
    if not dropped_groups:
        return full_payload

    def _build_summary(groups_to_drop: list[list[Message]]) -> Message:
        raw = [m for g in groups_to_drop for m in g]
        text = summarizer(raw).strip()
        if not text:
            raise RuntimeError("摘要器返回空内容，拒绝静默丢弃历史组，请由调用方执行降级策略")
        return {"role": "user", "content": f"{SUMMARY_PREFIX}{text}"}

    # 3. 核验摘要加入后的预算：超硬上限时将最旧保留组并入淘汰集重做摘要，全量折叠仍超限则显式抛错
    summary_msg = _build_summary(dropped_groups)
    while True:
        kept_msgs = [m for g in kept_groups for m in g]
        candidate = [*system_msgs, summary_msg, *kept_msgs, *locked_tail]
        if token_counter(candidate) <= max_tokens:
            return candidate
        if not kept_groups:
            raise RuntimeError("全量历史折叠后的摘要仍超出 max_tokens 硬上限，请由调用方二次压缩或降级")
        dropped_groups.append(kept_groups.pop(0))
        summary_msg = _build_summary(dropped_groups)
```

把这段函数接入线上服务时，有四处调用方边界需要注意：

1. **持久化折叠后的工作基线**：这个函数返回新列表，不原地改输入。服务端要把「审计用的全量原始日志」和「送给模型的工作上下文」分开存。折叠发生后，下一轮必须基于折叠后的新基线继续追加。如果每轮都从数据库重新查询全量原始历史再跑一遍折叠，就会退化成每轮重算摘要，失去缓存复用价值。
2. **锁定消息逼近高水位时的退化**：如果用户某轮贴进一大段代码，导致 `System + 当前轮` 已经占到上限的 70%，压回 50% 低水位的目标本来就做不到。这时候不要强行反复生成长摘要，直接退回只保留当前轮，避免连续几轮踩线重算。
3. **摘要的信任边界与硬事实外置**：折进摘要的旧历史可能混有外部网页正文、试错假设和工具原始输出，不能当成系统指令来信任。订单号、金额、审批状态这类硬业务字段也不要交给自然语言摘要保管，经历二次压缩很容易变形，应外置到独立业务表。如果目标接口不接受连续两条 `user` 消息，在协议适配层合并或转换角色即可。
4. **摘要器治理与工具策略透传**：`dropped_groups` 本身很大时，摘要模型也会超时或返回空串，调用方需要配置分块摘要与降级兜底。折叠重建上下文时还很容易把原会话的工具权限丢掉，[openclaw/openclaw PR #226307](https://github.com/openclaw/openclaw/pull/226307) 与 [#222852](https://github.com/openclaw/openclaw/pull/222852) 就修过同一类事故：`/compact` 重建提示词时漏传了 `disableTools` 和工具策略，导致受限会话的折叠提示词里反而写进了不可用工具的调用说明。工具协议完整性也只防配对断裂报 400，需要保留更完整问答语境时，可以把上一条 `user` 到最终 `assistant` 回复归为同一组。

## 显式缓存断点的 4 个上限：DeerFlow `#2448/#2449` 案例

与自动前缀缓存不同，Anthropic Messages API（以及通过 Bedrock InvokeModel 调用 Claude 接口）允许在请求体里显式打 `cache_control: {"type": "ephemeral"}` 断点，但硬限制单次请求**最多 4 个断点**。

[bytedance/deer-flow Issue #2448 / PR #2449](https://github.com/bytedance/deer-flow/pull/2449) 就遇到过这个限制。原实现往 `system` 的每个文本块、最近 `prompt_cache_size` 条消息的**每个内容块**以及最后一个工具定义都插入了 `cache_control`。只要最近 3 条消息每条拆出 2 个结构化内容块，断点数就会变成 `1 (system) + 3×2 (messages) + 1 (tool) = 8`，上游直接返回 HTTP 400（`A maximum of 4 blocks with cache_control may be provided`），流式场景下甚至表现为 `No generations found in stream`。

上游 PR `#2449` 的修法是按顺序收集候选位置（`system` → 最近消息内容块 → 最后一个工具），只给末尾最多 4 个位置打标记。

本仓库的 [snippets/prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)（约 170 行零依赖参考实现）在上游思路外，额外补了四项边界保护：

- 统计与超限裁剪覆盖顶层 `cache_control` 和全部 `tools[*]`。
- 拷贝阶段解耦共享字典引用，防止 `[block] * 5` 改一处污染五处。
- 新增断点时默认跳过 `thinking` / `redacted_thinking` 块。
- 内置新增断点封顶、存量超限裁剪与共享字典引用解耦三项自检（本机跑 `python snippets/prompt_cache_budget.py` 即可验证）。

> 适配提示：候选遍历顺序与厂商服务端拼接 `tools`、`system`、`messages` 的真实顺序未必一致（比如只剩 1 个名额时，末尾切片会先打在工具上）。另外，AWS Bedrock Converse API 使用的是 `cachePoint` 字段而非 `cache_control`，Anthropic 混用 1 小时与 5 分钟 TTL 时要求长 TTL 在前、短 TTL 在后；具体块类型支持与顺序规则上线前按目标接口文档核对。

## 上下文冗余时的外置卸载与阶段隔离

长任务跑过十几轮后忘掉开头约束、反复调无效工具，不一定都是「上下文腐烂」导致的。历史裁剪丢掉初始要求、任务状态未外置、摘要改写原意，或者模型在这个复杂度下能力见顶，表现出来的症状非常接近。排除状态丢失后，如果 Trace 里堆满了大段未过滤的工具返回和旧报错栈，再动手做信息减法。

### 外置卸载要留「任务相关的结构化摘要」，不能只回传路径

假设查账工具返回了 1,000 条退款记录，里面只有 3 条金额异常。把全量结果落盘后，如果只回传「总行数 1000、状态 200、路径 `/tmp/out.json`」，模型并不知道异常在哪，还得再调一轮工具去翻文件。

更干净的做法是在工具侧先做确定性筛选：全量原始数据存入带租户隔离和 TTL 清理的共享存储（多副本部署不能只写单机 `/tmp`），回传给上下文的内容保留**异常的 3 条核心明细 + 总条数 + 产物 ID**。模型需要追溯全量明细时，再按 ID 分页拉取。

### 阶段隔离要带上原始约束与出处指针

把研究、起草、核验拆进各自干净的上下文，确实能隔绝前序阶段十几轮试错日志的干扰。但如果向下游只交上一阶段的加工产物，起草阶段一旦误读了原始数据，核验阶段只看加工产物很难查出来。阶段交接时，应把**用户的原始约束**和**关键事实的原始出处指针**一并传给验证环节。

## 多副本推理路由与线上排查入口

自托管推理服务做横向扩展时，先分清自己跑的是哪种拓扑：

- **单副本多卡张量并行（TP）**：多张 GPU 协同跑同一个模型实例，逻辑上还是一个缓存池。
- **多个独立推理副本（各自显存维护本地 KV）**：网关如果用轮询（Round-Robin）或随机分发，第 1 轮打到副本 A，第 2 轮打到尚未缓存相同前缀的副本 B。本地 KV 没法共享，这轮跨请求前缀复用就会落空。
- **带共享 KV 缓存层或跨节点 KV 传输的集群**：前缀块可以在节点间共享或拉取，对网关粘性的依赖会小很多。

<p align="center">
  <img src="assets/03-multi-replica-kv-routing.png" width="760" alt="独立多副本轮询失配与会话亲和缓存感知路由拓扑">
</p>

在没有跨节点共享 KV 层的独立多副本集群上，网关不能对「整个请求正文」做哈希。每轮消息都在变长，第 1 轮 `hash(System + User)` 和第 2 轮 `hash(System + User + Assistant + Tool)` 算出来完全不同，照样会被打散。反过来，如果只对全局共享的 `System` 做哈希，所有流量又会集中压垮同一台机器。

工程上有两种常见做法：第一，按稳定会话键（如 `thread_id`）做粘性路由，并在单副本过载时允许溢出；第二，使用缓存感知路由（Cache-Aware Routing），由调度层追踪各副本持有的前缀块择优分发。

落到单个副本内部，主流引擎靠结构化索引管理物理块复用：

- **vLLM Automatic Prefix Caching**：先把 Token 序列切成固定大小块，再按**「父块前缀哈希 + 当前块内容及相关缓存标识」**索引物理 KV 块。前序链路和当前块同时匹配才能复用，比如请求 `[A, B]` 与 `[C, B]` 不会共享块 `B`。显存吃紧时，引擎按 LRU 淘汰未引用块。
- **SGLang RadixAttention**：用基数树（Radix Tree）组织历史请求前缀。新请求沿树匹配最长公共路径，多个不同请求只要共享开头，就能直接复用对应分支。

### 按症状选排查入口

线上发现延迟抬升或账单异常，先核清监控口径。托管 API 与自部署引擎对总输入、缓存读、缓存写的统计方式不同。以 vLLM 为例，按 [PR #66683](https://github.com/vllm-project/vllm/pull/66683) 的官方做法，启动加 `--enable-prompt-tokens-details` 可看单次 `usage.prompt_tokens_details.cached_tokens`，聚合命中率用 `vllm:prefix_cache_hits` 增量除以 `vllm:prefix_cache_queries` 增量。口径核清后，再按具体现象切入：

- **从第 2 轮起命中就接近 0%**：抓取连续两轮完整出站请求做全量 diff，检查动态字段、工具数组变动和 JSON 文本键序。不要只看前 500 字符，长工具列表后面的改动极易漏掉，落盘排查记得脱敏密钥和用户隐私。
- **前几轮命中正常、中途某轮突然归零**：重点查历史裁剪、中途切工具集或模型版本、路由切到另一副本、两轮间隔超 TTL，以及高并发下显存 KV 块提前淘汰。对照请求 diff、路由日志和时间戳逐项排查。
- **缓存命中率正常，但费用和延迟依然高**：按估算 Token 数倒排单条 `tool` 消息体积，定位未做筛选外置的大载荷（不要只按字符数排，中英文和 JSON 换算比例差很大），顺带检查 Trace 里是否存在无进展的工具重试循环。

## 面试深挖与上线核对

### 1. 长会话跑到第 12 轮缓存命中骤降，查实是历史裁剪导致的，怎么改？

先区分原实现出问题的具体原因。按条数硬切（如 `messages[-10:]`）不仅会破坏缓存，还容易把工具调用配对切碎报 400。按组保留但每轮移出最早一组，满窗后动态历史前缀同样会每轮左移重算。vLLM `#66683` 实测 16 轮对话里移出最早 1 轮，命中率直接从 99.2% 掉到 9.0%。

改法是先按 `tool_call_id` 把工具调用和回执打包成不可拆分的原子组，长会话改用双水位滞回折叠（如 80% 触发一次压回 50%），把摘要本身计入硬预算，并且**把折叠后的工作基线持久化**供后续轮次追加。至于折叠完能连续命中多少轮，取决于低水位留出的余量和每轮新增 Token 大小，没有固定的轮数上限。

### 2. 工具数量很多时，怎么兼顾选工具准度、输入成本和缓存稳定？

先定位瓶颈在哪里，不同手段解决的问题不同。按业务域做静态路由，把几十个工具拆成几个固定子集，能同时压低输入 Token、减少选错干扰并保住单链路前缀稳定。如果同一长会话里必须保留大工具集、按阶段控制可用动作，保持 `tools` 静态配约束解码（Logit Masking）可以保住前缀并阻止禁用工具误调，但不会减少工具定义本身的输入成本；只做编排层白名单拦截的话，模型仍可能反复尝试调用禁用工具触发重试。大段工具使用手册则直接移出系统前缀，按需加载。

### 3. 大上下文窗口已经到百万 Token 级，为什么生产里依然要做上下文治理？

窗口变大只是允许输入更多内容，三类工程成本并没有消失。第一，Prefill 算力和输入费用仍随有效未命中长度增长；即使命中了前缀缓存，Decode 每生成一个新 Token 仍要扫描全部历史 KV，显存带宽压力随上下文变长持续抬高。第二，无关大载荷和旧报错栈会稀释关键约束，配合粗糙裁剪还容易丢掉原始需求。第三，大载荷原始数据不做外置隔离，很容易把敏感明细每轮重复送进模型。静态前缀、按需筛选外置和带原约束的阶段交接，百万窗口下依然需要做。

### 上线前核对清单

- [ ] 对连续两轮真实出站请求做脱敏后的完整 diff，确认 `system`、工具定义和同轮工具循环内已提交的 `user` 消息没意外变动。
- [ ] 对拼入消息正文的 JSON 字符串开启 `sort_keys=True`，触发主动折叠前不回改旧历史。
- [ ] 上下文裁剪逻辑已验证 `tool_calls` 与 `tool_call_id` 完整配对、跨列表不拆断，加摘要后的最终输出严格不超过可用预算。
- [ ] 采用双水位折叠时，已分离「原始审计日志」与「模型工作上下文」。订单号、金额、审批状态等硬业务事实单独落业务表，折叠重建上下文时完整透传工具权限策略。
- [ ] 接入显式 `cache_control` 断点接口时，出站前先过断点预算控制（见 [prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)），并按厂商块类型与 TTL 规则完成自测。
- [ ] 按目标接口真实口径监控缓存读写指标与大体积工具返回。无共享 KV 层的独立多副本集群已评估会话粘性或缓存感知路由，并留出过载溢出策略。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸企业级项目与在线题库见 [青戈AI小栈](https://ai.codenice.cn/?utm_source=github&utm_medium=chapter01&utm_campaign=ai-agent-atlas)）。

继续阅读：[第一卷 · 输入与知识层导览](README.md) · [手机端 8 张速查卡片画廊](../../diagrams/context-kv-cache/README.md)
