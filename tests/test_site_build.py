"""静态多页站核心变换逻辑与全站构建后 SEO/链接审计回归测试。"""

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

try:
    import markdown_it  # noqa: F401
    import pygments  # noqa: F401

    HAS_SITE_DEPS = True
except ImportError:
    HAS_SITE_DEPS = False

REQUIRE_BUILD_TESTS = os.environ.get("ATLAS_REQUIRE_SITE_BUILD_TESTS") == "1"


class TestSitePureHelpers(unittest.TestCase):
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
        }
        for rel, expected in cases.items():
            self.assertEqual(build_site.md_rel_to_route(rel), expected)

    def test_extract_clean_description_skips_nav_and_empty_fallbacks(self) -> None:
        sample = """# 测试章节

[返回首页](../README.md) · [全书地图](../book/README.md)

> [!TIP]
> 提示信息

生产环境开启跨请求前缀缓存时，只要系统提示词开头混入秒级时间字段，整段历史前缀就会失配重算。
"""
        desc = build_site.extract_clean_description(sample, "测试章节", "book/demo.md")
        self.assertIn("前缀缓存", desc)
        self.assertNotIn("返回首页", desc)

        empty_doc = "# 空章节\n\n[返回首页](../README.md)\n"
        fallback = build_site.extract_clean_description(empty_doc, "空章节", "book/empty.md")
        self.assertIn("空章节", fallback)
        self.assertIn("ai-agent-atlas", fallback)

    def test_inline_math_renders_formulas_without_touching_currency(self) -> None:
        prose = "第 $i$ 个 Token 计算 $Q_i$ 与 $(2000 + 30000) \\times 15 \\div 2$，费用从 $5 涨到 $10。"
        rendered = build_site.replace_inline_math_in_text(prose)
        self.assertIn('<span class="math-inline"><i>i</i></span>', rendered)
        self.assertIn("<i>Q</i><sub><i>i</i></sub>", rendered)
        self.assertIn("&times;", rendered)
        self.assertIn("&divide;", rendered)
        self.assertIn("费用从 $5 涨到 $10。", rendered)

    def test_nested_alert_loose_task_list_and_comparison_math_render_valid_html(self) -> None:
        raw = (
            "<blockquote>\n<p>[!TIP]\n外层提示</p>\n"
            "<blockquote>\n<p>内层引用</p>\n</blockquote>\n"
            "<p>尾部说明</p>\n</blockquote>\n"
            "<ul>\n<li>\n<p>[ ] 宽松未勾选</p>\n</li>\n<li>\n<p>[x] 宽松已勾选</p>\n</li>\n</ul>\n"
            "<p>条件 $x &lt; y$ 成立。</p>\n"
        )
        rewritten, _ = build_site.rewrite_article_html(
            raw,
            current_md_rel="book/demo.md",
            base_path="",
            base_url="https://atlas.codenice.cn/",
        )
        self.assertIn("<blockquote>\n<p>内层引用</p>\n</blockquote>\n<p>尾部说明</p></aside>", rewritten)
        self.assertNotIn("</blockquote>\n</aside>\n<p>尾部说明", rewritten)
        self.assertEqual(rewritten.count('class="task-list-item"'), 2)
        self.assertIn('checked="checked"', rewritten)
        self.assertIn('<span class="math-inline"><i>x</i> &lt; <i>y</i></span>', rewritten)

    def test_html_rewriter_handles_links_images_alerts_and_zoom_exclusion(self) -> None:
        raw = """
<blockquote>
<p>[!WARNING]
注意边界说明。</p>
</blockquote>
<h2>核心机制</h2>
<p><a href="../../snippets/prompt_cache_budget.py">源码</a> · <a href="../README.md#map">地图</a></p>
<p><img src="01.png" alt="独立图鉴"></p>
<p><a href="02.md"><img src="02.png" alt="链接缩略图"></a></p>
<pre><code>$Q_i$ should stay untouched</code></pre>
"""
        rewritten, toc = build_site.rewrite_article_html(
            raw,
            current_md_rel="diagrams/architecture-layers/README.md",
            base_path="",
            base_url="https://atlas.codenice.cn/",
        )
        self.assertIn('class="atlas-callout atlas-callout-warning"', rewritten)
        self.assertIn(
            'href="https://github.com/xqnode/ai-agent-atlas/blob/main/snippets/prompt_cache_budget.py"',
            rewritten,
        )
        self.assertIn('href="/diagrams/#map"', rewritten)
        self.assertIn('src="/diagrams/architecture-layers/01.png"', rewritten)
        self.assertIn('data-zoomable="true"', rewritten)
        # Image wrapped in <a> must NOT be hijacked by lightbox zoom
        self.assertNotIn('alt="链接缩略图" loading="lazy" decoding="async" data-zoomable="true"', rewritten)
        self.assertIn("$Q_i$ should stay untouched", rewritten)
        self.assertEqual(len(toc), 1)
        self.assertEqual(toc[0].text, "核心机制")

    def test_chinese_cross_page_anchor_is_encoded_once_not_double_encoded(self) -> None:
        raw = '<p><a href="b.md#%E4%B8%AD%E6%96%87">中文锚点</a></p>'
        rewritten, _ = build_site.rewrite_article_html(
            raw,
            current_md_rel="book/a.md",
            base_path="",
            base_url="https://atlas.codenice.cn/",
        )
        self.assertIn('href="/book/b/#%E4%B8%AD%E6%96%87"', rewritten)
        self.assertNotIn("%25E4", rewritten)

    def test_validate_output_dir_blocks_dangerous_targets_without_deleting(self) -> None:
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT, ROOT)
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT.parent, ROOT)
        with self.assertRaises(ValueError):
            build_site.validate_output_dir(ROOT / "book", ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            foreign = Path(tmp) / "existing_dir"
            foreign.mkdir()
            sentinel = foreign / "keep.txt"
            sentinel.write_text("important", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_site.validate_output_dir(foreign, ROOT)
            self.assertTrue(sentinel.is_file())

    def test_sidebar_and_navbar_parsers_work_on_real_repo_files(self) -> None:
        groups, flat = build_site.parse_sidebar(
            (ROOT / "_sidebar.md").read_text(encoding="utf-8"),
            base_path="",
        )
        self.assertGreaterEqual(len(groups), 8)
        self.assertGreaterEqual(len(flat), 20)
        self.assertEqual(flat[0].route, "/")

        nav = build_site.parse_navbar(
            (ROOT / "_navbar.md").read_text(encoding="utf-8"),
            base_path="",
        )
        self.assertGreaterEqual(len(nav), 6)
        self.assertTrue(any(item.external and "ai.codenice.cn" in item.href for item in nav))

    def test_editorial_gallery_home_hero_and_plain_text_cleanup(self) -> None:
        raw_md = "# 标题\n\n| 列一 | 列二 |\n| :--- | :---: |\n| 值一 | 值二 |\n"
        plain = build_site.extract_plain_text(raw_md)
        self.assertNotIn("# ", plain)
        self.assertNotIn(":---", plain)
        self.assertIn("标题", plain)
        self.assertIn("值二", plain)

        gallery_raw = (
            "<h1>专题图鉴</h1>\n"
            '<p><a href="../../README.md">返回首页</a> · <a href="../../book/README.md">全书地图</a></p>\n'
            "<table><thead><tr><th>图 01</th><th>图 02</th></tr></thead>"
            '<tbody><tr><td><img src="01.png" alt="01"></td><td><img src="02.png" alt="02"></td></tr></tbody></table>\n'
            "<table><thead><tr><th>图 03</th><th>图 04</th></tr></thead>"
            '<tbody><tr><td><img src="03.png" alt="03"></td><td><img src="04.png" alt="04"></td></tr></tbody></table>\n'
        )
        gallery_html, _ = build_site.rewrite_article_html(
            gallery_raw,
            current_md_rel="diagrams/demo/README.md",
            base_path="",
            base_url="https://atlas.codenice.cn/",
        )
        self.assertEqual(gallery_html.count('class="atlas-gallery atlas-gallery-cols-2"'), 1)
        self.assertEqual(gallery_html.count('class="atlas-plate"'), 4)
        self.assertIn('class="atlas-doc-meta-links"', gallery_html)
        self.assertNotIn("</a> · <a", gallery_html)

        home_raw = (
            '<div align="center">\n'
            '<img src="assets/banner.png" alt="banner">\n'
            "<h1>测试手册</h1>\n"
            "<p><strong>副标题</strong></p>\n"
            "<p>简短导语说明。</p>\n"
            "<p>"
            '<a href="https://atlas.codenice.cn/"><img src="https://img.shields.io/badge/a-b-144334" alt="在线阅读站"></a>'
            '<a href="llms.txt"><img src="https://img.shields.io/badge/c-d-144334" alt="llms.txt"></a>'
            '<img src="https://img.shields.io/badge/e-f-144334" alt="Python 3.10+">'
            "</p>\n"
            '<p><a href="https://atlas.codenice.cn/">在线阅读站</a> · '
            '<a href="book/README.md">全书 6 卷地图</a> · '
            '<a href="diagrams/README.md">图鉴</a> · '
            '<a href="llms.txt">llms.txt</a></p>\n'
            "</div>\n"
        )
        home_html, _ = build_site.rewrite_article_html(
            home_raw,
            current_md_rel="README.md",
            base_path="/ai-agent-atlas",
            base_url="https://xqnode.github.io/ai-agent-atlas/",
        )
        self.assertIn('class="atlas-home-hero"', home_html)
        self.assertIn('class="atlas-spec-strip"', home_html)
        self.assertNotIn("img.shields.io", home_html)
        self.assertIn('href="/ai-agent-atlas/book/"', home_html)
        self.assertIn('href="/ai-agent-atlas/llms.txt"', home_html)
        self.assertNotIn(">在线阅读站<", home_html)

        table_raw = (
            "<table><thead><tr><th>卷次</th><th>说明</th><th>本卷入口</th></tr></thead>"
            "<tbody><tr><td><strong>第一卷 · 输入与知识层</strong></td>"
            "<td>这是一段较长的核心说明文本用于区分紧凑列与正文列宽度分配</td>"
            '<td><a href="01/README.md">进入第一卷</a></td></tr></tbody></table>'
        )
        table_html, _ = build_site.rewrite_article_html(
            table_raw,
            current_md_rel="book/README.md",
            base_path="",
            base_url="https://atlas.codenice.cn/",
        )
        self.assertIn('class="col-tight"', table_html)
        self.assertIn('class="col-label"', table_html)


class TestEndToEndSiteBuild(unittest.TestCase):
    @unittest.skipUnless(
        HAS_SITE_DEPS or REQUIRE_BUILD_TESTS,
        "未安装 site/requirements.txt 构建依赖时跳过全站构建端到端测试",
    )
    def test_whitespace_code_fence_and_mermaid_have_zero_cdn_and_no_crash(self) -> None:
        md_engine, highlight_fn, _ = build_site._load_markdown_renderer()
        sample_md = "```\nplain\n```\n\n```   \nspaces-only-info\n```\n\n```mermaid\ngraph LR\n  A --> B\n```\n\n[链接](b.md#中文)\n"
        raw_html, has_mermaid = build_site.render_markdown_to_html(
            sample_md,
            md_engine=md_engine,
            highlight_fn=highlight_fn,
        )
        self.assertTrue(has_mermaid)
        self.assertIn("spaces-only-info", raw_html)
        rewritten, _ = build_site.rewrite_article_html(
            raw_html,
            current_md_rel="book/a.md",
            base_path="",
            base_url="https://atlas.codenice.cn/",
        )
        self.assertIn('href="/book/b/#%E4%B8%AD%E6%96%87"', rewritten)
        self.assertNotIn("%25E4", rewritten)
        page = build_site.PageData(
            rel_posix="book/a.md",
            route="/book/a/",
            title="A",
            description="desc",
            section="测试",
            lastmod="2025-01-01",
            priority="0.8",
            article_html=rewritten,
            has_mermaid=True,
        )
        rendered_doc = build_site.render_page_html(
            page,
            base_url="https://atlas.codenice.cn/",
            origin="https://atlas.codenice.cn",
            base_path="",
            sidebar_groups=[],
            topnav_items=[],
            breadcrumbs=[],
            prev_item=None,
            next_item=None,
        )
        self.assertNotIn("cdn.jsdelivr.net", rendered_doc)

    @unittest.skipUnless(
        HAS_SITE_DEPS or REQUIRE_BUILD_TESTS,
        "未安装 site/requirements.txt 构建依赖时跳过全站构建端到端测试",
    )
    def test_full_build_and_audit_root_domain_and_subpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Custom domain build (atlas.codenice.cn)
            root_out = Path(tmp) / "site_root"
            summary = build_site.build_site(
                root=ROOT,
                out_dir=root_out,
                base_url="https://atlas.codenice.cn/",
                include_cname=True,
            )
            self.assertGreaterEqual(summary["page_count"], 35)
            errors = build_site.audit_site(
                root_out,
                base_url="https://atlas.codenice.cn/",
                expected_routes=summary["routes"],
                public_dir=ROOT / "site" / "public",
                include_cname=True,
            )
            self.assertEqual(errors, [], f"全站审计发现异常: {errors}")

            # Verify CNAME, BingSiteAuth.xml, and key files exist in root domain build
            self.assertEqual((root_out / "CNAME").read_text(encoding="utf-8").strip(), "atlas.codenice.cn")
            bing_auth = root_out / "BingSiteAuth.xml"
            self.assertTrue(bing_auth.is_file())
            self.assertFalse(bing_auth.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertIn(build_site.BING_SITE_VERIFICATION, bing_auth.read_text(encoding="utf-8"))
            baidu_auth = root_out / f"baidu_verify_{build_site.BAIDU_SITE_VERIFICATION}.html"
            self.assertTrue(baidu_auth.is_file())
            self.assertFalse(baidu_auth.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(baidu_auth.read_text(encoding="utf-8"), "10b49edc4d7aa34400981bcdf1600103")
            self.assertTrue((root_out / "404.html").is_file())
            self.assertTrue((root_out / ".nojekyll").is_file())
            self.assertTrue((root_out / "llms.txt").is_file())

            # Verify home & Ch01 carry Google + Bing + Baidu verification meta tags
            home_html = (root_out / "index.html").read_text(encoding="utf-8")
            self.assertIn(f'name="google-site-verification" content="{build_site.GOOGLE_SITE_VERIFICATION}"', home_html)
            self.assertIn(f'name="msvalidate.01" content="{build_site.BING_SITE_VERIFICATION}"', home_html)
            self.assertIn(f'name="baidu-site-verification" content="{build_site.BAIDU_SITE_VERIFICATION}"', home_html)

            # Verify Ch01 static HTML contains real SSR Chinese prose, math HTML, entity triad & zero Docsify CDN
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
            self.assertNotIn("cdn.jsdelivr.net", ch01_html)
            # Verify 4-level breadcrumb includes Volume 1 (no double-slash bug)
            self.assertIn('href="/book/01-input-and-knowledge/"', ch01_html)
            self.assertIn("https://atlas.codenice.cn/book/01-input-and-knowledge/", ch01_html)

            # Verify sitemap puts canonical home URL first
            sitemap_text = (root_out / "sitemap.xml").read_text(encoding="utf-8")
            first_loc_idx = sitemap_text.index("<loc>")
            self.assertTrue(
                sitemap_text[first_loc_idx:].startswith("<loc>https://atlas.codenice.cn/</loc>")
            )

            # Verify full-text search index includes deep Ch05 content beyond old 4200-char cap
            idx_data = json.loads((root_out / "search-index.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item["url"] == "/interview/top-20-questions/" for item in idx_data))
            ch05_entry = next(
                item for item in idx_data if item["url"] == "/book/02-orchestration-and-model/05-multi-agent-collaboration-and-boundaries/"
            )
            for deep_term in ("不可伪造信封", "并行盲审", "标签保序"):
                self.assertIn(deep_term, ch05_entry["content"])

            # Verify custom domain + --no-cname builds and audits cleanly
            nocname_out = Path(tmp) / "site_nocname"
            nocname_summary = build_site.build_site(
                root=ROOT,
                out_dir=nocname_out,
                base_url="https://atlas.codenice.cn/",
                include_cname=False,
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

            # 3. HTML webmaster verification file in public_dir must NOT break content audit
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
