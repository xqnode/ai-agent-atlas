"""可直接复制的 Prompt Cache 断点预算控制器。

真实上游参考：
- bytedance/deer-flow Issue #2448 / PR #2449（系统提示 + 多块消息 + 工具定义叠加导致
  cache_control 断点超过 Anthropic 4 个上限，触发 HTTP 400）

解决两个常见漏算坑：
1. 选「最近 N 条消息」不等于「最多 N 个断点」——单条多模态/多段消息拆成 3 个 content block
   就会吃掉 3 个断点。
2. 如果上游中间件或调用方已经提前写入了部分 ``cache_control``，本函数会先统计已有标记数，
   只消费剩余预算（并保留全部原始正文），确保整份请求体总断点数严格不超过 ``max_breakpoints``。
"""

from __future__ import annotations

import copy
from typing import Any

EPHEMERAL_MARKER: dict[str, str] = {"type": "ephemeral"}


def _iter_blocks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """按系统提示 -> 历史消息块 -> 最后一个工具定义的顺序收集可挂载断点的字典块。"""
    blocks: list[dict[str, Any]] = []

    system = payload.get("system")
    if isinstance(system, list):
        blocks.extend(item for item in system if isinstance(item, dict))

    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, list):
                blocks.extend(part for part in content if isinstance(part, dict))

    tools = payload.get("tools")
    if isinstance(tools, list) and tools and isinstance(tools[-1], dict):
        blocks.append(tools[-1])

    return blocks


def count_cache_breakpoints(payload: dict[str, Any]) -> int:
    """统计出站请求体中当前已存在的 cache_control 断点总数。"""
    return sum(1 for block in _iter_blocks(payload) if "cache_control" in block)


def apply_cache_breakpoints(
    payload: dict[str, Any],
    *,
    max_breakpoints: int = 4,
) -> dict[str, Any]:
    """返回添加断点后的新请求体拷贝，保证总断点数严格 <= max_breakpoints。"""
    if max_breakpoints < 0:
        raise ValueError("max_breakpoints 不能为负数")

    result = copy.deepcopy(payload)
    blocks = _iter_blocks(result)
    existing_count = sum(1 for b in blocks if "cache_control" in b)

    # 若外部组件已写入超过上限的标记，从最靠前（前缀最容易重算或由调用方叠放）的标记依次裁剪至上限内
    if existing_count > max_breakpoints:
        overflow = existing_count - max_breakpoints
        for block in blocks:
            if overflow == 0:
                break
            if "cache_control" in block:
                del block["cache_control"]
                overflow -= 1
        return result

    remaining = max_breakpoints - existing_count
    if remaining == 0:
        return result

    # 从后往前挑选尚未标记的块，优先把缓存前缀锚定在最新上下文末尾与最后一个工具处
    unmarked = [b for b in blocks if "cache_control" not in b]
    for block in unmarked[-remaining:]:
        block["cache_control"] = dict(EPHEMERAL_MARKER)
    return result


if __name__ == "__main__":
    sample = {
        "system": [{"type": "text", "text": "You are a helpful assistant."}],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Find "},
                    {"type": "text", "text": "order "},
                    {"type": "text", "text": "42."},
                ],
            }
        ],
        "tools": [{"name": "get_order", "description": "Fetch order details"}],
    }
    patched = apply_cache_breakpoints(sample, max_breakpoints=4)
    print(f"5 个候选块预算裁剪后断点数：{count_cache_breakpoints(patched)}（上限 4）")
