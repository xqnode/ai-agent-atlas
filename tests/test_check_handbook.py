import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "check_handbook.py"

spec = importlib.util.spec_from_file_location("check_handbook", SCRIPT_PATH)
assert spec and spec.loader
check_handbook = importlib.util.module_from_spec(spec)
sys.modules["check_handbook"] = check_handbook
spec.loader.exec_module(check_handbook)


class TestCheckHandbook(unittest.TestCase):
    def test_catches_real_historical_ai_slop_and_syntax_errors(self) -> None:
        dirty_doc = """# 测试章节

很多团队上线后往往不是因为模型贵，而是因为开头塞了时间。

## 为什么会这样？

**结论：**这是机械结论标签——还带了破折号。

第一件事很复杂；第二件事也很复杂；第三件事依然复杂，把它们拼成超长公文排比句子。

## 怎么排查？

<p align="center"><img src="01.png"></p>
<p align="center"><img src="02.png"></p>
<p align="center"><img src="03.png"></p>
<p align="center"><img src="04.png"></p>
<p align="center"><img src="05.png"></p>
<p align="center"><img src="06.png"></p>

## 为什么缓存失效？

```python
def broken(:
    pass
```

## 怎么解决？

```json
// 非法注释 json
{"a": 1}
{"b": 2}
```

把不同方案放一起高下立判。
"""
        findings = check_handbook.lint_chapter(dirty_doc)
        rules = {f.rule for f in findings}
        for expected in (
            "unanchored-crowd",
            "empty-flip",
            "mechanical-label",
            "em-dash",
            "official-semicolon",
            "guide-filler",
            "python-syntax",
            "json-syntax",
            "question-h2-ratio",
            "image-density",
        ):
            self.assertIn(expected, rules, f"未拦截预期规则: {expected}, 实际命中: {rules}")

    def test_three_tier_severity_and_heading_checks(self) -> None:
        doc = """# 第 02 章: 企业级 RAG——为什么召回 100% 仍答错?

## 检索指标拆解

反常不在可答题上，而在另外 18 道不该答的题。召回更多，只代表模型拿到材料，不代表足以支持答案。摘要适合做导航，不适合替代原文。

这里混用了半角标点,导致中文标点不统一。系统同时使用了“双引号”和「直角引号」。

下面是一句很长的话（括号里塞进了一大段超过二十五个字的补充说明把主干劈开了），而且前面还没完，接着又拼了一段很长的解释，最后一口气拖到九十多字也不打句号，读起来非常憋气。

第一段带分号；这里又有一句。

第二段带分号；这里又有一句。

第三段带分号；这里又有一句。

第四段带分号；这里又有一句。

第五段带分号；这里又有一句。

这里不是配置问题，而是架构问题。这里并非网络抖动，而是超时过短。这里不在前端，而在后端。
"""
        findings = check_handbook.lint_chapter(doc)
        by_sev = {
            sev: {f.rule for f in findings if f.severity == sev}
            for sev in ("ERROR", "WARN", "INFO")
        }
        # Hard deterministic defects stay ERROR (including heading checks)
        self.assertIn("em-dash", by_sev["ERROR"])
        self.assertIn("halfwidth-punct", by_sev["ERROR"])
        self.assertIn("epigram-slogan", by_sev["ERROR"])
        # Confirm line 1 heading was checked for both em-dash and halfwidth-punct
        heading_rules = {f.rule for f in findings if f.line == 1}
        self.assertIn("em-dash", heading_rules)
        self.assertIn("halfwidth-punct", heading_rules)

        # Quote mismatch stays WARN (--strict)
        self.assertIn("mixed-quotes", by_sev["WARN"])

        # Fluency & soft epigram clues stay non-blocking INFO (never block --strict)
        for info_rule in (
            "epigram-clue",
            "long-paren",
            "long-sentence",
            "semicolon-density",
            "rhetorical-flip-density",
        ):
            self.assertIn(info_rule, by_sev["INFO"], f"预期 INFO 规则未命中: {info_rule}, 实际: {by_sev}")
            self.assertNotIn(info_rule, by_sev["ERROR"])
            self.assertNotIn(info_rule, by_sev["WARN"])

    def test_normal_engineering_sentences_and_tech_parens_have_zero_blocking_errors(self) -> None:
        doc = """# 正常技术说明

## 选型边界与复杂度表达

SQLite 适合单机演示，不适合多节点高并发写入。健康检查返回 200 只说明进程存活，不说明下游模型接口可用。

追踪字段 `trace_id` 不在请求体里，而在 HTTP 请求头里。时间复杂度为 O(n)级别，调用 foo()返回空，流程见图(a)所示。

在自回归 Transformer 中，因果自注意力（Causal Self-Attention）配合缓存感知路由（例如 Cache-Aware Routing 策略）能稳定提升吞吐。
"""
        findings = check_handbook.lint_chapter(doc)
        blocking = [f for f in findings if f.severity in ("ERROR", "WARN")]
        self.assertEqual(blocking, [], f"正常工程表述触发阻断误报: {blocking}")

    def test_clean_technical_chapter_has_zero_false_positives(self) -> None:
        clean_doc = """# 第 01 章：Context 工程与 KV Cache

排查多轮工具调用的账单时，如果响应里的 `cached_tokens` 始终为 0，先抓两轮真实请求 JSON 做 diff。

## 前缀缓存为什么一碰头部就失效？

主流推理引擎按 Token 0 起的连续前缀匹配 KV 块。只要最前面的系统提示词塞了秒级时间戳，整段前缀就会重新计算。

<p align="center"><img src="../../diagrams/context-kv-cache/01.png" width="560" alt="前缀对比"></p>

## 双水位滞回折叠实现

未达到 80% 高水位时原样追加历史，触线后再一次性折回 50% 低水位。

```python
def need_compact(used: int, limit: int, high: float = 0.8) -> bool:
    return used > int(limit * high)
```

## 集群前缀亲和路由

多副本部署时按 `thread_id` 做一致性哈希路由，避免连续两轮请求打到不同显存节点。

## 线上四步排查顺序

先看 `cached_tokens`，再查单条工具返回字节数，最后核对路由与无效重试。
"""
        findings = check_handbook.lint_chapter(clean_doc)
        self.assertEqual(findings, [], f"正常技术章节触发误报: {findings}")

    def test_catches_subjective_pain_filler_and_opening_bare_ref(self) -> None:
        bad_doc = (
            "# 第 03 章：测试\n\n"
            "新会话一开场用户体验会明显打折，上限一到很快就会冒出三类更棘手的故障，甚至带来更大的麻烦。\n\n"
            "上游框架在 mem0 #4505、graphiti #2025 里已经多次踩坑。\n\n"
            "## 正文小节\n\n"
            "具体排查记录见 mem0 #4505 与 `ERR-4092`。\n"
        )
        findings = check_handbook.lint_chapter(bad_doc)
        error_rules = [f.rule for f in findings if f.severity == "ERROR"]
        warn_rules = [(f.rule, f.line) for f in findings if f.severity == "WARN"]
        self.assertIn("guide-filler", error_rules)
        self.assertIn(("opening-bare-ref", 5), warn_rules)
        # Body section after first H2 must NOT trigger opening-bare-ref
        self.assertNotIn(("opening-bare-ref", 9), warn_rules)

    def test_zero_false_positive_on_grounded_opening_and_inline_ref(self) -> None:
        clean_doc = (
            "# 第 03 章：测试\n\n"
            "新客体验打折活动与线上日志排查记录均在库中可查，行内标识 `#4505` 不应误报。\n\n"
            "## 正文小节\n\n"
            "上游修复见 PR #4505。\n"
        )
        findings = check_handbook.lint_chapter(clean_doc)
        self.assertEqual([f for f in findings if f.severity in ("ERROR", "WARN")], [])


if __name__ == "__main__":
    unittest.main()
