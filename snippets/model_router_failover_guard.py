"""统一 LLM_* 模型抽象层、按难度分层路由、三态熔断器与流式首包前容灾切备（零第三方依赖）。

解决六类真实 Model Router 与流式容灾生产事故：
1. 延迟优先路由用 `or float("inf")` 判空，把 `rpm: 0` / `tpm: 0`（意图摘流）误判为无限制继续打流量
   （对齐 BerriAI/litellm PR #61509）；
2. 复杂度路由未剥离 `<system-reminder>` / `<task_result>` 等框架注入块，或未隔离主会话、子 Agent 与后台
   摘要流量，导致子任务与后台请求覆写父会话档位锁死（对齐 BerriAI/litellm PR #48701 / #50741 / #51176）；
3. 亲和性绑定在目标部署被删除重建后长期僵死，或全量读取所有分组冷却状态拖慢每次路由
   （对齐 BerriAI/litellm PR #61518 / #57803 / #52913）；
4. 同步或流式路径忽略首字超时 `stream_ttft_timeout`、重复冷却未延后更长截止线、透传 429 未冷却而普通 4xx
   误伤健康节点、切备链重复呼叫已失败部署，或流打开即提前释放并发槽位
   （对齐 BerriAI/litellm PR #60425 / #60682 / #59713 / #61511 / #58488）；
5. 流式首包前切备掩盖真实供应商错误类型、首包后中段断流或无终态提前 EOF 被静默重放/误判成功，或客户端断连后
   把账单记到已失败的主模型上（对齐 BerriAI/litellm PR #59438 / #51953 / #59719）；
6. 跨厂商抽象层静默丢弃不支持的工具/参数、浅合并覆盖嵌套选项、未映射底层传输或凭证刷新异常导致无法切备，
   或流提前退出未级联关闭内层生成器（对齐 pydantic/pydantic-ai PR #15494 / #15409 / #19342 / #14766 / #20145；
   BerriAI/litellm PR #60686 / #56907；TanStack/ai PR #2305）。

能力边界说明：
- 本模块聚焦单进程或网关核心层的路由决策、租约绑定三态熔断、并发槽位与流式提交分界；多实例部署时，
  需将冷却截止时间与并发槽位迁移至 Redis Lua 或数据库原子租约，且真实计费扣减须在数据库层做整数微厘 CAS。
- 消费 `stream_with_pre_commit_failover(...)` 时若可能中途 `break` 早退，调用方应配合
  `async with contextlib.aclosing(...)` 确保立即触发 `aclose()` 与槽位归还。

直接运行内置自检：
    python snippets/model_router_failover_guard.py
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import email.utils
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

ModelTier = Literal["fast", "standard", "strong"]
RoutingStrategy = Literal["priority", "lowest_cost", "lowest_latency"]
CircuitState = Literal["closed", "open", "half_open"]
ErrorCategory = Literal[
    "rate_limit",
    "timeout",
    "server_error",
    "connection_error",
    "context_length_exceeded",
    "auth_error",
    "client_error",
    "feature_unsupported",
]
ChunkKind = Literal["lifecycle", "keepalive", "delta", "tool_call", "done", "error"]
OutputMode = Literal["native_schema", "tool_call", "prompted_json", "text"]

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_FAST_MODEL = "qwen3.7-flash"
DEFAULT_STRONG_MODEL = "qwen3.7-plus"

_TIER_ORDER: dict[ModelTier, int] = {"fast": 0, "standard": 1, "strong": 2}
_TIER_SEQUENCE: tuple[ModelTier, ...] = ("fast", "standard", "strong")
_HEALTH_AFFECTING_ERRORS: frozenset[ErrorCategory] = frozenset(
    {"rate_limit", "timeout", "server_error", "connection_error"}
)
_RETRYABLE_FAILOVER_ERRORS: frozenset[ErrorCategory] = frozenset(
    {"rate_limit", "timeout", "server_error", "connection_error", "context_length_exceeded"}
)
_PLACEHOLDER_KEYS: frozenset[str] = frozenset({"your_api_key_here", "changeme", "replace_me"})
_HARNESS_BLOCK_RE = re.compile(
    r"<(?:system-reminder|task_result|environment_context)\b[^>]*>[\s\S]*?</(?:system-reminder|task_result|environment_context)>"
    r"|<subagent\b[^>]*>[\s\S]*?</subagent>",
    re.IGNORECASE,
)
_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE)
_SK_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_COMPLEX_CUES: tuple[str, ...] = (
    "sql",
    "架构",
    "根因",
    "排障",
    "多步",
    "跨文档",
    "对比分析",
    "代码审查",
    "并发",
    "事务",
)


def _require_clean_id(value: object, label: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{label} 必须为不含首尾空白的非空字符串，当前值: {value!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{label} 禁止包含控制字符: {value!r}")
    return value


def _require_non_negative_int(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} 必须为非负整数（0 表示摘流禁止路由），当前值: {value!r}")
    return value


def _require_positive_int(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} 必须为正整数，当前值: {value!r}")
    return value


def _require_non_negative_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须为有限非负数值，当前值: {value!r}")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{label} 必须为有限非负数值，当前值: {value!r}")
    return num


def _require_positive_float(value: object, label: str) -> float:
    num = _require_non_negative_float(value, label)
    if num <= 0.0:
        raise ValueError(f"{label} 必须为正有限数值，当前值: {value!r}")
    return num


def _validate_http_base_url(raw: object) -> str:
    if type(raw) is not str or not raw.strip() or raw != raw.strip():
        raise ValueError(f"LLM_BASE_URL 必须为无首尾空白的非空字符串: {raw!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError("LLM_BASE_URL 禁止包含控制字符")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"LLM_BASE_URL 必须为合法 http/https 地址: {raw!r}")
    return raw.rstrip("/")


def _validate_env_api_key(raw: object, var_name: str) -> str:
    """统一校验主/快/强/备密钥，拒收空值、控制字符与示例占位密钥。"""
    if type(raw) is not str:
        raise ValueError(f"{var_name} 必须为字符串")
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in _PLACEHOLDER_KEYS:
        raise ValueError(f"{var_name} 缺少有效密钥或仍为占位值")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{var_name} 禁止包含控制字符")
    return cleaned


def redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    """脱敏错误日志与审计摘要中的密钥，防止上游报错回显泄漏凭据。"""
    cleaned = _BEARER_SECRET_RE.sub(r"\1[REDACTED]", text)
    cleaned = _SK_SECRET_RE.sub("[REDACTED_KEY]", cleaned)
    for secret in secrets:
        if secret and len(secret) >= 4:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def deep_merge_options(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """深合并嵌套厂商选项字典，避免追加结构化格式字段时覆盖同级配置（对齐 TanStack/ai #2305）。"""
    result = copy.deepcopy(dict(base))
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, Mapping):
            result[key] = deep_merge_options(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


class ModelFeatureUnsupportedError(RuntimeError):
    """目标模型端点不支持请求所需能力时显式 fail-closed 报错（对齐 pydantic-ai #15494）。"""


class CanonicalModelError(RuntimeError):
    """统一跨厂商错误模型，屏蔽各 SDK 私有异常差异（对齐 pydantic-ai #15409 / #19342）。"""

    def __init__(
        self,
        category: ErrorCategory,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        provider_error_type: str | None = None,
        endpoint_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.category: ErrorCategory = category
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.provider_error_type = provider_error_type or category
        self.endpoint_id = endpoint_id

    @property
    def affects_deployment_health(self) -> bool:
        """只有限流、超时、5xx 与传输/凭证刷新异常才会触发部署冷却，4xx 客户端错绝不误伤健康节点。"""
        return self.category in _HEALTH_AFFECTING_ERRORS

    @property
    def failover_eligible(self) -> bool:
        return self.category in _RETRYABLE_FAILOVER_ERRORS


class StreamEnvelopeError(RuntimeError):
    """模拟流式外层包装异常，用于验证日志解包真实底层供应商异常（对齐 litellm #59438）。"""

    def __init__(self, message: str, *, underlying: BaseException | None = None) -> None:
        super().__init__(message)
        self.underlying = underlying


def parse_retry_after_seconds(
    raw_value: object,
    *,
    max_delay: float = 60.0,
    now_epoch: float | None = None,
) -> float | None:
    """解析 HTTP Retry-After（秒数或 HTTP-date），限制在 [0.0, max_delay] 防异常大值拖死路由。"""
    cap = _require_non_negative_float(max_delay, "max_delay")
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        num = float(raw_value)
        if not math.isfinite(num) or num < 0.0:
            return None
        return min(num, cap)
    if type(raw_value) is not str:
        return None
    text = raw_value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref = time.time() if now_epoch is None else now_epoch
        delta = dt.timestamp() - ref
        return max(0.0, min(delta, cap))
    if not math.isfinite(seconds) or seconds < 0.0:
        return None
    return min(seconds, cap)


def _extract_status_code(exc: BaseException) -> int | None:
    """提取直接或嵌套在 response 对象上的 HTTP 状态码（对齐 litellm #59713）。"""
    direct = getattr(exc, "status_code", None)
    if type(direct) is int:
        return direct
    response = getattr(exc, "response", None)
    nested = getattr(response, "status_code", None)
    if type(nested) is int:
        return nested
    code = getattr(exc, "code", None)
    if type(code) is int and 100 <= code <= 599:
        return code
    return None


def _extract_retry_after_header(exc: BaseException) -> object:
    """同时兼容普通字典、Mapping 与标准库 urllib.error.HTTPError / HTTPMessage 响应头。"""
    direct = getattr(exc, "retry_after", None)
    if direct is not None:
        return direct
    for container in (exc, getattr(exc, "response", None)):
        if container is None:
            continue
        headers = getattr(container, "headers", None)
        if headers is None:
            continue
        if isinstance(headers, Mapping):
            for k, v in headers.items():
                if isinstance(k, str) and k.lower() == "retry-after":
                    return v
            continue
        getter = getattr(headers, "get", None)
        if callable(getter):
            val = getter("retry-after")
            if val is None:
                val = getter("Retry-After")
            if val is not None:
                return val
        items_fn = getattr(headers, "items", None)
        if callable(items_fn):
            for k, v in items_fn():
                if isinstance(k, str) and k.lower() == "retry-after":
                    return v
    return None


def classify_provider_error(
    exc: BaseException,
    *,
    endpoint_id: str | None = None,
    secrets: Sequence[str] = (),
    max_retry_after: float = 60.0,
) -> CanonicalModelError:
    """将任意供应商/网络/流包装异常归一化为统一错误分类，保留真实底层类型供排障审计。"""
    unwrapped: BaseException = exc
    while isinstance(unwrapped, StreamEnvelopeError) and unwrapped.underlying is not None:
        unwrapped = unwrapped.underlying

    if isinstance(unwrapped, CanonicalModelError):
        return CanonicalModelError(
            unwrapped.category,
            redact_secrets(str(unwrapped), secrets),
            status_code=unwrapped.status_code,
            retry_after_seconds=unwrapped.retry_after_seconds,
            provider_error_type=unwrapped.provider_error_type,
            endpoint_id=endpoint_id or unwrapped.endpoint_id,
        )

    provider_type = type(unwrapped).__name__
    safe_msg = redact_secrets(str(unwrapped) or provider_type, secrets)
    lower_msg = safe_msg.lower()
    retry_after = parse_retry_after_seconds(
        _extract_retry_after_header(unwrapped),
        max_delay=max_retry_after,
    )

    if isinstance(unwrapped, ModelFeatureUnsupportedError):
        return CanonicalModelError(
            "feature_unsupported",
            safe_msg,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )

    if isinstance(unwrapped, (TimeoutError, asyncio.TimeoutError)):
        return CanonicalModelError(
            "timeout",
            safe_msg,
            status_code=408,
            retry_after_seconds=retry_after,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )

    status = _extract_status_code(unwrapped)
    if status == 429:
        return CanonicalModelError(
            "rate_limit",
            safe_msg,
            status_code=429,
            retry_after_seconds=retry_after,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )
    if status in (408, 504):
        return CanonicalModelError(
            "timeout",
            safe_msg,
            status_code=status,
            retry_after_seconds=retry_after,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )
    if status is not None and (500 <= status <= 599):
        return CanonicalModelError(
            "server_error",
            safe_msg,
            status_code=status,
            retry_after_seconds=retry_after,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )
    if status in (401, 403):
        return CanonicalModelError(
            "auth_error",
            safe_msg,
            status_code=status,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )
    if status == 400 and (
        "context_length" in lower_msg
        or "maximum context" in lower_msg
        or "too many tokens" in lower_msg
    ):
        return CanonicalModelError(
            "context_length_exceeded",
            safe_msg,
            status_code=400,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )
    if status is not None and (400 <= status <= 499):
        return CanonicalModelError(
            "client_error",
            safe_msg,
            status_code=status,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )

    if isinstance(unwrapped, (ConnectionError, OSError)) or any(
        hint in provider_type.lower() or hint in lower_msg
        for hint in ("connection", "credentialretrieval", "metadataretrieval", "reset by peer", "eof")
    ):
        return CanonicalModelError(
            "connection_error",
            safe_msg,
            retry_after_seconds=retry_after,
            provider_error_type=provider_type,
            endpoint_id=endpoint_id,
        )

    return CanonicalModelError(
        "client_error",
        safe_msg,
        status_code=status,
        provider_error_type=provider_type,
        endpoint_id=endpoint_id,
    )


@dataclass(frozen=True)
class ModelEndpointConfig:
    """统一 LLM_* 抽象层模型端点描述。"""

    endpoint_id: str
    provider: str
    model: str
    base_url: str
    api_key: str
    tier: ModelTier = "standard"
    priority: int = 10
    cost_per_1m_input_usd: float = 0.5
    cost_per_1m_output_usd: float = 1.5
    max_context_tokens: int = 128_000
    rpm: int = 600
    tpm: int = 1_000_000
    max_parallel_requests: int = 16
    ttft_timeout_seconds: float = 8.0
    chunk_timeout_seconds: float = 15.0
    supports_tools: bool = True
    supports_json_schema: bool = True
    supports_streaming: bool = True
    default_output_mode: OutputMode = "native_schema"
    supported_optional_params: frozenset[str] = field(
        default_factory=lambda: frozenset(
            {"temperature", "top_p", "max_tokens", "seed", "response_format", "tools", "tool_choice", "text"}
        )
    )

    def __post_init__(self) -> None:
        _require_clean_id(self.endpoint_id, "endpoint_id")
        _require_clean_id(self.provider, "provider")
        _require_clean_id(self.model, "model")
        object.__setattr__(self, "base_url", _validate_http_base_url(self.base_url))
        if type(self.api_key) is not str or not self.api_key.strip():
            raise ValueError("api_key 必须为非空字符串")
        if self.tier not in _TIER_ORDER:
            raise ValueError(f"不支持的 tier: {self.tier!r}")
        if type(self.priority) is not int:
            raise ValueError("priority 必须为整数")
        _require_non_negative_float(self.cost_per_1m_input_usd, "cost_per_1m_input_usd")
        _require_non_negative_float(self.cost_per_1m_output_usd, "cost_per_1m_output_usd")
        _require_positive_int(self.max_context_tokens, "max_context_tokens")
        _require_non_negative_int(self.rpm, "rpm")
        _require_non_negative_int(self.tpm, "tpm")
        _require_positive_int(self.max_parallel_requests, "max_parallel_requests")
        _require_positive_float(self.ttft_timeout_seconds, "ttft_timeout_seconds")
        _require_positive_float(self.chunk_timeout_seconds, "chunk_timeout_seconds")

    @property
    def is_drained(self) -> bool:
        """rpm==0 或 tpm==0 明确表示摘流停用，绝不按假值兜底为无限制（litellm #61509）。"""
        return self.rpm <= 0 or self.tpm <= 0


def load_router_endpoints_from_env(
    environ: Mapping[str, str] | None = None,
) -> list[ModelEndpointConfig]:
    """统一读取 LLM_* 环境变量组装快/标准/强/备端点清单，严禁硬编码供应商私有前缀。"""
    env = os.environ if environ is None else environ
    base_key = _validate_env_api_key(env.get("LLM_API_KEY", ""), "LLM_API_KEY")
    base_url = _validate_http_base_url(env.get("LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL)

    endpoints: list[ModelEndpointConfig] = []

    fast_model = env.get("LLM_FAST_MODEL", "").strip()
    if fast_model:
        fast_url = _validate_http_base_url(env.get("LLM_FAST_BASE_URL", base_url).strip() or base_url)
        fast_key_raw = env.get("LLM_FAST_API_KEY")
        fast_key = _validate_env_api_key(fast_key_raw, "LLM_FAST_API_KEY") if fast_key_raw is not None else base_key
        endpoints.append(
            ModelEndpointConfig(
                endpoint_id="primary-fast",
                provider="openai-compatible",
                model=fast_model,
                base_url=fast_url,
                api_key=fast_key,
                tier="fast",
                priority=10,
                cost_per_1m_input_usd=0.2,
                cost_per_1m_output_usd=0.6,
            )
        )

    standard_model_raw = env.get("LLM_MODEL", "").strip()
    if standard_model_raw or not fast_model:
        standard_model = standard_model_raw or DEFAULT_FAST_MODEL
        endpoints.append(
            ModelEndpointConfig(
                endpoint_id="primary-standard",
                provider="openai-compatible",
                model=standard_model,
                base_url=base_url,
                api_key=base_key,
                tier="standard",
                priority=10,
                cost_per_1m_input_usd=0.5,
                cost_per_1m_output_usd=1.5,
            )
        )

    strong_model = env.get("LLM_STRONG_MODEL", "").strip()
    if strong_model:
        strong_url = _validate_http_base_url(env.get("LLM_STRONG_BASE_URL", base_url).strip() or base_url)
        strong_key_raw = env.get("LLM_STRONG_API_KEY")
        strong_key = (
            _validate_env_api_key(strong_key_raw, "LLM_STRONG_API_KEY") if strong_key_raw is not None else base_key
        )
        endpoints.append(
            ModelEndpointConfig(
                endpoint_id="primary-strong",
                provider="openai-compatible",
                model=strong_model,
                base_url=strong_url,
                api_key=strong_key,
                tier="strong",
                priority=10,
                cost_per_1m_input_usd=2.0,
                cost_per_1m_output_usd=6.0,
            )
        )

    backup_model = env.get("LLM_BACKUP_MODEL", "").strip()
    if backup_model:
        backup_url = _validate_http_base_url(env.get("LLM_BACKUP_BASE_URL", base_url).strip() or base_url)
        backup_key_raw = env.get("LLM_BACKUP_API_KEY")
        backup_key = (
            _validate_env_api_key(backup_key_raw, "LLM_BACKUP_API_KEY") if backup_key_raw is not None else base_key
        )
        backup_tier_raw = env.get("LLM_BACKUP_TIER", "").strip().lower()
        if backup_tier_raw in _TIER_ORDER:
            backup_tier: ModelTier = backup_tier_raw  # type: ignore[assignment]
        elif strong_model:
            backup_tier = "strong"
        elif standard_model_raw or not fast_model:
            backup_tier = "standard"
        else:
            backup_tier = "fast"
        endpoints.append(
            ModelEndpointConfig(
                endpoint_id="backup-failover",
                provider="openai-compatible",
                model=backup_model,
                base_url=backup_url,
                api_key=backup_key,
                tier=backup_tier,
                priority=20,
                cost_per_1m_input_usd=1.0,
                cost_per_1m_output_usd=3.0,
            )
        )

    return endpoints


def _requests_structured_format(payload: Mapping[str, Any]) -> bool:
    """同时识别 Chat Completions 的 response_format 与 Responses API 的 text.format 结构化声明。"""
    if payload.get("response_format"):
        return True
    text_cfg = payload.get("text")
    if isinstance(text_cfg, Mapping) and text_cfg.get("format"):
        return True
    return False


def build_unredirected_http_request(
    endpoint: ModelEndpointConfig,
    path: str,
    payload: Mapping[str, Any],
    *,
    extra_options: Mapping[str, Any] | None = None,
    drop_unsupported_params: bool = False,
) -> tuple[urllib.request.Request, dict[str, Any], list[str]]:
    """构造带能力校验、选项深合并与防 302 泄露凭据的标准 HTTP 请求对象。"""
    if type(path) is not str or not path.startswith("/") or any(c in path for c in ("\r", "\n", " ")):
        raise ValueError(f"path 必须为以 / 开头的干净路径: {path!r}")

    merged = deep_merge_options(payload, extra_options or {})
    merged["model"] = endpoint.model

    if merged.get("tools") and not endpoint.supports_tools:
        raise ModelFeatureUnsupportedError(
            f"端点 {endpoint.endpoint_id} 不支持 tools，拒绝静默丢弃工具定义（pydantic-ai #15494）"
        )
    if _requests_structured_format(merged) and not endpoint.supports_json_schema:
        raise ModelFeatureUnsupportedError(
            f"端点 {endpoint.endpoint_id} 不支持结构化输出参数（response_format / text.format）"
        )
    if merged.get("stream") is True and not endpoint.supports_streaming:
        raise ModelFeatureUnsupportedError(
            f"端点 {endpoint.endpoint_id} 不支持流式输出"
        )

    core_fields = frozenset({"model", "messages", "stream"})
    dropped: list[str] = []
    for key in list(merged.keys()):
        if key in core_fields or key in endpoint.supported_optional_params:
            continue
        if drop_unsupported_params:
            merged.pop(key)
            dropped.append(key)
        else:
            raise ModelFeatureUnsupportedError(
                f"端点 {endpoint.endpoint_id} 不支持参数 {key!r}；如需降级丢弃须显式开启 drop_unsupported_params=True"
            )

    body = json.dumps(merged, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = urllib.request.Request(
        url=f"{endpoint.base_url}{path}",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # 凭据放 unredirected_hdrs，防止恶意或误配 302 重定向把密钥转发给外部域名
    req.add_unredirected_header("Authorization", f"Bearer {endpoint.api_key}")
    return req, merged, dropped


@dataclass
class _EndpointHealth:
    state: CircuitState = "closed"
    epoch: int = 0
    consecutive_failures: int = 0
    cooldown_until: float = 0.0
    half_open_probe_lease_id: int | None = None
    in_flight: int = 0
    ewma_ttft_ms: float | None = None


@dataclass(frozen=True)
class SlotLease:
    """绑定熔断代次与探针身份的单次调用租约（防旧请求清空新冷却、防旧探针误释新占位）。"""

    lease_id: int
    endpoint_id: str
    is_half_open_probe: bool
    circuit_epoch: int


class DeploymentHealthTracker:
    """租约绑定三态熔断器 + 单调延后冷却 + 并发槽位治理器。"""

    def __init__(
        self,
        *,
        failure_threshold: int = 2,
        base_cooldown_seconds: float = 15.0,
        max_cooldown_seconds: float = 120.0,
        ewma_alpha: float = 0.3,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.failure_threshold = _require_positive_int(failure_threshold, "failure_threshold")
        self.base_cooldown_seconds = _require_positive_float(base_cooldown_seconds, "base_cooldown_seconds")
        self.max_cooldown_seconds = _require_positive_float(max_cooldown_seconds, "max_cooldown_seconds")
        if self.max_cooldown_seconds < self.base_cooldown_seconds:
            raise ValueError("max_cooldown_seconds 必须 >= base_cooldown_seconds")
        alpha = _require_positive_float(ewma_alpha, "ewma_alpha")
        if alpha > 1.0:
            raise ValueError("ewma_alpha 必须在 (0, 1] 之间")
        self.ewma_alpha = alpha
        self._clock = time.perf_counter if clock is None else clock
        self._lock = threading.RLock()
        self._states: dict[str, _EndpointHealth] = {}
        self._active_leases: set[int] = set()
        self._next_lease_id: int = 1
        self.cooldown_read_count: int = 0

    def _get(self, endpoint_id: str) -> _EndpointHealth:
        st = self._states.get(endpoint_id)
        if st is None:
            st = _EndpointHealth()
            self._states[endpoint_id] = st
        return st

    def snapshot_state(self, endpoint_id: str) -> tuple[CircuitState, int, float]:
        """仅查询指定候选部署的健康快照（不扫描无关分组，对齐 litellm #52913）。"""
        with self._lock:
            self.cooldown_read_count += 1
            st = self._get(endpoint_id)
            now = self._clock()
            effective_state = st.state
            if st.state == "open" and now >= st.cooldown_until:
                effective_state = "half_open"
            remaining = max(0.0, st.cooldown_until - now) if st.state == "open" else 0.0
            return effective_state, st.in_flight, remaining

    def get_ewma_ttft_ms(self, endpoint_id: str) -> float | None:
        with self._lock:
            st = self._states.get(endpoint_id)
            return None if st is None else st.ewma_ttft_ms

    def try_acquire_slot(self, endpoint: ModelEndpointConfig) -> tuple[SlotLease | None, str]:
        """原子校验摘流、冷却熔断、半开单探针与并发上限，成功返回须在流彻底结束后归还的租约。"""
        if endpoint.is_drained:
            return None, "drained_zero_limit"
        with self._lock:
            self.cooldown_read_count += 1
            st = self._get(endpoint.endpoint_id)
            now = self._clock()
            is_probe = False

            if st.state == "open":
                if now < st.cooldown_until:
                    return None, "circuit_open"
                st.state = "half_open"
                st.half_open_probe_lease_id = None

            if st.state == "half_open":
                if st.half_open_probe_lease_id is not None:
                    return None, "half_open_probe_busy"
                is_probe = True

            if st.in_flight >= endpoint.max_parallel_requests:
                return None, "max_parallel_reached"

            lease_id = self._next_lease_id
            self._next_lease_id += 1
            st.in_flight += 1
            if is_probe:
                st.half_open_probe_lease_id = lease_id
            lease = SlotLease(
                lease_id=lease_id,
                endpoint_id=endpoint.endpoint_id,
                is_half_open_probe=is_probe,
                circuit_epoch=st.epoch,
            )
            self._active_leases.add(lease_id)
            return lease, "acquired"

    def release_slot(self, lease: SlotLease) -> None:
        """幂等释放并发名额；仅当探针身份匹配时才解除当前半开占位。"""
        with self._lock:
            if lease.lease_id not in self._active_leases:
                return
            self._active_leases.remove(lease.lease_id)
            st = self._get(lease.endpoint_id)
            st.in_flight = max(0, st.in_flight - 1)
            if lease.is_half_open_probe and st.half_open_probe_lease_id == lease.lease_id:
                st.half_open_probe_lease_id = None

    def record_success(
        self,
        endpoint_id: str,
        *,
        ttft_ms: float | None = None,
        lease: SlotLease | None = None,
    ) -> bool:
        """记录成功并按租约代次防旧请求清空新冷却；返回本次是否允许更新熔断为 CLOSED。"""
        with self._lock:
            st = self._get(endpoint_id)
            if ttft_ms is not None and math.isfinite(ttft_ms) and ttft_ms >= 0.0:
                if st.ewma_ttft_ms is None:
                    st.ewma_ttft_ms = ttft_ms
                else:
                    st.ewma_ttft_ms = (
                        self.ewma_alpha * ttft_ms + (1.0 - self.ewma_alpha) * st.ewma_ttft_ms
                    )

            if lease is not None:
                if lease.endpoint_id != endpoint_id:
                    raise ValueError(f"租约端点 {lease.endpoint_id!r} 与目标 {endpoint_id!r} 不匹配")
                # 若熔断代次已被并发故障推进，过期请求成功绝不能清空新建的冷却窗口
                if lease.circuit_epoch != st.epoch:
                    return False
                if st.state == "half_open" and st.half_open_probe_lease_id != lease.lease_id:
                    return False

            st.state = "closed"
            st.consecutive_failures = 0
            st.cooldown_until = 0.0
            st.half_open_probe_lease_id = None
            return True

    def record_failure(
        self,
        endpoint_id: str,
        error: CanonicalModelError,
        *,
        lease: SlotLease | None = None,
    ) -> bool:
        """按错误分类更新熔断并推进代次；重复冷却只能单调延后（对齐 litellm #60682）。"""
        if not error.affects_deployment_health:
            return False
        with self._lock:
            st = self._get(endpoint_id)
            now = self._clock()
            st.consecutive_failures += 1

            is_active_probe = (
                lease is not None
                and lease.is_half_open_probe
                and st.half_open_probe_lease_id == lease.lease_id
            )
            should_open = (
                st.state == "open"
                or is_active_probe
                or (st.state == "half_open" and lease is None)
                or error.category == "rate_limit"
                or st.consecutive_failures >= self.failure_threshold
            )
            if not should_open:
                return False

            base = self.base_cooldown_seconds
            if error.retry_after_seconds is not None:
                duration = max(base, error.retry_after_seconds)
            else:
                exponent = min(st.consecutive_failures - 1, 4)
                duration = base * (2**exponent)
            duration = min(duration, self.max_cooldown_seconds)

            new_deadline = now + duration
            st.cooldown_until = max(st.cooldown_until, new_deadline)
            st.state = "open"
            st.epoch += 1
            st.half_open_probe_lease_id = None
            return True


@dataclass(frozen=True)
class RouteRequest:
    """路由请求元数据，显式区分主会话、子 Agent 与后台辅助流量以防档位串味。"""

    prompt: str
    estimated_input_tokens: int = 512
    requested_tier: ModelTier | None = None
    requires_tools: bool = False
    requires_structured_output: bool = False
    requires_streaming: bool = True
    strategy: RoutingStrategy = "priority"
    session_id: str | None = None
    child_session_id: str | None = None
    is_background_housekeeping: bool = False
    repin_on_failover: bool = False
    min_context_tokens: int = 0

    def __post_init__(self) -> None:
        if type(self.prompt) is not str:
            raise TypeError("prompt 必须为字符串")
        _require_non_negative_int(self.estimated_input_tokens, "estimated_input_tokens")
        _require_non_negative_int(self.min_context_tokens, "min_context_tokens")
        if self.requested_tier is not None and self.requested_tier not in _TIER_ORDER:
            raise ValueError(f"不支持的 requested_tier: {self.requested_tier!r}")
        if self.strategy not in ("priority", "lowest_cost", "lowest_latency"):
            raise ValueError(f"不支持的 strategy: {self.strategy!r}")


def strip_harness_boilerplate(prompt: str) -> str:
    """剥离编排框架注入的提醒与子任务封装标签，避免把框架 plumbing 误当新用户输入重判复杂度（litellm #51176）。"""
    return _HARNESS_BLOCK_RE.sub(" ", prompt).strip()


def classify_task_tier(request: RouteRequest) -> ModelTier:
    """确定性任务分层规则：显式档位优先，后台辅助强制走快模型，其余按去噪后任务特征判定。"""
    if request.requested_tier is not None:
        return request.requested_tier
    if request.is_background_housekeeping:
        return "fast"

    clean_prompt = strip_harness_boilerplate(request.prompt)
    lowered = clean_prompt.lower()
    if request.estimated_input_tokens >= 16_000:
        return "strong"
    if any(cue in lowered for cue in _COMPLEX_CUES) and (
        request.requires_tools or len(clean_prompt) >= 60
    ):
        return "strong"
    if request.requires_tools or request.requires_structured_output or len(clean_prompt) >= 180:
        return "standard"
    return "fast"


def escalate_tier(
    current_tier: ModelTier,
    *,
    escalation_count: int,
    max_escalations: int = 1,
) -> ModelTier | None:
    """单调有界升档（fast -> standard -> strong），到达上限返回 None 防止来回横跳。"""
    _require_non_negative_int(escalation_count, "escalation_count")
    _require_non_negative_int(max_escalations, "max_escalations")
    if escalation_count >= max_escalations:
        return None
    idx = _TIER_ORDER[current_tier]
    if idx + 1 >= len(_TIER_SEQUENCE):
        return None
    return _TIER_SEQUENCE[idx + 1]


class ModelRouter:
    """按任务分层、能力过滤、隔离亲和性绑定与冷却作用域控制的多模型路由器。"""

    def __init__(
        self,
        endpoints: Sequence[ModelEndpointConfig],
        health: DeploymentHealthTracker | None = None,
    ) -> None:
        self.health = DeploymentHealthTracker() if health is None else health
        self._lock = threading.RLock()
        self._endpoints: dict[str, ModelEndpointConfig] = {}
        self._tier_pins: dict[tuple[str, str], ModelTier] = {}
        self._deployment_pins: dict[tuple[str, str], str] = {}
        for ep in endpoints:
            self.register_endpoint(ep)

    def register_endpoint(self, endpoint: ModelEndpointConfig) -> None:
        with self._lock:
            self._endpoints[endpoint.endpoint_id] = endpoint

    def deregister_endpoint(self, endpoint_id: str) -> None:
        with self._lock:
            self._endpoints.pop(endpoint_id, None)

    def _pin_scope_key(self, request: RouteRequest) -> tuple[str, str] | None:
        """隔离主会话、子 Agent 与后台辅助请求的亲和性键，杜绝串写父级档位（litellm #48701 / #50741）。"""
        if not request.session_id or request.is_background_housekeeping:
            return None
        if request.child_session_id:
            return (request.session_id, f"child:{request.child_session_id}")
        return (request.session_id, "main")

    def resolve_tier(self, request: RouteRequest) -> ModelTier:
        """在单一临界区内原子比较并写入会话档位锁，防止并发短请求回写覆盖复杂请求升档。"""
        scope_key = self._pin_scope_key(request)
        if request.requested_tier is not None:
            tier = request.requested_tier
            if scope_key is not None:
                with self._lock:
                    self._tier_pins[scope_key] = tier
            return tier
        if request.is_background_housekeeping:
            return "fast"

        clean_prompt = strip_harness_boilerplate(request.prompt)
        classified = classify_task_tier(request)

        with self._lock:
            pinned_tier = self._tier_pins.get(scope_key) if scope_key is not None else None
            if pinned_tier is not None and not clean_prompt:
                return pinned_tier
            tier = (
                pinned_tier
                if (pinned_tier is not None and _TIER_ORDER[pinned_tier] > _TIER_ORDER[classified])
                else classified
            )
            if scope_key is not None:
                self._tier_pins[scope_key] = tier
            return tier

    def get_pinned_tier(self, session_id: str, *, child_session_id: str | None = None) -> ModelTier | None:
        key = (session_id, f"child:{child_session_id}" if child_session_id else "main")
        with self._lock:
            return self._tier_pins.get(key)

    def get_pinned_deployment(self, session_id: str, *, child_session_id: str | None = None) -> str | None:
        key = (session_id, f"child:{child_session_id}" if child_session_id else "main")
        with self._lock:
            return self._deployment_pins.get(key)

    def _endpoint_matches(self, ep: ModelEndpointConfig, request: RouteRequest, min_ctx: int) -> bool:
        if ep.is_drained:
            return False
        if ep.max_context_tokens < max(request.estimated_input_tokens, min_ctx):
            return False
        if request.requires_tools and not ep.supports_tools:
            return False
        if request.requires_structured_output and not ep.supports_json_schema:
            return False
        if request.requires_streaming and not ep.supports_streaming:
            return False
        return True

    def plan_candidates(
        self,
        request: RouteRequest,
        *,
        exclude_ids: Collection[str] = (),
        min_context_tokens: int = 0,
        max_tier_escalations: int = 1,
        allow_any_larger_context_tier: bool = False,
    ) -> tuple[ModelTier, list[ModelEndpointConfig]]:
        """返回排序后的候选端点：同档优先，受控逐级单调升档（fast->standard->strong），绝不越级乱序。"""
        target_tier = self.resolve_tier(request)
        excluded = frozenset(exclude_ids)
        scope_key = self._pin_scope_key(request)
        required_ctx = max(request.min_context_tokens, min_context_tokens)

        with self._lock:
            all_eps = list(self._endpoints.values())
            pinned_ep_id = self._deployment_pins.get(scope_key) if scope_key is not None else None
            # 已删除的部署立即失效旧 pin；仅处于冷却中的部署保留 pin 记录（litellm #61518）
            if scope_key is not None and pinned_ep_id is not None and pinned_ep_id not in self._endpoints:
                self._deployment_pins.pop(scope_key, None)
                pinned_ep_id = None

        eligible = [
            ep
            for ep in all_eps
            if ep.endpoint_id not in excluded and self._endpoint_matches(ep, request, required_ctx)
        ]

        def _rank(items: list[ModelEndpointConfig]) -> list[ModelEndpointConfig]:
            def _key(ep: ModelEndpointConfig) -> tuple[Any, ...]:
                is_pinned = 0 if ep.endpoint_id == pinned_ep_id else 1
                if request.strategy == "lowest_cost":
                    metric = ep.cost_per_1m_input_usd + ep.cost_per_1m_output_usd
                elif request.strategy == "lowest_latency":
                    ewma = self.health.get_ewma_ttft_ms(ep.endpoint_id)
                    metric = ewma if ewma is not None else float(ep.priority) * 100.0
                else:
                    metric = float(ep.priority)
                return (is_pinned, metric, ep.priority, ep.endpoint_id)

            return sorted(items, key=_key)

        # 严格按同档 -> 单调升档序列（受 max_tier_escalations 限制）排布；遇上下文溢流可放行更大窗口档
        tier_chain: list[ModelTier] = [target_tier]
        if allow_any_larger_context_tier:
            for t in _TIER_SEQUENCE:
                if _TIER_ORDER[t] > _TIER_ORDER[target_tier]:
                    tier_chain.append(t)
        else:
            cur: ModelTier | None = target_tier
            for step in range(max_tier_escalations):
                cur = escalate_tier(cur, escalation_count=step, max_escalations=max_tier_escalations)
                if cur is None:
                    break
                tier_chain.append(cur)

        ordered: list[ModelEndpointConfig] = []
        for tier in tier_chain:
            ordered.extend(_rank([ep for ep in eligible if ep.tier == tier]))
        return target_tier, ordered

    def update_pin_after_serve(self, request: RouteRequest, served_endpoint_id: str) -> None:
        scope_key = self._pin_scope_key(request)
        if scope_key is None:
            return
        with self._lock:
            if served_endpoint_id not in self._endpoints:
                return
            current_pin = self._deployment_pins.get(scope_key)
            if current_pin is None or current_pin not in self._endpoints or request.repin_on_failover:
                self._deployment_pins[scope_key] = served_endpoint_id


@dataclass(frozen=True)
class StreamChunk:
    """流式输出统一事件：显式区分保活/生命周期帧、正文增量、工具增量、终态与中段断流错误。"""

    kind: ChunkKind
    content: str = ""
    finish_reason: str | None = None
    endpoint_id: str | None = None
    output_mode: OutputMode | None = None
    error_code: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class AttemptRecord:
    endpoint_id: str
    model: str
    outcome: Literal["served", "failed_before_commit", "failed_after_commit", "skipped"]
    error_category: str | None = None
    provider_error_type: str | None = None
    detail: str | None = None


@dataclass
class FailoverAudit:
    """单次流式请求的切备、归属计费、清理异常与终态审计账本（对齐 litellm #59438 / #59719；pydantic-ai #14766）。"""

    resolved_tier: ModelTier = "standard"
    served_endpoint_id: str | None = None
    served_model: str | None = None
    resolved_output_mode: OutputMode | None = None
    served_output_chunks: int = 0
    committed: bool = False
    partial_failure: bool = False
    client_cancelled: bool = False
    attempts: list[AttemptRecord] = field(default_factory=list)
    cleanup_errors: list[str] = field(default_factory=list)


async def _close_stream_and_release(
    stream: AsyncIterator[Any] | None,
    *,
    health: DeploymentHealthTracker,
    lease: SlotLease,
    endpoint_id: str,
    cleanup_timeout_seconds: float,
    cleanup_errors: list[str],
    pending_read_task: asyncio.Task[Any] | None = None,
) -> None:
    """带超时护栏地取消在途读任务并关闭上游流：彻底退场再释放槽位，卡死超时则绑定退场回调继续占槽。"""
    deadline = time.perf_counter() + cleanup_timeout_seconds
    cancelled_exc: asyncio.CancelledError | None = None

    if pending_read_task is not None and not pending_read_task.done():
        pending_read_task.cancel()
        while not pending_read_task.done():
            rem = deadline - time.perf_counter()
            if rem <= 0.0:
                cleanup_errors.append(f"{endpoint_id}:read_cancel_timeout")
                pending_read_task.add_done_callback(lambda _t: health.release_slot(lease))
                if cancelled_exc is not None:
                    raise cancelled_exc
                return
            try:
                # 用 asyncio.wait 等待内部任务，绝不把内部被取消误当成外层任务取消
                await asyncio.wait({pending_read_task}, timeout=rem)
            except asyncio.CancelledError as exc:
                cancelled_exc = exc
        if pending_read_task.done() and not pending_read_task.cancelled():
            _ = pending_read_task.exception()

    aclose = getattr(stream, "aclose", None) if stream is not None else None
    if aclose is None:
        health.release_slot(lease)
        if cancelled_exc is not None:
            raise cancelled_exc
        return

    close_task: asyncio.Task[Any] = asyncio.create_task(aclose())
    while not close_task.done():
        rem = deadline - time.perf_counter()
        if rem <= 0.0:
            cleanup_errors.append(f"{endpoint_id}:aclose_timeout")
            close_task.add_done_callback(lambda _t: health.release_slot(lease))
            if cancelled_exc is not None:
                raise cancelled_exc
            return
        try:
            await asyncio.wait({close_task}, timeout=rem)
        except asyncio.CancelledError as exc:
            cancelled_exc = exc

    if close_task.done() and not close_task.cancelled():
        exc = close_task.exception()
        if exc is not None:
            cleanup_errors.append(f"{endpoint_id}:{type(exc).__name__}")
    health.release_slot(lease)
    if cancelled_exc is not None:
        raise cancelled_exc


async def stream_with_pre_commit_failover(
    router: ModelRouter,
    request: RouteRequest,
    open_stream: Callable[[ModelEndpointConfig, RouteRequest], AsyncIterator[StreamChunk]],
    *,
    audit: FailoverAudit | None = None,
    max_failovers: int = 3,
    max_tier_escalations: int = 1,
    total_timeout_seconds: float | None = None,
    cleanup_timeout_seconds: float = 2.0,
    clock: Callable[[], float] | None = None,
) -> AsyncIterator[StreamChunk]:
    """流式首包前无感容灾切备；首包已提交给客户端后严禁静默重放，无终态 EOF 明确报 PARTIAL_STREAM_ERROR。"""
    _require_non_negative_int(max_failovers, "max_failovers")
    _require_non_negative_int(max_tier_escalations, "max_tier_escalations")
    _require_positive_float(cleanup_timeout_seconds, "cleanup_timeout_seconds")
    if total_timeout_seconds is not None:
        _require_positive_float(total_timeout_seconds, "total_timeout_seconds")

    now_fn = time.perf_counter if clock is None else clock
    start_ts = now_fn()
    record = FailoverAudit() if audit is None else audit
    attempted_ids: set[str] = set()
    min_ctx = request.min_context_tokens
    context_overflow_mode = False
    last_error: CanonicalModelError | None = None
    failover_hops = 0

    while True:
        # 每轮选路与开流前先核对全局预算，绝不把预算耗尽扣在尚未执行的健康备节点头上
        if total_timeout_seconds is not None and now_fn() >= start_ts + total_timeout_seconds:
            if last_error is not None:
                raise last_error
            raise CanonicalModelError("timeout", "流式请求全局超时预算已耗尽")

        tier, candidates = router.plan_candidates(
            request,
            exclude_ids=attempted_ids,
            min_context_tokens=min_ctx,
            max_tier_escalations=max_tier_escalations,
            allow_any_larger_context_tier=context_overflow_mode,
        )
        record.resolved_tier = tier

        chosen: ModelEndpointConfig | None = None
        lease: SlotLease | None = None
        for ep in candidates:
            acquired, reason = router.health.try_acquire_slot(ep)
            if acquired is not None:
                chosen = ep
                lease = acquired
                break
            attempted_ids.add(ep.endpoint_id)
            record.attempts.append(
                AttemptRecord(
                    endpoint_id=ep.endpoint_id,
                    model=ep.model,
                    outcome="skipped",
                    detail=reason,
                )
            )

        if chosen is None or lease is None:
            if last_error is not None:
                raise last_error
            raise CanonicalModelError(
                "server_error",
                f"无可用健康模型端点（tier={tier}, attempted={sorted(attempted_ids)}）",
            )

        attempted_ids.add(chosen.endpoint_id)
        attempt_start = now_fn()
        if total_timeout_seconds is not None and attempt_start >= start_ts + total_timeout_seconds:
            router.health.release_slot(lease)
            if last_error is not None:
                raise last_error
            raise CanonicalModelError("timeout", "流式请求全局超时预算已耗尽")

        ttft_deadline = attempt_start + chosen.ttft_timeout_seconds
        committed_here = False
        stream: AsyncIterator[StreamChunk] | None = None
        pending_read_task: asyncio.Task[StreamChunk] | None = None
        resolved_mode: OutputMode = chosen.default_output_mode
        closed_and_released = False

        try:
            stream = open_stream(chosen, request)
            aiter = stream.__aiter__()

            while True:
                now = now_fn()
                global_rem = (start_ts + total_timeout_seconds - now) if total_timeout_seconds is not None else None
                local_budget = (ttft_deadline - now) if not committed_here else chosen.chunk_timeout_seconds
                if global_rem is not None and global_rem <= 0.0:
                    raise CanonicalModelError(
                        "timeout",
                        "流式请求全局超时预算已耗尽",
                        status_code=408,
                        provider_error_type="TotalTimeoutError",
                        endpoint_id=chosen.endpoint_id,
                    )
                is_global_cap = global_rem is not None and global_rem <= local_budget
                step_budget = global_rem if is_global_cap else local_budget
                if step_budget <= 0.0:
                    raise TimeoutError(
                        "首字超时（TTFT）" if not committed_here else "流式分片空闲超时"
                    )

                # 独立管理读任务，防止上游生成器在 finally 卡死时无限拖住 asyncio.wait_for
                pending_read_task = asyncio.create_task(aiter.__anext__())
                done, _ = await asyncio.wait({pending_read_task}, timeout=step_budget)
                if pending_read_task not in done:
                    if is_global_cap or (
                        total_timeout_seconds is not None and now_fn() >= start_ts + total_timeout_seconds
                    ):
                        raise CanonicalModelError(
                            "timeout",
                            "流式请求全局超时预算已耗尽",
                            status_code=408,
                            provider_error_type="TotalTimeoutError",
                            endpoint_id=chosen.endpoint_id,
                        )
                    raise TimeoutError(
                        "首字超时（TTFT）" if not committed_here else "流式分片空闲超时"
                    )

                read_task = pending_read_task
                pending_read_task = None
                try:
                    chunk = read_task.result()
                except StopAsyncIteration:
                    if not committed_here:
                        raise CanonicalModelError(
                            "server_error",
                            "上游流未输出任何有效内容即提前结束",
                            endpoint_id=chosen.endpoint_id,
                            provider_error_type="EmptyStreamError",
                        )
                    # 首包后未收到显式 done 帧即 EOF，严禁把半截残缺回答记成成功
                    raise CanonicalModelError(
                        "connection_error",
                        "上游流未发送显式 done 终态即提前结束（PrematureEOF）",
                        endpoint_id=chosen.endpoint_id,
                        provider_error_type="PrematureEOFError",
                    )

                if chunk.kind in ("lifecycle", "keepalive"):
                    continue

                if chunk.kind in ("delta", "tool_call") and not chunk.content:
                    # 空文本增量与空工具增量均不触发首包提交，也不重置 TTFT 倒计时
                    continue

                if chunk.kind in ("delta", "tool_call"):
                    if not committed_here:
                        committed_here = True
                        record.committed = True
                        record.served_endpoint_id = chosen.endpoint_id
                        record.served_model = chosen.model
                        resolved_mode = chunk.output_mode or chosen.default_output_mode
                        record.resolved_output_mode = resolved_mode
                        ttft_ms = max(0.0, (now_fn() - attempt_start) * 1000.0)
                        router.health.record_success(chosen.endpoint_id, ttft_ms=ttft_ms, lease=lease)
                    record.served_output_chunks += 1
                    yield StreamChunk(
                        kind=chunk.kind,
                        content=chunk.content,
                        finish_reason=chunk.finish_reason,
                        endpoint_id=chosen.endpoint_id,
                        output_mode=resolved_mode,
                    )
                    continue

                if chunk.kind == "done":
                    if not committed_here:
                        committed_here = True
                        record.committed = True
                        record.served_endpoint_id = chosen.endpoint_id
                        record.served_model = chosen.model
                        resolved_mode = chunk.output_mode or chosen.default_output_mode
                        record.resolved_output_mode = resolved_mode
                    router.health.record_success(chosen.endpoint_id, lease=lease)
                    router.update_pin_after_serve(request, chosen.endpoint_id)
                    record.attempts.append(
                        AttemptRecord(
                            endpoint_id=chosen.endpoint_id,
                            model=chosen.model,
                            outcome="served",
                        )
                    )
                    yield StreamChunk(
                        kind="done",
                        content=chunk.content,
                        finish_reason=chunk.finish_reason or "stop",
                        endpoint_id=chosen.endpoint_id,
                        output_mode=resolved_mode,
                    )
                    return

                if chunk.kind == "error":
                    raise CanonicalModelError(
                        "server_error",
                        chunk.detail or "上游返回流式错误帧",
                        endpoint_id=chosen.endpoint_id,
                        provider_error_type=chunk.error_code or "StreamErrorFrame",
                    )

        except (asyncio.CancelledError, GeneratorExit):
            record.client_cancelled = True
            raise
        except Exception as exc:
            canonical = classify_provider_error(
                exc,
                endpoint_id=chosen.endpoint_id,
                secrets=(chosen.api_key,),
            )
            # 先在释放探针租约前更新健康状态，确保半开探针失败立即重开 OPEN 冷却；全局预算耗尽不误伤端点
            if canonical.provider_error_type != "TotalTimeoutError":
                router.health.record_failure(chosen.endpoint_id, canonical, lease=lease)

            closed_and_released = True
            await _close_stream_and_release(
                stream,
                health=router.health,
                lease=lease,
                endpoint_id=chosen.endpoint_id,
                cleanup_timeout_seconds=cleanup_timeout_seconds,
                cleanup_errors=record.cleanup_errors,
                pending_read_task=pending_read_task,
            )
            pending_read_task = None

            if committed_here:
                record.partial_failure = True
                record.attempts.append(
                    AttemptRecord(
                        endpoint_id=chosen.endpoint_id,
                        model=chosen.model,
                        outcome="failed_after_commit",
                        error_category=canonical.category,
                        provider_error_type=canonical.provider_error_type,
                        detail=str(canonical),
                    )
                )
                yield StreamChunk(
                    kind="error",
                    error_code="PARTIAL_STREAM_ERROR",
                    endpoint_id=chosen.endpoint_id,
                    output_mode=resolved_mode,
                    detail=f"流式输出已提交后上游中断（{canonical.provider_error_type}），已终止以防脏拼",
                )
                return

            record.attempts.append(
                AttemptRecord(
                    endpoint_id=chosen.endpoint_id,
                    model=chosen.model,
                    outcome="failed_before_commit",
                    error_category=canonical.category,
                    provider_error_type=canonical.provider_error_type,
                    detail=str(canonical),
                )
            )
            last_error = canonical
            budget_exhausted = (
                canonical.provider_error_type == "TotalTimeoutError"
                or (total_timeout_seconds is not None and now_fn() >= start_ts + total_timeout_seconds)
            )
            if not canonical.failover_eligible or failover_hops >= max_failovers or budget_exhausted:
                raise canonical from exc
            if canonical.category == "context_length_exceeded":
                min_ctx = max(min_ctx, chosen.max_context_tokens + 1)
                context_overflow_mode = True
            failover_hops += 1
        finally:
            if not closed_and_released:
                await _close_stream_and_release(
                    stream,
                    health=router.health,
                    lease=lease,
                    endpoint_id=chosen.endpoint_id,
                    cleanup_timeout_seconds=cleanup_timeout_seconds,
                    cleanup_errors=record.cleanup_errors,
                    pending_read_task=pending_read_task,
                )


__all__ = [
    "AttemptRecord",
    "CanonicalModelError",
    "DeploymentHealthTracker",
    "FailoverAudit",
    "ModelEndpointConfig",
    "ModelFeatureUnsupportedError",
    "ModelRouter",
    "RouteRequest",
    "SlotLease",
    "StreamChunk",
    "StreamEnvelopeError",
    "build_unredirected_http_request",
    "classify_provider_error",
    "deep_merge_options",
    "escalate_tier",
    "load_router_endpoints_from_env",
    "parse_retry_after_seconds",
    "redact_secrets",
    "stream_with_pre_commit_failover",
    "strip_harness_boilerplate",
]


def _self_test() -> None:
    now_box = [100.0]
    health = DeploymentHealthTracker(failure_threshold=2, base_cooldown_seconds=10.0, clock=lambda: now_box[0])
    primary = ModelEndpointConfig(
        endpoint_id="fast-a",
        provider="dashscope",
        model="qwen3.7-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="sk-demo-primary-secret",
        tier="fast",
        priority=10,
        ttft_timeout_seconds=0.05,
        default_output_mode="native_schema",
    )
    drained = ModelEndpointConfig(
        endpoint_id="fast-drained",
        provider="dashscope",
        model="qwen3.7-flash",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="sk-demo-drained",
        tier="fast",
        priority=1,
        rpm=0,
    )
    backup = ModelEndpointConfig(
        endpoint_id="fast-b",
        provider="backup",
        model="qwen3.7-backup",
        base_url="https://example.com/v1",
        api_key="sk-demo-backup-secret",
        tier="fast",
        priority=20,
        ttft_timeout_seconds=0.2,
        default_output_mode="tool_call",
    )
    router = ModelRouter([drained, primary, backup], health=health)

    async def run_checks() -> None:
        async def open_stream(ep: ModelEndpointConfig, _req: RouteRequest) -> AsyncIterator[StreamChunk]:
            if ep.endpoint_id == "fast-a":
                yield StreamChunk(kind="keepalive")
                yield StreamChunk(kind="delta", content="")
                await asyncio.sleep(0.08)
                yield StreamChunk(kind="delta", content="太晚了")
            else:
                yield StreamChunk(kind="delta", content="备节点正常首包")
                yield StreamChunk(kind="done", finish_reason="stop")

        audit = FailoverAudit()
        req = RouteRequest(prompt="提取这份工单里的订单号", session_id="s1")
        async with contextlib.aclosing(
            stream_with_pre_commit_failover(router, req, open_stream, audit=audit)
        ) as stream:
            chunks = [c async for c in stream]
        assert "".join(c.content for c in chunks if c.kind == "delta") == "备节点正常首包"
        assert audit.served_endpoint_id == "fast-b" and audit.resolved_output_mode == "tool_call"
        assert audit.attempts[0].error_category == "timeout"
        assert all(a.endpoint_id != "fast-drained" for a in audit.attempts)

        # 首包后无显式 done 即 EOF，绝不误判成 served
        eof_audit = FailoverAudit()

        async def premature_eof(_ep: ModelEndpointConfig, _req: RouteRequest) -> AsyncIterator[StreamChunk]:
            yield StreamChunk(kind="delta", content="半截回答")

        async with contextlib.aclosing(
            stream_with_pre_commit_failover(router, RouteRequest(prompt="你好"), premature_eof, audit=eof_audit)
        ) as stream2:
            out2 = [c async for c in stream2]
        assert eof_audit.partial_failure and out2[-1].error_code == "PARTIAL_STREAM_ERROR"

    asyncio.run(run_checks())
    print("model_router_failover_guard 自检通过：摘流隔离、TTFT 首包前无感切备与首包后防脏拼均正常。")


if __name__ == "__main__":
    _self_test()
