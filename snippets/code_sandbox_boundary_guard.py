"""代码执行沙箱最小权限边界守卫（零第三方依赖）。

覆盖六类真实 Agent 代码执行沙箱安全事故：
1. 宿主机直接 `exec()`/`eval()` 或裸跑 `subprocess`、容器保留特权能力（`allowPrivilegeEscalation=true` /
   未 `drop ALL` / 自动挂载 ServiceAccount Token）或未设 `PR_SET_DUMPABLE=0` 导致 `/proc/<pid>/*` 泄密
   （对齐 bytedance/deer-flow PR #9358 与 langgenius/dify PR #48709/#44880）；
2. 会话或任务复用同一沙箱容器造成残留文件跨单泄露，或回环端口暴露给外部流量
   （对齐 langgenius/dify PR #46489 与 e2b-dev/E2B PR #2189）；
3. 出站 SSRF 漏拦云元数据 IPv4/IPv6 地址（`169.254.169.254`、`100.100.100.200`、`fd00:ec2::254`、
   `fd20:ce::254`、`fe80::a9fe:a9fe`）、IPv4 映射/区域标识 IPv6 变形、30x 重定向跳点及 DNS Rebinding
   （对齐 langgenius/dify PR #39867/#44841、pydantic/pydantic-ai PR #18536/#18544/#17600、
   OneUptime PR #16636、multica-ai/multica PR #13322）；
4. 把宿主机环境变量或 `LLM_API_KEY`/数据库密码直接注入沙箱，被一行 `print(os.environ)` 窃取；改为
   仅注入绑定域名的随机占位符，由外部出站代理在转发白名单域名时才替换注入（对齐 e2b-dev/E2B PR #2237）；
5. 未限制 CPU/内存/磁盘/PID 进程数/执行超时/标准输出字节上限，被死循环、fork 炸弹或海量输出拖垮宿主
   （对齐 openai/openai-agents-python PR #6983）；
6. 产物回传跟随符号链接（symlink）越界读宿主机、误把远程 URL 子串注册成本地产物句柄、或静默吞掉损坏
   ZIP 的 CRC-32 与压缩炸弹（对齐 bytedance/deer-flow PR #9723/#9059 与 openai/openai-agents-python PR #6914）。

直接运行内置自检：
    python snippets/code_sandbox_boundary_guard.py
"""

from __future__ import annotations

import ast
import ipaddress
import json
import os
import posixpath
import re
import secrets
import sys
import tempfile
import urllib.parse
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

# ============================================================================
# 一、沙箱运行时最小权限规格校验（隔离层级、挂载、内核加固与资源配额）
# ============================================================================


class SandboxPolicyError(ValueError):
    """沙箱隔离规格、网络出站、密钥边界或产物回传违规错误。"""


ISOLATION_TIERS = ("host_unsafe", "os_sandbox", "container_hardened", "microvm")

# 允许挂载到沙箱的宿主机工作根白名单（拒绝根目录、/var、/etc 等敏感祖先与子路径）
DEFAULT_ALLOWED_HOST_MOUNT_ROOTS = ("/srv/sandbox", "/var/lib/sandbox", "/tmp/sandbox")
_FORBIDDEN_HOST_MOUNT_PATHS = frozenset(
    {
        "/",
        "/etc",
        "/proc",
        "/sys",
        "/dev",
        "/boot",
        "/root",
        "/home",
        "/var",
        "/var/run",
        "/run",
        "/var/lib/docker",
        "/var/run/docker.sock",
        "/run/containerd/containerd.sock",
    }
)
_FORBIDDEN_MOUNT_SEGMENTS = frozenset({".ssh", ".aws", ".kube", ".gnupg", ".docker", ".env"})


@dataclass(frozen=True)
class SandboxMountSpec:
    """单个目录挂载声明。"""

    host_path: str
    container_path: str
    read_only: bool = True


@dataclass(frozen=True)
class SandboxResourceQuota:
    """防死循环、内存爆仓、磁盘打满与 fork 炸弹的硬配额。"""

    cpu_cores: float = 1.0
    memory_mb: int = 512
    disk_mb: int = 256
    pids_limit: int = 64
    timeout_seconds: float = 30.0
    max_stdout_bytes: int = 256 * 1024


@dataclass(frozen=True)
class SandboxRuntimeSpec:
    """面向不可信 LLM 生成代码的沙箱启动规格。"""

    isolation_tier: str  # microvm | container_hardened | os_sandbox | host_unsafe
    multi_tenant: bool = True
    ephemeral_per_task: bool = True
    run_as_non_root: bool = True
    uid: int = 65534
    allow_privilege_escalation: bool = False
    drop_all_capabilities: bool = True
    seccomp_enabled: bool = True
    read_only_rootfs: bool = True
    disable_dumpable: bool = True  # PR_SET_DUMPABLE=0（langgenius/dify #48709）
    automount_service_account_token: bool = False  # bytedance/deer-flow #9358
    expose_localhost_ports: bool = False  # e2b-dev/E2B #2189
    network_mode: str = "none"  # none | allowlist
    mounts: tuple[SandboxMountSpec, ...] = ()
    allowed_host_mount_roots: tuple[str, ...] = DEFAULT_ALLOWED_HOST_MOUNT_ROOTS
    quota: SandboxResourceQuota = field(default_factory=SandboxResourceQuota)


def _normalize_posix_mount_path(raw_path: str, label: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise SandboxPolicyError(f"{label} 不能为空")
    if "\x00" in raw_path or "\\" in raw_path:
        raise SandboxPolicyError(f"{label} 含非法空字节或反斜杠：{raw_path!r}")
    if re.match(r"^[A-Za-z]:", raw_path):
        raise SandboxPolicyError(f"{label} 禁止使用宿主机盘符路径")
    if not raw_path.startswith("/"):
        raise SandboxPolicyError(f"{label} 必须为规范绝对挂载路径：{raw_path!r}")
    if ".." in raw_path.split("/"):
        raise SandboxPolicyError(f"{label} 禁止包含 '..' 路径穿越段：{raw_path!r}")
    # 先折叠所有连续斜杠，消除 POSIX 对前导 `//` 的特例保留（如 `//etc`、`//`）
    collapsed = re.sub(r"/+", "/", raw_path)
    return posixpath.normpath(collapsed)


def _is_same_or_descendant(path: str, ancestor: str) -> bool:
    if ancestor == "/":
        return True
    return path == ancestor or path.startswith(ancestor + "/")


def _validate_host_mount_roots(roots: Sequence[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw in roots:
        norm = _normalize_posix_mount_path(raw, "allowed_host_mount_roots")
        if norm in _FORBIDDEN_HOST_MOUNT_PATHS:
            raise SandboxPolicyError(f"宿主机挂载根白名单不得指向敏感目录：{norm!r}")
        for forbidden in _FORBIDDEN_HOST_MOUNT_PATHS:
            if forbidden != "/" and forbidden != "/var" and (
                _is_same_or_descendant(norm, forbidden) or _is_same_or_descendant(forbidden, norm)
            ):
                raise SandboxPolicyError(f"宿主机挂载根白名单与敏感路径重叠：{norm!r}")
        normalized.append(norm)
    return tuple(normalized)


def validate_sandbox_runtime_spec(spec: SandboxRuntimeSpec) -> None:
    """按最小权限底线校验沙箱启动配置，拒绝任何宿主机裸跑或宽松容器默认项。"""
    if spec.isolation_tier not in ISOLATION_TIERS:
        raise SandboxPolicyError(f"未知隔离层级：{spec.isolation_tier!r}")
    if spec.isolation_tier == "host_unsafe":
        raise SandboxPolicyError("严禁在宿主机进程直接 exec()/eval() 或裸跑 subprocess 执行模型代码")
    if spec.multi_tenant and spec.isolation_tier == "os_sandbox":
        raise SandboxPolicyError("多租户不受信任代码不得仅靠 OS 沙箱隔离，须升级至加固容器（gVisor/Kata）或微虚拟机")

    if not spec.ephemeral_per_task:
        raise SandboxPolicyError("禁止跨任务复用沙箱实例（须每任务新建并用完销毁，防残留文件跨单泄露）")
    if not spec.run_as_non_root or spec.uid <= 0:
        raise SandboxPolicyError("沙箱必须以非 root 用户（uid > 0）运行")
    if spec.allow_privilege_escalation:
        raise SandboxPolicyError("必须设置 allow_privilege_escalation=False")
    if not spec.drop_all_capabilities:
        raise SandboxPolicyError("必须丢弃全部 Linux Capabilities（drop ALL）")
    if not spec.seccomp_enabled:
        raise SandboxPolicyError("必须启用 seccomp 系统调用白名单")
    if not spec.read_only_rootfs:
        raise SandboxPolicyError("必须启用只读根文件系统（read_only_rootfs=True），仅暴露独立可写工作区")
    if not spec.disable_dumpable:
        raise SandboxPolicyError("必须启用 PR_SET_DUMPABLE=0 防止同 UID 进程经 /proc 读取内存与环境变量")
    if spec.automount_service_account_token:
        raise SandboxPolicyError("必须禁用默认 ServiceAccount Token 自动挂载（防访问集群 API）")
    if spec.expose_localhost_ports:
        raise SandboxPolicyError("必须关闭回环端口对外暴露（expose_localhost_ports=False）")
    if spec.network_mode not in ("none", "allowlist"):
        raise SandboxPolicyError("网络策略仅允许 'none'（默认断网）或 'allowlist'（出站白名单）")

    # 校验挂载目录边界：采用宿主机允许根白名单 + 敏感祖先/子孙双向拦截
    allowed_roots = _validate_host_mount_roots(spec.allowed_host_mount_roots)
    for mount in spec.mounts:
        host_p = _normalize_posix_mount_path(mount.host_path, "host_path")
        cont_p = _normalize_posix_mount_path(mount.container_path, "container_path")
        if host_p in _FORBIDDEN_HOST_MOUNT_PATHS:
            raise SandboxPolicyError(f"禁止将宿主机敏感路径挂载进沙箱：{host_p!r}")
        for forbidden in _FORBIDDEN_HOST_MOUNT_PATHS:
            if forbidden != "/" and forbidden != "/var" and (
                _is_same_or_descendant(host_p, forbidden) or _is_same_or_descendant(forbidden, host_p)
            ):
                raise SandboxPolicyError(f"禁止挂载宿主机敏感路径或其祖先目录：{host_p!r}")
        if not any(host_p.startswith(root + "/") for root in allowed_roots):
            raise SandboxPolicyError(f"宿主机挂载路径必须为白名单沙箱根下的独立子目录（禁止直接挂载根目录本身）：{host_p!r}")
        segments = set(host_p.split("/"))
        if segments & _FORBIDDEN_MOUNT_SEGMENTS:
            raise SandboxPolicyError(f"挂载路径命中敏感凭据目录：{host_p!r}")
        if not mount.read_only and not (cont_p == "/workspace" or cont_p.startswith("/workspace/") or cont_p == "/tmp"):
            raise SandboxPolicyError(f"可写挂载仅允许映射到独立工作区或 /tmp：{cont_p!r}")

    # 校验资源硬配额
    q = spec.quota
    if not (0.1 <= q.cpu_cores <= 4.0):
        raise SandboxPolicyError(f"cpu_cores 须落在 [0.1, 4.0]，收到 {q.cpu_cores}")
    if not (64 <= q.memory_mb <= 4096):
        raise SandboxPolicyError(f"memory_mb 须落在 [64, 4096]，收到 {q.memory_mb}")
    if not (16 <= q.disk_mb <= 2048):
        raise SandboxPolicyError(f"disk_mb 须落在 [16, 2048]，收到 {q.disk_mb}")
    if not (8 <= q.pids_limit <= 256):
        raise SandboxPolicyError(f"pids_limit 须落在 [8, 256] 防 fork 炸弹，收到 {q.pids_limit}")
    if not (1.0 <= q.timeout_seconds <= 300.0):
        raise SandboxPolicyError(f"timeout_seconds 须落在 [1, 300]，收到 {q.timeout_seconds}")
    if not (1024 <= q.max_stdout_bytes <= 4 * 1024 * 1024):
        raise SandboxPolicyError(f"max_stdout_bytes 超出安全范围：{q.max_stdout_bytes}")


# ============================================================================
# 二、Python AST 静态预检（仅作进沙箱前辅助减噪，绝不能替代容器/微虚拟机隔离）
# ============================================================================

_FORBIDDEN_IMPORTS = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "socket",
        "ctypes",
        "importlib",
        "shutil",
        "urllib",
        "http",
        "requests",
        "httpx",
        "multiprocessing",
        "threading",
        "signal",
        "pty",
        "fcntl",
        "resource",
        "pickle",
        "marshal",
        "builtins",
        "inspect",
        "gc",
        "code",
        "runpy",
        "webbrowser",
        "pathlib",
        "io",
        "operator",
        "codecs",
        "tempfile",
        "glob",
        "linecache",
        "sqlite3",
        "asyncio",
        "concurrent",
        "ssl",
    }
)
_FORBIDDEN_CALL_NAMES = frozenset(
    {"eval", "exec", "compile", "__import__", "breakpoint", "input", "globals", "locals", "vars", "dir"}
)
_FORBIDDEN_DUNDER_ATTRS = frozenset(
    {
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__mro__",
        "__bases__",
        "__base__",
        "__code__",
        "__closure__",
        "__class__",
        "__dict__",
        "__loader__",
        "__spec__",
        "__import__",
        "__self__",
    }
)


def preflight_scan_python_code(
    source: str,
    *,
    max_chars: int = 32_768,
    allow_file_open: bool = False,
) -> None:
    """对数据分析类 Python 代码执行进沙箱前 AST 预检（fail-closed，但绝不替代真实沙箱）。"""
    if not isinstance(source, str) or not source.strip():
        raise SandboxPolicyError("待执行代码不能为空")
    if len(source) > max_chars:
        raise SandboxPolicyError(f"代码长度超限（{len(source)} > {max_chars}）")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise SandboxPolicyError(f"Python 语法错误：{exc.msg}") from exc

    forbidden_calls = _FORBIDDEN_CALL_NAMES if allow_file_open else (_FORBIDDEN_CALL_NAMES | {"open"})
    forbidden_name_calls = forbidden_calls | {"getattr", "setattr", "delattr"}
    # 属性调用排除 compile，避免误杀合法数据分析里的 re.compile()（顶层内置 compile() 仍在 forbidden_name_calls 拦截）
    forbidden_attr_calls = (forbidden_calls - {"compile"}) | {"getattr", "setattr", "delattr"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".", 1)[0]
                if root_mod in _FORBIDDEN_IMPORTS:
                    raise SandboxPolicyError(f"禁止导入高危模块：{root_mod!r}")
        elif isinstance(node, ast.ImportFrom):
            root_mod = (node.module or "").split(".", 1)[0]
            if root_mod in _FORBIDDEN_IMPORTS:
                raise SandboxPolicyError(f"禁止从高危模块导入：{root_mod!r}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in forbidden_name_calls:
                raise SandboxPolicyError(f"禁止调用高危内置原语：{node.func.id}()")
            if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_attr_calls:
                raise SandboxPolicyError(f"禁止通过属性方式调用高危原语：.{node.func.attr}()")
        elif isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN_DUNDER_ATTRS:
            raise SandboxPolicyError(f"禁止访问对象内省属性：{node.attr}")
        elif isinstance(node, ast.Name) and node.id in _FORBIDDEN_DUNDER_ATTRS:
            raise SandboxPolicyError(f"禁止直接引用内省符号：{node.id}")


# ============================================================================
# 三、出站 SSRF、云元数据（IPv4/IPv6）与 DNS Rebinding（IP 钉死）守卫
# ============================================================================

# 显式列举主流云厂商 IPv4 / IPv6 实例元数据地址（对齐 pydantic/pydantic-ai #18536）
_CLOUD_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),  # AWS / GCP / Azure / OpenStack / 腾讯云
        ipaddress.ip_address("169.254.170.2"),  # AWS ECS Task Metadata
        ipaddress.ip_address("169.254.169.253"),  # AWS DNS
        ipaddress.ip_address("100.100.100.200"),  # 阿里云 ECS 元数据服务
        ipaddress.ip_address("fd00:ec2::254"),  # AWS IMDSv2 IPv6
        ipaddress.ip_address("fd00:ec2::23"),  # AWS EKS Pod Identity Agent IPv6
        ipaddress.ip_address("fd20:ce::254"),  # GCP IPv6
        ipaddress.ip_address("fd00:42::42"),  # Scaleway IPv6
        ipaddress.ip_address("fd00:c1::a9fe:a9fe"),  # Oracle Cloud IPv6
        ipaddress.ip_address("fd00:a9fe:a9fe::1"),  # Akamai/Linode IPv6
        ipaddress.ip_address("fe80::a9fe:a9fe"),  # OpenStack Nova IPv6
    }
)

_BLOCKED_CIDRS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT（覆盖阿里云 100.100.100.200）
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
)


def _extract_embedded_ipv4s(ip: ipaddress.IPv6Address) -> tuple[ipaddress.IPv4Address, ...]:
    """拆解 IPv4 映射、6to4、Teredo 与 NAT64 等 IPv6 过渡地址中内嵌的 IPv4（对齐 pydantic-ai #18544）。"""
    out: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        out.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        out.append(ip.sixtofour)
    if ip.teredo is not None:
        out.extend(ip.teredo)
    packed = ip.packed
    if packed[:12] == b"\x00\x64\xff\x9b" + b"\x00" * 8:
        out.append(ipaddress.IPv4Address(packed[12:]))
    return tuple(out)


def is_forbidden_egress_ip(raw_ip: str) -> bool:
    """判断单个 IP（含带 %zone 的 IPv6 与过渡嵌入地址）是否命中非公网或云元数据黑名单。"""
    cleaned = raw_ip.strip()
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return True  # 无法解析一律 fail-closed

    if addr in _CLOUD_METADATA_IPS:
        return True
    if not addr.is_global or addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast:
        return True
    for net in _BLOCKED_CIDRS:
        if addr.version == net.version and addr in net:
            return True
    if isinstance(addr, ipaddress.IPv6Address):
        for emb in _extract_embedded_ipv4s(addr):
            if is_forbidden_egress_ip(str(emb)):
                return True
    return False


@dataclass(frozen=True)
class PinnedEgressTarget:
    """通过 SSRF 与域名白名单校验后的固定目标（把已验证 IP 钉死到连接，防 DNS Rebinding）。"""

    url: str
    scheme: str
    original_host: str
    pinned_ip: str
    port: int
    sni_hostname: str | None


class SandboxEgressGuard:
    """沙箱网络出站守卫：默认断网 + 域名白名单 + 全量解析 IP 检查 + IP 钉死 + 逐跳重定向复检。"""

    def __init__(
        self,
        *,
        network_mode: str = "none",
        allowed_domains: Sequence[str] = (),
        allow_http: bool = False,
        allowed_ports: frozenset[int] = frozenset({443}),
        max_redirects: int = 3,
        resolver: Callable[[str], Sequence[str]] | None = None,
    ) -> None:
        if network_mode not in ("none", "allowlist"):
            raise SandboxPolicyError(f"不支持的网络模式：{network_mode!r}")
        if max_redirects < 0:
            raise SandboxPolicyError("max_redirects 不能为负数")
        for p in allowed_ports:
            if not isinstance(p, int) or isinstance(p, bool) or not (1 <= p <= 65535):
                raise SandboxPolicyError(f"非法端口号：{p!r}")
        self._network_mode = network_mode
        self._allow_http = allow_http
        self._allowed_ports = allowed_ports
        self._max_redirects = max_redirects
        self._resolver = resolver
        normalized_domains: list[str] = []
        for dom in allowed_domains:
            d = dom.strip().lower().rstrip(".")
            if not d or d == "*" or d == "*.*" or "/" in d:
                raise SandboxPolicyError(f"非法域名白名单项（禁裸通配符）：{dom!r}")
            if d.startswith("*.") and "." not in d[2:]:
                raise SandboxPolicyError(f"通配符域名至少须指定二级域名（禁止 {dom!r} 这类顶级后缀通配）")
            normalized_domains.append(d)
        self._allowed_domains = tuple(normalized_domains)

    def _matches_domain_allowlist(self, host: str) -> bool:
        for rule in self._allowed_domains:
            if rule.startswith("*."):
                suffix = rule[1:]  # '.example.com'
                if host.endswith(suffix) and len(host) > len(suffix):
                    return True
            elif host == rule:
                return True
        return False

    def validate_url(self, raw_url: str) -> PinnedEgressTarget:
        """校验单跳出站 URL 并返回钉死 IP 的目标结构。"""
        if self._network_mode == "none":
            raise SandboxPolicyError("沙箱网络模式为 none（默认全断网），禁止任何出站连接")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise SandboxPolicyError("目标 URL 不能为空")
        parsed = urllib.parse.urlsplit(raw_url.strip())
        scheme = parsed.scheme.lower()
        allowed_schemes = ("https", "http") if self._allow_http else ("https",)
        if scheme not in allowed_schemes:
            raise SandboxPolicyError(f"禁止的 URL 协议：{scheme!r}")
        if parsed.username or parsed.password:
            raise SandboxPolicyError("禁止在出站 URL 中嵌入凭据（userinfo）")
        if not parsed.hostname:
            raise SandboxPolicyError("URL 缺少合法主机名")

        raw_host = urllib.parse.unquote(parsed.hostname).strip().lower().rstrip(".")
        try:
            explicit_port = parsed.port
        except ValueError as exc:
            raise SandboxPolicyError(f"URL 端口格式非法：{exc}") from exc
        port = explicit_port or (443 if scheme == "https" else 80)
        if port not in self._allowed_ports:
            raise SandboxPolicyError(f"目标端口 {port} 不在允许端口集合内")

        # 拒绝字面量 IP（包括带 %zone 的 IPv6、整数字面量与十六进制/八进制缩写）绕过域名白名单
        host_no_zone = raw_host.split("%", 1)[0]
        is_ip_literal = False
        try:
            ipaddress.ip_address(host_no_zone)
            is_ip_literal = True
        except ValueError:
            pass
        last_label = host_no_zone.rsplit(".", 1)[-1]
        if is_ip_literal or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", last_label):
            if is_ip_literal and is_forbidden_egress_ip(raw_host):
                raise SandboxPolicyError(f"拦截非公网或云元数据目标：{raw_host!r}")
            raise SandboxPolicyError(f"出站白名单要求使用已授权域名，禁止直连裸 IP 或数值地址：{raw_host!r}")
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+", raw_host):
            raise SandboxPolicyError(f"主机名包含非法字符或格式不符合域名规范：{raw_host!r}")

        if not self._matches_domain_allowlist(raw_host):
            raise SandboxPolicyError(f"域名 {raw_host!r} 不在沙箱出站白名单内")

        if self._resolver is None:
            raise SandboxPolicyError("未配置 DNS 解析器，拒绝在未核验解析 IP 的情况下直接拨号")
        resolved_ips = tuple(self._resolver(raw_host))
        if not resolved_ips:
            raise SandboxPolicyError(f"域名 {raw_host!r} 未解析到任何 IP 地址")

        # 全量核查每一个解析结果：只要含任意一个私网/元数据 IP 即整次拒绝（pydantic-ai #17600）
        for ip_str in resolved_ips:
            if is_forbidden_egress_ip(ip_str):
                raise SandboxPolicyError(
                    f"DNS 解析命中非公网或云元数据地址（{raw_host} -> {ip_str}），已阻断 SSRF"
                )

        pinned_ip = str(ipaddress.ip_address(resolved_ips[0].split("%", 1)[0]))
        return PinnedEgressTarget(
            url=raw_url.strip(),
            scheme=scheme,
            original_host=raw_host,
            pinned_ip=pinned_ip,
            port=port,
            sni_hostname=raw_host if scheme == "https" else None,
        )

    def validate_redirect_chain(self, initial_url: str, redirect_locations: Sequence[str]) -> PinnedEgressTarget:
        """按 RFC 3986 逐跳解析并复检每一次 30x 重定向，防止公开域名 302 跳往 169.254.169.254。"""
        if len(redirect_locations) > self._max_redirects:
            raise SandboxPolicyError(f"重定向跳数超过上限（{len(redirect_locations)} > {self._max_redirects}）")
        current = self.validate_url(initial_url)
        for loc in redirect_locations:
            next_url = urllib.parse.urljoin(current.url, loc)
            current = self.validate_url(next_url)
        return current


# ============================================================================
# 四、环境变量清洗与密钥占位符代理隔离（对齐 e2b-dev/E2B #2237）
# ============================================================================

_SAFE_PASSTHROUGH_ENV_KEYS = frozenset({"TZ", "LANG", "LC_ALL", "PYTHONUTF8", "MPLBACKEND", "TERM"})
_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|PRIVATE|DATABASE_URL|DSN|LLM_)",
    re.I,
)


@dataclass(frozen=True)
class BoundSecretPlaceholder:
    """绑定目标域名的随机占位符（真实密钥永不进入沙箱内存或环境变量）。"""

    env_name: str
    placeholder: str
    allowed_host: str


class SandboxSecretBroker:
    """隔离宿主机环境变量，仅向沙箱下发随机占位符，由外部出站代理按域名替换注入。"""

    def __init__(self) -> None:
        self._bindings: dict[str, tuple[str, str]] = {}  # placeholder -> (allowed_host, real_secret)

    def register_scoped_secret(
        self, *, env_name: str, real_secret: str, allowed_host: str
    ) -> BoundSecretPlaceholder:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", env_name):
            raise SandboxPolicyError(f"非法环境变量名：{env_name!r}")
        if not real_secret:
            raise SandboxPolicyError("密钥值不能为空")
        norm_host = allowed_host.strip().lower().rstrip(".")
        if not norm_host or "*" in norm_host:
            raise SandboxPolicyError("密钥必须精确绑定单一白名单域名，禁止通配符")
        placeholder = f"${{sandbox.secret.v2.{secrets.token_hex(12)}}}"
        self._bindings[placeholder] = (norm_host, real_secret)
        return BoundSecretPlaceholder(env_name=env_name, placeholder=placeholder, allowed_host=norm_host)

    def build_sandbox_env(
        self,
        *,
        host_env: Mapping[str, str],
        extra_safe_vars: Mapping[str, str] = (),
        secret_placeholders: Sequence[BoundSecretPlaceholder] = (),
    ) -> dict[str, str]:
        """构造沙箱隔离环境变量：彻底剥离宿主机密钥与 LLM_*，仅保留安全白名单与随机占位符。"""
        clean_env: dict[str, str] = {"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        for key, val in host_env.items():
            if key in _SAFE_PASSTHROUGH_ENV_KEYS and not _SENSITIVE_ENV_KEY_RE.search(key):
                clean_env[key] = str(val)
        for key, val in dict(extra_safe_vars).items():
            if _SENSITIVE_ENV_KEY_RE.search(key):
                raise SandboxPolicyError(f"禁止在普通环境变量中直接传入敏感键：{key!r}，请改用占位符代理")
            clean_env[key] = str(val)
        for binding in secret_placeholders:
            clean_env[binding.env_name] = binding.placeholder
        return clean_env

    def materialize_egress_headers(
        self,
        *,
        target: PinnedEgressTarget,
        headers: Mapping[str, str],
    ) -> dict[str, str]:
        """外部出站代理转发前替换占位符：仅当使用 HTTPS 且目标域名精确匹配绑定域名时才注入真实密钥。"""
        resolved_headers: dict[str, str] = {}
        for h_key, h_val in headers.items():
            new_val = h_val
            for placeholder, (bound_host, real_secret) in self._bindings.items():
                if placeholder in new_val:
                    if target.scheme != "https":
                        raise SandboxPolicyError("禁止通过明文 HTTP 注入真实密钥占位符，必须走 HTTPS")
                    if target.original_host != bound_host:
                        raise SandboxPolicyError(
                            f"拒绝将绑定给 {bound_host!r} 的密钥占位符发送到 {target.original_host!r}"
                        )
                    new_val = new_val.replace(placeholder, real_secret)
            resolved_headers[h_key] = new_val
        return resolved_headers


# ============================================================================
# 五、沙箱产物回传校验（防 symlink 逃逸、路径穿越、URL 混入、坏 ZIP/炸弹）
# ============================================================================

_DEFAULT_ALLOWED_ARTIFACT_EXTS = frozenset({".csv", ".json", ".txt", ".md", ".png", ".pdf", ".zip"})
_FORBIDDEN_EXECUTABLE_EXTS = frozenset({".html", ".htm", ".svg", ".js", ".mjs", ".exe", ".sh", ".bat", ".ps1"})


@dataclass(frozen=True)
class VerifiedArtifact:
    relative_path: str
    size_bytes: int
    extension: str


def collect_safe_artifacts(
    output_root: Path,
    candidate_rel_paths: Sequence[str],
    *,
    allowed_extensions: frozenset[str] = _DEFAULT_ALLOWED_ARTIFACT_EXTS,
    max_files: int = 10,
    max_file_bytes: int = 10 * 1024 * 1024,
    max_total_bytes: int = 25 * 1024 * 1024,
    max_zip_uncompressed_bytes: int = 20 * 1024 * 1024,
) -> tuple[VerifiedArtifact, ...]:
    """校验沙箱输出目录中的回传文件，拒绝 symlink 越界、远程 URL 伪装、可执行扩展名与坏 ZIP。"""
    if len(candidate_rel_paths) > max_files:
        raise SandboxPolicyError(f"回传产物数量超限（{len(candidate_rel_paths)} > {max_files}）")

    root_resolved = output_root.resolve()
    if output_root.is_symlink() or not root_resolved.is_dir():
        raise SandboxPolicyError("沙箱输出根目录不存在或为符号链接")

    verified: list[VerifiedArtifact] = []
    total_bytes = 0
    seen_paths: set[str] = set()

    for raw_rel in candidate_rel_paths:
        if not isinstance(raw_rel, str) or not raw_rel.strip():
            raise SandboxPolicyError("产物流路径不能为空")
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw_rel.strip()) or raw_rel.strip().startswith("//"):
            raise SandboxPolicyError(f"远程 URL 不得伪装为沙箱本地产物路径：{raw_rel!r}")
        if "\x00" in raw_rel or "\\" in raw_rel or raw_rel.startswith("/") or re.match(r"^[A-Za-z]:", raw_rel):
            raise SandboxPolicyError(f"产物路径必须为相对路径且不含反斜杠/盘符：{raw_rel!r}")

        parts = Path(raw_rel).parts
        if not parts or any(p in ("..", ".") for p in parts):
            raise SandboxPolicyError(f"产物路径含非法穿越段：{raw_rel!r}")

        # 逐级检查是否混入符号链接，防 symlink 指向宿主机 /etc/passwd（bytedance/deer-flow #9723）
        walk = output_root
        for part in parts:
            walk = walk / part
            if walk.is_symlink():
                raise SandboxPolicyError(f"拒绝回传包含符号链接的产物路径：{raw_rel!r}")

        resolved = walk.resolve()
        if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
            raise SandboxPolicyError(f"产物越界或不是普通文件：{raw_rel!r}")

        ext = resolved.suffix.lower()
        if ext in _FORBIDDEN_EXECUTABLE_EXTS or ext not in allowed_extensions:
            raise SandboxPolicyError(f"产物扩展名 {ext!r} 不在安全白名单内（防止脚本/HTML 存储型 XSS）")

        size = resolved.stat().st_size
        if size > max_file_bytes:
            raise SandboxPolicyError(f"单个产物超出体积上限（{size} > {max_file_bytes}）")
        total_bytes += size
        if total_bytes > max_total_bytes:
            raise SandboxPolicyError(f"产物总体积超出上限（{total_bytes} > {max_total_bytes}）")

        _verify_artifact_payload(
            resolved,
            ext,
            allowed_extensions=allowed_extensions,
            max_zip_uncompressed_bytes=max_zip_uncompressed_bytes,
        )

        norm_rel = resolved.relative_to(root_resolved).as_posix()
        if norm_rel in seen_paths:
            continue
        seen_paths.add(norm_rel)
        verified.append(VerifiedArtifact(relative_path=norm_rel, size_bytes=size, extension=ext))

    return tuple(verified)


def _verify_artifact_payload(
    path: Path,
    ext: str,
    *,
    allowed_extensions: frozenset[str],
    max_zip_uncompressed_bytes: int,
) -> None:
    """校验基本魔数、文本编码与压缩包完整性（不吞坏 CRC-32、拦截加密包、Zip Slip、危险内嵌扩展名与压缩炸弹）。"""
    header = path.read_bytes()[:16]
    if ext == ".png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
        raise SandboxPolicyError(f"PNG 魔数校验失败：{path.name}")
    if ext == ".pdf" and not header.startswith(b"%PDF-"):
        raise SandboxPolicyError(f"PDF 魔数校验失败：{path.name}")
    if ext in (".txt", ".md", ".csv", ".json"):
        try:
            decoded = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise SandboxPolicyError(f"文本产物非合法 UTF-8：{path.name}") from exc
        if ext == ".json":
            try:
                json.loads(decoded)
            except json.JSONDecodeError as exc:
                raise SandboxPolicyError(f"JSON 产物格式非法：{path.name}") from exc
    if ext == ".zip":
        allowed_inner_exts = allowed_extensions - {".zip"}
        try:
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                if len(infos) > 500:
                    raise SandboxPolicyError(f"ZIP 成员数量过多（{len(infos)} > 500）")
                # 1. 先检查全部成员路径、加密标记、符号链接、扩展名白名单与声明大小，再流式限额校验 CRC-32
                declared_total = 0
                for info in infos:
                    if info.flag_bits & 0x1:
                        raise SandboxPolicyError(f"禁止加密 ZIP 成员（无法核验明文内容）：{info.filename}")
                    norm_member = info.filename.replace("\\", "/")
                    if (
                        "\x00" in norm_member
                        or norm_member.startswith("/")
                        or re.match(r"^[A-Za-z]:", norm_member)
                        or ".." in norm_member.split("/")
                    ):
                        raise SandboxPolicyError(f"ZIP 含路径穿越或跨平台非法成员（Zip Slip）：{info.filename}")
                    if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                        raise SandboxPolicyError(f"ZIP 禁止携带符号链接成员：{info.filename}")
                    if not info.is_dir():
                        inner_ext = Path(norm_member).suffix.lower()
                        if inner_ext in _FORBIDDEN_EXECUTABLE_EXTS or inner_ext not in allowed_inner_exts:
                            raise SandboxPolicyError(f"ZIP 内部成员扩展名 {inner_ext!r} 不在安全白名单内：{info.filename}")
                    declared_total += info.file_size
                    if declared_total > max_zip_uncompressed_bytes:
                        raise SandboxPolicyError("ZIP 声明解压总大小超出上限（疑似压缩炸弹）")

                # 2. 流式分块读取所有成员：同步触发 CRC-32 校验并在真实解压字节超限时立即中止
                actual_total = 0
                for info in infos:
                    if info.is_dir():
                        continue
                    with zf.open(info, "r") as member_stream:
                        while True:
                            chunk = member_stream.read(65_536)
                            if not chunk:
                                break
                            actual_total += len(chunk)
                            if actual_total > max_zip_uncompressed_bytes:
                                raise SandboxPolicyError("ZIP 实际解压体积超出上限（已中止压缩炸弹）")
        except (zipfile.BadZipFile, RuntimeError) as exc:
            raise SandboxPolicyError(f"非法、加密或损坏的 ZIP 压缩包：{exc}") from exc


def _self_test() -> None:
    """内置离线自检，验证最小权限规格、AST 预检、SSRF/DNS Rebinding、密钥代理与产物回传。"""
    # 1. 沙箱最小权限规格：宿主机裸跑必拒，加固微虚拟机通过
    try:
        validate_sandbox_runtime_spec(SandboxRuntimeSpec(isolation_tier="host_unsafe"))
        raise AssertionError("应拒绝宿主机直接执行")
    except SandboxPolicyError:
        pass
    validate_sandbox_runtime_spec(
        SandboxRuntimeSpec(
            isolation_tier="microvm",
            mounts=(SandboxMountSpec("/srv/sandbox/datasets/t1", "/data", read_only=True),),
        )
    )

    # 2. AST 静态预检：拦截 subprocess 与 __subclasses__ 逃逸
    preflight_scan_python_code("total = sum([1, 2, 3])\nprint(total)")
    for bad_code in ("import subprocess", "().__class__.__bases__[0].__subclasses__()", "eval('1+1')"):
        try:
            preflight_scan_python_code(bad_code)
            raise AssertionError(f"应拦截危险代码：{bad_code}")
        except SandboxPolicyError:
            pass

    # 3. 出站 SSRF + 云元数据 IPv4/IPv6 + 重定向跳点拦截
    dns_map = {
        "api.example.com": ("93.184.216.34",),
        "rebind.example.com": ("93.184.216.34", "169.254.169.254"),
    }
    egress = SandboxEgressGuard(
        network_mode="allowlist",
        allowed_domains=("api.example.com", "rebind.example.com"),
        resolver=lambda host: dns_map.get(host, ()),
    )
    pinned = egress.validate_url("https://api.example.com/v1/report")
    assert pinned.pinned_ip == "93.184.216.34"
    for bad_ip in ("169.254.169.254", "100.100.100.200", "fd00:ec2::254", "::ffff:169.254.169.254", "fe80::a9fe:a9fe%eth0"):
        assert is_forbidden_egress_ip(bad_ip)
    try:
        egress.validate_url("https://rebind.example.com/data")
        raise AssertionError("DNS 返回列表含 169.254.169.254 时必须整次拒绝")
    except SandboxPolicyError:
        pass

    # 4. 密钥占位符代理隔离：宿主机 LLM_API_KEY 不进入沙箱；仅匹配域名才注入真实密钥
    broker = SandboxSecretBroker()
    scoped = broker.register_scoped_secret(
        env_name="REPORT_API_TOKEN", real_secret="real-top-secret", allowed_host="api.example.com"
    )
    sb_env = broker.build_sandbox_env(
        host_env={"LLM_API_KEY": "sk-host-leak", "TZ": "UTC"},
        secret_placeholders=(scoped,),
    )
    assert "LLM_API_KEY" not in sb_env and sb_env["REPORT_API_TOKEN"] == scoped.placeholder
    hdrs = broker.materialize_egress_headers(target=pinned, headers={"Authorization": f"Bearer {scoped.placeholder}"})
    assert hdrs["Authorization"] == "Bearer real-top-secret"

    # 5. 产物回传校验：放行合规 CSV，拦截远程 URL 伪装与 HTML 存储型 XSS
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "summary.csv").write_text("metric,value\norders,42\n", encoding="utf-8")
        (out / "evil.html").write_text("<script>alert(1)</script>", encoding="utf-8")
        artifacts = collect_safe_artifacts(out, ("summary.csv",))
        assert len(artifacts) == 1 and artifacts[0].relative_path == "summary.csv"
        for bad_rel in ("https://evil.example/mnt/user-data/summary.csv", "../secret.txt", "evil.html"):
            try:
                collect_safe_artifacts(out, (bad_rel,))
                raise AssertionError(f"应拦截非法产物：{bad_rel}")
            except SandboxPolicyError:
                pass
    print("[OK] code_sandbox_boundary_guard.py 自检通过")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    _self_test()
