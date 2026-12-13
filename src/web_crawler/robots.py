"""robots.txt 闸门的公共实现：按主机缓存、拉取失败安全拒绝。

供 Spider 框架与 AIScrapeAgent 共用；拉取方式经 ``fetch_text`` 注入。
默认拉取统一走主 Fetcher，继承 SSRF/DNS 钉扎、逐跳重定向校验与流式限额。
"""

from __future__ import annotations

import asyncio
import inspect
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from .exceptions import FetchError

Group = tuple[list[str], list[tuple[str, str]]]

# robots.txt 通常只有数 KiB；512 KiB 上限兼容大型站点，同时避免无界读取。
ROBOTS_MAX_BYTES = 512 * 1024
_DENIED_LINES = ["User-agent: *", "Disallow: /"]


def _iter_groups(lines: list[str]) -> list[Group]:
    """把 robots.txt 切成 ``(user-agent 列表, 规则行)`` 序列。

    连续的 ``User-agent`` 行属于同一组；规则行之后再出现 ``User-agent``
    即开启新组。注释与空行丢弃，没有 ``User-agent`` 归属的规则行忽略。
    """
    groups: list[Group] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        elif agents:
            rules.append((key, value))
    if agents:
        groups.append((agents, rules))
    return groups


def _group_delay(rules: list[tuple[str, str]]) -> float | None:
    """该组声明的 Crawl-delay（秒）；未声明或首条声明非法则返回 None。

    与标准库一致：只接受纯数字，「负数 / 小数 / 文本」一律视为未声明，
    因此本组不参与节流判定。
    """
    for key, value in rules:
        if key != "crawl-delay":
            continue
        if not value.isdigit():
            return None
        return float(int(value))
    return None


def _first_crawl_delay(lines: list[str], user_agent: str) -> float | None:
    """取第一个适用组的 Crawl-delay；具体 UA 组优先于 ``*`` 兜底组。

    刻意不使用 ``RobotFileParser.crawl_delay``：标准库自 3.13 起把「多个同名
    组」的选择由「首个」改成「末个」（同时才引入 ``entries``），同一份
    robots.txt 在 3.10–3.12 与 3.13+ 会得出不同的节流值。这里自行扫描，
    让所有受支持版本的结论一致；匹配规则与标准库同源：UA 取 ``/`` 之前的
    token，小写后按子串匹配。
    """
    token = user_agent.split("/")[0].strip().lower()
    specific: float | None = None
    wildcard: float | None = None
    for agents, rules in _iter_groups(lines):
        delay = _group_delay(rules)
        if delay is None:
            continue
        for agent in agents:
            if agent == "*":
                if wildcard is None:
                    wildcard = delay
            elif specific is None and agent in token:
                specific = delay
    return specific if specific is not None else wildcard


class RobotsPolicy:
    """带按主机缓存的小型 ``robots.txt`` 闸门。

    ``fetch_text`` 由调用方注入：接收 robots.txt URL、返回其文本内容。
    拉取失败（网络错误、超时、SSRF 拒绝或响应超限）时缓存全站拒绝规则，
    避免把防护失败降级为放行；站点明确返回 4xx 时可由拉取函数返回空文本，
    表示未发布 robots 约束。
    """

    def __init__(self, user_agent: str = "*") -> None:
        self.user_agent = user_agent
        self._cache: dict[str, RobotFileParser] = {}
        # 原始行与解析器分开存：crawl_delay 需要自行扫描以保证跨版本一致，
        # 而 _cache 的值类型保持与旧版相同（外部预置解析器的用法仍然可用）。
        self._lines: dict[str, list[str]] = {}
        # Crawl-delay 结果缓存：host -> (解析器对象身份, user_agent, 延迟值)，
        # 避免每个请求重复扫描整份 robots.txt 文本；外部替换 _cache[host] 时自动失效。
        self._delay_cache: dict[str, tuple[RobotFileParser, str, float | None]] = {}
        # 异步首次拉取按 host 串行化：并发 worker 未命中缓存时也只外呼一次，
        # 与同步路径「同主机至多一次」的缓存语义保持一致。
        self._async_locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    @lru_cache(maxsize=1024)
    def _host(url: str) -> str:
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def is_cached(self, url: str) -> bool:
        """该 URL 所在 host 是否已有可复用解析结果。"""
        return self._host(url) in self._cache

    def _parser_for(self, url: str, fetch_text: Any) -> RobotFileParser | None:
        host = self._host(url)
        if host in self._cache:
            return self._cache[host]
        robots_url = urljoin(host, "/robots.txt")
        rp = RobotFileParser()
        try:
            lines = fetch_text(robots_url).splitlines()
            rp.parse(lines)
        except Exception:
            rp = RobotFileParser()
            rp.parse(_DENIED_LINES)
            lines = []
        self._cache[host] = rp
        self._lines[host] = lines
        return rp

    async def _parser_for_async(self, url: str, fetch_text: Any) -> RobotFileParser:
        """异步获取并缓存解析器；同 host 的并发首查共享一次外呼。"""
        host = self._host(url)
        if host in self._cache:
            return self._cache[host]
        lock = self._async_locks.get(host)
        if lock is None:
            lock = asyncio.Lock()
            self._async_locks[host] = lock
        async with lock:
            # 等待期间其他 worker 可能已完成拉取，必须在锁内再次检查。
            if host in self._cache:
                return self._cache[host]
            robots_url = urljoin(host, "/robots.txt")
            rp = RobotFileParser()
            try:
                fetched = fetch_text(robots_url)
                if inspect.isawaitable(fetched):
                    fetched = await fetched
                lines = fetched.splitlines()
                rp.parse(lines)
            except Exception:
                # 网络/SSRF/解析失败均安全拒绝并缓存，不能降级成空规则放行。
                rp = RobotFileParser()
                rp.parse(_DENIED_LINES)
                lines = []
            self._cache[host] = rp
            self._lines[host] = lines
            return rp

    def allowed(self, url: str, fetch_text: Any) -> bool:
        rp = self._parser_for(url, fetch_text)
        if rp is None:  # pragma: no cover - _parser_for 始终返回 RobotFileParser
            return True
        return rp.can_fetch(self.user_agent, url)

    async def allowed_async(self, url: str, fetch_text: Any) -> bool:
        """异步版 :meth:`allowed`，复用同一份按 host 缓存。"""
        rp = await self._parser_for_async(url, fetch_text)
        return rp.can_fetch(self.user_agent, url)

    def _cached_crawl_delay(
        self, url: str, rp: RobotFileParser, *, host: str | None = None
    ) -> float | None:
        host_key = self._host(url) if host is None else host
        ua = self.user_agent
        cached = self._delay_cache.get(host_key)
        if cached is not None and cached[0] is rp and cached[1] == ua:
            return cached[2]
        lines = self._lines.get(host_key)
        result: float | None
        if lines is not None:
            result = _first_crawl_delay(lines, ua)
        else:
            # 解析器由外部直接预置（没有原始行）：退回标准库语义
            delay = rp.crawl_delay(ua)
            if delay is None:
                result = None
            else:
                # typeshed 把 crawl_delay 标注为 str | None（运行时实为 int|None）
                try:
                    value = float(delay)
                except ValueError:
                    result = None
                else:
                    result = None if value < 0 else value
        self._delay_cache[host_key] = (rp, ua, result)
        return result

    def crawl_delay(self, url: str, fetch_text: Any = None) -> float | None:
        """返回 ``url`` 所在站点 robots.txt 为本 UA 声明的 Crawl-delay（秒）。

        复用 :meth:`_parser_for` 的按主机缓存（与 :meth:`allowed` 共享，
        同主机至多一次 robots.txt 外呼）。多 UA 匹配语义见
        :func:`_first_crawl_delay`：具体 UA 组优先命中，含 ``*`` 的组作为
        兜底；纯数字以外的声明（负数、小数、文本）一律忽略。

        以下情形均返回 ``None``（调用方据此视为"站点未施加额外延迟要求"）：
        站点未声明 Crawl-delay、声明值无效、robots.txt 拉取失败（安全拒绝
        后续页面请求，且同样无可用延迟声明）。

        ``fetch_text`` 注入模式与 :meth:`allowed` 一致；缺省时回退模块级
        :func:`fetch_robots_text`（运行时解析，便于测试整体替换）。
        """
        host = self._host(url)
        rp = self._cache.get(host)
        if rp is None:
            if fetch_text is None:
                fetch_text = fetch_robots_text
            rp = self._parser_for(url, fetch_text)
            if rp is None:  # pragma: no cover - _parser_for 始终返回 RobotFileParser
                return None
        return self._cached_crawl_delay(url, rp, host=host)

    async def crawl_delay_async(self, url: str, fetch_text: Any) -> float | None:
        """异步版 :meth:`crawl_delay`，与允许性检查共享缓存。"""
        host = self._host(url)
        rp = self._cache.get(host)
        if rp is None:
            rp = await self._parser_for_async(url, fetch_text)
        return self._cached_crawl_delay(url, rp, host=host)


def fetch_robots_text(
    url: str,
    timeout: float = 10.0,
    user_agent: str = "web-crawler",
) -> str:
    """经主 Fetcher 有界拉取 robots.txt。

    4xx（429 除外）表示站点未提供可用 robots 约束，返回空文本；网络错误、
    429/5xx、SSRF 拒绝与响应超限均抛错，由 :class:`RobotsPolicy` 安全拒绝。
    """
    from .fetchers.fetcher import Fetcher

    with Fetcher(timeout=timeout, extra_headers={"User-Agent": user_agent}) as fetcher:
        response = fetcher.get(url, max_bytes=ROBOTS_MAX_BYTES)
    if 400 <= response.status < 500 and response.status != 429:
        return ""
    if response.status >= 400:
        raise FetchError(f"robots.txt fetch failed with HTTP {response.status} for {url}")
    return response.text
