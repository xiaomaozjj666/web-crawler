"""Site-adapter channels & channel-health diagnostics MCP tools.

Exposes four tools on :class:`~web_crawler.mcp.server.ReverseMCPServer`:

- ``list_channels`` — list registered site adapters (offline)
- ``channel_doctor`` — inspect backends, proxy/env, and per-channel readiness
- ``parse_channel`` — deterministically parse a raw payload offline
- ``fetch_channel`` — build URL, enforce MCP SSRF gate, fetch & parse live
"""

from __future__ import annotations

from typing import Any

from ..channels.doctor import diagnose_channels
from ..channels.registry import get_default_registry
from ..exceptions import ConfigError, FetchError, ParseError, UnsafeTargetError
from ._host import HostContract
from ._server_helpers import _clamp_int, _error, _to_json
from ._ssrf_gate import _check_url


class ChannelToolsMixin(HostContract):
    """MCP tools backed by :mod:`web_crawler.channels`."""

    def _tool_list_channels(self, args: dict[str, Any]) -> str:
        _ = args
        channels = get_default_registry().list_channels()
        return _to_json({"count": len(channels), "channels": channels})

    def _tool_channel_doctor(self, args: dict[str, Any]) -> str:
        raw_channels = args.get("channels")
        selected: list[str] | None = None
        if isinstance(raw_channels, list) and raw_channels:
            selected = [str(item).strip() for item in raw_channels if str(item).strip()]
        probe = bool(args.get("probe", False))
        try:
            report = diagnose_channels(channels=selected, probe=probe)
        except ConfigError as exc:
            return _error(str(exc), code=-32602)
        return _to_json(report.to_dict())

    def _tool_parse_channel(self, args: dict[str, Any]) -> str:
        channel = str(args.get("channel") or "").strip()
        payload = args.get("payload")
        if payload is None:
            return _error("invalid params: missing required argument 'payload'", code=-32602)
        action = args.get("action")
        source_url = str(args.get("url") or "").strip()
        extra: dict[str, Any] = {}
        for key in ("symbol", "bvid"):
            val = args.get(key)
            if val:
                extra[key] = str(val)
        try:
            result = get_default_registry().parse(
                channel,
                str(payload),
                action=str(action) if action else None,
                source_url=source_url,
                **extra,
            )
        except (ConfigError, ParseError) as exc:
            return _error(str(exc), code=-32602)
        return _to_json(result.to_dict())

    def _tool_fetch_channel(self, args: dict[str, Any]) -> str:
        channel = str(args.get("channel") or "").strip()
        action = args.get("action")
        timeout = _clamp_int(args.get("timeout"), 20, 1, 120)
        count = _clamp_int(args.get("count"), 20, 1, 100)
        page = _clamp_int(args.get("page"), 1, 1, 1000)

        params: dict[str, Any] = {"count": count, "page": page}
        for key in (
            "symbol",
            "query",
            "repo",
            "bvid",
            "cid",
            "topic_id",
            "node",
            "art_code",
            "url",
        ):
            val = args.get(key)
            if val is not None and str(val).strip():
                params[key] = val

        registry = get_default_registry()
        try:
            adapter = registry.get(channel)
            resolved_action = adapter.validate_action(str(action) if action else None)
            target_url = adapter.build_url(resolved_action, **params)
        except ConfigError as exc:
            return _error(str(exc), code=-32602)

        gate_error = _check_url(target_url)
        if gate_error:
            raise UnsafeTargetError(gate_error)

        try:
            result = registry.fetch(
                channel,
                action=resolved_action,
                timeout=timeout,
                **params,
            )
        except UnsafeTargetError:
            raise
        except (ConfigError, ParseError) as exc:
            return _error(str(exc), code=-32602)
        except FetchError as exc:
            return _error("fetch failed", details=str(exc))
        return _to_json(result.to_dict())


__all__ = ["ChannelToolsMixin"]
