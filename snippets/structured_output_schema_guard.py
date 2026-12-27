"""JSON Schema 严格规范化、抗围栏安全提取、客户端强类型校验与有界自修正（零第三方依赖）。

解决六类真实 Structured Output 生产故障：
1. 仅把 JSON Schema 发给模型却不在应用侧二次校验，模型漏必填字段、越枚举值或塞入额外字段被直接放行入库
   （对齐 pydantic/pydantic-ai PR #14456）；
2. Strict Schema 转换时漏转 `$defs`/`definitions`、递归 `$ref` 展开成循环字典触发深度报错、URI 百分号编码
   引用解错目标，或把可选非空字段拓宽成 nullable 后未清理合成的 `null` 值
   （对齐 openai/openai-agents-python PR #6913 / #6251 / #6830 / #5272；TanStack/ai PR #2079）；
3. 模型把结构化 JSON 包在 Markdown 代码围栏里，或在合法 JSON 后追加解释文字/第二份重复对象，直接 `json.loads`
   报错且错误日志截断前 200 字符导致无法排障（对齐 pydantic/pydantic-ai PR #14145；TanStack/ai PR #1500）；
4. 触及 `max_tokens` 被腰斩（`finish_reason="length"`）的半截 JSON 仍被送进盲目语法重试，白烧额度撞同一天花板
   （对齐 vercel/ai PR #26521）；
5. 校验失败自修正时把引用模型原始输出的纠偏文本发进 `developer`/`system` 角色，造成不可信输出权威提权
   （对齐 pydantic/pydantic-ai PR #19547）；
6. 直接裸解析不可信 JSON 未拦截重复键、`NaN`/`Inf`/`1e400` 溢出与原型污染键（`__proto__`/`constructor`）
   （对齐 vercel/ai PR #26731；同时避免流式逐块重解析造成的 O(n^2) 开销，见 pydantic-ai #15188）。

能力边界说明：
- 本模块实现 JSON Schema 常用子集（`type`、`enum`、`const`、`required`、`properties`、`additionalProperties`、
  `items`、长度/数值范围、`pattern`、`anyOf`/`oneOf`/`allOf` 与本地 `$defs`/`definitions` `$ref`），满足常规业务
  结构化输出与工具参数强校验；如需完整 Draft 2020-12 远端 `$ref` 或复杂 `dependentSchemas`，可搭配 Pydantic / jsonschema。

直接运行内置自检：
    python snippets/structured_output_schema_guard.py
"""

from __future__ import annotations

import copy
import json
import math
import re
import urllib.parse
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

StructuredStatus = Literal[
    "ok",
    "truncated_length",
    "refused",
    "unexpected_finish_reason",
    "repeated_validation_error",
    "repair_exhausted",
]

_FORBIDDEN_JSON_KEYS: frozenset[str] = frozenset({"__proto__", "constructor", "prototype"})
_FENCE_OPEN_RE = re.compile(r"```[A-Za-z0-9_-]*[ \t]*\r?\n")
_FENCE_CLOSE_LINE_RE = re.compile(r"^```[ \t]*$", re.MULTILINE)
_FENCE_ANY_OPEN_LINE_RE = re.compile(r"^```[A-Za-z0-9_-]*[ \t]*$", re.MULTILINE)
_MAX_PATTERN_TEXT_LEN = 4096
_SIMPLE_WIDEN_KEYS: frozenset[str] = frozenset({"type", "description", "title", "default"})


@dataclass(frozen=True)
class SchemaViolation:
    """单条结构化校验违规项。"""

    path: str
    code: str
    message: str


class JsonExtractionError(ValueError):
    """JSON 提取或安全解码失败，显式保留完整原始文本避免截断失真（对齐 TanStack/ai #1500）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        raw_text: str,
        candidate_value: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.raw_text = raw_text
        self.candidate_value = candidate_value


@dataclass(frozen=True)
class StrictSchemaResult:
    """Strict Schema 规范化产物与可逆清理元数据。"""

    wire_schema: dict[str, Any]
    original_schema: dict[str, Any]
    widened_optional_paths: frozenset[tuple[str, ...]]


def _resolve_local_ref(root: Mapping[str, Any], ref: str) -> Any:
    """解析本地 JSON Pointer `$ref`：先做 RFC 3986 URI 解码，再解 ~1/~0（对齐 openai-agents #5272）。"""
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        raise ValueError(f"仅支持本地 #/ 引用，非法 $ref: {ref!r}")
    decoded_fragment = urllib.parse.unquote(ref[2:], errors="strict")
    current: Any = root
    for raw_part in decoded_fragment.split("/"):
        key = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, Mapping) or key not in current:
            raise ValueError(f"无法解析 $ref 目标路径: {ref!r}")
        current = current[key]
    return current


def _check_schema_acyclic(obj: Any, seen: set[int]) -> None:
    if isinstance(obj, dict):
        oid = id(obj)
        if oid in seen:
            raise ValueError("输入 JSON Schema 包含 Python 循环引用字典")
        seen.add(oid)
        try:
            for v in obj.values():
                _check_schema_acyclic(v, seen)
        finally:
            seen.remove(oid)
    elif isinstance(obj, list):
        oid = id(obj)
        if oid in seen:
            raise ValueError("输入 JSON Schema 包含 Python 循环引用列表")
        seen.add(oid)
        try:
            for item in obj:
                _check_schema_acyclic(item, seen)
        finally:
            seen.remove(oid)


def _is_nullable_schema(
    node: Mapping[str, Any],
    root_schema: Mapping[str, Any] | None = None,
) -> bool:
    """复用完整校验器验证 None 是否真正满足当前 Schema（覆盖 $ref 与 enum/const 等组合约束）。"""
    root = node if root_schema is None else root_schema
    return len(validate_against_schema(None, node, root_schema=root)) == 0


def _widen_schema_nullable(node: dict[str, Any], root_schema: Mapping[str, Any]) -> dict[str, Any]:
    """将可选非空属性拓宽为允许 null；含 const/enum/pattern/范围/$ref 等约束时整体用 anyOf 包裹防冲突。"""
    if _is_nullable_schema(node, root_schema):
        return node
    out = copy.deepcopy(node)
    t = out.get("type")
    # 仅当不含 const/enum/pattern/范围等约束时直接拓宽 type 数组，否则用 anyOf 整体包裹保证 null 合法
    if set(out.keys()) <= _SIMPLE_WIDEN_KEYS:
        if isinstance(t, str):
            out["type"] = [t, "null"]
            return out
        if isinstance(t, list) and "null" not in t:
            out["type"] = [*t, "null"]
            return out
    return {"anyOf": [out, {"type": "null"}]}


def normalize_strict_json_schema(
    schema: Mapping[str, Any],
    *,
    max_depth: int = 32,
    max_nodes: int = 2048,
    reject_open_objects: bool = True,
) -> StrictSchemaResult:
    """将普通 JSON Schema 转为供应商 Strict Mode 兼容形式，不修改调用方入参且覆盖根节点 `$ref` 与 `$defs`。"""
    if not isinstance(schema, Mapping):
        raise TypeError("schema 必须为 JSON Schema 映射对象")
    _check_schema_acyclic(schema, set())
    original_copy = copy.deepcopy(dict(schema))
    wire = copy.deepcopy(original_copy)
    widened_paths: set[tuple[str, ...]] = set()
    budget = [max_nodes]

    def _walk(
        node: Any,
        path: tuple[str, ...],
        depth: int,
        *,
        record_widened: bool,
    ) -> dict[str, Any]:
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError(f"Schema 节点总数超过 {max_nodes} 上限")
        if depth > max_depth:
            raise ValueError(f"Schema 嵌套深度超过 {max_depth} 上限")
        if not isinstance(node, dict):
            raise ValueError(f"Schema 子节点必须为字典，路径: {'.'.join(path) or '$'}")

        # 无论当前节点是否带 $ref（含根节点 $ref），均先递归规范化 $defs / definitions（TanStack/ai #2079）
        for defs_key in ("$defs", "definitions"):
            defs = node.get(defs_key)
            if isinstance(defs, dict):
                node[defs_key] = {
                    def_name: _walk(def_schema, (defs_key, def_name), depth + 1, record_widened=False)
                    for def_name, def_schema in defs.items()
                }

        # 保留单元素 allOf 里的递归 $ref，绝不展开为循环字典（openai-agents #6913 / #6251）
        if (
            "allOf" in node
            and isinstance(node["allOf"], list)
            and len(node["allOf"]) == 1
            and isinstance(node["allOf"][0], dict)
            and "$ref" in node["allOf"][0]
        ):
            ref_str = node["allOf"][0]["$ref"]
            _resolve_local_ref(original_copy, ref_str)
            preserved = {k: v for k, v in node.items() if k != "allOf"}
            preserved["$ref"] = ref_str
            return preserved

        if "$ref" in node:
            ref_str = node["$ref"]
            if type(ref_str) is not str:
                raise ValueError("$ref 必须为字符串")
            _resolve_local_ref(original_copy, ref_str)
            return node

        for comb_key in ("anyOf", "oneOf", "allOf"):
            branches = node.get(comb_key)
            if isinstance(branches, list):
                node[comb_key] = [
                    _walk(branch, path, depth + 1, record_widened=False)
                    for branch in branches
                ]

        if "items" in node and isinstance(node["items"], dict):
            node["items"] = _walk(
                node["items"],
                (*path, "[]"),
                depth + 1,
                record_widened=record_widened,
            )

        is_object = (
            node.get("type") == "object"
            or (isinstance(node.get("type"), list) and "object" in node["type"])
            or ("properties" in node)
        )

        if is_object:
            props = node.get("properties")
            if not isinstance(props, dict) or not props:
                if reject_open_objects and node.get("additionalProperties") is not False:
                    raise ValueError(
                        f"Strict Schema 禁止无明确 properties 的开放对象（路径: {'.'.join(path) or '$'}）"
                    )
                node["additionalProperties"] = False
            else:
                orig_required = set(node.get("required") or [])
                new_props: dict[str, Any] = {}
                for prop_name, prop_schema in props.items():
                    prop_path = (*path, prop_name)
                    converted = _walk(
                        prop_schema,
                        prop_path,
                        depth + 1,
                        record_widened=record_widened,
                    )
                    if prop_name not in orig_required:
                        if not _is_nullable_schema(converted, original_copy):
                            converted = _widen_schema_nullable(converted, original_copy)
                            if record_widened:
                                widened_paths.add(prop_path)
                    new_props[prop_name] = converted
                node["properties"] = new_props
                node["required"] = list(new_props.keys())
                node["additionalProperties"] = False

        return node

    wire = _walk(wire, (), 0, record_widened=True)
    return StrictSchemaResult(
        wire_schema=wire,
        original_schema=original_copy,
        widened_optional_paths=frozenset(widened_paths),
    )


def strip_markdown_fences(text: str, *, allow_partial: bool = False) -> str:
    """严格匹配完整外层 Markdown 围栏，避免内部反引号截断或放过围栏后尾随伪块（对齐 pydantic-ai #14145）。"""
    stripped = text.strip()
    if not stripped or not stripped.startswith("```"):
        return stripped

    opening = _FENCE_OPEN_RE.match(stripped)
    if opening is None:
        return stripped

    after_open = stripped[opening.end() :]
    close_matches = list(_FENCE_CLOSE_LINE_RE.finditer(after_open))

    if len(close_matches) == 1 and close_matches[0].end() == len(after_open):
        return after_open[: close_matches[0].start()].rstrip("\r\n").strip()

    if len(close_matches) == 0 and allow_partial:
        # 流式开放态仅允许单围栏；出现第二道开围栏时不剥离，防吞入后续正文
        if not _FENCE_ANY_OPEN_LINE_RE.search(after_open):
            return after_open.strip()

    return stripped


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"JSON 禁止包含非有限数值常量: {token}")


def _parse_finite_float(raw: str) -> float:
    """在 JSON 解码阶段直接拦截 1e400 等溢出为 inf/-inf 的浮点数。"""
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"JSON 浮点数溢出为非有限值: {raw}")
    return val


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in _FORBIDDEN_JSON_KEYS:
            raise ValueError(f"JSON 检测到危险原型污染键名: {k!r}（对齐 vercel/ai #26731）")
        if k in out:
            raise ValueError(f"JSON 检测到重复键名: {k!r}，拒绝歧义覆写")
        out[k] = v
    return out


def _check_value_depth(value: Any, *, max_depth: int, depth: int = 0) -> None:
    if depth > max_depth:
        raise ValueError(f"JSON 嵌套深度超过 {max_depth} 上限")
    if isinstance(value, dict):
        for v in value.values():
            _check_value_depth(v, max_depth=max_depth, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_value_depth(item, max_depth=max_depth, depth=depth + 1)


def extract_json_payload(
    raw_text: str,
    *,
    allow_trailing_text: bool = False,
    max_depth: int = 32,
) -> tuple[Any, dict[str, Any]]:
    """从模型原始文本安全提取 JSON：抗单围栏、拒 NaN/1e400/重复键/原型污染键与超深递归。"""
    if type(raw_text) is not str or not raw_text.strip():
        raise JsonExtractionError("empty_output", "模型输出为空，无法解析 JSON", raw_text=str(raw_text))

    cleaned = raw_text.lstrip("\ufeff").strip()
    stripped_fence = strip_markdown_fences(cleaned, allow_partial=False)
    had_fence = stripped_fence != cleaned

    decoder = json.JSONDecoder(
        parse_constant=_reject_non_finite,
        parse_float=_parse_finite_float,
        object_pairs_hook=_strict_object_pairs,
    )
    try:
        value, end_idx = decoder.raw_decode(stripped_fence)
    except RecursionError as exc:
        raise JsonExtractionError(
            "max_depth_exceeded",
            f"JSON 嵌套层数超出解码递归限制（上限 {max_depth}）",
            raw_text=raw_text,
        ) from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise JsonExtractionError(
            "invalid_json",
            f"JSON 解析失败: {exc}",
            raw_text=raw_text,
        ) from exc

    trailing = stripped_fence[end_idx:].strip()
    had_trailing = bool(trailing)
    if had_trailing and not allow_trailing_text:
        raise JsonExtractionError(
            "trailing_text_after_json",
            f"合法 JSON 对象后附带未预期尾随文本（长度 {len(trailing)}），拒绝静默截断（TanStack/ai #1500）",
            raw_text=raw_text,
            candidate_value=value,
        )

    try:
        _check_value_depth(value, max_depth=max_depth)
    except ValueError as exc:
        raise JsonExtractionError("max_depth_exceeded", str(exc), raw_text=raw_text) from exc

    return value, {"had_fence": had_fence, "had_trailing_text": had_trailing}


def _json_strict_equal(a: Any, b: Any) -> bool:
    """递归 JSON 语义相等判断：严禁任意层级的 bool 与 int/float 互相相等（如 [True] != [1]）。"""
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if type(a) in (int, float) and type(b) in (int, float):
        if (type(a) is float and not math.isfinite(a)) or (type(b) is float and not math.isfinite(b)):
            return False
        return a == b
    if type(a) is not type(b):
        return False
    if type(a) is list:
        return len(a) == len(b) and all(_json_strict_equal(x, y) for x, y in zip(a, b))
    if type(a) is dict:
        return a.keys() == b.keys() and all(_json_strict_equal(a[k], b[k]) for k in a)
    return bool(a == b)


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return type(value) is bool
    if expected_type == "integer":
        return type(value) is int
    if expected_type == "number":
        if type(value) is int:
            return True
        return type(value) is float and math.isfinite(value)
    if expected_type == "string":
        return type(value) is str
    if expected_type == "array":
        return type(value) is list
    if expected_type == "object":
        return type(value) is dict
    return False


def validate_against_schema(
    value: Any,
    schema: Mapping[str, Any],
    *,
    root_schema: Mapping[str, Any] | None = None,
    max_depth: int = 32,
    _start_depth: int = 0,
) -> list[SchemaViolation]:
    """客户端确定性 JSON Schema 校验器：支持引用旁约束、大整数、递归严格相等与防越权（对齐 pydantic-ai #14456）。"""
    root = schema if root_schema is None else root_schema
    violations: list[SchemaViolation] = []

    def _validate(val: Any, node: Mapping[str, Any], path: str, depth: int) -> None:
        if depth > max_depth:
            violations.append(SchemaViolation(path, "max_depth", f"校验深度超过 {max_depth} 上限"))
            return

        # 解析 $ref 后继续校验当前节点附带的兄弟约束（不提前 return）
        if "$ref" in node and isinstance(node["$ref"], str):
            target = _resolve_local_ref(root, node["$ref"])
            if not isinstance(target, Mapping):
                violations.append(SchemaViolation(path, "invalid_ref", f"$ref 目标非对象: {node['$ref']}"))
                return
            _validate(val, target, path, depth + 1)

        if "allOf" in node and isinstance(node["allOf"], list):
            for branch in node["allOf"]:
                if isinstance(branch, Mapping):
                    _validate(val, branch, path, depth + 1)

        if "const" in node:
            expected = node["const"]
            if not _json_strict_equal(val, expected):
                violations.append(SchemaViolation(path, "const", f"必须等于常量 {expected!r}，当前为 {val!r}"))
                return

        if "enum" in node and isinstance(node["enum"], list):
            if not any(_json_strict_equal(val, opt) for opt in node["enum"]):
                violations.append(SchemaViolation(path, "enum", f"取值 {val!r} 不在允许枚举 {node['enum']!r} 内"))
                return

        if "type" in node:
            expected = node["type"]
            allowed_types = [expected] if isinstance(expected, str) else list(expected)
            if not any(_matches_json_type(val, t) for t in allowed_types):
                violations.append(
                    SchemaViolation(path, "type", f"期望类型 {expected!r}，实际为 {type(val).__name__}")
                )
                return

        if "anyOf" in node and isinstance(node["anyOf"], list):
            if not any(
                len(
                    validate_against_schema(
                        val,
                        branch,
                        root_schema=root,
                        max_depth=max_depth,
                        _start_depth=depth + 1,
                    )
                )
                == 0
                for branch in node["anyOf"]
                if isinstance(branch, Mapping)
            ):
                violations.append(SchemaViolation(path, "anyOf", "未满足 anyOf 中任意候选分支约束"))
                return

        if "oneOf" in node and isinstance(node["oneOf"], list):
            matched = sum(
                1
                for branch in node["oneOf"]
                if isinstance(branch, Mapping)
                and len(
                    validate_against_schema(
                        val,
                        branch,
                        root_schema=root,
                        max_depth=max_depth,
                        _start_depth=depth + 1,
                    )
                )
                == 0
            )
            if matched != 1:
                violations.append(SchemaViolation(path, "oneOf", f"必须且仅满足 oneOf 的 1 个分支，当前命中 {matched} 个"))
                return

        if type(val) is str:
            if "minLength" in node and len(val) < node["minLength"]:
                violations.append(SchemaViolation(path, "minLength", f"长度 {len(val)} 小于下限 {node['minLength']}"))
            if "maxLength" in node and len(val) > node["maxLength"]:
                violations.append(SchemaViolation(path, "maxLength", f"长度 {len(val)} 超过上限 {node['maxLength']}"))
            if "pattern" in node and isinstance(node["pattern"], str):
                if len(val) > _MAX_PATTERN_TEXT_LEN:
                    violations.append(SchemaViolation(path, "pattern_len", "字符串超长拒绝正则匹配"))
                elif re.search(node["pattern"], val) is None:
                    violations.append(SchemaViolation(path, "pattern", f"不匹配格式规则 {node['pattern']!r}"))

        if type(val) in (int, float):
            if type(val) is float and not math.isfinite(val):
                violations.append(SchemaViolation(path, "non_finite", "禁止 NaN 或无穷大数值"))
                return
            if "minimum" in node and val < node["minimum"]:
                violations.append(SchemaViolation(path, "minimum", f"数值 {val} 小于最小值 {node['minimum']}"))
            if "maximum" in node and val > node["maximum"]:
                violations.append(SchemaViolation(path, "maximum", f"数值 {val} 大于最大值 {node['maximum']}"))
            if "exclusiveMinimum" in node and val <= node["exclusiveMinimum"]:
                violations.append(
                    SchemaViolation(path, "exclusiveMinimum", f"数值 {val} 必须严格大于 {node['exclusiveMinimum']}")
                )
            if "exclusiveMaximum" in node and val >= node["exclusiveMaximum"]:
                violations.append(
                    SchemaViolation(path, "exclusiveMaximum", f"数值 {val} 必须严格小于 {node['exclusiveMaximum']}")
                )

        if type(val) is list:
            if "minItems" in node and len(val) < node["minItems"]:
                violations.append(SchemaViolation(path, "minItems", f"数组长度 {len(val)} 小于下限 {node['minItems']}"))
            if "maxItems" in node and len(val) > node["maxItems"]:
                violations.append(SchemaViolation(path, "maxItems", f"数组长度 {len(val)} 超过上限 {node['maxItems']}"))
            item_schema = node.get("items")
            if isinstance(item_schema, Mapping):
                for idx, item in enumerate(val):
                    _validate(item, item_schema, f"{path}[{idx}]", depth + 1)

        if type(val) is dict:
            required = node.get("required") or []
            for req_key in required:
                if req_key not in val:
                    violations.append(SchemaViolation(f"{path}.{req_key}", "required", f"缺少必填字段 {req_key!r}"))

            props = node.get("properties") if isinstance(node.get("properties"), Mapping) else {}
            addl = node.get("additionalProperties", True)
            for k, v in val.items():
                child_path = f"{path}.{k}"
                if k in props and isinstance(props[k], Mapping):
                    _validate(v, props[k], child_path, depth + 1)
                elif addl is False:
                    violations.append(SchemaViolation(child_path, "additionalProperties", f"禁止出现未声明字段 {k!r}"))
                elif isinstance(addl, Mapping):
                    _validate(v, addl, child_path, depth + 1)

    _validate(value, schema, "$", _start_depth)
    return violations


def strip_widened_nulls_for_schema(
    value: Any,
    original_schema: Mapping[str, Any],
    *,
    max_depth: int = 32,
) -> Any:
    """按原始 Schema（含 $ref / allOf / anyOf / oneOf）递归剥离合成 null，完整保留显式可空字段。"""

    def _prune(node: Any, schema_node: Mapping[str, Any], depth: int) -> Any:
        if depth > max_depth:
            return copy.deepcopy(node)

        current = copy.deepcopy(node)

        if "$ref" in schema_node and isinstance(schema_node["$ref"], str):
            target = _resolve_local_ref(original_schema, schema_node["$ref"])
            if isinstance(target, Mapping):
                current = _prune(current, target, depth + 1)

        if "allOf" in schema_node and isinstance(schema_node["allOf"], list):
            for branch in schema_node["allOf"]:
                if isinstance(branch, Mapping):
                    current = _prune(current, branch, depth + 1)

        for comb_key in ("anyOf", "oneOf"):
            branches = schema_node.get(comb_key)
            if isinstance(branches, list):
                valid_branches = [b for b in branches if isinstance(b, Mapping)]
                # 1. 先检查清理前数据是否已直接满足任一原始分支：命中则不再让非匹配分支借删字段抢匹配
                already_matches = [
                    b
                    for b in valid_branches
                    if not validate_against_schema(
                        current,
                        b,
                        root_schema=original_schema,
                        max_depth=max_depth,
                        _start_depth=depth + 1,
                    )
                ]
                if already_matches:
                    if len(already_matches) == 1:
                        current = _prune(current, already_matches[0], depth + 1)
                    # 多分支同时直接匹配时保守保留，不凭分支顺序静默删除合法 null
                else:
                    # 2. 仅当清理前数据不直接匹配任何原始分支时，才尝试各分支剥离合成 null
                    pruned_candidates: list[Any] = []
                    for branch in valid_branches:
                        candidate = _prune(current, branch, depth + 1)
                        if not validate_against_schema(
                            candidate,
                            branch,
                            root_schema=original_schema,
                            max_depth=max_depth,
                            _start_depth=depth + 1,
                        ):
                            pruned_candidates.append(candidate)
                    if pruned_candidates and all(
                        _json_strict_equal(c, pruned_candidates[0]) for c in pruned_candidates[1:]
                    ):
                        current = pruned_candidates[0]

        if isinstance(current, dict):
            props = schema_node.get("properties")
            if isinstance(props, Mapping):
                orig_required = set(schema_node.get("required") or [])
                for key in list(current.keys()):
                    prop_schema = props.get(key)
                    if not isinstance(prop_schema, Mapping):
                        continue
                    if (
                        current[key] is None
                        and key not in orig_required
                        and not _is_nullable_schema(prop_schema, original_schema)
                    ):
                        del current[key]
                    else:
                        current[key] = _prune(current[key], prop_schema, depth + 1)
        elif isinstance(current, list):
            item_schema = schema_node.get("items")
            if isinstance(item_schema, Mapping):
                current = [_prune(item, item_schema, depth + 1) for item in current]

        return current

    return _prune(value, original_schema, 0)


def strip_widened_nulls(value: Any, widened_optional_paths: Collection[tuple[str, ...]]) -> Any:
    """按路径集合删除 Strict Mode 拓宽引入的合成 null 字段，完整保留显式可空字段（openai-agents #6830）。"""
    if not widened_optional_paths:
        return copy.deepcopy(value)
    out = copy.deepcopy(value)
    path_set = set(widened_optional_paths)

    def _prune(node: Any, path: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for key in list(node.keys()):
                child_path = (*path, key)
                if node[key] is None and child_path in path_set:
                    del node[key]
                else:
                    _prune(node[key], child_path)
        elif isinstance(node, list):
            for item in node:
                _prune(item, (*path, "[]"))

    _prune(out, ())
    return out


@dataclass(frozen=True)
class RawModelOutput:
    """单次模型调用的结构化原始回执，显式携带 finish_reason 防截断漏检。"""

    text: str
    finish_reason: str | None = "stop"
    cost_usd: float = 0.0


@dataclass(frozen=True)
class StructuredOutputResult:
    """结构化输出校验与有界自修正终态结果。"""

    ok: bool
    status: StructuredStatus
    data: Any = None
    attempts: int = 0
    repairs_used: int = 0
    total_cost_usd: float = 0.0
    violations: tuple[SchemaViolation, ...] = ()
    last_raw_text: str = ""
    repair_messages: tuple[dict[str, str], ...] = ()


def build_voice_safe_repair_message(violations: Sequence[SchemaViolation]) -> dict[str, str]:
    """构造权威隔离的纠偏反馈：始终使用 user 角色并仅附字段路径违规清单，不回注模型脏文本（pydantic-ai #19547）。"""
    lines = [
        "[APPLICATION_SCHEMA_FEEDBACK]",
        "上一次结构化输出未通过服务端字段校验，请仅按既定 JSON Schema 重新输出合法 JSON，不要附带额外解释：",
    ]
    for item in violations[:10]:
        lines.append(f"- {item.path} ({item.code}): {item.message[:160]}")
    if len(violations) > 10:
        lines.append(f"- 其余还有 {len(violations) - 10} 处校验错误已折叠")
    lines.append("[/APPLICATION_SCHEMA_FEEDBACK]")
    return {"role": "user", "content": "\n".join(lines)}


def run_structured_output_with_repair(
    call_model: Callable[[list[dict[str, str]], dict[str, Any]], RawModelOutput],
    base_messages: Sequence[Mapping[str, str]],
    schema: Mapping[str, Any],
    *,
    strict_mode: bool = True,
    max_repairs: int = 1,
    allow_trailing_text: bool = False,
    business_validator: Callable[[Any], Sequence[SchemaViolation]] | None = None,
) -> StructuredOutputResult:
    """执行「Schema 规范化 -> 截断拦截 -> 安全提取 -> 客户端强校验 -> 业务校验 -> 有界自修正」闭环。"""
    if type(max_repairs) is not int or not (0 <= max_repairs <= 2):
        raise ValueError("max_repairs 必须为 0～2 之间的整数，防止无限自修正烧钱")

    strict_info: StrictSchemaResult | None = (
        normalize_strict_json_schema(schema) if strict_mode else None
    )
    wire_schema = strict_info.wire_schema if strict_info is not None else copy.deepcopy(dict(schema))
    original_schema = strict_info.original_schema if strict_info is not None else wire_schema

    messages: list[dict[str, str]] = [
        {"role": str(m["role"]), "content": str(m["content"])} for m in base_messages
    ]
    repair_messages: list[dict[str, str]] = []
    total_cost = 0.0
    last_sig: tuple[tuple[str, str, str], ...] | None = None
    last_raw = ""
    last_violations: tuple[SchemaViolation, ...] = ()

    for attempt_idx in range(max_repairs + 1):
        raw_out = call_model(copy.deepcopy(messages), copy.deepcopy(wire_schema))
        if isinstance(raw_out.cost_usd, bool) or not math.isfinite(float(raw_out.cost_usd)) or raw_out.cost_usd < 0:
            raise ValueError(f"非法 cost_usd: {raw_out.cost_usd!r}")
        total_cost += float(raw_out.cost_usd)
        last_raw = raw_out.text

        # 1. 先判 finish_reason：达到 max_tokens 截断绝不盲目语法重跑（对齐 vercel/ai #26521）
        if raw_out.finish_reason == "length":
            return StructuredOutputResult(
                ok=False,
                status="truncated_length",
                attempts=attempt_idx + 1,
                repairs_used=attempt_idx,
                total_cost_usd=total_cost,
                violations=(SchemaViolation("$", "truncated_length", "上游达到 max_tokens 上限被截断，需调大输出上限或拆分任务"),),
                last_raw_text=last_raw,
                repair_messages=tuple(repair_messages),
            )
        if raw_out.finish_reason in ("content_filter", "refusal"):
            return StructuredOutputResult(
                ok=False,
                status="refused",
                attempts=attempt_idx + 1,
                repairs_used=attempt_idx,
                total_cost_usd=total_cost,
                violations=(SchemaViolation("$", "refused", f"模型拒答或触发内容过滤: {raw_out.finish_reason}"),),
                last_raw_text=last_raw,
                repair_messages=tuple(repair_messages),
            )
        if raw_out.finish_reason not in (None, "stop", "tool_calls"):
            return StructuredOutputResult(
                ok=False,
                status="unexpected_finish_reason",
                attempts=attempt_idx + 1,
                repairs_used=attempt_idx,
                total_cost_usd=total_cost,
                violations=(
                    SchemaViolation(
                        "$",
                        "unexpected_finish_reason",
                        f"上游返回非正常结束原因: {raw_out.finish_reason!r}",
                    ),
                ),
                last_raw_text=last_raw,
                repair_messages=tuple(repair_messages),
            )

        # 2. 安全提取 JSON 并检查客户端 Schema 违规
        violations: list[SchemaViolation] = []
        cleaned_value: Any = None
        try:
            parsed, _meta = extract_json_payload(
                raw_out.text,
                allow_trailing_text=allow_trailing_text,
            )
        except JsonExtractionError as exc:
            violations.append(SchemaViolation("$", exc.code, str(exc)))
        else:
            violations.extend(validate_against_schema(parsed, wire_schema))
            if not violations:
                cleaned_value = (
                    strip_widened_nulls_for_schema(parsed, original_schema)
                    if strict_info is not None
                    else parsed
                )
                violations.extend(validate_against_schema(cleaned_value, original_schema))
                if not violations and business_validator is not None:
                    violations.extend(business_validator(cleaned_value))

        if not violations:
            return StructuredOutputResult(
                ok=True,
                status="ok",
                data=cleaned_value,
                attempts=attempt_idx + 1,
                repairs_used=attempt_idx,
                total_cost_usd=total_cost,
                last_raw_text=last_raw,
                repair_messages=tuple(repair_messages),
            )

        last_violations = tuple(violations)
        sig = tuple((v.path, v.code, v.message) for v in violations)
        if last_sig is not None and sig == last_sig:
            return StructuredOutputResult(
                ok=False,
                status="repeated_validation_error",
                attempts=attempt_idx + 1,
                repairs_used=attempt_idx,
                total_cost_usd=total_cost,
                violations=last_violations,
                last_raw_text=last_raw,
                repair_messages=tuple(repair_messages),
            )
        last_sig = sig

        if attempt_idx >= max_repairs:
            return StructuredOutputResult(
                ok=False,
                status="repair_exhausted",
                attempts=attempt_idx + 1,
                repairs_used=attempt_idx,
                total_cost_usd=total_cost,
                violations=last_violations,
                last_raw_text=last_raw,
                repair_messages=tuple(repair_messages),
            )

        # 3. 仅以 user 角色附带字段级违规清单发起下一轮有界修正，不回注模型脏输出
        feedback_msg = build_voice_safe_repair_message(violations)
        repair_messages.append(feedback_msg)
        messages.append(feedback_msg)

    raise AssertionError("unreachable")


__all__ = [
    "JsonExtractionError",
    "RawModelOutput",
    "SchemaViolation",
    "StrictSchemaResult",
    "StructuredOutputResult",
    "build_voice_safe_repair_message",
    "extract_json_payload",
    "normalize_strict_json_schema",
    "run_structured_output_with_repair",
    "strip_markdown_fences",
    "strip_widened_nulls",
    "strip_widened_nulls_for_schema",
    "validate_against_schema",
]


def _self_test() -> None:
    quote_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "sku": {"type": "string", "minLength": 1},
            "unit_price_cents": {"type": "integer", "minimum": 1},
            "currency": {"type": "string", "enum": ["CNY", "USD"]},
            "note": {"type": "string"},
            "evidence_source": {"type": ["string", "null"]},
        },
        "required": ["sku", "unit_price_cents", "currency", "evidence_source"],
    }

    calls: list[list[dict[str, str]]] = []
    replies = [
        RawModelOutput(
            '```json\n{"sku": "SKU-9", "unit_price_cents": "19900", "currency": "CNY", "note": null, "evidence_source": null}\n```',
            cost_usd=0.01,
        ),
        RawModelOutput(
            '{"sku": "SKU-9", "unit_price_cents": 19900, "currency": "CNY", "note": null, "evidence_source": null}',
            cost_usd=0.01,
        ),
    ]

    def fake_model(msgs: list[dict[str, str]], _wire: dict[str, Any]) -> RawModelOutput:
        calls.append(msgs)
        return replies[len(calls) - 1]

    res = run_structured_output_with_repair(
        fake_model,
        [{"role": "user", "content": "抽取报价单"}],
        quote_schema,
        strict_mode=True,
        max_repairs=1,
    )
    assert res.ok and res.repairs_used == 1
    assert "note" not in res.data
    assert "evidence_source" in res.data and res.data["evidence_source"] is None
    assert res.repair_messages[0]["role"] == "user"

    trunc_calls = 0

    def truncated_model(_msgs: list[dict[str, str]], _wire: dict[str, Any]) -> RawModelOutput:
        nonlocal trunc_calls
        trunc_calls += 1
        return RawModelOutput('{"sku": "SKU-9", "unit_price_', finish_reason="length", cost_usd=0.01)

    trunc_res = run_structured_output_with_repair(
        truncated_model,
        [{"role": "user", "content": "抽取超长报价"}],
        quote_schema,
        max_repairs=2,
    )
    assert (not trunc_res.ok) and trunc_res.status == "truncated_length" and trunc_calls == 1
    print("structured_output_schema_guard 自检通过：Strict 规范化、安全提取、合成 null 清理与截断短路均正常。")


if __name__ == "__main__":
    _self_test()
