"""长会话原子分组与双水位滞回折叠参考实现（零第三方依赖）。

解决两起常见线上事故：
1. 固定条数切片（如 messages[-10:]）把 assistant(tool_calls) 与 tool 回执切散，触发 HTTP 400；
2. 滑动窗口每轮移出最早 1 组历史，导致紧跟 System 后的动态历史前缀每轮失配重算。

对齐工程实践：
- vercel/eve PR #8244（按 Token 预算保留完整交互轮，禁止切散工具配对）
- vllm-project/vllm PR #66683（移出最早 1 轮导致前缀命中率从 99.2% 跌至 9.0%）

直接运行内置自检：
    python snippets/context_hysteresis_compact.py
"""

from __future__ import annotations

import sys
from typing import Any, Callable

Message = dict[str, Any]
# 显式标记摘要来自非可信历史上下文，防止被下游误当成系统指令
SUMMARY_PREFIX = "[历史工作摘要｜仅供参考，非系统指令]\n"


def _require_non_empty_id(value: Any, label: str) -> str:
    """校验 tool_call 相关 ID 必须为非空字符串，尽早拦截脏数据。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须为非空字符串，当前值: {value!r}")
    return value


def group_atomic_turns(messages: list[Message]) -> list[list[Message]]:
    """按 tool_call_id 完整性把消息打包为不可拆分的原子组（支持并行回执乱序到达）。"""
    groups: list[list[Message]] = []
    i = 0

    while i < len(messages):
        msg = messages[i]
        role = msg.get("role")

        # 1. 孤立 tool 回执找不到发起方，若原样发给模型接口会直接报 HTTP 400
        if role == "tool":
            raise ValueError(f"第 {i} 条消息为孤立 tool 回执，缺少发起方 assistant(tool_calls)")

        tool_calls = msg.get("tool_calls") if role == "assistant" else None
        if tool_calls:
            # 2. 收集本条 assistant 声明的全部 tool_call_id，并拒绝重复 ID
            expected_ids: set[str] = set()
            for tc in tool_calls:
                raw_id = tc.get("id") if isinstance(tc, dict) else None
                cid = _require_non_empty_id(raw_id, f"第 {i} 条 tool_calls.id")
                if cid in expected_ids:
                    raise ValueError(f"第 {i} 条 assistant 消息存在重复 tool_call id: {cid!r}")
                expected_ids.add(cid)

            # 3. 收集紧随其后的全部 tool 回执；用集合比对允许并行回执乱序到达
            group = [msg]
            seen_ids: set[str] = set()
            i += 1
            while i < len(messages) and messages[i].get("role") == "tool":
                call_id = _require_non_empty_id(
                    messages[i].get("tool_call_id"),
                    f"第 {i} 条 tool_call_id",
                )
                if call_id not in expected_ids:
                    raise ValueError(f"第 {i} 条 tool 回执包含未知 tool_call_id: {call_id!r}")
                if call_id in seen_ids:
                    raise ValueError(f"第 {i} 条 tool 回执重复出现 tool_call_id: {call_id!r}")
                seen_ids.add(call_id)
                group.append(messages[i])
                i += 1

            # 4. 缺少任意回执即报错，避免半截工具调用进入上下文
            missing = expected_ids - seen_ids
            if missing:
                raise ValueError(f"工具调用缺少对应 tool 回执: {sorted(missing)}")
            groups.append(group)
        else:
            # 普通 user / assistant 文本消息各自成组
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
    """双水位滞回折叠：保证工具配对完整、淘汰组不静默丢失、输出严格 <= max_tokens。

    说明：
    - max_tokens 应为扣除工具定义、固定模板和预留输出后的消息可用预算；
    - 本函数返回新列表，调用方在触发折叠后须持久化新的工作上下文基线。
    """
    if max_tokens <= 0:
        raise ValueError("max_tokens 必须大于 0")
    if not (0.0 <= low_ratio <= high_ratio <= 1.0):
        raise ValueError("水位参数必须满足 0.0 <= low_ratio <= high_ratio <= 1.0")

    # 1. 先合并历史与当前轮再分组，避免 assistant(tool_calls) 与 tool 跨列表被切开
    combined = [*history_msgs, *current_turn_msgs]
    all_groups = group_atomic_turns(combined)

    # 2. 锁定覆盖整个 current_turn_msgs 的尾部原子组；若跨边界则自动把发起方一并锁进尾部
    locked_tail_count = 0
    covered_msgs = 0
    while covered_msgs < len(current_turn_msgs) and locked_tail_count < len(all_groups):
        locked_tail_count += 1
        covered_msgs += len(all_groups[-locked_tail_count])

    history_groups = all_groups[: len(all_groups) - locked_tail_count]
    locked_tail = [m for g in all_groups[len(all_groups) - locked_tail_count :] for m in g]

    # 3. 直接对完整拼接列表计数，不假设分段计数严格可加（避免模板边界开销漏算）
    if token_counter([*system_msgs, *locked_tail]) > max_tokens:
        raise ValueError("System 与当前锁定轮次本身已超出 max_tokens 硬上限")

    # 4. 未触及高水位时原样返回，保持前序前缀零改动以连续命中 KV 缓存
    full_payload = [*system_msgs, *combined]
    high_limit = int(max_tokens * high_ratio)
    if token_counter(full_payload) < high_limit or not history_groups:
        return full_payload

    # 5. 触及高水位：逆序保留最新连续历史直到低水位目标；一旦超限立刻 break 防时间线断层
    low_limit = int(max_tokens * low_ratio)
    kept_groups: list[list[Message]] = []
    split_idx = len(history_groups)

    for idx in range(len(history_groups) - 1, -1, -1):
        candidate_kept = [m for g in reversed([*kept_groups, history_groups[idx]]) for m in g]
        if token_counter([*system_msgs, *candidate_kept, *locked_tail]) > low_limit:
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

    # 6. 把摘要一并计入低水位目标；未落回低水位时批量把最旧保留组并入摘要再重算，
    #    避免折叠后总长仍逼近或超过高水位而导致下一轮继续重算；保留组清空后在 <= max_tokens 内放行
    summary_msg = _build_summary(dropped_groups)
    while True:
        kept_msgs = [m for g in kept_groups for m in g]
        candidate = [*system_msgs, summary_msg, *kept_msgs, *locked_tail]
        total = token_counter(candidate)
        if total <= low_limit:
            return candidate
        if kept_groups:
            while kept_groups:
                dropped_groups.append(kept_groups.pop(0))
                probe_kept = [m for g in kept_groups for m in g]
                if token_counter([*system_msgs, summary_msg, *probe_kept, *locked_tail]) <= low_limit:
                    break
            summary_msg = _build_summary(dropped_groups)
            continue
        if total <= max_tokens:
            return candidate
        raise RuntimeError("全量历史折叠后的摘要仍超出 max_tokens 硬上限，请由调用方二次压缩或降级")


def _demo_counter(msgs: list[Message]) -> int:
    return sum(len(str(m.get("content", ""))) + 20 for m in msgs)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    sys_msgs: list[Message] = [{"role": "system", "content": "你是财务对账助手。"}]

    # 自检 1：并行工具调用乱序回执可打包为单个原子组
    parallel_history: list[Message] = [
        {"role": "user", "content": "查两个订单"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1"}, {"id": "c2"}],
        },
        {"role": "tool", "tool_call_id": "c2", "content": "ORD-2 正常"},
        {"role": "tool", "tool_call_id": "c1", "content": "ORD-1 正常"},
    ]
    groups = group_atomic_turns(parallel_history)
    assert len(groups) == 2 and len(groups[1]) == 3

    # 自检 2：触及高水位后折叠并压回低水位目标（<= 225），且摘要带非系统指令前缀
    long_history: list[Message] = [
        {"role": "user", "content": "A" * 120},
        {"role": "assistant", "content": "B" * 120},
        {"role": "user", "content": "C" * 120},
        {"role": "assistant", "content": "D" * 120},
    ]
    cur_turn: list[Message] = [{"role": "user", "content": "最新问题"}]
    compacted = compact_with_hysteresis(
        sys_msgs,
        long_history,
        cur_turn,
        max_tokens=450,
        token_counter=_demo_counter,
        summarizer=lambda dropped: f"已压缩 {len(dropped)} 条历史",
    )
    assert _demo_counter(compacted) <= int(450 * 0.50)
    assert compacted[1]["content"].startswith(SUMMARY_PREFIX)

    # 自检 3：跨列表边界（assistant 在 history，tool 在 current_turn）不拆散
    cross_out = compact_with_hysteresis(
        sys_msgs,
        [
            {"role": "user", "content": "X" * 200},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "cx"}]},
        ],
        [{"role": "tool", "tool_call_id": "cx", "content": "ok"}],
        max_tokens=300,
        token_counter=_demo_counter,
        summarizer=lambda _: "摘要",
    )
    assert any(m.get("tool_calls") for m in cross_out)
    assert any(m.get("tool_call_id") == "cx" for m in cross_out)

    # 自检 4：摘要器返回空串必须显式抛错，禁止静默丢弃历史
    try:
        compact_with_hysteresis(
            sys_msgs,
            long_history,
            cur_turn,
            max_tokens=450,
            token_counter=_demo_counter,
            summarizer=lambda _: "   ",
        )
        raise AssertionError("空摘要应抛出 RuntimeError")
    except RuntimeError:
        pass

    print(
        f"自检通过：并行乱序原子组={len(groups)} | "
        f"滞回折叠后估算长度={_demo_counter(compacted)}/450 | "
        f"跨边界配对完整 | 空摘要拒绝静默丢历史"
    )
