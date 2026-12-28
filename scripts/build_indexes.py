#!/usr/bin/env python3
"""Zero-dependency index generator and CI compliance checker for ai-agent-atlas.

Usage:
    python scripts/build_indexes.py --write   # Regenerate llms.txt
    python scripts/build_indexes.py --check   # Verify sync, links, sidebar, and redlines
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/xqnode/ai-agent-atlas"
PAGES_URL = "https://atlas.codenice.cn/"

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".ruff_cache",
    ".venv",
    "venv",
    "node_modules",
    "_site",
    ".tmp",
    ".generated",
    "cache",
    "dist",
}

TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".html",
    ".yml",
    ".yaml",
    ".json",
    ".txt",
    ".svg",
    ".jsonl",
}

TEXT_FILENAMES = {
    ".env.example",
    ".gitattributes",
    ".gitignore",
}

# Build redline regexes dynamically so this script itself never trips literal scans.
FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("禁止写死年份词", re.compile(r"(?:20" + r"26|26" + r"年)")),
    ("环境变量须统一 LLM_*，禁止旧前缀", re.compile(r"\bOPENAI" + r"_[A-Z0-9_]*")),
    ("禁止出现未上架项目黑名单词", re.compile(r"(?:uav-" + r"inspection|freight-" + r"proof)", re.I)),
    ("禁止写入本机绝对路径", re.compile(r"(?:[A-Za-z]:\\|file:" + r"///|/Users/[A-Za-z0-9._-]+/)")),
]

FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.M)
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HTML_ATTR_RE = re.compile(r"""(?:src|href)=["']([^"']+)["']""", re.I)


def extract_title(md_path: Path) -> str:
    """Return the first Markdown H1 heading or fallback to filename."""
    text = md_path.read_text(encoding="utf-8")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return md_path.stem


def blob_url(rel_posix: str) -> str:
    return f"{REPO_URL}/blob/main/{rel_posix}"


def site_page_url(rel_posix: str) -> str:
    clean = rel_posix.lstrip("/")
    if clean == "README.md":
        return PAGES_URL
    if clean == "CHANGELOG.md":
        return f"{PAGES_URL}changelog/"
    if clean == "CONTRIBUTING.md":
        return f"{PAGES_URL}contributing/"
    if clean.endswith("/README.md"):
        return f"{PAGES_URL}{clean[:-len('/README.md')]}/"
    if clean.endswith(".md"):
        return f"{PAGES_URL}{clean[:-3]}/"
    return blob_url(clean)


def collect_md_files(base_dir: Path) -> list[Path]:
    if not base_dir.exists():
        return []
    return sorted(
        (
            p for p in base_dir.rglob("*.md")
            if not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts)
        ),
        key=lambda p: (len(p.relative_to(base_dir).parts), p.relative_to(base_dir).as_posix()),
    )


def render_llms_txt() -> str:
    lines: list[str] = [
        "# AI Agent 应用开发体系大全 (ai-agent-atlas)",
        "",
        "> 面向 AI 应用开发学习、求职与企业级业务落地的常青中文工程手册。覆盖四层 12 模块生产架构（Context、RAG、Memory、编排、多智能体、模型路由、流式审批、Tools & MCP、安全沙箱、Harness、观测成本、离线评测）、高清架构图鉴、真实开源 PR 防坑代码、零依赖 3 分钟可跑模板与高频面试连环追问。",
        "",
        "## 在线入口与仓库元信息",
        "",
        f"- [在线阅读站（静态多页直出）]({PAGES_URL}): 程序员青戈开源维护的中文多页静态手册，支持浏览器本地全文搜索、侧边栏导航、图鉴灯箱放大与明暗主题",
        f"- [站点地图 sitemap.xml]({PAGES_URL}sitemap.xml): 全站独立页面索引（含章节、14 套图鉴、代码模板与面试资料）",
        f"- [GitHub 仓库首页]({REPO_URL}): 完整源码、跨平台 CI 回归测试与版本发布记录",
        f"- [青戈AI小栈（延伸企业级实战与在线题库）](https://ai.codenice.cn/?utm_source=github&utm_medium=atlas_llms&utm_campaign=ai-agent-atlas): 作者程序员青戈主站",
        f"- [首页总览 README]({blob_url('README.md')}): 3 条按目标速通路线、全书 6 卷地图与 3 分钟免 Key 上手命令",
        f"- [更新日志 CHANGELOG]({site_page_url('CHANGELOG.md')}): 语义化版本迭代记录",
        "",
    ]

    book_files = collect_md_files(ROOT / "book")
    if book_files:
        lines.extend(["## 全书正文与 6 卷目录", ""])
        for p in book_files:
            rel = p.relative_to(ROOT).as_posix()
            title = extract_title(p)
            lines.append(f"- [{title}]({site_page_url(rel)}) (`{rel}`)")
        lines.append("")

    diagram_readmes = sorted((ROOT / "diagrams").glob("*/README.md")) if (ROOT / "diagrams").exists() else []
    diagram_index = ROOT / "diagrams" / "README.md"
    if diagram_readmes or diagram_index.exists():
        lines.extend(["## 高清架构与简历图鉴", ""])
        if diagram_index.exists():
            lines.append(f"- [{extract_title(diagram_index)}]({site_page_url('diagrams/README.md')}) (`diagrams/README.md`)")
        for p in diagram_readmes:
            rel = p.relative_to(ROOT).as_posix()
            title = extract_title(p)
            img_count = len(list(p.parent.glob("*.png"))) + len(list(p.parent.glob("*.webp")))
            lines.append(f"- [{title}]({site_page_url(rel)}) (`{rel}`, {img_count} 张高清图)")
        lines.append("")

    starter_readmes = sorted((ROOT / "starters").glob("*/README.md")) if (ROOT / "starters").exists() else []
    if starter_readmes:
        lines.extend(["## 零依赖 3 分钟可跑模板", ""])
        for p in starter_readmes:
            rel = p.relative_to(ROOT).as_posix()
            title = extract_title(p)
            lines.append(f"- [{title}]({site_page_url(rel)}) (`{rel}`)")
        lines.append("")

    snippet_dir = ROOT / "snippets"
    if snippet_dir.exists():
        lines.extend(["## 可直接复制的生产防坑代码", ""])
        snippet_readme = snippet_dir / "README.md"
        if snippet_readme.exists():
            rel = snippet_readme.relative_to(ROOT).as_posix()
            lines.append(f"- [{extract_title(snippet_readme)}]({site_page_url(rel)}) (`{rel}`)")
        for py in sorted(snippet_dir.glob("*.py")):
            rel = py.relative_to(ROOT).as_posix()
            lines.append(f"- [`{py.name}`]({blob_url(rel)}) (`{rel}`)")
        lines.append("")

    template_dir = ROOT / "templates"
    if template_dir.exists():
        tpl_files = sorted(
            p for p in template_dir.iterdir()
            if p.is_file() and not p.name.startswith(".")
        )
        if tpl_files:
            lines.extend(["## 开箱即抄生产模板库", ""])
            for p in tpl_files:
                rel = p.relative_to(ROOT).as_posix()
                lines.append(f"- [`{p.name}`]({blob_url(rel)}) (`{rel}`)")
            lines.append("")

    interview_files = collect_md_files(ROOT / "interview")
    if interview_files:
        lines.extend(["## 求职简历与高频面试资料", ""])
        for p in interview_files:
            rel = p.relative_to(ROOT).as_posix()
            title = extract_title(p)
            lines.append(f"- [{title}]({site_page_url(rel)}) (`{rel}`)")
        lines.append("")

    lines.extend([
        "## 约束与边界声明",
        "",
        "- 语言：全仓纯中文，统一使用 `LLM_*` 环境变量约定（`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` / `EMBEDDING_MODEL`）。",
        "- 运行环境：Python 3.10+，核心模板与防坑脚本零第三方重依赖，默认支持免 Key 离线运行并通过跨平台 CI 回归验证。",
        "",
    ])
    return "\n".join(lines)


def iter_repo_text_files() -> list[Path]:
    files: list[Path] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(ROOT).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if p.suffix.lower() in TEXT_SUFFIXES or p.name in TEXT_FILENAMES:
            files.append(p)
    return sorted(files)


def is_external_or_anchor(target: str) -> bool:
    lower = target.lower()
    return (
        not target
        or target.startswith("#")
        or lower.startswith(("http://", "https://", "mailto:", "javascript:", "data:"))
    )


def check_links(errors: list[str]) -> None:
    md_files = sorted(
        p for p in ROOT.rglob("*.md")
        if not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts)
    )
    for md in md_files:
        raw = md.read_text(encoding="utf-8")
        cleaned = FENCED_CODE_RE.sub("", raw)
        rel_md = md.relative_to(ROOT).as_posix()

        targets: list[str] = []
        targets.extend(MD_LINK_RE.findall(cleaned))
        targets.extend(HTML_ATTR_RE.findall(cleaned))

        for raw_target in targets:
            target = raw_target.strip().strip("<>")
            if is_external_or_anchor(target):
                continue
            path_part = target.split("#", 1)[0].split("?", 1)[0]
            if not path_part:
                continue
            path_part = unquote(path_part)
            resolved = (ROOT / path_part.lstrip("/")) if path_part.startswith("/") else (md.parent / path_part)
            if not resolved.exists():
                errors.append(f"[死链] {rel_md} -> {raw_target}")


def check_sidebar(errors: list[str]) -> None:
    sidebar = ROOT / "_sidebar.md"
    if not sidebar.exists():
        errors.append("[缺失] 根目录缺少 _sidebar.md")
        return
    text = sidebar.read_text(encoding="utf-8")
    links = MD_LINK_RE.findall(text)
    if not links:
        errors.append("[异常] _sidebar.md 未包含任何有效文档链接")
        return
    for target in links:
        if is_external_or_anchor(target):
            continue
        path_part = unquote(target.split("#", 1)[0])
        resolved = ROOT / path_part.lstrip("/")
        if not resolved.is_file():
            errors.append(f"[侧边栏失效] _sidebar.md -> {target}")
        elif resolved.stat().st_size == 0:
            errors.append(f"[空文件] _sidebar.md 指向空文件 -> {target}")


def check_redlines_and_utf8(errors: list[str]) -> None:
    for path in iter_repo_text_files():
        rel = path.relative_to(ROOT).as_posix()
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"[编码错误] {rel} 非合法 UTF-8: {exc}")
            continue
        for lineno, line in enumerate(content.splitlines(), start=1):
            for reason, pattern in FORBIDDEN_PATTERNS:
                if pattern.search(line):
                    errors.append(f"[红线命中] {rel}:{lineno} ({reason}): {line.strip()[:100]}")


def check_llms_sync(errors: list[str]) -> None:
    llms_path = ROOT / "llms.txt"
    expected = render_llms_txt()
    if not llms_path.exists():
        errors.append("[缺失] 根目录缺少 llms.txt，请执行 python scripts/build_indexes.py --write")
        return
    actual = llms_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if actual != expected:
        errors.append("[未同步] llms.txt 与当前仓库目录不一致，请执行 python scripts/build_indexes.py --write")


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main() -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Generate llms.txt and run compliance checks.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="Regenerate llms.txt")
    group.add_argument("--check", action="store_true", help="Run all CI checks")
    args = parser.parse_args()

    if args.write:
        content = render_llms_txt()
        (ROOT / "llms.txt").write_text(content, encoding="utf-8", newline="\n")
        print(f"已更新 llms.txt（{len(content.splitlines())} 行）")
        return 0

    errors: list[str] = []
    check_redlines_and_utf8(errors)
    check_sidebar(errors)
    check_links(errors)
    check_llms_sync(errors)

    if errors:
        print(f"校验未通过，共发现 {len(errors)} 处问题：")
        for item in errors:
            print(f"  - {item}")
        return 1

    print("全仓校验通过：llms.txt 已同步，侧边栏完整，0 死链，0 红线违禁词。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
