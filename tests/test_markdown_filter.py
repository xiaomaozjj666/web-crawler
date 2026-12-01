"""WC-1 单元测试：PruningContentFilter、BM25ContentFilter、尾注引用、Response.to_markdown、/v1/scrape 与 CLI。"""

from __future__ import annotations

import argparse
import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

import web_crawler
from web_crawler import (
    BM25ContentFilter,
    MarkdownResult,
    PruningContentFilter,
    Response,
    Selector,
    extract_markdown,
    extract_markdown_result,
)
from web_crawler.app import _crawler_core as core
from web_crawler.app import _crawler_post as post
from web_crawler.app import _scrape
from web_crawler.app._crawler_cli import build_parser
from web_crawler.app._crawler_context import _CrawlContext
from web_crawler.app._ui_http import Handler
from web_crawler.app.crawler_net import ContentDedup, DomainRateLimiter
from web_crawler.exceptions import ConfigError
from web_crawler.parser.markdown import convert_links_to_citations, tokenize_text

NOISY_ARTICLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <title>Async Spider Architecture</title>
  <base href="https://docs.example.com/guides/">
</head>
<body>
  <main>
    <div class="breadcrumb"><a href="/">Home</a> / <a href="/guides">Guides</a> / <a href="/guides/spider">Spider</a></div>
    <h1>Async Spider Architecture</h1>
    <p>
      Modern crawlers rely on asynchronous event loops and adaptive concurrency controls
      to harvest web pages reliably without overwhelming target servers. Read the
      <a href="/reference/spider">Spider API</a> and the <a href="/reference/spider">full guide</a>
      for architectural details and throughput benchmarks.
    </p>
    <h2>Backpressure and Rate Limiting</h2>
    <p>
      When upstream origins return HTTP 429 or 503 responses, an AIMD controller halves
      active worker slots immediately and recovers linearly after sustained healthy responses.
      Combine this with <a href="throttle.html">AutoThrottle settings</a> for stable pipelines.
    </p>
    <pre><code>async for item in spider.stream():
    process(item)
</code></pre>
    <table>
      <tr><th>Metric</th><th>Target</th></tr>
      <tr><td>Latency EMA</td><td>120ms</td></tr>
      <tr><td>Error Rate</td><td>&lt; 2%</td></tr>
    </table>
    <div class="share-buttons">
      <a href="https://twitter.com/share?u=1">Tweet</a>
      <a href="https://facebook.com/share?u=1">Share</a>
      <a href="https://linkedin.com/share?u=1">LinkedIn</a>
      <a href="https://reddit.com/submit?u=1">Reddit</a>
      <a href="/copy">Copy link</a>
    </div>
    <div class="related-posts">
      <h3>Related Articles</h3>
      <ul>
        <li><a href="/blog/post-1">Ten Tips for Scraping Dynamic Sites Without Getting Blocked Today</a></li>
        <li><a href="/blog/post-2">Understanding TLS Fingerprints JA3 and JA4 in Modern HTTP Clients</a></li>
        <li><a href="/blog/post-3">Building Resilient Proxy Pools With Health Checks and Cooldowns</a></li>
        <li><a href="/blog/post-4">Comparing Headless Browsers for JavaScript Heavy Single Page Apps</a></li>
        <li><a href="/blog/post-5">Structured Data Extraction Using CSS Selectors and XPath Rules</a></li>
        <li><a href="/blog/post-6">Best Practices for Polite Crawling Robots Rules and Sitemaps</a></li>
      </ul>
    </div>
    <div class="newsletter-box">
      <p>Subscribe now! <a href="/newsletter">Join</a></p>
    </div>
    <div class="tag-list">
      <a href="/tag/python">Python</a>
      <a href="/tag/async">Async</a>
      <a href="/tag/http">HTTP</a>
      <a href="/tag/crawler">Crawler</a>
    </div>
    <p>OK</p>
  </main>
</body>
</html>
"""

BILINGUAL_DOC_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<body>
  <article>
    <h1>分布式爬虫架构指南</h1>
    <p>异步并发调度器通过事件循环与信号量控制并发度，在遭遇 429 限流时自动执行乘性减半退避。</p>
    <p>数据库持久化模块负责将抓取清单写入 SQLite，并支持分页检索与历史任务导出。</p>
    <p>Python asyncio tasks and AIMD concurrency control protect target origins during traffic spikes.</p>
    <p>前端界面使用深色主题与实时日志流，展示任务运行进度与资源统计卡片。</p>
  </article>
</body>
</html>
"""


@pytest.fixture(scope="module")
def server_url() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _request(
    base: str,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    parsed = urlparse(base)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        return response.status, payload
    finally:
        conn.close()


def _patch_scrape_fetch(monkeypatch: pytest.MonkeyPatch, html: str = NOISY_ARTICLE_HTML) -> None:
    def fake_fetch(
        url: str,
        timeout: int,
        headers: dict[str, str],
        retries: int,
        max_bytes: int | None,
        *,
        meta: dict[str, object] | None = None,
        **_kwargs: object,
    ) -> tuple[bytes, str]:
        if meta is not None:
            meta["status"] = 200
            meta["content_type"] = "text/html; charset=utf-8"
        return html.encode("utf-8"), "text/html; charset=utf-8"

    monkeypatch.setattr(core, "fetch", fake_fetch)
    monkeypatch.setattr(_scrape, "validate_url_host", lambda *_a, **_k: None)


class TestTokenizationAndExports:
    def test_tokenize_text_en_and_cjk_bigrams(self) -> None:
        tokens = tokenize_text("Python 异步并发 v2")
        assert "python" in tokens
        assert "v2" in tokens
        assert "异" in tokens
        assert "异步" in tokens
        assert "步并" in tokens
        assert "并发" in tokens

    def test_top_level_and_parser_lazy_exports(self) -> None:
        assert web_crawler.PruningContentFilter is PruningContentFilter
        assert web_crawler.BM25ContentFilter is BM25ContentFilter
        assert web_crawler.MarkdownResult is MarkdownResult
        assert web_crawler.extract_markdown is extract_markdown
        assert web_crawler.extract_markdown_result is extract_markdown_result
        import web_crawler.parser as parser_pkg

        assert parser_pkg.PruningContentFilter is PruningContentFilter
        assert parser_pkg.BM25ContentFilter is BM25ContentFilter
        assert parser_pkg.MarkdownResult is MarkdownResult


class TestPruningContentFilter:
    def test_prunes_boilerplate_with_significant_reduction_and_preserves_content(self) -> None:
        res = extract_markdown_result(
            NOISY_ARTICLE_HTML,
            base_url="https://docs.example.com/guides/spider",
            content_filter=PruningContentFilter(),
        )
        assert res.raw_markdown == extract_markdown(NOISY_ARTICLE_HTML)
        # 噪音显著裁剪（>= 35% 字符缩减）
        assert len(res.fit_markdown) <= len(res.raw_markdown) * 0.65
        # 正文段落、标题、代码块与表格完整保留
        assert "# Async Spider Architecture" in res.fit_markdown
        assert "asynchronous event loops" in res.fit_markdown
        assert "AIMD controller" in res.fit_markdown
        assert "async for item in spider.stream():" in res.fit_markdown
        assert "| Latency EMA | 120ms |" in res.fit_markdown
        # 相关推荐网格、分享按钮、标签云、极短噪音被剔除
        assert "Related Articles" not in res.fit_markdown
        assert "Ten Tips for Scraping" not in res.fit_markdown
        assert "LinkedIn" not in res.fit_markdown
        assert "Subscribe now" not in res.fit_markdown
        assert "\nOK" not in res.fit_markdown

    def test_fixed_vs_dynamic_thresholds_and_strictness(self) -> None:
        low_fixed = extract_markdown_result(
            NOISY_ARTICLE_HTML,
            content_filter=PruningContentFilter(
                threshold=0.05, threshold_type="fixed", min_word_threshold=0
            ),
        )
        high_fixed = extract_markdown_result(
            NOISY_ARTICLE_HTML,
            content_filter=PruningContentFilter(
                threshold=0.80, threshold_type="fixed", min_word_threshold=5
            ),
        )
        dynamic = extract_markdown_result(
            NOISY_ARTICLE_HTML,
            content_filter=PruningContentFilter(threshold=0.48, threshold_type="dynamic"),
        )
        assert len(low_fixed.fit_markdown) > len(high_fixed.fit_markdown)
        assert "asynchronous event loops" in dynamic.fit_markdown
        assert "Ten Tips for Scraping" not in dynamic.fit_markdown

    def test_cjk_min_word_threshold_and_dom_immutability(self) -> None:
        html = (
            "<article>"
            "<h1>中文技术文档</h1>"
            "<p>这是一段包含充足技术细节的中文正文内容，说明了爬虫如何进行去重和限速。</p>"
            "<p>登录</p>"
            "<div class='share'><a href='/s1'>微博</a><a href='/s2'>微信</a></div>"
            "</article>"
        )
        sel = Selector(html)
        before_html = sel.prettify()
        res = extract_markdown_result(
            sel, content_filter=PruningContentFilter(min_word_threshold=5)
        )
        assert sel.prettify() == before_html  # 不修改原始 Selector DOM
        assert "中文技术文档" in res.fit_markdown
        assert "充足技术细节" in res.fit_markdown
        assert "登录" not in res.fit_markdown
        assert "微博" not in res.fit_markdown

    def test_trailing_orphan_heading_pruned(self) -> None:
        html = (
            "<article>"
            "<h1>Title</h1>"
            "<p>A real paragraph with plenty of meaningful technical words to survive pruning.</p>"
            "<h2>Empty Trailing Section</h2>"
            "<p>Hi</p>"
            "</article>"
        )
        res = extract_markdown_result(html, content_filter=PruningContentFilter())
        assert "A real paragraph" in res.fit_markdown
        assert "Empty Trailing Section" not in res.fit_markdown

    def test_ssr_json_fallback_works_with_pruning_and_bm25(self) -> None:
        prose_a = (
            "Server side rendered documentation explaining asynchronous spider concurrency "
            "and adaptive rate limiting in complete detail."
        )
        prose_b = (
            "Another server side rendered paragraph about database persistence, SQLite "
            "schemas, and offline HTML archive verification."
        )
        html = (
            "<!DOCTYPE html><html><body><div id='root'></div>"
            f'<script type="application/json">{json.dumps({"a": prose_a, "b": prose_b})}</script>'
            "</body></html>"
        )
        pruned = extract_markdown_result(html, content_filter=PruningContentFilter())
        assert prose_a in pruned.raw_markdown
        assert prose_a in pruned.fit_markdown

        bm25 = extract_markdown_result(
            html, content_filter=BM25ContentFilter("adaptive rate limiting", bm25_threshold=0.5)
        )
        assert "adaptive rate limiting" in bm25.fit_markdown
        assert "SQLite" not in bm25.fit_markdown

    def test_validation_errors(self) -> None:
        with pytest.raises(ConfigError):
            PruningContentFilter(threshold=-0.1)
        with pytest.raises(ConfigError):
            PruningContentFilter(threshold=1.5)
        with pytest.raises(ConfigError):
            PruningContentFilter(threshold=float("nan"))
        with pytest.raises(ConfigError):
            PruningContentFilter(threshold=True)  # type: ignore[arg-type]
        with pytest.raises(ConfigError):
            PruningContentFilter(threshold_type="bogus")  # type: ignore[arg-type]
        with pytest.raises(ConfigError):
            PruningContentFilter(min_word_threshold=-1)
        with pytest.raises(ConfigError):
            PruningContentFilter(min_word_threshold=True)  # type: ignore[arg-type]

    def test_score_element_edge_cases(self) -> None:
        flt = PruningContentFilter()
        sel = Selector(
            "<div><script>var x=1;</script><p class='prose'>A full paragraph of real prose text here.</p>"
            "<div class='promo'><a href='/a'>Buy</a> <a href='/b'>Now</a></div><p></p></div>"
        )
        assert flt.score_element(sel.css_first("script").element) == 0.0  # type: ignore[union-attr]
        assert flt.score_element(sel.css("p")[-1].element) == 0.0
        prose_score = flt.score_element(sel.css_first("p.prose").element)  # type: ignore[union-attr]
        promo_score = flt.score_element(sel.css_first("div.promo").element)  # type: ignore[union-attr]
        assert prose_score > promo_score

    def test_pruning_additional_dom_and_markdown_edges(self) -> None:
        html = (
            "<article>"
            "<!-- comment -->"
            "<script>var hidden = 1;</script>Tail text after script"
            "<pre>   </pre>"
            "<div><p></p></div>"
            "<div class='promo'><span>short</span></div>"
            "<h2><a href='/click'>Click Here</a></h2>"
            "<p>A substantial paragraph describing distributed crawler scheduling and polite backoff.</p>"
            "</article>"
        )
        res = extract_markdown_result(html, content_filter=PruningContentFilter())
        assert "distributed crawler scheduling" in res.fit_markdown
        assert "Click Here" not in res.fit_markdown

        # filter_markdown 直接过滤：保留代码块/表格/标题/正文，丢弃短行与纯链接行
        flt = PruningContentFilter(min_word_threshold=5)
        raw_md = (
            "# Heading\n\n"
            "```py\nx = 1\n```\n\n"
            "| A | B |\n| --- | --- |\n| 1 | 2 |\n\n"
            "Short\n\n"
            "[One](https://a.test) [Two](https://b.test) [Three](https://c.test) [Four](https://d.test) [Five](https://e.test)\n\n"
            "This is a real informative paragraph with enough words to stay intact."
        )
        filtered = flt.filter_markdown(raw_md)
        assert "# Heading" in filtered
        assert "x = 1" in filtered
        assert "| A | B |" in filtered
        assert "informative paragraph" in filtered
        assert "Short" not in filtered
        assert flt.filter_markdown("") == ""


class TestBM25ContentFilter:
    def test_cjk_and_en_query_relevance_ranking(self) -> None:
        flt_zh = BM25ContentFilter("异步并发 退避", bm25_threshold=1.0)
        res_zh = extract_markdown_result(BILINGUAL_DOC_HTML, content_filter=flt_zh)
        assert "异步并发调度器" in res_zh.fit_markdown
        assert "数据库持久化" not in res_zh.fit_markdown
        assert "深色主题" not in res_zh.fit_markdown

        flt_en = BM25ContentFilter("AIMD concurrency asyncio", bm25_threshold=1.0)
        res_en = extract_markdown_result(BILINGUAL_DOC_HTML, content_filter=flt_en)
        assert "Python asyncio tasks" in res_en.fit_markdown
        assert "数据库持久化" not in res_en.fit_markdown

    def test_score_blocks_and_empty_or_unmatched_query(self) -> None:
        flt = BM25ContentFilter("   ")
        assert flt.filter_markdown("Hello world\n\nSecond block") == "Hello world\n\nSecond block"
        assert flt.score_blocks([]) == []
        assert flt.score_blocks(["Hello"]) == [("Hello", 0.0)]

        miss = BM25ContentFilter("quantum_xyz_nonexistent")
        assert miss.filter_markdown("Hello world\n\nSecond block") == ""
        assert miss.filter_markdown("") == ""

    def test_code_fence_preserved_as_single_block(self) -> None:
        md = (
            "Intro paragraph.\n\n```python\ndef foo():\n\n    return 'target_token'\n```\n\nFooter."
        )
        flt = BM25ContentFilter("target_token", bm25_threshold=0.5)
        out = flt.filter_markdown(md)
        assert "def foo():" in out
        assert "return 'target_token'" in out
        assert "Footer." not in out

    def test_validation_errors(self) -> None:
        with pytest.raises(ConfigError):
            BM25ContentFilter(123)  # type: ignore[arg-type]
        with pytest.raises(ConfigError):
            BM25ContentFilter("q", bm25_threshold=-1.0)
        with pytest.raises(ConfigError):
            BM25ContentFilter("q", k1=-0.5)
        with pytest.raises(ConfigError):
            BM25ContentFilter("q", b=1.5)


class TestCitationsAndExtractMarkdownResult:
    def test_citation_dedup_relative_resolution_and_code_safety(self) -> None:
        md = (
            "Read [Docs](/docs/a), again [Same Docs](/docs/a), and "
            '[Wiki](https://en.wikipedia.org/wiki/Python_(programming_language) "Py").\n\n'
            "Keep inline `[code](/ignore)` and image ![logo](/logo.png).\n\n"
            "```markdown\n[fenced](/ignore-fence)\n```"
        )
        cited, refs = convert_links_to_citations(md, base_url="https://example.com/start/page")
        assert "[Docs][1]" in cited
        assert "[Same Docs][1]" in cited
        assert "[Wiki][2]" in cited
        assert "`[code](/ignore)`" in cited
        assert "![logo](/logo.png)" in cited
        assert "[fenced](/ignore-fence)" in cited
        assert refs == (
            "[1]: https://example.com/docs/a\n"
            "[2]: https://en.wikipedia.org/wiki/Python_(programming_language)"
        )

    def test_citation_scanner_syntax_edge_cases(self) -> None:
        md = (
            "Angle [A](<https://example.com/a b>), escaped [x \\[1\\]](https://example.com/e\\)1), "
            "empty [nohref](), unclosed [bad](https://x, dangling `tick and [ok](/rel)."
        )
        cited, refs = convert_links_to_citations(md, base_url="https://example.com/")
        assert "[A][1]" in cited
        assert "[ok][3]" in cited
        assert "[nohref]()" in cited
        assert "`tick" in cited
        assert "[1]: https://example.com/a b" in refs
        assert "[3]: https://example.com/rel" in refs

    def test_citations_respect_base_tag_and_chained_filters(self) -> None:
        res = extract_markdown_result(
            NOISY_ARTICLE_HTML,
            base_url="https://example.com/fallback",
            content_filter=[
                PruningContentFilter(),
                BM25ContentFilter("AIMD AutoThrottle", bm25_threshold=0.5),
            ],
            citations=True,
        )
        assert "[AutoThrottle settings][1]" in res.markdown_with_citations
        # 页面包含 <base href="https://docs.example.com/guides/">
        assert res.references_markdown == "[1]: https://docs.example.com/guides/throttle.html"

    def test_empty_html_and_invalid_filter(self) -> None:
        empty = extract_markdown_result("   ", citations=True)
        assert empty == MarkdownResult("", "", "", "")
        assert convert_links_to_citations("") == ("", "")
        with pytest.raises(ConfigError):
            extract_markdown_result("<p>hi</p>", content_filter="bad")  # type: ignore[arg-type]


class TestResponseToMarkdown:
    def test_response_to_markdown_variants(self) -> None:
        resp = Response(
            url="https://docs.example.com/guides/spider",
            status=200,
            content=NOISY_ARTICLE_HTML.encode("utf-8"),
        )
        raw_res = resp.to_markdown()
        assert raw_res.raw_markdown == raw_res.fit_markdown
        assert raw_res.references_markdown == ""

        fit_res = resp.to_markdown(fit=True, citations=True)
        assert len(fit_res.fit_markdown) < len(fit_res.raw_markdown)
        assert "[1]: https://docs.example.com/reference/spider" in fit_res.references_markdown
        assert "[Spider API][1]" in fit_res.markdown_with_citations
        assert "[full guide][1]" in fit_res.markdown_with_citations

        query_res = resp.to_markdown(fit=True, query="AIMD worker slots", bm25_threshold=0.5)
        assert "AIMD controller" in query_res.fit_markdown
        assert "Related Articles" not in query_res.fit_markdown

        custom_res = resp.to_markdown(content_filter=PruningContentFilter(threshold=0.5))
        assert "asynchronous event loops" in custom_res.fit_markdown
        seq_res = resp.to_markdown(
            content_filter=[PruningContentFilter(), BM25ContentFilter("Latency EMA", 0.5)]
        )
        assert "Latency EMA" in seq_res.fit_markdown


class TestScrapeApiMarkdownOptions:
    def test_get_scrape_fit_query_citations(
        self, server_url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_scrape_fetch(monkeypatch, NOISY_ARTICLE_HTML)
        status, payload = _request(
            server_url,
            "GET",
            "/v1/scrape?url=https%3A%2F%2Fdocs.example.com%2Fguides%2Fspider"
            "&fit=true&citations=true&threshold=0.48",
        )
        assert status == 200
        assert "fit_markdown" in payload
        assert len(payload["fit_markdown"]) < len(payload["markdown"])
        assert "[Spider API][1]" in payload["markdown_with_citations"]
        assert "[1]: https://docs.example.com/reference/spider" in payload["references_markdown"]

    def test_post_scrape_bm25_query_and_invalid_params(
        self, server_url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_scrape_fetch(monkeypatch, BILINGUAL_DOC_HTML)
        body = json.dumps(
            {
                "url": "https://example.com/doc",
                "query": "异步并发 退避",
                "citations": True,
            }
        ).encode("utf-8")
        status, payload = _request(
            server_url,
            "POST",
            "/v1/scrape",
            body=body,
            headers={"content-type": "application/json"},
        )
        assert status == 200
        assert "异步并发调度器" in payload["fit_markdown"]
        assert "深色主题" not in payload["fit_markdown"]
        assert payload["references_markdown"] == ""

        # invalid threshold -> 400
        for bad in ("abc", "-0.2", "1.5", "nan"):
            st, err = _request(
                server_url,
                "GET",
                f"/v1/scrape?url=https%3A%2F%2Fexample.com%2F&threshold={bad}",
            )
            assert st == 400
            assert err["error"] == "invalid_threshold"

        st_bool, err_bool = _request(
            server_url,
            "POST",
            "/v1/scrape",
            body=json.dumps({"url": "https://example.com/", "threshold": True}).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert st_bool == 400
        assert err_bool["error"] == "invalid_threshold"

        st_q, err_q = _request(
            server_url,
            "POST",
            "/v1/scrape",
            body=json.dumps({"url": "https://example.com/", "query": 42}).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert st_q == 400
        assert err_q["error"] == "invalid_query"


class TestCliMarkdownFlags:
    def test_cli_parser_and_post_extract_fit_and_citations(self, tmp_path: Path) -> None:
        parser = build_parser()
        args = parser.parse_args(
            [
                "--url",
                "https://docs.example.com/guides/spider",
                "--fit-markdown",
                "--markdown-citations",
            ]
        )
        assert args.fit_markdown is True
        assert args.markdown_citations is True

        page_file = tmp_path / "page.html"
        page_file.write_text(NOISY_ARTICLE_HTML, encoding="utf-8")
        ns = argparse.Namespace(
            smart_extract=False,
            extract_text=False,
            extract_markdown=False,
            fit_markdown=True,
            markdown_citations=True,
        )
        ctx = _CrawlContext(
            args=ns,
            output_dir=tmp_path,
            headers={},
            max_bytes=None,
            block_keywords=[],
            robots=None,
            rate_limiter=DomainRateLimiter(0.0),
            dedup=ContentDedup(),
        )
        page_url = "https://docs.example.com/guides/spider"
        ctx.page_files[page_url] = (page_file, "utf-8")
        ctx.page_titles[page_url] = "Async Spider Architecture"

        post._extract_pages(ctx)
        md_files = list((tmp_path / "extracted_markdown").rglob("*.md"))
        assert len(md_files) == 1
        written = md_files[0].read_text(encoding="utf-8")
        assert "asynchronous event loops" in written
        assert "Ten Tips for Scraping" not in written
        assert "[Spider API][1]" in written
        assert "[1]: https://docs.example.com/reference/spider" in written
