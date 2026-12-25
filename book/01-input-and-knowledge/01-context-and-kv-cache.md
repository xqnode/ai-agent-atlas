# 第 01 章：上下文工程与 KV Cache 缓存机制

[返回第一卷导览](README.md) · [手机端 8 张速查卡片画廊](../../diagrams/context-kv-cache/README.md) · [源码：双水位折叠](../../snippets/context_hysteresis_compact.py) · [源码：缓存断点预算](../../snippets/prompt_cache_budget.py)

单轮问答一次请求只有几百个 Token，不涉及历史重复计算。换成无状态多轮 Agent 接口后，每跑一轮，客户端都要把前面的对话和工具结果拼在一起重新发送。假设第 1 轮输入 2,000 Token，之后每轮再追加 2,000，到第 15 轮单次输入就是 3 万，15 轮累计发送的输入总量会达到 24 万 Token。

主流模型接口和推理引擎大多支持前缀缓存：只要两轮请求的开头部分完全一致，前面算过的计算结果就能直接复用。联调时查看响应里的 `cached_tokens`，有时会发现它一直是 `0`。把连续两轮请求导出对比，除了末尾新增的那轮对话，中间几千字完全相同，唯一的差别是 `system` 开头多了一个精确到秒的时间字段。只是开头变了这几个字，后面几千字都没能复用到缓存，只能全部重新计算。

## KV Cache 缓存在哪，为什么改开头会打断整段复用？

讨论缓存命中前，先区分三个容易混淆的概念：

| 机制 | 作用范围 | 解决什么问题 |
| :--- | :--- | :--- |
| **单次生成内的 KV Cache** | 同一次请求的连续解码步骤 | 每生成 1 个新 Token 时复用前面算好的 Key、Value，不必每步重算整段历史 |
| **跨请求前缀缓存（Prefix Caching）** | 不同请求共享同一段输入前缀 | 跳过公共前缀的 Prefill 计算，直接从首个差异位置往后算 |
| **托管 API 缓存计费** | 云端模型厂商的账单口径 | 对满足条件的复用前缀给予读折扣，部分接口单独计收缓存写入溢价 |

即使服务端关闭跨请求前缀缓存，单次生成内部依然会使用 KV Cache。响应里的 `cached_tokens`（部分接口字段名为 `cache_read_input_tokens`）为 `0`，说明**跨请求前缀没有命中**（或未达厂商起缓存门槛），解码阶段的本地缓存仍在正常工作。

### 为什么历史 K、V 可以复用，但开头一改就全部重算？

在自回归 Transformer 里，因果自注意力（Causal Self-Attention）是单向的：第 $i$ 个 Token 算出自己的 $Q_i$、$K_i$、$V_i$ 后，只看位置 $0 \dots i$，看不到后面的内容。因此只要前 $n$ 个 Token 完全一致，它们在每一层算出的 **Key 和 Value 张量** 就完全相同。下一轮追加新输入时，新增 Token 算出自己的 $Q, K, V$ 写入缓存，再用 Query 与历史 K、V 计算注意力即可。

反过来，一旦第 1 个 Token 变化，第 2 个 Token 在首层注意力后的隐藏状态就会偏移，并顺着因果依赖逐层传到第 $n$ 个 Token。从**第一个差异 Token** 往后，除首层输入投影外，后续各层的隐藏状态和 K、V 张量都会改变，旧缓存无法沿用，必须重算 Prefill。

排查前缀失配时，还需区分三层边界：

| 排查层级 | 含义 | 是否影响缓存复用 |
| :--- | :--- | :--- |
| **HTTP 请求 JSON 字节** | 客户端发送的原始序列化文本 | 多加空格换行经服务端反序列化后 Token 一致，不影响复用 |
| **模板分词后的 Token** | 服务端套聊天模板并分词的结果 | 只要前段有 1 个 Token 分叉，其后全部前缀失效 |
| **推理引擎缓存块（Block）** | 引擎按固定块长（如 16 Token）管理的物理 KV | 前 1,000 个 Token 相同，末尾不足一整块的部分仍需重算 |

### 算例与 vLLM 实测对照

先看前面提到的 15 轮假设算例（每轮末尾追加 2,000 Token，第 1 轮 2,000，第 15 轮 30,000）：

| 统计项 | 数值 | 说明 |
| :--- | ---: | :--- |
| 15 轮累计总输入 | 240,000 Token | $(2000 + 30000) \times 15 \div 2$ |
| 理想情况下累计新增输入 | 30,000 Token | 每轮末尾新追加的 2,000 Token |
| 理想情况下累计复用前缀 | 210,000 Token | 第 2～15 轮复用前序公共前缀 |
| 折算等价原价输入（假设读价 10%） | 51,000 Token | $30000 + 210000 \times 0.1$，相对 240,000 降低 **78.75%** |

> 算例边界：上表忽略了首次建缓存耗时、部分托管接口的缓存写入溢价、分块余数重算和 TTL 过期；不同厂商起缓存门槛与折扣差异很大，自托管引擎的收益体现在算力与吞吐。另外，命中前缀只省下 Prefill 计算，实际 TTFT 与 P95 仍受排队、批处理和缓存加载影响。

再看一组可直接验真的开源实测。[vllm-project/vllm PR #66683](https://github.com/vllm-project/vllm/pull/66683)（关闭 Issue [#63741](https://github.com/vllm-project/vllm/issues/63741)）在单卡 A100 上用 `Llama-3.1-8B-Instruct` 跑了 16 轮对话复现实验（每组重复 3 次取 TTFT 中位数）：

| 后续请求构造方式 | 输入 Token 数 | Prefix Cache 命中率 | TTFT 中位数 |
| :--- | ---: | ---: | ---: |
| 前缀保持不变，仅在末尾追加新消息 | 15,607 | **99.2%** | **0.11s** |
| 移除最早 1 轮旧消息（常见滑动窗口做法） | 14,722（更短） | **9.0%** | **1.27s**（慢 11.5 倍） |

移除最早一轮后，输入少了 885 个 Token，首字耗时却上升了 11 倍以上。原因就是早期位置变动导致后续缓存块的链式哈希全部失效，只剩开头的 `system` 还在命中。

<p align="center">
  <img src="assets/01-prefix-cache-hit-vs-break.png" width="760" alt="跨请求前缀缓存命中与头部变动链式失配机制">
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

- **纯追踪字段（如 `trace_id`）**：不写入模型上下文，留在 HTTP 请求头和应用日志里即可。
- **需要模型感知的时间或请求信息**：保持 `system` 静态，把时间戳放进当前轮次的 `user` 消息。同一轮触发多次工具调用时，**不要重新生成或修改这条已提交的 `user` 消息**。
- **用户身份与数据权限**：不要把授权字段与用户输入混在一起依赖模型遵守，真实权限校验必须由业务代码层独立完成。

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

有些代码为了节省工具说明占用的 Token，第 1 轮传 8 个工具，第 2 轮删成 3 个。多数推理模板会把 `tools` 渲染在对话历史之前，工具数组一增一删，后面累积的多轮历史前缀往往都要重算。

管理大量工具时，不同方案解决的边界各不相同：

| 治理手段 | 前缀稳定 | 省输入 Token | 适用场景与边界 |
| :--- | :--- | :--- | :--- |
| **按业务域前置静态路由** | 稳定 | 节省 | 财务域固定 5 个、客服域固定 4 个，兼顾成本、准度与单链路前缀 |
| **保留全部工具 + 约束解码（Logit Masking）** | 稳定 | 不节省 | 阻止模型生成禁用工具名；执行前仍需业务层独立鉴权 |
| **保留全部工具 + 编排层白名单拦截** | 稳定 | 不节省 | 实现简单，但模型可能反复尝试调用禁用工具触发无效重试 |
| **大段操作手册改为按需加载 Skill** | 稳定 | 节省 | 解决大段业务规则平时用不到、却每轮占用前缀的问题 |

### 3. 文本里的 JSON 键序漂移与回改旧历史

把 Python 字典序列化成 JSON 字符串写入工具返回值或消息 `content` 时，键序漂移会直接改变分词结果，序列化时显式加上 `json.dumps(..., sort_keys=True, ensure_ascii=False)` 即可固定顺序。请求体顶层 JSON 字段顺序一般先反序列化再套模板，是否敏感取决于服务端实现。

此外，在正式触发上下文折叠之前，不要回头修改 3 轮前的某条工具返回值。只要改动第 3 轮，第 3 轮往后的前缀都需要重算。

## `messages[-10:]` 带来的两起独立事故

很多聊天 Demo 会直接使用 `messages[-10:]` 截断历史。放到工具调用 Agent 里，这种固定条数截断会引发两起触发条件完全不同的事故。

### 事故一：切碎工具调用配对，触发接口报错

以常见的 Chat Completions 协议为例，带 `tool_calls` 的 `assistant` 消息必须和对应的 `tool` 回执成对出现（Anthropic 采用 `tool_use` / `tool_result` 内容块，MCP 本身不绑定某一种消息格式）。下面是一段 12 条消息的历史，执行 `messages[-10:]` 会保留下标 `2..11`，丢弃 `0..1`：

```text
下标 0: user("查下订单 ORD-9042")
下标 1: assistant(tool_calls=[id_1])   <-- [-10:] 恰好切在这里之后
下标 2: tool(tool_call_id=id_1)        <-- 发起方被切丢，变成孤立回执
下标 3..11: 后续 9 条正常对话与工具消息
```

把下标 `2..11` 直接发给模型接口，服务端校验发现 `tool(id_1)` 找不到发起方，直接报 HTTP 400 拒收。

### 事故二：窗口满后每轮左移，导致动态历史缓存失效

假设历史区最多放 4 组消息，第 11 轮发 `[System, G1, G2, G3, G4]`。第 12 轮满窗移出 `G1` 变成 `[System, G2, G3, G4, G5]`，第 13 轮移出 `G2`。每次窗口左移，紧跟 `System` 后面的动态历史前缀全部重算，也就是前面 `vLLM #66683` 测出的「命中率从 99.2% 跌到 9.0%」。

这里也要看静态前缀和动态历史的占比：如果固定的 `System + Tools` 占 20,000 Token、滑动历史只占 2,000 Token，静态部分仍能覆盖大部分复用。真正显著拉高账单和首字延迟的，是**动态多轮历史远大于静态前缀**的长任务。

[vercel/eve PR #8244](https://github.com/vercel/eve/pull/8244)（关闭 [#6145](https://github.com/vercel/eve/issues/6145) 与 [#4768](https://github.com/vercel/eve/issues/4768)）新增了按 Token 预算配置的 `keepRecentTokens` 参数，用以解除旧的 10 条尾部硬编码上限（未配置时默认行为不变）。该选项逆序保留完整交互轮，明确保证**不会把工具调用和工具结果切散**，并在折叠请求上补齐了缓存断点。

## 原子分组与双水位折叠：代码实现与边界

要同时解决配对断裂和缓存失效，分两步处理：第一步按 `tool_call_id` 打包不可拆分的原子组；第二步放弃每轮移出最早 1 组的滑动窗口，改用**双水位滞回折叠**（如总输入涨到 80% 集中折叠一次压回 50%，给后续几轮留出只追加的缓冲区）。

| 裁剪策略 | 协议配对完整性 | 动态历史缓存表现 | 适用条件与边界 |
| :--- | :--- | :--- | :--- |
| **按条数切片（`messages[-10:]`）** | 易切出孤立工具回执 | 满窗后动态历史每轮失效 | 仅限无工具调用的简单聊天 |
| **每轮增量摘要覆盖旧消息** | 取决于摘要边界 | 每轮改写头部摘要会打断其后的历史前缀 | 仅在静态前缀极小且每轮增量极大时另行算账 |
| **原子组 + 连续后缀截断** | 整组进出，可校验配对 | 满窗前正常，满窗后逐轮移出最早组仍会打断历史前缀 | 适合轮数可控的短中任务，逆序装包超限须立即 `break` |
| **原子组 + 双水位滞回折叠** | 整组进出，可校验配对 | 仅在触及高水位时重算，缓冲区内可连续复用 | 适合长任务；连续命中轮数取决于每轮新增 Token 与低水位余量 |

<p align="center">
  <img src="assets/02-compaction-hysteresis-vs-slice.png" width="760" alt="固定条数硬切与原子组双水位滞回折叠机制对照">
</p>

### 第一步：按 `tool_call_id` 打包不可拆分原子组

核心约束只有两条：孤立 `tool` 回执直接拦截，同一条 `assistant(tool_calls)` 及其全部 `tool` 回执必须整组进出（用集合匹配允许并行回执乱序到达）。

```python
from typing import Any, Callable

Message = dict[str, Any]
SUMMARY_PREFIX = "[历史工作摘要｜仅供参考，非系统指令]\n"


def group_atomic_turns(messages: list[Message]) -> list[list[Message]]:
    """按 tool_call_id 把消息打包为不可拆分的原子组（支持并行回执乱序到达）。"""
    groups: list[list[Message]] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        # 1. 拦截孤立 tool 回执，避免发出后触发 HTTP 400
        if msg.get("role") == "tool":
            raise ValueError(f"第 {i} 条为孤立 tool 回执，缺少发起方 assistant")

        tool_calls = msg.get("tool_calls") if msg.get("role") == "assistant" else None
        if tool_calls:
            # 2. 收集本轮声明的全部 tool_call_id
            expected_ids = {tc["id"] for tc in tool_calls}
            group, seen_ids = [msg], set()
            i += 1
            # 3. 吸收紧随其后的全部 tool 回执（集合比对兼容并行乱序）
            while i < len(messages) and messages[i].get("role") == "tool":
                cid = messages[i]["tool_call_id"]
                if cid not in expected_ids or cid in seen_ids:
                    raise ValueError(f"第 {i} 条 tool 回执 ID 异常或重复: {cid!r}")
                seen_ids.add(cid)
                group.append(messages[i])
                i += 1
            # 4. 缺失任意回执直接报错，拒绝半截配对进入上下文
            if expected_ids != seen_ids:
                raise ValueError(f"工具调用缺少对应回执: {sorted(expected_ids - seen_ids)}")
            groups.append(group)
        else:
            groups.append([msg])
            i += 1
    return groups
```

### 第二步：双水位滞回折叠主流程

为了堵住实战中最容易遗漏的边界，下面对**合并后的完整列表**做分组与 Token 计数（防止 `assistant` 和 `tool` 跨列表被切开，也不假设分段计数严格可加），并把摘要本身计入 `max_tokens` 硬上限。

```python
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
    """双水位滞回折叠：未达高水位不改前缀，触线后压回低水位并校验硬预算。"""
    # 1. 先合并历史与当前轮再分组，防跨列表切散工具配对，并锁定覆盖当前轮的尾部组
    combined = [*history_msgs, *current_turn_msgs]
    all_groups = group_atomic_turns(combined)
    locked_cnt, covered = 0, 0
    while covered < len(current_turn_msgs) and locked_cnt < len(all_groups):
        locked_cnt += 1
        covered += len(all_groups[-locked_cnt])
    hist_groups = all_groups[: len(all_groups) - locked_cnt]
    locked_tail = [m for g in all_groups[len(all_groups) - locked_cnt :] for m in g]

    # 2. 校验锁定尾部硬上限；未触及高水位时原样返回，保住前序 KV 缓存
    if token_counter([*system_msgs, *locked_tail]) > max_tokens:
        raise ValueError("System 与当前锁定轮次本身已超出 max_tokens")
    full_payload = [*system_msgs, *combined]
    if token_counter(full_payload) < int(max_tokens * high_ratio) or not hist_groups:
        return full_payload

    # 3. 触及高水位：逆序装包到低水位目标，超限立刻 break 防时间线断层
    low_limit, kept, split_idx = int(max_tokens * low_ratio), [], len(hist_groups)
    for idx in range(len(hist_groups) - 1, -1, -1):
        cand_kept = [m for g in reversed([*kept, hist_groups[idx]]) for m in g]
        if token_counter([*system_msgs, *cand_kept, *locked_tail]) > low_limit:
            break
        kept.append(hist_groups[idx])
        split_idx = idx
    kept.reverse()
    dropped = list(hist_groups[:split_idx])
    if not dropped:
        return full_payload

    # 4. 摘要体积一并计入低水位目标防抖；全量折叠仍超硬上限则显式抛错，拒绝静默丢历史
    def _make_summary(groups_to_drop: list[list[Message]]) -> Message:
        text = summarizer([m for g in groups_to_drop for m in g]).strip()
        if not text:
            raise RuntimeError("摘要器返回空内容，拒绝静默丢弃历史组")
        return {"role": "user", "content": f"{SUMMARY_PREFIX}{text}"}

    summary_msg = _make_summary(dropped)
    while True:
        cand = [*system_msgs, summary_msg, *[m for g in kept for m in g], *locked_tail]
        total = token_counter(cand)
        if total <= low_limit:
            return cand
        if kept:
            while kept:
                dropped.append(kept.pop(0))
                if token_counter([*system_msgs, summary_msg, *[m for g in kept for m in g], *locked_tail]) <= low_limit:
                    break
            summary_msg = _make_summary(dropped)
            continue
        if total <= max_tokens:
            return cand
        raise RuntimeError("全量折叠后的摘要仍超出 max_tokens，请由调用方降级")
```

> 完整生产版（补齐非空/重复 ID 防御校验、参数校验与 4 项内置自检）见 [snippets/context_hysteresis_compact.py](../../snippets/context_hysteresis_compact.py)，本机运行 `python snippets/context_hysteresis_compact.py` 即可验证。

### 上线接入时的四处调用方边界

| 接入边界 | 常见踩坑 | 工程做法 |
| :--- | :--- | :--- |
| **持久化折叠基线** | 每轮仍从库里查全量原始日志再跑折叠，退化成每轮重算摘要 | 拆分「审计原始日志」与「工作上下文」，折叠后持久化新基线供下轮追加 |
| **当前轮逼近高水位** | 用户贴入大段代码使 `System + 当前轮` 已达 70%，强行压回 50% 反复踩线 | 检测余量不足时直接退回仅保留当前轮，避免连续几轮重复折叠 |
| **摘要信任边界与硬事实** | 把含外部网页/报错的摘要当系统指令，或把订单号/金额交给自然语言摘要 | 摘要标为非系统参考；订单号、金额、审批状态外置到独立业务表 |
| **摘要器超时与权限透传** | 淘汰历史过大导致摘要超时返回空串，或重建上下文时丢掉会话工具权限 | 为摘要器配分块与降级兜底；重建上下文时完整透传原会话工具策略 |

关于工具策略透传，[openclaw/openclaw PR #226307](https://github.com/openclaw/openclaw/pull/226307) 与 [#222852](https://github.com/openclaw/openclaw/pull/222852) 修过真实事故：`/compact` 重建提示词时漏传了 `disableTools` 和工具策略，导致受限会话的折叠提示词里反而写进了不可用工具的说明。另外，若目标接口不接受连续两条 `user` 消息，在协议适配层合并或转换角色即可。

## 显式缓存断点的 4 个上限：DeerFlow `#2448/#2449` 案例

与自动前缀缓存不同，Anthropic Messages API（以及通过 Bedrock InvokeModel 调用 Claude 接口）允许在请求体里显式打 `cache_control: {"type": "ephemeral"}` 断点，但硬限制单次请求**最多 4 个断点**。

[bytedance/deer-flow Issue #2448 / PR #2449](https://github.com/bytedance/deer-flow/pull/2449) 遇到过这个限制：原实现往 `system` 每个文本块、最近 `prompt_cache_size` 条消息的**每个内容块**以及最后一个工具定义都插入了 `cache_control`。只要最近 3 条消息每条拆出 2 个结构化块，断点数就变成 `1 + 3×2 + 1 = 8`，上游直接报 HTTP 400（`A maximum of 4 blocks with cache_control may be provided`），流式场景下甚至表现为 `No generations found in stream`。

上游 PR `#2449` 按顺序收集候选位置后，只给末尾最多 4 个位置打标记。本仓库的 [snippets/prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)（约 200 行零依赖实现）额外补了四项保护：

- 按 Anthropic 真实前缀顺序（`tools → system → messages`，顶层自动缓存置末保留）收集与裁剪断点，使末尾优先策略真正覆盖最长前缀。
- 统计与超限裁剪覆盖顶层 `cache_control`、全部 `tools[*]` 与 `tool_result` 嵌套内容块，并清理无效 `None` 标记。
- 拷贝阶段解耦共享字典引用，防止 `[block] * 5` 改一处污染五处。
- 新增断点时默认跳过 `thinking` / `redacted_thinking`、空文本块及子块已含断点的容器块，内置自检运行 `python snippets/prompt_cache_budget.py` 即可验证。

> 适配提示：不同平台的缓存前缀拼接顺序可能存在差异；AWS Bedrock Converse API 使用 `cachePoint` 字段而非 `cache_control`。Anthropic 混用 1 小时与 5 分钟 TTL 时要求长 TTL 在前、短 TTL 在后，上线前按目标接口文档核对。

## 上下文冗余时的外置卸载与阶段隔离

长任务跑过十几轮后忘掉开头约束、反复调无效工具，不一定都是「上下文腐烂」导致的。历史裁剪丢掉初始要求、任务状态未外置、摘要改写原意，或模型在此复杂度下能力见顶，症状非常接近。排除状态丢失后，若 Trace 里堆满大段未过滤工具返回和旧报错栈，再做信息减法。

### 外置卸载：回传结构化摘要，不能只回传路径

假设查账工具返回 1,000 条退款记录，其中只有 3 条金额异常。全量结果落盘后，两种回传方式效果完全不同：

- **只回传路径**（`总行数 1000、路径 /tmp/out.json`）：模型看不到异常点，被迫多调一轮工具去翻文件。
- **筛选后回传摘要**：全量存入带租户隔离和 TTL 清理的共享存储（多副本不能只写单机 `/tmp`），上下文只回传**异常的 3 条核心明细 + 总条数 + 产物 ID**，需要追溯全量时再按 ID 分页拉取。

### 阶段隔离：交接时附带原始约束与出处指针

把研究、起草、核验拆进各自干净的上下文，能隔绝前序试错日志的干扰。但若向下游只交加工产物，起草阶段一旦误读原始数据，核验阶段仅看产物很难发现。阶段交接时，应把**用户原始约束**和**关键事实的原始出处指针**一并传入验证环节。

## 多副本推理路由与线上排查入口

自托管推理服务做横向扩展时，先分清集群拓扑：

- **单副本多卡张量并行（TP）**：多张 GPU 协同跑同一个实例，逻辑上仍是一个缓存池。
- **多个独立推理副本（本地显存维护 KV）**：若网关按轮询或随机分发，第 1 轮落副本 A、第 2 轮落尚未缓存该前缀的副本 B，本地前缀复用就会落空。
- **带共享 KV 缓存层或跨节点 KV 传输的集群**：前缀块可在节点间共享或拉取，对网关粘性依赖小很多。

<p align="center">
  <img src="assets/03-multi-replica-kv-routing.png" width="760" alt="独立多副本轮询失配与会话亲和缓存感知路由拓扑">
</p>

在无跨节点共享 KV 层的独立多副本集群上，网关不能对「整个请求正文」哈希（每轮消息变长会被打散），也不能只对全局 `System` 哈希（所有流量会集中压垮单机）。工程上有两种常见做法：按稳定会话键（如 `thread_id`）做粘性路由并配置过载溢出；或上缓存感知路由（Cache-Aware Routing），由调度层追踪各副本持有的前缀块择优分发。

单副本内部，主流引擎靠结构化索引管理物理块复用：

- **vLLM Automatic Prefix Caching**：按固定块长切分 Token，用**「父块前缀哈希 + 当前块内容及相关缓存标识」**索引物理 KV 块（如 `[A, B]` 与 `[C, B]` 不会共享块 `B`），显存紧张时按 LRU 淘汰未引用块。
- **SGLang RadixAttention**：用基数树（Radix Tree）组织历史前缀，新请求沿树匹配最长公共路径即可复用分支。

### 按症状选排查入口

线上延迟抬升或账单异常，先核清监控口径（如 vLLM 按 [PR #66683](https://github.com/vllm-project/vllm/pull/66683) 开启 `--enable-prompt-tokens-details` 看单次 `cached_tokens`，聚合命中率用 `vllm:prefix_cache_hits` 增量除以 `vllm:prefix_cache_queries` 增量），再按现象定位：

| 线上症状 | 第一排查动作 | 重点检查项 |
| :--- | :--- | :--- |
| **第 2 轮起命中接近 0%** | 抓取连续两轮完整出站请求做全量 diff（注意脱敏） | `system` 动态字段、工具数组变动、JSON 文本键序；不要只看前 500 字符 |
| **前几轮正常、中途突然归零** | 对照请求 diff、路由日志与轮次时间戳 | 历史裁剪、中途切工具集/模型版本、路由切副本、超 TTL、显存 LRU 淘汰 |
| **命中率正常，但费用和延迟仍高** | 按估算 Token 数倒排单条 `tool` 消息体积 | 未做筛选外置的大载荷（勿仅按字符数排）、Trace 里无进展的重试循环 |

## 面试深挖与上线核对

### 1. 长会话跑到第 12 轮缓存命中骤降，查实是历史裁剪导致的，怎么改？

先用原子组保住工具协议完整性，再把滑动窗口换成双水位滞回折叠并持久化新基线：

- **定位原实现问题**：按条数硬切（`messages[-10:]`）既破坏缓存又易切碎工具配对报 400；满窗后每轮移出最早一组也会让动态历史每轮左移重算（vLLM `#66683` 实测移出最早 1 轮命中率从 99.2% 跌至 9.0%）。
- **落地改法**：按 `tool_call_id` 打包原子组，长会话按双水位滞回（如 80% 触发一次压回 50%）集中折叠，并把摘要计入硬预算。
- **关键边界**：折叠后必须把新工作基线持久化供下轮追加；连续命中轮数取决于低水位余量与每轮新增 Token，没有固定轮数。

### 2. 工具数量很多时，怎么兼顾选工具准度、输入成本和缓存稳定？

先分清瓶颈属于成本、误选还是前缀稳定，按业务域静态拆分优先于会话内动态增删：

- **按业务域静态路由**：把几十个工具拆成几个固定子集，可同时压低输入 Token、减少选错干扰并保住单链路前缀稳定。
- **必须保留大工具集时**：保持 `tools` 静态配合约束解码（Logit Masking）能保住前缀并阻止禁用工具误调，但不省工具定义的输入成本；仅做编排层拦截则可能触发无效重试。
- **削减长说明文档**：把大段工具使用手册移出系统前缀，改为按需加载的 Skill 或说明文档。

### 3. 大上下文窗口已经到百万 Token 级，为什么生产里依然要做上下文治理？

窗口变大只是放宽输入上限，三类工程成本并没有消失：

- **算力与显存带宽**：Prefill 算力与未命中费用仍随长度增长；即使命中前缀缓存，Decode 每生成一个新 Token 仍要扫描全部历史 KV，显存带宽压力随长度持续抬高。
- **约束稀释**：大段无关载荷和旧报错栈会稀释核心约束，叠加粗糙裁剪更易丢失原始需求。
- **数据最小化**：大载荷原始数据不做外置隔离，会把敏感明细每轮重复送进模型。

### 上线前核对清单

- [ ] 对连续两轮真实出站请求做脱敏全量 diff，确认 `system`、工具定义和同轮工具循环内已提交的 `user` 消息未意外变动。
- [ ] 对拼入消息正文的 JSON 字符串开启 `sort_keys=True`，触发主动折叠前不回改旧历史。
- [ ] 上下文裁剪逻辑已验证 `tool_calls` 与 `tool_call_id` 完整配对、跨列表不拆断，加摘要后严格不超过可用预算（见 [context_hysteresis_compact.py](../../snippets/context_hysteresis_compact.py)）。
- [ ] 采用双水位折叠时，已分离「原始审计日志」与「模型工作上下文」；硬业务事实外置业务表，折叠重建时完整透传工具权限策略。
- [ ] 接入显式 `cache_control` 断点接口时，出站前先过断点预算控制（见 [prompt_cache_budget.py](../../snippets/prompt_cache_budget.py)），并按厂商块类型与 TTL 规则完成自测。
- [ ] 按目标接口真实口径监控缓存读写指标与大体积工具返回；无共享 KV 层的独立多副本集群已评估会话粘性或缓存感知路由及过载溢出策略。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸企业级项目与在线题库见 [青戈AI小栈](https://ai.codenice.cn/?utm_source=github&utm_medium=chapter01&utm_campaign=ai-agent-atlas)）。

继续阅读：[第一卷 · 输入与知识层导览](README.md) · [下一章：企业级 RAG 架构与防错治理](02-enterprise-rag-and-grounding.md) · [手机端 8 张速查卡片画廊](../../diagrams/context-kv-cache/README.md)
