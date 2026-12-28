"""VitePress 静态站构建路由映射、安全护栏与全站 SEO/链接/锚点/实体三元组审计回归测试。"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "build_site.py"

spec = importlib.util.spec_from_file_location("build_site", SCRIPT_PATH)
assert spec and spec.loader
build_site = importlib.util.module_from_spec(spec)
sys.modules["build_site"] = build_site
spec.loader.exec_module(build_site)

HAS_VITEPRESS = build_site.vitepress_available(ROOT)
REQUIRE_BUILD_TESTS = os.environ.get("ATLAS_REQUIRE_SITE_BUILD_TESTS") == "1"


class TestSitePureHelpers(unittest.TestCase):
    """纯 Python 零第三方依赖逻辑与审计护栏单元测试（Python 3.10+ 通用）。"""

    def test_route_mapping_produces_clean_directory_urls(self) -> None:
        cases = {
            "README.md": "/",
            "CHANGELOG.md": "/changelog/",
            "CONTRIBUTING.md": "/contributing/",
            "book/README.md": "/book/",
            "book/00-start/README.md": "/book/00-start/",
            "book/01-input-and-knowledge/01-context-and-kv-cache.md": "/book/01-input-and-knowledge/01-context-and-kv-cache/",
            "diagrams/architecture-layers/README.md": "/diagrams/architecture-layers/",
            "interview/top-20-questions.md": "/interview/top-20-questions/",
            "starters/01-rag-hybrid-acl/README.md": "/starters/01-rag-hybrid-acl/",
            "snippets/README.md": "/snippets/",
        }
        for rel, expected in cases.items():
            self.assertEqual(build_site.md_rel_to_route(rel), expected)

    def test_expected_routes_include_all_markdown_and_21_snippet_pages(self) -> None:
        routes = build_site.discover_expected_routes(ROOT)
        self.assertEqual(len(routes), len(set(routes)))
        self.assertIn("/", routes)
        self.assertIn("/diagrams/", routes)
        self.assertIn("/snippets/", routes)
        self.assertIn("/snippets/harness_durable_checkpoint_guard/", routes)
        self.assertIn("/snippets/sse_cancel_and_truncation/", routes)
        self.assertIn("/book/04-runtime-and-evals/10-harness-engineering-and-checkpoint-recovery/", routes)
        self.assertGreaterEqual(len(routes), 60)

    def test_normalize_base_url_handles_root_and_subpath(self) -> None:
        self.assertEqual(
            build_site.normalize_base_url("https://atlas.codenice.cn"),
            ("https://atlas.codenice.cn/", "https://atlas.codenice.cn", ""),
        )
        self.assertEqual(
            build_site.normalize_base_url("https://xqnode.github.io/ai-agent-atlas"),
            (
                "https://xqnode.github.io/ai-agent-atlas/",
                "https://xqnode.github.io",
                "/ai-agent-atlas",
            ),
        )
        with self.assertRaises(ValueError):
            build_site.normalize_base_url("ftp://atlas.codenice.cn/")

    def test_validate_output_dir_blocks_dangerous_targets_without_deleting(self) -> None:
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT, ROOT)
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT.parent, ROOT)
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT / "book", ROOT)
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT / "site", ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            foreign = Path(tmp) / "existing_dir"
            foreign.mkdir()
            sentinel = foreign / "keep.txt"
            sentinel.write_text("important", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_site.validate_output_dir(foreign, ROOT)
            self.assertTrue(sentinel.is_file())

    def test_audit_site_catches_missing_seo_broken_anchor_and_external_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bad_site"
            out.mkdir()
            (out / "index.html").write_text(
                '<!doctype html><html><head><title>Home</title>'
                '<script src="https://cdn.example.com/evil.js"></script></head>'
                '<body><h1>Home</h1><a href="#missing-anchor">jump</a></body></html>',
                encoding="utf-8",
            )
            errors = build_site.audit_site(out, base_url="https://atlas.codenice.cn/")
            joined = "\n".join(errors)
            self.assertIn("缺少 description", joined)
            self.assertIn("canonical 异常", joined)
            self.assertIn("缺少 JSON-LD", joined)
            self.assertIn("禁止外部运行时脚本", joined)
            self.assertIn("站内失效锚点", joined)
            self.assertIn("缺少可见实体三元组", joined)

    def test_audit_site_rejects_missing_subpath_prefix_and_stray_cname(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bad_subpath"
            (out / "book").mkdir(parents=True)
            (out / "CNAME").write_text("atlas.codenice.cn", encoding="utf-8")
            (out / "index.html").write_text(
                '<!doctype html><html><head><title>Home</title></head>'
                '<body><h1>Home</h1><a href="/book/">missing-prefix</a></body></html>',
                encoding="utf-8",
            )
            (out / "book" / "index.html").write_text(
                '<!doctype html><html><head><title>Book</title></head>'
                '<body><h1>Book</h1></body></html>',
                encoding="utf-8",
            )
            errors = build_site.audit_site(
                out,
                base_url="https://xqnode.github.io/ai-agent-atlas/",
                include_cname=False,
            )
            joined = "\n".join(errors)
            self.assertIn("[站内死链] index.html -> /book/", joined)
            self.assertIn("[禁止残留 CNAME]", joined)


class TestEndToEndSiteBuild(unittest.TestCase):
    @unittest.skipUnless(
        HAS_VITEPRESS or REQUIRE_BUILD_TESTS,
        "未安装 site/node_modules（VitePress）时跳过全站构建端到端测试",
    )
    def test_full_vitepress_build_and_audit_root_domain_and_subpath(self) -> None:
        try:
            self._run_full_vitepress_build_and_audit()
        finally:
            # Restore root-domain staging metadata so local `npm --prefix site run preview` stays aligned with `_site/`
            node_bin = build_site.shutil.which("node")
            prep_script = ROOT / "site" / "scripts" / "prepare-content.mjs"
            if node_bin and prep_script.is_file():
                build_site.subprocess.run(
                    [node_bin, str(prep_script), "--base-url", build_site.DEFAULT_BASE_URL],
                    cwd=str(ROOT),
                    capture_output=True,
                    check=False,
                )

    def _run_full_vitepress_build_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Custom domain build (atlas.codenice.cn)
            root_out = Path(tmp) / "site_root"
            summary = build_site.build_site(
                root=ROOT,
                out_dir=root_out,
                base_url="https://atlas.codenice.cn/",
                include_cname=True,
                run_audit=False,
            )
            self.assertGreaterEqual(summary["page_count"], 60)
            errors = build_site.audit_site(
                root_out,
                base_url="https://atlas.codenice.cn/",
                expected_routes=summary["routes"],
                public_dir=ROOT / "site" / "public",
                include_cname=True,
            )
            self.assertEqual(errors, [], f"全站审计发现异常: {errors}")

            # Verify CNAME, BingSiteAuth.xml, Baidu verify, IndexNow key, 404, .nojekyll, llms.txt
            self.assertEqual((root_out / "CNAME").read_text(encoding="utf-8").strip(), "atlas.codenice.cn")
            bing_auth = root_out / "BingSiteAuth.xml"
            self.assertTrue(bing_auth.is_file())
            self.assertFalse(bing_auth.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertIn(build_site.BING_SITE_VERIFICATION, bing_auth.read_text(encoding="utf-8"))

            baidu_auth = root_out / f"baidu_verify_{build_site.BAIDU_SITE_VERIFICATION}.html"
            self.assertTrue(baidu_auth.is_file())
            self.assertFalse(baidu_auth.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(baidu_auth.read_text(encoding="utf-8"), "10b49edc4d7aa34400981bcdf1600103")

            indexnow_key = root_out / "d3572c221367d73a788ab31b33290703.txt"
            self.assertTrue(indexnow_key.is_file())
            self.assertEqual(indexnow_key.read_text(encoding="utf-8"), "d3572c221367d73a788ab31b33290703")

            self.assertTrue((root_out / "404.html").is_file())
            self.assertTrue((root_out / ".nojekyll").is_file())
            self.assertTrue((root_out / "llms.txt").is_file())

            # Verify Home landing has dynamic stats, interactive 12-module map, zero stale counts & zero old teal
            home_html = (root_out / "index.html").read_text(encoding="utf-8")
            self.assertIn(f'name="google-site-verification" content="{build_site.GOOGLE_SITE_VERIFICATION}"', home_html)
            self.assertIn(f'name="msvalidate.01" content="{build_site.BING_SITE_VERIFICATION}"', home_html)
            self.assertIn(f'name="baidu-site-verification" content="{build_site.BAIDU_SITE_VERIFICATION}"', home_html)
            self.assertIn("四层 12 模块架构地图", home_html)
            self.assertIn("21 段", home_html)
            self.assertNotIn("12 段防坑代码", home_html)
            self.assertNotIn("#164A3B", home_html.upper())
            # Verify all 7 legacy README section anchors exist on Home + Docsify open-redirect origin lock
            for legacy_id in (
                "速通路线",
                "全书-6-卷体系目录",
                "核心图鉴预览",
                "3-分钟本机跑通",
                "能力边界说明",
                "持续更新路线图",
                "架构拆解与延伸实战",
            ):
                self.assertIn(f'id="{legacy_id}"', home_html)
            self.assertIn("location.origin", home_html)

            # Verify Ch01 static HTML contains real SSR Chinese prose, math HTML, legacy underscore anchor, entity triad & zero CDN
            ch01_html = (
                root_out
                / "book"
                / "01-input-and-knowledge"
                / "01-context-and-kv-cache"
                / "index.html"
            ).read_text(encoding="utf-8")
            self.assertIn("前缀缓存", ch01_html)
            self.assertIn("程序员青戈", ch01_html)
            self.assertIn("ai-agent-atlas", ch01_html)
            self.assertIn("ai.codenice.cn", ch01_html)
            self.assertIn("<i>Q</i><sub><i>i</i></sub>", ch01_html)
            self.assertIn('id="第一步-按-tool_call_id-打包不可拆分原子组"', ch01_html)
            self.assertNotIn("cdn.jsdelivr.net", ch01_html)
            self.assertIn('href="/book/01-input-and-knowledge/"', ch01_html)
            self.assertIn("https://atlas.codenice.cn/book/01-input-and-knowledge/", ch01_html)
            self.assertIn("复制 Markdown（喂给 AI）", ch01_html)

            # Verify /diagrams/ renders bespoke editorial vector cover card wall for all 14 sets
            diagrams_html = (root_out / "diagrams" / "index.html").read_text(encoding="utf-8")
            self.assertIn("atlas-diagram-wall", diagrams_html)
            self.assertIn('data-diagram-slug="harness-4-layers"', diagrams_html)

            # Verify in-site Shiki snippet source pages exist and link back to chapters
            snippet_html = (
                root_out / "snippets" / "harness_durable_checkpoint_guard" / "index.html"
            ).read_text(encoding="utf-8")
            self.assertIn("harness_durable_checkpoint_guard.py", snippet_html)
            self.assertIn("DurableHarnessStore", snippet_html)
            self.assertIn("/book/04-runtime-and-evals/10-harness-engineering-and-checkpoint-recovery/", snippet_html)

            # Verify sitemap puts canonical home URL first
            sitemap_text = (root_out / "sitemap.xml").read_text(encoding="utf-8")
            first_loc_idx = sitemap_text.index("<loc>")
            self.assertTrue(
                sitemap_text[first_loc_idx:].startswith("<loc>https://atlas.codenice.cn/</loc>")
            )

            # Verify section-level Chinese search index covers deep Ch05 & Ch10 content & snippets
            idx_data = json.loads((root_out / "search-index.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item["url"] == "/interview/top-20-questions/" for item in idx_data["pages"]))
            ch05_text = " ".join(
                s["content"]
                for s in idx_data["sections"]
                if s["route"] == "/book/02-orchestration-and-model/05-multi-agent-collaboration-and-boundaries/"
            )
            for deep_term in ("不可伪造信封", "并行盲审", "标签保序"):
                self.assertIn(deep_term, ch05_text)
            self.assertTrue(
                any(
                    s["category"] == "源码" and s["route"] == "/snippets/harness_durable_checkpoint_guard/"
                    for s in idx_data["sections"]
                )
            )

            # Verify custom domain + --no-cname builds and audits cleanly
            nocname_out = Path(tmp) / "site_nocname"
            nocname_summary = build_site.build_site(
                root=ROOT,
                out_dir=nocname_out,
                base_url="https://atlas.codenice.cn/",
                include_cname=False,
                run_audit=False,
            )
            self.assertFalse((nocname_out / "CNAME").exists())
            nocname_errors = build_site.audit_site(
                nocname_out,
                base_url="https://atlas.codenice.cn/",
                expected_routes=nocname_summary["routes"],
                public_dir=ROOT / "site" / "public",
                include_cname=False,
            )
            self.assertEqual(nocname_errors, [], f"自定义域名 --no-cname 审计异常: {nocname_errors}")

            # 2. Subpath build compatibility (xqnode.github.io/ai-agent-atlas/)
            sub_out = Path(tmp) / "site_subpath"
            sub_summary = build_site.build_site(
                root=ROOT,
                out_dir=sub_out,
                base_url="https://xqnode.github.io/ai-agent-atlas/",
                include_cname=False,
                run_audit=False,
            )
            sub_errors = build_site.audit_site(
                sub_out,
                base_url="https://xqnode.github.io/ai-agent-atlas/",
                expected_routes=sub_summary["routes"],
                public_dir=ROOT / "site" / "public",
                include_cname=False,
            )
            self.assertEqual(sub_errors, [], f"子路径构建审计异常: {sub_errors}")
            self.assertFalse((sub_out / "CNAME").exists())

            # 3. Extra HTML webmaster verification file in public_dir must NOT break content audit
            custom_public = Path(tmp) / "public_with_baidu"
            custom_public.mkdir()
            for f in (ROOT / "site" / "public").iterdir():
                if f.is_file():
                    (custom_public / f.name).write_bytes(f.read_bytes())
            baidu_file = custom_public / "baidu_verify_demo123.html"
            baidu_file.write_text("demo123", encoding="utf-8")
            (root_out / baidu_file.name).write_bytes(baidu_file.read_bytes())
            baidu_errors = build_site.audit_site(
                root_out,
                base_url="https://atlas.codenice.cn/",
                expected_routes=summary["routes"],
                public_dir=custom_public,
                include_cname=True,
            )
            self.assertEqual(baidu_errors, [], f"含 HTML 站长验证文件时审计异常: {baidu_errors}")


if __name__ == "__main__":
    unittest.main()
