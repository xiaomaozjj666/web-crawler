"""Site-adapter channel abstractions inspired by Agent-Reach.

Defines the shared, zero-dependency data models and base class for structured
site adapters:

- :class:`ChannelEngagement` — normalized likes/replies/views counts.
- :class:`ChannelRecord` — canonical record whose :meth:`to_dict` matches the
  cross-repo financial/feed schema
  ``{ channel, symbol, title, summary, publishedAt, url, author, engagement }``.
- :class:`ChannelReadiness` — per-channel health/configuration diagnostic.
- :class:`ChannelResult` — structured result returned by ``parse_payload`` /
  ``fetch``.
- :class:`ChannelAdapter` — abstract base adapter for a site/source.
"""

from __future__ import annotations

import html
import json
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Literal

from ..exceptions import ConfigError, ParseError

HealthStatus = Literal["healthy", "degraded", "unconfigured", "error"]

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_STOCK_CODE_RE = re.compile(r"^(?:(SH|SZ|BJ))?(\d{6})$", re.IGNORECASE)
_DOLLAR_SYMBOL_RE = re.compile(r"\$(?:[^$()]*?)\(([A-Z]{2}\d{6}|[A-Z]{1,6}|\d{5,6})\)\$")


def strip_html_text(raw: Any) -> str:
    """Convert raw HTML or arbitrary scalar to clean single-spaced plain text."""
    if raw is None:
        return ""
    text = str(raw)
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def coerce_int(value: Any, default: int = 0) -> int:
    """Best-effort non-negative integer coercion for engagement counters."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    text = str(value).strip().replace(",", "")
    if not text:
        return default
    multiplier = 1
    if text.endswith(("万", "w", "W")):
        multiplier = 10_000
        text = text[:-1].strip()
    elif text.endswith(("k", "K")):
        multiplier = 1_000
        text = text[:-1].strip()
    try:
        return max(0, int(float(text) * multiplier))
    except ValueError:
        return default


def coerce_optional_float(value: Any) -> float | None:
    """Best-effort float conversion returning ``None`` when absent or invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize_timestamp(value: Any) -> str:
    """Normalize epoch seconds/ms, ISO-8601, or RFC-2822 dates to UTC ISO-8601.

    Returns an empty string if ``value`` is empty or unparseable, keeping
    record construction deterministic and warning-free on Python 3.10–3.14.
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return ""
        if ts >= 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, OverflowError, ValueError):
            return ""
    text = str(value).strip()
    if not text:
        return ""
    if text.isdigit():
        return normalize_timestamp(int(text))
    # ISO-8601 (with Z, offset, or space separator)
    iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    # Common CN/Eastmoney datetime formats
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue
    # RFC-2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, IndexError):
        return text


def normalize_cn_symbol(raw: str | None) -> str:
    """Normalize A-share codes (e.g. ``600519`` -> ``SH600519``) while keeping US/HK tickers."""
    if not raw:
        return ""
    cleaned = raw.strip().upper()
    if not cleaned:
        return ""
    # Strip suffixes like 600519.SH / 000001.SZ
    if "." in cleaned:
        left, right = cleaned.split(".", 1)
        if right in {"SH", "SS", "SZ", "BJ"} and left.isdigit() and len(left) == 6:
            prefix = "SH" if right in {"SH", "SS"} else right
            return f"{prefix}{left}"
    match = _STOCK_CODE_RE.match(cleaned)
    if match:
        prefix, digits = match.group(1), match.group(2)
        if prefix:
            return f"{prefix.upper()}{digits}"
        if digits.startswith(("5", "6", "9")):
            return f"SH{digits}"
        if digits.startswith(("0", "1", "2", "3")):
            return f"SZ{digits}"
        if digits.startswith(("4", "8")):
            return f"BJ{digits}"
        return digits
    return cleaned


def extract_symbol_from_text(text: str) -> str:
    """Extract an inline Xueqiu-style ``$贵州茅台(SH600519)$`` ticker if present."""
    match = _DOLLAR_SYMBOL_RE.search(text or "")
    return normalize_cn_symbol(match.group(1)) if match else ""


def decode_payload_text(payload: str | bytes) -> str:
    """Decode raw bytes with UTF-8 (handling BOM) or return str directly."""
    if isinstance(payload, bytes):
        return payload.decode("utf-8-sig", errors="replace")
    return payload.lstrip("\ufeff")


def load_json_payload(payload: str | bytes | Mapping[str, Any] | list[Any]) -> Any:
    """Parse JSON payload from str/bytes or pass through already-decoded structures."""
    if isinstance(payload, (dict, list)):
        return payload
    if isinstance(payload, Mapping):
        return dict(payload)
    text = decode_payload_text(payload).strip()
    if not text:
        raise ParseError("empty JSON payload")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"invalid JSON payload: {exc}") from exc


@dataclass(frozen=True)
class ChannelEngagement:
    """Normalized engagement counts attached to a :class:`ChannelRecord`."""

    likes: int = 0
    replies: int = 0
    views: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "likes": int(self.likes),
            "replies": int(self.replies),
            "views": int(self.views),
        }


@dataclass(frozen=True)
class ChannelRecord:
    """Canonical structured record emitted by any channel adapter.

    :meth:`to_dict` adheres to the cross-repo schema consumable directly by
    ``stock-research-system``::

        {
            "channel": "xueqiu",
            "symbol": "SH600519",
            "title": "...",
            "summary": "...",
            "publishedAt": "2026-12-06T08:00:00Z",
            "url": "https://xueqiu.com/...",
            "author": "...",
            "engagement": {"likes": 10, "replies": 2, "views": 100},
        }
    """

    channel: str
    title: str
    summary: str = ""
    published_at: str = ""
    url: str = ""
    author: str = ""
    symbol: str = ""
    engagement: ChannelEngagement = field(default_factory=ChannelEngagement)
    raw_sentiment: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def publishedAt(self) -> str:
        """CamelCase alias matching the serialized ``publishedAt`` field."""
        return self.published_at

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "channel": self.channel,
            "symbol": self.symbol,
            "title": self.title,
            "summary": self.summary,
            "publishedAt": self.published_at,
            "url": self.url,
            "author": self.author,
            "engagement": self.engagement.to_dict(),
        }
        if self.raw_sentiment is not None:
            data["rawSentiment"] = self.raw_sentiment
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data


@dataclass(frozen=True)
class ChannelReadiness:
    """Readiness report for a single channel adapter."""

    channel: str
    status: HealthStatus
    detail: str
    requires_auth: bool = False
    auth_configured: bool = False
    env_vars: tuple[str, ...] = ()
    fix: str | None = None
    probe: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "channel": self.channel,
            "status": self.status,
            "detail": self.detail,
            "requires_auth": self.requires_auth,
            "auth_configured": self.auth_configured,
            "env_vars": list(self.env_vars),
        }
        if self.fix:
            payload["fix"] = self.fix
        if self.probe is not None:
            payload["probe"] = dict(self.probe)
        return payload


@dataclass
class ChannelResult:
    """Structured output returned by :meth:`ChannelAdapter.parse_payload` / fetch."""

    channel: str
    action: str
    records: list[ChannelRecord] = field(default_factory=list)
    source_url: str = ""
    status_code: int = 200
    fetched: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "channel": self.channel,
            "action": self.action,
            "count": len(self.records),
            "source_url": self.source_url,
            "status_code": self.status_code,
            "fetched": self.fetched,
            "records": [record.to_dict() for record in self.records],
        }
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        if self.warnings:
            payload["warnings"] = list(self.warnings)
        return payload


class ChannelAdapter(ABC):
    """Abstract base class for site-specific structured adapters."""

    name: str = ""
    label: str = ""
    description: str = ""
    domains: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    requires_auth: bool = False
    auth_env_vars: tuple[str, ...] = ()
    preferred_backends: tuple[str, ...] = ("httpx",)
    probe_url: str = ""

    def default_action(self) -> str:
        """Return the adapter's default action name."""
        if not self.actions:
            raise ConfigError(f"channel {self.name!r} defines no actions")
        return self.actions[0]

    def validate_action(self, action: str | None) -> str:
        """Resolve ``None`` to the default action and reject unknown actions."""
        resolved = (action or "").strip().lower() or self.default_action()
        if resolved not in self.actions:
            supported = ", ".join(self.actions)
            raise ConfigError(
                f"channel {self.name!r} does not support action {resolved!r} "
                f"(supported: {supported})"
            )
        return resolved

    @abstractmethod
    def build_url(self, action: str, **params: Any) -> str:
        """Build the canonical public HTTPS URL for ``action`` and ``params``."""

    def request_headers(
        self,
        action: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Return HTTP headers (including configured auth tokens/cookies if any)."""
        _ = action
        _ = env
        return {
            "Accept": "application/json, text/html, application/xml;q=0.9, */*;q=0.8",
        }

    @abstractmethod
    def parse_payload(
        self,
        payload: str | bytes | Mapping[str, Any] | list[Any],
        *,
        action: str | None = None,
        source_url: str = "",
        **params: Any,
    ) -> ChannelResult:
        """Parse an offline/live raw payload into a :class:`ChannelResult`."""

    def _auth_present(self, env: Mapping[str, str]) -> tuple[bool, list[str]]:
        configured = [var for var in self.auth_env_vars if env.get(var, "").strip()]
        return bool(configured), configured

    def auth_fix_hint(self) -> str:
        """Actionable ``Fix:`` hint when credentials are missing or optional."""
        if not self.auth_env_vars:
            return ""
        names = " / ".join(self.auth_env_vars)
        return f"Fix: 配置环境变量 {names} 以启用 {self.label or self.name} 完整访问权限。"

    def check_readiness(
        self,
        *,
        env: Mapping[str, str] | None = None,
        backends: Mapping[str, bool] | None = None,
        probe_fn: Callable[[str], tuple[bool, str]] | None = None,
    ) -> ChannelReadiness:
        """Inspect backend availability, auth configuration, and optional live probe."""
        resolved_env = os.environ if env is None else env
        auth_ok, configured_vars = self._auth_present(resolved_env)
        backend_map = dict(backends) if backends is not None else {}

        # Core HTTP transport requirement
        has_http = backend_map.get("httpx", True) or backend_map.get("curl_cffi", False)
        if backends is not None and not has_http:
            return ChannelReadiness(
                channel=self.name,
                status="error",
                detail="缺少 HTTP 抓取后端（httpx / curl_cffi 均未安装）",
                requires_auth=self.requires_auth,
                auth_configured=auth_ok,
                env_vars=self.auth_env_vars,
                fix="Fix: pip install 'httpx[http2]>=0.28.1,<1'（或安装 curl_cffi 以启用隐身指纹）。",
            )

        status: HealthStatus = "healthy"
        details: list[str] = []
        hints: list[str] = []

        if self.requires_auth and not auth_ok:
            status = "unconfigured"
            details.append(f"缺少必需凭据（{', '.join(self.auth_env_vars)}）")
            hints.append(self.auth_fix_hint())
        elif self.auth_env_vars:
            if auth_ok:
                details.append(f"已配置凭据（{', '.join(configured_vars)}）")
            else:
                details.append(f"匿名模式可用（配置 {' / '.join(self.auth_env_vars)} 可提升配额）")

        missing_preferred = [
            name
            for name in self.preferred_backends
            if backends is not None and not backend_map.get(name, False)
        ]
        if missing_preferred:
            if status == "healthy":
                status = "degraded"
            details.append(f"建议后端未安装：{', '.join(missing_preferred)}")
            hints.append(
                f"Fix: pip install {' '.join(missing_preferred)} 以提升 {self.name} 通道稳定性。"
            )

        probe_info: dict[str, Any] | None = None
        if probe_fn is not None and self.probe_url:
            try:
                ok, probe_detail = probe_fn(self.probe_url)
            except Exception as exc:
                ok = False
                probe_detail = str(exc) or type(exc).__name__
            probe_info = {"url": self.probe_url, "ok": ok, "detail": probe_detail}
            if not ok:
                status = "error" if status != "unconfigured" else "unconfigured"
                details.append(f"探活失败：{probe_detail}")
                hints.append(
                    f"Fix: 检查网络、代理或 {self.name} 访问凭据后重试（目标 {self.probe_url}）。"
                )
            else:
                details.append(f"探活正常（{probe_detail}）")

        if not details:
            details.append("公开通道就绪")

        return ChannelReadiness(
            channel=self.name,
            status=status,
            detail="；".join(details),
            requires_auth=self.requires_auth,
            auth_configured=auth_ok,
            env_vars=self.auth_env_vars,
            fix=" ".join(h for h in hints if h) or None,
            probe=probe_info,
        )

    def describe(self) -> dict[str, Any]:
        """Return a JSON-serializable metadata summary of this adapter."""
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "domains": list(self.domains),
            "actions": list(self.actions),
            "requires_auth": self.requires_auth,
            "auth_env_vars": list(self.auth_env_vars),
            "preferred_backends": list(self.preferred_backends),
        }


__all__ = [
    "ChannelAdapter",
    "ChannelEngagement",
    "ChannelReadiness",
    "ChannelRecord",
    "ChannelResult",
    "HealthStatus",
    "coerce_int",
    "coerce_optional_float",
    "decode_payload_text",
    "extract_symbol_from_text",
    "load_json_payload",
    "normalize_cn_symbol",
    "normalize_timestamp",
    "strip_html_text",
]
