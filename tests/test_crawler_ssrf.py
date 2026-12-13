"""旧 Crawler 路径的 SSRF 防护回归：入口静态校验 + 重定向逐跳校验。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from web_crawler.crawler import Crawler


@pytest.mark.asyncio
async def test_crawl_rejects_private_start_url() -> None:
    """私网起始 URL 在抓取入口即被拒绝，不进入传输层。"""
    crawler = Crawler(respect_robots=False, delay=0)
    results = await crawler.crawl("http://127.0.0.1:8080/", max_pages=1)
    assert len(results) == 1
    assert results[0].status_code == 0
    assert results[0].error


@pytest.mark.asyncio
async def test_crawl_rejects_metadata_endpoint() -> None:
    """云元数据地址（169.254.169.254）同样被入口拦截。"""
    crawler = Crawler(respect_robots=False, delay=0)
    results = await crawler.crawl("http://169.254.169.254/latest/meta-data", max_pages=1)
    assert len(results) == 1
    assert results[0].status_code == 0
    assert results[0].error


@pytest.mark.asyncio
async def test_fetch_blocks_redirect_to_private() -> None:
    """302 指向内网时不得跟随：只发出第一跳请求，返回明确错误。"""
    crawler = Crawler(respect_robots=False, delay=0)
    first = MagicMock()
    first.status_code = 302
    first.headers = {"location": "http://169.254.169.254/latest"}
    first.url = "https://example.com/a"
    client = AsyncMock()
    client.get = AsyncMock(return_value=first)

    result = await crawler.fetch(client, "https://example.com/a")

    assert result.status_code == 0
    assert result.error
    assert client.get.call_count == 1


@pytest.mark.asyncio
async def test_fetch_follows_safe_redirect() -> None:
    """公开目标的同域重定向仍正常跟随并提取正文。"""
    crawler = Crawler(respect_robots=False, delay=0)
    first = MagicMock()
    first.status_code = 302
    first.headers = {"location": "https://example.com/b"}
    first.url = "https://example.com/a"
    second = MagicMock()
    second.status_code = 200
    second.text = "<html><body>done</body></html>"
    client = AsyncMock()
    client.get = AsyncMock(side_effect=[first, second])

    result = await crawler.fetch(client, "https://example.com/a")

    assert result.status_code == 200
    assert result.error is None
    assert client.get.call_count == 2
