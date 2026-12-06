"""Unified registry for site adapters (:class:`ChannelRegistry`).

Supports adapter registration, lookup, listing, URL matching, deterministic
offline :meth:`parse`, and SSRF-guarded live :meth:`fetch` reusing the
existing safe HTTP fetcher (:func:`web_crawler.app._crawler_core.fetch`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlparse

from .._ssrf import validate_url_host
from ..exceptions import ConfigError, FetchError, UnsafeTargetError
from .base import ChannelAdapter, ChannelResult
from .builtin import builtin_adapters

FetchCallable = Callable[..., Any]


def _validate_channel_url(url: str, *, resolve_ssrf: bool = True) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ConfigError(f"channel URL must be a valid http(s) URL, got {url!r}")
    validate_url_host(cleaned, resolve=resolve_ssrf)
    return cleaned


def _default_safe_fetch(
    url: str,
    *,
    headers: dict[str, str],
    timeout: int,
    retries: int,
) -> tuple[bytes, int]:
    from ..app import _crawler_core as cr

    meta: dict[str, object] = {}
    try:
        data, _content_type = cr.fetch(
            url,
            timeout,
            headers,
            retries,
            None,
            meta=meta,
        )
    except UnsafeTargetError:
        raise
    except Exception as exc:
        raise FetchError(f"channel fetch failed for {url}: {exc}") from exc
    finally:
        cr.close_thread_fetchers()

    raw_status = meta.get("status")
    status_code = (
        raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else 200
    )
    return data, status_code


def _unpack_fetch_result(raw: Any) -> tuple[str | bytes | Mapping[str, Any] | list[Any], int]:
    """Accept Response-like objects, (payload, status/content_type) tuples, or raw payloads."""
    if isinstance(raw, tuple):
        if len(raw) == 2:
            payload, second = raw
            status = second if isinstance(second, int) and not isinstance(second, bool) else 200
            return payload, status
        if len(raw) >= 3:
            payload, _second, third = raw[0], raw[1], raw[2]
            status = third if isinstance(third, int) and not isinstance(third, bool) else 200
            return payload, status
    # web_crawler.response.Response or httpx.Response-like object
    if hasattr(raw, "content") and hasattr(raw, "status"):
        status = getattr(raw, "status", 200)
        return raw.content, int(status) if isinstance(status, int) else 200
    if hasattr(raw, "content") and hasattr(raw, "status_code"):
        status = getattr(raw, "status_code", 200)
        return raw.content, int(status) if isinstance(status, int) else 200
    return raw, 200


class ChannelRegistry:
    """Thread-safe-by-simplicity registry mapping channel names to adapters."""

    def __init__(self, adapters: tuple[ChannelAdapter, ...] | list[ChannelAdapter] = ()) -> None:
        self._adapters: dict[str, ChannelAdapter] = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: ChannelAdapter, *, overwrite: bool = False) -> ChannelAdapter:
        """Register ``adapter`` under its normalized lowercase ``name``."""
        key = (adapter.name or "").strip().lower()
        if not key:
            raise ConfigError("channel adapter must define a non-empty 'name'")
        if key in self._adapters and not overwrite:
            raise ConfigError(f"channel {key!r} is already registered")
        self._adapters[key] = adapter
        return adapter

    def unregister(self, name: str) -> ChannelAdapter | None:
        """Remove and return a registered channel adapter, or ``None`` if absent."""
        return self._adapters.pop(name.strip().lower(), None)

    def has(self, name: str) -> bool:
        """Return True if a channel named ``name`` is registered."""
        return name.strip().lower() in self._adapters

    def get(self, name: str) -> ChannelAdapter:
        """Return the adapter for ``name``, raising :class:`ConfigError` if unknown."""
        key = name.strip().lower()
        adapter = self._adapters.get(key)
        if adapter is None:
            available = ", ".join(sorted(self._adapters)) or "(none)"
            raise ConfigError(f"unknown channel {name!r} (available: {available})")
        return adapter

    def list_channels(self) -> list[dict[str, Any]]:
        """Return sorted metadata dicts for all registered channels."""
        return [self._adapters[name].describe() for name in sorted(self._adapters)]

    def match_url(self, url: str) -> ChannelAdapter | None:
        """Find a registered adapter whose ``domains`` match ``url``'s hostname."""
        host = (urlparse(url).hostname or "").strip().lower()
        if not host:
            return None
        for name in sorted(self._adapters):
            adapter = self._adapters[name]
            for domain in adapter.domains:
                d = domain.lower()
                if host == d or host.endswith(f".{d}"):
                    return adapter
        return None

    def parse(
        self,
        channel: str,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        """Deterministically parse a raw payload offline using ``channel``."""
        adapter = self.get(channel)
        return adapter.parse_payload(
            payload,
            action=action,
            source_url=source_url,
            **params,
        )

    def fetch(
        self,
        channel: str,
        *,
        action: str | None = None,
        fetcher: FetchCallable | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: int = 20,
        retries: int = 1,
        env: Mapping[str, str] | None = None,
        resolve_ssrf: bool = True,
        **params: Any,
    ) -> ChannelResult:
        """Build URL, enforce SSRF guard, fetch payload, and parse structured records."""
        adapter = self.get(channel)
        resolved_action = adapter.validate_action(action)
        url = _validate_channel_url(
            adapter.build_url(resolved_action, **params),
            resolve_ssrf=resolve_ssrf,
        )
        req_headers = adapter.request_headers(resolved_action, env=env)
        if headers:
            req_headers.update(headers)

        if fetcher is not None:
            raw = fetcher(url, headers=req_headers, timeout=timeout)
            payload, status_code = _unpack_fetch_result(raw)
        else:
            payload, status_code = _default_safe_fetch(
                url,
                headers=req_headers,
                timeout=timeout,
                retries=retries,
            )

        result = adapter.parse_payload(
            payload,
            action=resolved_action,
            source_url=url,
            **params,
        )
        result.fetched = True
        result.source_url = url
        result.status_code = status_code
        return result


_DEFAULT_REGISTRY: ChannelRegistry | None = None


def create_default_registry() -> ChannelRegistry:
    """Create a fresh :class:`ChannelRegistry` populated with all built-in adapters."""
    return ChannelRegistry(builtin_adapters())


def get_default_registry() -> ChannelRegistry:
    """Return the process-wide default :class:`ChannelRegistry` singleton."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = create_default_registry()
    return _DEFAULT_REGISTRY


__all__ = [
    "ChannelRegistry",
    "create_default_registry",
    "get_default_registry",
]
