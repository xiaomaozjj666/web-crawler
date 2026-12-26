"""异步 robots、普通响应上限与异步用户钩子的回归测试。"""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from web_crawler import AsyncFetcher, Fetcher, Response, Spider, compat
from web_crawler.exceptions import ConfigError, FetchError
from web_crawler.fetchers import fetcher as fetcher_mod
from web_crawler.fetchers._download import StreamContext
from web_crawler.spider import ItemPipeline


class _PageSpider(Spider):
    start_urls = ["https://public.example/"]

    def parse(self, response: Response) -> Any:
        return None


@pytest.mark.asyncio
async def test_async_robots_uses_fetcher_ssrf_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """robots URL 必须先过统一 SSRF 入口，被拒绝时不得进入传输层。"""
    validated: list[str] = []
    transport_calls: list[str] = []
    original_validate = Fetcher._validate_target

    def spy_validate(self: Fetcher, url: str) -> None:
        validated.append(url)
        original_validate(self, url)

    async def forbidden_transport(self: Fetcher, *args: Any) -> httpx.Response:
        transport_calls.append(str(args[1]))
        raise AssertionError("unsafe robots URL reached the transport")

    monkeypatch.setattr(Fetcher, "_validate_target", spy_validate)
    monkeypatch.setattr(Fetcher, "_send_with_redirects_async", forbidden_transport)
    monkeypatch.setattr(Fetcher, "_stream_with_redirects_async", forbidden_transport)
    async with Fetcher(resolve_hosts=False, allow_private_hosts=False) as fetcher:
        spider = _PageSpider(fetcher=fetcher)
        spider.respect_robots = True
        # SSRF 拒绝必须安全拒绝 robots 与后续页面请求，不能失败放行。
        assert await spider._robots_allowed_async("http://127.0.0.1/private") is False

    assert validated == ["http://127.0.0.1/robots.txt"]
    assert transport_calls == []


@pytest.mark.asyncio
async def test_async_robots_yields_loop_and_preserves_single_flight_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """robots 等待期间其他任务可运行；同 host 并发首查也只拉取一次。"""

    class SlowRobotsFetcher:
        def __init__(self) -> None:
            self.calls: list[str] = []
            self.release_robots = asyncio.Event()

        async def async_get(self, url: str, **kwargs: Any) -> Response:
            self.calls.append(url)
            if url.endswith("/robots.txt"):
                # 只有另一个事件循环任务能解除该等待；若 worker 同步阻塞便超时。
                await self.release_robots.wait()
                return Response(url, 200, b"User-agent: *\nCrawl-delay: 0\n")
            return Response(url, 200, b"<html></html>")

    class TwoPages(_PageSpider):
        start_urls = ["https://public.example/a", "https://public.example/b"]
        max_concurrency = 2
        respect_robots = True

    fetcher = SlowRobotsFetcher()
    legacy_calls: list[str] = []

    def forbidden_legacy_fetch(url: str, timeout: float = 10.0) -> str:
        legacy_calls.append(url)
        raise AssertionError("async worker used synchronous urllib robots fetch")

    monkeypatch.setattr("web_crawler.spider.spider.fetch_robots_text", forbidden_legacy_fetch)
    spider = TwoPages(fetcher=fetcher)

    async def independent_heartbeat() -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        fetcher.release_robots.set()

    heartbeat = asyncio.create_task(independent_heartbeat())
    await asyncio.wait_for(spider.async_run(), timeout=1.0)
    await heartbeat

    assert legacy_calls == []
    assert fetcher.calls.count("https://public.example/robots.txt") == 1
    assert spider.stats.pages_crawled == 2


def _raw_response(url: str, content: bytes, *, content_length: str | None = None) -> httpx.Response:
    headers = {} if content_length is None else {"Content-Length": content_length}
    return httpx.Response(
        200,
        headers=headers,
        content=content,
        request=httpx.Request("GET", url),
    )


def test_fetcher_get_default_limit_and_per_request_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """普通 get 默认带 64 MiB 上限，调用方仍可显式传 None 关闭。"""
    url = "https://public.example/large"
    with Fetcher(allow_private_hosts=True) as fetcher:
        assert fetcher.max_bytes == 64 * 1024 * 1024
        monkeypatch.setattr(
            fetcher,
            "_send_with_redirects_sync",
            lambda *args: _raw_response(url, b"12345"),
        )
        assert fetcher.get(url, max_bytes=None).content == b"12345"


def test_fetcher_get_max_bytes_rejects_oversized_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同步普通 get 显式上限走流式读取：超过 max_bytes 中途即抛明确 FetchError。"""
    url = "https://public.example/large"
    with Fetcher(allow_private_hosts=True, max_bytes=4) as fetcher:
        stream = SimpleNamespace(
            raw=_raw_response(url, b"12345"),
            iter_chunks=lambda chunk_size: iter([b"12345"]),
            close=lambda: None,
        )
        monkeypatch.setattr(fetcher, "_open_bounded_stream_sync", lambda *args: stream)
        with pytest.raises(FetchError, match=r"response exceeds max_bytes \(4 bytes\)"):
            fetcher.get(url)


@pytest.mark.asyncio
async def test_async_fetcher_get_max_bytes_checks_decoded_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """异步 get 显式上限走流式读取：Content-Length 未暴露真实大小也在读取中途拦截。"""
    url = "https://public.example/large"

    async def _aiter(chunk_size: int):
        yield b"12345"

    async def _aclose() -> None:
        return None

    async with AsyncFetcher(allow_private_hosts=True) as fetcher:
        stream = SimpleNamespace(
            raw=_raw_response(url, b"12345", content_length="3"),
            aiter_chunks=lambda chunk_size: _aiter(chunk_size),
            aclose=_aclose,
        )
        monkeypatch.setattr(fetcher, "_open_bounded_stream_async", AsyncMock(return_value=stream))
        with pytest.raises(FetchError, match=r"streamed body exceeded the limit"):
            await fetcher.get(url, max_bytes=4)


@pytest.mark.asyncio
async def test_async_fetcher_get_max_bytes_checks_decoded_body_with_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """带查询参数的请求同样走流式硬限额：Content-Length 未暴露真实大小时中途拦截。"""
    url = "https://public.example/large"
    yielded = 0
    closed = False

    async def _aiter(chunk_size: int):
        nonlocal yielded
        for _ in range(10):
            yielded += 1
            yield b"123"

    async def _aclose() -> None:
        nonlocal closed
        closed = True

    async with AsyncFetcher(allow_private_hosts=True) as fetcher:
        stream = SimpleNamespace(
            raw=_raw_response(url, b"", content_length="3"),
            aiter_chunks=lambda chunk_size: _aiter(chunk_size),
            aclose=_aclose,
        )
        monkeypatch.setattr(fetcher, "_open_bounded_stream_async", AsyncMock(return_value=stream))
        with pytest.raises(FetchError, match=r"streamed body exceeded the limit"):
            await fetcher.get(url, params={"x": "1"}, max_bytes=4)
    assert yielded == 2
    assert closed is True


def test_default_path_sync_streams_and_aborts_early_without_content_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认 max_bytes 路径（不传显式 max_bytes）同样流式读取，无 Content-Length 时超限即断。"""
    monkeypatch.setattr(fetcher_mod, "_DEFAULT_MAX_BYTES", 1024)
    url = "https://public.example/chunked-huge"
    yielded = 0
    closed = False

    class _ChunkedRaw:
        url = "https://public.example/chunked-huge"
        status_code = 200
        headers: dict[str, str] = {}  # 无 Content-Length

        def iter_content(self):
            nonlocal yielded
            for _ in range(100):  # 总计 25,600 bytes >> 1,024 bytes
                yielded += 1
                yield b"A" * 256

        def iter_bytes(self, chunk_size: int):
            return self.iter_content()

        def close(self) -> None:
            nonlocal closed
            closed = True

    with Fetcher(allow_private_hosts=True) as fetcher:
        assert fetcher.max_bytes == 1024
        raw = _ChunkedRaw()
        monkeypatch.setattr(
            fetcher,
            "_stream_once_sync",
            lambda *args: StreamContext(raw, None, fetcher=fetcher, use_curl=fetcher._use_curl),
        )
        with pytest.raises(FetchError, match=r"response exceeds max_bytes \(1024 bytes\)"):
            fetcher.get(url)

    # 仅消费 5 块（1280 > 1024）即中止，未耗尽剩余 95 块，且立即关闭流
    assert yielded == 5
    assert closed is True


@pytest.mark.asyncio
async def test_default_path_async_streams_and_aborts_early_without_content_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """异步默认 max_bytes 路径（不传显式 max_bytes）同样流式读取、无 Content-Length 时中途截断。"""
    monkeypatch.setattr(fetcher_mod, "_DEFAULT_MAX_BYTES", 1024)
    url = "https://public.example/chunked-huge"
    yielded = 0
    closed = False

    class _AsyncChunkedRaw:
        url = "https://public.example/chunked-huge"
        status_code = 200
        headers: dict[str, str] = {}  # 无 Content-Length

        async def aiter_content(self):
            nonlocal yielded
            for _ in range(100):
                yielded += 1
                yield b"B" * 256

        async def aiter_bytes(self, chunk_size: int):
            async for chunk in self.aiter_content():
                yield chunk

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    async with AsyncFetcher(allow_private_hosts=True) as fetcher:
        assert fetcher.max_bytes == 1024
        raw = _AsyncChunkedRaw()

        async def _fake_stream_once(*args: Any) -> StreamContext:
            return StreamContext(raw, None, fetcher=fetcher, use_curl=fetcher._use_curl)

        monkeypatch.setattr(fetcher, "_stream_once_async", _fake_stream_once)
        with pytest.raises(FetchError, match=r"response exceeds max_bytes \(1024 bytes\)"):
            await fetcher.get(url)

    assert yielded == 5
    assert closed is True


@pytest.mark.asyncio
async def test_default_path_streams_with_params_and_post_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """带 params / json 的默认路径请求也走流式硬限额并提前中止。"""
    monkeypatch.setattr(fetcher_mod, "_DEFAULT_MAX_BYTES", 512)
    url = "https://public.example/api"
    sync_yielded = 0
    async_yielded = 0

    class _Raw:
        def __init__(self, is_async: bool) -> None:
            self.url = url
            self.status_code = 200
            self.headers: dict[str, str] = {}
            self._is_async = is_async
            self.closed = False

        def iter_content(self):
            nonlocal sync_yielded
            for _ in range(40):
                sync_yielded += 1
                yield b"X" * 200

        def iter_bytes(self, chunk_size: int):
            return self.iter_content()

        async def aiter_content(self):
            nonlocal async_yielded
            for _ in range(40):
                async_yielded += 1
                yield b"Y" * 200

        async def aiter_bytes(self, chunk_size: int):
            async for chunk in self.aiter_content():
                yield chunk

        def close(self) -> None:
            self.closed = True

        async def aclose(self) -> None:
            self.closed = True

    raw_sync = _Raw(False)
    with Fetcher(allow_private_hosts=True) as f:
        monkeypatch.setattr(
            f,
            "_stream_once_sync",
            lambda *args: StreamContext(raw_sync, None, fetcher=f, use_curl=f._use_curl),
        )
        with pytest.raises(FetchError, match=r"max_bytes \(512 bytes\)"):
            f.get(url, params={"page": "1"})
    assert sync_yielded == 3
    assert raw_sync.closed is True

    raw_async = _Raw(True)
    async with AsyncFetcher(allow_private_hosts=True) as af:

        async def _open_async(*args: Any) -> StreamContext:
            return StreamContext(raw_async, None, fetcher=af, use_curl=af._use_curl)

        monkeypatch.setattr(af, "_stream_once_async", _open_async)
        with pytest.raises(FetchError, match=r"max_bytes \(512 bytes\)"):
            await af.post(url, json={"k": "v"})
    assert async_yielded == 3
    assert raw_async.closed is True


@pytest.mark.parametrize("use_curl", [False, True])
@pytest.mark.asyncio
async def test_default_path_real_chunked_server_aborts_early_and_reuses_session(
    monkeypatch: pytest.MonkeyPatch,
    use_curl: bool,
) -> None:
    """端到端真实分块 HTTP 服务（无 Content-Length）：默认路径中途截断且后续复用正常。"""
    if use_curl and not compat.HAS_CURL_CFFI:
        pytest.skip("curl_cffi not installed")

    monkeypatch.setattr(fetcher_mod, "_DEFAULT_MAX_BYTES", 2048)
    if not use_curl:
        monkeypatch.setattr(fetcher_mod, "HAS_CURL_CFFI", False)
        monkeypatch.setattr(fetcher_mod, "HAS_HTTPX", True)

    total_chunks = 512  # 512 * 1024 = 512 KiB >> 2 KiB

    class _ChunkedHandler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/chunked":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                payload = b"Z" * 1024
                frame = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n"
                try:
                    for _ in range(total_chunks):
                        self.wfile.write(frame)
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    # 客户端超限主动断流
                    pass
                return
            body = b"small-ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ChunkedHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 同步默认路径
        with Fetcher(allow_private_hosts=True, timeout=5.0) as f:
            with pytest.raises(FetchError, match=r"response exceeds max_bytes \(2048 bytes\)"):
                f.get(f"{base}/chunked")
            # 中途断流关闭后同一会话仍可正常复用
            ok = f.get(f"{base}/ok")
            assert ok.status == 200
            assert ok.content == b"small-ok"

        # 异步默认路径
        async with AsyncFetcher(allow_private_hosts=True, timeout=5.0) as af:
            with pytest.raises(FetchError, match=r"response exceeds max_bytes \(2048 bytes\)"):
                await af.get(f"{base}/chunked")
            ok_async = await af.get(f"{base}/ok")
            assert ok_async.status == 200
            assert ok_async.content == b"small-ok"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_to_response_and_stream_context_mock_fallback() -> None:
    """覆盖 _to_response 整包 max_bytes 守卫与 StreamContext 对 mock/stub 响应的兜底。"""
    url = "https://public.example/data"
    with Fetcher(allow_private_hosts=True) as f:
        # _to_response 直接校验 Content-Length 与实收字节
        with pytest.raises(FetchError, match="Content-Length is 10 bytes"):
            f._to_response(_raw_response(url, b"0123456789", content_length="10"), {}, max_bytes=4)
        with pytest.raises(FetchError, match="received 5 bytes"):
            f._to_response(_raw_response(url, b"12345", content_length="3"), {}, max_bytes=4)

        # MagicMock 未配置 iter_bytes 时退回 .content；显式配置后走流式
        m_plain = MagicMock()
        m_plain.content = b"abc"
        ctx_plain = StreamContext(m_plain, None, fetcher=f, use_curl=False)
        assert list(ctx_plain.iter_chunks(64)) == [b"abc"]
        ctx_plain.close()

        m_stream = MagicMock()
        m_stream.iter_bytes.return_value = iter([b"x", b"y"])
        ctx_stream = StreamContext(m_stream, None, fetcher=f, use_curl=False)
        assert list(ctx_stream.iter_chunks(64)) == [b"x", b"y"]
        ctx_stream.close()


@pytest.mark.asyncio
async def test_bounded_stream_retries_on_mid_read_transport_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流式读取中途发生网络断连时仍按 retries 重试并关闭断流句柄。"""
    url = "https://public.example/flaky"
    closed_count = 0
    attempt_no = 0

    class _FlakyRaw:
        def __init__(self, fail: bool) -> None:
            self.url = url
            self.status_code = 200
            self.headers: dict[str, str] = {}
            self._fail = fail

        def iter_content(self):
            yield b"part-"
            if self._fail:
                raise OSError("connection reset mid-body")
            yield b"done"

        def iter_bytes(self, chunk_size: int):
            return self.iter_content()

        async def aiter_content(self):
            yield b"part-"
            if self._fail:
                raise OSError("connection reset mid-body")
            yield b"done"

        async def aiter_bytes(self, chunk_size: int):
            async for c in self.aiter_content():
                yield c

        def close(self) -> None:
            nonlocal closed_count
            closed_count += 1

        async def aclose(self) -> None:
            nonlocal closed_count
            closed_count += 1

    monkeypatch.setattr(fetcher_mod.time, "sleep", lambda _s: None)
    with Fetcher(allow_private_hosts=True, retries=1) as f:

        def _open_sync(*args: Any) -> StreamContext:
            nonlocal attempt_no
            attempt_no += 1
            return StreamContext(
                _FlakyRaw(fail=attempt_no == 1), None, fetcher=f, use_curl=f._use_curl
            )

        monkeypatch.setattr(f, "_stream_once_sync", _open_sync)
        resp = f.get(url)
        assert resp.content == b"part-done"
    assert closed_count == 2

    attempt_no = 0
    closed_count = 0

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(fetcher_mod.asyncio, "sleep", _no_sleep)
    async with AsyncFetcher(allow_private_hosts=True, retries=1) as af:

        async def _open_async(*args: Any) -> StreamContext:
            nonlocal attempt_no
            attempt_no += 1
            return StreamContext(
                _FlakyRaw(fail=attempt_no == 1), None, fetcher=af, use_curl=af._use_curl
            )

        monkeypatch.setattr(af, "_stream_once_async", _open_async)
        resp_a = await af.get(url)
        assert resp_a.content == b"part-done"
    assert closed_count == 2


@pytest.mark.asyncio
async def test_unbounded_max_bytes_none_and_helper_edge_branches(
    local_server: str,
) -> None:
    """max_bytes=None 走整包路径（sync/async），并覆盖小工具边缘分支。"""
    # _header_get_ci 兼容小写键与空头；_client_supports_build_send 拒绝 MagicMock
    assert fetcher_mod._header_get_ci({}, "Content-Length") is None
    assert fetcher_mod._header_get_ci({"content-length": "42"}, "Content-Length") == "42"
    assert fetcher_mod._client_supports_build_send(MagicMock()) is False

    # sync max_bytes=None（覆盖 _send_with_redirects_sync + _send_once_sync）
    with Fetcher(allow_private_hosts=True, timeout=5.0) as f:
        r_sync = f.get(local_server + "/", max_bytes=None)
        assert r_sync.status == 200
        r_no_redir = f.get(local_server + "/", max_bytes=None, allow_redirects=False)
        assert r_no_redir.status == 200

        # StreamContext.aclose() 对仅有 sync close() 的桩响应优雅降级
        closed_sync = {"n": 0}
        raw_sync_only = SimpleNamespace(
            content=b"z",
            close=lambda: closed_sync.__setitem__("n", closed_sync["n"] + 1),
        )
        ctx = StreamContext(raw_sync_only, None, fetcher=f, use_curl=False)
        chunks = [c async for c in ctx.aiter_chunks(64)]
        assert chunks == [b"z"]
        await ctx.aclose()
        assert closed_sync["n"] == 1

    # async max_bytes=None（覆盖 _send_with_redirects_async + _send_once_async）
    async with AsyncFetcher(allow_private_hosts=True, timeout=5.0) as af:
        r_async = await af.get(local_server + "/", max_bytes=None)
        assert r_async.status == 200
        r_async_no_redir = await af.get(local_server + "/", max_bytes=None, allow_redirects=False)
        assert r_async_no_redir.status == 200


@pytest.mark.asyncio
async def test_unbounded_path_error_redirect_and_500_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """覆盖 max_bytes=None 整包路径的重定向超限、5xx 耗尽与传输异常归还分支。"""
    url = "https://public.example/loop"
    redir_raw = httpx.Response(302, headers={"Location": url}, request=httpx.Request("GET", url))
    err500_raw = httpx.Response(500, content=b"boom", request=httpx.Request("GET", url))

    # 1. sync/async max_bytes=None 重定向超限 + 500 重试耗尽
    with Fetcher(allow_private_hosts=True, max_redirects=1, retries=0) as f:
        monkeypatch.setattr(f, "_send_once_sync", lambda *a: redir_raw)
        with pytest.raises(FetchError, match="too many redirects"):
            f.get(url, max_bytes=None)
        monkeypatch.setattr(f, "_send_once_sync", lambda *a: err500_raw)
        assert f.get(url, max_bytes=None).status == 500
        # 同步带 params 且 allow_redirects=False 走流式单跳
        stream_raw = _raw_response(url, b"ok")
        monkeypatch.setattr(
            f,
            "_stream_once_sync",
            lambda *a: StreamContext(stream_raw, None, fetcher=f, use_curl=False),
        )
        assert f.get(url, params={"a": "1"}, allow_redirects=False).content == b"ok"

    async with AsyncFetcher(allow_private_hosts=True, max_redirects=1, retries=0) as af:
        monkeypatch.setattr(af, "_send_once_async", AsyncMock(return_value=redir_raw))
        with pytest.raises(FetchError, match="too many redirects"):
            await af.get(url, max_bytes=None)
        monkeypatch.setattr(af, "_send_once_async", AsyncMock(return_value=err500_raw))
        assert (await af.get(url, max_bytes=None)).status == 500
        # 异步带 params 且 allow_redirects=False 走流式单跳
        stream_raw = _raw_response(url, b"ok-a")
        monkeypatch.setattr(
            af,
            "_stream_once_async",
            AsyncMock(return_value=StreamContext(stream_raw, None, fetcher=af, use_curl=False)),
        )
        assert (await af.get(url, params={"a": "1"}, allow_redirects=False)).content == b"ok-a"

    # 2. _send_once_sync / _send_once_async 在 curl/httpx 抛异常时正常透传
    class _FailSync:
        def request(self, **_kw: Any) -> Any:
            raise OSError("boom-sync")

        def close(self) -> None:
            pass

    class _FailAsync:
        async def request(self, **_kw: Any) -> Any:
            raise OSError("boom-async")

        async def aclose(self) -> None:
            pass

    for use_curl in (True, False):
        f2 = Fetcher(allow_private_hosts=True, retries=0)
        f2._use_curl = use_curl
        f2._session = _FailSync()
        with pytest.raises(OSError, match="boom-sync"):
            f2._send_once_sync("GET", url, None, None, None, {}, None, 1.0, False, True)
        f2._session = None
        f2.close()

        af2 = AsyncFetcher(allow_private_hosts=True, retries=0)
        af2._use_curl = use_curl
        af2._async_session = _FailAsync()
        with pytest.raises(OSError, match="boom-async"):
            await af2._send_once_async("GET", url, None, None, None, {}, None, 1.0, False, True)
        af2._async_session = None
        await af2.aclose()


def test_fetcher_get_rejects_negative_max_bytes_before_transport() -> None:
    """负数上限快失败，不进入 SSRF DNS 或网络传输。"""
    with Fetcher(max_bytes=None) as fetcher, pytest.raises(ConfigError, match="max_bytes"):
        fetcher.get("https://public.example/", max_bytes=-1)
    with pytest.raises(ConfigError, match="max_bytes"):
        Fetcher(max_bytes=-1)


@pytest.mark.asyncio
async def test_async_callback_and_mixed_sync_async_item_pipelines() -> None:
    """async 回调被 await，同步/异步管道按声明顺序处理同一 item。"""

    class SyncPipeline(ItemPipeline):
        def process_item(self, item: dict[str, Any], spider: Spider) -> dict[str, Any]:
            item["steps"] = ["sync"]
            return item

    class AsyncPipeline(ItemPipeline):
        async def process_item(self, item: dict[str, Any], spider: Spider) -> dict[str, Any]:
            await asyncio.sleep(0)
            item["steps"].append("async")
            return item

    class AsyncCallbackSpider(_PageSpider):
        item_pipelines = [SyncPipeline, AsyncPipeline]

        async def parse(self, response: Response) -> list[dict[str, Any]]:
            await asyncio.sleep(0)
            return [{"url": response.url}]

    class ImmediateFetcher:
        async def async_get(self, url: str, **kwargs: Any) -> Response:
            return Response(url, 200, b"<html></html>")

    items = await AsyncCallbackSpider(fetcher=ImmediateFetcher()).async_run()
    assert items == [{"url": "https://public.example/", "steps": ["sync", "async"]}]
