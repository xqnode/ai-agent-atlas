#!/usr/bin/env python3
"""Zero-dependency prose & code quality checker for ai-agent-atlas chapters.

Three severity tiers keep CI gates strict without forcing mechanical rewrites:
  - ERROR: Deterministic hard defects (broken Python/JSON syntax, em-dash,
           mixed half-width punctuation, gross AI clichés). Always fails.
  - WARN:  High-precision structural issues (question-H2 mold, repeated bold
           leads, image overload, mixed Chinese quote styles). Fails --strict.
  - INFO:  Non-blocking fluency & editorial clues (long sentences/parens with
           cognitive English-word weighting, length-scaled semicolon/flip
           density, soft epigram patterns). Shown via --advise, never blocks.

Usage:
    python scripts/check_handbook.py book/01-input-and-knowledge/01-context-and-kv-cache.md
    python scripts/check_handbook.py --all --strict
    python scripts/check_handbook.py --all --advise
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FENCE_OPEN_RE = re.compile(r"^\s*(```+|~~~+)\s*([A-Za-z0-9_+-]*)\s*$")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
MATH_RE = re.compile(r"\$[^$\n]+\$")
URL_RE = re.compile(r"https?://\S+")
ASCII_CALL_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*\([^()\u4e00-\u9fff]*\)")
ASCII_TAG_PAREN_RE = re.compile(r"\([A-Za-z0-9]{1,2}\)")
ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_@./+-]+")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
HTML_IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
HALFWIDTH_PUNCT_RE = re.compile(
    r"[\u4e00-\u9fff][,;?!()]|[,;?!()][\u4e00-\u9fff]"
    r"|[\u4e00-\u9fff]:\s*[\u4e00-\u9fff]|[\u4e00-\u9fff]:\s+[A-Za-z0-9]"
)
RHETORICAL_FLIP_RE = re.compile(
    r"(?:不是|并非|不在)[^，。？！；\n]{1,22}，\s*(?:而是|而在)|，\s*而不是[^，。？！；\n]{1,22}"
)
ZH_PAREN_RE = re.compile(r"（([^（）]+)）")
SENT_SPLIT_RE = re.compile(r"(?<=[。？！])")
OPENING_BARE_REF_RE = re.compile(r"(?<![A-Za-z0-9_/])#\d{2,}\b")

# Deterministic ERROR rules (high precision, zero normal technical false positives)
ERROR_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "em-dash",
        re.compile(r"——"),
        "禁用破折号「——」，请改用逗号、句号或冒号自然断句。",
    ),
    (
        "guide-filler",
        re.compile(
            r"(?:本文将从|下面聊聊|一次拆透|高下立判|记住一句|第一把手术刀|直接引爆|总而言之|综上所述|随着大模型|不难发现|值得注意的是|不仅如此|拉开.{0,6}代差"
            r"|体验(?:(?:会|就会|往往会)(?:明显|大大|大幅|严重)?|(?:明显|大大|大幅|严重))打折"
            r"|(?:引出|冒出|带来|引发)[^，。？！；\n]{0,6}更(?:棘手|麻烦|头疼|严重|大)的(?:问题|故障|麻烦))"
        ),
        "命中典型 AI 预告/修辞套话或无依据主观痛点铺垫，请改为直陈技术事实与实据。",
    ),
    (
        "mechanical-label",
        re.compile(r"^\s*\*\*(?:核心)?结论[：:]\*\*"),
        "禁止在章节首段机械加贴「**结论：**」标签，直接平实陈述即可。",
    ),
    (
        "unanchored-crowd",
        re.compile(r"(?:很多团队|很多开发者|很多同学|大多数工程师|大部分企业|九成能)"),
        "存在未锚定实据的群体带入或主观比例断言，请改为具体现象或有依据表述。",
    ),
    (
        "empty-flip",
        re.compile(
            r"(?:往往不是因为.{1,30}而是因为|拼的不是.{1,25}而是|很容易遇到两个反直觉|两个反直觉的问题|问题大多出在[二两三四五]|最常见的是下面|按下面\s*\d+\s*步顺序排查最快|同时算清[二两三四]笔账)"
        ),
        "命中对称虚铺垫、无依据频率预告或模板化收束，请直接从具体请求、机制或证据展开。",
    ),
    (
        "epigram-slogan",
        re.compile(
            r"(?:(?:难点|问题|瓶颈|核心|关键|反常|本质|重点|根因|痛点)[^，。？！；\n]{0,8}不在[^，。？！；\n]{1,20}，\s*而在"
            r"|往往比[^，。？！；\n]{1,16}更重要"
            r"|最容易(?:走偏|让人产生错觉|陷入一个|忽略的一个))"
        ),
        "命中高频 AI 对偶警句模板，请改为直陈技术事实并讲清机制链路。",
    ),
]

# Soft stylistic clues (INFO only: shown in --advise, never blocks --strict)
INFO_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "epigram-clue",
        re.compile(
            r"(?:只(?:证明|代表|说明)[^，。？！；\n]{1,24}，\s*不(?:证明|代表|说明)"
            r"|适合[^，。？！；\n]{1,16}，\s*不适合"
            r"|(?:不仅|不只是)取决于[^，。？！；\n]{1,18}，\s*(?:还|更)取决于)"
        ),
        "疑似对偶点评句（若属真实技术选型边界可保留，属纯修辞金句建议改为直陈）。",
    ),
]


@dataclass(frozen=True)
class Finding:
    severity: str  # ERROR | WARN | INFO
    rule: str
    line: int
    message: str


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _split_prose_and_code(lines: list[str]) -> tuple[list[str], list[tuple[int, str, str]]]:
    """Return prose lines (code fences blanked) and extracted fenced code blocks (start_line, lang, code)."""
    prose: list[str] = []
    blocks: list[tuple[int, str, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    block_lang = ""
    block_start = 0
    block_lines: list[str] = []

    for idx, line in enumerate(lines, start=1):
        m = FENCE_OPEN_RE.match(line)
        if m:
            token, lang = m.group(1), m.group(2).lower()
            if not in_fence:
                in_fence = True
                fence_char = token[0]
                fence_len = len(token)
                block_lang = lang
                block_start = idx + 1
                block_lines = []
                prose.append("")
                continue
            if token[0] == fence_char and len(token) >= fence_len and not lang:
                in_fence = False
                blocks.append((block_start, block_lang, "\n".join(block_lines)))
                prose.append("")
                continue
        if in_fence:
            block_lines.append(line)
            prose.append("")
        else:
            prose.append(line)

    return prose, blocks


def _normalize_prose_for_punct(line: str) -> str:
    """Strip links, URLs, code, math, and technical ASCII parens like O(n)/foo()/(a) for punctuation check."""
    cleaned = MD_LINK_RE.sub(r"\1", line)
    cleaned = URL_RE.sub("URL", cleaned)
    cleaned = INLINE_CODE_RE.sub("CODE", cleaned)
    cleaned = MATH_RE.sub("MATH", cleaned)
    cleaned = ASCII_CALL_RE.sub("EXPR", cleaned)
    cleaned = ASCII_TAG_PAREN_RE.sub("TAG", cleaned)
    cleaned = re.sub(r"^(?:[-*+]|\d+\.|>)\s+(?:\[[ xX]\]\s+)?", "", cleaned)
    cleaned = cleaned.replace("**", "")
    return cleaned.strip()


def _effective_zh_len(text: str) -> int:
    """Estimate Chinese reading length by counting each ASCII word/term as 2 units instead of 1 per letter."""
    compact = ASCII_WORD_RE.sub("AA", text)
    compact = re.sub(r"\s+", "", compact)
    return len(compact)


def lint_chapter(text: str) -> list[Finding]:
    raw_lines = text.splitlines()
    prose_lines, code_blocks = _split_prose_and_code(raw_lines)
    findings: list[Finding] = []

    h2_headings: list[tuple[int, str]] = []
    img_lines: list[int] = []
    h2_bold_lead_count = 0
    prose_semicolons = 0
    first_semicolon_line = 0
    flip_lines: list[int] = []
    chapter_zh_units = 0
    has_curly_quotes = False
    has_corner_quotes = False
    first_quote_line = 0

    for idx, line in enumerate(prose_lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue

        # Count images (both Markdown and HTML <img>)
        if MD_IMG_RE.search(stripped) or HTML_IMG_RE.search(stripped):
            img_lines.append(idx)
            continue

        heading_match = HEADING_RE.match(stripped)
        if heading_match:
            hashes, title_text = heading_match.group(1), heading_match.group(2)
            no_code_title = INLINE_CODE_RE.sub("", title_text)
            for rule_id, pat, msg in ERROR_PATTERNS:
                if rule_id != "mechanical-label" and pat.search(no_code_title):
                    findings.append(Finding("ERROR", rule_id, idx, msg))
            if HALFWIDTH_PUNCT_RE.search(_normalize_prose_for_punct(title_text)):
                findings.append(
                    Finding(
                        "ERROR",
                        "halfwidth-punct",
                        idx,
                        "中文标题混入了半角标点（如 , ; : ? ! ( )），请统一改用全角中文标点。",
                    )
                )
            if len(hashes) == 2:
                h2_headings.append((idx, title_text))
                for nxt in prose_lines[idx:]:
                    ns = nxt.strip()
                    if not ns:
                        continue
                    if ns.startswith("**") and ns.endswith("**") and len(ns) >= 24:
                        h2_bold_lead_count += 1
                    break
            continue

        if stripped.startswith("<"):
            continue
        is_nav_line = stripped.startswith(("[返回", "继续阅读："))
        is_footer_quote = stripped.startswith("> 本章整理自")
        is_table = stripped.startswith("|") and stripped.endswith("|")
        is_list = bool(re.match(r"^(?:[-*+]|\d+\.)\s+", stripped))
        no_code = INLINE_CODE_RE.sub("", stripped)
        readable = _normalize_prose_for_punct(stripped)

        for rule_id, pat, msg in ERROR_PATTERNS:
            if pat.search(no_code):
                findings.append(Finding("ERROR", rule_id, idx, msg))

        if not is_table and not is_nav_line and HALFWIDTH_PUNCT_RE.search(readable):
            findings.append(
                Finding(
                    "ERROR",
                    "halfwidth-punct",
                    idx,
                    "中文正文混入了半角标点（如 , ; : ? ! ( )），请统一改用全角中文标点。",
                )
            )

        if not is_table and not is_list and no_code.count("；") >= 2 and len(no_code) >= 36:
            findings.append(
                Finding(
                    "ERROR",
                    "official-semicolon",
                    idx,
                    "单段含连续多个分号排比，请拆成短句或自然列表。",
                )
            )

        if is_table or is_nav_line or is_footer_quote:
            continue

        if not h2_headings and OPENING_BARE_REF_RE.search(readable):
            findings.append(
                Finding(
                    "WARN",
                    "opening-bare-ref",
                    idx,
                    "章节开篇未交代上下文前不宜裸抛 PR/Issue 编号（如 #4505），首屏请先交代具体故障现象，编号与直链放正文对应小节或表格。",
                )
            )

        chapter_zh_units += _effective_zh_len(readable)

        if "“" in readable or "”" in readable:
            has_curly_quotes = True
            first_quote_line = first_quote_line or idx
        if "「" in readable or "」" in readable:
            has_corner_quotes = True
            first_quote_line = first_quote_line or idx

        if not is_list and "；" in readable:
            prose_semicolons += readable.count("；")
            first_semicolon_line = first_semicolon_line or idx

        for rule_id, pat, msg in INFO_PATTERNS:
            if pat.search(no_code):
                findings.append(Finding("INFO", rule_id, idx, msg))

        for _ in RHETORICAL_FLIP_RE.finditer(readable):
            flip_lines.append(idx)

        for pm in ZH_PAREN_RE.finditer(readable):
            eff_paren = _effective_zh_len(pm.group(1).strip())
            if eff_paren > 24:
                findings.append(
                    Finding(
                        "INFO",
                        "long-paren",
                        idx,
                        f"中文括号插注折算约 {eff_paren} 字（>24 字易劈开句子主干），顺读时可考虑拆短句。",
                    )
                )

        for sent in SENT_SPLIT_RE.split(readable):
            s = sent.strip()
            if not s:
                continue
            commas = s.count("，")
            eff_len = _effective_zh_len(s)
            if eff_len > 80 or (eff_len > 62 and commas >= 4):
                findings.append(
                    Finding(
                        "INFO",
                        "long-sentence",
                        idx,
                        f"单句折算约 {eff_len} 字（含 {commas} 个逗号），顺读时可检查是否适合用句号断开。",
                    )
                )

    # Validate syntax of every embedded Python and JSON code block
    for start_line, lang, code in code_blocks:
        if lang in ("python", "py"):
            try:
                ast.parse(code)
            except SyntaxError as exc:
                err_line = start_line + (exc.lineno or 1) - 1
                findings.append(
                    Finding("ERROR", "python-syntax", err_line, f"嵌入 Python 代码语法错误：{exc.msg}")
                )
        elif lang == "json":
            try:
                json.loads(code)
            except json.JSONDecodeError as exc:
                err_line = start_line + (exc.lineno or 1) - 1
                findings.append(
                    Finding(
                        "ERROR",
                        "json-syntax",
                        err_line,
                        f"标记为 json 的代码块无法直接解析（{exc.msg}），请去掉注释并拆分多根对象。",
                    )
                )

    # High-precision structural WARN gates (enforced under --strict)
    if len(h2_headings) >= 4:
        q_count = sum(1 for _, title in h2_headings if title.endswith(("？", "?")))
        ratio = q_count / len(h2_headings)
        if ratio > 0.60:
            findings.append(
                Finding(
                    "WARN",
                    "question-h2-ratio",
                    h2_headings[0][0],
                    f"本章问句 H2 占比过高（{q_count}/{len(h2_headings)} = {ratio:.0%} > 60%），易显 FAQ 模具腔，建议混合陈述式工程小标题。",
                )
            )

    if h2_bold_lead_count >= 3:
        findings.append(
            Finding(
                "WARN",
                "h2-bold-lead",
                h2_headings[0][0] if h2_headings else 1,
                f"连续 {h2_bold_lead_count} 个 H2 首段整段加粗总结，易形成机械总分腔，建议自然平实展开。",
            )
        )

    if len(img_lines) > 5:
        findings.append(
            Finding(
                "WARN",
                "image-density",
                img_lines[0],
                f"单章正文内嵌图片达 {len(img_lines)} 张（建议精选 2~4 张核心机制图，全套图鉴放 diagrams/ 画廊互链以防正文与图面三重复述）。",
            )
        )

    if has_curly_quotes and has_corner_quotes:
        findings.append(
            Finding(
                "WARN",
                "mixed-quotes",
                first_quote_line,
                "本章混用了中文双引号“”与直角引号「」，请全篇统一引号风格。",
            )
        )

    # Length-scaled non-blocking INFO density clues
    semicolon_budget = max(4, round(chapter_zh_units / 1500))
    if prose_semicolons > semicolon_budget:
        findings.append(
            Finding(
                "INFO",
                "semicolon-density",
                first_semicolon_line,
                f"正文段落累计含 {prose_semicolons} 处分号「；」（按本章篇幅建议 ≤ {semicolon_budget} 处），顺读时可考虑将独立分句改句号。",
            )
        )

    flip_budget = max(2, round(chapter_zh_units / 3000))
    if len(flip_lines) > flip_budget:
        findings.append(
            Finding(
                "INFO",
                "rhetorical-flip-density",
                flip_lines[0],
                f"本章出现 {len(flip_lines)} 处「不是/并非/不在…而是/而在」反转句（按本章篇幅建议 ≤ {flip_budget} 处），顺读时可检查是否能改直陈。",
            )
        )

    return findings


def discover_chapters() -> list[Path]:
    book_dir = ROOT / "book"
    if not book_dir.exists():
        return []
    return sorted(
        p for p in book_dir.rglob("*.md")
        if p.name.lower() != "readme.md"
    )


def main() -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Lint ai-agent-atlas handbook chapters.")
    parser.add_argument("files", nargs="*", help="Markdown chapter file(s) to check")
    parser.add_argument("--all", action="store_true", help="Check all non-README chapters under book/")
    parser.add_argument("--strict", action="store_true", help="Treat WARN as failure (INFO never blocks)")
    parser.add_argument("--advise", action="store_true", help="Display non-blocking INFO fluency clues")
    args = parser.parse_args()

    targets: list[Path] = []
    if args.all:
        targets.extend(discover_chapters())
    for f in args.files:
        p = Path(f)
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        targets.append(p)

    if not targets:
        print("未指定检查文件，请传入章节路径或使用 --all。")
        return 2

    total_errors = 0
    total_warns = 0

    for target in targets:
        if not target.is_file():
            print(f"[ERROR] 文件不存在：{target}")
            total_errors += 1
            continue
        rel = target.relative_to(ROOT).as_posix() if target.is_relative_to(ROOT) else str(target)
        findings = lint_chapter(target.read_text(encoding="utf-8"))
        errs = [f for f in findings if f.severity == "ERROR"]
        warns = [f for f in findings if f.severity == "WARN"]
        infos = [f for f in findings if f.severity == "INFO"]
        total_errors += len(errs)
        total_warns += len(warns)

        info_suffix = f", {len(infos)} info" if infos else ""
        if not errs and not warns:
            print(f"[PASS] {rel} (0 error, 0 warn{info_suffix})")
        else:
            print(f"[CHECK] {rel} ({len(errs)} error, {len(warns)} warn{info_suffix})")

        for item in errs + warns:
            print(f"  [{item.severity}] L{item.line} ({item.rule}): {item.message}")
        if args.advise:
            for item in infos:
                print(f"  [{item.severity}] L{item.line} ({item.rule}): {item.message}")

    if total_errors > 0 or (args.strict and total_warns > 0):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
