"""先草稿后确定性句级引用与硬事实标记核验（零第三方依赖）。

解决高召回场景下的四类生成层常见漏洞：
1. 粗暴按 '.' 分句会把文件名（gateway-spec.md）、版本号（v0.8.0 / 1.2.3）、正负小数（-16.5 / 99.36%）、
   URL、带点角标（[p.1]）和列表编号（1. ）切碎误杀；
2. 宽松拒答子串豁免会被恶意拼接绕过白名单；所有含角标句子无条件过白名单，仅严格纯拒答可免标；
3. 模型常「挂真角标、改原文数字或编号」（含四位及以上整数 2000->5000、句末英文点号 5000.[p]、
   多段无字母版本 1.2.3->9.8.7、区间 15-30->15-90、带单位 300ms->900ms、全半角百分号 62％->62、
   多段复合错误码 API-ERR-9999、版本前缀 v0.8.0->v0.8、错误码内数字 P30->30）；
4. 核验失败先受控重生（<= 1 次），二次仍不过则剔除无依据句或显式拒答，不向用户透出未核实内容。

能力边界说明：
- 本脚本做的是确定性「句级引用白名单 + 硬事实标记（数字/区间/编号/版本/百分比）原文词法边界核对」，
  不能替代自然语言推理（NLI）判断主谓对象交换（如「生产 30、测试 15」写成「生产 15、测试 30」）
  或否定词反转（如「不得开放」写成「允许开放」）；高审计场景需叠加结构化字段校验或语义核验。
- 本脚本不主动复查数据库权限版本；需要并发撤权强一致的场景，须在输出放行前复核权限与证据版本。

直接运行内置自检：
    python snippets/rag_citation_verifier.py
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_REFUSAL_TEXT = "未在当前有权限访问且现行有效的知识库原文中找到充分依据，无法给出确切结论。"

# 仅允许整句匹配以下严格纯拒答模式且不含任何角标与数字/编号时免角标放行，严禁宽松子串豁免
_STRICT_PURE_REFUSAL_RE = re.compile(
    r"^(?:抱歉[，,]?)?"
    r"(?:未在当前(?:账号)?(?:有权限访问)?(?:且现行有效)?的(?:知识库|原文|资料)中找到(?:相关|充分)依据(?:[，,](?:无法|不能)(?:回答该问题|给出确切结论))?"
    r"|(?:其余|其他|该部分)?(?:内容|问题|标准|条款|信息)?(?:相关)?资料未覆盖"
    r"|当前账号无权限访问(?:相关|该)?(?:知识库|资料)"
    r"|无法回答该问题)$"
)

# 合法角标格式：如 [pub-01]、[doc_12]、[p.1]、[chunk:3]
_CITATION_RE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9_.:-]{0,63})\]")

# 非角标受保护片段（URL 显式排除中文/全角标点与结尾句点，版本号含无字母多段 1.2.3，正负小数，紧邻中文的文件名）
_PROTECTED_SPAN_RE = re.compile(
    r"(?:https?://[^\s\u3000-\u303f\uff00-\uffef\u4e00-\u9fff\"'()<>[\]]+(?<![.,!?;:]))"
    r"|(?<![A-Za-z0-9_.-])(?:[vV]?\d+(?:\.\d+){1,3}[%％]?|-\d+\.\d+[%％]?)(?![0-9]|\.\d)"
    r"|(?<![A-Za-z0-9_.-])[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.(?:md|py|go|ts|tsx|js|jsx|json|ya?ml|toml|sql|pdf|txt|csv|html|css|svg|png|log|env|sh)(?![A-Za-z0-9_])"
    r"|(?<![A-Za-z0-9_])(?:e\.g|i\.e|vs|etc)\.",
    re.I,
)

# 行首列表序号（如 "1. " / "2) " / "（1） "）
_LIST_PREFIX_RE = re.compile(r"^(\s*(?:[-*•]\s+|\d{1,2}[.、)]\s+|（\d{1,2}）\s*))")

# 复合编号/错误码/版本号（含多段前缀 API-ERR-9999、单段 ERR-4092/P30/v0.8.0、无字母多段版本 1.2.3；不吞末尾句点）
_CODE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:"
    r"(?:[A-Za-z]{1,12}[-_])*[A-Za-z]{1,12}[-_]?[0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"
    r"|\d+(?:\.\d+){2,3}"
    r")(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
)

# 任意位数数字、负数、区间右端数（如 15-90 的 90）、小数、百分比；区分句末 '.' 与小数 '.\d'
_NUMBER_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_.-])-?\d+(?:\.\d+)?%?|(?<=\d-)\d+(?:\.\d+)?%?)(?![0-9]|\.\d)"
)


@dataclass(frozen=True)
class EvidenceChunk:
    """已通过服务端权限过滤并回查现行版本的原始切片证据。"""

    chunk_id: str
    kb_id: str
    content: str
    is_live: bool = True


@dataclass(frozen=True)
class SentenceCheck:
    """单句引用与硬事实标记核验明细。"""

    sentence: str
    cited_ids: tuple[str, ...]
    passed: bool
    reason: str | None = None


@dataclass(frozen=True)
class VerificationResult:
    """整篇草稿的句级核验决策结果。"""

    passed: bool
    action: str  # "accept" | "regenerate" | "filtered" | "refuse"
    verified_text: str
    checks: tuple[SentenceCheck, ...]
    failed_reasons: tuple[str, ...]


def _normalize_allowed_kbs(allowed_kbs: Sequence[str]) -> set[str]:
    """要求显式传入可信服务端授权集合，拒绝裸字符串与空白脏标识。"""
    if isinstance(allowed_kbs, (str, bytes)):
        raise TypeError("allowed_kbs 必须是知识库 ID 序列，不能直接传字符串")
    clean: set[str] = set()
    for item in allowed_kbs:
        if not isinstance(item, str) or not item or item != item.strip():
            raise ValueError(f"allowed_kbs 包含非法知识库标识: {item!r}")
        clean.add(item)
    return clean


def _unique_sentinel(text: str) -> str:
    """生成绝不出现在输入文本中的占位前缀，防止恶意输入伪造占位符触发崩溃。"""
    token = "@@TDPH"
    while token in text:
        token += "_"
    return token


def split_sentences_safe(text: str) -> list[str]:
    """逐行安全分句：保护 URL、文件名、版本号、正负小数、带点角标与列表前缀，并保持句末角标归属当前句。"""
    if not text or not text.strip():
        return []

    sentinel = _unique_sentinel(text)
    cite_prefix = f"{sentinel}C"
    span_prefix = f"{sentinel}S"
    sentences: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        placeholders: list[str] = []

        def _stash(raw: str, prefix: str) -> str:
            idx = len(placeholders)
            placeholders.append(raw)
            return f"{prefix}{idx}@@"

        # 1. 先保护列表前缀、URL 与普通点号片段，再保护引用角标（防 URL 正则吞入角标占位符）
        masked = _LIST_PREFIX_RE.sub(lambda m: _stash(m.group(1), span_prefix), line)
        masked = _PROTECTED_SPAN_RE.sub(lambda m: _stash(m.group(0), span_prefix), masked)
        masked = _CITATION_RE.sub(lambda m: _stash(m.group(0), cite_prefix), masked)

        # 2. 句末标点后吸收闭引号/闭括号，以及紧随其后的角标占位符（如「结论。”[p.1]」）
        cite_ph = rf"(?:\s*{re.escape(cite_prefix)}\d+@@)*"
        sent_pat = re.compile(rf"[^。！？!?\.]*(?:[。！？!?\.]+[”」』）\)》]*{cite_ph}|$)")
        restore_pat = re.compile(rf"(?:{re.escape(cite_prefix)}|{re.escape(span_prefix)})(\d+)@@")

        for m in sent_pat.finditer(masked):
            seg = m.group(0).strip()
            if not seg:
                continue
            restored = restore_pat.sub(lambda x: placeholders[int(x.group(1))], seg).strip()
            if restored:
                sentences.append(restored)

    return sentences


def _normalize_fact_text(text: str) -> str:
    """统一全角百分号与千分位数字（如 62％ -> 62%、2,000 -> 2000）。"""
    out = text.replace("％", "%")
    while True:
        nxt = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", out)
        if nxt == out:
            return nxt
        out = nxt


def extract_fact_tokens(sentence: str) -> set[str]:
    """提取硬事实标记（多段复合编号/错误码/版本号/任意位数数字/区间两端/负数/百分比）。"""
    body = _CITATION_RE.sub(" ", sentence)
    body = _LIST_PREFIX_RE.sub("", body)
    body = _normalize_fact_text(body)

    tokens: set[str] = set()
    # 1. 先提取复合编号、错误码与多段版本号，并挖空匹配区间防重复拆出内部数字
    code_spans: list[tuple[int, int]] = []
    for m in _CODE_TOKEN_RE.finditer(body):
        tokens.add(m.group(0).lower())
        code_spans.append(m.span())

    if code_spans:
        chars = list(body)
        for start, end in code_spans:
            for pos in range(start, end):
                chars[pos] = " "
        num_body = "".join(chars)
    else:
        num_body = body

    # 2. 提取任意位数整数、负数、区间右端数、小数与百分比（含 5000.[p] / 300ms / 15-90）
    for m in _NUMBER_TOKEN_RE.finditer(num_body):
        tokens.add(m.group(0).lower())
    return tokens


def _token_supported_in_source(token: str, normalized_source: str) -> bool:
    """用严格词法边界核对硬事实标记（区分句末点号、区间连字符、百分比与版本号延续）。"""
    escaped = re.escape(token)
    is_numeric = (token[0].isdigit() or token.startswith("-")) and token.count(".") <= 1
    if is_numeric:
        left_guard = r"(?<![a-z0-9_.-])" if token.startswith("-") else r"(?:(?<![a-z0-9_.-])|(?<=\d-))"
        right_guard = r"(?![0-9]|\.\d)" if token.endswith("%") else r"(?![0-9%]|\.\d)"
        pat = re.compile(rf"{left_guard}{escaped}{right_guard}")
    else:
        pat = re.compile(rf"(?<![a-z0-9_.-]){escaped}(?![a-z0-9_-]|\.[a-z0-9])")
    return pat.search(normalized_source) is not None


def _is_strict_pure_refusal(sentence: str) -> bool:
    """仅当整句无角标、无硬事实标记且完整匹配严格纯拒答模板时返回 True。"""
    if _CITATION_RE.search(sentence) or extract_fact_tokens(sentence):
        return False
    stripped = re.sub(r"[。！？.!?…\s]+$", "", sentence.strip())
    return bool(stripped and _STRICT_PURE_REFUSAL_RE.fullmatch(stripped))


def verify_draft_citations(
    draft: str,
    evidence_chunks: Sequence[EvidenceChunk],
    *,
    allowed_kbs: Sequence[str],
    attempt: int = 1,
    max_regenerations: int = 1,
    refusal_text: str = DEFAULT_REFUSAL_TEXT,
) -> VerificationResult:
    """对完整草稿执行确定性句级引用白名单与硬事实标记核验。"""
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt <= 0:
        raise ValueError("attempt 必须为正整数")
    if isinstance(max_regenerations, bool) or not isinstance(max_regenerations, int) or max_regenerations < 0:
        raise ValueError("max_regenerations 必须为非负整数")

    allowed = _normalize_allowed_kbs(allowed_kbs)
    sentences = split_sentences_safe(draft)
    if not sentences:
        return VerificationResult(
            passed=False,
            action="refuse",
            verified_text=refusal_text,
            checks=(),
            failed_reasons=("草稿为空，直接返回标准拒答文案",),
        )

    valid_map: dict[str, EvidenceChunk] = {}
    for chunk in evidence_chunks:
        if not isinstance(chunk.is_live, bool):
            raise TypeError(f"EvidenceChunk.is_live 必须为 bool，当前值: {chunk.is_live!r}")
        if not chunk.is_live or chunk.kb_id not in allowed:
            continue
        prev = valid_map.get(chunk.chunk_id)
        if prev is not None and (prev.kb_id != chunk.kb_id or prev.content != chunk.content):
            raise ValueError(f"证据池中存在冲突的重复 chunk_id: {chunk.chunk_id!r}")
        valid_map[chunk.chunk_id] = chunk

    checks_list: list[SentenceCheck] = []
    failed_reasons: list[str] = []
    passed_sentences: list[str] = []

    for idx, sent in enumerate(sentences, start=1):
        cited = tuple(dict.fromkeys(_CITATION_RE.findall(sent)))
        if not cited:
            if _is_strict_pure_refusal(sent):
                checks_list.append(SentenceCheck(sent, (), True, None))
                passed_sentences.append(sent)
                continue
            reason = f"第 {idx} 句缺少原文引用角标"
            checks_list.append(SentenceCheck(sent, (), False, reason))
            failed_reasons.append(reason)
            continue

        invalid_ids = [cid for cid in cited if cid not in valid_map]
        if invalid_ids:
            reason = f"第 {idx} 句引用了未授权、已失效或不存在的切片: {invalid_ids}"
            checks_list.append(SentenceCheck(sent, cited, False, reason))
            failed_reasons.append(reason)
            continue

        source_blob = _normalize_fact_text(
            "\n".join(valid_map[cid].content for cid in cited)
        ).lower()
        fact_tokens = extract_fact_tokens(sent)
        missing_facts = sorted(t for t in fact_tokens if not _token_supported_in_source(t, source_blob))
        if missing_facts:
            reason = f"第 {idx} 句中的硬事实标记未在所引切片原文中出现: {missing_facts}"
            checks_list.append(SentenceCheck(sent, cited, False, reason))
            failed_reasons.append(reason)
            continue

        checks_list.append(SentenceCheck(sent, cited, True, None))
        passed_sentences.append(sent)

    if not failed_reasons:
        return VerificationResult(
            passed=True,
            action="accept",
            verified_text="\n".join(passed_sentences),
            checks=tuple(checks_list),
            failed_reasons=(),
        )

    if attempt <= max_regenerations:
        return VerificationResult(
            passed=False,
            action="regenerate",
            verified_text="",
            checks=tuple(checks_list),
            failed_reasons=tuple(failed_reasons),
        )

    if passed_sentences:
        return VerificationResult(
            passed=False,
            action="filtered",
            verified_text="\n".join(passed_sentences),
            checks=tuple(checks_list),
            failed_reasons=tuple(failed_reasons),
        )

    return VerificationResult(
        passed=False,
        action="refuse",
        verified_text=refusal_text,
        checks=tuple(checks_list),
        failed_reasons=tuple(failed_reasons),
    )


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    evidence = [
        EvidenceChunk(
            chunk_id="p.1",
            kb_id="kb_public",
            content="按gateway-spec.md（版本 1.2.3 / v0.8.0）：错误码 HTTP-400，时限 15-30 分钟，限流 2000，比例 62％，见 https://example.org。",
            is_live=True,
        ),
    ]

    # 自检 1：含 URL、全角百分号、区间与带点角标的合法句正常通过
    good = "见 https://example.org。[p.1]\n按gateway-spec.md（1.2.3）时限 15-30 分钟，限流 2000，比例 62%。[p.1]"
    res_ok = verify_draft_citations(good, evidence, allowed_kbs=("kb_public",))
    assert res_ok.passed and res_ok.action == "accept" and len(res_ok.checks) == 2

    # 自检 2：句末点号数字、多段版本、区间右端、全角百分号与多段错误码篡改均被拦截
    for bad in (
        "限流 5000.[p.1]",
        "版本 9.8.7。[p.1]",
        "时限 15-90 分钟。[p.1]",
        "金额 62 元。[p.1]",
        "错误码 API-ERR-9999。[p.1]",
    ):
        assert verify_draft_citations(bad, evidence, allowed_kbs=("kb_public",)).action == "regenerate", bad

    print("自检通过：URL/文件名/带点角标分句无残留 | 句末点号/多段版本/区间/全角%/多段错误码篡改全拦截")
