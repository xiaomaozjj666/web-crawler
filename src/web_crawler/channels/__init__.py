"""Unified site-adapter channels registry and channel-health diagnostics.

Inspired by ``Panniantong/Agent-Reach``, this package provides:

- Clean adapter abstractions (:class:`ChannelAdapter`, :class:`ChannelRecord`,
  :class:`ChannelResult`, :class:`ChannelEngagement`, :class:`ChannelReadiness`).
- Six built-in structured adapters (``xueqiu``, ``announcement``, ``v2ex``,
  ``bilibili``, ``github``, ``rss``), with ``xueqiu`` and ``announcement``
  emitting records directly compatible with ``stock-research-system``.
- :class:`ChannelRegistry` for registration, lookup, offline deterministic
  parsing, and SSRF-guarded live fetching.
- :func:`diagnose_channels` (``web-crawler doctor`` / ``web-crawler channels doctor``)
  for backend, proxy/env, auth credential, and optional probe diagnostics.
"""

from __future__ import annotations

from .base import (
    ChannelAdapter,
    ChannelEngagement,
    ChannelReadiness,
    ChannelRecord,
    ChannelResult,
    HealthStatus,
)
from .builtin import (
    AnnouncementAdapter,
    BilibiliAdapter,
    GitHubAdapter,
    RssAdapter,
    V2exAdapter,
    XueqiuAdapter,
    builtin_adapters,
)
from .cli import build_channels_parser, is_channels_invocation, run_channels_cli
from .doctor import (
    BackendStatus,
    ChannelDoctorReport,
    EnvironmentCheck,
    diagnose_channels,
    inspect_backends,
    inspect_environment,
)
from .registry import ChannelRegistry, create_default_registry, get_default_registry

__all__ = [
    "AnnouncementAdapter",
    "BackendStatus",
    "BilibiliAdapter",
    "ChannelAdapter",
    "ChannelDoctorReport",
    "ChannelEngagement",
    "ChannelReadiness",
    "ChannelRecord",
    "ChannelRegistry",
    "ChannelResult",
    "EnvironmentCheck",
    "GitHubAdapter",
    "HealthStatus",
    "RssAdapter",
    "V2exAdapter",
    "XueqiuAdapter",
    "build_channels_parser",
    "builtin_adapters",
    "create_default_registry",
    "diagnose_channels",
    "get_default_registry",
    "inspect_backends",
    "inspect_environment",
    "is_channels_invocation",
    "run_channels_cli",
]
