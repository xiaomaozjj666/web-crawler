"""WC-2 单元测试：``map_site``、``GET/POST /v1/map`` 与 MCP ``scrape_url``/``map_site``。"""

from __future__ import annotations

import gzip
import http.client
import json
import socket
import threading
from http.server import ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlparse

import pytest

from web_crawler._ssrf import UnsafeTargetError
from web_crawler.app import _crawler_core as core
from web_crawler.app._map import map_site
from web_crawler.app._scrape import ScrapeError
from web_crawler.app._ui_http import Handler
from web_crawler.exceptions import FetchError
from web_crawler.mcp._evidence import EvidenceStore
from web_crawler.mcp.server import ReverseMCPServer

SEED_HTML = (
    "<!DOCTYPE html><html><head><title>Home</title></head><body>"
    "<main><h1>Welcome</h1>"
    '<p>Read <a href="/docs/quickstart">Quickstart</a>, '
    '<a href="/pricing">Pricing</a>, '
    '<a href="https://docs.example.com/api/v2">Subdomain API</a>, '
    '<a href="https://other.invalid/ext">External</a>, '
    '<a href="/docs/quickstart#intro">Dup Fragment</a>.</p>'
    "</main></body></html>"
)

ROBOTS_TXT = """
User-agent: *
Disallow: /private/
Sitemap: https://example.com/sitemap-index.xml  # main index
Sitemap: http://127.0.0.1/evil-internal.xml
"""

SITEMAP_INDEX_XML = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemaps/pages.xml.gz</loc></sitemap>
  <sitemap><loc>https://example.com/sitemaps/blog.xml</loc></sitemap>
  <sitemap><loc>http://169.254.169.254/latest/meta-data/</loc></sitemap>
</sitemapindex>
"""

PAGES_SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/docs/auth</loc></url>
  <url><loc>https://example.com/docs/auth-guide</loc></url>
  <url><loc>https://example.com/about</loc></url>
  <url><loc>https://docs.example.com/reference/sdk</loc></url>
  <url><loc>http://127.0.0.1/internal-secret</loc></url>
</urlset>
"""

BLOG_SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset>
  <url><loc>https://example.com/blog/python-crawler</loc></url>
  <url><loc>https://example.com/pricing</loc></url>
</urlset>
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


def _patch_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """让 example.com 与 *.example.com 解析为公网 IP，使真实 SSRF 校验全链路生效。"""
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        text = str(host or "").rstrip(".").lower()
        if text == "example.com" or text.endswith(".example.com"):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 0))
            ]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


def _patch_routes(
    monkeypatch: pytest.MonkeyPatch,
    routes: dict[str, tuple[bytes, str] | Exception],
) -> list[str]:
    _patch_public_dns(monkeypatch)
    calls: list[str] = []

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
        calls.append(url)
        outcome = routes.get(url)
        if outcome is None:
            exc = FetchError("HTTP Error 404")
            exc.status = 404  # type: ignore[attr-defined]
            raise exc
        if isinstance(outcome, Exception):
            raise outcome
        body, ctype = outcome
        if meta is not None:
            meta["status"] = 200
            meta["content_type"] = ctype
        return body, ctype

    monkeypatch.setattr(core, "fetch", fake_fetch)
    return calls


def _default_routes() -> dict[str, tuple[bytes, str] | Exception]:
    return {
        "https://example.com/": (SEED_HTML.encode("utf-8"), "text/html; charset=utf-8"),
        "https://example.com/robots.txt": (ROBOTS_TXT.encode("utf-8"), "text/plain"),
        "https://example.com/sitemap-index.xml": (
            SITEMAP_INDEX_XML.encode("utf-8"),
            "application/xml",
        ),
        "https://example.com/sitemaps/pages.xml.gz": (
            gzip.compress(PAGES_SITEMAP_XML.encode("utf-8")),
            "application/gzip",
        ),
        "https://example.com/sitemaps/blog.xml": (
            BLOG_SITEMAP_XML.encode("utf-8"),
            "application/xml",
        ),
    }


def _make_mcp_server() -> ReverseMCPServer:
    srv = ReverseMCPServer.__new__(ReverseMCPServer)
    srv.provider_name = "deepseek"
    srv.model = "deepseek-flash"
    srv.provider = MagicMock()
    srv.analyzer = MagicMock()
    srv.captcha_manager = MagicMock()
    srv.agent = None
    srv.evidence_store = EvidenceStore()
    srv.schema_profile = "full"
    srv._fetcher = None
    srv._browser_lock = threading.Lock()
    srv._progress_sender = None
    srv._progress_lock = threading.Lock()
    srv._closed = False
    return srv


class TestMapSiteCore:
    def test_robots_nested_gzip_sitemap_and_seed_links_with_ssrf_filtering(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _patch_routes(monkeypatch, _default_routes())
        result = map_site("https://example.com/")
        links = result["links"]
        assert isinstance(links, list)
        # 绝不访问私网/元数据 sitemap
        assert "http://127.0.0.1/evil-internal.xml" not in calls
        assert "http://169.254.169.254/latest/meta-data/" not in calls
        # 绝不把私网、外域或未开启的子域收入结果
        assert "http://127.0.0.1/internal-secret" not in links
        assert "https://other.invalid/ext" not in links
        assert "https://docs.example.com/reference/sdk" not in links
        assert "https://docs.example.com/api/v2" not in links
        # 合并 sitemap（含 gzip 嵌套）+ 种子页链接且去重
        assert set(links) == {
            "https://example.com/docs/auth",
            "https://example.com/docs/auth-guide",
            "https://example.com/about",
            "https://example.com/blog/python-crawler",
            "https://example.com/pricing",
            "https://example.com/docs/quickstart",
        }
        assert result["total"] == 6
        assert result["truncated"] is False
        assert result["sources"] == {"sitemap": 5, "page": 2}

    def test_include_subdomains_and_search_ranking_and_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_routes(monkeypatch, _default_routes())
        res_sub = map_site("https://example.com/", include_subdomains=True)
        assert "https://docs.example.com/reference/sdk" in res_sub["links"]
        assert "https://docs.example.com/api/v2" in res_sub["links"]

        ranked = map_site("https://example.com/", search="auth", limit=2)
        assert ranked["total"] == 6
        assert ranked["truncated"] is True
        assert len(ranked["links"]) == 2
        assert ranked["links"][0] == "https://example.com/docs/auth"
        assert ranked["links"][1] == "https://example.com/docs/auth-guide"

    def test_spa_html_fallback_on_sitemap_and_robots_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        routes: dict[str, tuple[bytes, str] | Exception] = {
            "https://example.com/": (SEED_HTML.encode("utf-8"), "text/html; charset=utf-8"),
            "https://example.com/robots.txt": (
                b"<!DOCTYPE html><html><body>SPA Shell</body></html>",
                "text/html",
            ),
            "https://example.com/sitemap.xml": (
                b"<!DOCTYPE html><html><body>SPA Fallback</body></html>",
                "text/html",
            ),
        }
        _patch_routes(monkeypatch, routes)
        res = map_site("https://example.com/")
        assert res["sources"] == {"sitemap": 0, "page": 2}
        assert set(res["links"]) == {
            "https://example.com/docs/quickstart",
            "https://example.com/pricing",
        }

    def test_ignore_sitemap_skips_robots_and_sitemap_fetches(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _patch_routes(monkeypatch, _default_routes())
        res = map_site("https://example.com/", ignore_sitemap=True)
        assert calls == ["https://example.com/"]
        assert res["sources"] == {"sitemap": 0, "page": 2}

    def test_sitemap_depth_limit_and_cycle_and_corrupt_gzip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loop_idx = (
            "<sitemapindex>"
            "<sitemap><loc>https://example.com/sitemap.xml</loc></sitemap>"
            "<sitemap><loc>https://example.com/level1.xml</loc></sitemap>"
            "<sitemap><loc>https://example.com/bad.xml.gz</loc></sitemap>"
            "</sitemapindex>"
        )
        level1 = "<sitemapindex><sitemap><loc>https://example.com/level2.xml</loc></sitemap></sitemapindex>"
        level2 = "<sitemapindex><sitemap><loc>https://example.com/level3.xml</loc></sitemap></sitemapindex>"
        level3 = "<urlset><url><loc>https://example.com/too-deep</loc></url></urlset>"
        routes: dict[str, tuple[bytes, str] | Exception] = {
            "https://example.com/": (b"<a href='/seed-ok'>ok</a>", "text/html"),
            "https://example.com/sitemap.xml": (loop_idx.encode("utf-8"), "application/xml"),
            "https://example.com/level1.xml": (level1.encode("utf-8"), "application/xml"),
            "https://example.com/level2.xml": (level2.encode("utf-8"), "application/xml"),
            "https://example.com/level3.xml": (level3.encode("utf-8"), "application/xml"),
            "https://example.com/bad.xml.gz": (b"\x1f\x8bnot-valid-gzip", "application/gzip"),
        }
        calls = _patch_routes(monkeypatch, routes)
        res = map_site("https://example.com/")
        # max_depth=3: depth 0(sitemap) -> 1(level1) -> 2(level2)，不再展开 level3
        assert "https://example.com/level3.xml" not in calls
        assert "https://example.com/too-deep" not in res["links"]
        assert "https://example.com/seed-ok" in res["links"]

    def test_seed_failure_fallback_vs_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 种子页失败但 sitemap 成功：优雅返回 sitemap 结果
        routes = _default_routes()
        routes["https://example.com/"] = OSError("timeout")
        _patch_routes(monkeypatch, routes)
        partial = map_site("https://example.com/")
        assert partial["sources"] == {"sitemap": 5, "page": 0}
        assert partial["total"] == 5

        # 跳过 sitemap 且种子页失败：抛 502 ScrapeError
        with pytest.raises(ScrapeError) as exc_info:
            map_site("https://example.com/", ignore_sitemap=True)
        assert exc_info.value.status == 502

        # 重定向触发 SSRF：即便 sitemap 成功也必须 400 blocked_url
        routes["https://example.com/"] = UnsafeTargetError("redirect to 127.0.0.1")
        _patch_routes(monkeypatch, routes)
        with pytest.raises(ScrapeError) as ssrf_exc:
            map_site("https://example.com/")
        assert ssrf_exc.value.status == 400
        assert ssrf_exc.value.code == "blocked_url"

    def test_validation_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_public_dns(monkeypatch)
        with pytest.raises(ScrapeError) as e1:
            map_site("http://127.0.0.1/admin")
        assert e1.value.status == 400 and e1.value.code == "blocked_url"

        with pytest.raises(ScrapeError) as e2:
            map_site("https://example.com/", limit=0)
        assert e2.value.status == 400 and e2.value.code == "invalid_limit"

        with pytest.raises(ScrapeError) as e3:
            map_site("https://example.com/", limit=5001)
        assert e3.value.status == 400 and e3.value.code == "invalid_limit"

        with pytest.raises(ScrapeError) as e4:
            map_site("https://example.com/", timeout=0)
        assert e4.value.status == 400 and e4.value.code == "invalid_timeout"

        with pytest.raises(ScrapeError) as e5:
            map_site("https://example.com/", search="x" * 600)
        assert e5.value.status == 400 and e5.value.code == "invalid_search"

        # 更多参数边界：空 URL、超长 URL、非法协议、缺主机名、bool/非数字 limit/timeout、非字符串 search
        for bad_url, code in (
            ("", "missing_url"),
            ("https://example.com/" + "a" * 2050, "invalid_url"),
            ("ftp://example.com/x", "invalid_url"),
            ("https:///only-path", "invalid_url"),
            ("http://[::1", "invalid_url"),
        ):
            with pytest.raises(ScrapeError) as exc_u:
                map_site(bad_url)
            assert exc_u.value.status == 400 and exc_u.value.code == code

        for bad_lim in (True, 1.5, "not-int"):
            with pytest.raises(ScrapeError) as exc_l:
                map_site("https://example.com/", limit=bad_lim)  # type: ignore[arg-type]
            assert exc_l.value.code == "invalid_limit"

        for bad_to in (True, 1.5, "not-int"):
            with pytest.raises(ScrapeError) as exc_t:
                map_site("https://example.com/", timeout=bad_to)  # type: ignore[arg-type]
            assert exc_t.value.code == "invalid_timeout"

        with pytest.raises(ScrapeError) as exc_s:
            map_site("https://example.com/", search=123)  # type: ignore[arg-type]
        assert exc_s.value.code == "invalid_search"

    def test_search_matches_query_and_host_and_unknown_sitemap_root(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        routes: dict[str, tuple[bytes, str] | Exception] = {
            "https://example.com/": (
                (
                    b'<a href="/item?topic=billing">Billing</a>'
                    b'<a href="/misc/other">Other</a>'
                    b'<a href="https://billing.example.com/home">Sub</a>'
                ),
                "text/html",
            ),
            "https://example.com/robots.txt": (
                (
                    b"Sitemap: https://example.com/feed.xml\n"
                    b"Sitemap: https://example.com/feed.xml\n"
                    b"Sitemap: ftp://example.com/bad.xml\n"
                    b"Sitemap: https://example.com/missing.xml\n"
                ),
                "text/plain",
            ),
            "https://example.com/feed.xml": (b"<rss><channel></channel></rss>", "application/xml"),
        }
        _patch_routes(monkeypatch, routes)
        res = map_site(
            "https://example.com/",
            search="billing",
            include_subdomains=True,
            timeout="15",  # type: ignore[arg-type]
        )
        assert res["links"][0] in {
            "https://example.com/item?topic=billing",
            "https://billing.example.com/home",
        }
        assert res["links"][-1] == "https://example.com/misc/other"


class TestMapHttpEndpoint:
    def test_get_and_post_map_json_and_form(
        self, server_url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_routes(monkeypatch, _default_routes())
        st_get, payload_get = _request(
            server_url,
            "GET",
            "/v1/map?url=https%3A%2F%2Fexample.com%2F&search=auth&limit=3",
        )
        assert st_get == 200
        assert payload_get["total"] == 6
        assert payload_get["truncated"] is True
        assert payload_get["links"][0] == "https://example.com/docs/auth"

        st_post, payload_post = _request(
            server_url,
            "POST",
            "/v1/map",
            body=json.dumps(
                {"url": "https://example.com/", "include_subdomains": True, "limit": 50}
            ).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert st_post == 200
        assert "https://docs.example.com/api/v2" in payload_post["links"]

        st_form, payload_form = _request(
            server_url,
            "POST",
            "/v1/map",
            body=b"url=https%3A%2F%2Fexample.com%2F&ignore_sitemap=1",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert st_form == 200
        assert payload_form["sources"] == {"sitemap": 0, "page": 2}

    def test_map_http_errors_and_host_csrf_security(
        self, server_url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _patch_routes(monkeypatch, _default_routes())
        # 1. Host 不匹配 -> 403
        st_host, _ = _request(
            server_url,
            "GET",
            "/v1/map?url=https%3A%2F%2Fexample.com%2F",
            headers={"Host": "evil.example"},
        )
        assert st_host == 403
        assert calls == []

        # 2. 跨站 GET -> 403
        st_csrf_get, payload_csrf_get = _request(
            server_url,
            "GET",
            "/v1/map?url=https%3A%2F%2Fexample.com%2F",
            headers={"Referer": "https://evil.example/x"},
        )
        assert st_csrf_get == 403
        assert payload_csrf_get["ok"] is False

        # 3. 跨站 POST -> ok=False
        st_csrf_post, payload_csrf_post = _request(
            server_url,
            "POST",
            "/v1/map",
            body=json.dumps({"url": "https://example.com/"}).encode("utf-8"),
            headers={"content-type": "application/json", "Origin": "https://evil.example"},
        )
        assert st_csrf_post == 200
        assert payload_csrf_post["ok"] is False

        # 4. 非法参数 -> 400
        st_bad, err_bad = _request(
            server_url,
            "POST",
            "/v1/map",
            body=json.dumps({"url": "https://example.com/", "limit": "bad"}).encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        assert st_bad == 400
        assert err_bad["error"] == "invalid_limit"

        st_priv, err_priv = _request(
            server_url,
            "GET",
            "/v1/map?url=http%3A%2F%2F127.0.0.1%2F",
        )
        assert st_priv == 400
        assert err_priv["error"] == "blocked_url"


class TestMcpScrapeAndMapTools:
    def test_tools_registered_in_full_and_compact_profiles(self) -> None:
        srv = _make_mcp_server()
        full_names = {t["name"] for t in srv.get_tools()}
        assert "scrape_url" in full_names
        assert "map_site" in full_names
        srv.schema_profile = "compact"
        compact_names = {t["name"] for t in srv.get_tools()}
        assert "scrape_url" in compact_names
        assert "map_site" in compact_names

    def test_mcp_scrape_url_success_truncation_and_evidence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        long_body = (
            "<html><body><main><h1>Doc</h1>"
            + "<p>Repeated technical prose about web crawling and scraping pipelines.</p>" * 40
            + "</main></body></html>"
        )
        _patch_routes(
            monkeypatch,
            {"https://example.com/doc": (long_body.encode("utf-8"), "text/html; charset=utf-8")},
        )
        srv = _make_mcp_server()
        raw = srv.handle_tool(
            "scrape_url",
            {
                "url": "https://example.com/doc",
                "fit": True,
                "citations": True,
                "max_length": 120,
            },
        )
        data = json.loads(raw)
        assert data["url"] == "https://example.com/doc"
        assert data["truncations"]
        assert data["meta"]["evidence_stored"] is True
        ev_id = data["meta"]["evidence_id"]
        assert ev_id
        # 经 inspect_evidence 可取回截断前的完整内容
        inspected = json.loads(
            srv.handle_tool("inspect_evidence", {"evidence_id": ev_id, "offset": 0, "limit": 5000})
        )
        assert len(inspected["text"]) > 500

    def test_mcp_map_site_and_ssrf_gate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_routes(monkeypatch, _default_routes())
        srv = _make_mcp_server()
        mapped = json.loads(
            srv.handle_tool(
                "map_site",
                {"url": "https://example.com/", "search": "auth", "limit": 2},
            )
        )
        assert mapped["links"][0] == "https://example.com/docs/auth"
        assert mapped["truncated"] is True
        assert mapped["meta"]["evidence_stored"] is True

        # MCP SSRF 门禁拦截私网地址
        blocked_scrape = json.loads(
            srv.handle_tool("scrape_url", {"url": "http://127.0.0.1/secret"})
        )
        assert blocked_scrape["error"] == "unsafe target"
        blocked_map = json.loads(
            srv.handle_tool("map_site", {"url": "http://169.254.169.254/latest/"})
        )
        assert blocked_map["error"] == "unsafe target"

    def test_mcp_scrape_non_truncated_and_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_routes(
            monkeypatch,
            {
                "https://example.com/short": (b"<main><p>Short clean page</p></main>", "text/html"),
                "https://example.com/pdf": (b"%PDF-1.4", "application/pdf"),
            },
        )
        srv = _make_mcp_server()
        short = json.loads(srv.handle_tool("scrape_url", {"url": "https://example.com/short"}))
        assert "Short clean page" in short["markdown"]
        assert "truncations" not in short

        # ScrapeError -> 结构化 MCP 错误（非 HTML 415 / map_site 非法 limit 400）
        err_pdf = json.loads(srv.handle_tool("scrape_url", {"url": "https://example.com/pdf"}))
        assert err_pdf["error_code"] == "not_html"
        assert err_pdf["status"] == 415

        err_map = json.loads(
            srv.handle_tool("map_site", {"url": "https://example.com/short", "limit": 99999})
        )
        assert err_map["error_code"] == "invalid_limit"
        assert err_map["status"] == 400

        # 当 evidence_store 拒收超限完整结果时，不伪装成已存证据
        srv.evidence_store = EvidenceStore(max_records=1, max_bytes=1024 * 1024)
        monkeypatch.setattr(srv.evidence_store, "put", lambda *_a, **_k: None)
        long_html = (
            "<main>"
            + "<p>Long content paragraph for testing evidence rejection.</p>" * 20
            + "</main>"
        )
        _patch_routes(
            monkeypatch,
            {"https://example.com/huge": (long_html.encode("utf-8"), "text/html")},
        )
        res_unavail = json.loads(
            srv.handle_tool("scrape_url", {"url": "https://example.com/huge", "max_length": 80})
        )
        assert res_unavail["meta"]["evidence_stored"] is False
        assert res_unavail["meta"]["evidence_reason"] == "full_result_exceeds_store_limit"
