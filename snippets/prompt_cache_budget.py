"""可直接复制的 Prompt Cache 断点预算控制器（零第三方依赖）。

真实上游参考：
- bytedance/deer-flow Issue #2448 / PR #2449：原实现把 ``cache_control`` 注入了
  每个 system 文本块、最近 N 条消息的每个内容块及最后一个工具定义，多段消息叠加
  触发 Anthropic / AWS Bedrock 的 4 断点硬上限并报 HTTP 400。上游修复为按文档
  顺序收集候选块，仅保留末尾最多 4 个断点以覆盖最长前缀。

本控制器在上游修复基础上额外补充了四项防御边界：
1. 按 Anthropic 真实缓存评估顺序（``tools`` -> ``system`` -> ``messages``，顶层自动缓存置末保留）
   收集与裁剪断点，使末尾优先策略真正覆盖最长前缀；
2. 统计与裁剪覆盖顶层 ``cache_control``、全部 ``tools[*]`` 及 ``tool_result`` 嵌套 ``content`` 块，
   并清理无效的 ``cache_control: None`` 字段；
3. 克隆阶段消除共享字典别名（如 ``[block] * 5``），保证修改单处不会连带污染多处；
4. 新增标记时默认跳过 ``thinking`` / ``redacted_thinking``、空文本块及子块已含断点的容器块（厂商 TTL 顺序与完整协议校验仍需按对应接口核对）。
"""

from __future__ import annotations

import copy
import sys
from typing import Any

EPHEMERAL_MARKER: dict[str, str] = {"type": "ephemeral"}
NON_CACHEABLE_BLOCK_TYPES: frozenset[str] = frozenset({"thinking", "redacted_thinking"})


def _clone_without_aliasing(obj: Any) -> Any:
    """递归拷贝容器结构，消除列表/字典间共享同一 dict 引用的别名副作用。"""
    if isinstance(obj, dict):
        return {k: _clone_without_aliasing(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clone_without_aliasing(item) for item in obj]
    return copy.deepcopy(obj)


def _has_active_cache_control(block: dict[str, Any]) -> bool:
    """判断块上是否存在有效 cache_control 断点（显式 None 不算有效断点）。"""
    return block.get("cache_control") is not None


def _has_active_cache_control_recursive(block: dict[str, Any]) -> bool:
    """判断块自身或其嵌套 content 子块中是否已存在有效 cache_control 断点。"""
    if _has_active_cache_control(block):
        return True
    nested = block.get("content")
    if isinstance(nested, list):
        return any(
            _has_active_cache_control_recursive(part)
            for part in nested
            if isinstance(part, dict)
        )
    return False


def _is_cacheable_candidate(block: dict[str, Any]) -> bool:
    """判断块是否允许新增 cache_control（跳过思考块与空文本块，避免触发上游 HTTP 400）。"""
    block_type = block.get("type")
    if block_type in NON_CACHEABLE_BLOCK_TYPES:
        return False
    if block_type == "text":
        text = block.get("text")
        if not isinstance(text, str) or not text.strip():
            return False
    return True


def _collect_content_blocks(content: Any, out: list[dict[str, Any]], *, recurse_nested: bool) -> None:
    """收集消息 content 列表中的块；按需递归进入 tool_result 等嵌套 content 列表。"""
    if not isinstance(content, list):
        return
    for part in content:
        if not isinstance(part, dict):
            continue
        out.append(part)
        if recurse_nested and isinstance(part.get("content"), list):
            _collect_content_blocks(part["content"], out, recurse_nested=True)


def _iter_all_blocks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """按 Anthropic 缓存前缀顺序收集所有可能带 cache_control 的位置（覆盖嵌套内容块）。

    顺序为：全部 tools -> system -> messages（含 tool_result 嵌套块）-> 顶层自动缓存。
    超限裁剪从前向后删，优先裁掉前缀更短的早期断点，保留靠后的长前缀与顶层自动缓存。
    """
    blocks: list[dict[str, Any]] = []

    tools = payload.get("tools")
    if isinstance(tools, list):
        blocks.extend(tool for tool in tools if isinstance(tool, dict))

    system = payload.get("system")
    if isinstance(system, list):
        blocks.extend(item for item in system if isinstance(item, dict))

    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, dict):
                _collect_content_blocks(msg.get("content"), blocks, recurse_nested=True)

    if "cache_control" in payload:
        blocks.append(payload)

    return blocks


def _iter_placement_candidates(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """按 Anthropic 真实前缀顺序（tools[-1] -> system -> messages）收集可新增断点的位置。

    配合 ``unmarked[-remaining:]`` 优先取末尾候选：名额紧张时优先把断点落在最新消息末尾，
    一次覆盖 tools + system + 历史消息的最长前缀。若目标平台拼接顺序不同，请按协议调整顺序。
    """
    blocks: list[dict[str, Any]] = []

    tools = payload.get("tools")
    if isinstance(tools, list) and tools and isinstance(tools[-1], dict):
        blocks.append(tools[-1])

    system = payload.get("system")
    if isinstance(system, list):
        blocks.extend(item for item in system if isinstance(item, dict))

    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, dict):
                _collect_content_blocks(msg.get("content"), blocks, recurse_nested=False)

    return [b for b in blocks if _is_cacheable_candidate(b)]


def count_cache_breakpoints(payload: dict[str, Any]) -> int:
    """统计出站请求体中（含顶层、全部工具及嵌套内容块）当前有效的 cache_control 断点总数。"""
    return sum(1 for block in _iter_all_blocks(payload) if _has_active_cache_control(block))


def apply_cache_breakpoints(
    payload: dict[str, Any],
    *,
    max_breakpoints: int = 4,
) -> dict[str, Any]:
    """返回新增或裁剪断点后的独立请求体拷贝，保证总断点数严格 <= max_breakpoints。"""
    if max_breakpoints < 0:
        raise ValueError("max_breakpoints 不能为负数")

    # 去别名克隆，避免 [block] * 5 这类共享字典引用导致一次赋值打满多处断点
    result = _clone_without_aliasing(payload)
    all_blocks = _iter_all_blocks(result)
    # 清理显式传入的无效 cache_control: None，避免误占预算或污染出站请求
    for block in all_blocks:
        if "cache_control" in block and block["cache_control"] is None:
            del block["cache_control"]

    existing_count = sum(1 for b in all_blocks if _has_active_cache_control(b))

    # 已有断点超限时，按前缀从短到长优先裁掉靠前的旧断点，保留更靠后的长前缀与顶层自动缓存
    if existing_count > max_breakpoints:
        overflow = existing_count - max_breakpoints
        for block in all_blocks:
            if overflow == 0:
                break
            if _has_active_cache_control(block):
                del block["cache_control"]
                overflow -= 1
        assert count_cache_breakpoints(result) <= max_breakpoints
        return result

    remaining = max_breakpoints - existing_count
    if remaining == 0:
        return result

    # 仅使用剩余名额，按 tools -> system -> messages 取末尾候选，且跳过子块已带断点的容器块
    unmarked = [
        b
        for b in _iter_placement_candidates(result)
        if not _has_active_cache_control_recursive(b)
    ]
    for block in unmarked[-remaining:]:
        block["cache_control"] = dict(EPHEMERAL_MARKER)

    assert count_cache_breakpoints(result) <= max_breakpoints
    return result


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # 自检 1：多块消息 + 1 个工具共 5 个候选位置，新增标记不超过 4
    sample_new = {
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
    patched_new = apply_cache_breakpoints(sample_new, max_breakpoints=4)
    assert count_cache_breakpoints(patched_new) == 4

    # 自检 2：顶层 + 前置工具 + 多块消息已带 6 个断点时，必须裁回 <= 4
    sample_overflow = {
        "cache_control": dict(EPHEMERAL_MARKER),
        "system": [{"type": "text", "text": "sys", "cache_control": dict(EPHEMERAL_MARKER)}],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "a", "cache_control": dict(EPHEMERAL_MARKER)},
                    {"type": "text", "text": "b", "cache_control": dict(EPHEMERAL_MARKER)},
                ],
            }
        ],
        "tools": [
            {"name": "t1", "cache_control": dict(EPHEMERAL_MARKER)},
            {"name": "t2", "cache_control": dict(EPHEMERAL_MARKER)},
        ],
    }
    patched_overflow = apply_cache_breakpoints(sample_overflow, max_breakpoints=4)
    assert count_cache_breakpoints(patched_overflow) == 4

    # 自检 3：共享同一 dict 引用的 5 个块，仍严格守住 4 断点上限
    shared = {"type": "text", "text": "dup"}
    patched_aliased = apply_cache_breakpoints(
        {"messages": [{"role": "user", "content": [shared] * 5}]},
        max_breakpoints=4,
    )
    assert count_cache_breakpoints(patched_aliased) == 4
    assert "cache_control" not in shared

    print("自检通过：新增截顶=4 | 已有超限裁剪=4 | 共享字典去别名=4（上限 4）")
