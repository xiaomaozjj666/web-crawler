"""站点拓扑快速发现（对标 Firecrawl ``GET/POST /v1/map``）。

零落盘、低开销地汇总一个站点的页面 URL 集合，供 Agent 在批量抓取前
先做站点地图探索与目标筛选：

1. **安全门禁**：种子 URL、``robots.txt``、``Sitemap:`` 指令与每一级嵌套
   ``<sitemapindex>`` 的 ``<loc>`` 均走与 ``/v1/scrape`` 同源的 SSRF 校验
   （:func:`web_crawler._ssrf.validate_url_host`）及 ``cr.fetch`` 的连接级
   DNS 钉扎；私网/环回/云元数据地址直接拦截，绝不发起外呼或收入结果。
2. **多源发现**：
   - ``robots.txt`` 中的 ``Sitemap:`` 行（缺省回退 ``/sitemap.xml``）；
   - 复用 :mod:`web_crawler.spider.sitemap` 的防 gzip 炸弹 / 禁 XML 实体展开
     解析器递归展开 ``sitemapindex``（默认最多 3 层、至多拉取 10 份 sitemap）；
   - 种子页面的 ``<a href>`` 链接（复用采集器 :class:`PageParser`）。
3. **过滤与排序**：规范化去重、按主机名（可选 ``include_subdomains``）过滤、
   可选 ``search`` 词项/路径段相关性排序，并按 ``limit``（1..5000）截断。
"""

from __future__ import annotations

import gzip
import logging
import re
import zlib
from collections import deque
from urllib.parse import unquote, urldefrag, urlparse

from lxml import etree

from web_crawler._ssrf import host_is_unsafe, is_power_mode, validate_url_host
from web_crawler.app import _crawler_core as cr
from web_crawler.app._crawler_scan import _is_page_document
from web_crawler.app._scrape import (
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_URL_LENGTH,
    ScrapeError,
    _decode_html,
    _fetch_error,
    _page_links,
)
from web_crawler.app.crawler_net import normalize_url
from web_crawler.exceptions import UnsafeTargetError
from web_crawler.parser.markdown import tokenize_text
from web_crawler.spider.sitemap import _iter_child_locs, _sitemap_body

_log = logging.getLogger(__name__)

DEFAULT_MAP_LIMIT = 500
MAX_MAP_LIMIT = 5000
MAX_SEARCH_LENGTH = 512
MAX_SITEMAP_DEPTH = 3
MAX_SITEMAPS = 10
MAX_SITEMAP_BYTES = 10 * 1024 * 1024
MAX_ROBOTS_BYTES = 1024 * 1024

_SEGMENT_SPLIT_RE = re.compile(r"[/\-_.]+")


def _validated_seed_url(raw: str) -> str:
    """校验种子 URL：非空、长度、http(s) 协议、主机名及 SSRF/DNS 门禁。"""
    url = raw.strip()
    if not url:
        raise ScrapeError(400, "missing_url", "url 参数不能为空")
    if len(url) > MAX_URL_LENGTH:
        raise ScrapeError(400, "invalid_url", f"url 长度超过上限 {MAX_URL_LENGTH}")
    url, _fragment = urldefrag(url)
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise ScrapeError(400, "invalid_url", f"无法解析 URL：{exc}") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ScrapeError(400, "invalid_url", "仅支持 http/https URL")
    if not parsed.hostname:
        raise ScrapeError(400, "invalid_url", "URL 缺少主机名")
    if not is_power_mode():
        try:
            validate_url_host(url, resolve=True)
        except UnsafeTargetError as exc:
            raise ScrapeError(400, "blocked_url", "目标指向私网/环回/链路本地地址，已拒绝") from exc
    return url


def _validated_limit(raw: object) -> int:
    """校验 ``limit`` 参数（``1..MAX_MAP_LIMIT`` 整数）。"""
    if isinstance(raw, bool):
        raise ScrapeError(400, "invalid_limit", f"limit 必须是 1-{MAX_MAP_LIMIT} 的整数")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ScrapeError(400, "invalid_limit", f"无效的 limit 参数：{raw!r}") from exc
    else:
        raise ScrapeError(400, "invalid_limit", f"无效的 limit 参数：{raw!r}")
    if not 1 <= value <= MAX_MAP_LIMIT:
        raise ScrapeError(
            400, "invalid_limit", f"limit 必须在 1-{MAX_MAP_LIMIT} 范围内，收到 {value}"
        )
    return value


def _validated_timeout(raw: object) -> int:
    if isinstance(raw, bool):
        raise ScrapeError(400, "invalid_timeout", "timeout 必须是正整数")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ScrapeError(400, "invalid_timeout", f"无效的 timeout 参数：{raw!r}") from exc
    else:
        raise ScrapeError(400, "invalid_timeout", f"无效的 timeout 参数：{raw!r}")
    if not 1 <= value <= 120:
        raise ScrapeError(400, "invalid_timeout", f"timeout 必须在 1-120 秒范围内，收到 {value}")
    return value


def _host_matches(candidate_host: str, seed_host: str, *, include_subdomains: bool) -> bool:
    cand = candidate_host.strip().rstrip(".").lower()
    seed = seed_host.strip().rstrip(".").lower()
    if not cand or not seed:
        return False
    if cand == seed:
        return True
    return include_subdomains and cand.endswith("." + seed)


def _is_safe_fetch_target(url: str) -> bool:
    """校验即将发起抓取的 robots / sitemap URL 是否安全（scheme + SSRF）。"""
    if not url or len(url) > MAX_URL_LENGTH:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    if is_power_mode():
        return True
    try:
        validate_url_host(url, resolve=True)
    except UnsafeTargetError:
        return False
    return True


def _normalize_candidate(
    raw_url: str,
    seed_host: str,
    *,
    include_subdomains: bool,
) -> str | None:
    """规范化并过滤发现的候选页面 URL（协议、主机/子域范围、非私网字面地址）。"""
    cleaned, _fragment = urldefrag(raw_url.strip())
    normalized = normalize_url(cleaned)
    if not normalized or len(normalized) > MAX_URL_LENGTH:
        return None
    try:
        parsed = urlparse(normalized)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    host = parsed.hostname or ""
    if not _host_matches(host, seed_host, include_subdomains=include_subdomains):
        return None
    if not is_power_mode() and host_is_unsafe(host, resolve=False):
        return None
    return normalized


def _extract_robots_sitemaps(text: str) -> list[str]:
    """从 robots.txt 文本中提取全部 ``Sitemap:`` 指令 URL（去重保序）。"""
    head = text.lstrip()[:64].lower()
    if head.startswith(("<!doctype", "<html", "<head", "<body", "<script")):
        return []
    found: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line.lower().startswith("sitemap:"):
            continue
        candidate = line.split(":", 1)[1].strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            found.append(candidate)
    return found


def _discover_from_sitemaps(
    origin: str,
    seed_host: str,
    *,
    include_subdomains: bool,
    timeout: int,
    max_depth: int = MAX_SITEMAP_DEPTH,
    max_sitemaps: int = MAX_SITEMAPS,
) -> list[str]:
    """从 ``robots.txt`` 的 ``Sitemap:`` 行（回退 ``/sitemap.xml``）递归发现 URL。"""
    initial_sitemaps: list[str] = []
    robots_url = f"{origin}/robots.txt"
    if _is_safe_fetch_target(robots_url):
        try:
            robots_data, _ = cr.fetch(
                robots_url,
                min(timeout, 10),
                {},
                retries=0,
                max_bytes=MAX_ROBOTS_BYTES,
            )
            robots_text = robots_data.decode("utf-8", errors="replace")
            initial_sitemaps = _extract_robots_sitemaps(robots_text)
        except Exception as exc:
            _log.debug("robots.txt fetch skipped for %s: %s", robots_url, exc)

    if not initial_sitemaps:
        initial_sitemaps = [f"{origin}/sitemap.xml"]

    queue: deque[tuple[str, int]] = deque((sm, 0) for sm in initial_sitemaps)
    visited_sitemaps: set[str] = set()
    discovered: list[str] = []
    seen_urls: set[str] = set()
    fetched_count = 0

    while queue and fetched_count < max_sitemaps:
        sm_url, depth = queue.popleft()
        sm_url, _ = urldefrag(sm_url.strip())
        if not sm_url or sm_url in visited_sitemaps:
            continue
        visited_sitemaps.add(sm_url)

        if not _is_safe_fetch_target(sm_url):
            _log.warning("skipping unsafe sitemap target: %s", sm_url)
            continue

        fetched_count += 1
        try:
            data, _ = cr.fetch(
                sm_url,
                timeout,
                {},
                retries=0,
                max_bytes=MAX_SITEMAP_BYTES,
            )
        except Exception as exc:
            _log.debug("sitemap fetch failed for %s: %s", sm_url, exc)
            continue

        try:
            xml_bytes = _sitemap_body(data)
            root = etree.fromstring(xml_bytes, etree.XMLParser(resolve_entities=False))
        except (etree.XMLSyntaxError, gzip.BadGzipFile, EOFError, zlib.error, OSError) as exc:
            # SPA 站常把 /sitemap.xml 回落到 HTML 首页，或返回损坏 gzip：静默跳过
            _log.debug("sitemap parse skipped for %s: %s", sm_url, exc)
            continue

        root_tag = etree.QName(root).localname
        if root_tag == "sitemapindex":
            if depth + 1 >= max_depth:
                continue
            for child_loc in _iter_child_locs(root, "sitemap"):
                if child_loc not in visited_sitemaps:
                    queue.append((child_loc, depth + 1))
        elif root_tag == "urlset":
            for loc in _iter_child_locs(root, "url"):
                normalized = _normalize_candidate(
                    loc, seed_host, include_subdomains=include_subdomains
                )
                if normalized and normalized not in seen_urls:
                    seen_urls.add(normalized)
                    discovered.append(normalized)

    return discovered


def _score_url_for_search(url: str, phrase: str, tokens: list[str]) -> float:
    """按查询短语与分词对 URL 路径段/slug/查询串打相关性分。"""
    parsed = urlparse(url)
    path_lower = unquote(parsed.path or "").lower()
    query_lower = unquote(parsed.query or "").lower()
    host_lower = (parsed.hostname or "").lower()
    segments = {seg for seg in _SEGMENT_SPLIT_RE.split(path_lower) if seg}

    score = 0.0
    if phrase and phrase in path_lower:
        score += 10.0
    elif phrase and phrase in (query_lower + " " + host_lower):
        score += 4.0

    matched = 0
    for token in tokens:
        if token in segments:
            score += 4.0
            matched += 1
        elif token in path_lower:
            score += 2.0
            matched += 1
        elif token in query_lower or token in host_lower:
            score += 1.0
            matched += 1

    if tokens and matched:
        score += 3.0 * (matched / len(tokens))
    return score


def _rank_urls(urls: list[str], search: str) -> list[str]:
    """根据 ``search`` 关键词对 URL 列表按相关性降序排列（稳定保序）。"""
    phrase = search.strip().lower()
    if not phrase:
        return urls
    tokens = list(dict.fromkeys(tokenize_text(phrase)))
    scored = [
        (
            _score_url_for_search(url, phrase, tokens),
            len(urlparse(url).path or ""),
            idx,
            url,
        )
        for idx, url in enumerate(urls)
    ]
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in scored]


def map_site(
    url: str,
    *,
    search: str = "",
    include_subdomains: bool = False,
    ignore_sitemap: bool = False,
    limit: int = DEFAULT_MAP_LIMIT,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, object]:
    """发现并排序目标站点的页面 URL 集合（零落盘、SSRF 安全）。

    Parameters
    ----------
    url:
        站点入口 URL（仅支持 http/https；默认执行 SSRF/DNS 校验）。
    search:
        可选关键词；非空时按路径段/slug 相关性降序排列结果。
    include_subdomains:
        为 ``True`` 时保留种子主机的子域 URL（默认仅限同主机）。
    ignore_sitemap:
        为 ``True`` 时跳过 ``robots.txt`` 与 ``sitemap.xml``，只提取种子页链接。
    limit:
        最大返回链接数（``1..5000``，默认 ``500``）。
    timeout:
        单次 HTTP 请求超时秒数（``1..120``，默认 ``30``）。

    Returns
    -------
    dict
        ``{"url", "links", "total", "sources": {"sitemap", "page"}, "truncated"}``。
    """
    target = _validated_seed_url(url)
    if not isinstance(search, str):
        raise ScrapeError(400, "invalid_search", "search 必须是字符串")
    if len(search) > MAX_SEARCH_LENGTH:
        raise ScrapeError(400, "invalid_search", f"search 长度超过上限 {MAX_SEARCH_LENGTH}")
    parsed_limit = _validated_limit(limit)
    parsed_timeout = _validated_timeout(timeout)

    parsed_seed = urlparse(target)
    seed_host = (parsed_seed.hostname or "").lower()
    origin = f"{parsed_seed.scheme.lower()}://{parsed_seed.netloc}"

    sitemap_links: list[str] = []
    page_links: list[str] = []

    try:
        if not ignore_sitemap:
            sitemap_links = _discover_from_sitemaps(
                origin,
                seed_host,
                include_subdomains=include_subdomains,
                timeout=parsed_timeout,
            )

        response_meta: dict[str, object] = {}
        try:
            data, content_type = cr.fetch(
                target,
                parsed_timeout,
                {},
                DEFAULT_RETRIES,
                None,
                meta=response_meta,
            )
        except UnsafeTargetError as exc:
            raise ScrapeError(
                400, "blocked_url", "重定向目标指向私网/环回/链路本地地址，已拒绝"
            ) from exc
        except Exception as exc:
            if not sitemap_links:
                raise _fetch_error("抓取种子页面失败", exc) from exc
            _log.warning("seed page fetch failed for %s (using sitemap links): %s", target, exc)
        else:
            if _is_page_document(content_type, target):
                html = _decode_html(data, content_type)
                if html.strip():
                    seen_page: set[str] = set()
                    for link in _page_links(html, target):
                        normalized = _normalize_candidate(
                            link, seed_host, include_subdomains=include_subdomains
                        )
                        if normalized and normalized not in seen_page:
                            seen_page.add(normalized)
                            page_links.append(normalized)
    finally:
        cr.close_thread_fetchers()

    merged: list[str] = []
    seen_all: set[str] = set()
    for link in sitemap_links:
        if link not in seen_all:
            seen_all.add(link)
            merged.append(link)
    for link in page_links:
        if link not in seen_all:
            seen_all.add(link)
            merged.append(link)

    ranked = _rank_urls(merged, search)
    total = len(ranked)
    truncated = total > parsed_limit
    return {
        "url": target,
        "links": ranked[:parsed_limit],
        "total": total,
        "sources": {"sitemap": len(sitemap_links), "page": len(page_links)},
        "truncated": truncated,
    }


__all__ = [
    "DEFAULT_MAP_LIMIT",
    "MAX_MAP_LIMIT",
    "MAX_SITEMAPS",
    "MAX_SITEMAP_DEPTH",
    "map_site",
]
