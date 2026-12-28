#!/usr/bin/env python3
"""Lightweight Python static multi-page site generator for ai-agent-atlas.

Builds clean, SEO/GEO-ready static HTML pages from existing GitHub-native Markdown
without modifying source Markdown files or requiring Node.js/CDN runtime dependencies.

Usage:
    python scripts/build_site.py --out _site
    python scripts/build_site.py --out _site --base-url https://atlas.codenice.cn/
    python scripts/build_site.py --out _site --base-url https://xqnode.github.io/ai-agent-atlas/ --no-cname
"""

from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://atlas.codenice.cn/"
REPO_URL = "https://github.com/xqnode/ai-agent-atlas"
REPO_BLOB_BASE = f"{REPO_URL}/blob/main/"
SITE_NAME = "AI Agent 应用开发体系大全"
SITE_CODE = "ai-agent-atlas"
AUTHOR_NAME = "程序员青戈"
AUTHOR_GITHUB_URL = "https://github.com/xqnode"
AUTHOR_BILIBILI_URL = "https://space.bilibili.com/402779077"
MAIN_SITE_NAME = "青戈AI小栈"
MAIN_SITE_DOMAIN = "ai.codenice.cn"
MAIN_SITE_URL = "https://ai.codenice.cn/?utm_source=github&utm_medium=atlas_site&utm_campaign=ai-agent-atlas"
GOOGLE_SITE_VERIFICATION = "aUOT6ZKCqosfNSlt_0G_OgNdWm9ZtLFk70WgkGqEkRI"
BING_SITE_VERIFICATION = "ECC11361853BF848F8E297304AC3ADD7"
BAIDU_SITE_VERIFICATION = "codeva-BYSWicDUEw"

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".ruff_cache",
    ".venv",
    "venv",
    "node_modules",
    "_site",
    ".tmp",
    "site",
}
BUILD_MARKER_FILE = ".atlas-site-build"
PROTECTED_SOURCE_DIRS = {
    ".git",
    ".github",
    "assets",
    "book",
    "diagrams",
    "interview",
    "scripts",
    "site",
    "snippets",
    "starters",
    "templates",
    "tests",
}

CONTENT_ROOT_MDS = {"README.md", "CHANGELOG.md", "CONTRIBUTING.md"}
CONTENT_SUBDIRS = ("book", "diagrams", "starters", "snippets", "interview", "templates")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
CODE_LINK_EXTS = {".py", ".json", ".jsonl", ".yaml", ".yml", ".example"}
VOID_HTML_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

CURATED_DESCRIPTIONS: dict[str, str] = {
    "README.md": (
        "程序员青戈开源维护的《AI Agent 应用开发体系大全》（ai-agent-atlas）："
        "覆盖四层 12 模块生产架构、14 套高清图鉴、21 段开源 PR 防坑代码、2 套零依赖可跑模板与高频面试追问，延伸实战见青戈AI小栈（ai.codenice.cn）。"
    ),
    "book/README.md": (
        "《AI Agent 应用开发体系大全》（ai-agent-atlas）全书 6 卷阅读导览与四层 12 模块架构地图，"
        "串联 Context、RAG、Memory、编排、多智能体、流式审批、MCP、安全、Harness、观测成本与离线评测。"
    ),
    "diagrams/README.md": (
        "AI Agent 应用开发体系大全（ai-agent-atlas）14 套共 107 张高清工程架构与简历改写图鉴总目录，"
        "覆盖 12 模块全景、KV Cache、RAG、Memory、编排模式、SSE 断连、Harness、Eval 与简历红黑对照。"
    ),
    "snippets/README.md": (
        "21 段源于真实高星开源项目 PR 的零依赖 Python AI Agent 生产防坑代码，涵盖 SSE 保活与断连止损、"
        "HITL 检查点审批幂等、工具目录防投毒与渐进式 Skills、MCP/A2A/AG-UI 协议守卫、纵深防御与 NL2SQL 守卫、代码沙箱最小权限边界、Harness 持久化检查点与围栏租约恢复、真实执行校验闭环与进度账本、缓存断点预算、滞回折叠、RAG 核引、记忆防投毒、多智能体写库仲裁与模型路由结构化容灾。"
    ),
}

ALERT_LABELS: dict[str, tuple[str, str]] = {
    "TIP": ("提示", "tip"),
    "NOTE": ("说明", "note"),
    "IMPORTANT": ("核心要点", "important"),
    "WARNING": ("注意边界", "warning"),
    "CAUTION": ("高危警示", "caution"),
}

ICON_MENU = (
    '<svg class="atlas-svg" width="18" height="18" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17" x2="15" y2="17"/>'
    "</svg>"
)
ICON_SEARCH = (
    '<svg class="atlas-svg" width="15" height="15" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.65" y2="16.65"/>'
    "</svg>"
)
ICON_MOON = (
    '<svg class="atlas-svg icon-moon" width="16" height="16" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M21 12.79A9 9 0 1 1 11.21 3a7 7 0 0 0 9.79 9.79Z"/>'
    "</svg>"
)
ICON_SUN = (
    '<svg class="atlas-svg icon-sun" width="16" height="16" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="4.5"/><path d="M12 2.5v2.2M12 19.3v2.2M4.93 4.93l1.56 1.56M17.51 17.51l1.56 1.56M2.5 12h2.2M19.3 12h2.2M4.93 19.07l1.56-1.56M17.51 6.49l1.56-1.56"/>'
    "</svg>"
)
ICON_EXTERNAL = (
    '<svg class="atlas-svg-ext" width="11" height="11" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M7 17L17 7M9 7h8v8"/>'
    "</svg>"
)
ICON_COPY = (
    '<svg class="atlas-svg icon-copy" width="13" height="13" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>'
    "</svg>"
)
ICON_CHECK = (
    '<svg class="atlas-svg icon-check" width="13" height="13" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="20 6 9 17 4 12"/>'
    "</svg>"
)
ICON_ARROW_LEFT = (
    '<svg class="atlas-svg" width="14" height="14" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<line x1="19" y1="12" x2="5" y2="12"/><polyline points="11 18 5 12 11 6"/>'
    "</svg>"
)
ICON_ARROW_RIGHT = (
    '<svg class="atlas-svg" width="14" height="14" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<line x1="5" y1="12" x2="19" y2="12"/><polyline points="13 6 19 12 13 18"/>'
    "</svg>"
)
ICON_CHEVRON_LEFT = (
    '<svg class="atlas-svg" width="16" height="16" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="15 18 9 12 15 6"/>'
    "</svg>"
)
ICON_CHEVRON_RIGHT = (
    '<svg class="atlas-svg" width="16" height="16" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="9 18 15 12 9 6"/>'
    "</svg>"
)
ICON_ZOOM_IN = (
    '<svg class="atlas-svg" width="14" height="14" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.65" y2="16.65"/>'
    '<line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/>'
    "</svg>"
)
ICON_CLOSE = (
    '<svg class="atlas-svg" width="16" height="16" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>'
    "</svg>"
)

ALERT_ICONS: dict[str, str] = {
    "tip": (
        '<svg class="atlas-callout-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.74V16a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1v-1.26A7 7 0 0 0 12 2Z"/>'
        "</svg>"
    ),
    "note": (
        '<svg class="atlas-callout-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<circle cx="12" cy="12" r="9"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>'
        "</svg>"
    ),
    "important": (
        '<svg class="atlas-callout-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>'
        "</svg>"
    ),
    "warning": (
        '<svg class="atlas-callout-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z"/>'
        '<line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>'
        "</svg>"
    ),
    "caution": (
        '<svg class="atlas-callout-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"/>'
        '<line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>'
        "</svg>"
    ),
}

MATH_SYMBOL_MAP: dict[str, str] = {
    r"\times": "&times;",
    r"\div": "&divide;",
    r"\dots": "&hellip;",
    r"\ldots": "&hellip;",
    r"\cdots": "&ctdot;",
    r"\cdot": "&middot;",
    r"\le": "&le;",
    r"\leq": "&le;",
    r"\ge": "&ge;",
    r"\geq": "&ge;",
    r"\neq": "&ne;",
    r"\ne": "&ne;",
    r"\approx": "&approx;",
    r"\pm": "&plusmn;",
    r"\to": "&rarr;",
    r"\rightarrow": "&rarr;",
    r"\leftarrow": "&larr;",
    r"\infty": "&infin;",
    r"\alpha": "&alpha;",
    r"\beta": "&beta;",
    r"\gamma": "&gamma;",
    r"\lambda": "&lambda;",
    r"\mu": "&mu;",
    r"\sigma": "&sigma;",
    r"\theta": "&theta;",
}

INLINE_MATH_RE = re.compile(r"(?<!\$)\$(?!\$|\s)([^$\n]{1,80}?)(?<!\s)\$(?!\$)")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
MATH_SIGNAL_RE = re.compile(r"[A-Za-z\\+\-=*/^_{}()]")
PURE_NUMBER_RE = re.compile(r"^[0-9][0-9,._%]*$")
FENCE_RE = re.compile(r"```[\s\S]*?```", re.M)
MD_LINK_CLEAN_RE = re.compile(r"!?\[([^\]]*)\]\([^)]+\)")
HTML_TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SIDEBAR_LINK_RE = re.compile(r"^(\s*)\*\s+\[([^\]]+)\]\(([^)]+)\)\s*$")
SIDEBAR_GROUP_RE = re.compile(r"^\*\s+(.+?)\s*$")
NAVBAR_LINK_RE = re.compile(r"^\*\s+\[([^\]]+)\]\(([^)]+)\)\s*$")
ALERT_BLOCK_RE = re.compile(
    r"<blockquote>\s*<p>\s*\[!(TIP|NOTE|IMPORTANT|WARNING|CAUTION)\]\s*(?:<br\s*/?>|\r?\n)?\s*([\s\S]*?)</blockquote>",
    re.I,
)


@dataclass(frozen=True)
class NavItem:
    label: str
    href: str
    route: str | None = None
    external: bool = False


@dataclass(frozen=True)
class SidebarGroup:
    title: str | None
    items: list[NavItem]


@dataclass(frozen=True)
class TocItem:
    level: int
    anchor_id: str
    text: str


@dataclass
class PageData:
    rel_posix: str
    route: str
    title: str
    description: str
    section: str
    lastmod: str
    priority: str
    article_html: str
    toc: list[TocItem] = field(default_factory=list)
    plain_text: str = ""
    has_mermaid: bool = False
    is_home: bool = False
    page_type: str = "TechArticle"


def normalize_base_url(base_url: str) -> tuple[str, str, str]:
    """Return (normalized_base_url_with_slash, origin, base_path_without_trailing_slash)."""
    parsed = urllib.parse.urlsplit(base_url.strip())
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError(f"非法站点 URL：{base_url!r}")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path or "/"
    if not path.endswith("/"):
        path += "/"
    base_path = path.rstrip("/")
    return f"{origin}{path}", origin, base_path


def md_rel_to_route(rel_posix: str) -> str:
    """Convert repository-relative Markdown path to clean directory route ending with '/'."""
    clean = rel_posix.lstrip("/").replace("\\", "/")
    if clean == "README.md":
        return "/"
    if clean == "CHANGELOG.md":
        return "/changelog/"
    if clean == "CONTRIBUTING.md":
        return "/contributing/"
    if clean.endswith("/README.md"):
        prefix = clean[: -len("/README.md")]
        return f"/{prefix}/"
    if clean.endswith(".md"):
        return f"/{clean[:-3]}/"
    return f"/{clean}"


def href_for_route(route: str, base_path: str) -> str:
    """Attach optional subpath prefix (e.g. '/ai-agent-atlas') to a clean route."""
    norm_route = route if route.startswith("/") else f"/{route}"
    if not base_path:
        return norm_route
    return f"{base_path}{norm_route}"


def href_for_asset(rel_posix: str, base_path: str) -> str:
    clean = rel_posix.lstrip("/")
    return f"{base_path}/{clean}" if base_path else f"/{clean}"


def discover_content_markdown(root: Path = ROOT) -> list[Path]:
    """Return all content Markdown files sorted deterministically with home first."""
    found: list[Path] = []
    readme = root / "README.md"
    if readme.is_file():
        found.append(readme)
    for sub in CONTENT_SUBDIRS:
        sub_dir = root / sub
        if not sub_dir.is_dir():
            continue
        sub_files = sorted(
            (
                p
                for p in sub_dir.rglob("*.md")
                if not any(part in SKIP_DIRS for part in p.relative_to(root).parts)
            ),
            key=lambda p: (len(p.relative_to(sub_dir).parts), p.relative_to(sub_dir).as_posix()),
        )
        found.extend(sub_files)
    for name in ("CHANGELOG.md", "CONTRIBUTING.md"):
        p = root / name
        if p.is_file():
            found.append(p)
    return found


def extract_title(md_text: str, fallback: str) -> str:
    """Extract first Markdown H1 or HTML <h1> title cleanly."""
    for line in md_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return clean_inline_markdown(stripped[2:])
        m = re.match(r"<h1[^>]*>(.*?)</h1>", stripped, re.I)
        if m:
            return clean_inline_markdown(m.group(1))
    return fallback


def clean_inline_markdown(text: str) -> str:
    """Strip Markdown/HTML markup down to clean plain Chinese/English text."""
    s = MD_LINK_CLEAN_RE.sub(r"\1", text)
    s = HTML_TAG_RE.sub(" ", s)
    s = s.replace("`", "").replace("**", "").replace("__", "").replace("*", "")
    s = html.unescape(s)
    return WS_RE.sub(" ", s).strip()


def trim_description(text: str, max_len: int = 156) -> str:
    cleaned = WS_RE.sub(" ", text).strip()
    if cleaned.endswith(("：", ":")):
        cleaned = cleaned[:-1].rstrip() + "。"
    if len(cleaned) <= max_len:
        return cleaned
    window = cleaned[:max_len]
    # Prefer complete sentence endings first so meta descriptions never clip mid-clause
    for sep in ("。", "！", "？", "；"):
        idx = window.rfind(sep)
        if idx >= 52:
            return window[: idx + 1]
    for sep in ("，", " "):
        idx = window.rfind(sep)
        if idx >= 88:
            return window[:idx].rstrip("，； ") + "…"
    return window.rstrip() + "…"


def extract_clean_description(md_text: str, title: str, rel_posix: str) -> str:
    """Produce a clean, non-empty summary shared by meta description, OG, and JSON-LD."""
    curated = CURATED_DESCRIPTIONS.get(rel_posix, "").strip()
    if curated:
        return curated

    no_code = FENCE_RE.sub("\n", md_text)
    candidates: list[str] = []
    paragraph_lines: list[str] = []

    def flush() -> None:
        if not paragraph_lines:
            return
        joined = " ".join(paragraph_lines)
        paragraph_lines.clear()
        cleaned = clean_inline_markdown(joined)
        if not cleaned or len(cleaned) < 16:
            return
        if cleaned.startswith(("返回首页", "返回全书", "返回仓库", "返回第", "上一卷", "下一步")):
            return
        candidates.append(cleaned)

    for raw_line in no_code.splitlines():
        s = raw_line.strip()
        if not s:
            flush()
            continue
        if (
            s.startswith(("#", "|", "<", "---", "***", "```"))
            or re.match(r"^>\s*\[!", s)
            or re.match(r"^\[返回", s)
            or re.match(r"^(?:上一卷|下一步|继续阅读)[：:]", s)
        ):
            flush()
            continue
        if s.startswith(">"):
            s = s.lstrip("> ").strip()
            if not s:
                continue
        if re.match(r"^[-*+]\s+", s):
            if candidates:
                break
            continue
        paragraph_lines.append(s)
    flush()

    picked = next((c for c in candidates if c.strip()), "")
    if picked:
        return trim_description(f"{picked}")

    return trim_description(
        f"{title} — 收录于程序员青戈开源维护的《{SITE_NAME}》（{SITE_CODE}），配套高清图鉴、零依赖可跑代码与面试追问，延伸实战见{MAIN_SITE_NAME}（{MAIN_SITE_DOMAIN}）。"
    )


def extract_plain_text(md_text: str) -> str:
    """Extract full searchable plain text for client-side Chinese full-text search."""
    no_code = FENCE_RE.sub(" ", md_text)
    cleaned_lines: list[str] = []
    for raw_line in no_code.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        # Drop Markdown table delimiter rows like | :--- | :---: |
        if re.match(r"^\|?[\s:-]+(?:\|[\s:-]+)+\|?$", s):
            continue
        # Strip leading heading hashes and blockquote markers
        s = re.sub(r"^#{1,6}\s+", "", s)
        s = re.sub(r"^>+\s*(?:\[![A-Z]+\]\s*)?", "", s)
        # Replace Markdown table pipes with natural spacing
        if "|" in s:
            s = s.replace("|", " ")
        cleaned_lines.append(s)
    return clean_inline_markdown(" ".join(cleaned_lines))


def slugify_heading(text: str, used: set[str]) -> str:
    """Create readable, stable HTML anchor IDs supporting Chinese and ASCII headings."""
    plain = clean_inline_markdown(text)
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", plain.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug) or "section"
    candidate = slug
    counter = 2
    while candidate in used:
        candidate = f"{slug}-{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def render_inline_math_expr(expr: str) -> str:
    """Convert lightweight LaTeX inline math expressions to clean offline semantic HTML."""
    raw_expr = html.unescape(expr.strip())
    out = html.escape(raw_expr, quote=False)
    for latex_cmd, entity in sorted(MATH_SYMBOL_MAP.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(latex_cmd, entity)
    # Handle braced subscripts/superscripts: Q_{i+1}, x^{2}
    out = re.sub(r"_\{([^{}]+)\}", r"<sub>\1</sub>", out)
    out = re.sub(r"\^\{([^{}]+)\}", r"<sup>\1</sup>", out)
    # Handle single-char subscripts/superscripts: Q_i, x^2
    out = re.sub(r"_([A-Za-z0-9])", r"<sub>\1</sub>", out)
    out = re.sub(r"\^([A-Za-z0-9])", r"<sup>\1</sup>", out)

    # Italicize standalone single Latin variable names outside HTML tags/entities
    parts = re.split(r"(<[^>]+>|&[a-zA-Z]+;)", out)
    for idx in range(0, len(parts), 2):
        parts[idx] = re.sub(r"\b([A-Za-z])\b", r"<i>\1</i>", parts[idx])
    return f'<span class="math-inline">{"".join(parts)}</span>'


def replace_inline_math_in_text(text: str) -> str:
    """Replace valid inline $...$ math expressions while ignoring currency values."""
    if "$" not in text:
        return text

    def _sub(match: re.Match[str]) -> str:
        inner = match.group(1)
        unescaped = html.unescape(inner)
        if CJK_RE.search(unescaped) or PURE_NUMBER_RE.match(unescaped):
            return match.group(0)
        if not MATH_SIGNAL_RE.search(unescaped) and not re.search(r"[<>]", unescaped):
            return match.group(0)
        return render_inline_math_expr(unescaped)

    return INLINE_MATH_RE.sub(_sub, text)


ALERT_OPEN_RE = re.compile(
    r"<blockquote>\s*<p>\s*\[!(TIP|NOTE|IMPORTANT|WARNING|CAUTION)\]\s*(?:<br\s*/?>|\r?\n)?\s*",
    re.I,
)
BLOCKQUOTE_TOKEN_RE = re.compile(r"</?blockquote\b[^>]*>", re.I)


def transform_github_alerts(raw_html: str) -> str:
    """Convert GitHub-style > [!TIP]/[NOTE]/[WARNING] blockquotes with balanced nesting."""
    out: list[str] = []
    pos = 0
    while True:
        m = ALERT_OPEN_RE.search(raw_html, pos)
        if not m:
            out.append(raw_html[pos:])
            break
        # Walk balanced <blockquote> ... </blockquote> from m.start()
        depth = 0
        end_pos = -1
        close_start = -1
        for tok in BLOCKQUOTE_TOKEN_RE.finditer(raw_html, m.start()):
            if tok.group(0).lower().startswith("</"):
                depth -= 1
                if depth == 0:
                    close_start = tok.start()
                    end_pos = tok.end()
                    break
            else:
                depth += 1
        if end_pos == -1:
            out.append(raw_html[pos:])
            break

        out.append(raw_html[pos : m.start()])
        kind = m.group(1).upper()
        body = raw_html[m.end() : close_start].strip()
        label, css_kind = ALERT_LABELS.get(kind, (kind, "note"))
        if body.startswith("</p>"):
            inner = body[len("</p>") :].lstrip()
        else:
            inner = f"<p>{body}"
        icon_svg = ALERT_ICONS.get(css_kind, ALERT_ICONS["note"])
        out.append(
            f'<aside class="atlas-callout atlas-callout-{css_kind}" role="note">'
            f'<div class="atlas-callout-title">{icon_svg}<span>{html.escape(label)}</span></div>'
            f"{inner}"
            f"</aside>"
        )
        pos = end_pos
    return "".join(out)


def resolve_relative_repo_path(target: str, current_md_rel: str) -> tuple[str, str]:
    """Resolve a relative href/src against current_md_rel, returning (repo_rel_posix, decoded_fragment)."""
    fragment = ""
    path_only = target
    if "#" in path_only:
        path_only, raw_fragment = path_only.split("#", 1)
        fragment = urllib.parse.unquote(raw_fragment)
    if "?" in path_only:
        path_only = path_only.split("?", 1)[0]
    path_only = urllib.parse.unquote(path_only)
    if path_only.startswith("/"):
        norm = posixpath.normpath(path_only.lstrip("/"))
    else:
        base_dir = posixpath.dirname(current_md_rel)
        norm = posixpath.normpath(posixpath.join(base_dir, path_only))
    if norm == ".":
        norm = ""
    return norm, fragment


class ArticleHTMLRewriter(HTMLParser):
    """Rewrite links, images, heading anchors, inline math, and responsive tables safely."""

    def __init__(
        self,
        *,
        current_md_rel: str,
        base_path: str,
        base_url: str,
    ) -> None:
        super().__init__(convert_charrefs=False)
        self.current_md_rel = current_md_rel
        self.base_path = base_path
        self.base_url = base_url
        self.out: list[str] = []
        self.toc: list[TocItem] = []
        self._used_ids: set[str] = set()
        self._code_depth = 0
        self._anchor_depth = 0
        self._heading_level: int | None = None
        self._heading_buf: list[str] = []
        self._heading_plain: list[str] = []
        self._heading_attrs: list[tuple[str, str | None]] = []
        self._seen_hero_img = False
        self._text_buf: list[str] = []

    def _flush_text(self) -> None:
        if not self._text_buf:
            return
        combined = "".join(self._text_buf)
        self._text_buf.clear()
        if self._code_depth == 0:
            combined = replace_inline_math_in_text(combined)
        self._emit(combined)

    def _emit(self, chunk: str) -> None:
        if self._heading_level is not None:
            self._heading_buf.append(chunk)
        else:
            self.out.append(chunk)

    def _rewrite_href(self, raw_href: str) -> tuple[str, bool]:
        href = raw_href.strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            return href, False
        if href.startswith(("http://", "https://")):
            # Normalize legacy Docsify UTM medium and self-origin home link
            cleaned = href.replace("utm_medium=docsify", "utm_medium=atlas_site")
            if cleaned.rstrip("/") in (
                self.base_url.rstrip("/"),
                "https://xqnode.github.io/ai-agent-atlas",
                "https://atlas.codenice.cn",
            ):
                return href_for_route("/", self.base_path), False
            return cleaned, True

        rel_posix, fragment = resolve_relative_repo_path(href, self.current_md_rel)
        suffix = posixpath.splitext(rel_posix)[1].lower()
        if suffix == ".md":
            url = href_for_route(md_rel_to_route(rel_posix), self.base_path)
            if fragment:
                url = f"{url}#{urllib.parse.quote(fragment, safe='-_.~')}"
            return url, False
        if rel_posix == "llms.txt":
            return href_for_asset("llms.txt", self.base_path), False
        if suffix in CODE_LINK_EXTS or rel_posix in ("LICENSE", ".env.example"):
            return f"{REPO_BLOB_BASE}{rel_posix}", True
        if suffix in IMAGE_EXTS:
            return href_for_asset(rel_posix, self.base_path), False
        return href, False

    def _rewrite_img_attrs(self, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        attr_map: dict[str, str | None] = dict(attrs)
        raw_src = (attr_map.get("src") or "").strip()
        is_external = raw_src.startswith(("http://", "https://", "data:"))
        is_badge = any(tok in raw_src for tok in ("img.shields.io", "codenice.svg", "favicon.svg", "star-history.com"))
        is_banner = raw_src.endswith("assets/banner.png") and not self._seen_hero_img

        if raw_src and not is_external and not raw_src.startswith("/"):
            rel_posix, _ = resolve_relative_repo_path(raw_src, self.current_md_rel)
            attr_map["src"] = href_for_asset(rel_posix, self.base_path)

        if is_banner:
            self._seen_hero_img = True
            attr_map.setdefault("loading", "eager")
            attr_map.setdefault("fetchpriority", "high")
        else:
            attr_map.setdefault("loading", "lazy")
        attr_map.setdefault("decoding", "async")

        if not is_badge and not is_banner and self._anchor_depth == 0:
            attr_map["data-zoomable"] = "true"

        return list(attr_map.items())

    def _format_tag(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool = False) -> str:
        rendered_attrs: list[str] = []
        for k, v in attrs:
            if v is None:
                rendered_attrs.append(k)
            else:
                rendered_attrs.append(f'{k}="{html.escape(v, quote=True)}"')
        attr_str = (" " + " ".join(rendered_attrs)) if rendered_attrs else ""
        if self_closing and tag not in VOID_HTML_TAGS:
            return f"<{tag}{attr_str} />"
        return f"<{tag}{attr_str}>"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_text()
        low = tag.lower()
        if low in ("pre", "code", "script", "style"):
            self._code_depth += 1

        if low in ("h2", "h3") and self._heading_level is None:
            self._heading_level = int(low[1])
            self._heading_buf = []
            self._heading_plain = []
            self._heading_attrs = list(attrs)
            return

        if low == "table":
            self._emit('<div class="table-wrap">')

        if low == "a":
            self._anchor_depth += 1
            attr_map = dict(attrs)
            raw_href = attr_map.get("href")
            if raw_href is not None:
                new_href, is_ext = self._rewrite_href(raw_href)
                attr_map["href"] = new_href
                if is_ext:
                    attr_map.setdefault("target", "_blank")
                    attr_map.setdefault("rel", "noopener")
            attrs = list(attr_map.items())
        elif low == "img":
            attrs = self._rewrite_img_attrs(attrs)

        self._emit(self._format_tag(low, attrs))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_text()
        low = tag.lower()
        if low == "img":
            attrs = self._rewrite_img_attrs(attrs)
        self._emit(self._format_tag(low, attrs, self_closing=True))

    def handle_endtag(self, tag: str) -> None:
        self._flush_text()
        low = tag.lower()
        if low in ("pre", "code", "script", "style"):
            self._code_depth = max(0, self._code_depth - 1)

        if self._heading_level is not None and low == f"h{self._heading_level}":
            level = self._heading_level
            inner_html = "".join(self._heading_buf)
            plain_text = WS_RE.sub(" ", "".join(self._heading_plain)).strip()
            attr_map = dict(self._heading_attrs)
            anchor_id = attr_map.get("id") or slugify_heading(plain_text, self._used_ids)
            attr_map["id"] = anchor_id
            self._heading_level = None
            self.toc.append(TocItem(level=level, anchor_id=anchor_id, text=plain_text))
            encoded_id = urllib.parse.quote(anchor_id, safe="-_.~")
            open_tag = self._format_tag(f"h{level}", list(attr_map.items()))
            self.out.append(
                f"{open_tag}{inner_html}"
                f'<a class="heading-anchor" href="#{encoded_id}" aria-label="复制或跳转本节锚点">#</a>'
                f"</h{level}>"
            )
            return

        if low == "a":
            self._anchor_depth = max(0, self._anchor_depth - 1)

        if low not in VOID_HTML_TAGS:
            self._emit(f"</{low}>")
        if low == "table":
            self._emit("</div>")

    def handle_data(self, data: str) -> None:
        if self._heading_level is not None:
            self._heading_plain.append(data)
        self._text_buf.append(data)

    def handle_entityref(self, name: str) -> None:
        token = f"&{name};"
        if self._heading_level is not None:
            self._heading_plain.append(html.unescape(token))
        self._text_buf.append(token)

    def handle_charref(self, name: str) -> None:
        token = f"&#{name};"
        if self._heading_level is not None:
            self._heading_plain.append(html.unescape(token))
        self._text_buf.append(token)

    def handle_comment(self, data: str) -> None:
        self._flush_text()
        self._emit(f"<!--{data}-->")

    def close(self) -> None:
        self._flush_text()
        super().close()


def _build_plate_html(
    img_html: str,
    caption_html: str,
    *,
    linked: bool = False,
) -> str:
    cls = "atlas-plate atlas-plate-linked" if linked else "atlas-plate"
    zoom_cue = (
        ""
        if linked
        else f'<span class="atlas-plate-zoom" aria-hidden="true">{ICON_ZOOM_IN}</span>'
    )
    cap_block = (
        f'<figcaption class="atlas-plate-caption">{caption_html}</figcaption>'
        if caption_html.strip()
        else ""
    )
    return (
        f'<figure class="{cls}">'
        f'<div class="atlas-plate-stage">{img_html}{zoom_cue}</div>'
        f"{cap_block}"
        f"</figure>"
    )


def mark_gallery_tables(article_html: str) -> str:
    """Transform pure image-grid tables into responsive exhibition plate galleries."""

    def _classify(match: re.Match[str]) -> str:
        inner = match.group(1)
        tds = re.findall(r"<td\b[^>]*>([\s\S]*?)</td>", inner, re.I)
        img_count = len(re.findall(r"<img\b", inner, re.I))
        if len(tds) < 2 or img_count < len(tds):
            return match.group(0)

        ths = re.findall(r"<th\b[^>]*>([\s\S]*?)</th>", inner, re.I)
        # Case 1: Markdown gallery table with matching <th> titles and <td> image cells
        if ths and len(ths) == len(tds):
            cols = min(max(len(ths), 2), 4)
            plates = [
                _build_plate_html(
                    td_html.strip(),
                    th_html.strip(),
                    linked=bool(re.search(r"<a\b", td_html, re.I)),
                )
                for th_html, td_html in zip(ths, tds)
            ]
            return f'<div class="atlas-gallery atlas-gallery-cols-{cols}">{"".join(plates)}</div>'

        # Case 2: HTML preview table without <thead> (e.g. Home 4-card preview)
        if not ths:
            cols = min(max(len(tds), 2), 4)
            plates = []
            for td_html in tds:
                sub_m = re.search(r"<sub\b[^>]*>([\s\S]*?)</sub>", td_html, re.I)
                caption_html = sub_m.group(1).strip() if sub_m else ""
                media_html = re.sub(r"(?:<br\s*/?>\s*)*<sub\b[^>]*>[\s\S]*?</sub>", "", td_html, flags=re.I).strip()
                plates.append(
                    _build_plate_html(
                        media_html,
                        caption_html,
                        linked=bool(re.search(r"<a\b", media_html, re.I)),
                    )
                )
            return f'<div class="atlas-gallery atlas-gallery-cols-{cols} atlas-gallery-preview">{"".join(plates)}</div>'

        return f'<div class="table-wrap gallery-table">{inner}</div>'

    transformed = re.sub(
        r'<div class="table-wrap">(<table>[\s\S]*?</table>)</div>',
        _classify,
        article_html,
    )
    # Merge consecutive galleries with identical column count (e.g. 2-col pairs in diagrams/*)
    prev = None
    while prev != transformed:
        prev = transformed
        transformed = re.sub(
            r'(<div class="atlas-gallery atlas-gallery-cols-(\d+)">)([\s\S]*?)</div>\s*<div class="atlas-gallery atlas-gallery-cols-\2">',
            r"\1\3",
            transformed,
        )
    return transformed


def enhance_home_hero_html(article_html: str, *, base_path: str) -> str:
    """Refine GitHub-native README center block into an editorial monograph header without altering README.md."""
    hero_m = re.match(r'\s*<div\s+align="center">([\s\S]*?)</div>', article_html, re.I)
    if not hero_m:
        return article_html

    hero_inner = hero_m.group(1)
    h1_m = re.search(r"<h1\b[^>]*>[\s\S]*?</h1>", hero_inner, re.I)
    banner_m = re.search(r"<img\b[^>]*banner\.png[^>]*>", hero_inner, re.I)
    if not h1_m:
        return article_html

    home_href = href_for_route("/", base_path)
    paragraphs = re.findall(r"<p\b[^>]*>([\s\S]*?)</p>", hero_inner, re.I)

    tagline_html = ""
    lead_html = ""
    spec_items: list[str] = []
    action_links: list[tuple[str, str, str]] = []

    for para in paragraphs:
        if "img.shields.io" in para:
            # Convert GitHub shields.io badges into clean zero-network spec items preserving all links
            tokens = re.findall(
                r'<a\b([^>]*)>\s*<img\b([^>]*)>\s*</a>|<img\b([^>]*)>',
                para,
                re.I,
            )
            label_overrides = {
                "llms.txt": "AI 可读 · llms.txt",
                "Zero Heavy Dependencies": "零重依赖",
                "青戈AI小栈": f"延伸实战 · {MAIN_SITE_DOMAIN}",
            }
            for a_attrs, a_img_attrs, bare_img_attrs in tokens:
                img_attrs = a_img_attrs or bare_img_attrs
                alt_m = re.search(r'alt="([^"]+)"', img_attrs, re.I)
                label = html.unescape(alt_m.group(1)).strip() if alt_m else ""
                if not label:
                    continue
                display_label = label_overrides.get(label, label)
                if a_attrs:
                    href_m = re.search(r'href="([^"]+)"', a_attrs, re.I)
                    href = html.unescape(href_m.group(1)) if href_m else ""
                    # Skip redundant self-link on the reading site itself
                    if href == home_href or label == "在线阅读站":
                        continue
                    ext = ' target="_blank" rel="noopener"' if 'target="_blank"' in a_attrs else ""
                    ext_icon = ICON_EXTERNAL if ext else ""
                    spec_items.append(
                        f'<a class="atlas-spec-item atlas-spec-link" href="{html.escape(href, quote=True)}"{ext}>'
                        f"{html.escape(display_label)}{ext_icon}</a>"
                    )
                else:
                    spec_items.append(
                        f'<span class="atlas-spec-item">{html.escape(display_label)}</span>'
                    )
            continue

        # Detect quick-link bar (contains multiple links separated by middle dots)
        links = re.findall(r'<a\b([^>]*)>([\s\S]*?)</a>', para, re.I)
        if len(links) >= 3 and "·" in para:
            for a_attrs, text in links:
                href_m = re.search(r'href="([^"]+)"', a_attrs, re.I)
                href = html.unescape(href_m.group(1)) if href_m else ""
                clean_lbl = clean_inline_markdown(text)
                if href == home_href or clean_lbl == "在线阅读站":
                    continue
                # Keep llms.txt cleanly in the spec strip to avoid duplicating it in primary actions
                if clean_lbl.lower() == "llms.txt":
                    continue
                action_links.append((href, a_attrs, clean_lbl))
            continue

        if not tagline_html and "<strong>" in para and len(clean_inline_markdown(para)) <= 80:
            tagline_html = para.strip()
        elif not lead_html:
            lead_html = para.strip()

    parts: list[str] = ['<header class="atlas-home-hero">']
    parts.append('<div class="atlas-home-masthead">')
    parts.append(h1_m.group(0))
    if tagline_html:
        parts.append(f'<p class="atlas-home-tagline">{tagline_html}</p>')
    if lead_html:
        parts.append(f'<p class="atlas-home-lead">{lead_html}</p>')

    if action_links:
        action_html_list: list[str] = []
        for idx, (href, a_attrs, clean_lbl) in enumerate(action_links):
            ext = ' target="_blank" rel="noopener"' if 'target="_blank"' in a_attrs else ""
            cls = "atlas-hero-action primary" if idx == 0 else "atlas-hero-action"
            arrow = ICON_ARROW_RIGHT if idx == 0 else ""
            action_html_list.append(
                f'<a class="{cls}" href="{html.escape(href, quote=True)}"{ext}>'
                f"<span>{html.escape(clean_lbl)}</span>{arrow}</a>"
            )
        parts.append(
            f'<nav class="atlas-home-actions" aria-label="核心阅读入口">{"".join(action_html_list)}</nav>'
        )

    if spec_items:
        parts.append(
            '<div class="atlas-spec-strip" aria-label="项目规格与开源链接">'
            + '<span class="atlas-spec-dot" aria-hidden="true"></span>'.join(spec_items)
            + "</div>"
        )
    parts.append("</div>")

    if banner_m:
        parts.append(f'<figure class="atlas-home-plate">{banner_m.group(0)}</figure>')

    parts.append("</header>")

    rebuilt = "".join(parts) + article_html[hero_m.end() :]
    # Quietly tag bottom README signoff block so it harmonizes with the publication footer
    rebuilt = re.sub(
        r'<p\s+align="center">([\s\S]*?codenice\.svg[\s\S]*?)</p>',
        r'<div class="atlas-readme-signoff">\1</div>',
        rebuilt,
        flags=re.I,
    )
    return rebuilt


def _visual_text_units(html_fragment: str) -> float:
    """Estimate CJK-equivalent display width of an HTML fragment (CJK=1.0, ASCII=0.55)."""
    plain = clean_inline_markdown(html_fragment)
    units = 0.0
    for ch in plain:
        units += 1.0 if ord(ch) > 127 else 0.55
    return units


def _add_html_class(open_tag: str, cls_name: str) -> str:
    """Safely append a CSS class to an opening HTML tag like <td ...> or <th ...>."""
    if re.search(r'\bclass="([^"]*)"', open_tag, re.I):
        return re.sub(
            r'\bclass="([^"]*)"',
            lambda m: f'class="{m.group(1)} {cls_name}"' if cls_name not in m.group(1).split() else m.group(0),
            open_tag,
            count=1,
            flags=re.I,
        )
    return open_tag[:-1] + f' class="{cls_name}">'


def enhance_data_tables(article_html: str) -> str:
    """Annotate Markdown data tables with semantic column-width classes to prevent crushed columns."""

    def _process_table(match: re.Match[str]) -> str:
        table_html = match.group(1)
        thead_m = re.search(r"<thead\b[^>]*>([\s\S]*?)</thead>", table_html, re.I)
        tbody_m = re.search(r"<tbody\b[^>]*>([\s\S]*?)</tbody>", table_html, re.I)
        if not thead_m or not tbody_m:
            return match.group(0)

        th_matches = list(re.finditer(r"(<th\b[^>]*>)([\s\S]*?)(</th>)", thead_m.group(1), re.I))
        num_cols = len(th_matches)
        if num_cols < 2:
            return match.group(0)

        th_units = [_visual_text_units(m.group(2)) for m in th_matches]
        row_matches = list(re.finditer(r"<tr\b[^>]*>([\s\S]*?)</tr>", tbody_m.group(1), re.I))
        if not row_matches:
            return match.group(0)

        max_td_units = [0.0] * num_cols
        for rm in row_matches:
            tds = re.findall(r"<td\b[^>]*>([\s\S]*?)</td>", rm.group(1), re.I)
            for idx, td_inner in enumerate(tds[:num_cols]):
                u = _visual_text_units(td_inner)
                if u > max_td_units[idx]:
                    max_td_units[idx] = u

        # Classify compact columns while preserving >= 55% width for long prose columns
        has_long_col = any(u > 12.0 for u in max_td_units)
        col_classes: list[str] = [""] * num_cols
        budget_units = 0.0
        max_compact_budget = 24.0 if num_cols <= 4 else 20.0
        # Prioritize tightest columns first (e.g. action links, counts, statuses, short durations)
        candidates = sorted(range(num_cols), key=lambda i: max(th_units[i], max_td_units[i]))
        for idx in candidates:
            if not has_long_col:
                break
            col_max = max(th_units[idx], max_td_units[idx])
            if th_units[idx] <= 6.5 and max_td_units[idx] <= 6.5 and budget_units + col_max <= max_compact_budget:
                col_classes[idx] = "col-tight"
                budget_units += max(col_max, 3.0)
            elif (
                th_units[idx] <= 8.5
                and max_td_units[idx] <= 11.5
                and num_cols <= 4
                and budget_units + col_max <= max_compact_budget
            ):
                col_classes[idx] = "col-label"
                budget_units += col_max

        # Rebuild thead with semantic classes
        col_idx = 0

        def _tag_th(m: re.Match[str]) -> str:
            nonlocal col_idx
            tag, inner, close = m.group(1), m.group(2), m.group(3)
            if col_idx < num_cols:
                if col_classes[col_idx]:
                    tag = _add_html_class(tag, col_classes[col_idx])
                elif th_units[col_idx] <= 6.5:
                    tag = _add_html_class(tag, "th-nowrap")
            col_idx += 1
            return f"{tag}{inner}{close}"

        new_thead = re.sub(r"(<th\b[^>]*>)([\s\S]*?)(</th>)", _tag_th, thead_m.group(0), flags=re.I)

        def _tag_tr(rm: re.Match[str]) -> str:
            td_idx = 0

            def _tag_td(m: re.Match[str]) -> str:
                nonlocal td_idx
                tag, inner, close = m.group(1), m.group(2), m.group(3)
                if td_idx < num_cols and col_classes[td_idx]:
                    tag = _add_html_class(tag, col_classes[td_idx])
                td_idx += 1
                return f"{tag}{inner}{close}"

            return re.sub(r"(<td\b[^>]*>)([\s\S]*?)(</td>)", _tag_td, rm.group(0), flags=re.I)

        new_tbody = re.sub(r"<tr\b[^>]*>[\s\S]*?</tr>", _tag_tr, tbody_m.group(0), flags=re.I)

        rebuilt = (
            table_html[: thead_m.start()]
            + new_thead
            + table_html[thead_m.end() : tbody_m.start()]
            + new_tbody
            + table_html[tbody_m.end() :]
        )
        if num_cols >= 5:
            rebuilt = re.sub(
                r"<table\b[^>]*>",
                lambda m: _add_html_class(m.group(0), "atlas-table-dense"),
                rebuilt,
                count=1,
                flags=re.I,
            )
        return f'<div class="table-wrap">{rebuilt}</div>'

    return re.sub(
        r'<div class="table-wrap">(<table>[\s\S]*?</table>)</div>',
        _process_table,
        article_html,
    )


def enhance_article_chrome(article_html: str, *, is_home: bool, base_path: str) -> str:
    """Apply subtle editorial wrappers to data tables, chapter meta link rows, and standalone figures."""
    out = enhance_data_tables(article_html)
    if is_home:
        out = enhance_home_hero_html(out, base_path=base_path)
    else:
        # Style chapter/gallery top utility nav line ("返回... · ...") directly after <h1>
        def _clean_meta_links(match: re.Match[str]) -> str:
            h1_end = match.group(1)
            inner = match.group(2)
            link_count = len(re.findall(r"<a\b", inner, re.I))
            cleaned = re.sub(r"</a>\s*[·•|]\s*<a\b", "</a><a", inner)
            cleaned = re.sub(r"^\s*[·•|]\s*|\s*[·•|]\s*$", "", cleaned)
            cls = "atlas-doc-meta-links is-single" if link_count == 1 else "atlas-doc-meta-links"
            return f'{h1_end}<nav class="{cls}" aria-label="本页关联入口">{cleaned}</nav>'

        out = re.sub(
            r"(</h1>\s*)<p>(\s*<a\b[^>]*>返回[\s\S]*?)</p>",
            _clean_meta_links,
            out,
            count=1,
            flags=re.I,
        )
        # Style bottom continuation line ("继续阅读：..." or "上一卷：...")
        out = re.sub(
            r"<p>((?:继续阅读|上一卷)[：:][\s\S]*?)</p>",
            r'<p class="atlas-continue-links">\1</p>',
            out,
            flags=re.I,
        )
        # Frame standalone centered zoomable diagrams cleanly
        out = re.sub(
            r'<p\s+align="center">\s*(<img\b[^>]*data-zoomable="true"[^>]*>)\s*</p>',
            lambda m: (
                '<figure class="atlas-figure">'
                f'<div class="atlas-figure-stage">{m.group(1)}'
                f'<span class="atlas-plate-zoom" aria-hidden="true">{ICON_ZOOM_IN}</span>'
                "</div></figure>"
            ),
            out,
            flags=re.I,
        )
    return out


def transform_task_lists(article_html: str) -> str:
    """Render compact and loose GFM '- [ ]' / '- [x]' list items as clean read-only checkboxes."""

    def _sub(match: re.Match[str]) -> str:
        p_open = match.group(1) or ""
        checked = match.group(2).lower() == "x"
        attr = ' checked="checked"' if checked else ""
        return f'<li class="task-list-item">{p_open}<input class="task-checkbox" type="checkbox" disabled="disabled"{attr} /> '

    return re.sub(r"<li>\s*(<p>)?\[([ xX])\]\s+", _sub, article_html)


def rewrite_article_html(
    raw_html: str,
    *,
    current_md_rel: str,
    base_path: str,
    base_url: str,
) -> tuple[str, list[TocItem]]:
    """Apply alerts, link/image rewrites, heading anchors, inline math, task lists, and gallery table styles."""
    with_alerts = transform_github_alerts(raw_html)
    rewriter = ArticleHTMLRewriter(
        current_md_rel=current_md_rel,
        base_path=base_path,
        base_url=base_url,
    )
    rewriter.feed(with_alerts)
    rewriter.close()
    final_html = mark_gallery_tables(transform_task_lists("".join(rewriter.out)))
    final_html = enhance_article_chrome(
        final_html,
        is_home=(current_md_rel == "README.md"),
        base_path=base_path,
    )
    return final_html, rewriter.toc


def _load_markdown_renderer() -> tuple[Any, Any, Any]:
    try:
        from markdown_it import MarkdownIt
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import TextLexer, get_lexer_by_name
    except ImportError as exc:
        raise RuntimeError(
            "构建静态站需要 markdown-it-py 与 Pygments，请先安装：pip install -r site/requirements.txt"
        ) from exc

    lang_aliases = {
        "py": "python",
        "sh": "bash",
        "shell": "bash",
        "zsh": "bash",
        "ps1": "powershell",
        "pwsh": "powershell",
        "yml": "yaml",
        "txt": "text",
        "plaintext": "text",
    }
    formatter = HtmlFormatter(nowrap=True, classprefix="tok-")

    def _highlight_code(code: str, lang: str) -> str:
        norm = lang_aliases.get(lang.strip().lower(), lang.strip().lower())
        if not norm or norm == "text":
            lexer = TextLexer()
        else:
            try:
                lexer = get_lexer_by_name(norm)
            except Exception:
                lexer = TextLexer()
        return highlight(code, lexer, formatter)

    md = MarkdownIt("commonmark", {"html": True, "typographer": False}).enable(["table", "strikethrough"])
    return md, _highlight_code, lang_aliases


def render_markdown_to_html(
    md_text: str,
    *,
    md_engine: Any,
    highlight_fn: Any,
) -> tuple[str, bool]:
    """Render Markdown to HTML with Pygments syntax highlighting and Mermaid detection."""
    has_mermaid = False

    def fence_rule(slf: Any, tokens: Any, idx: int, options: Any, env: Any) -> str:
        nonlocal has_mermaid
        token = tokens[idx]
        info_parts = (token.info or "").split()
        info = info_parts[0].lower() if info_parts else ""
        content = token.content
        copy_btn_inner = f'{ICON_COPY}{ICON_CHECK}<span class="code-copy-text">复制</span>'
        if info == "mermaid":
            has_mermaid = True
            escaped = html.escape(content)
            return (
                '<div class="code-block mermaid-block" data-lang="mermaid">'
                '<div class="code-header">'
                '<span class="code-lang">mermaid</span>'
                f'<button class="code-copy" type="button" aria-label="复制 Mermaid 定义">{copy_btn_inner}</button>'
                "</div>"
                f'<pre class="mermaid"><code>{escaped}</code></pre>'
                "</div>\n"
            )
        highlighted = highlight_fn(content, info)
        lang_label = html.escape(info or "text")
        return (
            f'<div class="code-block" data-lang="{lang_label}">'
            f'<div class="code-header">'
            f'<span class="code-lang">{lang_label}</span>'
            f'<button class="code-copy" type="button" aria-label="复制代码">{copy_btn_inner}</button>'
            f"</div>"
            f"<pre><code>{highlighted}</code></pre>"
            f"</div>\n"
        )

    md_engine.add_render_rule("fence", fence_rule)
    return md_engine.render(md_text), has_mermaid


def parse_sidebar(sidebar_text: str, base_path: str) -> tuple[list[SidebarGroup], list[NavItem]]:
    """Parse _sidebar.md into structured groups and flat ordered navigation items."""
    groups: list[SidebarGroup] = []
    flat_items: list[NavItem] = []
    current_group: SidebarGroup | None = None

    for raw_line in sidebar_text.splitlines():
        if not raw_line.strip():
            continue
        link_match = SIDEBAR_LINK_RE.match(raw_line)
        if link_match:
            indent, label, target = link_match.groups()
            is_ext = target.startswith(("http://", "https://"))
            if is_ext:
                item = NavItem(label=label.strip(), href=target.strip(), route=None, external=True)
            else:
                route = md_rel_to_route(target.strip())
                item = NavItem(
                    label=label.strip(),
                    href=href_for_route(route, base_path),
                    route=route,
                    external=False,
                )
                flat_items.append(item)
            if len(indent) == 0:
                if not groups or groups[-1].title is not None:
                    groups.append(SidebarGroup(title=None, items=[]))
                groups[-1].items.append(item)
                current_group = None
            else:
                if current_group is None:
                    current_group = SidebarGroup(title="目录", items=[])
                    groups.append(current_group)
                current_group.items.append(item)
            continue

        group_match = SIDEBAR_GROUP_RE.match(raw_line)
        if group_match:
            current_group = SidebarGroup(title=group_match.group(1).strip(), items=[])
            groups.append(current_group)

    return groups, flat_items


def parse_navbar(navbar_text: str, base_path: str) -> list[NavItem]:
    """Parse _navbar.md into top navigation links."""
    items: list[NavItem] = []
    for raw_line in navbar_text.splitlines():
        m = NAVBAR_LINK_RE.match(raw_line.strip())
        if not m:
            continue
        label, target = m.group(1).strip(), m.group(2).strip()
        if target.startswith(("http://", "https://")):
            cleaned = target.replace("utm_medium=docsify", "utm_medium=atlas_site")
            items.append(NavItem(label=label, href=cleaned, route=None, external=True))
        else:
            route = md_rel_to_route(target)
            items.append(NavItem(label=label, href=href_for_route(route, base_path), route=route, external=False))
    return items


def collect_git_lastmods(root: Path = ROOT) -> dict[str, str]:
    """Return {rel_posix: 'YYYY-MM-DD'} from git history in a single git invocation."""
    mapping: dict[str, str] = {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", "--format=__DATE__%cs", "--name-only"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            current_date = ""
            for line in proc.stdout.splitlines():
                s = line.strip()
                if not s:
                    continue
                if s.startswith("__DATE__"):
                    current_date = s[len("__DATE__") :]
                elif current_date and s not in mapping:
                    mapping[s] = current_date
    except Exception:
        pass
    return mapping


def file_lastmod(path: Path, rel_posix: str, git_dates: dict[str, str]) -> str:
    if rel_posix in git_dates:
        return git_dates[rel_posix]
    mtime = path.stat().st_mtime
    return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d")


def infer_section_and_priority(rel_posix: str, sidebar_groups: list[SidebarGroup]) -> tuple[str, str, str]:
    """Return (section_name, sitemap_priority, schema_type)."""
    route = md_rel_to_route(rel_posix)
    if rel_posix == "README.md":
        return "首页总览", "1.0", "WebSite"
    if rel_posix in ("CHANGELOG.md", "CONTRIBUTING.md"):
        return "版本与协作", "0.5", "TechArticle"

    for grp in sidebar_groups:
        for item in grp.items:
            if item.route == route and grp.title:
                prio = "0.9" if (rel_posix.startswith(("book/", "interview/", "starters/", "snippets/")) and not rel_posix.endswith("README.md")) else "0.8"
                if rel_posix.startswith(("starters/", "snippets/")):
                    prio = "0.9"
                schema_type = "CollectionPage" if rel_posix.endswith("README.md") and rel_posix.startswith(("book/", "diagrams/")) else "TechArticle"
                return grp.title, prio, schema_type

    if rel_posix.startswith("diagrams/"):
        return "高清图鉴画廊", "0.8", "CollectionPage"
    if rel_posix.startswith("book/"):
        return "全书正文", "0.9", "TechArticle"
    return "全书目录", "0.8", "TechArticle"


def build_breadcrumbs(page: PageData, pages_by_route: dict[str, PageData], base_path: str) -> list[tuple[str, str]]:
    """Return [(label, href), ...] breadcrumb chain ending at current page."""
    if page.is_home:
        return []
    crumbs: list[tuple[str, str]] = [("首页", href_for_route("/", base_path))]
    parts = [p for p in page.route.strip("/").split("/") if p]
    accum = ""
    for part in parts[:-1]:
        accum = f"{accum.rstrip('/')}/{part}/"
        if accum in pages_by_route:
            parent = pages_by_route[accum]
            short_title = parent.title.split("（", 1)[0].split("：", 1)[0].split(" · ", 1)[0].strip()
            crumbs.append((short_title or parent.title, href_for_route(accum, base_path)))
    crumbs.append((page.title, href_for_route(page.route, base_path)))
    return crumbs


def build_json_ld(
    page: PageData,
    *,
    base_url: str,
    canonical_url: str,
    breadcrumbs: list[tuple[str, str]],
    origin: str,
) -> str:
    """Build structured JSON-LD @graph cleanly separating Person, Handbook WebSite, and Main WebSite."""
    author_id = f"{base_url}#author"
    site_id = f"{base_url}#website"
    main_site_id = f"https://{MAIN_SITE_DOMAIN}/#website"
    og_image = f"{base_url}assets/social-preview.png"

    graph: list[dict[str, Any]] = [
        {
            "@type": "Person",
            "@id": author_id,
            "name": AUTHOR_NAME,
            "url": AUTHOR_GITHUB_URL,
            "sameAs": [
                AUTHOR_GITHUB_URL,
                AUTHOR_BILIBILI_URL,
            ],
        },
        {
            "@type": "WebSite",
            "@id": main_site_id,
            "name": MAIN_SITE_NAME,
            "url": f"https://{MAIN_SITE_DOMAIN}/",
            "inLanguage": "zh-CN",
            "author": {"@id": author_id},
        },
        {
            "@type": "WebSite",
            "@id": site_id,
            "name": SITE_NAME,
            "alternateName": SITE_CODE,
            "url": base_url,
            "inLanguage": "zh-CN",
            "description": CURATED_DESCRIPTIONS["README.md"],
            "author": {"@id": author_id},
            "sameAs": [REPO_URL],
            "relatedLink": f"https://{MAIN_SITE_DOMAIN}/",
        },
    ]

    if not page.is_home:
        graph.append(
            {
                "@type": page.page_type,
                "headline": page.title,
                "name": page.title,
                "description": page.description,
                "url": canonical_url,
                "inLanguage": "zh-CN",
                "dateModified": page.lastmod,
                "image": og_image,
                "author": {"@id": author_id},
                "isPartOf": {"@id": site_id},
                "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_url},
                "keywords": [
                    "AI Agent",
                    SITE_CODE,
                    SITE_NAME,
                    AUTHOR_NAME,
                    MAIN_SITE_NAME,
                ],
            }
        )

    if len(breadcrumbs) >= 2:
        item_list = []
        for pos, (label, href) in enumerate(breadcrumbs, start=1):
            abs_item = urllib.parse.urljoin(origin + "/", href.lstrip("/"))
            item_list.append(
                {
                    "@type": "ListItem",
                    "position": pos,
                    "name": label,
                    "item": abs_item,
                }
            )
        graph.append(
            {
                "@type": "BreadcrumbList",
                "itemListElement": item_list,
            }
        )

    payload = {"@context": "https://schema.org", "@graph": graph}
    # Escape </script> defensively so JSON-LD can never break out of script tag
    return json.dumps(payload, ensure_ascii=False, indent=2).replace("</", "<\\/")


def build_docsify_redirect_script(base_path: str) -> str:
    """Inline script redirecting legacy Docsify '#/...' URLs to clean static routes."""
    bp_json = json.dumps(base_path)
    return (
        "<script>(function(){"
        "var h=location.hash||'';"
        "if(h.indexOf('#/')!==0)return;"
        "var raw=h.slice(2),qIdx=raw.indexOf('?'),id='';"
        "if(qIdx>=0){var qs=raw.slice(qIdx+1);raw=raw.slice(0,qIdx);"
        "var m=qs.match(/(?:^|&)id=([^&]+)/);if(m)id='#'+m[1];}"
        "raw=raw.replace(/^\\/+|\\/+$/g,'').replace(/\\.md$/i,'');"
        "var route='/';"
        "if(!raw||/^readme$/i.test(raw))route='/';"
        "else if(/^changelog$/i.test(raw))route='/changelog/';"
        "else if(/^contributing$/i.test(raw))route='/contributing/';"
        "else if(/\\/readme$/i.test(raw))route='/'+raw.replace(/\\/readme$/i,'')+'/';"
        "else route='/'+raw+'/';"
        f"var bp={bp_json};"
        "location.replace(bp+route+id);"
        "})();</script>"
    )


def render_sidebar_html(groups: list[SidebarGroup], current_route: str) -> str:
    chunks: list[str] = ['<ul class="sidebar-list">']
    for grp in groups:
        if grp.title is None:
            for item in grp.items:
                active = item.route == current_route
                cls = "sidebar-link active" if active else "sidebar-link"
                aria = ' aria-current="page"' if active else ""
                chunks.append(
                    f'<li class="sidebar-top-item">'
                    f'<a class="{cls}" href="{html.escape(item.href, quote=True)}"{aria}>{html.escape(item.label)}</a>'
                    f"</li>"
                )
        else:
            chunks.append('<li class="sidebar-group">')
            chunks.append(f'<p class="sidebar-group-title">{html.escape(grp.title)}</p>')
            chunks.append('<ul class="sidebar-sublist">')
            for item in grp.items:
                active = item.route == current_route
                cls = "sidebar-link active" if active else "sidebar-link"
                aria = ' aria-current="page"' if active else ""
                chunks.append(
                    f'<li><a class="{cls}" href="{html.escape(item.href, quote=True)}"{aria}>{html.escape(item.label)}</a></li>'
                )
            chunks.append("</ul></li>")
    chunks.append("</ul>")
    return "\n".join(chunks)


def render_topnav_html(items: list[NavItem], current_route: str) -> str:
    links: list[str] = []
    inserted_sep = False
    for item in items:
        if item.external and not inserted_sep and links:
            links.append('<span class="atlas-topnav-sep" aria-hidden="true"></span>')
            inserted_sep = True
        active = item.route is not None and item.route == current_route
        classes = []
        if active:
            classes.append("active")
        if item.external:
            classes.append("ext-link")
        cls = f' class="{" ".join(classes)}"' if classes else ""
        ext = ' target="_blank" rel="noopener"' if item.external else ""
        icon = ICON_EXTERNAL if item.external else ""
        links.append(
            f'<a href="{html.escape(item.href, quote=True)}"{cls}{ext}>'
            f"{html.escape(item.label)}{icon}</a>"
        )
    return "\n".join(links)


def render_toc_html(toc: list[TocItem]) -> str:
    if len(toc) < 2:
        return ""
    items = []
    for entry in toc:
        cls = "toc-l3" if entry.level >= 3 else "toc-l2"
        encoded = urllib.parse.quote(entry.anchor_id, safe="-_.~")
        items.append(
            f'<li><a class="{cls}" href="#{encoded}">{html.escape(entry.text)}</a></li>'
        )
    return (
        '<aside class="atlas-toc" aria-label="本页目录">'
        '<div class="atlas-toc-title">本页目录</div>'
        f'<ul class="atlas-toc-list">{"".join(items)}</ul>'
        "</aside>"
    )


def render_breadcrumbs_html(breadcrumbs: list[tuple[str, str]]) -> str:
    if len(breadcrumbs) < 2:
        return ""
    parts: list[str] = []
    for idx, (label, href) in enumerate(breadcrumbs):
        if idx > 0:
            parts.append('<span class="atlas-breadcrumb-sep" aria-hidden="true">/</span>')
        if idx == len(breadcrumbs) - 1:
            parts.append(f'<span class="atlas-breadcrumb-current">{html.escape(label)}</span>')
        else:
            parts.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>')
    return f'<nav class="atlas-breadcrumb" aria-label="面包屑导航">{"".join(parts)}</nav>'


def render_pager_html(prev_item: NavItem | None, next_item: NavItem | None) -> str:
    if not prev_item and not next_item:
        return ""
    cards: list[str] = []
    if prev_item:
        cards.append(
            f'<a class="atlas-pager-card prev" href="{html.escape(prev_item.href, quote=True)}">'
            f'<span class="atlas-pager-label">{ICON_ARROW_LEFT}<span>上一节</span></span>'
            f'<span class="atlas-pager-title">{html.escape(prev_item.label)}</span>'
            f"</a>"
        )
    if next_item:
        cards.append(
            f'<a class="atlas-pager-card next" href="{html.escape(next_item.href, quote=True)}">'
            f'<span class="atlas-pager-label"><span>下一节</span>{ICON_ARROW_RIGHT}</span>'
            f'<span class="atlas-pager-title">{html.escape(next_item.label)}</span>'
            f"</a>"
        )
    extra_cls = ""
    if prev_item and not next_item:
        extra_cls = " has-only-prev"
    elif next_item and not prev_item:
        extra_cls = " has-only-next"
    return f'<nav class="atlas-pager{extra_cls}" aria-label="章节翻页">{"".join(cards)}</nav>'


def render_footer_html(base_path: str) -> str:
    llms_href = href_for_asset("llms.txt", base_path)
    sitemap_href = href_for_asset("sitemap.xml", base_path)
    contrib_href = href_for_route("/contributing/", base_path)
    return (
        '<footer class="atlas-footer">'
        '<div class="atlas-footer-head">'
        f'<p class="atlas-footer-triad">《{SITE_NAME}》（<code>{SITE_CODE}</code>）'
        f'由 <strong>{AUTHOR_NAME}</strong> 开源维护，延伸企业级实战与在线面试题库见 '
        f'<a href="{MAIN_SITE_URL}" target="_blank" rel="noopener">{MAIN_SITE_NAME}（{MAIN_SITE_DOMAIN}）</a></p>'
        "</div>"
        '<nav class="atlas-footer-links" aria-label="页脚链接">'
        f'<a href="{REPO_URL}" target="_blank" rel="noopener">GitHub 源码仓</a>'
        f'<a href="{MAIN_SITE_URL}" target="_blank" rel="noopener">{MAIN_SITE_NAME}</a>'
        f'<a href="{AUTHOR_BILIBILI_URL}" target="_blank" rel="noopener">B 站主页（{AUTHOR_NAME}）</a>'
        f'<a href="{llms_href}">llms.txt</a>'
        f'<a href="{sitemap_href}">sitemap.xml</a>'
        f'<a href="{contrib_href}">参与贡献</a>'
        f'<a href="{REPO_BLOB_BASE}LICENSE" target="_blank" rel="noopener">MIT License</a>'
        "</nav>"
        f'<p class="atlas-footer-note">本开源手册正文与零依赖模板按 MIT 协议免费开放；'
        f'如需完整企业级前后端项目源码与按模块拆解的在线题库，请访问 {MAIN_SITE_NAME}（{MAIN_SITE_DOMAIN}）或关注微信公众号「{AUTHOR_NAME}」。</p>'
        "</footer>"
    )


def render_page_html(
    page: PageData,
    *,
    base_url: str,
    origin: str,
    base_path: str,
    sidebar_groups: list[SidebarGroup],
    topnav_items: list[NavItem],
    breadcrumbs: list[tuple[str, str]],
    prev_item: NavItem | None,
    next_item: NavItem | None,
    include_hash_redirect: bool = False,
    noindex: bool = False,
) -> str:
    """Assemble complete semantic HTML5 document with full SEO/GEO metadata."""
    canonical_url = (
        base_url if page.is_home else f"{origin}{href_for_route(page.route, base_path)}"
    )
    doc_title = (
        f"{SITE_NAME}（{SITE_CODE}）· {AUTHOR_NAME} · 实战架构、生产排障与面试"
        if page.is_home
        else f"{page.title} | {SITE_NAME}（{SITE_CODE}）"
    )
    og_type = "website" if page.is_home else "article"
    og_image = f"{base_url}assets/social-preview.png"
    robots_meta = "noindex, follow" if noindex else "index, follow, max-image-preview:large"
    json_ld = build_json_ld(
        page,
        base_url=base_url,
        canonical_url=canonical_url,
        breadcrumbs=breadcrumbs,
        origin=origin,
    )
    css_href = href_for_asset("assets/site.css", base_path)
    js_href = href_for_asset("assets/site.js", base_path)
    favicon_href = href_for_asset("assets/favicon.svg", base_path)
    home_href = href_for_route("/", base_path)
    hash_redirect = build_docsify_redirect_script(base_path) if include_hash_redirect else ""
    local_mermaid_script = (ROOT / "site" / "assets" / "mermaid.min.js").is_file()
    mermaid_snippet = (
        f'<script src="{html.escape(href_for_asset("assets/mermaid.min.js", base_path), quote=True)}" defer></script>'
        '<script>window.addEventListener("DOMContentLoaded",function(){'
        'if(window.mermaid){window.mermaid.initialize({startOnLoad:true,theme:"neutral"});}'
        "});</script>"
        if (page.has_mermaid and local_mermaid_script)
        else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN" data-base-path="{html.escape(base_path, quote=True)}">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <title>{html.escape(doc_title)}</title>
  <meta name="description" content="{html.escape(page.description, quote=True)}" />
  <meta name="keywords" content="AI Agent, {SITE_CODE}, {SITE_NAME}, {AUTHOR_NAME}, {MAIN_SITE_NAME}, Context Engineering, RAG, Memory, LangGraph, MCP, Eval Harness" />
  <meta name="author" content="{AUTHOR_NAME}" />
  <meta name="robots" content="{robots_meta}" />
  <meta name="google-site-verification" content="{GOOGLE_SITE_VERIFICATION}" />
  <meta name="msvalidate.01" content="{BING_SITE_VERIFICATION}" />
  <meta name="baidu-site-verification" content="{BAIDU_SITE_VERIFICATION}" />
  <meta name="color-scheme" content="light dark" />
  <meta name="theme-color" content="#164A3B" />
  <link rel="canonical" href="{html.escape(canonical_url, quote=True)}" />
  <link rel="icon" type="image/svg+xml" href="{html.escape(favicon_href, quote=True)}" />

  <meta property="og:type" content="{og_type}" />
  <meta property="og:locale" content="zh_CN" />
  <meta property="og:site_name" content="{SITE_NAME}（{SITE_CODE}）" />
  <meta property="og:url" content="{html.escape(canonical_url, quote=True)}" />
  <meta property="og:title" content="{html.escape(doc_title, quote=True)}" />
  <meta property="og:description" content="{html.escape(page.description, quote=True)}" />
  <meta property="og:image" content="{html.escape(og_image, quote=True)}" />
  <meta property="og:image:width" content="1280" />
  <meta property="og:image:height" content="640" />
  <meta property="og:image:alt" content="{SITE_NAME}（{SITE_CODE}）" />

  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{html.escape(doc_title, quote=True)}" />
  <meta name="twitter:description" content="{html.escape(page.description, quote=True)}" />
  <meta name="twitter:image" content="{html.escape(og_image, quote=True)}" />

  <script type="application/ld+json">
{json_ld}
  </script>
  {hash_redirect}
  <script>(function(){{try{{var t=localStorage.getItem("atlas-theme");if(t==="dark"||t==="light")document.documentElement.setAttribute("data-theme",t);}}catch(e){{}}}})();</script>
  <link rel="stylesheet" href="{html.escape(css_href, quote=True)}" />
</head>
<body class="{"atlas-is-home" if page.is_home else "atlas-is-doc"}">
  <a class="skip-link" href="#atlas-content">跳至正文</a>
  <header class="atlas-header">
    <div class="atlas-header-left">
      <button class="atlas-icon-btn" id="atlas-menu-toggle" type="button" aria-label="展开或收起目录侧边栏" aria-expanded="true">{ICON_MENU}</button>
      <a class="atlas-brand" href="{html.escape(home_href, quote=True)}">
        <img class="atlas-brand-logo" src="{html.escape(favicon_href, quote=True)}" alt="{SITE_NAME}" width="24" height="24" />
        <span class="atlas-brand-title">{SITE_NAME}</span>
        <span class="atlas-brand-slug">{SITE_CODE}</span>
      </a>
    </div>
    <div class="atlas-header-right">
      <nav class="atlas-topnav" aria-label="顶部导航">
        {render_topnav_html(topnav_items, page.route)}
      </nav>
      <button class="atlas-search-trigger" type="button" data-open-search aria-label="搜索全站内容">
        {ICON_SEARCH}
        <span class="atlas-search-label">搜索</span>
        <kbd class="atlas-kbd">/</kbd>
      </button>
      <button class="atlas-icon-btn" id="atlas-theme-toggle" type="button" aria-label="切换到深色主题" title="切换到深色主题">{ICON_MOON}{ICON_SUN}</button>
    </div>
  </header>

  <div class="atlas-shell">
    <aside class="atlas-sidebar" aria-label="全书目录导航">
      {render_sidebar_html(sidebar_groups, page.route)}
    </aside>
    <div class="atlas-sidebar-backdrop" id="atlas-sidebar-backdrop" aria-hidden="true"></div>

    <div class="atlas-main-wrap">
      <main class="atlas-main" id="atlas-content">
        {render_breadcrumbs_html(breadcrumbs)}
        <article class="atlas-article">
{page.article_html}
        </article>
        {render_pager_html(prev_item, next_item)}
        {render_footer_html(base_path)}
      </main>
      {render_toc_html(page.toc)}
    </div>
  </div>

  <div class="atlas-modal" id="atlas-search-modal" role="dialog" aria-modal="true" aria-label="全站搜索" aria-hidden="true">
    <div class="atlas-search-dialog">
      <div class="atlas-search-head">
        {ICON_SEARCH}
        <input class="atlas-search-input" id="atlas-search-input" type="search" placeholder="搜索章节、故障症状、14 套图鉴、面试 20 题…" autocomplete="off" />
        <button class="atlas-search-close" id="atlas-search-close" type="button" aria-label="关闭搜索">ESC</button>
      </div>
      <div class="atlas-search-results" id="atlas-search-results"></div>
      <div class="atlas-search-foot" aria-hidden="true">
        <span><kbd class="atlas-kbd">↑</kbd><kbd class="atlas-kbd">↓</kbd> 切换</span>
        <span><kbd class="atlas-kbd">Enter</kbd> 打开</span>
        <span><kbd class="atlas-kbd">ESC</kbd> 关闭</span>
      </div>
    </div>
  </div>

  <div class="atlas-lightbox" id="atlas-lightbox" role="dialog" aria-modal="true" aria-label="图片放大预览" aria-hidden="true">
    <div class="atlas-lightbox-top">
      <span class="atlas-lightbox-counter" id="atlas-lightbox-counter"></span>
      <span class="atlas-lightbox-caption" id="atlas-lightbox-caption"></span>
      <div class="atlas-lightbox-controls">
        <button class="atlas-lightbox-btn" id="atlas-lightbox-zoom" type="button" aria-label="切换原始尺寸放大">{ICON_ZOOM_IN}<span>放大</span></button>
        <button class="atlas-lightbox-btn icon-only" id="atlas-lightbox-close" type="button" aria-label="关闭预览">{ICON_CLOSE}</button>
      </div>
    </div>
    <div class="atlas-lightbox-stage" id="atlas-lightbox-stage">
      <button class="atlas-lightbox-nav prev" id="atlas-lightbox-prev" type="button" aria-label="上一张">{ICON_CHEVRON_LEFT}</button>
      <div class="atlas-lightbox-viewport" id="atlas-lightbox-viewport">
        <img class="atlas-lightbox-img" id="atlas-lightbox-img" alt="" />
      </div>
      <button class="atlas-lightbox-nav next" id="atlas-lightbox-next" type="button" aria-label="下一张">{ICON_CHEVRON_RIGHT}</button>
    </div>
    <div class="atlas-lightbox-hint" aria-hidden="true">点击图片可切换原图缩放 · 键盘 ← / → 翻页 · ESC 关闭</div>
  </div>

  <script src="{html.escape(js_href, quote=True)}" defer></script>
  {mermaid_snippet}
</body>
</html>
"""


def build_sitemap_xml(pages: list[PageData], *, base_url: str, origin: str, base_path: str) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for page in pages:
        loc = base_url if page.is_home else f"{origin}{href_for_route(page.route, base_path)}"
        lines.extend(
            [
                "  <url>",
                f"    <loc>{html.escape(loc)}</loc>",
                f"    <lastmod>{html.escape(page.lastmod)}</lastmod>",
                f"    <priority>{html.escape(page.priority)}</priority>",
                "  </url>",
            ]
        )
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


def build_robots_txt(base_url: str) -> str:
    return f"User-agent: *\nAllow: /\n\nSitemap: {base_url}sitemap.xml\n"


RESERVED_OUTPUT_FILES = {
    "index.html",
    "404.html",
    "sitemap.xml",
    "robots.txt",
    "search-index.json",
    "llms.txt",
    ".nojekyll",
    BUILD_MARKER_FILE,
}


def copy_static_assets(
    *,
    root: Path,
    out_dir: Path,
    origin: str,
    include_cname: bool,
) -> list[str]:
    """Copy site assets, diagram/chapter images, llms.txt, and site/public verification files."""
    copied_public: list[str] = []

    # 1. Core site CSS & JS
    site_assets_src = root / "site" / "assets"
    assets_dst = out_dir / "assets"
    assets_dst.mkdir(parents=True, exist_ok=True)
    for asset_file in site_assets_src.iterdir():
        if asset_file.is_file():
            shutil.copy2(asset_file, assets_dst / asset_file.name)

    # 2. Brand images under assets/ (skip source HTML generator templates)
    root_assets = root / "assets"
    if root_assets.is_dir():
        for p in root_assets.iterdir():
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                shutil.copy2(p, assets_dst / p.name)

    # 3. All diagram images and chapter assets
    for sub in ("diagrams", "book", "starters"):
        src_root = root / sub
        if not src_root.is_dir():
            continue
        for p in src_root.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
                continue
            rel = p.relative_to(root)
            dst = out_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)

    # 4. llms.txt & .nojekyll
    llms_src = root / "llms.txt"
    if llms_src.is_file():
        shutil.copy2(llms_src, out_dir / "llms.txt")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    # 5. site/public/* verification & domain files (verbatim, refusing reserved system collisions)
    public_src = root / "site" / "public"
    is_github_io = urllib.parse.urlsplit(origin).netloc.lower().endswith(".github.io")
    if public_src.is_dir():
        for p in sorted(public_src.iterdir()):
            if not p.is_file():
                continue
            if p.name in RESERVED_OUTPUT_FILES:
                raise ValueError(f"site/public/{p.name} 与站点保留输出文件冲突，禁止覆盖")
            if p.name == "CNAME" and (not include_cname or is_github_io):
                continue
            shutil.copy2(p, out_dir / p.name)
            copied_public.append(p.name)

    return copied_public


def compute_pager_map(
    pages: list[PageData],
    sidebar_flat: list[NavItem],
    base_path: str,
) -> dict[str, tuple[NavItem | None, NavItem | None]]:
    """Compute (prev, next) links for sidebar pages and individual diagram galleries."""
    pager: dict[str, tuple[NavItem | None, NavItem | None]] = {}
    for idx, item in enumerate(sidebar_flat):
        if item.route is None:
            continue
        prev_it = sidebar_flat[idx - 1] if idx > 0 else None
        next_it = sidebar_flat[idx + 1] if idx + 1 < len(sidebar_flat) else None
        pager[item.route] = (prev_it, next_it)

    # Provide smooth prev/next browsing across all 14 diagram galleries too
    gallery_pages = [
        p for p in pages if p.rel_posix.startswith("diagrams/") and p.rel_posix != "diagrams/README.md"
    ]
    gallery_items = [
        NavItem(label=p.title, href=href_for_route(p.route, base_path), route=p.route)
        for p in gallery_pages
    ]
    for idx, item in enumerate(gallery_items):
        if item.route is None or item.route in pager:
            continue
        prev_it = (
            gallery_items[idx - 1]
            if idx > 0
            else NavItem(label="全套高清图鉴总目录", href=href_for_route("/diagrams/", base_path), route="/diagrams/")
        )
        next_it = gallery_items[idx + 1] if idx + 1 < len(gallery_items) else None
        pager[item.route] = (prev_it, next_it)

    return pager


def validate_output_dir(target_dir: Path, root: Path) -> Path:
    """Refuse dangerous output targets (repo root, ancestors, source dirs, or unmarked non-empty dirs)."""
    resolved_target = target_dir.resolve()
    resolved_root = root.resolve()

    if resolved_target == resolved_root or resolved_target in resolved_root.parents:
        raise ValueError(f"禁止将仓库根目录或其祖先目录作为输出目录：{resolved_target}")
    if resolved_target.parent == resolved_target:
        raise ValueError(f"禁止将文件系统根目录作为输出目录：{resolved_target}")

    try:
        rel_parts = resolved_target.relative_to(resolved_root).parts
    except ValueError:
        rel_parts = ()

    if rel_parts and rel_parts[0] in PROTECTED_SOURCE_DIRS:
        raise ValueError(f"禁止将源码目录作为静态构建输出目录：{resolved_target}")

    if resolved_target.exists():
        if not resolved_target.is_dir():
            raise ValueError(f"输出路径已存在且不是目录：{resolved_target}")
        has_entries = any(resolved_target.iterdir())
        if has_entries and not (resolved_target / BUILD_MARKER_FILE).is_file():
            raise ValueError(
                f"输出目录非空且缺少构建标记文件 {BUILD_MARKER_FILE}，为防误删已中止：{resolved_target}"
            )

    return resolved_target


def build_site(
    *,
    root: Path = ROOT,
    out_dir: Path | None = None,
    base_url: str = DEFAULT_BASE_URL,
    include_cname: bool = True,
    run_audit: bool = False,
) -> dict[str, Any]:
    """Generate the complete multi-page static site in a staged directory and swap cleanly."""
    norm_base_url, origin, base_path = normalize_base_url(base_url)
    raw_target = out_dir if out_dir is not None else (root / "_site")
    target_dir = validate_output_dir(raw_target, root)

    # Load renderer dependencies before touching output directories
    md_engine, highlight_fn, _ = _load_markdown_renderer()
    sidebar_groups, sidebar_flat = parse_sidebar(
        (root / "_sidebar.md").read_text(encoding="utf-8"),
        base_path=base_path,
    )
    topnav_items = parse_navbar(
        (root / "_navbar.md").read_text(encoding="utf-8"),
        base_path=base_path,
    )
    git_dates = collect_git_lastmods(root)

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = target_dir.parent / f".{target_dir.name}.staging-{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    try:
        md_files = discover_content_markdown(root)
        pages: list[PageData] = []
        for md_path in md_files:
            rel_posix = md_path.relative_to(root).as_posix()
            raw_md = md_path.read_text(encoding="utf-8")
            route = md_rel_to_route(rel_posix)
            title = extract_title(raw_md, fallback=md_path.stem)
            description = extract_clean_description(raw_md, title, rel_posix)
            section, priority, schema_type = infer_section_and_priority(rel_posix, sidebar_groups)
            lastmod = file_lastmod(md_path, rel_posix, git_dates)

            raw_html, has_mermaid = render_markdown_to_html(
                raw_md,
                md_engine=md_engine,
                highlight_fn=highlight_fn,
            )
            article_html, toc = rewrite_article_html(
                raw_html,
                current_md_rel=rel_posix,
                base_path=base_path,
                base_url=norm_base_url,
            )
            pages.append(
                PageData(
                    rel_posix=rel_posix,
                    route=route,
                    title=title,
                    description=description,
                    section=section,
                    lastmod=lastmod,
                    priority=priority,
                    article_html=article_html,
                    toc=toc,
                    plain_text=extract_plain_text(raw_md),
                    has_mermaid=has_mermaid,
                    is_home=(rel_posix == "README.md"),
                    page_type=schema_type,
                )
            )

        pages_by_route = {p.route: p for p in pages}
        pager_map = compute_pager_map(pages, sidebar_flat, base_path)

        for page in pages:
            breadcrumbs = build_breadcrumbs(page, pages_by_route, base_path)
            prev_item, next_item = pager_map.get(page.route, (None, None))
            doc_html = render_page_html(
                page,
                base_url=norm_base_url,
                origin=origin,
                base_path=base_path,
                sidebar_groups=sidebar_groups,
                topnav_items=topnav_items,
                breadcrumbs=breadcrumbs,
                prev_item=prev_item,
                next_item=next_item,
                include_hash_redirect=page.is_home,
            )
            out_file = (
                stage_dir / "index.html"
                if page.is_home
                else stage_dir / page.route.strip("/") / "index.html"
            )
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(doc_html, encoding="utf-8", newline="\n")

        # 404 page with Docsify hash recovery and core entry links
        not_found_article = (
            '<div class="atlas-not-found">'
            '<div class="atlas-not-found-code">404</div>'
            "<h1>页面未找到或已迁移至新目录地址</h1>"
            f"<p>《{SITE_NAME}》（<code>{SITE_CODE}</code>）已全面升级为独立多页静态阅读站，可返回首页或直接站内搜索。</p>"
            '<div class="atlas-not-found-actions">'
            f'<a class="atlas-btn-primary" href="{html.escape(href_for_route("/", base_path), quote=True)}">返回首页总览</a>'
            f'<a class="atlas-btn-ghost" href="{html.escape(href_for_route("/book/", base_path), quote=True)}">全书 6 卷地图</a>'
            '<button class="atlas-btn-ghost" type="button" data-open-search>站内搜索</button>'
            "</div></div>"
        )
        not_found_page = PageData(
            rel_posix="404.md",
            route="/404.html",
            title="页面未找到",
            description=f"《{SITE_NAME}》（{SITE_CODE}）页面未找到，请返回首页或使用站内搜索定位章节与图鉴。",
            section="导航",
            lastmod=pages[0].lastmod if pages else "",
            priority="0.1",
            article_html=not_found_article,
        )
        (stage_dir / "404.html").write_text(
            render_page_html(
                not_found_page,
                base_url=norm_base_url,
                origin=origin,
                base_path=base_path,
                sidebar_groups=sidebar_groups,
                topnav_items=topnav_items,
                breadcrumbs=[],
                prev_item=None,
                next_item=None,
                include_hash_redirect=True,
                noindex=True,
            ),
            encoding="utf-8",
            newline="\n",
        )

        # Search index JSON
        search_records = [
            {
                "title": p.title,
                "section": p.section,
                "url": href_for_route(p.route, base_path),
                "headings": " ".join(item.text for item in p.toc),
                "description": p.description,
                "content": p.plain_text,
            }
            for p in pages
        ]
        (stage_dir / "search-index.json").write_text(
            json.dumps(search_records, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
            newline="\n",
        )

        # sitemap.xml & robots.txt
        (stage_dir / "sitemap.xml").write_text(
            build_sitemap_xml(pages, base_url=norm_base_url, origin=origin, base_path=base_path),
            encoding="utf-8",
            newline="\n",
        )
        (stage_dir / "robots.txt").write_text(
            build_robots_txt(norm_base_url),
            encoding="utf-8",
            newline="\n",
        )

        copied_public = copy_static_assets(
            root=root,
            out_dir=stage_dir,
            origin=origin,
            include_cname=include_cname,
        )
        (stage_dir / BUILD_MARKER_FILE).write_text("ai-agent-atlas static build output\n", encoding="utf-8")

        if run_audit:
            stage_errors = audit_site(
                stage_dir,
                base_url=norm_base_url,
                expected_routes=[p.route for p in pages],
                public_dir=root / "site" / "public",
                include_cname=include_cname,
            )
            if stage_errors:
                raise RuntimeError("构建后审计未通过：\n  - " + "\n  - ".join(stage_errors[:30]))

        if target_dir.exists():
            shutil.rmtree(target_dir)
        stage_dir.rename(target_dir)
    except Exception:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    return {
        "out_dir": str(target_dir),
        "base_url": norm_base_url,
        "page_count": len(pages),
        "routes": [p.route for p in pages],
        "copied_public": copied_public,
    }


class _AssetLinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []
        self.srcs: list[str] = []
        self.script_srcs: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        attr_map = dict(attrs)
        elem_id = attr_map.get("id")
        if elem_id:
            self.ids.add(elem_id)
        if low in ("a", "link") and attr_map.get("href"):
            self.hrefs.append(attr_map["href"] or "")
        if low in ("img", "script") and attr_map.get("src"):
            src = attr_map["src"] or ""
            self.srcs.append(src)
            if low == "script":
                self.script_srcs.append(src)


def audit_site(
    out_dir: Path,
    *,
    base_url: str = DEFAULT_BASE_URL,
    expected_routes: list[str] | None = None,
    public_dir: Path | None = None,
    include_cname: bool = True,
) -> list[str]:
    """Audit generated static site for SEO tags, URL set equality, anchors, zero external scripts, and zero dead links."""
    errors: list[str] = []
    norm_base_url, origin, base_path = normalize_base_url(base_url)

    def _resolve_local_path(url_path: str) -> Path | None:
        clean = url_path.split("#", 1)[0].split("?", 1)[0]
        if not clean:
            return None
        clean = urllib.parse.unquote(clean)
        if base_path and clean.startswith(base_path + "/"):
            clean = clean[len(base_path) :]
        elif base_path and clean == base_path:
            clean = "/"
        rel = clean.lstrip("/")
        if not rel:
            return out_dir / "index.html"
        direct = out_dir / rel
        if direct.is_file():
            return direct
        if (direct / "index.html").is_file():
            return direct / "index.html"
        return None

    def _html_file_to_route(html_file: Path) -> str:
        rel = html_file.relative_to(out_dir).as_posix()
        if rel == "index.html":
            return "/"
        if rel.endswith("/index.html"):
            return f"/{rel[:-len('/index.html')]}/"
        return f"/{rel}"

    public_html_names: set[str] = set()
    if public_dir and public_dir.is_dir():
        public_html_names = {
            p.name for p in public_dir.iterdir() if p.is_file() and p.suffix.lower() == ".html"
        }

    html_files = sorted(
        p
        for p in out_dir.rglob("*.html")
        if p.name != "404.html"
        and not (p.parent == out_dir and p.name in public_html_names)
    )
    if not html_files:
        errors.append("[空构建] 未生成任何正文 HTML 页面")
        return errors

    actual_routes = [_html_file_to_route(p) for p in html_files]
    actual_route_set = set(actual_routes)
    if expected_routes is not None:
        if len(expected_routes) != len(set(expected_routes)):
            errors.append("[预期路由存在重复]")
        if actual_route_set != set(expected_routes):
            missing = sorted(set(expected_routes) - actual_route_set)
            extra = sorted(actual_route_set - set(expected_routes))
            errors.append(f"[路由集合不一致] missing={missing[:5]}, extra={extra[:5]}")

    page_ids: dict[Path, set[str]] = {}
    pending_fragment_checks: list[tuple[str, Path, str, str]] = []
    canonicals: list[str] = []

    for html_file in html_files:
        rel = html_file.relative_to(out_dir).as_posix()
        route = _html_file_to_route(html_file)
        expected_canonical = norm_base_url if route == "/" else f"{origin}{href_for_route(route, base_path)}"
        text = html_file.read_text(encoding="utf-8")

        if not re.search(r"<title>[^<]+</title>", text):
            errors.append(f"[缺少 title] {rel}")
        desc_m = re.search(r'<meta\s+name="description"\s+content="([^"]+)"', text)
        if not desc_m or not desc_m.group(1).strip():
            errors.append(f"[缺少 description] {rel}")
        canon_m = re.search(r'<link\s+rel="canonical"\s+href="([^"]+)"', text)
        if not canon_m or canon_m.group(1) != expected_canonical:
            errors.append(
                f"[canonical 异常] {rel} -> actual={canon_m.group(1) if canon_m else None}, expected={expected_canonical}"
            )
        else:
            canonicals.append(canon_m.group(1))
        if '<meta property="og:image"' not in text:
            errors.append(f"[缺少 og:image] {rel}")
        if "<h1" not in text:
            errors.append(f"[缺少 h1] {rel}")

        # Verify JSON-LD parses cleanly
        ld_m = re.search(r'<script type="application/ld\+json">\s*([\s\S]*?)\s*</script>', text)
        if not ld_m:
            errors.append(f"[缺少 JSON-LD] {rel}")
        else:
            try:
                ld_obj = json.loads(ld_m.group(1))
                if "@graph" not in ld_obj:
                    errors.append(f"[JSON-LD 缺 @graph] {rel}")
            except json.JSONDecodeError as exc:
                errors.append(f"[JSON-LD 语法错] {rel}: {exc}")

        # Verify visible entity triad in HTML body
        body_m = re.search(r"<body[\s\S]*</body>", text)
        body_text = body_m.group(0) if body_m else text
        for token in (AUTHOR_NAME, SITE_CODE, MAIN_SITE_DOMAIN):
            if token not in body_text:
                errors.append(f"[缺少可见实体三元组 {token}] {rel}")

        collector = _AssetLinkCollector()
        collector.feed(text)
        page_ids[html_file.resolve()] = collector.ids

        # Enforce zero external runtime JS dependencies
        for script_src in collector.script_srcs:
            if script_src.startswith(("http://", "https://", "//")):
                errors.append(f"[禁止外部运行时脚本] {rel} -> {script_src}")

        for target in collector.hrefs:
            if not target or target.startswith(("http://", "https://", "mailto:", "javascript:", "data:")):
                continue
            if target.startswith("#"):
                frag = urllib.parse.unquote(target[1:])
                if frag:
                    pending_fragment_checks.append((rel, html_file.resolve(), frag, target))
                continue
            resolved = _resolve_local_path(target)
            if resolved is None:
                errors.append(f"[站内死链] {rel} -> {target}")
            elif "#" in target and resolved.suffix.lower() == ".html":
                frag = urllib.parse.unquote(target.split("#", 1)[1])
                if frag:
                    pending_fragment_checks.append((rel, resolved.resolve(), frag, target))

        for src in collector.srcs:
            if not src or src.startswith(("http://", "https://", "data:")):
                continue
            if _resolve_local_path(src) is None:
                errors.append(f"[站内缺资源] {rel} -> {src}")

    # Verify in-site heading/element #fragment targets exist
    for src_rel, target_html, frag, raw_target in pending_fragment_checks:
        known_ids = page_ids.get(target_html)
        if known_ids is not None and frag not in known_ids:
            errors.append(f"[站内失效锚点] {src_rel} -> {raw_target} (未找到 id={frag!r})")

    expected_abs_urls = {
        norm_base_url if route == "/" else f"{origin}{href_for_route(route, base_path)}"
        for route in actual_route_set
    }
    if len(canonicals) != len(set(canonicals)) or set(canonicals) != expected_abs_urls:
        errors.append("[canonical 集合与页面路由集合不一致或存在重复]")

    # Verify sitemap.xml exact URL set equality & zero duplicates
    sitemap_path = out_dir / "sitemap.xml"
    if not sitemap_path.is_file():
        errors.append("[缺失] sitemap.xml")
    else:
        try:
            sm_root = ET.fromstring(sitemap_path.read_text(encoding="utf-8"))
            locs = [
                elem.text.strip()
                for elem in sm_root.iter()
                if elem.tag.rsplit("}", 1)[-1] == "loc" and elem.text
            ]
            if len(locs) != len(set(locs)):
                errors.append("[sitemap.xml 存在重复 URL]")
            if set(locs) != expected_abs_urls:
                errors.append(f"[sitemap URL 集合与页面路由不一致] locs={len(locs)}, expected={len(expected_abs_urls)}")
        except ET.ParseError as exc:
            errors.append(f"[sitemap XML 错误] {exc}")

    # Verify robots.txt
    robots_path = out_dir / "robots.txt"
    if not robots_path.is_file():
        errors.append("[缺失] robots.txt")
    else:
        robots_text = robots_path.read_text(encoding="utf-8")
        if f"Sitemap: {norm_base_url}sitemap.xml" not in robots_text:
            errors.append("[robots.txt 缺少正确 Sitemap 指令]")

    # Verify search-index.json exact URL set equality & zero duplicates
    search_path = out_dir / "search-index.json"
    if not search_path.is_file():
        errors.append("[缺失] search-index.json")
    else:
        try:
            idx_data = json.loads(search_path.read_text(encoding="utf-8"))
            if not isinstance(idx_data, list):
                errors.append("[search-index.json 格式非法]")
            else:
                idx_urls = [item.get("url") for item in idx_data if isinstance(item, dict)]
                expected_rel_urls = {href_for_route(r, base_path) for r in actual_route_set}
                if len(idx_urls) != len(set(idx_urls)) or set(idx_urls) != expected_rel_urls:
                    errors.append("[search-index.json URL 集合与页面路由不一致或存在重复]")
        except json.JSONDecodeError as exc:
            errors.append(f"[search-index.json 语法错] {exc}")

    # Verify site/public verification files copied without BOM
    if public_dir and public_dir.is_dir():
        is_gh_io = urllib.parse.urlsplit(origin).netloc.lower().endswith(".github.io")
        for src in sorted(public_dir.iterdir()):
            if not src.is_file():
                continue
            if src.name == "CNAME" and (not include_cname or is_gh_io):
                continue
            dst = out_dir / src.name
            if not dst.is_file():
                errors.append(f"[缺失静态验证文件] {src.name}")
                continue
            raw_bytes = dst.read_bytes()
            if raw_bytes.startswith(b"\xef\xbb\xbf"):
                errors.append(f"[含 UTF-8 BOM] {src.name}")
            if raw_bytes != src.read_bytes():
                errors.append(f"[静态验证文件内容不一致] {src.name}")

    return errors


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Build static multi-page site for ai-agent-atlas.")
    parser.add_argument("--out", default="_site", help="Output directory (default: _site)")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("ATLAS_SITE_URL", DEFAULT_BASE_URL),
        help=f"Canonical base URL (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument("--no-cname", action="store_true", help="Do not emit CNAME file in output")
    parser.add_argument("--no-audit", action="store_true", help="Skip post-build HTML/SEO audit")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = (ROOT / out_path).resolve()

    include_cname = not args.no_cname
    try:
        summary = build_site(
            root=ROOT,
            out_dir=out_path,
            base_url=args.base_url,
            include_cname=include_cname,
            run_audit=not args.no_audit,
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(
        f"静态站构建完成：{summary['page_count']} 个页面 -> {out_path.name}/ "
        f"(base_url={summary['base_url']})"
    )
    if not args.no_audit:
        print("构建后全量审计通过（替换前已验）：SEO 标签、实体三元组、sitemap.xml、robots.txt、站内链接、锚点与静态图片 0 异常。")

    return 0


if __name__ == "__main__":
    sys.exit(main())
