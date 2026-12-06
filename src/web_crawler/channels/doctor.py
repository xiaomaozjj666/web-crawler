"""Channel & runtime health diagnostics (``web-crawler doctor`` / ``channels doctor``).

Inspired by Agent-Reach's doctor workflow: inspects installed backends
(``httpx``, ``curl_cffi``, ``playwright``, ``lxml``, ``bs4``), proxy & runtime
environment readiness, per-channel auth cookie/token configuration, and
optional connectivity probes — returning structured ``healthy`` / ``degraded``
/ ``unconfigured`` / ``error`` statuses with actionable ``Fix:`` hints and
JSON serialization.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import platform
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from .._ssrf import validate_url_host
from .base import ChannelReadiness, HealthStatus
from .registry import ChannelRegistry, _default_safe_fetch, get_default_registry

FindSpecFn = Callable[[str], object | None]
GetVersionFn = Callable[[str], str | None]
ProbeFn = Callable[[str], tuple[bool, str]]

_VALID_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks4a", "socks5", "socks5h"})
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)

# (import_name, dist_names, required, missing_detail, fix_hint)
_BACKEND_SPECS: tuple[tuple[str, tuple[str, ...], bool, str, str], ...] = (
    (
        "httpx",
        ("httpx",),
        True,
        "核心 HTTP 抓取后端缺失",
        "Fix: pip install 'httpx[http2]>=0.28.1,<1'",
    ),
    (
        "curl_cffi",
        ("curl_cffi", "curl-cffi"),
        False,
        "未安装，TLS 指纹伪装抓取不可用（回退到 httpx）",
        "Fix: pip install 'curl_cffi>=0.9,<1'",
    ),
    (
        "playwright",
        ("playwright",),
        False,
        "未安装，JS 动态渲染抓取不可用",
        "Fix: pip install 'playwright>=1.60.0,<2' && python -m playwright install chromium",
    ),
    (
        "lxml",
        ("lxml",),
        True,
        "核心 HTML/XML 解析后端缺失",
        "Fix: pip install 'lxml>=5.2,<7'",
    ),
    (
        "bs4",
        ("beautifulsoup4", "bs4"),
        True,
        "核心 BeautifulSoup 解析后端缺失",
        "Fix: pip install 'beautifulsoup4>=4.12,<5'",
    ),
)


def _default_get_version(dist_name: str) -> str | None:
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None
    except Exception:  # pragma: no cover - defensive
        return None


def _redact_proxy_url(raw: str) -> str:
    """Redact credentials in proxy URLs (``user:pass@host`` -> ``***@host``)."""
    scheme, sep, rest = raw.partition("://")
    if not sep or "@" not in rest:
        return raw
    return f"{scheme}://***@{rest.rsplit('@', 1)[1]}"


def _default_probe(url: str, *, timeout: int = 8) -> tuple[bool, str]:
    """SSRF-guarded lightweight connectivity probe for a channel endpoint."""
    try:
        validate_url_host(url, resolve=True)
        _data, status_code = _default_safe_fetch(
            url,
            headers={"Accept": "*/*"},
            timeout=timeout,
            retries=0,
        )
        if 200 <= status_code < 400:
            return True, f"HTTP {status_code}"
        return False, f"HTTP {status_code}"
    except Exception as exc:
        return False, str(exc) or type(exc).__name__


@dataclass(frozen=True)
class BackendStatus:
    """Availability report for one Python backend dependency."""

    name: str
    installed: bool
    version: str | None
    required: bool
    status: HealthStatus
    detail: str
    fix: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "installed": self.installed,
            "version": self.version,
            "required": self.required,
            "status": self.status,
            "detail": self.detail,
        }
        if self.fix:
            payload["fix"] = self.fix
        return payload


@dataclass(frozen=True)
class EnvironmentCheck:
    """Single runtime / proxy / security environment diagnostic."""

    name: str
    status: HealthStatus
    detail: str
    fix: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
        }
        if self.fix:
            payload["fix"] = self.fix
        return payload


@dataclass
class ChannelDoctorReport:
    """Aggregated channel + runtime diagnostics report."""

    status: HealthStatus
    backends: list[BackendStatus] = field(default_factory=list)
    environment: list[EnvironmentCheck] = field(default_factory=list)
    channels: list[ChannelReadiness] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)
    hints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "command": "web-crawler doctor",
            "status": self.status,
            "summary": dict(self.summary),
            "backends": [item.to_dict() for item in self.backends],
            "environment": [item.to_dict() for item in self.environment],
            "channels": [item.to_dict() for item in self.channels],
            "hints": list(self.hints),
        }

    def format_text(self) -> str:
        """Render a concise, human-readable diagnostic report with ``Fix:`` lines."""
        lines: list[str] = [f"web-crawler channel doctor — overall: [{self.status}]", ""]
        lines.append("Backends:")
        for b in self.backends:
            ver = f" ({b.version})" if b.version else ""
            lines.append(f"  [{b.status:12s}] {b.name:12s}{ver} — {b.detail}")
            if b.fix:
                lines.append(f"                 {b.fix}")
        lines.append("")
        lines.append("Environment:")
        for env_item in self.environment:
            lines.append(f"  [{env_item.status:12s}] {env_item.name:12s} — {env_item.detail}")
            if env_item.fix:
                lines.append(f"                 {env_item.fix}")
        lines.append("")
        lines.append("Channels:")
        for ch in self.channels:
            auth_tag = (
                "auth=ok"
                if ch.auth_configured
                else ("auth=required" if ch.requires_auth else "auth=optional")
            )
            lines.append(f"  [{ch.status:12s}] {ch.channel:14s} ({auth_tag}) — {ch.detail}")
            if ch.fix:
                lines.append(f"                 {ch.fix}")
        if self.hints:
            lines.append("")
            lines.append("Actionable Fixes:")
            for hint in self.hints:
                lines.append(f"  - {hint}")
        return "\n".join(lines)


def inspect_backends(
    *,
    find_spec: FindSpecFn | None = None,
    get_version: GetVersionFn | None = None,
) -> list[BackendStatus]:
    """Inspect core and optional crawling backends without importing heavy packages."""
    spec_fn = importlib.util.find_spec if find_spec is None else find_spec
    ver_fn = _default_get_version if get_version is None else get_version
    results: list[BackendStatus] = []
    for import_name, dist_names, required, missing_detail, fix_hint in _BACKEND_SPECS:
        installed = spec_fn(import_name) is not None
        if not installed:
            results.append(
                BackendStatus(
                    name=import_name,
                    installed=False,
                    version=None,
                    required=required,
                    status="error" if required else "degraded",
                    detail=missing_detail,
                    fix=fix_hint,
                )
            )
            continue
        version: str | None = None
        for dist_name in dist_names:
            version = ver_fn(dist_name)
            if version:
                break
        results.append(
            BackendStatus(
                name=import_name,
                installed=True,
                version=version or "installed",
                required=required,
                status="healthy",
                detail=f"已安装（{version or 'installed'}）",
            )
        )
    return results


def inspect_environment(
    *,
    env: Mapping[str, str] | None = None,
) -> list[EnvironmentCheck]:
    """Inspect Python runtime, proxy configuration, and SSRF power-mode flags."""
    resolved_env = os.environ if env is None else env
    checks: list[EnvironmentCheck] = [
        EnvironmentCheck(
            name="python",
            status="healthy",
            detail=f"Python {platform.python_version()}",
        )
    ]

    # Proxy configuration validation (redacting credentials)
    configured_proxies: dict[str, str] = {}
    for key in _PROXY_ENV_KEYS:
        val = resolved_env.get(key, "").strip()
        if val:
            configured_proxies[key] = val

    if not configured_proxies:
        checks.append(
            EnvironmentCheck(
                name="proxy",
                status="healthy",
                detail="未配置代理（直连模式）",
            )
        )
    else:
        bad_entries: list[str] = []
        good_entries: list[str] = []
        for key, raw_url in configured_proxies.items():
            parsed = urlparse(raw_url)
            if parsed.scheme.lower() not in _VALID_PROXY_SCHEMES or not parsed.hostname:
                bad_entries.append(f"{key}={_redact_proxy_url(raw_url)}")
            else:
                good_entries.append(f"{key}={_redact_proxy_url(raw_url)}")
        if bad_entries:
            checks.append(
                EnvironmentCheck(
                    name="proxy",
                    status="error",
                    detail=f"代理环境变量格式无效：{', '.join(bad_entries)}",
                    fix=(
                        "Fix: 将代理变量修正为合法 URL（如 http://127.0.0.1:7890 或 "
                        "socks5://127.0.0.1:1080），或取消无效变量。"
                    ),
                )
            )
        else:
            checks.append(
                EnvironmentCheck(
                    name="proxy",
                    status="healthy",
                    detail=f"已配置代理：{', '.join(good_entries)}",
                )
            )

    # SSRF guard / power-mode check
    power_mode_raw = resolved_env.get("WEB_CRAWLER_POWER_MODE", "").strip().lower()
    if power_mode_raw in {"1", "true", "yes"}:
        checks.append(
            EnvironmentCheck(
                name="ssrf_guard",
                status="degraded",
                detail="WEB_CRAWLER_POWER_MODE 已开启（跳过私网/环回 host 校验）",
                fix="Fix: 共享或生产环境请取消设置 WEB_CRAWLER_POWER_MODE 以恢复 SSRF 防护。",
            )
        )
    else:
        checks.append(
            EnvironmentCheck(
                name="ssrf_guard",
                status="healthy",
                detail="SSRF host 守卫已启用",
            )
        )

    return checks


def _aggregate_status(
    backends: Sequence[BackendStatus],
    environment: Sequence[EnvironmentCheck],
    channels: Sequence[ChannelReadiness],
) -> HealthStatus:
    all_statuses: list[HealthStatus] = [
        *(b.status for b in backends),
        *(e.status for e in environment),
        *(c.status for c in channels),
    ]
    if "error" in all_statuses:
        return "error"
    if channels and all(c.status == "unconfigured" for c in channels):
        if not any(
            s == "degraded"
            for s in (*(b.status for b in backends), *(e.status for e in environment))
        ):
            return "unconfigured"
    if "degraded" in all_statuses or "unconfigured" in all_statuses:
        return "degraded"
    return "healthy"


def diagnose_channels(
    *,
    registry: ChannelRegistry | None = None,
    channels: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    probe: bool = False,
    probe_fn: ProbeFn | None = None,
    find_spec: FindSpecFn | None = None,
    get_version: GetVersionFn | None = None,
) -> ChannelDoctorReport:
    """Run full channel + backend + environment diagnostics.

    Parameters
    ----------
    registry:
        Target :class:`ChannelRegistry` (defaults to the global default registry).
    channels:
        Optional subset of channel names to diagnose (validates unknown names).
    env:
        Optional environment mapping (defaults to ``os.environ``).
    probe:
        When ``True``, run live/custom connectivity probes per channel.
    probe_fn:
        Optional injectable ``(url) -> (ok, detail)`` callable for offline tests.
    find_spec / get_version:
        Optional injectable package inspection callbacks for offline tests.
    """
    reg = get_default_registry() if registry is None else registry
    resolved_env = os.environ if env is None else env
    backends = inspect_backends(find_spec=find_spec, get_version=get_version)
    backend_map = {b.name: b.installed for b in backends}
    environment = inspect_environment(env=resolved_env)

    if channels is not None:
        selected_adapters = [reg.get(name) for name in channels]
    else:
        selected_adapters = [reg.get(info["name"]) for info in reg.list_channels()]

    active_probe: ProbeFn | None = None
    if probe:
        active_probe = _default_probe if probe_fn is None else probe_fn

    channel_reports = [
        adapter.check_readiness(
            env=resolved_env,
            backends=backend_map,
            probe_fn=active_probe,
        )
        for adapter in selected_adapters
    ]

    summary: dict[str, int] = {
        "healthy": 0,
        "degraded": 0,
        "unconfigured": 0,
        "error": 0,
    }
    hints: list[str] = []
    seen_hints: set[str] = set()
    pairs: list[tuple[HealthStatus, str | None]] = [
        *((b.status, b.fix) for b in backends),
        *((e.status, e.fix) for e in environment),
        *((c.status, c.fix) for c in channel_reports),
    ]
    for status_val, fix_hint in pairs:
        summary[status_val] += 1
        if fix_hint and fix_hint not in seen_hints:
            seen_hints.add(fix_hint)
            hints.append(fix_hint)

    overall = _aggregate_status(backends, environment, channel_reports)
    return ChannelDoctorReport(
        status=overall,
        backends=backends,
        environment=environment,
        channels=channel_reports,
        summary=summary,
        hints=hints,
    )


__all__ = [
    "BackendStatus",
    "ChannelDoctorReport",
    "EnvironmentCheck",
    "diagnose_channels",
    "inspect_backends",
    "inspect_environment",
]
