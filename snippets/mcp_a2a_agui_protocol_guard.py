"""可直接复制的 MCP / A2A / AG-UI 三协议线生命周期、鉴权与状态机守卫（兼容 Python 3.10+）。

真实上游参考：
- modelcontextprotocol/python-sdk PR #4063 / #4053 / #4051 / #4035 / #4170（取消作用域下屏蔽保护发 DELETE 防服务端会话泄漏、
  404 会话丢失与超时/断连异常分型、单 SSE 事件 1 MiB 体积限制、202 后会话关闭竞态与深嵌套畸形 JSON 防护）
- modelcontextprotocol/typescript-sdk PR #2929 / #2597（Bearer Token 受众 expectedResource 绑定防跨服务令牌重放、
  OAuth 令牌端点非回环强制 HTTPS 且放行 *.localhost）
- BerriAI/litellm PR #60794 / #57915（拦截空/空白 scope 声明防误签全量凭证、统一校验持久化的 OAuth2 token_url）
- pydantic/pydantic-ai PR #14563 / #16415 / #16484（list_changed 代次缓存防在途旧响应脏回写、stdio 取消屏蔽防孤儿进程）
- openai/openai-agents-python PR #4094 / #6658 / #6663（MCP 列表自动分页防截断与凭据脱敏、404 会话过期续期仅限只读/显式声明、
  含托管 MCP 副作用请求禁止盲目重放）
- vercel/ai PR #26533 / #25759（MCP 歧义失败仅重试 readOnlyHint/idempotentHint 工具防退款重跑、isError 协议错误与业务字段消歧）
- a2aproject/a2a-js PR #887 · a2a-java PR #1392 / #1315 · a2a-go PR #625 · a2a-python PR #1704（挂起态取消防挂死、
  终态拒收迟到产出物、阻塞读取前排空队列、中断挂起态不断流、前向兼容未知状态枚举）
- ag-ui-protocol/ag-ui PR #3670 / #3202 / #3500 / #3542（取消运行闭合打开跨度、失败工具强制成对流式推 TOOL_CALL_RESULT、
  RUN_STARTED 深拷贝防引用污染调用方输入、单一事件工厂统一校验）

解决三类协议线线上高频暗坑：
1. MCP 协议线：校验 OAuth token_url 与 Bearer 受众/非空 scope、维护 list_changed 代次防止脏缓存回写、
   严格按只读/幂等注解约束 5xx/404 重试防写操作重跑、在已取消任务中屏蔽保护完成会话清理且不吞 CancelledError。
2. A2A 协议线：区分中断挂起态（INPUT_REQUIRED/AUTH_REQUIRED）与终态，防止挂起态取消死等与终态写入迟到 Artifact，
   前向兼容新版对端发来的未知状态枚举。
3. AG-UI 协议线：以单一事件工厂按帧内 type 校验事件、对 RUN_STARTED 输入深拷贝隔离、确保失败工具必推成对
   TOOL_CALL_RESULT，取消运行时自动闭合悬空文本/工具跨度并标记取消终态。
"""

from __future__ import annotations

import asyncio
import copy
import math
import re
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

DEFAULT_MAX_MCP_SSE_EVENT_BYTES = 1024 * 1024  # 1 MiB（对齐 modelcontextprotocol/python-sdk #4051）

_URL_SECRET_RE = re.compile(r"(https?://)([^/@\s]+)@", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(r"([?&](?:token|api_key|key|secret|cursor|code)=)[^&\s]+", re.IGNORECASE)


# ==================== 1. MCP 协议线：鉴权、代次缓存、重试与取消屏蔽清理 ====================


class MCPError(RuntimeError):
    """MCP 协议错误基类（对齐 modelcontextprotocol/python-sdk #4053 显式异常分型）。"""


class MCPSessionNotFoundError(MCPError):
    """Streamable HTTP 带既有 MCP-Session-Id 收到 HTTP 404，服务端会话已失效。"""


class MCPRequestTimeoutError(MCPError):
    """MCP 客户端本地等待响应超时。"""


class MCPConnectionClosedError(MCPError):
    """底层传输连接提前断开。"""


class MCPEventTooLargeError(MCPError):
    """单条 SSE / Streamable HTTP 事件载荷超过体积上限。"""


class MCPAuthError(PermissionError):
    """MCP OAuth/Bearer 鉴权配置或令牌受众/作用域校验失败。"""


def redact_transport_error_text(text: str) -> str:
    """脱敏报错日志中的 URL Basic 凭证、查询参数密钥与不透明分页游标（对齐 openai-agents-python #4094）。"""
    cleaned = _URL_SECRET_RE.sub(r"\1***@", text)
    return _QUERY_SECRET_RE.sub(r"\1***", cleaned)


def _is_loopback_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    return (
        host == "localhost"
        or host.endswith(".localhost")
        or host == "127.0.0.1"
        or host in ("::1", "[::1]")
    )


def validate_oauth_token_url(token_url: str) -> str:
    """校验 MCP OAuth2 token_url：禁空白/# /反斜杠，非回环地址强制 HTTPS（对齐 litellm #57915 & ts-sdk #2597）。"""
    if not isinstance(token_url, str) or not token_url:
        raise MCPAuthError("token_url 必须为非空字符串")
    if any(ch.isspace() or ch in "#\\" for ch in token_url):
        raise MCPAuthError("token_url 不允许包含空白字符、片段 '#' 或反斜杠")
    parts = urlsplit(token_url)
    try:
        _ = parts.port
    except ValueError as exc:
        raise MCPAuthError(f"token_url 端口非法: {exc}") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise MCPAuthError("token_url 必须包含合法 http/https scheme 与主机名")
    if parts.scheme != "https" and not _is_loopback_host(parts.hostname):
        raise MCPAuthError("非本机回环地址的 OAuth token_url 必须强制使用 HTTPS")
    return token_url


def _normalize_resource_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise MCPAuthError(f"非法 resource URL: {url!r}")
    path = parts.path[:-1] if parts.path.endswith("/") and parts.path != "/" else parts.path
    if path == "/":
        path = ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def validate_bearer_token_context(
    *,
    token_aud: str | Sequence[str] | None,
    expected_resource: str,
    scope_claim: Any,
    required_scopes: Sequence[str] = (),
) -> frozenset[str]:
    """校验 MCP Bearer 受众绑定（RFC 8707）与非空 scope（对齐 ts-sdk #2929 & litellm #60794）。"""
    expected_norm = _normalize_resource_url(expected_resource)

    # 1. 受众校验：拒收签发给其他服务的合法 Token（防 Confused Deputy 重放）
    if isinstance(token_aud, str):
        aud_list = [token_aud]
    elif isinstance(token_aud, Sequence) and not isinstance(token_aud, (bytes, bytearray)):
        aud_list = [a for a in token_aud if isinstance(a, str)]
    else:
        aud_list = []

    matched = False
    for candidate in aud_list:
        try:
            if _normalize_resource_url(candidate) == expected_norm:
                matched = True
                break
        except MCPAuthError:
            continue
    if not matched:
        raise MCPAuthError("401 invalid_token: 令牌 aud 与当前 MCP 资源地址不匹配，拒绝跨服务令牌重放")

    # 2. Scope 校验：显式携带空字符串或纯空白 scope 必须拒绝，严禁退化为全量凭证（litellm #60794）
    if scope_claim is None:
        granted: frozenset[str] = frozenset()
    elif not isinstance(scope_claim, str) or not scope_claim.strip():
        raise MCPAuthError("invalid_scope: scope 声明为空或非字符串，拒绝签发/放行凭证")
    else:
        granted = frozenset(scope_claim.split())

    missing = [s for s in required_scopes if s not in granted]
    if missing:
        raise MCPAuthError(f"insufficient_scope: 缺少必要权限 {missing!r}")
    return granted


def classify_mcp_http_error(
    status_code: int,
    *,
    sent_session_id: str | None,
    detail: str = "",
) -> MCPError:
    """将 Streamable HTTP 错误显式映射为可区分异常（对齐 python-sdk #4053）。"""
    safe_detail = redact_transport_error_text(detail)
    if status_code == 404 and sent_session_id:
        return MCPSessionNotFoundError(f"MCP Streamable HTTP 会话已失效 (HTTP 404): {safe_detail}")
    return MCPError(f"MCP HTTP 错误 {status_code}: {safe_detail}")


def check_sse_event_size(payload: bytes | str, *, max_bytes: int = DEFAULT_MAX_MCP_SSE_EVENT_BYTES) -> int:
    """校验单条 MCP SSE / Streamable HTTP 事件载荷字节数，防止巨型返回击穿会话（python-sdk #4051）。"""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes 必须为正整数")
    size = len(payload.encode("utf-8")) if isinstance(payload, str) else len(payload)
    if size > max_bytes:
        raise MCPEventTooLargeError(f"单条 MCP 事件体积 {size}B 超过上限 {max_bytes}B，请先分页或裁剪返回字段")
    return size


def normalize_mcp_tool_result(raw_result: Any, *, is_mcp_envelope: bool = True) -> dict[str, Any]:
    """区分 MCP 协议层 isError: true 与业务领域对象自带的 isError 字段（对齐 vercel/ai #25759）。"""
    if (
        is_mcp_envelope
        and isinstance(raw_result, Mapping)
        and raw_result.get("isError") is True
        and isinstance(raw_result.get("content"), list)
    ):
        parts = raw_result["content"]
        if parts and all(isinstance(p, Mapping) and p.get("type") == "text" and isinstance(p.get("text"), str) for p in parts):
            return {
                "kind": "error-text",
                "is_error": True,
                "value": "\n".join(p["text"] for p in parts),
            }
        return {"kind": "error-json", "is_error": True, "value": copy.deepcopy(dict(raw_result))}
    return {"kind": "ok", "is_error": False, "value": copy.deepcopy(raw_result)}


def can_retry_mcp_tool_call(
    *,
    error: BaseException,
    request_already_sent: bool,
    read_only_hint: bool,
    idempotent_hint: bool,
    allow_session_renewal: bool = False,
    has_hosted_mcp_side_effect: bool = False,
) -> bool:
    """判定 MCP 工具失败后是否允许重试或自动续期重放（对齐 vercel/ai #26533 & openai-agents #6658/#6663）。"""
    if isinstance(error, (MCPAuthError, MCPEventTooLargeError)):
        return False
    if has_hosted_mcp_side_effect and request_already_sent:
        return False

    if isinstance(error, MCPSessionNotFoundError):
        if not allow_session_renewal:
            return False
        # 404 可能发生在 POST 副作用已落库之后，仅允许明确只读或幂等工具重建会话重放
        return (not request_already_sent) or read_only_hint or idempotent_hint

    transient = isinstance(error, (MCPRequestTimeoutError, MCPConnectionClosedError, TimeoutError, ConnectionError))
    if not transient:
        return False
    if not request_already_sent:
        return True
    return read_only_hint or idempotent_hint


class MCPSessionLifecycleGuard:
    """MCP 客户端代次列表缓存、有界自动分页与取消屏蔽会话清理守卫。"""

    def __init__(self, *, max_list_pages: int = 20) -> None:
        if type(max_list_pages) is not int or max_list_pages <= 0:
            raise ValueError("max_list_pages 必须为正整数")
        self.max_list_pages = max_list_pages
        self._generations: dict[str, int] = {"tools": 0, "prompts": 0, "resources": 0}
        self._cache: dict[str, list[dict[str, Any]] | None] = {"tools": None, "prompts": None, "resources": None}
        self._closed = False
        self._orphaned_close_tasks: set[asyncio.Task[Any]] = set()
        self.last_teardown_orphaned: bool = False

    def _require_kind(self, kind: str) -> None:
        if kind not in self._generations:
            raise ValueError(f"未知列表类型: {kind!r}")

    def on_list_changed(self, kind: str) -> int:
        """收到 notifications/*/list_changed 时递增代次并清空缓存（对齐 pydantic-ai #14563 / #16415）。"""
        self._require_kind(kind)
        self._generations[kind] += 1
        self._cache[kind] = None
        return self._generations[kind]

    async def list_with_generation_guard(
        self,
        kind: str,
        fetch_page: Callable[[str | None], Awaitable[tuple[Sequence[Mapping[str, Any]], str | None]]],
    ) -> list[dict[str, Any]]:
        """自动跟进 nextCursor 并在代次未漂移时写回缓存；在途期间若发生 list_changed 则拒绝脏回写。"""
        self._require_kind(kind)
        cached = self._cache[kind]
        if cached is not None:
            return copy.deepcopy(cached)

        gen_before = self._generations[kind]
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()

        for _ in range(self.max_list_pages):
            try:
                page_items, next_cursor = await fetch_page(cursor)
            except Exception as exc:
                raise MCPError(redact_transport_error_text(f"list_{kind} 失败: {exc}")) from exc
            items.extend(copy.deepcopy(dict(it)) for it in page_items)
            if not next_cursor:
                break
            if next_cursor in seen_cursors:
                raise MCPError(f"list_{kind} 检测到循环分页游标，已熔断")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            raise MCPError(f"list_{kind} 分页超过上限 {self.max_list_pages} 页，已熔断")

        # 只有请求发出前后代次一致才写入缓存，防止旧响应覆盖 list_changed 失效信号
        if self._generations[kind] == gen_before:
            self._cache[kind] = copy.deepcopy(items)
        return items

    async def close_session_shielded(
        self,
        terminate_fn: Callable[[bool], Awaitable[None]],
        *,
        timeout_seconds: float = 5.0,
        cancel_grace_seconds: float = 0.25,
    ) -> bool:
        """在取消作用域下屏蔽保护完成 Streamable HTTP DELETE 或 stdio 子进程关闭（python-sdk #4063 & pydantic-ai #16484）。

        terminate_fn 接收 no_interactive_login=True 标志，防止会话退出时误弹交互式 OAuth 登录。
        超时后取消子任务并仅做有界回收（cancel_grace_seconds），防止吞掉取消的坏协程导致无限阻塞；
        若关闭期间收到外部 CancelledError，确保有界清理完成后再重抛 CancelledError。
        """
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds 必须是大于 0 的有限数字")
        if (
            isinstance(cancel_grace_seconds, bool)
            or not isinstance(cancel_grace_seconds, (int, float))
            or not math.isfinite(float(cancel_grace_seconds))
            or cancel_grace_seconds <= 0
        ):
            raise ValueError("cancel_grace_seconds 必须是大于 0 的有限数字")
        if self._closed:
            return False
        self._closed = True

        close_task = asyncio.create_task(terminate_fn(True))
        external_cancel: asyncio.CancelledError | None = None
        timed_out = False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds

        async def _bounded_reap() -> None:
            nonlocal external_cancel
            close_task.cancel()
            grace_deadline = loop.time() + cancel_grace_seconds
            while not close_task.done():
                rem_grace = grace_deadline - loop.time()
                if rem_grace <= 0:
                    break
                try:
                    await asyncio.wait_for(asyncio.shield(close_task), timeout=rem_grace)
                except asyncio.CancelledError as exc:
                    if close_task.done() and close_task.cancelled():
                        break
                    # 记录回收宽限期内到达的外部取消，宽限期结束后仍原样重抛
                    external_cancel = exc
                except asyncio.TimeoutError:
                    break
                except Exception:
                    break
            if not close_task.done():
                self.last_teardown_orphaned = True
                self._orphaned_close_tasks.add(close_task)

                def _on_orphan_done(t: asyncio.Task[Any]) -> None:
                    self._orphaned_close_tasks.discard(t)
                    if not t.cancelled():
                        _ = t.exception()

                close_task.add_done_callback(_on_orphan_done)

        while not close_task.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                timed_out = True
                await _bounded_reap()
                break
            try:
                await asyncio.wait_for(asyncio.shield(close_task), timeout=remaining)
            except asyncio.CancelledError as exc:
                external_cancel = exc
            except asyncio.TimeoutError:
                timed_out = True
                await _bounded_reap()
                break
            except Exception:
                # 关闭阶段服务端已提前关闭（如 202 后断开竞态，python-sdk #4035）不盖掉外部取消
                if external_cancel is not None:
                    raise external_cancel
                raise

        if external_cancel is not None:
            raise external_cancel
        if not timed_out and not close_task.cancelled():
            exc = close_task.exception()
            if exc is not None:
                raise exc
        return not timed_out


# ==================== 2. A2A 协议线：跨组织异步任务状态机守卫 ====================

A2A_INTERRUPTED_STATES: frozenset[str] = frozenset({"INPUT_REQUIRED", "AUTH_REQUIRED"})
A2A_TERMINAL_STATES: frozenset[str] = frozenset({"COMPLETED", "FAILED", "CANCELED", "REJECTED"})
A2A_KNOWN_STATES: frozenset[str] = (
    frozenset({"SUBMITTED", "WORKING"}) | A2A_INTERRUPTED_STATES | A2A_TERMINAL_STATES
)

_A2A_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "SUBMITTED": frozenset({"WORKING", "INPUT_REQUIRED", "AUTH_REQUIRED", "COMPLETED", "FAILED", "CANCELED", "REJECTED"}),
    "WORKING": frozenset({"WORKING", "INPUT_REQUIRED", "AUTH_REQUIRED", "COMPLETED", "FAILED", "CANCELED", "REJECTED"}),
    "INPUT_REQUIRED": frozenset({"WORKING", "CANCELED", "FAILED", "REJECTED"}),
    "AUTH_REQUIRED": frozenset({"WORKING", "CANCELED", "FAILED", "REJECTED"}),
}


def normalize_a2a_task_state_for_telemetry(raw_state: Any) -> str | None:
    """前向兼容未知 A2A 状态枚举：新版对端发来未知码时返回 None，不炸毁观测链路（a2a-python #1704）。"""
    if isinstance(raw_state, str):
        norm = raw_state.strip().upper().removeprefix("TASK_STATE_")
        return norm if norm in A2A_KNOWN_STATES else None
    return None


@dataclass
class A2ATaskRecord:
    task_id: str
    context_id: str
    state: str = "SUBMITTED"
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    active_executor: bool = False


class A2ATaskLifecycleGuard:
    """A2A 跨组织异步任务状态机：护住挂起不断流、挂起取消防挂死与终态拒收迟到产出物。"""

    def __init__(self) -> None:
        self._tasks: dict[str, A2ATaskRecord] = {}
        self._pending_events: dict[str, list[dict[str, Any]]] = {}

    def create_task(self, task_id: str, context_id: str, *, active_executor: bool = True) -> A2ATaskRecord:
        if not task_id or not context_id:
            raise ValueError("task_id 与 context_id 不能为空")
        if task_id in self._tasks:
            raise ValueError(f"A2A 任务已存在: {task_id}")
        rec = A2ATaskRecord(task_id=task_id, context_id=context_id, state="SUBMITTED", active_executor=active_executor)
        self._tasks[task_id] = rec
        self._pending_events[task_id] = []
        return copy.deepcopy(rec)

    @staticmethod
    def should_close_stream(state: str) -> bool:
        """仅终态关闭订阅流；INPUT_REQUIRED / AUTH_REQUIRED 属挂起态不断流（对齐 a2a-go #625）。"""
        return state in A2A_TERMINAL_STATES

    def enqueue_event(self, task_id: str, event: Mapping[str, Any]) -> None:
        if task_id not in self._tasks:
            raise LookupError(f"未知 A2A 任务: {task_id}")
        self._pending_events[task_id].append(copy.deepcopy(dict(event)))

    def drain_and_get_task(self, task_id: str) -> A2ATaskRecord:
        """阻塞式 SendMessage 返回前强制排空在途事件并落库，防止读回过期状态（对齐 a2a-java #1315）。"""
        if task_id not in self._tasks:
            raise LookupError(f"未知 A2A 任务: {task_id}")
        queue = self._pending_events[task_id]
        while queue:
            ev = queue.pop(0)
            kind = ev.get("kind")
            if kind == "status":
                self.transition(task_id, ev["state"], active_executor=ev.get("active_executor"))
            elif kind == "artifact":
                self.append_artifact(task_id, ev["artifact"])
            else:
                raise ValueError(f"未知排队事件类型: {kind!r}")
        return copy.deepcopy(self._tasks[task_id])

    def transition(
        self,
        task_id: str,
        new_state: str,
        *,
        active_executor: bool | None = None,
        allow_same_terminal_replay: bool = False,
    ) -> A2ATaskRecord:
        if task_id not in self._tasks:
            raise LookupError(f"未知 A2A 任务: {task_id}")
        if new_state not in A2A_KNOWN_STATES:
            raise ValueError(f"非法 A2A 目标状态: {new_state!r}")
        rec = self._tasks[task_id]
        if rec.state in A2A_TERMINAL_STATES:
            if allow_same_terminal_replay and rec.state == new_state:
                return copy.deepcopy(rec)
            raise ValueError(f"任务 {task_id} 已处于终态 {rec.state}，拒绝迁移到 {new_state}")
        if new_state not in _A2A_ALLOWED_TRANSITIONS[rec.state]:
            raise ValueError(f"非法状态迁移: {rec.state} -> {new_state}")
        rec.state = new_state
        if active_executor is not None:
            rec.active_executor = active_executor
        elif new_state in A2A_TERMINAL_STATES or new_state in A2A_INTERRUPTED_STATES:
            rec.active_executor = False
        return copy.deepcopy(rec)

    def append_artifact(self, task_id: str, artifact: Mapping[str, Any]) -> A2ATaskRecord:
        """终态任务严禁追加迟到的产出物（Artifact），防取消后仍推送脏产物（对齐 a2a-java #1392）。"""
        if task_id not in self._tasks:
            raise LookupError(f"未知 A2A 任务: {task_id}")
        rec = self._tasks[task_id]
        if rec.state in A2A_TERMINAL_STATES:
            raise ValueError(f"任务 {task_id} 已处于终态 {rec.state}，拒绝写入或推送迟到产出物")
        rec.artifacts.append(copy.deepcopy(dict(artifact)))
        return copy.deepcopy(rec)

    def cancel_task(
        self,
        task_id: str,
        *,
        executor_cancel_fn: Callable[[str], bool] | None = None,
    ) -> A2ATaskRecord:
        """取消任务：先按序归约已入队事件防覆盖先到的 COMPLETED；挂起态无执行器时主动落 CANCELED 不挂死（a2a-js #887）。"""
        if task_id not in self._tasks:
            raise LookupError(f"未知 A2A 任务: {task_id}")
        # 先排空早于取消请求到达的在途状态/产物事件，避免把已完成的远端任务误改写为 CANCELED
        self.drain_and_get_task(task_id)
        rec = self._tasks[task_id]
        if rec.state == "CANCELED":
            return copy.deepcopy(rec)
        if rec.state in A2A_TERMINAL_STATES:
            raise ValueError(f"任务 {task_id} 已终结于 {rec.state}，无法取消")

        published_by_executor = False
        if executor_cancel_fn is not None:
            published_by_executor = bool(executor_cancel_fn(task_id))
            # 回调可能通过 enqueue_event() 发布了 CANCELED/COMPLETED，须先排空再判断终态
            self.drain_and_get_task(task_id)

        rec = self._tasks[task_id]
        # 无论执行器是否已退出（特别是 INPUT_REQUIRED / AUTH_REQUIRED 挂起态），若未自行落终态则由网关主动收口
        if rec.state not in A2A_TERMINAL_STATES and (not published_by_executor or not rec.active_executor):
            rec.state = "CANCELED"
            rec.active_executor = False
            self._pending_events[task_id].clear()
        return copy.deepcopy(rec)


# ==================== 3. AG-UI 协议线：事件工厂、成对闭合与不可变状态归约 ====================

AGUI_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "RUN_STARTED",
        "RUN_FINISHED",
        "RUN_ERROR",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
        "STATE_SNAPSHOT",
        "STATE_DELTA",
    }
)


def _require_agui_non_empty_str(event: Mapping[str, Any], field_name: str, etype: str) -> str:
    val = event.get(field_name)
    if not isinstance(val, str) or not val:
        raise ValueError(f"{etype} 缺少必填非空字符串字段 {field_name}")
    return val


def _require_agui_str(event: Mapping[str, Any], field_name: str, etype: str) -> str:
    val = event.get(field_name)
    if not isinstance(val, str):
        raise ValueError(f"{etype} 缺少必填字符串字段 {field_name}")
    return val


def parse_agui_event(payload: Mapping[str, Any], *, sse_event_name: str | None = None) -> dict[str, Any]:
    """统一 AG-UI 1.0 单一事件工厂：SSE 负载内 type 优先，按事件类型强校验必填字段与类型（对齐 ag-ui #3542）。"""
    if not isinstance(payload, Mapping):
        raise ValueError("AG-UI 事件负载必须为 JSON object")
    raw_type = payload.get("type") or sse_event_name
    if not isinstance(raw_type, str) or raw_type not in AGUI_EVENT_TYPES:
        raise ValueError(f"未知 AG-UI 事件类型: {raw_type!r}")
    event = copy.deepcopy(dict(payload))
    event["type"] = raw_type

    if raw_type == "RUN_STARTED":
        _require_agui_non_empty_str(event, "threadId", raw_type)
        _require_agui_non_empty_str(event, "runId", raw_type)
    elif raw_type == "RUN_FINISHED":
        _require_agui_non_empty_str(event, "threadId", raw_type)
        _require_agui_non_empty_str(event, "runId", raw_type)
        outcome = event.get("outcome")
        if outcome is not None and (not isinstance(outcome, Mapping) or not isinstance(outcome.get("type"), str)):
            raise ValueError("RUN_FINISHED.outcome 必须为包含 type 字符串字段的对象")
    elif raw_type == "RUN_ERROR":
        if "message" in event and not isinstance(event["message"], str):
            raise ValueError("RUN_ERROR.message 必须为字符串")
    elif raw_type == "TEXT_MESSAGE_START":
        _require_agui_non_empty_str(event, "messageId", raw_type)
    elif raw_type == "TEXT_MESSAGE_CONTENT":
        _require_agui_non_empty_str(event, "messageId", raw_type)
        _require_agui_str(event, "delta", raw_type)
    elif raw_type == "TEXT_MESSAGE_END":
        _require_agui_non_empty_str(event, "messageId", raw_type)
    elif raw_type == "TOOL_CALL_START":
        _require_agui_non_empty_str(event, "toolCallId", raw_type)
        _require_agui_non_empty_str(event, "toolCallName", raw_type)
    elif raw_type == "TOOL_CALL_ARGS":
        _require_agui_non_empty_str(event, "toolCallId", raw_type)
        _require_agui_str(event, "delta", raw_type)
    elif raw_type == "TOOL_CALL_END":
        _require_agui_non_empty_str(event, "toolCallId", raw_type)
    elif raw_type == "TOOL_CALL_RESULT":
        _require_agui_non_empty_str(event, "messageId", raw_type)
        _require_agui_non_empty_str(event, "toolCallId", raw_type)
        _require_agui_str(event, "content", raw_type)
    return event


class AGUIEventStreamGuard:
    """AG-UI 1.0 前端交互事件流时序校验、取消收口与不可变消息归约器。

    遵循 AG-UI 1.0 事件字段约定：RUN_STARTED 与 RUN_FINISHED 必填 threadId + runId，
    TOOL_CALL_RESULT 必填 messageId + toolCallId，取消终态使用结构化 outcome={"type": "cancelled"}（对齐 ag-ui #3670）。
    """

    def __init__(self) -> None:
        self.thread_id: str | None = None
        self.run_id: str | None = None
        self.finished: bool = False
        self.outcome: dict[str, Any] | None = None
        self.messages: list[dict[str, Any]] = []
        self._msg_by_id: dict[str, dict[str, Any]] = {}
        self._open_text_ids: list[str] = []
        self._open_tool_ids: list[str] = []
        self._tool_calls: dict[str, dict[str, Any]] = {}
        self.emitted_events: list[dict[str, Any]] = []

    def apply_event(self, raw_payload: Mapping[str, Any], *, sse_event_name: str | None = None) -> dict[str, Any]:
        """校验并归约单条 AG-UI 1.0 事件；RUN_STARTED 深拷贝隔离防污染调用方原始消息（ag-ui #3500）。"""
        ev = parse_agui_event(raw_payload, sse_event_name=sse_event_name)
        etype = ev["type"]

        if etype == "RUN_STARTED":
            if self.run_id is not None and not self.finished:
                raise ValueError("当前已有运行中的 AG-UI run，禁止嵌套启动")
            thread_id = ev["threadId"]
            run_id = ev["runId"]
            # 切换新线程时清空跨线程消息历史；同一线程的新 run 保留消息去重索引并重置单次 run 工具/跨度状态
            if self.thread_id is not None and self.thread_id != thread_id:
                self.messages.clear()
                self._msg_by_id.clear()
            self._open_text_ids.clear()
            self._open_tool_ids.clear()
            self._tool_calls.clear()
            self.thread_id = thread_id
            self.run_id = run_id
            self.finished = False
            self.outcome = None
            input_obj = ev.get("input")
            if isinstance(input_obj, Mapping) and isinstance(input_obj.get("messages"), list):
                for raw_msg in input_obj["messages"]:
                    if not isinstance(raw_msg, Mapping) or not isinstance(raw_msg.get("id"), str):
                        continue
                    mid = raw_msg["id"]
                    if mid in self._msg_by_id:
                        continue
                    # 深拷贝隔离：后续 TEXT_MESSAGE_CONTENT 等增量绝不能反向修改调用方原始消息对象
                    cloned = copy.deepcopy(dict(raw_msg))
                    self.messages.append(cloned)
                    self._msg_by_id[mid] = cloned
            self.emitted_events.append(ev)
            return ev

        if self.run_id is None or self.finished:
            raise ValueError(f"AG-UI 事件 {etype} 必须发生在已启动且未结束的 run 周期内")

        if etype == "TEXT_MESSAGE_START":
            mid = ev.get("messageId")
            if not isinstance(mid, str) or not mid:
                raise ValueError("TEXT_MESSAGE_START 缺少 messageId")
            if mid in self._open_text_ids:
                raise ValueError(f"重复打开文本消息跨度: {mid}")
            self._open_text_ids.append(mid)
            if mid not in self._msg_by_id:
                msg = {"id": mid, "role": ev.get("role", "assistant"), "content": ""}
                self.messages.append(msg)
                self._msg_by_id[mid] = msg
        elif etype == "TEXT_MESSAGE_CONTENT":
            mid = ev.get("messageId")
            if not isinstance(mid, str) or mid not in self._open_text_ids:
                raise ValueError(f"TEXT_MESSAGE_CONTENT 引用未打开的消息跨度: {mid}")
            self._msg_by_id[mid]["content"] = str(self._msg_by_id[mid].get("content", "")) + str(ev.get("delta", ""))
        elif etype == "TEXT_MESSAGE_END":
            mid = ev.get("messageId")
            if not isinstance(mid, str) or mid not in self._open_text_ids:
                raise ValueError(f"TEXT_MESSAGE_END 关闭了未打开的跨度: {mid}")
            self._open_text_ids.remove(mid)
        elif etype == "TOOL_CALL_START":
            tcid = ev.get("toolCallId")
            if not isinstance(tcid, str) or not tcid:
                raise ValueError("TOOL_CALL_START 缺少 toolCallId")
            if tcid in self._tool_calls:
                raise ValueError(f"重复声明工具调用: {tcid}")
            self._open_tool_ids.append(tcid)
            self._tool_calls[tcid] = {
                "toolCallId": tcid,
                "toolCallName": ev.get("toolCallName", ""),
                "args": "",
                "closed": False,
                "result": None,
            }
        elif etype == "TOOL_CALL_ARGS":
            tcid = ev.get("toolCallId")
            if not isinstance(tcid, str) or tcid not in self._open_tool_ids:
                raise ValueError(f"TOOL_CALL_ARGS 引用未打开的工具跨度: {tcid}")
            self._tool_calls[tcid]["args"] += str(ev.get("delta", ""))
        elif etype == "TOOL_CALL_END":
            tcid = ev.get("toolCallId")
            if not isinstance(tcid, str) or tcid not in self._open_tool_ids:
                raise ValueError(f"TOOL_CALL_END 关闭了未打开的工具跨度: {tcid}")
            self._open_tool_ids.remove(tcid)
            self._tool_calls[tcid]["closed"] = True
        elif etype == "TOOL_CALL_RESULT":
            tcid = ev.get("toolCallId")
            mid = ev.get("messageId")
            if not isinstance(mid, str) or not mid:
                raise ValueError("TOOL_CALL_RESULT 缺少必填 messageId")
            if not isinstance(tcid, str) or tcid not in self._tool_calls:
                raise ValueError(f"TOOL_CALL_RESULT 缺少对应 TOOL_CALL_START: {tcid}")
            if tcid in self._open_tool_ids:
                raise ValueError(f"TOOL_CALL_RESULT 必须在 TOOL_CALL_END 之后发送: {tcid}")
            self._tool_calls[tcid]["result"] = ev.get("content")
            self._tool_calls[tcid]["messageId"] = mid
        elif etype == "RUN_FINISHED":
            if ev.get("threadId") != self.thread_id or ev.get("runId") != self.run_id:
                raise ValueError("RUN_FINISHED 必须携带与当前 run 匹配的 threadId 与 runId")
            if self._open_text_ids or self._open_tool_ids:
                raise ValueError("仍有未闭合的文本或工具跨度，禁止直接发送 RUN_FINISHED")
            raw_outcome = ev.get("outcome")
            if raw_outcome is None:
                parsed_outcome: dict[str, Any] = {"type": "success"}
            elif isinstance(raw_outcome, Mapping) and isinstance(raw_outcome.get("type"), str):
                parsed_outcome = copy.deepcopy(dict(raw_outcome))
            else:
                raise ValueError("AG-UI 1.0 RUN_FINISHED.outcome 必须为包含 type 字段的对象")
            self.finished = True
            self.outcome = parsed_outcome
        elif etype == "RUN_ERROR":
            self._open_text_ids.clear()
            self._open_tool_ids.clear()
            self.finished = True
            self.outcome = {"type": "error"}

        self.emitted_events.append(ev)
        return ev

    def emit_failed_tool_result(
        self,
        tool_call_id: str,
        error_message: str,
        *,
        message_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """工具执行失败时自动闭合未结束跨度并立即流式推含 messageId 的 TOOL_CALL_RESULT（对齐 ag-ui #3202）。"""
        if tool_call_id not in self._tool_calls:
            raise LookupError(f"未知工具调用: {tool_call_id}")
        emitted: list[dict[str, Any]] = []
        if tool_call_id in self._open_tool_ids:
            emitted.append(self.apply_event({"type": "TOOL_CALL_END", "toolCallId": tool_call_id}))
        resolved_msg_id = message_id or f"tool-result-{tool_call_id}"
        emitted.append(
            self.apply_event(
                {
                    "type": "TOOL_CALL_RESULT",
                    "messageId": resolved_msg_id,
                    "toolCallId": tool_call_id,
                    "role": "tool",
                    "content": f"[tool_error] {error_message}",
                }
            )
        )
        return emitted

    def cancel_run(self) -> list[dict[str, Any]]:
        """取消运行时先闭合所有打开的文本与工具跨度，再发 AG-UI 1.0 取消终态（对齐 ag-ui #3670）。"""
        if self.run_id is None or self.thread_id is None or self.finished:
            return []
        emitted: list[dict[str, Any]] = []
        for mid in list(self._open_text_ids):
            emitted.append(self.apply_event({"type": "TEXT_MESSAGE_END", "messageId": mid}))
        for tcid in list(self._open_tool_ids):
            emitted.append(self.apply_event({"type": "TOOL_CALL_END", "toolCallId": tcid}))
        emitted.append(
            self.apply_event(
                {
                    "type": "RUN_FINISHED",
                    "threadId": self.thread_id,
                    "runId": self.run_id,
                    "outcome": {"type": "cancelled"},
                }
            )
        )
        return emitted


async def _async_self_test() -> None:
    # 1. MCP 受众/空 scope 校验、代次缓存防脏回写与安全重试
    validate_oauth_token_url("http://tenant.localhost:9001/token")
    scopes = validate_bearer_token_context(
        token_aud=["https://mcp.example.com/v1/"],
        expected_resource="https://mcp.example.com/v1",
        scope_claim="mcp:read mcp:tools",
        required_scopes=("mcp:read",),
    )
    assert "mcp:read" in scopes

    mcp = MCPSessionLifecycleGuard()
    first_page_started = asyncio.Event()
    release_first_page = asyncio.Event()
    calls = 0

    async def fetch_tools(cursor: str | None) -> tuple[Sequence[Mapping[str, Any]], str | None]:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_page_started.set()
            await release_first_page.wait()
            return [{"name": "old_tool"}], None
        return [{"name": "new_tool"}], None

    t = asyncio.create_task(mcp.list_with_generation_guard("tools", fetch_tools))
    await first_page_started.wait()
    mcp.on_list_changed("tools")  # 在途期间工具列表变更
    release_first_page.set()
    old_res = await t
    assert old_res == [{"name": "old_tool"}]
    fresh_res = await mcp.list_with_generation_guard("tools", fetch_tools)
    assert fresh_res == [{"name": "new_tool"}]  # 旧响应未污染缓存

    err_404 = classify_mcp_http_error(404, sent_session_id="sid-1")
    assert not can_retry_mcp_tool_call(
        error=err_404, request_already_sent=True, read_only_hint=False, idempotent_hint=False, allow_session_renewal=True
    )
    assert can_retry_mcp_tool_call(
        error=err_404, request_already_sent=True, read_only_hint=True, idempotent_hint=False, allow_session_renewal=True
    )

    # 2. A2A 挂起取消防挂死 + 终态拒收迟到产出物 + 未知状态前向兼容
    a2a = A2ATaskLifecycleGuard()
    a2a.create_task("task-1", "ctx-1")
    a2a.transition("task-1", "INPUT_REQUIRED")
    assert not a2a.should_close_stream("INPUT_REQUIRED")
    canceled = a2a.cancel_task("task-1")
    assert canceled.state == "CANCELED"
    try:
        a2a.append_artifact("task-1", {"name": "late.pdf"})
        raise AssertionError("终态应拒收迟到 Artifact")
    except ValueError:
        pass
    assert normalize_a2a_task_state_for_telemetry(999) is None

    # 3. AG-UI 1.0 深拷贝隔离 + 失败工具成对推结果（含 messageId）+ 取消闭合跨度（outcome.type=cancelled）
    agui = AGUIEventStreamGuard()
    caller_msg = {"id": "m-1", "role": "assistant", "content": "hi"}
    agui.apply_event({"type": "RUN_STARTED", "threadId": "th-1", "runId": "r-1", "input": {"messages": [caller_msg]}})
    agui.apply_event({"type": "TEXT_MESSAGE_START", "messageId": "m-1"})
    agui.apply_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": "m-1", "delta": " world"})
    assert caller_msg["content"] == "hi"  # 调用方原对象零污染
    agui.apply_event({"type": "TOOL_CALL_START", "toolCallId": "tc-1", "toolCallName": "query_sql"})
    emitted_fail = agui.emit_failed_tool_result("tc-1", "timeout")
    assert [e["type"] for e in emitted_fail] == ["TOOL_CALL_END", "TOOL_CALL_RESULT"]
    assert emitted_fail[1]["messageId"] == "tool-result-tc-1"
    emitted_cancel = agui.cancel_run()
    assert [e["type"] for e in emitted_cancel] == ["TEXT_MESSAGE_END", "RUN_FINISHED"]
    assert emitted_cancel[-1]["threadId"] == "th-1" and agui.outcome == {"type": "cancelled"}


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(_async_self_test())
    print("mcp_a2a_agui_protocol_guard 自检通过（MCP 鉴权/代次缓存/重试 + A2A 状态机 + AG-UI 归约正常）。")
