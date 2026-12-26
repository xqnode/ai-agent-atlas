"""IndexNow CLI 4 道安全护栏与静态 Key 文件一致性单元测试（零第三方依赖）。"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "push_indexnow.py"

spec = importlib.util.spec_from_file_location("push_indexnow", SCRIPT_PATH)
assert spec and spec.loader
push_indexnow = importlib.util.module_from_spec(spec)
sys.modules["push_indexnow"] = push_indexnow
spec.loader.exec_module(push_indexnow)


class TestIndexNowGuardrails(unittest.TestCase):
    def test_static_key_file_matches_constant_without_bom_or_whitespace(self) -> None:
        key = push_indexnow.INDEXNOW_KEY
        self.assertRegex(key, r"^[a-zA-Z0-9-]{8,128}$")
        key_file = ROOT / "site" / "public" / f"{key}.txt"
        self.assertTrue(key_file.is_file(), f"缺少静态 IndexNow Key 文件: {key_file}")
        raw = key_file.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "Key 文件禁止含 UTF-8 BOM")
        self.assertEqual(raw.decode("utf-8"), key, "Key 文件必须与代码常量严格一致且无多余空白/换行")

    def test_normalize_urls_locks_origin_and_drops_dirty_inputs(self) -> None:
        host, urls, skipped = push_indexnow.normalize_indexnow_urls(
            [
                "/",
                "/book/01-input-and-knowledge/01-context-and-kv-cache/#section",
                "https://atlas.codenice.cn/book/01-input-and-knowledge/01-context-and-kv-cache/",
                "http://atlas.codenice.cn/downgrade/",
                "https://evil.example.com/book/",
                "//evil.example.com/protocol-relative",
                "javascript:alert(1)",
                "not-a-url",
            ],
            origin="https://atlas.codenice.cn",
        )
        self.assertEqual(host, "atlas.codenice.cn")
        self.assertEqual(
            urls,
            [
                "https://atlas.codenice.cn/",
                "https://atlas.codenice.cn/book/01-input-and-knowledge/01-context-and-kv-cache/",
            ],
        )
        self.assertEqual(len(skipped), 5)

    def test_cli_rejects_missing_value_swallowing_next_flag(self) -> None:
        for bad_argv in (
            ["--url", "--dry-run"],
            ["--origin", "--skip-key-check"],
            ["--endpoint", "--dry-run"],
            ["--sitemap-file"],
            ["--url="],
            ["--unknown-flag"],
            ["--endpoint", "ftp://api.indexnow.org/indexnow"],
            ["--origin", "file:" + "///etc/passwd"],
        ):
            with self.subTest(argv=bad_argv):
                with self.assertRaises(ValueError):
                    push_indexnow.parse_cli_args(bad_argv)

    def test_parse_sitemap_locs_decodes_xml_entities(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://atlas.codenice.cn/</loc></url>
  <url><loc>https://atlas.codenice.cn/book/?a=1&amp;b=2</loc></url>
</urlset>"""
        locs = push_indexnow.parse_sitemap_locs(xml)
        self.assertEqual(
            locs,
            [
                "https://atlas.codenice.cn/",
                "https://atlas.codenice.cn/book/?a=1&b=2",
            ],
        )

    def test_build_payloads_chunks_batches_correctly(self) -> None:
        payloads, skipped, total = push_indexnow.build_indexnow_payloads(
            ["/a/", "/b/", "/c/"],
            origin="https://atlas.codenice.cn",
            batch_size=2,
        )
        self.assertEqual(skipped, [])
        self.assertEqual(total, 3)
        self.assertEqual(len(payloads), 2)
        self.assertEqual(len(payloads[0]["urlList"]), 2)
        self.assertEqual(len(payloads[1]["urlList"]), 1)
        self.assertEqual(
            payloads[0]["keyLocation"],
            f"https://atlas.codenice.cn/{push_indexnow.INDEXNOW_KEY}.txt",
        )

    def test_verify_live_key_file_rejects_404_and_mismatch(self) -> None:
        with patch.object(push_indexnow, "_http_get_text", return_value=(404, "Not Found")):
            with self.assertRaises(RuntimeError):
                push_indexnow.verify_live_key_file("https://atlas.codenice.cn")

        with patch.object(push_indexnow, "_http_get_text", return_value=(302, "")):
            with self.assertRaises(RuntimeError):
                push_indexnow.verify_live_key_file("https://atlas.codenice.cn")

        with patch.object(push_indexnow, "_http_get_text", return_value=(200, "wrong-key")):
            with self.assertRaises(RuntimeError):
                push_indexnow.verify_live_key_file("https://atlas.codenice.cn")

        with patch.object(
            push_indexnow,
            "_http_get_text",
            return_value=(200, push_indexnow.INDEXNOW_KEY),
        ):
            push_indexnow.verify_live_key_file("https://atlas.codenice.cn")

    def test_invalid_port_and_malformed_ipv6_are_handled_safely(self) -> None:
        with self.assertRaises(ValueError):
            push_indexnow.normalize_origin("https://atlas.codenice.cn:bad")
        with self.assertRaises(ValueError):
            push_indexnow.normalize_origin("https://user:pass@atlas.codenice.cn")
        with self.assertRaises(ValueError):
            push_indexnow.normalize_endpoint("https://api.indexnow.org:bad/indexnow")

        host, urls, skipped = push_indexnow.normalize_indexnow_urls(
            ["/", "https://[::1/bad-ipv6", "https://atlas.codenice.cn:bad/p/"],
            origin="https://atlas.codenice.cn",
        )
        self.assertEqual(host, "atlas.codenice.cn")
        self.assertEqual(urls, ["https://atlas.codenice.cn/"])
        self.assertEqual(len(skipped), 2)

    def test_no_redirect_handler_refuses_silent_redirect_follow(self) -> None:
        handler = push_indexnow._NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://example.com"))


if __name__ == "__main__":
    unittest.main()
