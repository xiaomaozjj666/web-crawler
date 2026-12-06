"""Comprehensive offline unit & integration tests for ``web_crawler.channels``.

Covers:
- Base abstractions & helper utilities (cross-repo schema validation).
- All 6 built-in structured adapters: xueqiu, announcement, v2ex, bilibili, github, rss.
- ChannelRegistry (register, overwrite, unregister, get, list, match_url, parse, SSRF-guarded fetch).
- CLI subcommands (``web-crawler channels list|parse|fetch``, ``--json`` contract, zero flag conflict).
- MCP channel tools (``list_channels``, ``channel_doctor``, ``parse_channel``, ``fetch_channel``).
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import web_crawler
from web_crawler.app import crawler as app_crawler
from web_crawler.channels import (
    AnnouncementAdapter,
    BilibiliAdapter,
    ChannelAdapter,
    ChannelEngagement,
    ChannelRecord,
    ChannelRegistry,
    ChannelResult,
    GitHubAdapter,
    RssAdapter,
    V2exAdapter,
    XueqiuAdapter,
    create_default_registry,
    get_default_registry,
    is_channels_invocation,
    run_channels_cli,
)
from web_crawler.channels.base import (
    coerce_int,
    coerce_optional_float,
    extract_symbol_from_text,
    load_json_payload,
    normalize_cn_symbol,
    normalize_timestamp,
    strip_html_text,
)
from web_crawler.exceptions import ConfigError, FetchError, ParseError, UnsafeTargetError
from web_crawler.mcp import _ssrf_gate
from web_crawler.mcp.server import ReverseMCPServer
from web_crawler.response import Response

# ---------------------------------------------------------------------------
# Helpers & Base Models
# ---------------------------------------------------------------------------


def test_base_helpers_and_cross_repo_record_schema() -> None:
    assert strip_html_text("<p>Hello&nbsp;<b>World</b></p>") == "Hello World"
    assert strip_html_text(None) == ""
    assert coerce_int("1.5万") == 15000
    assert coerce_int("2.3k") == 2300
    assert coerce_int("1,234") == 1234
    assert coerce_int(True, default=7) == 7
    assert coerce_int("bad", default=5) == 5
    assert coerce_optional_float("0.75") == 0.75
    assert coerce_optional_float(False) is None
    assert coerce_optional_float("nan_text") is None

    # Symbol normalization
    assert normalize_cn_symbol("600519") == "SH600519"
    assert normalize_cn_symbol("600519.SH") == "SH600519"
    assert normalize_cn_symbol("000001") == "SZ000001"
    assert normalize_cn_symbol("300750.SZ") == "SZ300750"
    assert normalize_cn_symbol("830799") == "BJ830799"
    assert normalize_cn_symbol("AAPL") == "AAPL"
    assert normalize_cn_symbol("") == ""
    assert extract_symbol_from_text("看好$贵州茅台(SH600519)$业绩增长") == "SH600519"
    assert extract_symbol_from_text("普通文本") == ""

    # Timestamp normalization (epoch ms, epoch s, ISO, CN datetime, RFC-2822)
    assert normalize_timestamp(1733443200000) == "2024-12-06T00:00:00Z"
    assert normalize_timestamp(1733443200) == "2024-12-06T00:00:00Z"
    assert normalize_timestamp("2026-12-06T08:00:00Z") == "2026-12-06T08:00:00Z"
    assert normalize_timestamp("2026-12-06 08:30:00") == "2026-12-06T08:30:00Z"
    assert normalize_timestamp("Sun, 06 Dec 2026 08:00:00 GMT") == "2026-12-06T08:00:00Z"
    assert normalize_timestamp(0) == ""
    assert normalize_timestamp(None) == ""

    rec = ChannelRecord(
        channel="xueqiu",
        symbol="SH600519",
        title="茅台季报超预期",
        summary="营收稳健增长",
        published_at="2026-12-06T08:00:00Z",
        url="https://xueqiu.com/123/456",
        author="价值研究",
        engagement=ChannelEngagement(likes=120, replies=34, views=5600),
        raw_sentiment=0.82,
    )
    assert rec.publishedAt == "2026-12-06T08:00:00Z"
    d = rec.to_dict()
    assert d == {
        "channel": "xueqiu",
        "symbol": "SH600519",
        "title": "茅台季报超预期",
        "summary": "营收稳健增长",
        "publishedAt": "2026-12-06T08:00:00Z",
        "url": "https://xueqiu.com/123/456",
        "author": "价值研究",
        "engagement": {"likes": 120, "replies": 34, "views": 5600},
        "rawSentiment": 0.82,
    }

    with pytest.raises(ParseError):
        load_json_payload("")
    with pytest.raises(ParseError):
        load_json_payload("{broken")


# ---------------------------------------------------------------------------
# 1. Xueqiu Adapter
# ---------------------------------------------------------------------------


def test_xueqiu_adapter_urls_headers_and_cross_repo_parse() -> None:
    adapter = XueqiuAdapter()
    assert "symbol=SH600519" in adapter.build_url("statuses", symbol="600519", count=10, page=2)
    assert "listV2.json" in adapter.build_url("hot", count=5)
    assert "q=%E8%8C%85%E5%8F%B0" in adapter.build_url("search", query="茅台")
    with pytest.raises(ConfigError):
        adapter.build_url("statuses")
    with pytest.raises(ConfigError):
        adapter.build_url("search")
    with pytest.raises(ConfigError):
        adapter.build_url("unknown_action")

    hdrs_cookie = adapter.request_headers("statuses", env={"XUEQIU_COOKIE": "xq_a_token=abc; u=1"})
    assert hdrs_cookie["Cookie"] == "xq_a_token=abc; u=1"
    hdrs_token = adapter.request_headers("statuses", env={"XUEQIU_TOKEN": "tok123"})
    assert hdrs_token["Cookie"] == "xq_a_token=tok123"

    payload = {
        "list": [
            {
                "id": 998877,
                "title": "茅台三季报拆解",
                "text": "<p>关注$贵州茅台(SH600519)$现金流表现。</p>",
                "created_at": 1733443200000,
                "target": "/1001/998877",
                "user": {"id": 1001, "screen_name": "财报观察"},
                "like_count": 88,
                "reply_count": 19,
                "view_count": 4200,
            },
            {
                "id": 998878,
                "text": "宁德时代储能业务放量明显。持续跟踪订单。",
                "created_at": 1733446800000,
                "user": {"id": 2002, "name": "新能源研究员"},
                "fav_count": 12,
                "comment_count": 3,
                "stockCorrelation": ["300750"],
            },
        ]
    }
    res = adapter.parse_payload(json.dumps(payload), action="statuses")
    assert res.channel == "xueqiu"
    assert res.action == "statuses"
    assert len(res.records) == 2

    first = res.records[0].to_dict()
    assert first == {
        "channel": "xueqiu",
        "symbol": "SH600519",
        "title": "茅台三季报拆解",
        "summary": "关注$贵州茅台(SH600519)$现金流表现。",
        "publishedAt": "2024-12-06T00:00:00Z",
        "url": "https://xueqiu.com/1001/998877",
        "author": "财报观察",
        "engagement": {"likes": 88, "replies": 19, "views": 4200},
    }
    second = res.records[1].to_dict()
    assert second["symbol"] == "SZ300750"
    assert second["title"] == "宁德时代储能业务放量明显。"
    assert second["url"] == "https://xueqiu.com/2002/998878"
    assert second["engagement"] == {"likes": 12, "replies": 3, "views": 0}

    # Nested data.items envelope (hot listV2 shape)
    hot_payload = {"data": {"items": [{"original_status": payload["list"][0]}]}}
    hot_res = adapter.parse_payload(hot_payload, action="hot")
    assert len(hot_res.records) == 1
    assert hot_res.records[0].symbol == "SH600519"


# ---------------------------------------------------------------------------
# 2. Announcement Adapter (A 股公告)
# ---------------------------------------------------------------------------


def test_announcement_adapter_eastmoney_and_cninfo_shapes() -> None:
    adapter = AnnouncementAdapter()
    assert "stock_list=600519" in adapter.build_url("list", symbol="SH600519")
    assert "keyword=%E4%B8%9A%E7%BB%A9" in adapter.build_url("search", query="业绩")
    assert "art_code=AN20261206001" in adapter.build_url("detail", art_code="AN20261206001")
    with pytest.raises(ConfigError):
        adapter.build_url("search")
    with pytest.raises(ConfigError):
        adapter.build_url("detail")

    # Eastmoney list payload
    em_payload = {
        "data": {
            "list": [
                {
                    "art_code": "AN20261206001",
                    "title": "关于2026年中期利润分配方案的公告",
                    "notice_date": "2026-12-06 00:00:00",
                    "codes": [
                        {"stock_code": "600519", "short_name": "贵州茅台", "market_code": "1"}
                    ],
                    "columns": [{"column_name": "利润分配"}],
                }
            ]
        }
    }
    res = adapter.parse_payload(em_payload, action="list")
    assert len(res.records) == 1
    rec = res.records[0].to_dict()
    assert rec["channel"] == "announcement"
    assert rec["symbol"] == "SH600519"
    assert rec["author"] == "贵州茅台"
    assert rec["publishedAt"] == "2026-12-06T00:00:00Z"
    assert rec["url"] == "https://data.eastmoney.com/notices/detail/600519/AN20261206001.html"
    assert rec["engagement"] == {"likes": 0, "replies": 0, "views": 0}
    assert rec["metadata"]["art_code"] == "AN20261206001"
    assert rec["metadata"]["categories"] == ["利润分配"]

    # Eastmoney detail payload
    detail_payload = {
        "data": {
            "art_code": "AN20261206001",
            "notice_title": "关于回购股份进展的公告",
            "notice_content": "截至本公告披露日，公司已累计回购股份 100 万股。",
            "notice_date": "2026-12-06 16:00:00",
            "codes": [{"stock_code": "000001", "short_name": "平安银行"}],
        }
    }
    detail_res = adapter.parse_payload(detail_payload, action="detail")
    assert len(detail_res.records) == 1
    assert detail_res.records[0].symbol == "SZ000001"
    assert "累计回购股份" in detail_res.records[0].summary

    # CNINFO payload
    cninfo_payload = {
        "announcements": [
            {
                "secCode": "300750",
                "secName": "宁德时代",
                "announcementId": "1220001",
                "announcementTitle": "<em>2026年</em>第三季度报告",
                "announcementTime": 1733443200000,
                "adjunctUrl": "finalpage/2026-12-06/1220001.PDF",
            }
        ]
    }
    cn_res = adapter.parse_payload(cninfo_payload, action="list")
    assert len(cn_res.records) == 1
    cn_rec = cn_res.records[0].to_dict()
    assert cn_rec["symbol"] == "SZ300750"
    assert cn_rec["title"] == "2026年 第三季度报告"
    assert cn_rec["url"] == "https://static.cninfo.com.cn/finalpage/2026-12-06/1220001.PDF"
    assert cn_rec["metadata"]["pdf_url"] == cn_rec["url"]


# ---------------------------------------------------------------------------
# 3. V2EX Adapter
# ---------------------------------------------------------------------------


def test_v2ex_adapter_topics_and_replies() -> None:
    adapter = V2exAdapter()
    assert adapter.build_url("hot").endswith("/topics/hot.json")
    assert adapter.build_url("latest").endswith("/topics/latest.json")
    assert "id=1024" in adapter.build_url("topic", topic_id=1024)
    assert "replies/show.json?topic_id=1024" in adapter.build_url(
        "topic", topic_id=1024, replies=True
    )
    assert "node_name=python" in adapter.build_url("node", node="python")
    assert (
        adapter.request_headers("hot", env={"V2EX_TOKEN": "tok"})["Authorization"] == "Bearer tok"
    )
    with pytest.raises(ConfigError):
        adapter.build_url("topic")
    with pytest.raises(ConfigError):
        adapter.build_url("node")

    combined = {
        "topic": {
            "id": 1024,
            "title": "Python 3.14 性能体验分享",
            "content": "升级后爬取速度提升明显",
            "created": 1733443200,
            "replies": 2,
            "member": {"username": "dev_a"},
            "node": {"name": "python", "title": "Python"},
        },
        "replies": [
            {
                "id": 1,
                "content": "确实快了很多！",
                "created": 1733443300,
                "member": {"username": "dev_b"},
            }
        ],
    }
    res = adapter.parse_payload(combined, action="topic")
    assert len(res.records) == 1
    rec = res.records[0]
    assert rec.title == "Python 3.14 性能体验分享"
    assert rec.author == "dev_a"
    assert rec.engagement.replies == 2
    assert rec.metadata["node"] == "python"
    assert len(rec.metadata["replies"]) == 1

    # Standalone replies list
    reply_list = [
        {
            "id": 9,
            "topic_id": 1024,
            "content": "赞同楼上观点",
            "created": 1733443500,
            "member": {"username": "u2"},
        }
    ]
    r_res = adapter.parse_payload(reply_list, action="topic")
    assert r_res.records[0].metadata["kind"] == "reply"
    assert r_res.records[0].url == "https://www.v2ex.com/t/1024"

    # V2 error envelope
    with pytest.raises(ParseError, match="rate limited"):
        adapter.parse_payload({"success": False, "result": None, "message": "rate limited"})


# ---------------------------------------------------------------------------
# 4. Bilibili Adapter
# ---------------------------------------------------------------------------


def test_bilibili_adapter_video_pages_subtitles_and_search() -> None:
    adapter = BilibiliAdapter()
    assert "bvid=BV1xx411c7mD" in adapter.build_url("video", bvid="BV1xx411c7mD")
    assert "aid=170001" in adapter.build_url("video", aid=170001)
    assert "pagelist?bvid=BV1xx411c7mD" in adapter.build_url("pages", bvid="BV1xx411c7mD")
    assert "cid=12345" in adapter.build_url("subtitle", bvid="BV1xx411c7mD", cid=12345)
    assert adapter.build_url("subtitle", subtitle_url="//aisubtitle.hdslb.com/a.json").startswith(
        "https://"
    )
    assert "keyword=python" in adapter.build_url("search", query="python")
    assert (
        adapter.request_headers("video", env={"BILIBILI_SESSDATA": "sd1"})["Cookie"]
        == "SESSDATA=sd1"
    )
    with pytest.raises(ConfigError):
        adapter.build_url("video", bvid="invalid")
    with pytest.raises(ConfigError):
        adapter.build_url("pages")
    with pytest.raises(ConfigError):
        adapter.build_url("subtitle", bvid="BV1xx411c7mD")

    video_payload = {
        "code": 0,
        "data": {
            "bvid": "BV1xx411c7mD",
            "aid": 170001,
            "cid": 12345,
            "title": "爬虫工程实战课",
            "desc": "完整讲解异步抓取与 TLS 指纹",
            "pubdate": 1733443200,
            "duration": 620,
            "tname": "科技",
            "owner": {"name": "技术UP"},
            "stat": {"view": 50000, "like": 3200, "reply": 410},
            "pages": [
                {"page": 1, "cid": 12345, "part": "简介", "duration": 120},
                {"page": 2, "cid": 12346, "part": "实战", "duration": 500},
            ],
            "subtitle": {
                "list": [{"lan": "zh-CN", "lan_doc": "中文", "subtitle_url": "//sub/1.json"}]
            },
        },
    }
    res = adapter.parse_payload(video_payload, action="video")
    assert len(res.records) == 1
    rec = res.records[0]
    assert rec.title == "爬虫工程实战课"
    assert rec.url == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert rec.engagement == ChannelEngagement(likes=3200, replies=410, views=50000)
    assert len(rec.metadata["pages"]) == 2
    assert len(rec.metadata["subtitles"]) == 1

    # Pagelist
    pages_res = adapter.parse_payload(
        {"code": 0, "data": [{"page": 1, "cid": 11, "part": "开篇", "duration": 60}]},
        action="pages",
        bvid="BV1xx411c7mD",
    )
    assert pages_res.records[0].url == "https://www.bilibili.com/video/BV1xx411c7mD?p=1"

    # Direct subtitle body
    sub_body = {
        "body": [
            {"from": 0.0, "to": 2.5, "content": "大家好"},
            {"from": 2.5, "to": 5.0, "content": "欢迎收看"},
        ]
    }
    sub_res = adapter.parse_payload(sub_body, action="subtitle", bvid="BV1xx411c7mD")
    assert sub_res.records[0].summary == "大家好\n欢迎收看"
    assert sub_res.records[0].metadata["segment_count"] == 2

    # Player v2 subtitle track listing
    tracks_res = adapter.parse_payload(
        {
            "code": 0,
            "data": {
                "bvid": "BV1xx411c7mD",
                "cid": 11,
                "subtitle": {
                    "subtitles": [
                        {"lan": "ai-zh", "lan_doc": "中文(自动)", "subtitle_url": "//sub/ai.json"}
                    ]
                },
            },
        },
        action="subtitle",
    )
    assert tracks_res.records[0].url == "https://sub/ai.json"

    # Search payload
    search_res = adapter.parse_payload(
        {
            "code": 0,
            "data": {
                "result": [
                    {
                        "bvid": "BV1xx411c7mD",
                        "title": "<em class='k'>Python</em>",
                        "description": "教程",
                        "author": "UP",
                        "play": 999,
                        "like": 50,
                        "review": 10,
                    }
                ]
            },
        },
        action="search",
    )
    assert search_res.records[0].title == "Python"
    assert search_res.records[0].engagement.views == 999

    # Error code
    with pytest.raises(ParseError, match="-404"):
        adapter.parse_payload({"code": -404, "message": "稿件不存在"})


# ---------------------------------------------------------------------------
# 5. GitHub Adapter
# ---------------------------------------------------------------------------


def test_github_adapter_repo_issues_releases_and_search() -> None:
    adapter = GitHubAdapter()
    assert adapter.build_url("repo", repo="owner/proj") == "https://api.github.com/repos/owner/proj"
    assert "/issues?state=closed" in adapter.build_url(
        "issues", owner="owner", name="proj", state="closed"
    )
    assert "/releases?" in adapter.build_url("releases", repo="owner/proj")
    assert "/search/repositories?" in adapter.build_url("search", query="web-crawler")
    assert (
        adapter.request_headers("repo", env={"GITHUB_TOKEN": "ghp_test"})["Authorization"]
        == "Bearer ghp_test"
    )
    with pytest.raises(ConfigError):
        adapter.build_url("repo", repo="bad_slug")
    with pytest.raises(ConfigError):
        adapter.build_url("issues", repo="owner/proj", state="invalid")

    repo_res = adapter.parse_payload(
        {
            "full_name": "xiaomao/web-crawler",
            "description": "Stealth web crawler",
            "html_url": "https://github.com/xiaomao/web-crawler",
            "owner": {"login": "xiaomao"},
            "stargazers_count": 512,
            "forks_count": 40,
            "open_issues_count": 3,
            "subscribers_count": 25,
            "language": "Python",
            "topics": ["crawler", "scraping"],
            "pushed_at": "2026-12-06T06:00:00Z",
        },
        action="repo",
    )
    assert repo_res.records[0].engagement == ChannelEngagement(likes=512, replies=3, views=25)
    assert repo_res.records[0].metadata["language"] == "Python"

    issue_res = adapter.parse_payload(
        [
            {
                "number": 42,
                "title": "Add channels registry",
                "body": "Support Agent-Reach adapters",
                "html_url": "https://github.com/xiaomao/web-crawler/issues/42",
                "user": {"login": "alice"},
                "comments": 5,
                "reactions": {"total_count": 11},
                "state": "open",
                "labels": [{"name": "enhancement"}],
                "created_at": "2026-12-05T10:00:00Z",
            }
        ],
        action="issues",
    )
    assert issue_res.records[0].metadata["kind"] == "issue"
    assert issue_res.records[0].metadata["labels"] == ["enhancement"]
    assert issue_res.records[0].engagement == ChannelEngagement(likes=11, replies=5, views=0)

    rel_res = adapter.parse_payload(
        [
            {
                "tag_name": "v1.0.0",
                "name": "Release 1.0",
                "body": "Major update",
                "html_url": "https://github.com/xiaomao/web-crawler/releases/tag/v1.0.0",
                "author": {"login": "bot"},
                "published_at": "2026-12-06T01:00:00Z",
                "assets": [{"download_count": 120}, {"download_count": 80}],
            }
        ],
        action="releases",
    )
    assert rel_res.records[0].metadata["tag_name"] == "v1.0.0"
    assert rel_res.records[0].engagement.views == 200

    with pytest.raises(ParseError, match="Not Found"):
        adapter.parse_payload({"message": "Not Found"})


# ---------------------------------------------------------------------------
# 6. RSS 2.0 / Atom 1.0 Adapter
# ---------------------------------------------------------------------------


def test_rss_and_atom_adapter_parsing_and_xxe_guard() -> None:
    adapter = RssAdapter()
    assert (
        adapter.build_url("feed", url="https://example.com/feed.xml")
        == "https://example.com/feed.xml"
    )
    with pytest.raises(ConfigError):
        adapter.build_url("feed", url="file:///etc/passwd")

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <title>Tech Blog</title>
        <item>
          <title>Crawling in 2026</title>
          <link>https://example.com/posts/1</link>
          <description>&lt;p&gt;Structured &lt;b&gt;extraction&lt;/b&gt; guide.&lt;/p&gt;</description>
          <dc:creator>Bob</dc:creator>
          <pubDate>Sun, 06 Dec 2026 08:00:00 GMT</pubDate>
          <guid>post-1</guid>
          <category>Python</category>
        </item>
      </channel>
    </rss>"""
    rss_res = adapter.parse_payload(rss_xml)
    assert rss_res.metadata["feed_format"] == "rss"
    assert rss_res.metadata["feed_title"] == "Tech Blog"
    assert len(rss_res.records) == 1
    assert rss_res.records[0].summary == "Structured extraction guide."
    assert rss_res.records[0].author == "Bob"
    assert rss_res.records[0].published_at == "2026-12-06T08:00:00Z"

    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Atom Feed</title>
      <entry>
        <id>urn:uuid:1234</id>
        <title>Atom Release</title>
        <link href="https://example.com/atom/1" rel="alternate"/>
        <updated>2026-12-06T09:30:00Z</updated>
        <summary>Release notes summary</summary>
        <author><name>Carol</name></author>
        <category term="releases"/>
      </entry>
    </feed>"""
    atom_res = adapter.parse_payload(atom_xml.encode("utf-8"))
    assert atom_res.metadata["feed_format"] == "atom"
    assert atom_res.records[0].url == "https://example.com/atom/1"
    assert atom_res.records[0].author == "Carol"
    assert atom_res.records[0].metadata["categories"] == ["releases"]

    # Reject XXE DOCTYPE/ENTITY
    xxe = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss/>'
    with pytest.raises(ParseError, match="DOCTYPE/ENTITY"):
        adapter.parse_payload(xxe)
    with pytest.raises(ParseError, match="unsupported feed root"):
        adapter.parse_payload("<html><body>not a feed</body></html>")


# ---------------------------------------------------------------------------
# ChannelRegistry & SSRF-guarded fetch
# ---------------------------------------------------------------------------


def test_registry_lifecycle_matching_and_ssrf_guarded_fetch() -> None:
    reg = create_default_registry()
    names = [item["name"] for item in reg.list_channels()]
    assert names == ["announcement", "bilibili", "github", "rss", "v2ex", "xueqiu"]
    assert reg.has("xueqiu")
    assert reg.match_url("https://api.github.com/repos/a/b") is reg.get("github")
    assert reg.match_url("https://xueqiu.com/S/SH600519") is reg.get("xueqiu")
    assert reg.match_url("https://unknown.example.org") is None

    with pytest.raises(ConfigError, match="unknown channel"):
        reg.get("nonexistent")

    class CustomAdapter(ChannelAdapter):
        name = "custom"
        label = "Custom"
        domains = ("custom.example.com",)
        actions = ("items",)

        def build_url(self, action: str, **params: Any) -> str:
            self.validate_action(action)
            return str(params.get("url") or "https://custom.example.com/items.json")

        def parse_payload(
            self,
            payload: str | bytes | Any,
            *,
            action: str | None = None,
            source_url: str = "",
            **params: Any,
        ) -> ChannelResult:
            data = load_json_payload(payload)
            return ChannelResult(
                channel=self.name,
                action=self.validate_action(action),
                records=[
                    ChannelRecord(channel=self.name, title=str(data["title"]), url=source_url)
                ],
                source_url=source_url,
            )

    reg.register(CustomAdapter())
    with pytest.raises(ConfigError, match="already registered"):
        reg.register(CustomAdapter())
    reg.register(CustomAdapter(), overwrite=True)

    # Fetch with injected fetcher returning Response
    resp = Response("https://custom.example.com/items.json", 200, b'{"title":"ok"}', {})
    fetched = reg.fetch(
        "custom",
        fetcher=lambda url, headers, timeout: resp,
        resolve_ssrf=False,
    )
    assert fetched.fetched is True
    assert fetched.status_code == 200
    assert fetched.records[0].title == "ok"

    # SSRF guard blocks loopback / private / cloud metadata targets BEFORE fetch
    for unsafe_url in (
        "http://127.0.0.1:8080/feed.xml",
        "http://localhost/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(UnsafeTargetError):
            reg.fetch("rss", url=unsafe_url, fetcher=lambda *a, **k: b"<rss/>", resolve_ssrf=False)

    # Default safe fetch path (mocked app._crawler_core.fetch)
    with (
        patch("web_crawler.channels.registry.validate_url_host"),
        patch(
            "web_crawler.app._crawler_core.fetch",
            return_value=(b'{"title":"live"}', "application/json"),
        ),
        patch("web_crawler.app._crawler_core.close_thread_fetchers") as close_mock,
    ):
        live_res = reg.fetch("custom")
        assert live_res.records[0].title == "live"
        close_mock.assert_called_once()

    # Fetch error maps to FetchError
    with (
        patch("web_crawler.channels.registry.validate_url_host"),
        patch("web_crawler.app._crawler_core.fetch", side_effect=OSError("boom")),
        patch("web_crawler.app._crawler_core.close_thread_fetchers"),
        pytest.raises(FetchError),
    ):
        reg.fetch("custom")

    assert reg.unregister("custom") is not None
    assert not reg.has("custom")


# ---------------------------------------------------------------------------
# CLI Integration & Zero-Conflict Verification
# ---------------------------------------------------------------------------


def test_cli_detection_and_channels_subcommands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ensure legacy flag invocations are NEVER hijacked
    assert is_channels_invocation(["channels", "list"])
    assert is_channels_invocation(["--json", "channels", "list"])
    assert is_channels_invocation(["doctor", "--json"])
    assert not is_channels_invocation(["--url", "https://example.com"])
    assert not is_channels_invocation(["--out", "doctor", "--url", "https://example.com"])
    assert not is_channels_invocation(["--verify-offline", "./out"])

    # web-crawler channels list --json
    assert run_channels_cli(["channels", "list", "--json"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    data = json.loads(out)
    assert data["count"] == 6
    assert {ch["name"] for ch in data["channels"]} == {
        "xueqiu",
        "announcement",
        "v2ex",
        "bilibili",
        "github",
        "rss",
    }

    # web-crawler channels parse xueqiu --input file --json
    sample = tmp_path / "xueqiu.json"
    sample.write_text(
        json.dumps(
            {
                "list": [
                    {
                        "title": "CLI测试帖",
                        "text": "看好$贵州茅台(SH600519)$",
                        "created_at": 1733443200000,
                        "like_count": 5,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert run_channels_cli(["channels", "parse", "xueqiu", "--input", str(sample), "--json"]) == 0
    parsed_out = json.loads(capsys.readouterr().out)
    assert parsed_out["count"] == 1
    assert parsed_out["records"][0]["channel"] == "xueqiu"
    assert parsed_out["records"][0]["symbol"] == "SH600519"

    # Stdin parse (-)
    monkeypatch.setattr(sys, "stdin", io.StringIO('[{"id": 1, "title": "V2", "content": "Hi"}]'))
    assert run_channels_cli(["channels", "parse", "v2ex", "--input", "-", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["records"][0]["title"] == "V2"

    # Bad args with --json still emit single JSON error doc
    assert run_channels_cli(["channels", "parse", "--json"]) == 2
    err_out = capsys.readouterr().out
    assert err_out.count("\n") == 1
    assert json.loads(err_out)["status"] == "error"

    # Entry through app.crawler.main()
    monkeypatch.setattr(sys, "argv", ["web-crawler", "--json", "channels", "list"])
    with pytest.raises(SystemExit) as excinfo:
        app_crawler.main()
    assert excinfo.value.code == 0
    assert json.loads(capsys.readouterr().out)["count"] == 6


# ---------------------------------------------------------------------------
# MCP Integration & Top-Level Lazy Exports
# ---------------------------------------------------------------------------


def test_mcp_channel_tools_and_top_level_exports(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verify top-level lazy exports
    assert web_crawler.ChannelRegistry is ChannelRegistry
    assert web_crawler.ChannelRecord is ChannelRecord
    assert web_crawler.get_default_registry is get_default_registry

    srv: ReverseMCPServer = object.__new__(ReverseMCPServer)
    srv.provider_name = "deepseek"
    srv.model = "deepseek-flash"
    srv.provider = MagicMock()
    srv.analyzer = MagicMock()
    srv.captcha_manager = MagicMock()
    srv.agent = None
    srv._fetcher = None
    srv._closed = False

    monkeypatch.setattr(_ssrf_gate, "_resolve_host_ips", lambda host: ["93.184.216.34"])

    listed = json.loads(srv.handle_tool("list_channels", {}))
    assert listed["count"] == 6

    doc = json.loads(srv.handle_tool("channel_doctor", {"channels": ["rss"]}))
    assert doc["status"] in {"healthy", "degraded", "unconfigured", "error"}
    assert len(doc["channels"]) == 1

    parsed = json.loads(
        srv.handle_tool(
            "parse_channel",
            {
                "channel": "announcement",
                "payload": json.dumps(
                    {
                        "data": {
                            "list": [
                                {
                                    "art_code": "A1",
                                    "title": "分红公告",
                                    "codes": [{"stock_code": "600519", "short_name": "贵州茅台"}],
                                }
                            ]
                        }
                    }
                ),
            },
        )
    )
    assert parsed["records"][0]["channel"] == "announcement"
    assert parsed["records"][0]["symbol"] == "SH600519"

    # fetch_channel enforces SSRF gate on private RSS target
    blocked = json.loads(
        srv.handle_tool(
            "fetch_channel",
            {"channel": "rss", "url": "http://127.0.0.1/feed.xml"},
        )
    )
    assert blocked["error"] == "unsafe target"

    # Additional MCP tool error & success branches
    assert "error" in json.loads(srv.handle_tool("channel_doctor", {"channels": ["nope"]}))
    assert "error" in json.loads(
        srv.handle_tool("parse_channel", {"channel": "xueqiu", "payload": "{bad"})
    )
    assert "error" in json.loads(srv._tool_parse_channel({"channel": "xueqiu"}))
    assert "error" in json.loads(srv.handle_tool("fetch_channel", {"channel": "nope"}))

    fake_result = ChannelResult(
        channel="rss",
        action="feed",
        records=[ChannelRecord(channel="rss", title="Live RSS", url="https://example.com/1")],
        source_url="https://example.com/feed.xml",
        fetched=True,
    )
    with patch.object(get_default_registry(), "fetch", return_value=fake_result):
        ok_fetch = json.loads(
            srv.handle_tool(
                "fetch_channel", {"channel": "rss", "url": "https://example.com/feed.xml"}
            )
        )
        assert ok_fetch["records"][0]["title"] == "Live RSS"

    with patch.object(get_default_registry(), "fetch", side_effect=FetchError("upstream 502")):
        err_fetch = json.loads(
            srv.handle_tool(
                "fetch_channel", {"channel": "rss", "url": "https://example.com/feed.xml"}
            )
        )
        assert err_fetch["error"] == "fetch failed"

    with patch.object(get_default_registry(), "fetch", side_effect=ParseError("bad xml")):
        parse_err = json.loads(
            srv.handle_tool(
                "fetch_channel", {"channel": "rss", "url": "https://example.com/feed.xml"}
            )
        )
        assert "bad xml" in parse_err["error"]


def test_registry_unpack_cli_modes_and_adapter_edge_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from web_crawler.channels.registry import _unpack_fetch_result, _validate_channel_url

    # _validate_channel_url & _unpack_fetch_result variants
    with pytest.raises(ConfigError):
        _validate_channel_url("ftp://example.com/file")

    assert _unpack_fetch_result((b"hi", 201)) == (b"hi", 201)
    assert _unpack_fetch_result((b"hi", "text/plain", 202)) == (b"hi", 202)
    httpx_like = MagicMock(spec=["content", "status_code"])
    httpx_like.content = b"abc"
    httpx_like.status_code = 206
    assert _unpack_fetch_result(httpx_like) == (b"abc", 206)
    assert _unpack_fetch_result({"k": "v"}) == ({"k": "v"}, 200)

    # Empty adapter name rejected & empty URL match returns None
    reg = ChannelRegistry()
    assert reg.match_url("not-a-url") is None

    class BadAdapter(ChannelAdapter):
        name = ""
        actions = ()

        def build_url(self, action: str, **params: Any) -> str:
            return "https://example.com"

        def parse_payload(
            self, payload: Any, *, action: str | None = None, source_url: str = "", **params: Any
        ) -> ChannelResult:
            return ChannelResult(channel="", action="")

    with pytest.raises(ConfigError):
        reg.register(BadAdapter())
    with pytest.raises(ConfigError):
        BadAdapter().default_action()

    # Custom headers + UnsafeTargetError passthrough in _default_safe_fetch
    reg = create_default_registry()
    seen_headers: dict[str, str] = {}

    def _cap_fetch(url: str, headers: dict[str, str], timeout: int) -> bytes:
        seen_headers.update(headers)
        return b"[]"

    reg.fetch(
        "v2ex", action="hot", headers={"X-Custom": "1"}, fetcher=_cap_fetch, resolve_ssrf=False
    )
    assert seen_headers["X-Custom"] == "1"

    with (
        patch("web_crawler.channels.registry.validate_url_host"),
        patch(
            "web_crawler.app._crawler_core.fetch", side_effect=UnsafeTargetError("redirect ssrf")
        ),
        patch("web_crawler.app._crawler_core.close_thread_fetchers"),
        pytest.raises(UnsafeTargetError),
    ):
        reg.fetch("v2ex", action="hot")

    # CLI human, quiet, parse missing file, parse with symbol/bvid, and fetch subcommands
    assert run_channels_cli(["channels", "list"], registry=reg) == 0
    assert "Registered channels" in capsys.readouterr().out
    assert run_channels_cli(["channels", "list", "-q"], registry=reg) == 0
    assert "xueqiu" in capsys.readouterr().out

    sample = tmp_path / "bili.json"
    sample.write_text(
        json.dumps({"code": 0, "data": [{"page": 1, "cid": 1, "part": "P1", "duration": 30}]}),
        encoding="utf-8",
    )
    assert (
        run_channels_cli(
            [
                "channels",
                "parse",
                "bilibili",
                "--action",
                "pages",
                "--bvid",
                "BV1xx411c7mD",
                "--input",
                str(sample),
            ],
            registry=reg,
        )
        == 0
    )
    assert "P1" in capsys.readouterr().out
    assert (
        run_channels_cli(
            [
                "channels",
                "parse",
                "bilibili",
                "--action",
                "pages",
                "--bvid",
                "BV1xx411c7mD",
                "--input",
                str(sample),
                "-q",
            ],
            registry=reg,
        )
        == 0
    )
    assert capsys.readouterr().out == ""

    # Missing file returns exit code 2
    assert (
        run_channels_cli(
            [
                "channels",
                "parse",
                "xueqiu",
                "--input",
                str(tmp_path / "missing.json"),
                "--symbol",
                "600519",
            ],
            registry=reg,
        )
        == 2
    )
    capsys.readouterr()

    # CLI fetch subcommand (mocked registry.fetch)
    mock_res = ChannelResult(
        channel="github",
        action="repo",
        records=[
            ChannelRecord(
                channel="github",
                title="a/b",
                url="https://github.com/a/b",
                published_at="2026-12-06T00:00:00Z",
            )
        ],
        fetched=True,
    )
    with patch.object(reg, "fetch", return_value=mock_res):
        assert run_channels_cli(["channels", "fetch", "github", "--repo", "a/b"], registry=reg) == 0
        assert "a/b" in capsys.readouterr().out

    with patch.object(reg, "fetch", side_effect=FetchError("net down")):
        assert run_channels_cli(["channels", "fetch", "github", "--repo", "a/b"], registry=reg) == 1
        capsys.readouterr()

    # Adapter edge cases (invalid payloads, cookies, non-dict items, etc.)
    with pytest.raises(ParseError):
        XueqiuAdapter().parse_payload("123")
    assert XueqiuAdapter().parse_payload({"statuses": ["not-a-dict"]}).records == []
    assert XueqiuAdapter().parse_payload({"data": []}).records == []
    assert AnnouncementAdapter().parse_payload({"data": []}).records == []
    assert AnnouncementAdapter().parse_payload({"list": []}).records == []
    with pytest.raises(ParseError):
        AnnouncementAdapter().parse_payload("123")
    assert (
        V2exAdapter()
        .parse_payload({"success": True, "result": [{"id": 1, "title": "T", "content": "C"}]})
        .records[0]
        .title
        == "T"
    )
    with pytest.raises(ParseError):
        V2exAdapter().parse_payload("123")
    assert (
        BilibiliAdapter().request_headers("video", env={"BILIBILI_COOKIE": "a=1"})["Cookie"]
        == "a=1"
    )
    with pytest.raises(ConfigError):
        BilibiliAdapter().build_url("video")
    with pytest.raises(ConfigError):
        BilibiliAdapter().build_url("subtitle", subtitle_url="ftp://bad")
    with pytest.raises(ConfigError):
        BilibiliAdapter().build_url("search")
    with pytest.raises(ParseError):
        BilibiliAdapter().parse_payload("[]")
    with pytest.raises(ParseError):
        BilibiliAdapter().parse_payload({"code": 0, "data": "bad"})
    with pytest.raises(ParseError):
        BilibiliAdapter().parse_payload({"code": 0, "data": {}}, action="pages")
    with pytest.raises(ConfigError):
        GitHubAdapter().build_url("search")
    with pytest.raises(ParseError):
        GitHubAdapter().parse_payload("123")
    with pytest.raises(ParseError):
        RssAdapter().parse_payload({"not": "xml"})
    with pytest.raises(ParseError):
        RssAdapter().parse_payload("")
    with pytest.raises(ParseError):
        RssAdapter().parse_payload("<rss><broken")
    # Atom without rel=alternate and plain author text
    atom_min = '<feed xmlns="http://www.w3.org/2005/Atom"><title>T</title><entry><title>E</title><link href="https://e.com/1" rel="self"/><author>PlainAuthor</author></entry></feed>'
    atom_parsed = RssAdapter().parse_payload(atom_min)
    assert atom_parsed.records[0].url == "https://e.com/1"
    assert atom_parsed.records[0].author == "PlainAuthor"
    assert RssAdapter().request_headers("feed")["Accept"].startswith("application/rss+xml")
