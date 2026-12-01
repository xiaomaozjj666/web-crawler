"""通用网页抓取与站点拓扑发现 MCP 工具（``scrape_url`` / ``map_site``）。

复用应用层 :func:`web_crawler.app._scrape.scrape_page` 与
:func:`web_crawler.app._map.map_site`，并在入口层先过 MCP 统一 SSRF 门禁
（:func:`web_crawler.mcp._ssrf_gate._check_url`）；超长正文/HTML 在截断前
自动登记到会话 :class:`~web_crawler.mcp._evidence.EvidenceStore`，客户端可
通过 ``inspect_evidence`` 分页取回全文。
"""

from __future__ import annotations

from typing import Any

from ..app._map import DEFAULT_MAP_LIMIT, map_site
from ..app._scrape import ScrapeError, scrape_page
from ..exceptions import UnsafeTargetError
from ._host import HostContract
from ._server_helpers import (
    _DEFAULT_TEXT_LIMIT,
    _MAX_TEXT_LIMIT,
    _clamp_int,
    _error,
    _to_json,
    _truncate_text,
)
from ._ssrf_gate import _check_url

_SCRAPE_TRUNCATE_FIELDS = (
    "markdown",
    "fit_markdown",
    "markdown_with_citations",
    "references_markdown",
    "html",
)


class ScrapeToolsMixin(HostContract):
    """通用单页抓取（``scrape_url``）与站点拓扑发现（``map_site``）工具。"""

    def _tool_scrape_url(self, args: dict) -> str:
        url = str(args.get("url", "")).strip()
        gate_error = _check_url(url)
        if gate_error:
            raise UnsafeTargetError(gate_error)

        fit = bool(args.get("fit", False))
        query = str(args.get("query") or "")
        citations = bool(args.get("citations", False))
        include_html = bool(args.get("include_html", False))
        raw_threshold = args.get("threshold")
        threshold: float | None = None if raw_threshold is None else float(raw_threshold)
        max_length = _clamp_int(args.get("max_length"), _DEFAULT_TEXT_LIMIT, 1, _MAX_TEXT_LIMIT)

        try:
            payload = scrape_page(
                url,
                include_html=include_html,
                fit=fit,
                query=query,
                citations=citations,
                threshold=threshold,
            )
        except ScrapeError as exc:
            extra: dict[str, Any] = {
                "error_code": exc.code,
                "status": exc.status,
                **exc.details,
            }
            return _error(exc.message, **extra)

        needs_truncation = any(
            isinstance(payload.get(field), str) and len(str(payload[field])) > max_length
            for field in _SCRAPE_TRUNCATE_FIELDS
        )
        if not needs_truncation:
            return _to_json(payload)

        # 截断前自存完整结果，支持 inspect_evidence 分页回读
        record = self._evidence_store().put(
            "scrape_url",
            _to_json(payload),
            metadata={"url": url},
        )
        trimmed: dict[str, Any] = dict(payload)
        truncations: list[dict[str, Any]] = []
        for field in _SCRAPE_TRUNCATE_FIELDS:
            value = trimmed.get(field)
            if isinstance(value, str) and len(value) > max_length:
                short, was_truncated, full_len = _truncate_text(value, max_length)
                if was_truncated:
                    trimmed[field] = short
                    truncations.append(
                        {"field": field, "full_length": full_len, "returned_length": len(short)}
                    )
        trimmed["truncations"] = truncations
        if record is not None:
            trimmed["evidence_id"] = record.evidence_id
            trimmed["evidence_note"] = (
                "完整抓取结果已登记为 evidence_id；字段被截断时可用 "
                "inspect_evidence 按 offset/limit 取回全文。"
            )
        else:
            trimmed["_evidence_unavailable_reason"] = "full_result_exceeds_store_limit"
        return _to_json(trimmed)

    def _tool_map_site(self, args: dict) -> str:
        url = str(args.get("url", "")).strip()
        gate_error = _check_url(url)
        if gate_error:
            raise UnsafeTargetError(gate_error)

        search = str(args.get("search") or "")
        include_subdomains = bool(args.get("include_subdomains", False))
        ignore_sitemap = bool(args.get("ignore_sitemap", False))
        raw_limit = args.get("limit", DEFAULT_MAP_LIMIT)
        limit = DEFAULT_MAP_LIMIT if raw_limit is None else raw_limit

        try:
            payload = map_site(
                url,
                search=search,
                include_subdomains=include_subdomains,
                ignore_sitemap=ignore_sitemap,
                limit=limit,
            )
        except ScrapeError as exc:
            extra: dict[str, Any] = {
                "error_code": exc.code,
                "status": exc.status,
                **exc.details,
            }
            return _error(exc.message, **extra)
        return _to_json(payload)
