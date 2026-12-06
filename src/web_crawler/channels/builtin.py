"""Built-in structured site adapters for :mod:`web_crawler.channels`.

Six zero-new-dependency adapters covering Chinese financial intelligence,
developer communities, video metadata, and generic feeds:

- :class:`XueqiuAdapter` (``xueqiu``) — 雪球个股动态 / 热帖 / 搜索
- :class:`AnnouncementAdapter` (``announcement``) — A 股公告 / 信息披露
- :class:`V2exAdapter` (``v2ex``) — V2EX 主题 / 回复
- :class:`BilibiliAdapter` (``bilibili``) — B 站视频元数据 / 分 P / 字幕 / 搜索
- :class:`GitHubAdapter` (``github``) — GitHub Repo / Issue / Release / 搜索
- :class:`RssAdapter` (``rss``) — 通用 RSS 2.0 / Atom 1.0 订阅解析
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode, urlparse

from ..exceptions import ConfigError, ParseError
from .base import (
    ChannelAdapter,
    ChannelEngagement,
    ChannelRecord,
    ChannelResult,
    coerce_int,
    coerce_optional_float,
    decode_payload_text,
    extract_symbol_from_text,
    load_json_payload,
    normalize_cn_symbol,
    normalize_timestamp,
    strip_html_text,
)

_UNSAFE_XML_DECL_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")


def _positive_int(value: Any, default: int, *, minimum: int = 1, maximum: int = 100) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"expected integer, got {value!r}") from exc
    return max(minimum, min(maximum, num))


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _first_sentence(text: str, limit: int = 120) -> str:
    cleaned = strip_html_text(text)
    if not cleaned:
        return ""
    for sep in ("。", "！", "？", "\n", ". "):
        idx = cleaned.find(sep)
        if 0 < idx <= limit:
            return cleaned[: idx + len(sep)].strip()
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


# ---------------------------------------------------------------------------
# 1. Xueqiu (雪球)
# ---------------------------------------------------------------------------


class XueqiuAdapter(ChannelAdapter):
    """雪球个股动态 / 热帖 / 搜索适配器（直接对齐 stock-research-system schema）。"""

    name = "xueqiu"
    label = "雪球 (Xueqiu)"
    description = "雪球个股讨论动态、热门帖子与关键词搜索，输出标准化金融舆情记录。"
    domains = ("xueqiu.com", "stock.xueqiu.com")
    actions = ("statuses", "hot", "search")
    requires_auth = True
    auth_env_vars = ("XUEQIU_COOKIE", "XUEQIU_TOKEN")
    preferred_backends = ("curl_cffi", "httpx")
    probe_url = "https://xueqiu.com/"

    def auth_fix_hint(self) -> str:
        return (
            "Fix: 设置环境变量 XUEQIU_COOKIE='xq_a_token=<token>; u=<uid>' "
            "（或 XUEQIU_TOKEN=<xq_a_token>）以通过雪球风控校验。"
        )

    def build_url(self, action: str, **params: Any) -> str:
        resolved = self.validate_action(action)
        count = _positive_int(params.get("count"), 20, maximum=100)
        page = _positive_int(params.get("page"), 1, maximum=1000)
        if resolved == "statuses":
            symbol = normalize_cn_symbol(str(params.get("symbol") or ""))
            if not symbol:
                raise ConfigError("xueqiu statuses action requires 'symbol' (e.g. SH600519)")
            qs = urlencode(
                {
                    "symbol": symbol,
                    "count": count,
                    "page": page,
                    "comment": 0,
                }
            )
            return f"https://xueqiu.com/query/v1/symbol/search/status.json?{qs}"
        if resolved == "hot":
            qs = urlencode({"since_id": -1, "max_id": -1, "size": count})
            return f"https://xueqiu.com/statuses/hot/listV2.json?{qs}"
        # search
        query = str(params.get("query") or "").strip()
        if not query:
            raise ConfigError("xueqiu search action requires 'query'")
        qs = urlencode({"q": query, "count": count, "page": page, "sort": "relevance"})
        return f"https://xueqiu.com/query/v1/search/status.json?{qs}"

    def request_headers(
        self,
        action: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        resolved_env = os.environ if env is None else env
        headers = super().request_headers(action, env=resolved_env)
        headers["Referer"] = "https://xueqiu.com/"
        headers["Origin"] = "https://xueqiu.com"
        cookie = resolved_env.get("XUEQIU_COOKIE", "").strip()
        token = resolved_env.get("XUEQIU_TOKEN", "").strip()
        if cookie:
            headers["Cookie"] = cookie
        elif token:
            headers["Cookie"] = f"xq_a_token={token}"
        return headers

    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        resolved = self.validate_action(action)
        default_symbol = normalize_cn_symbol(str(params.get("symbol") or ""))
        data = load_json_payload(payload)
        raw_items = self._extract_items(data)
        records: list[ChannelRecord] = []
        for entry in raw_items:
            if not isinstance(entry, Mapping):
                continue
            item = (
                entry.get("original_status")
                if isinstance(entry.get("original_status"), Mapping)
                else entry
            )
            if not isinstance(item, Mapping):  # pragma: no cover - defensive
                continue
            raw_text = item.get("text") or item.get("description") or item.get("summary") or ""
            summary = strip_html_text(raw_text)
            raw_title = strip_html_text(item.get("title") or "")
            title = raw_title or _first_sentence(summary, limit=120) or "(无标题动态)"
            symbol = (
                normalize_cn_symbol(str(item.get("symbol") or item.get("stock_symbol") or ""))
                or extract_symbol_from_text(str(raw_text))
                or default_symbol
            )
            if not symbol:
                symbol_list = item.get("stockCorrelation") or item.get("symbols")
                if isinstance(symbol_list, list) and symbol_list:
                    symbol = normalize_cn_symbol(str(symbol_list[0]))
            user = _as_mapping(item.get("user"))
            author = str(
                user.get("screen_name") or user.get("name") or item.get("author") or ""
            ).strip()
            target = str(item.get("target") or item.get("url") or "").strip()
            if target.startswith("/"):
                url = f"https://xueqiu.com{target}"
            elif target.startswith(("http://", "https://")):
                url = target
            elif item.get("id") and user.get("id"):
                url = f"https://xueqiu.com/{user['id']}/{item['id']}"
            else:
                url = source_url
            published_at = normalize_timestamp(
                item.get("created_at") or item.get("publishedAt") or item.get("timeBefore")
            )
            engagement = ChannelEngagement(
                likes=coerce_int(
                    item.get("like_count")
                    if item.get("like_count") is not None
                    else item.get("fav_count", item.get("retweet_count"))
                ),
                replies=coerce_int(
                    item.get("reply_count")
                    if item.get("reply_count") is not None
                    else item.get("comment_count")
                ),
                views=coerce_int(item.get("view_count")),
            )
            raw_sentiment = coerce_optional_float(
                item.get("rawSentiment")
                if item.get("rawSentiment") is not None
                else item.get("raw_sentiment")
            )
            records.append(
                ChannelRecord(
                    channel=self.name,
                    symbol=symbol,
                    title=title,
                    summary=summary,
                    published_at=published_at,
                    url=url,
                    author=author,
                    engagement=engagement,
                    raw_sentiment=raw_sentiment,
                )
            )
        return ChannelResult(
            channel=self.name,
            action=resolved,
            records=records,
            source_url=source_url,
        )

    @staticmethod
    def _extract_items(data: Any) -> list[Any]:
        if isinstance(data, list):
            return data
        if not isinstance(data, Mapping):
            raise ParseError("xueqiu payload must be a JSON object or array")
        for key in ("list", "statuses", "items"):
            val = data.get(key)
            if isinstance(val, list):
                return val
        nested = data.get("data")
        if isinstance(nested, list):
            return nested
        if isinstance(nested, Mapping):
            for key in ("items", "list", "statuses"):
                val = nested.get(key)
                if isinstance(val, list):
                    return val
        return []


# ---------------------------------------------------------------------------
# 2. A-share Announcements (A 股公告/信息披露)
# ---------------------------------------------------------------------------


class AnnouncementAdapter(ChannelAdapter):
    """A 股公告 / 信息披露结构化适配器（兼容东财与巨潮资讯 JSON 形态）。"""

    name = "announcement"
    label = "A 股公告 / 信息披露"
    description = "提取沪深北交所上市公司公告、业绩预告、重大事项与披露链接。"
    domains = (
        "np-anotice-stock.eastmoney.com",
        "np-cnotice-stock.eastmoney.com",
        "data.eastmoney.com",
        "www.cninfo.com.cn",
        "static.cninfo.com.cn",
    )
    actions = ("list", "search", "detail")
    requires_auth = False
    auth_env_vars = ()
    preferred_backends = ("httpx", "curl_cffi")
    probe_url = "https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=1&page_index=1&ann_type=A"

    @staticmethod
    def _bare_stock_code(symbol: str) -> str:
        norm = normalize_cn_symbol(symbol)
        if len(norm) == 8 and norm[:2] in {"SH", "SZ", "BJ"} and norm[2:].isdigit():
            return norm[2:]
        return norm

    def build_url(self, action: str, **params: Any) -> str:
        resolved = self.validate_action(action)
        page = _positive_int(params.get("page"), 1, maximum=1000)
        page_size = _positive_int(params.get("page_size", params.get("count")), 20, maximum=100)
        if resolved == "detail":
            art_code = str(params.get("art_code") or "").strip()
            if not art_code:
                raise ConfigError("announcement detail action requires 'art_code'")
            qs = urlencode({"art_code": art_code, "client_source": "web", "page_index": page})
            return f"https://np-cnotice-stock.eastmoney.com/api/content/ann?{qs}"
        query_params: dict[str, Any] = {
            "sr": -1,
            "page_size": page_size,
            "page_index": page,
            "ann_type": str(params.get("ann_type") or "A"),
        }
        symbol = str(params.get("symbol") or "").strip()
        if symbol:
            query_params["stock_list"] = self._bare_stock_code(symbol)
        if resolved == "search":
            keyword = str(params.get("query") or "").strip()
            if not keyword:
                raise ConfigError("announcement search action requires 'query'")
            query_params["keyword"] = keyword
        return f"https://np-anotice-stock.eastmoney.com/api/security/ann?{urlencode(query_params)}"

    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        resolved = self.validate_action(action)
        default_symbol = normalize_cn_symbol(str(params.get("symbol") or ""))
        data = load_json_payload(payload)

        # Single detail response (Eastmoney content endpoint)
        if isinstance(data, Mapping):
            inner = data.get("data")
            if isinstance(inner, Mapping) and (
                "notice_content" in inner or "notice_title" in inner
            ):
                record = self._parse_single_announcement(inner, default_symbol, source_url)
                return ChannelResult(
                    channel=self.name,
                    action=resolved,
                    records=[record],
                    source_url=source_url,
                )

        raw_items = self._extract_items(data)
        records = [
            self._parse_single_announcement(item, default_symbol, source_url)
            for item in raw_items
            if isinstance(item, Mapping)
        ]
        return ChannelResult(
            channel=self.name,
            action=resolved,
            records=records,
            source_url=source_url,
        )

    @staticmethod
    def _extract_items(data: Any) -> list[Any]:
        if isinstance(data, list):
            return data
        if not isinstance(data, Mapping):
            raise ParseError("announcement payload must be a JSON object or array")
        if isinstance(data.get("announcements"), list):
            return list(data["announcements"])
        nested = data.get("data")
        if isinstance(nested, list):
            return nested
        if isinstance(nested, Mapping):
            for key in ("list", "announcements", "items"):
                val = nested.get(key)
                if isinstance(val, list):
                    return val
        for key in ("list", "items"):
            val = data.get(key)
            if isinstance(val, list):
                return val
        return []

    def _parse_single_announcement(
        self,
        item: Mapping[str, Any],
        default_symbol: str,
        source_url: str,
    ) -> ChannelRecord:
        # Stock code & issuer name (Eastmoney codes[] or CNINFO secCode/secName)
        codes = item.get("codes")
        first_code = (
            codes[0] if isinstance(codes, list) and codes and isinstance(codes[0], Mapping) else {}
        )
        raw_code = str(
            first_code.get("stock_code")
            or item.get("secCode")
            or item.get("stock_code")
            or item.get("symbol")
            or ""
        ).strip()
        symbol = normalize_cn_symbol(raw_code) or default_symbol
        bare_code = self._bare_stock_code(symbol)

        author = str(
            first_code.get("short_name")
            or item.get("secName")
            or item.get("short_name")
            or item.get("author")
            or ""
        ).strip()

        title = strip_html_text(
            item.get("title")
            or item.get("notice_title")
            or item.get("announcementTitle")
            or "(未命名公告)"
        )

        # Columns / category metadata
        columns = item.get("columns")
        categories: list[str] = []
        if isinstance(columns, list):
            for col in columns:
                if isinstance(col, Mapping) and col.get("column_name"):
                    categories.append(str(col["column_name"]).strip())
        elif item.get("category"):
            categories.append(str(item["category"]).strip())

        content = strip_html_text(
            item.get("notice_content") or item.get("summary") or item.get("content") or ""
        )
        if not content:
            parts = [p for p in (author, " / ".join(categories), title) if p]
            content = " | ".join(parts)

        published_at = normalize_timestamp(
            item.get("notice_date")
            or item.get("display_time")
            or item.get("announcementTime")
            or item.get("publishedAt")
        )

        art_code = str(item.get("art_code") or item.get("announcementId") or "").strip()
        adjunct_url = str(item.get("adjunctUrl") or "").strip()
        url = str(item.get("url") or "").strip()
        if not url:
            if adjunct_url:
                url = (
                    adjunct_url
                    if adjunct_url.startswith(("http://", "https://"))
                    else f"https://static.cninfo.com.cn/{adjunct_url.lstrip('/')}"
                )
            elif art_code and bare_code:
                url = f"https://data.eastmoney.com/notices/detail/{bare_code}/{art_code}.html"
            else:
                url = source_url

        meta: dict[str, Any] = {}
        if art_code:
            meta["art_code"] = art_code
        if categories:
            meta["categories"] = categories
        if adjunct_url:
            meta["pdf_url"] = (
                adjunct_url
                if adjunct_url.startswith(("http://", "https://"))
                else f"https://static.cninfo.com.cn/{adjunct_url.lstrip('/')}"
            )
        if first_code.get("market_code") is not None:
            meta["market_code"] = first_code["market_code"]

        return ChannelRecord(
            channel=self.name,
            symbol=symbol,
            title=title,
            summary=content,
            published_at=published_at,
            url=url,
            author=author,
            engagement=ChannelEngagement(
                likes=coerce_int(item.get("likes")),
                replies=coerce_int(item.get("replies")),
                views=coerce_int(item.get("views")),
            ),
            raw_sentiment=coerce_optional_float(item.get("rawSentiment")),
            metadata=meta,
        )


# ---------------------------------------------------------------------------
# 3. V2EX
# ---------------------------------------------------------------------------


class V2exAdapter(ChannelAdapter):
    """V2EX 社区热门主题、最新主题、节点与回复提取适配器。"""

    name = "v2ex"
    label = "V2EX 社区"
    description = "提取 V2EX 热门/最新主题、节点主题列表及主题回复内容。"
    domains = ("www.v2ex.com", "v2ex.com")
    actions = ("hot", "latest", "topic", "node")
    requires_auth = False
    auth_env_vars = ("V2EX_TOKEN",)
    preferred_backends = ("httpx",)
    probe_url = "https://www.v2ex.com/api/topics/hot.json"

    def build_url(self, action: str, **params: Any) -> str:
        resolved = self.validate_action(action)
        if resolved == "hot":
            return "https://www.v2ex.com/api/topics/hot.json"
        if resolved == "latest":
            return "https://www.v2ex.com/api/topics/latest.json"
        if resolved == "topic":
            topic_id = params.get("topic_id") or params.get("id")
            if topic_id is None or str(topic_id).strip() == "":
                raise ConfigError("v2ex topic action requires 'topic_id'")
            tid = _positive_int(topic_id, 1, maximum=10**9)
            if params.get("replies"):
                return f"https://www.v2ex.com/api/replies/show.json?topic_id={tid}"
            return f"https://www.v2ex.com/api/topics/show.json?id={tid}"
        # node
        node = str(params.get("node") or "").strip()
        if not node:
            raise ConfigError("v2ex node action requires 'node'")
        return f"https://www.v2ex.com/api/topics/show.json?{urlencode({'node_name': node})}"

    def request_headers(
        self,
        action: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        resolved_env = os.environ if env is None else env
        headers = super().request_headers(action, env=resolved_env)
        token = resolved_env.get("V2EX_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        _ = params
        resolved = self.validate_action(action)
        data = load_json_payload(payload)

        # Support combined {"topic": {...}, "replies": [...]}
        if isinstance(data, Mapping) and isinstance(data.get("topic"), Mapping):
            topic_record = self._parse_topic(
                data["topic"],
                replies=data.get("replies") if isinstance(data.get("replies"), list) else None,
                source_url=source_url,
            )
            return ChannelResult(
                channel=self.name,
                action=resolved,
                records=[topic_record],
                source_url=source_url,
            )

        # Support v2 API envelope {"success": true, "result": ...}
        if isinstance(data, Mapping) and "result" in data:
            if data.get("success") is False:
                raise ParseError(f"V2EX API error: {data.get('message', 'unknown error')}")
            data = data["result"]

        items = data if isinstance(data, list) else [data] if isinstance(data, Mapping) else None
        if items is None:
            raise ParseError("v2ex payload must be a JSON array or object")

        records: list[ChannelRecord] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            if "title" in item:
                records.append(self._parse_topic(item, replies=None, source_url=source_url))
            elif "content" in item or "content_rendered" in item:
                records.append(self._parse_reply(item, source_url=source_url))
        return ChannelResult(
            channel=self.name,
            action=resolved,
            records=records,
            source_url=source_url,
        )

    def _parse_topic(
        self,
        item: Mapping[str, Any],
        *,
        replies: list[Any] | None,
        source_url: str,
    ) -> ChannelRecord:
        member = _as_mapping(item.get("member"))
        node = _as_mapping(item.get("node"))
        topic_id = item.get("id")
        url = str(item.get("url") or "").strip()
        if not url and topic_id is not None:
            url = f"https://www.v2ex.com/t/{topic_id}"
        content = strip_html_text(item.get("content") or item.get("content_rendered") or "")
        meta: dict[str, Any] = {}
        if topic_id is not None:
            meta["topic_id"] = topic_id
        if node.get("name"):
            meta["node"] = str(node["name"])
            if node.get("title"):
                meta["node_title"] = str(node["title"])
        if replies is not None:
            parsed_replies = [
                {
                    "id": r.get("id"),
                    "author": (
                        r.get("member", {}).get("username", "")
                        if isinstance(r.get("member"), Mapping)
                        else ""
                    ),
                    "content": strip_html_text(r.get("content") or r.get("content_rendered") or ""),
                    "publishedAt": normalize_timestamp(r.get("created")),
                }
                for r in replies
                if isinstance(r, Mapping)
            ]
            meta["replies"] = parsed_replies
        return ChannelRecord(
            channel=self.name,
            title=strip_html_text(item.get("title") or "(无标题)"),
            summary=content,
            published_at=normalize_timestamp(item.get("created")),
            url=url or source_url,
            author=str(member.get("username") or "").strip(),
            engagement=ChannelEngagement(
                likes=coerce_int(item.get("thanks", 0)),
                replies=coerce_int(
                    item.get("replies")
                    if item.get("replies") is not None
                    else (len(replies) if replies is not None else 0)
                ),
                views=coerce_int(item.get("views", 0)),
            ),
            metadata=meta,
        )

    def _parse_reply(self, item: Mapping[str, Any], *, source_url: str) -> ChannelRecord:
        member = _as_mapping(item.get("member"))
        content = strip_html_text(item.get("content") or item.get("content_rendered") or "")
        topic_id = item.get("topic_id")
        url = f"https://www.v2ex.com/t/{topic_id}" if topic_id else source_url
        meta: dict[str, Any] = {"kind": "reply"}
        if item.get("id") is not None:
            meta["reply_id"] = item["id"]
        if topic_id is not None:
            meta["topic_id"] = topic_id
        return ChannelRecord(
            channel=self.name,
            title=_first_sentence(content, limit=100) or "(回复)",
            summary=content,
            published_at=normalize_timestamp(item.get("created")),
            url=url,
            author=str(member.get("username") or "").strip(),
            engagement=ChannelEngagement(likes=coerce_int(item.get("thanks", 0))),
            metadata=meta,
        )


# ---------------------------------------------------------------------------
# 4. Bilibili (哔哩哔哩)
# ---------------------------------------------------------------------------


class BilibiliAdapter(ChannelAdapter):
    """哔哩哔哩视频元数据、分 P 列表、字幕正文与视频搜索适配器。"""

    name = "bilibili"
    label = "哔哩哔哩 (Bilibili)"
    description = "提取 B 站视频详情、多 P 分集元数据、CC 字幕轨道与搜索结果。"
    domains = ("api.bilibili.com", "www.bilibili.com", "b23.tv")
    actions = ("video", "pages", "subtitle", "search")
    requires_auth = False
    auth_env_vars = ("BILIBILI_COOKIE", "BILIBILI_SESSDATA")
    preferred_backends = ("curl_cffi", "httpx")
    probe_url = "https://api.bilibili.com/x/web-interface/nav"

    def build_url(self, action: str, **params: Any) -> str:
        resolved = self.validate_action(action)
        if resolved == "video":
            bvid = str(params.get("bvid") or "").strip()
            aid = params.get("aid")
            if bvid:
                if not _BVID_RE.match(bvid):
                    raise ConfigError(f"invalid bilibili bvid: {bvid!r}")
                return f"https://api.bilibili.com/x/web-interface/view?{urlencode({'bvid': bvid})}"
            if aid is not None and str(aid).strip():
                aid_int = _positive_int(aid, 1, maximum=10**12)
                return f"https://api.bilibili.com/x/web-interface/view?aid={aid_int}"
            raise ConfigError("bilibili video action requires 'bvid' or 'aid'")
        if resolved == "pages":
            bvid = str(params.get("bvid") or "").strip()
            if not bvid or not _BVID_RE.match(bvid):
                raise ConfigError("bilibili pages action requires a valid 'bvid'")
            return f"https://api.bilibili.com/x/player/pagelist?{urlencode({'bvid': bvid})}"
        if resolved == "subtitle":
            direct = str(params.get("subtitle_url") or "").strip()
            if direct:
                if direct.startswith("//"):
                    direct = f"https:{direct}"
                parsed = urlparse(direct)
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    raise ConfigError(f"invalid bilibili subtitle_url: {direct!r}")
                return direct
            bvid = str(params.get("bvid") or "").strip()
            cid = params.get("cid")
            if not bvid or not _BVID_RE.match(bvid) or cid is None:
                raise ConfigError("bilibili subtitle action requires 'bvid' and 'cid'")
            cid_int = _positive_int(cid, 1, maximum=10**12)
            return (
                "https://api.bilibili.com/x/player/wbi/v2?"
                f"{urlencode({'bvid': bvid, 'cid': cid_int})}"
            )
        # search
        query = str(params.get("query") or "").strip()
        if not query:
            raise ConfigError("bilibili search action requires 'query'")
        page = _positive_int(params.get("page"), 1, maximum=100)
        qs = urlencode({"search_type": "video", "keyword": query, "page": page})
        return f"https://api.bilibili.com/x/web-interface/search/type?{qs}"

    def request_headers(
        self,
        action: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        resolved_env = os.environ if env is None else env
        headers = super().request_headers(action, env=resolved_env)
        headers["Referer"] = "https://www.bilibili.com/"
        cookie = resolved_env.get("BILIBILI_COOKIE", "").strip()
        sessdata = resolved_env.get("BILIBILI_SESSDATA", "").strip()
        if cookie:
            headers["Cookie"] = cookie
        elif sessdata:
            headers["Cookie"] = f"SESSDATA={sessdata}"
        return headers

    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        resolved = self.validate_action(action)
        raw = load_json_payload(payload)
        if not isinstance(raw, Mapping):
            raise ParseError("bilibili payload must be a JSON object")

        # Direct subtitle JSON body: {"body": [{"from": ..., "to": ..., "content": ...}]}
        if isinstance(raw.get("body"), list) and "code" not in raw:
            return self._parse_subtitle_body(raw, resolved, source_url, params)

        code = raw.get("code", 0)
        if isinstance(code, int) and code != 0:
            msg = raw.get("message") or raw.get("msg") or "API error"
            raise ParseError(f"bilibili API error {code}: {msg}")

        data = raw.get("data")
        if resolved == "pages" or isinstance(data, list):
            if not isinstance(data, list):
                raise ParseError("bilibili pages payload expects list in 'data'")
            return self._parse_pagelist(data, resolved, source_url, params)

        if not isinstance(data, Mapping):
            raise ParseError("bilibili payload missing 'data' object")

        # Player v2 subtitle track listing
        if resolved == "subtitle" and isinstance(data.get("subtitle"), Mapping):
            return self._parse_subtitle_tracks(data, resolved, source_url, params)

        # Search results
        if resolved == "search" or isinstance(data.get("result"), list):
            return self._parse_search(data, resolved, source_url)

        # Video metadata
        return self._parse_video(data, resolved, source_url)

    def _parse_video(
        self,
        data: Mapping[str, Any],
        action: str,
        source_url: str,
    ) -> ChannelResult:
        bvid = str(data.get("bvid") or "").strip()
        owner = _as_mapping(data.get("owner"))
        stat = _as_mapping(data.get("stat"))
        pages = [
            {
                "page": coerce_int(p.get("page"), idx + 1),
                "cid": p.get("cid"),
                "part": strip_html_text(p.get("part") or ""),
                "duration": coerce_int(p.get("duration")),
            }
            for idx, p in enumerate(data.get("pages") or [])
            if isinstance(p, Mapping)
        ]
        subtitle_list: list[dict[str, Any]] = []
        sub_obj = data.get("subtitle")
        if isinstance(sub_obj, Mapping) and isinstance(sub_obj.get("list"), list):
            for sub in sub_obj["list"]:
                if isinstance(sub, Mapping):
                    subtitle_list.append(
                        {
                            "lan": str(sub.get("lan") or ""),
                            "lan_doc": str(sub.get("lan_doc") or ""),
                            "subtitle_url": str(sub.get("subtitle_url") or ""),
                        }
                    )
        meta: dict[str, Any] = {
            "kind": "video",
            "bvid": bvid,
            "aid": data.get("aid"),
            "cid": data.get("cid"),
            "duration": coerce_int(data.get("duration")),
            "tname": str(data.get("tname") or ""),
            "pages": pages,
            "subtitles": subtitle_list,
        }
        url = f"https://www.bilibili.com/video/{bvid}" if bvid else source_url
        record = ChannelRecord(
            channel=self.name,
            title=strip_html_text(data.get("title") or "(无标题视频)"),
            summary=strip_html_text(data.get("desc") or ""),
            published_at=normalize_timestamp(data.get("pubdate") or data.get("ctime")),
            url=url,
            author=str(owner.get("name") or "").strip(),
            engagement=ChannelEngagement(
                likes=coerce_int(stat.get("like")),
                replies=coerce_int(stat.get("reply")),
                views=coerce_int(stat.get("view")),
            ),
            metadata=meta,
        )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=[record],
            source_url=source_url,
        )

    def _parse_pagelist(
        self,
        items: list[Any],
        action: str,
        source_url: str,
        params: Mapping[str, Any],
    ) -> ChannelResult:
        bvid = str(params.get("bvid") or "").strip()
        records: list[ChannelRecord] = []
        for idx, p in enumerate(items):
            if not isinstance(p, Mapping):
                continue
            page_no = coerce_int(p.get("page"), idx + 1)
            part = strip_html_text(p.get("part") or f"P{page_no}")
            url = f"https://www.bilibili.com/video/{bvid}?p={page_no}" if bvid else source_url
            records.append(
                ChannelRecord(
                    channel=self.name,
                    title=part,
                    summary=f"P{page_no} ({coerce_int(p.get('duration'))}s)",
                    url=url,
                    metadata={
                        "kind": "page",
                        "bvid": bvid,
                        "page": page_no,
                        "cid": p.get("cid"),
                        "duration": coerce_int(p.get("duration")),
                    },
                )
            )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=records,
            source_url=source_url,
        )

    def _parse_subtitle_body(
        self,
        raw: Mapping[str, Any],
        action: str,
        source_url: str,
        params: Mapping[str, Any],
    ) -> ChannelResult:
        segments: list[dict[str, Any]] = [
            {
                "from": coerce_optional_float(seg.get("from")) or 0.0,
                "to": coerce_optional_float(seg.get("to")) or 0.0,
                "content": strip_html_text(seg.get("content") or ""),
            }
            for seg in raw.get("body", [])
            if isinstance(seg, Mapping) and strip_html_text(seg.get("content") or "")
        ]
        full_text = "\n".join(str(seg["content"]) for seg in segments)
        bvid = str(params.get("bvid") or "").strip()
        record = ChannelRecord(
            channel=self.name,
            title=f"Subtitle ({bvid})" if bvid else "Bilibili Subtitle",
            summary=full_text,
            url=source_url or (f"https://www.bilibili.com/video/{bvid}" if bvid else ""),
            metadata={
                "kind": "subtitle",
                "bvid": bvid,
                "segment_count": len(segments),
                "segments": segments,
            },
        )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=[record],
            source_url=source_url,
        )

    def _parse_subtitle_tracks(
        self,
        data: Mapping[str, Any],
        action: str,
        source_url: str,
        params: Mapping[str, Any],
    ) -> ChannelResult:
        sub_block = data.get("subtitle")
        tracks = sub_block.get("subtitles", []) if isinstance(sub_block, Mapping) else []
        bvid = str(data.get("bvid") or params.get("bvid") or "").strip()
        records: list[ChannelRecord] = []
        for track in tracks:
            if not isinstance(track, Mapping):
                continue
            sub_url = str(track.get("subtitle_url") or "").strip()
            if sub_url.startswith("//"):
                sub_url = f"https:{sub_url}"
            lan = str(track.get("lan") or "")
            lan_doc = str(track.get("lan_doc") or lan or "subtitle")
            records.append(
                ChannelRecord(
                    channel=self.name,
                    title=lan_doc,
                    summary=f"{lan} subtitle track",
                    url=sub_url or source_url,
                    metadata={
                        "kind": "subtitle_track",
                        "bvid": bvid,
                        "cid": data.get("cid"),
                        "lan": lan,
                        "lan_doc": lan_doc,
                    },
                )
            )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=records,
            source_url=source_url,
        )

    def _parse_search(
        self,
        data: Mapping[str, Any],
        action: str,
        source_url: str,
    ) -> ChannelResult:
        items = data.get("result") or []
        records: list[ChannelRecord] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            bvid = str(item.get("bvid") or "").strip()
            url = str(item.get("arcurl") or "").strip()
            if not url and bvid:
                url = f"https://www.bilibili.com/video/{bvid}"
            records.append(
                ChannelRecord(
                    channel=self.name,
                    title=strip_html_text(item.get("title") or "(无标题)"),
                    summary=strip_html_text(item.get("description") or ""),
                    published_at=normalize_timestamp(item.get("pubdate")),
                    url=url or source_url,
                    author=str(item.get("author") or "").strip(),
                    engagement=ChannelEngagement(
                        likes=coerce_int(item.get("like")),
                        replies=coerce_int(item.get("review")),
                        views=coerce_int(item.get("play")),
                    ),
                    metadata={
                        "kind": "video",
                        "bvid": bvid,
                        "duration": str(item.get("duration") or ""),
                    },
                )
            )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=records,
            source_url=source_url,
        )


# ---------------------------------------------------------------------------
# 5. GitHub
# ---------------------------------------------------------------------------


class GitHubAdapter(ChannelAdapter):
    """GitHub 仓库元数据、Issues、Releases 与仓库搜索适配器。"""

    name = "github"
    label = "GitHub"
    description = "提取 GitHub 仓库信息、Issues 列表、Releases 版本与搜索结果。"
    domains = ("api.github.com", "github.com")
    actions = ("repo", "issues", "releases", "search")
    requires_auth = False
    auth_env_vars = ("GITHUB_TOKEN", "GH_TOKEN")
    preferred_backends = ("httpx",)
    probe_url = "https://api.github.com/rate_limit"

    @staticmethod
    def _resolve_repo(params: Mapping[str, Any]) -> str:
        repo = str(params.get("repo") or "").strip().strip("/")
        if not repo:
            owner = str(params.get("owner") or "").strip()
            name = str(params.get("name") or "").strip()
            if owner and name:
                repo = f"{owner}/{name}"
        if not repo or not _REPO_SLUG_RE.match(repo):
            raise ConfigError("github action requires 'repo' in 'owner/name' format")
        return repo

    def build_url(self, action: str, **params: Any) -> str:
        resolved = self.validate_action(action)
        count = _positive_int(params.get("count", params.get("per_page")), 20, maximum=100)
        if resolved == "repo":
            repo = self._resolve_repo(params)
            return f"https://api.github.com/repos/{repo}"
        if resolved == "issues":
            repo = self._resolve_repo(params)
            state = str(params.get("state") or "open").strip().lower()
            if state not in {"open", "closed", "all"}:
                raise ConfigError(f"invalid github issue state: {state!r}")
            qs = urlencode({"state": state, "per_page": count})
            return f"https://api.github.com/repos/{repo}/issues?{qs}"
        if resolved == "releases":
            repo = self._resolve_repo(params)
            qs = urlencode({"per_page": count})
            return f"https://api.github.com/repos/{repo}/releases?{qs}"
        # search
        query = str(params.get("query") or "").strip()
        if not query:
            raise ConfigError("github search action requires 'query'")
        qs = urlencode({"q": query, "per_page": count})
        return f"https://api.github.com/search/repositories?{qs}"

    def request_headers(
        self,
        action: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        resolved_env = os.environ if env is None else env
        headers = super().request_headers(action, env=resolved_env)
        headers["Accept"] = "application/vnd.github+json"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
        token = (
            resolved_env.get("GITHUB_TOKEN", "").strip() or resolved_env.get("GH_TOKEN", "").strip()
        )
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        _ = params
        resolved = self.validate_action(action)
        data = load_json_payload(payload)

        if isinstance(data, Mapping) and "items" in data and isinstance(data["items"], list):
            items = data["items"]
        elif isinstance(data, list):
            items = data
        elif isinstance(data, Mapping):
            if "message" in data and not any(
                k in data for k in ("full_name", "tag_name", "number", "title")
            ):
                raise ParseError(f"GitHub API error: {data['message']}")
            items = [data]
        else:
            raise ParseError("github payload must be a JSON object or array")

        records: list[ChannelRecord] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            if resolved == "releases" or "tag_name" in item:
                records.append(self._parse_release(item, source_url))
            elif resolved == "issues" or ("number" in item and "title" in item):
                records.append(self._parse_issue(item, source_url))
            else:
                records.append(self._parse_repo(item, source_url))

        return ChannelResult(
            channel=self.name,
            action=resolved,
            records=records,
            source_url=source_url,
        )

    def _parse_repo(self, item: Mapping[str, Any], source_url: str) -> ChannelRecord:
        owner = _as_mapping(item.get("owner"))
        full_name = str(item.get("full_name") or item.get("name") or "(unknown repo)")
        stars = coerce_int(item.get("stargazers_count"))
        forks = coerce_int(item.get("forks_count"))
        open_issues = coerce_int(item.get("open_issues_count"))
        watchers = coerce_int(
            item.get("subscribers_count")
            if item.get("subscribers_count") is not None
            else item.get("watchers_count")
        )
        return ChannelRecord(
            channel=self.name,
            title=full_name,
            summary=strip_html_text(item.get("description") or ""),
            published_at=normalize_timestamp(item.get("pushed_at") or item.get("updated_at")),
            url=str(item.get("html_url") or source_url),
            author=str(owner.get("login") or "").strip(),
            engagement=ChannelEngagement(likes=stars, replies=open_issues, views=watchers),
            metadata={
                "kind": "repo",
                "repo": full_name,
                "stars": stars,
                "forks": forks,
                "open_issues": open_issues,
                "language": item.get("language") or "",
                "default_branch": item.get("default_branch") or "",
                "topics": list(item.get("topics") or []),
            },
        )

    def _parse_issue(self, item: Mapping[str, Any], source_url: str) -> ChannelRecord:
        user = _as_mapping(item.get("user"))
        reactions = _as_mapping(item.get("reactions"))
        labels = [
            str(lbl.get("name"))
            for lbl in (item.get("labels") or [])
            if isinstance(lbl, Mapping) and lbl.get("name")
        ]
        return ChannelRecord(
            channel=self.name,
            title=strip_html_text(item.get("title") or "(untitled issue)"),
            summary=strip_html_text(item.get("body") or ""),
            published_at=normalize_timestamp(item.get("created_at") or item.get("updated_at")),
            url=str(item.get("html_url") or source_url),
            author=str(user.get("login") or "").strip(),
            engagement=ChannelEngagement(
                likes=coerce_int(reactions.get("total_count")),
                replies=coerce_int(item.get("comments")),
                views=0,
            ),
            metadata={
                "kind": "pull_request" if "pull_request" in item else "issue",
                "number": item.get("number"),
                "state": str(item.get("state") or ""),
                "labels": labels,
            },
        )

    def _parse_release(self, item: Mapping[str, Any], source_url: str) -> ChannelRecord:
        author_obj = _as_mapping(item.get("author"))
        reactions = _as_mapping(item.get("reactions"))
        assets = _as_list(item.get("assets"))
        downloads = sum(
            (coerce_int(a.get("download_count")) for a in assets if isinstance(a, Mapping)),
            0,
        )
        tag_name = str(item.get("tag_name") or "").strip()
        title = strip_html_text(item.get("name") or tag_name or "(untitled release)")
        return ChannelRecord(
            channel=self.name,
            title=title,
            summary=strip_html_text(item.get("body") or ""),
            published_at=normalize_timestamp(item.get("published_at") or item.get("created_at")),
            url=str(item.get("html_url") or source_url),
            author=str(author_obj.get("login") or "").strip(),
            engagement=ChannelEngagement(
                likes=coerce_int(reactions.get("total_count")),
                replies=0,
                views=downloads,
            ),
            metadata={
                "kind": "release",
                "tag_name": tag_name,
                "prerelease": bool(item.get("prerelease", False)),
                "draft": bool(item.get("draft", False)),
                "asset_count": len(assets),
                "downloads": downloads,
            },
        )


# ---------------------------------------------------------------------------
# 6. RSS 2.0 / Atom 1.0
# ---------------------------------------------------------------------------


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _child_text(element: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in element:
        if _local_tag(child.tag) in wanted:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


class RssAdapter(ChannelAdapter):
    """通用 RSS 2.0 / Atom 1.0 订阅源解析适配器（零第三方依赖）。"""

    name = "rss"
    label = "RSS / Atom 订阅"
    description = "通用 RSS 2.0 与 Atom 1.0 XML 订阅解析器，输出标准化条目。"
    domains = ()
    actions = ("feed",)
    requires_auth = False
    auth_env_vars = ()
    preferred_backends = ("httpx",)
    probe_url = ""

    def build_url(self, action: str, **params: Any) -> str:
        self.validate_action(action)
        url = str(params.get("url") or "").strip()
        if not url:
            raise ConfigError("rss feed action requires 'url'")
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ConfigError(f"rss feed url must be an http(s) URL, got {url!r}")
        return url

    def request_headers(
        self,
        action: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        _ = action
        _ = env
        return {
            "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8",
        }

    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        resolved = self.validate_action(action)
        default_symbol = normalize_cn_symbol(str(params.get("symbol") or ""))
        if not isinstance(payload, (str, bytes)):
            raise ParseError("rss payload must be XML text or bytes")
        text = decode_payload_text(payload).strip()
        if not text:
            raise ParseError("empty XML feed payload")
        if _UNSAFE_XML_DECL_RE.search(text):
            raise ParseError("rejected XML payload containing DOCTYPE/ENTITY declaration")
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise ParseError(f"invalid XML feed: {exc}") from exc

        root_name = _local_tag(root.tag)
        if root_name == "rss" or root_name == "rdf":
            return self._parse_rss2(root, resolved, source_url, default_symbol)
        if root_name == "feed":
            return self._parse_atom(root, resolved, source_url, default_symbol)
        raise ParseError(f"unsupported feed root element: <{root_name}>")

    def _parse_rss2(
        self,
        root: ET.Element,
        action: str,
        source_url: str,
        default_symbol: str,
    ) -> ChannelResult:
        channel_el = next((c for c in root if _local_tag(c.tag) == "channel"), root)
        feed_title = strip_html_text(_child_text(channel_el, "title"))
        item_elements = [c for c in channel_el if _local_tag(c.tag) == "item"]
        if not item_elements:
            item_elements = [c for c in root if _local_tag(c.tag) == "item"]

        records: list[ChannelRecord] = []
        for item in item_elements:
            title = strip_html_text(_child_text(item, "title")) or "(untitled)"
            summary = strip_html_text(_child_text(item, "description", "encoded", "summary"))
            link = _child_text(item, "link") or source_url
            author = strip_html_text(_child_text(item, "creator", "author"))
            pub_date = normalize_timestamp(_child_text(item, "pubdate", "date", "published"))
            guid = _child_text(item, "guid")
            categories = [
                strip_html_text("".join(c.itertext()))
                for c in item
                if _local_tag(c.tag) == "category" and strip_html_text("".join(c.itertext()))
            ]
            meta: dict[str, Any] = {"feed_format": "rss"}
            if feed_title:
                meta["feed_title"] = feed_title
            if guid:
                meta["guid"] = guid
            if categories:
                meta["categories"] = categories
            records.append(
                ChannelRecord(
                    channel=self.name,
                    symbol=default_symbol,
                    title=title,
                    summary=summary,
                    published_at=pub_date,
                    url=link,
                    author=author,
                    metadata=meta,
                )
            )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=records,
            source_url=source_url,
            metadata={"feed_format": "rss", "feed_title": feed_title},
        )

    def _parse_atom(
        self,
        root: ET.Element,
        action: str,
        source_url: str,
        default_symbol: str,
    ) -> ChannelResult:
        feed_title = strip_html_text(_child_text(root, "title"))
        records: list[ChannelRecord] = []
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = strip_html_text(_child_text(entry, "title")) or "(untitled)"
            summary = strip_html_text(_child_text(entry, "summary", "content"))
            link = self._extract_atom_link(entry) or source_url
            published_at = normalize_timestamp(_child_text(entry, "published", "updated"))
            author = self._extract_atom_author(entry)
            entry_id = _child_text(entry, "id")
            categories = [
                str(c.attrib.get("term") or "".join(c.itertext())).strip()
                for c in entry
                if _local_tag(c.tag) == "category"
                and str(c.attrib.get("term") or "".join(c.itertext())).strip()
            ]
            meta: dict[str, Any] = {"feed_format": "atom"}
            if feed_title:
                meta["feed_title"] = feed_title
            if entry_id:
                meta["id"] = entry_id
            if categories:
                meta["categories"] = categories
            records.append(
                ChannelRecord(
                    channel=self.name,
                    symbol=default_symbol,
                    title=title,
                    summary=summary,
                    published_at=published_at,
                    url=link,
                    author=author,
                    metadata=meta,
                )
            )
        return ChannelResult(
            channel=self.name,
            action=action,
            records=records,
            source_url=source_url,
            metadata={"feed_format": "atom", "feed_title": feed_title},
        )

    @staticmethod
    def _extract_atom_link(entry: ET.Element) -> str:
        fallback = ""
        for child in entry:
            if _local_tag(child.tag) != "link":
                continue
            href = str(child.attrib.get("href") or "").strip()
            if not href:
                continue
            rel = str(child.attrib.get("rel") or "alternate").strip().lower()
            if rel == "alternate":
                return href
            if not fallback:
                fallback = href
        return fallback

    @staticmethod
    def _extract_atom_author(entry: ET.Element) -> str:
        for child in entry:
            if _local_tag(child.tag) == "author":
                name = _child_text(child, "name")
                if name:
                    return strip_html_text(name)
                return strip_html_text("".join(child.itertext()))
        return ""


def builtin_adapters() -> tuple[ChannelAdapter, ...]:
    """Instantiate all built-in channel adapters in canonical order."""
    return (
        XueqiuAdapter(),
        AnnouncementAdapter(),
        V2exAdapter(),
        BilibiliAdapter(),
        GitHubAdapter(),
        RssAdapter(),
    )


# Preserve quote import for URL escaping helpers if needed by callers
_ = quote

__all__ = [
    "AnnouncementAdapter",
    "BilibiliAdapter",
    "GitHubAdapter",
    "RssAdapter",
    "V2exAdapter",
    "XueqiuAdapter",
    "builtin_adapters",
]
