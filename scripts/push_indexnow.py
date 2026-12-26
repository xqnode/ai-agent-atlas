#!/usr/bin/env python3
"""Zero-dependency IndexNow push CLI for ai-agent-atlas (atlas.codenice.cn).

Implements all 4 production safety guardrails:
  1. Pre-flight check that live <origin>/<key>.txt returns HTTP 200 and matches INDEXNOW_KEY.
  2. Strict URL normalization locking scheme + netloc to target origin (drops cross-origin/malformed).
  3. Explicit HTTP timeout (15s) and protocol validation on --origin and --endpoint.
  4. Strict CLI parsing rejecting missing option values swallowing subsequent flags (--url --dry-run).

Usage:
    python scripts/push_indexnow.py --dry-run
    python scripts/push_indexnow.py --sitemap-file _site/sitemap.xml --dry-run
    python scripts/push_indexnow.py --url /book/01-input-and-knowledge/01-context-and-kv-cache/
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

INDEXNOW_KEY = "d3572c221367d73a788ab31b33290703"
INDEXNOW_DEFAULT_ORIGIN = "https://atlas.codenice.cn"
INDEXNOW_DEFAULT_ENDPOINT = "https://api.indexnow.org/indexnow"
INDEXNOW_MAX_URLS_PER_BATCH = 10_000
REQUEST_TIMEOUT_SECONDS = 15
VALID_KEY_RE = re.compile(r"^[a-zA-Z0-9-]{8,128}$")
USER_AGENT = "ai-agent-atlas-indexnow/1.0 (+https://atlas.codenice.cn/)"


@dataclass(frozen=True)
class IndexNowCliOptions:
    origin: str = INDEXNOW_DEFAULT_ORIGIN
    endpoint: str = INDEXNOW_DEFAULT_ENDPOINT
    sitemap_file: str | None = None
    dry_run: bool = False
    skip_key_check: bool = False
    explicit_urls: list[str] = field(default_factory=list)
    help: bool = False


def normalize_origin(origin: str = INDEXNOW_DEFAULT_ORIGIN) -> str:
    """Validate and normalize origin to '<scheme>://<netloc>'."""
    raw = origin.strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"不支持的站点协议：{parsed.scheme or '(空)'}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"站点地址禁止包含用户信息：{origin!r}")
    if not parsed.hostname:
        raise ValueError(f"站点地址缺少主机名：{origin!r}")
    _ = parsed.port  # Validates port integer range; raises ValueError on invalid port
    return f"{parsed.scheme}://{parsed.netloc}"


def normalize_endpoint(endpoint: str = INDEXNOW_DEFAULT_ENDPOINT) -> str:
    """Validate IndexNow endpoint protocol, hostname, and port."""
    raw = endpoint.strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"不支持的接口协议：{parsed.scheme or '(空)'}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"接口地址禁止包含用户信息：{endpoint!r}")
    if not parsed.hostname:
        raise ValueError(f"接口地址缺少主机名：{endpoint!r}")
    _ = parsed.port
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))


def validate_key(key: str) -> str:
    if not VALID_KEY_RE.fullmatch(key):
        raise ValueError(f"IndexNow Key 格式非法（需 8~128 位 [a-zA-Z0-9-]）：{key!r}")
    return key


def indexnow_key_location(
    origin: str = INDEXNOW_DEFAULT_ORIGIN,
    key: str = INDEXNOW_KEY,
) -> str:
    return f"{normalize_origin(origin)}/{validate_key(key)}.txt"


def parse_sitemap_locs(xml_text: str) -> list[str]:
    """Extract all <loc> URLs from a sitemap XML document with proper entity decoding."""
    root = ET.fromstring(xml_text.strip())
    urls: list[str] = []
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag == "loc" and elem.text:
            cleaned = elem.text.strip()
            if cleaned:
                urls.append(cleaned)
    return urls


def normalize_indexnow_urls(
    inputs: list[str],
    origin: str = INDEXNOW_DEFAULT_ORIGIN,
) -> tuple[str, list[str], list[str]]:
    """Normalize URLs and lock parsed origin strictly to base_origin.

    Returns (host, valid_urls, skipped_inputs).
    """
    base_origin = normalize_origin(origin)
    base_parts = urllib.parse.urlsplit(base_origin)
    host = base_parts.netloc
    seen: set[str] = set()
    urls: list[str] = []
    skipped: list[str] = []

    for raw in inputs:
        item = raw.strip()
        if not item:
            continue
        if item.startswith("//"):
            skipped.append(item)
            continue
        try:
            candidate = urllib.parse.urljoin(base_origin + "/", item) if item.startswith("/") else item
            parsed = urllib.parse.urlsplit(candidate)
            if parsed.scheme not in ("https", "http") or not parsed.hostname:
                skipped.append(item)
                continue
            if parsed.username is not None or parsed.password is not None:
                skipped.append(item)
                continue
            _ = parsed.port
        except ValueError:
            skipped.append(item)
            continue
        item_origin = f"{parsed.scheme}://{parsed.netloc}"
        if item_origin != base_origin:
            skipped.append(item)
            continue
        path = parsed.path or "/"
        normalized = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))
        if normalized in seen:
            continue
        seen.add(normalized)
        urls.append(normalized)

    return host, urls, skipped


def build_indexnow_payloads(
    inputs: list[str],
    *,
    origin: str = INDEXNOW_DEFAULT_ORIGIN,
    key: str = INDEXNOW_KEY,
    batch_size: int = INDEXNOW_MAX_URLS_PER_BATCH,
) -> tuple[list[dict[str, object]], list[str], int]:
    """Chunk normalized URLs into IndexNow JSON request payloads."""
    norm_origin = normalize_origin(origin)
    valid_key = validate_key(key)
    effective_batch = max(1, min(batch_size, INDEXNOW_MAX_URLS_PER_BATCH))
    host, urls, skipped = normalize_indexnow_urls(inputs, norm_origin)
    key_location = indexnow_key_location(norm_origin, valid_key)
    payloads: list[dict[str, object]] = []
    for idx in range(0, len(urls), effective_batch):
        payloads.append(
            {
                "host": host,
                "key": valid_key,
                "keyLocation": key_location,
                "urlList": urls[idx : idx + effective_batch],
            }
        )
    return payloads, skipped, len(urls)


def _require_option_value(flag: str, value: str | None) -> str:
    if value is None or not value.strip() or value.startswith("-"):
        raise ValueError(f"参数 {flag} 缺少取值")
    return value.strip()


def parse_cli_args(
    argv: list[str],
    default_origin: str = INDEXNOW_DEFAULT_ORIGIN,
) -> IndexNowCliOptions:
    """Strictly parse CLI options without letting missing values swallow subsequent flags."""
    origin = (default_origin or "").strip() or INDEXNOW_DEFAULT_ORIGIN
    endpoint = INDEXNOW_DEFAULT_ENDPOINT
    sitemap_file: str | None = None
    dry_run = False
    skip_key_check = False
    explicit_urls: list[str] = []

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            return IndexNowCliOptions(help=True)
        if arg == "--dry-run":
            dry_run = True
        elif arg == "--skip-key-check":
            skip_key_check = True
        elif arg == "--url":
            i += 1
            explicit_urls.append(_require_option_value("--url", argv[i] if i < len(argv) else None))
        elif arg.startswith("--url="):
            explicit_urls.append(_require_option_value("--url", arg[len("--url=") :]))
        elif arg == "--origin":
            i += 1
            origin = _require_option_value("--origin", argv[i] if i < len(argv) else None)
        elif arg.startswith("--origin="):
            origin = _require_option_value("--origin", arg[len("--origin=") :])
        elif arg == "--endpoint":
            i += 1
            endpoint = _require_option_value("--endpoint", argv[i] if i < len(argv) else None)
        elif arg.startswith("--endpoint="):
            endpoint = _require_option_value("--endpoint", arg[len("--endpoint=") :])
        elif arg == "--sitemap-file":
            i += 1
            sitemap_file = _require_option_value("--sitemap-file", argv[i] if i < len(argv) else None)
        elif arg.startswith("--sitemap-file="):
            sitemap_file = _require_option_value("--sitemap-file", arg[len("--sitemap-file=") :])
        elif not arg.startswith("-"):
            explicit_urls.append(arg)
        else:
            raise ValueError(f"未知参数：{arg}")
        i += 1

    return IndexNowCliOptions(
        origin=normalize_origin(origin),
        endpoint=normalize_endpoint(endpoint),
        sitemap_file=sitemap_file,
        dry_run=dry_run,
        skip_key_check=skip_key_check,
        explicit_urls=explicit_urls,
        help=False,
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent silent 3xx redirects (especially POST->GET downgrades) from masquerading as HTTP 200."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _http_get_text(url: str, *, accept: str, timeout: int = REQUEST_TIMEOUT_SECONDS) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        headers={"Accept": accept, "User-Agent": USER_AGENT},
        method="GET",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
            status = int(resp.getcode() or 200)
            body = resp.read().decode("utf-8", errors="replace")
            return status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return int(exc.code), body


def fetch_sitemap_urls(origin: str, *, timeout: int = REQUEST_TIMEOUT_SECONDS) -> list[str]:
    sitemap_url = f"{normalize_origin(origin)}/sitemap.xml"
    status, body = _http_get_text(
        sitemap_url,
        accept="application/xml,text/xml;q=0.9,*/*;q=0.8",
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"拉取站点地图失败：{sitemap_url} -> HTTP {status}")
    return parse_sitemap_locs(body)


def verify_live_key_file(
    origin: str,
    key: str = INDEXNOW_KEY,
    *,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> None:
    key_url = indexnow_key_location(origin, key)
    status, body = _http_get_text(key_url, accept="text/plain", timeout=timeout)
    if status != 200 or body.strip() != key:
        raise RuntimeError(
            f"线上 IndexNow Key 文件尚未生效：{key_url} -> HTTP {status}"
            f"（请先部署 site/public/{key}.txt 上线后再推送）"
        )


def post_indexnow_batch(
    endpoint: str,
    payload: dict[str, object],
    *,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[int, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        normalize_endpoint(endpoint),
        data=data,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
            status = int(resp.getcode() or 200)
            body = resp.read().decode("utf-8", errors="replace").strip()
            return status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip() if exc.fp else ""
        return int(exc.code), body


def print_help() -> None:
    print(
        f"""用法：python scripts/push_indexnow.py [选项] [路径或URL...]

默认从 <origin>/sitemap.xml 读取全站公开 URL 并批量推送至 IndexNow（分发至 Bing 等支持引擎）。

选项：
  --url <url>           指定推送的 URL 或站内相对路径（可重复传入）
  --origin <origin>     目标站点源地址，默认 {INDEXNOW_DEFAULT_ORIGIN}（也可设 ATLAS_SITE_URL）
  --endpoint <url>      IndexNow 接口地址，默认 {INDEXNOW_DEFAULT_ENDPOINT}
  --sitemap-file <path> 从本地 sitemap.xml 文件读取 URL（便于离线演练）
  --dry-run             仅拉取/校验并打印待推送摘要，不发送线上 POST
  --skip-key-check      跳过推送前对线上 <key>.txt 的可达性校验
  -h, --help            显示帮助"""
    )


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    default_origin = os.environ.get("ATLAS_SITE_URL", INDEXNOW_DEFAULT_ORIGIN)
    try:
        opts = parse_cli_args(sys.argv[1:] if argv is None else argv, default_origin=default_origin)
    except ValueError as exc:
        print(f"[indexnow] 参数错误：{exc}", file=sys.stderr)
        return 2

    if opts.help:
        print_help()
        return 0

    try:
        if opts.explicit_urls:
            raw_urls = opts.explicit_urls
        elif opts.sitemap_file:
            raw_urls = parse_sitemap_locs(Path(opts.sitemap_file).read_text(encoding="utf-8"))
        else:
            raw_urls = fetch_sitemap_urls(opts.origin)

        payloads, skipped, total_urls = build_indexnow_payloads(
            raw_urls,
            origin=opts.origin,
            key=INDEXNOW_KEY,
        )
        if skipped:
            preview_skip = ", ".join(skipped[:5])
            print(f"[indexnow] 已忽略 {len(skipped)} 条非目标域或非法地址：{preview_skip}", file=sys.stderr)
        if not payloads or total_urls == 0:
            raise RuntimeError("没有可推送的有效同域 URL")

        key_loc = indexnow_key_location(opts.origin, INDEXNOW_KEY)
        print(f"[indexnow] 目标站点：{opts.origin}")
        print(f"[indexnow] Key 地址：{key_loc}")
        print(f"[indexnow] 待推送 URL：{total_urls} 条（共 {len(payloads)} 批）")

        if opts.dry_run:
            first_urls = payloads[0]["urlList"]
            assert isinstance(first_urls, list)
            print("[indexnow] --dry-run 演练模式，未发送真实请求。前 10 条预览：")
            for u in first_urls[:10]:
                print(f"  - {u}")
            if total_urls > 10:
                print(f"  ... 其余 {total_urls - 10} 条")
            return 0

        if not opts.skip_key_check:
            verify_live_key_file(opts.origin, INDEXNOW_KEY)
            print("[indexnow] 线上 Key 文件校验通过（HTTP 200 且内容匹配）")

        for idx, payload in enumerate(payloads, start=1):
            batch_urls = payload["urlList"]
            assert isinstance(batch_urls, list)
            status, text = post_indexnow_batch(opts.endpoint, payload)
            if status == 200:
                print(f"[indexnow] 第 {idx}/{len(payloads)} 批（{len(batch_urls)} 条）成功：HTTP 200 OK")
            elif status == 202:
                print(f"[indexnow] 第 {idx}/{len(payloads)} 批（{len(batch_urls)} 条）已受理：HTTP 202 Accepted")
            else:
                suffix = f" — {text}" if text else ""
                raise RuntimeError(f"第 {idx}/{len(payloads)} 批推送失败：HTTP {status}{suffix}")
        return 0
    except Exception as exc:
        print(f"[indexnow] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
