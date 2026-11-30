"""深度审计加固单测：HTTP 安全头/缓存/GZip/SSE 停机、并发与清理、核心库泄漏与安全边界。"""

from __future__ import annotations

import asyncio
import gzip
import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
import pytest

from web_crawler import AsyncFetcher, Fetcher, Selector, compute_fingerprint, similarity_score
from web_crawler.app import _crawler_core as cr
from web_crawler.app import _scrape, _ui_helpers, _ui_http, db, ui
from web_crawler.app._ui_runner import ReverseAgentRunner
from web_crawler.app._ui_state import CaptchaJobState, ReverseJobState
from web_crawler.fetchers import fetcher as fetcher_mod
from web_crawler.parser.adaptive import AdaptiveStorage, best_match
from web_crawler.robots import RobotsPolicy
from web_crawler.spider import CacheMiddleware, Request, Spider
from web_crawler.spider.sitemap import SitemapSpider, _sitemap_body


@pytest.fixture
def isolated_ui_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离的临时 SQLite + ThreadingHTTPServer（带 _shutdown_event），不触碰仓库数据库。"""
    db_path = tmp_path / "audit_test.db"
    monkeypatch.setattr(db, "_DB_PATH", str(db_path))
    db.close_thread_connection()
    db.init_db()
    with ui.JOBS_LOCK:
        saved_jobs = dict(ui.JOBS)
        ui.JOBS.clear()
    with ui.REVERSE_JOBS_LOCK:
        saved_rev = dict(ui.REVERSE_JOBS)
        ui.REVERSE_JOBS.clear()
    with ui.CAPTCHA_JOBS_LOCK:
        saved_cap = dict(ui.CAPTCHA_JOBS)
        ui.CAPTCHA_JOBS.clear()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ui_http.Handler)
    server.daemon_threads = True
    shutdown_event = threading.Event()
    server._shutdown_event = shutdown_event  # type: ignore[attr-defined]
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", server, shutdown_event
    finally:
        shutdown_event.set()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        with ui.JOBS_LOCK:
            ui.JOBS.clear()
            ui.JOBS.update(saved_jobs)
        with ui.REVERSE_JOBS_LOCK:
            ui.REVERSE_JOBS.clear()
            ui.REVERSE_JOBS.update(saved_rev)
        with ui.CAPTCHA_JOBS_LOCK:
            ui.CAPTCHA_JOBS.clear()
            ui.CAPTCHA_JOBS.update(saved_cap)
        db.close_thread_connection()


def _raw_http(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    parsed = urlparse(base_url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, data
    finally:
        conn.close()


# ===========================================================================
# 1. Web Console HTTP 安全头、ETag/304、GZip 与请求体边界
# ===========================================================================


class TestHttpSecurityHeadersAndCaching:
    def test_security_headers_on_html_json_static_and_404(self, isolated_ui_server) -> None:
        base_url, _, _ = isolated_ui_server
        for path, expected_status in (
            ("/", 200),
            ("/activity", 200),
            ("/static/js/01-theme-tabs.js", 200),
            ("/nonexistent-audit-path", 404),
        ):
            status, hdrs, _ = _raw_http(base_url, "GET", path)
            assert status == expected_status
            assert hdrs["x-content-type-options"] == "nosniff"
            assert hdrs["x-frame-options"] == "SAMEORIGIN"
            assert hdrs["referrer-policy"] == "same-origin"

        _, json_hdrs, _ = _raw_http(base_url, "GET", "/activity")
        assert json_hdrs["cache-control"] == "no-store"

    def test_index_gzip_etag_and_304(self, isolated_ui_server) -> None:
        base_url, _, _ = isolated_ui_server
        status, hdrs, raw_gz = _raw_http(
            base_url, "GET", "/", headers={"Accept-Encoding": "gzip, deflate"}
        )
        assert status == 200
        assert hdrs.get("content-encoding") == "gzip"
        assert hdrs.get("vary") == "Accept-Encoding"
        assert hdrs.get("cache-control") == "no-cache"
        etag = hdrs["etag"]
        assert "Web Crawler 控制台" in gzip.decompress(raw_gz).decode("utf-8")

        # 精确 ETag 与弱 ETag 均返回 304
        for inm in (etag, f"W/{etag}"):
            st304, h304, body304 = _raw_http(base_url, "GET", "/", headers={"If-None-Match": inm})
            assert st304 == 304
            assert body304 == b""
            assert h304["x-content-type-options"] == "nosniff"

    def test_static_js_gzip_respects_q0_and_caches(self, isolated_ui_server) -> None:
        base_url, _, _ = isolated_ui_server
        js_path = "/static/js/03-reverse-agent.js"
        on_disk = (_ui_helpers.STATIC_DIR / "js" / "03-reverse-agent.js").read_bytes()

        st1, h1, b1 = _raw_http(base_url, "GET", js_path, headers={"Accept-Encoding": "gzip"})
        assert st1 == 200
        assert h1.get("content-encoding") == "gzip"
        assert gzip.decompress(b1) == on_disk

        # 第二次命中内存缓存并校验 q=0 显式拒绝 gzip
        st2, h2, b2 = _raw_http(base_url, "GET", js_path, headers={"Accept-Encoding": "gzip;q=0"})
        assert st2 == 200
        assert "content-encoding" not in h2
        assert b2 == on_disk

    def test_large_json_compressed_when_accepted(self, isolated_ui_server) -> None:
        base_url, _, _ = isolated_ui_server
        # 构造大于 1 KiB 的响应体（/reverse/status）
        rjob = ReverseJobState(id="gz1", url="https://example.com", task="t", config={})
        rjob.analysis = "x" * 2048
        with ui.REVERSE_JOBS_LOCK:
            ui.REVERSE_JOBS["gz1"] = rjob

        st, hdrs, data = _raw_http(
            base_url, "GET", "/reverse/status?id=gz1", headers={"Accept-Encoding": "gzip"}
        )
        assert st == 200
        assert hdrs.get("content-encoding") == "gzip"
        assert json.loads(gzip.decompress(data).decode("utf-8"))["id"] == "gz1"

        st_plain, hdrs_plain, data_plain = _raw_http(
            base_url, "GET", "/reverse/status?id=gz1", headers={"Accept-Encoding": "identity"}
        )
        assert st_plain == 200
        assert "content-encoding" not in hdrs_plain
        assert json.loads(data_plain.decode("utf-8"))["id"] == "gz1"

    def test_accepts_gzip_and_etag_matches_helpers(self) -> None:
        assert _ui_http._accepts_gzip(None) is False
        assert _ui_http._accepts_gzip("") is False
        assert _ui_http._accepts_gzip("br, deflate") is False
        assert _ui_http._accepts_gzip("gzip") is True
        assert _ui_http._accepts_gzip("br, gzip;q=0.5") is True
        assert _ui_http._accepts_gzip("gzip;q=0") is False
        assert _ui_http._accepts_gzip("gzip;q=invalid") is False

        assert _ui_http._etag_matches(None, '"abc"') is False
        assert _ui_http._etag_matches("*", '"abc"') is True
        assert _ui_http._etag_matches('"x", W/"abc"', '"abc"') is True
        assert _ui_http._etag_matches('"other"', '"abc"') is False


class TestHttpRobustnessAndShutdown:
    def test_invalid_content_length_returns_clean_error(self, isolated_ui_server) -> None:
        base_url, _, _ = isolated_ui_server
        for path in (
            "/run",
            "/open-output",
            "/reverse/run",
            "/reverse/config/export",
            "/reverse/config/import",
            "/captcha/run",
            "/captcha/image",
            "/v1/scrape",
        ):
            st, _, raw = _raw_http(
                base_url,
                "POST",
                path,
                headers={
                    "Content-Length": "-5",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            payload = json.loads(raw.decode("utf-8"))
            assert st in (200, 400)
            assert "error" in payload or "message" in payload

        st_nan, _, raw_nan = _raw_http(
            base_url,
            "POST",
            "/run",
            headers={"Content-Length": "abc", "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert st_nan == 200
        assert json.loads(raw_nan.decode("utf-8"))["ok"] is False

    def test_reverse_and_captcha_eviction_keeps_recent_history(self, isolated_ui_server) -> None:
        base_url, _, _ = isolated_ui_server
        with ui.REVERSE_JOBS_LOCK:
            for i in range(ui.MAX_REVERSE_JOBS + 2):
                rj = ReverseJobState(id=f"r{i}", url="https://example.com", task="t", config={})
                rj.status = "done"
                ui.REVERSE_JOBS[rj.id] = rj
        with patch.object(_ui_http, "run_reverse_job"):
            resp = httpx.post(
                f"{base_url}/reverse/run",
                data={"url": "https://example.com", "task": "test"},
            )
        assert resp.status_code == 200
        with ui.REVERSE_JOBS_LOCK:
            assert len(ui.REVERSE_JOBS) == ui.MAX_REVERSE_JOBS
            assert "r0" not in ui.REVERSE_JOBS
            assert f"r{ui.MAX_REVERSE_JOBS + 1}" in ui.REVERSE_JOBS

        with ui.CAPTCHA_JOBS_LOCK:
            for i in range(ui.MAX_CAPTCHA_JOBS + 2):
                cj = CaptchaJobState(id=f"c{i}", url="https://example.com")
                cj.status = "done"
                ui.CAPTCHA_JOBS[cj.id] = cj
        with patch.object(_ui_http, "run_captcha_job"):
            resp_cap = httpx.post(f"{base_url}/captcha/run", data={"url": "https://example.com"})
        assert resp_cap.status_code == 200
        with ui.CAPTCHA_JOBS_LOCK:
            assert len(ui.CAPTCHA_JOBS) == ui.MAX_CAPTCHA_JOBS
            assert "c0" not in ui.CAPTCHA_JOBS
            assert f"c{ui.MAX_CAPTCHA_JOBS + 1}" in ui.CAPTCHA_JOBS

    def test_reverse_sse_exits_promptly_on_shutdown_event(self, isolated_ui_server) -> None:
        base_url, _, shutdown_event = isolated_ui_server
        rjob = ReverseJobState(id="sse-stop", url="https://example.com", task="t", config={})
        rjob.status = "running"
        with ui.REVERSE_JOBS_LOCK:
            ui.REVERSE_JOBS[rjob.id] = rjob

        def _trigger_shutdown() -> None:
            time.sleep(0.15)
            shutdown_event.set()

        t = threading.Thread(target=_trigger_shutdown, daemon=True)
        t.start()
        started = time.monotonic()
        with httpx.stream("GET", f"{base_url}/reverse/stream?id=sse-stop", timeout=5) as resp:
            assert resp.status_code == 200
            assert resp.headers.get("x-accel-buffering") == "no"
            chunks = list(resp.iter_lines())
        elapsed = time.monotonic() - started
        t.join(timeout=2)
        assert any(": keep-alive" in line for line in chunks)
        assert elapsed < 2.0

    def test_reverse_runner_exception_sets_finished_at(self) -> None:
        rjob = ReverseJobState(id="err-fin", url="https://example.com", task="t", config={})
        with patch("web_crawler.ai.llm.DeepSeekProvider", side_effect=RuntimeError("no key")):
            ReverseAgentRunner().run_job(rjob)
        snap = rjob.snapshot()
        assert snap["status"] == "error"
        assert snap["finished_at"] is not None


class TestDbPruneAndStaleFinishing:
    def test_prune_includes_done_partial_skipped_and_keeps_finishing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(db, "_DB_PATH", str(tmp_path / "prune.db"))
        db.close_thread_connection()
        db.init_db()
        try:
            old_ts = time.time() - 120 * 86400
            for tid, status in (
                ("t-done", "done"),
                ("t-partial", "partial"),
                ("t-skipped", "skipped"),
                ("t-finishing", "finishing"),
            ):
                db.create_task(tid, "https://example.com", {}, str(tmp_path))
                db.update_task_status(tid, status)
                conn = db._get_conn()
                conn.execute(
                    "UPDATE tasks SET created_at = ?, finished_at = ?, summary = '' WHERE id = ?",
                    (old_ts, old_ts, tid),
                )
                conn.commit()

            # 空 summary 不抛 JSONDecodeError
            task = db.get_task("t-finishing")
            assert task is not None
            assert task["summary"] == {}

            assert db.prune_finished_tasks(90) == 3
            remaining = {t["id"] for t in db.list_tasks()["tasks"]}
            assert remaining == {"t-finishing"}

            # fail_stale_running_tasks 覆盖 finishing
            assert db.fail_stale_running_tasks() == 1
            stale = db.get_task("t-finishing")
            assert stale is not None
            assert stale["status"] == "error"
        finally:
            db.close_thread_connection()


# ===========================================================================
# 2. 静态前端防回退守卫（Favicon / FOUC / GFW-safe / XSS / FormData / IME）
# ===========================================================================


class TestStaticFrontendGuards:
    def test_html_has_svg_favicon_fouc_script_and_no_external_cdns(self) -> None:
        html = _ui_helpers.PAGE
        assert 'rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in html
        assert '<meta name="color-scheme" content="light dark">' in html
        # FOUC 防护内联脚本必须在 <style> 之前
        fouc_pos = html.index("localStorage.getItem('crawler-theme')")
        style_pos = html.index("<style>")
        assert fouc_pos < style_pos
        # 零外部 CDN / GFW 受限字体外链
        for forbidden in ("fonts.googleapis.com", "fonts.gstatic.com", "cdn.jsdelivr", "unpkg.com"):
            assert forbidden not in html
        assert ".captcha-result-pre" in html
        assert "color: var(--text)" in html

    def test_js_files_fixed_runtime_bugs_and_xss(self) -> None:
        js_dir = _ui_helpers.STATIC_DIR / "js"
        js01 = (js_dir / "01-theme-tabs.js").read_text(encoding="utf-8")
        js02 = (js_dir / "02-crawler.js").read_text(encoding="utf-8")
        js03 = (js_dir / "03-reverse-agent.js").read_text(encoding="utf-8")
        js04 = (js_dir / "04-history-results.js").read_text(encoding="utf-8")
        js05 = (js_dir / "05-captcha.js").read_text(encoding="utf-8")

        assert "function isImeComposing" in js01
        assert "function copyToClipboard" in js01
        assert "'\\\\n操作失败：'" not in js02
        assert js03.index("var STEP_COLORS") < js03.index("function renderStep")
        assert "new URLSearchParams(new FormData(reverseForm))" in js03
        assert "addEventListener('gone'" in js03
        assert "compositionstart" in js04
        assert "function capSetStatus" in js05
        assert "tr.innerHTML" not in js05


# ===========================================================================
# 3. 核心库泄漏、安全与热路径回归测试
# ===========================================================================


class TestCoreReliabilityAndPerfFixes:
    def test_fetcher_and_async_fetcher_aclose_calls_httpx_aclose(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        closed_calls: list[str] = []

        class _HttpxLikeAsyncClient:
            async def aclose(self) -> None:
                closed_calls.append("aclose")

        async def _run() -> None:
            monkeypatch.setattr(fetcher_mod, "HAS_CURL_CFFI", False)
            monkeypatch.setattr(fetcher_mod, "HAS_HTTPX", True)
            f = Fetcher()
            f._async_session = _HttpxLikeAsyncClient()
            await f.aclose()
            af = AsyncFetcher()
            af._async_session = _HttpxLikeAsyncClient()
            await af.aclose()

        asyncio.run(_run())
        assert closed_calls == ["aclose", "aclose"]

    def test_next_redirect_strips_credentials_cross_origin_and_downgrade(self) -> None:
        f = Fetcher.__new__(Fetcher)
        f.allow_private_hosts = True
        raw_cross = MagicMock(status_code=302, headers={"Location": "https://other.example/x"})
        hdrs = {
            "Authorization": "Bearer secret",
            "Proxy-Authorization": "Basic abc",
            "Cookie": "sid=123",
            "X-Keep": "ok",
        }
        _, _, next_h = f._next_redirect(raw_cross, "https://a.example/1", "GET", hdrs) or (
            "",
            None,
            {},
        )
        assert "Authorization" not in next_h
        assert "Proxy-Authorization" not in next_h
        assert "Cookie" not in next_h
        assert next_h["X-Keep"] == "ok"

        # 同主机但 HTTPS -> HTTP 降级同样剥离凭据
        raw_down = MagicMock(status_code=302, headers={"Location": "http://a.example/plain"})
        _, _, down_h = f._next_redirect(raw_down, "https://a.example/sec", "GET", hdrs) or (
            "",
            None,
            {},
        )
        assert "Authorization" not in down_h
        assert "Cookie" not in down_h

        # 同源 HTTPS -> HTTPS 保留凭据
        raw_same = MagicMock(status_code=302, headers={"Location": "https://A.EXAMPLE/next"})
        _, _, same_h = f._next_redirect(raw_same, "https://a.example/sec", "GET", hdrs) or (
            "",
            None,
            {},
        )
        assert same_h["Authorization"] == "Bearer secret"
        assert same_h["Cookie"] == "sid=123"

    def test_nav_check_catches_disallowed_scheme(self) -> None:
        f = Fetcher(allow_private_hosts=False)
        try:
            check = f._nav_check()
            reason = check("file:///etc/passwd")
            assert reason is not None
            assert "scheme" in reason.lower()
        finally:
            f.close()

    def test_scrape_closes_only_current_thread_fetcher(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        other_closed = False
        this_closed = False

        class _FakeFetcher:
            def __init__(self, marker: str) -> None:
                self.marker = marker

            def close(self) -> None:
                nonlocal other_closed, this_closed
                if self.marker == "other":
                    other_closed = True
                else:
                    this_closed = True

        other_fetcher = _FakeFetcher("other")
        this_fetcher = _FakeFetcher("this")
        with cr._app_fetchers_lock:
            cr._app_fetchers.append(other_fetcher)
            cr._app_fetchers.append(this_fetcher)
        cr._fetchers_local.cache = {("k", None, "30"): this_fetcher}

        monkeypatch.setattr(_scrape, "validate_url_host", lambda *_a, **_k: None)
        monkeypatch.setattr(
            cr,
            "fetch",
            lambda *_a, **_k: (
                b"<html><title>Hi</title><body><p>Hello</p></body></html>",
                "text/html",
            ),
        )
        try:
            res = _scrape.scrape_page("https://example.com/")
            assert res["title"] == "Hi"
            assert this_closed is True
            assert other_closed is False
            with cr._app_fetchers_lock:
                assert this_fetcher not in cr._app_fetchers
                assert other_fetcher in cr._app_fetchers
        finally:
            with cr._app_fetchers_lock:
                if other_fetcher in cr._app_fetchers:
                    cr._app_fetchers.remove(other_fetcher)

    def test_sitemap_body_blocks_gzip_bomb_and_handles_empty(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # 空 gzip 流返回 b""
        assert _sitemap_body(gzip.compress(b"")) == b""
        # 超限 gzip bomb 抛 zlib.error
        bomb = gzip.compress(b"A" * 4096)
        with pytest.raises(Exception, match="exceeds"):
            _sitemap_body(bomb, max_bytes=1024)

        # 通过 SitemapSpider 验证 bomb 被安全跳过而非崩溃
        class _FakeFetcher:
            def get(self, url: str, **_kw: Any):
                from web_crawler.response import Response

                return Response(url=url, status=200, content=gzip.compress(b"A" * 2048))

        class _BombSpider(SitemapSpider):
            sitemap_urls = ["https://example.com/sitemap.xml.gz"]
            sitemap_rules = [(r"/page", "parse")]

            def parse(self, response: Any):
                yield response.url

        with (
            patch("web_crawler.spider.sitemap._MAX_SITEMAP_BYTES", 512),
            patch(
                "web_crawler.spider.sitemap._sitemap_body",
                side_effect=lambda c: _sitemap_body(c, max_bytes=512),
            ),
        ):
            items = _BombSpider(fetcher=_FakeFetcher()).run()
        assert items == []

    def test_cache_expired_entry_skips_body_read(self, tmp_path: Path) -> None:
        from web_crawler.response import Response

        mw = CacheMiddleware(tmp_path, ttl=1.0)
        req = Request("https://example.com/cached")
        resp = Response(url=req.url, status=200, content=b"hello world")
        key = mw.cache_key(req.method, req.url)
        mw._store(key, req, resp)

        # 把 stored_at 改旧以触发过期
        meta_path = mw._meta_path(key)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["stored_at"] = time.time() - 10.0
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

        with patch.object(
            mw, "_read_body", side_effect=AssertionError("should not read expired body")
        ):
            assert mw._load(key) is None
        assert not meta_path.exists()

    def test_adaptive_best_match_and_similarity_edges(self, tmp_path: Path) -> None:
        page = Selector('<div><p id="a" class="x">Hello</p><p class="y">World</p></div>')
        p_el = page.css_first("#a").element
        fp = compute_fingerprint(p_el)
        assert similarity_score(fp, fp) == pytest.approx(1.0)
        assert similarity_score("[]", fp) == 0.0
        assert similarity_score("{bad", fp) == 0.0
        assert best_match([p_el], "{bad") == (None, 0.0)
        assert best_match([p_el], "[]") == (None, 0.0)

        with AdaptiveStorage(tmp_path / "ad.sqlite3") as store:
            sel = Selector(
                '<div><a id="k" class="btn">Buy</a></div>',
                url="https://shop.example",
                adaptive=True,
                storage=store,
            )
            sel.css_first("#k", auto_save=True)
            # 无 tag 记录也能走通全树候选路径
            store.save("shop.example", "#notag", fp, tag="", text="Hello")
            sel2 = Selector(
                '<div><p class="x">Hello</p></div>',
                url="https://shop.example",
                adaptive=True,
                storage=store,
            )
            found = sel2.css_first("#notag", adaptive=True)
            assert found is not None
            assert found.text == "Hello"
            # 直接调用 Adaptors.find_adaptive 同样走 tag 预筛与无记录分支
            assert sel2._adaptors is not None
            matched, score = sel2._adaptors.find_adaptive("#k", list(sel.element.iter()))
            assert matched is not None and score >= 0.5
            assert sel2._adaptors.find_adaptive("#missing", list(sel.element.iter())) == (None, 0.0)
            assert sel2._adaptors.find_adaptive("#k", list(sel2.element.iter())) == (None, 0.0)

    def test_robots_crawl_delay_cache_invalidates_on_change(self) -> None:
        policy = RobotsPolicy("BotA")
        url = "https://robots-cache.example/page"
        rp1 = RobotFileParser()
        rp1.parse(["User-agent: *", "Crawl-delay: 2"])
        policy._cache["https://robots-cache.example"] = rp1
        assert policy.crawl_delay(url) == 2.0
        # 第二次命中缓存
        assert policy.crawl_delay(url) == 2.0

        # 替换解析器后自动失效
        rp2 = RobotFileParser()
        rp2.parse(["User-agent: *", "Crawl-delay: 5"])
        policy._cache["https://robots-cache.example"] = rp2
        assert policy.crawl_delay(url) == 5.0

        # 切换 user_agent 后自动失效
        policy._lines["https://robots-cache.example"] = [
            "User-agent: BotB",
            "Crawl-delay: 9",
            "User-agent: *",
            "Crawl-delay: 5",
        ]
        policy.user_agent = "BotB"
        assert policy.crawl_delay(url) == 9.0

    def test_spider_stream_early_break_settles_pending_tasks(self) -> None:
        from web_crawler.response import Response

        class _SlowFetcher:
            async def async_get(self, url: str, **_kw: Any) -> Response:
                if url.endswith("/slow"):
                    await asyncio.sleep(5)
                return Response(url=url, status=200, content=b"ok")

        class _StreamSpider(Spider):
            start_urls = ["https://example.com/fast", "https://example.com/slow"]
            max_concurrency = 2

            def parse(self, response: Response):
                yield {"url": response.url}

        async def _consume_one() -> list[dict[str, str]]:
            out: list[dict[str, str]] = []
            gen = _StreamSpider(fetcher=_SlowFetcher()).stream()
            try:
                async for item in gen:
                    out.append(item)
                    break
            finally:
                await gen.aclose()
            return out

        items = asyncio.run(_consume_one())
        assert len(items) == 1
        assert items[0]["url"].endswith("/fast")
