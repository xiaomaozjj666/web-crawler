"""所有 fetcher 统一返回的 Response 对象。

用同一个 :class:`Response` 归一化 HTTP、动态与隐身 fetcher 的输出，让
下游代码以一致方式处理——包括 Scrapling 风格的选择器助手
（``response.css``、``response.xpath``）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urljoin

from ._types import ResultList
from .parser.selector import Selector

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .parser.adaptive import AdaptiveStorage
    from .parser.markdown import (
        BM25ContentFilter,
        MarkdownResult,
        PruningContentFilter,
    )


class Response:
    """带选择器助手的归一化抓取响应。"""

    def __init__(
        self,
        url: str,
        status: int,
        content: bytes,
        headers: dict[str, str] | None = None,
        *,
        encoding: str = "utf-8",
        request_headers: dict[str, str] | None = None,
        storage: AdaptiveStorage | None = None,
        adaptive: bool = False,
        screenshots: list[dict[str, Any]] | None = None,
    ) -> None:
        self.url = url
        self.status = status
        self.content = content
        self.headers = headers or {}
        self.encoding = encoding
        self.request_headers = request_headers or {}
        self._storage = storage
        self._adaptive = adaptive
        self._selector: Selector | None = None
        # 供 spider 回调跨请求传递状态的自由容器。
        self.meta: dict[str, Any] = {}
        # PixelRAG 风格的截图分块（由 DynamicFetcher 填充）。
        self.screenshots: list[dict[str, Any]] | None = screenshots

    # -- 文本 / 解析 --------------------------------------------------------
    @property
    def text(self) -> str:
        return self.content.decode(self.encoding, errors="replace")

    @property
    def selector(self) -> Selector:
        """对响应体惰性解析得到的 :class:`Selector`。"""
        if self._selector is None:
            self._selector = Selector(
                self.content,
                url=self.url,
                adaptive=self._adaptive,
                storage=self._storage,
            )
        return self._selector

    def css(self, selector: str, **kwargs: Any) -> ResultList[Selector]:
        return self.selector.css(selector, **kwargs)

    def css_first(
        self, selector: str, default: Selector | None = None, **kwargs: Any
    ) -> Selector | None:
        return self.selector.css_first(selector, default, **kwargs)

    def xpath(self, selector: str, **kwargs: Any) -> ResultList[Selector]:
        return self.selector.xpath(selector, **kwargs)

    def xpath_first(
        self, selector: str, default: Selector | None = None, **kwargs: Any
    ) -> Selector | None:
        return self.selector.xpath_first(selector, default, **kwargs)

    # -- 便捷方法 -----------------------------------------------------------
    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400

    def json(self, **kwargs: Any) -> Any:
        import json

        return json.loads(self.text, **kwargs)

    def urljoin(self, href: str) -> str:
        """以本响应的 URL 为基准解析 ``href``（Scrapling/Scrapy 风格）。"""
        return urljoin(self.url, href)

    def to_markdown(
        self,
        *,
        fit: bool = False,
        query: str | None = None,
        citations: bool = False,
        threshold: float = 0.48,
        threshold_type: Literal["dynamic", "fixed"] = "dynamic",
        min_word_threshold: int = 5,
        bm25_threshold: float = 1.0,
        content_filter: (
            PruningContentFilter
            | BM25ContentFilter
            | Sequence[PruningContentFilter | BM25ContentFilter]
            | None
        ) = None,
    ) -> MarkdownResult:
        """把当前响应的 HTML 转换为结构化 :class:`~web_crawler.parser.markdown.MarkdownResult`。

        默认惰性导入 ``web_crawler.parser.markdown``，并以 ``self.url`` 作为
        尾注引用相对链接的基准地址。可按需开启 ``fit=True``（DOM 密度剪枝）、
        ``query="..."``（BM25 查询过滤）与 ``citations=True``（去重尾注链接），
        或直接传入自定义 ``content_filter``。
        """
        from .parser.markdown import (
            BM25ContentFilter,
            PruningContentFilter,
            extract_markdown_result,
        )

        filters: list[PruningContentFilter | BM25ContentFilter] | None
        if content_filter is not None:
            if isinstance(content_filter, (PruningContentFilter, BM25ContentFilter)):
                filters = [content_filter]
            else:
                filters = list(content_filter)
        else:
            built: list[PruningContentFilter | BM25ContentFilter] = []
            if fit:
                built.append(
                    PruningContentFilter(
                        threshold=threshold,
                        threshold_type=threshold_type,
                        min_word_threshold=min_word_threshold,
                    )
                )
            if query and query.strip():
                built.append(BM25ContentFilter(query, bm25_threshold=bm25_threshold))
            filters = built or None

        return extract_markdown_result(
            self.selector,
            base_url=self.url,
            content_filter=filters,
            citations=citations,
        )

    def __repr__(self) -> str:
        return f"<Response {self.status} {self.url}>"


__all__ = ["Response"]
