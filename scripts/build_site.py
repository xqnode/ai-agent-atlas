#!/usr/bin/env python3
"""Zero-dependency Python build orchestrator and SEO/link/anchor auditor for ai-agent-atlas.

Delegates static SSG rendering to the independent VitePress shell under `site/`
(`node site/scripts/build.mjs`), while keeping root-repo Python 3.10+ tooling and
post-build SEO/GEO/link/anchor/entity-triad auditing 100% pure Python standard library.

Usage:
    python scripts/build_site.py --out _site
    python scripts/build_site.py --out _site --base-url https://atlas.codenice.cn/
    python scripts/build_site.py --out _site --base-url https://xqnode.github.io/ai-agent-atlas/ --no-cname
    python scripts/build_site.py --audit-only _site --base-url https://atlas.codenice.cn/
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://atlas.codenice.cn/"
REPO_URL = "https://github.com/xqnode/ai-agent-atlas"
SITE_NAME = "AI Agent 应用开发体系大全"
SITE_CODE = "ai-agent-atlas"
AUTHOR_NAME = "程序员青戈"
MAIN_SITE_NAME = "青戈AI小栈"
MAIN_SITE_DOMAIN = "ai.codenice.cn"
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
CONTENT_SUBDIRS = ("book", "diagrams", "starters", "snippets", "interview", "templates")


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


def discover_expected_routes(root: Path = ROOT) -> list[str]:
    """Return every expected clean route: all repo Markdown routes + all in-site snippet source routes."""
    routes: list[str] = [
        md_rel_to_route(p.relative_to(root).as_posix()) for p in discover_content_markdown(root)
    ]
    snippets_dir = root / "snippets"
    if snippets_dir.is_dir():
        for py in sorted(snippets_dir.glob("*.py")):
            routes.append(f"/snippets/{py.stem}/")
    return routes


def validate_output_dir(target_dir: Path, root: Path = ROOT) -> Path:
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


def vitepress_available(root: Path = ROOT) -> bool:
    """Return True when Node.js and site/node_modules/vitepress are installed locally."""
    node = shutil.which("node")
    vp = root / "site" / "node_modules" / "vitepress" / "bin" / "vitepress.js"
    return bool(node) and vp.is_file()


def build_site(
    *,
    root: Path = ROOT,
    out_dir: Path | None = None,
    base_url: str = DEFAULT_BASE_URL,
    include_cname: bool = True,
    run_audit: bool = False,
) -> dict[str, Any]:
    """Build the VitePress static site via `node site/scripts/build.mjs` and optionally audit it."""
    norm_base_url, _origin, _base_path = normalize_base_url(base_url)
    raw_target = out_dir if out_dir is not None else (root / "_site")
    target_dir = validate_output_dir(raw_target, root)

    node_bin = shutil.which("node")
    if not node_bin:
        raise RuntimeError("构建站点需要 Node.js（请先安装 Node.js 20+ 并执行 npm --prefix site ci）")
    build_script = root / "site" / "scripts" / "build.mjs"
    if not build_script.is_file():
        raise RuntimeError(f"缺少构建脚本：{build_script}")

    cmd = [
        node_bin,
        str(build_script),
        "--out",
        str(target_dir),
        "--base-url",
        norm_base_url,
    ]
    if not include_cname:
        cmd.append("--no-cname")

    proc = subprocess.run(
        cmd,
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"VitePress 站点构建失败（exit={proc.returncode}）：\n{detail}")

    expected_routes = discover_expected_routes(root)
    if run_audit:
        errors = audit_site(
            target_dir,
            base_url=norm_base_url,
            expected_routes=expected_routes,
            public_dir=root / "site" / "public",
            include_cname=include_cname,
        )
        if errors:
            raise RuntimeError("构建后审计未通过：\n  - " + "\n  - ".join(errors[:30]))

    return {
        "out_dir": str(target_dir),
        "base_url": norm_base_url,
        "page_count": len(expected_routes),
        "routes": expected_routes,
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
        if base_path:
            if clean.startswith("/"):
                if clean == base_path:
                    clean = "/"
                elif clean.startswith(base_path + "/"):
                    clean = clean[len(base_path) :]
                else:
                    return None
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
        expected_canonical = (
            norm_base_url if route == "/" else f"{origin}{href_for_route(route, base_path)}"
        )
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
        if 'property="og:image"' not in text:
            errors.append(f"[缺少 og:image] {rel}")
        if "<h1" not in text:
            errors.append(f"[缺少 h1] {rel}")

        # Verify webmaster meta verification tags on every content page
        for meta_name, expected_val in (
            ("google-site-verification", GOOGLE_SITE_VERIFICATION),
            ("msvalidate.01", BING_SITE_VERIFICATION),
            ("baidu-site-verification", BAIDU_SITE_VERIFICATION),
        ):
            if f'name="{meta_name}" content="{expected_val}"' not in text:
                errors.append(f"[缺少验证 meta {meta_name}] {rel}")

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

        # Verify Docsify legacy #/ redirect exists on home
        if route == "/" and 'indexOf("#/")' not in text and "indexOf('#/')" not in text:
            errors.append("[首页缺少 Docsify #/ 重定向脚本]")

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

    # Verify 404.html has noindex & Docsify #/ redirect
    page_404 = out_dir / "404.html"
    if not page_404.is_file():
        errors.append("[缺失] 404.html")
    else:
        text_404 = page_404.read_text(encoding="utf-8")
        if "noindex" not in text_404:
            errors.append("[404.html 缺少 noindex]")
        if 'indexOf("#/")' not in text_404 and "indexOf('#/')" not in text_404:
            errors.append("[404.html 缺少 Docsify #/ 重定向脚本]")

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

    # Verify sitemap.xml exact URL set equality, zero duplicates, and home first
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
                errors.append(
                    f"[sitemap URL 集合与页面路由不一致] locs={len(locs)}, expected={len(expected_abs_urls)}"
                )
            if locs and locs[0] != norm_base_url:
                errors.append(f"[sitemap.xml 首条非首页规范 URL] actual={locs[0]!r}")
        except ET.ParseError as exc:
            errors.append(f"[sitemap XML 错误] {exc}")

    # Verify robots.txt, llms.txt, .nojekyll
    robots_path = out_dir / "robots.txt"
    if not robots_path.is_file():
        errors.append("[缺失] robots.txt")
    elif f"Sitemap: {norm_base_url}sitemap.xml" not in robots_path.read_text(encoding="utf-8"):
        errors.append("[robots.txt 缺少正确 Sitemap 指令]")

    if not (out_dir / "llms.txt").is_file():
        errors.append("[缺失] llms.txt")
    if not (out_dir / ".nojekyll").is_file():
        errors.append("[缺失] .nojekyll")

    # Verify search-index.json page URL set equality AND section anchor validity
    search_path = out_dir / "search-index.json"
    if not search_path.is_file():
        errors.append("[缺失] search-index.json")
    else:
        try:
            idx_data = json.loads(search_path.read_text(encoding="utf-8"))
            pages_list = idx_data.get("pages") if isinstance(idx_data, dict) else idx_data
            sections_list = idx_data.get("sections", []) if isinstance(idx_data, dict) else []
            if not isinstance(pages_list, list):
                errors.append("[search-index.json pages 格式非法]")
            else:
                idx_urls = [item.get("url") for item in pages_list if isinstance(item, dict)]
                expected_rel_urls = {href_for_route(r, base_path) for r in actual_route_set}
                if len(idx_urls) != len(set(idx_urls)) or set(idx_urls) != expected_rel_urls:
                    errors.append("[search-index.json URL 集合与页面路由不一致或存在重复]")
            if isinstance(sections_list, list):
                for sec in sections_list:
                    sec_url = sec.get("url") if isinstance(sec, dict) else None
                    if not sec_url:
                        continue
                    resolved = _resolve_local_path(sec_url)
                    if resolved is None:
                        errors.append(f"[search-index 死链] {sec_url}")
                    elif "#" in sec_url and resolved.suffix.lower() == ".html":
                        frag = urllib.parse.unquote(sec_url.split("#", 1)[1])
                        known_ids = page_ids.get(resolved.resolve())
                        if frag and known_ids is not None and frag not in known_ids:
                            errors.append(f"[search-index 失效锚点] {sec_url} (id={frag!r})")
        except json.JSONDecodeError as exc:
            errors.append(f"[search-index.json 语法错] {exc}")

    # Verify site/public verification files copied without BOM & no stray CNAME when disallowed
    is_gh_io = urllib.parse.urlsplit(origin).netloc.lower().endswith(".github.io")
    if (not include_cname or is_gh_io) and (out_dir / "CNAME").exists():
        errors.append("[禁止残留 CNAME] 当前模式要求不包含 CNAME 文件")

    if public_dir and public_dir.is_dir():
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
    parser = argparse.ArgumentParser(
        description="Build and audit VitePress static site for ai-agent-atlas."
    )
    parser.add_argument("--out", default="_site", help="Output directory (default: _site)")
    parser.add_argument(
        "--audit-only",
        metavar="DIR",
        help="Audit an existing built output directory without running VitePress build",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("ATLAS_SITE_URL", DEFAULT_BASE_URL),
        help=f"Canonical base URL (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument("--no-cname", action="store_true", help="Do not emit/require CNAME file")
    parser.add_argument("--no-audit", action="store_true", help="Skip post-build HTML/SEO audit")
    args = parser.parse_args(argv)

    include_cname = not args.no_cname

    if args.audit_only:
        audit_dir = Path(args.audit_only)
        if not audit_dir.is_absolute():
            audit_dir = (ROOT / audit_dir).resolve()
        errors = audit_site(
            audit_dir,
            base_url=args.base_url,
            expected_routes=discover_expected_routes(ROOT),
            public_dir=ROOT / "site" / "public",
            include_cname=include_cname,
        )
        if errors:
            print("静态站审计未通过：\n  - " + "\n  - ".join(errors[:30]), file=sys.stderr)
            return 1
        print(
            f"静态站全量审计通过：{audit_dir.name}/（{len(discover_expected_routes(ROOT))} 个页面，SEO/实体三元组/sitemap/搜索锚点/验证文件 0 异常）。"
        )
        return 0

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = (ROOT / out_path).resolve()

    try:
        summary = build_site(
            root=ROOT,
            out_dir=out_path,
            base_url=args.base_url,
            include_cname=include_cname,
            run_audit=not args.no_audit,
        )
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(
        f"VitePress 静态站构建完成：{summary['page_count']} 个页面 -> {out_path.name}/ "
        f"(base_url={summary['base_url']})"
    )
    if not args.no_audit:
        print(
            "构建后全量审计通过：SEO 标签、实体三元组、Docsify 重定向、sitemap.xml、robots.txt、搜索锚点、站内链接与静态验证文件 0 异常。"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
