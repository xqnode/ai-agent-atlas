import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "build_indexes.py"

spec = importlib.util.spec_from_file_location("build_indexes", SCRIPT_PATH)
assert spec and spec.loader
build_indexes = importlib.util.module_from_spec(spec)
sys.modules["build_indexes"] = build_indexes
spec.loader.exec_module(build_indexes)


class TestIndexAndComplianceGates(unittest.TestCase):
    def test_repo_passes_all_compliance_checks(self) -> None:
        errors: list[str] = []
        build_indexes.check_redlines_and_utf8(errors)
        build_indexes.check_sidebar(errors)
        build_indexes.check_links(errors)
        build_indexes.check_llms_sync(errors)
        self.assertEqual(errors, [], f"合规门禁发现问题: {errors}")

    def test_redline_patterns_catch_dirty_inputs(self) -> None:
        dirty_samples = [
            "这是 " + "20" + "26" + " 最新指南",
            "冲刺 " + "26" + "年春招",
            "export " + "OPENAI" + "_API_KEY=sk-test",
            "demo project " + "uav-" + "inspection",
            "demo project " + "freight-" + "proof",
            "D:" + "\\" + "CodeDemos" + "\\" + "secret",
            "file:" + "///" + "C:/" + "Users/test/a.md",
        ]
        for sample in dirty_samples:
            matched = any(pat.search(sample) for _, pat in build_indexes.FORBIDDEN_PATTERNS)
            self.assertTrue(matched, f"红线规则未拦截脏输入: {sample!r}")

    def test_clean_samples_do_not_false_positive(self) -> None:
        clean_samples = [
            "export LLM_API_KEY=demo-key",
            "export LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1",
            "参考目录 book/01-input-and-knowledge/README.md",
            "SQL 权限硬隔离与 8 线程并发幂等",
        ]
        for sample in clean_samples:
            matched = any(pat.search(sample) for _, pat in build_indexes.FORBIDDEN_PATTERNS)
            self.assertFalse(matched, f"红线规则误报正常文本: {sample!r}")


if __name__ == "__main__":
    unittest.main()
