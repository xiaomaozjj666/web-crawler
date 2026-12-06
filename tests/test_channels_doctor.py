"""Comprehensive offline tests for ``web_crawler.channels.doctor``."""

from __future__ import annotations

import json
import sys
from unittest.mock import patch

import pytest

from web_crawler.app import crawler as app_crawler
from web_crawler.channels import (
    ChannelDoctorReport,
    ChannelRegistry,
    XueqiuAdapter,
    create_default_registry,
    diagnose_channels,
    inspect_backends,
    inspect_environment,
    run_channels_cli,
)
from web_crawler.channels.doctor import _default_probe, _redact_proxy_url


def _all_backends_present(name: str) -> object | None:
    return object()


def _only_core_backends(name: str) -> object | None:
    return object() if name in {"httpx", "lxml", "bs4"} else None


def _missing_httpx(name: str) -> object | None:
    return None if name == "httpx" else object()


def _fake_version(dist: str) -> str | None:
    return {
        "httpx": "0.28.1",
        "curl_cffi": "0.10.0",
        "playwright": "1.60.0",
        "lxml": "5.3.0",
        "beautifulsoup4": "4.12.3",
    }.get(dist)


def test_inspect_backends_all_states() -> None:
    healthy = inspect_backends(find_spec=_all_backends_present, get_version=_fake_version)
    assert [b.name for b in healthy] == ["httpx", "curl_cffi", "playwright", "lxml", "bs4"]
    assert all(b.status == "healthy" and b.installed for b in healthy)

    degraded = inspect_backends(find_spec=_only_core_backends, get_version=_fake_version)
    by_name = {b.name: b for b in degraded}
    assert by_name["httpx"].status == "healthy"
    assert by_name["curl_cffi"].status == "degraded"
    assert by_name["curl_cffi"].fix and by_name["curl_cffi"].fix.startswith("Fix:")
    assert by_name["playwright"].status == "degraded"
    assert by_name["playwright"].fix and "playwright install" in by_name["playwright"].fix

    errored = inspect_backends(find_spec=_missing_httpx, get_version=_fake_version)
    assert next(b for b in errored if b.name == "httpx").status == "error"


def test_inspect_environment_proxy_redaction_validation_and_power_mode() -> None:
    # Direct mode
    clean = inspect_environment(env={})
    by_name = {c.name: c for c in clean}
    assert by_name["python"].status == "healthy"
    assert by_name["proxy"].status == "healthy"
    assert by_name["ssrf_guard"].status == "healthy"

    # Valid proxy with credentials -> redacted
    assert (
        _redact_proxy_url("http://alice:supersecret@127.0.0.1:7890") == "http://***@127.0.0.1:7890"
    )
    proxied = inspect_environment(env={"HTTPS_PROXY": "http://alice:supersecret@127.0.0.1:7890"})
    proxy_check = next(c for c in proxied if c.name == "proxy")
    assert proxy_check.status == "healthy"
    assert "supersecret" not in proxy_check.detail
    assert "***@127.0.0.1:7890" in proxy_check.detail

    # Malformed proxy -> error with Fix hint
    bad_proxy = inspect_environment(env={"HTTP_PROXY": "not-a-proxy-url"})
    bad_check = next(c for c in bad_proxy if c.name == "proxy")
    assert bad_check.status == "error"
    assert bad_check.fix and bad_check.fix.startswith("Fix:")

    # Power mode -> degraded warning with Fix hint
    power = inspect_environment(env={"WEB_CRAWLER_POWER_MODE": "1"})
    ssrf_check = next(c for c in power if c.name == "ssrf_guard")
    assert ssrf_check.status == "degraded"
    assert ssrf_check.fix and "WEB_CRAWLER_POWER_MODE" in ssrf_check.fix


def test_diagnose_channels_healthy_degraded_unconfigured_and_error() -> None:
    reg = create_default_registry()

    # 1. All backends + xueqiu cookie + rss -> healthy
    report_ok = diagnose_channels(
        registry=reg,
        channels=["xueqiu", "announcement", "rss"],
        env={"XUEQIU_COOKIE": "xq_a_token=ok"},
        find_spec=_all_backends_present,
        get_version=_fake_version,
    )
    assert isinstance(report_ok, ChannelDoctorReport)
    assert report_ok.status == "healthy"
    assert report_ok.summary["error"] == 0
    assert report_ok.summary["unconfigured"] == 0

    # 2. Only xueqiu without cookie -> unconfigured with actionable Fix hint
    report_unconf = diagnose_channels(
        registry=reg,
        channels=["xueqiu"],
        env={},
        find_spec=_all_backends_present,
        get_version=_fake_version,
    )
    assert report_unconf.status == "unconfigured"
    assert report_unconf.channels[0].status == "unconfigured"
    assert report_unconf.channels[0].fix and "XUEQIU_COOKIE" in report_unconf.channels[0].fix
    assert any("XUEQIU_COOKIE" in h for h in report_unconf.hints)

    # 3. Missing optional curl_cffi -> degraded
    report_deg = diagnose_channels(
        registry=reg,
        channels=["announcement"],
        env={},
        find_spec=_only_core_backends,
        get_version=_fake_version,
    )
    assert report_deg.status == "degraded"
    assert any("curl_cffi" in h for h in report_deg.hints)

    # 4. Missing required httpx -> error
    report_err = diagnose_channels(
        registry=reg,
        channels=["rss"],
        env={},
        find_spec=_missing_httpx,
        get_version=_fake_version,
    )
    assert report_err.status == "error"

    # 5. All HTTP backends missing in adapter.check_readiness
    xq = XueqiuAdapter()
    readiness = xq.check_readiness(env={}, backends={"httpx": False, "curl_cffi": False})
    assert readiness.status == "error"
    assert readiness.fix and "httpx" in readiness.fix


def test_diagnose_channels_probes_and_text_json_rendering() -> None:
    reg = create_default_registry()

    # Successful probe
    ok_report = diagnose_channels(
        registry=reg,
        channels=["github", "v2ex"],
        env={"GITHUB_TOKEN": "ghp_123"},
        probe=True,
        probe_fn=lambda url: (True, "HTTP 200"),
        find_spec=_all_backends_present,
        get_version=_fake_version,
    )
    assert ok_report.status == "healthy"
    assert all(c.probe is not None and c.probe["ok"] is True for c in ok_report.channels)

    # Failing probe & raising probe
    def failing_probe(url: str) -> tuple[bool, str]:
        if "github" in url:
            return False, "HTTP 403"
        raise TimeoutError("connect timed out")

    fail_report = diagnose_channels(
        registry=reg,
        channels=["github", "v2ex"],
        env={},
        probe=True,
        probe_fn=failing_probe,
        find_spec=_all_backends_present,
        get_version=_fake_version,
    )
    assert fail_report.status == "error"
    assert all(c.status == "error" for c in fail_report.channels)
    rendered = fail_report.format_text()
    assert "overall: [error]" in rendered
    assert "Fix:" in rendered
    payload = fail_report.to_dict()
    assert payload["schema_version"] == 1
    assert payload["command"] == "web-crawler doctor"
    assert len(payload["channels"]) == 2

    # Default probe respects SSRF and handles HTTP status codes
    ok, msg = _default_probe("http://127.0.0.1:8080/health")
    assert ok is False
    assert "unsafe host" in msg or "blocked" in msg

    with (
        patch("web_crawler.channels.doctor.validate_url_host"),
        patch("web_crawler.channels.doctor._default_safe_fetch", return_value=(b"ok", 200)),
    ):
        assert _default_probe("https://example.com/") == (True, "HTTP 200")

    with (
        patch("web_crawler.channels.doctor.validate_url_host"),
        patch("web_crawler.channels.doctor._default_safe_fetch", return_value=(b"err", 503)),
    ):
        assert _default_probe("https://example.com/") == (False, "HTTP 503")


def test_doctor_cli_json_and_strict_exit_codes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    reg: ChannelRegistry = create_default_registry()
    monkeypatch.delenv("XUEQIU_COOKIE", raising=False)
    monkeypatch.delenv("XUEQIU_TOKEN", raising=False)

    # web-crawler doctor --channel rss --json
    code = run_channels_cli(["doctor", "--channel", "rss", "--json"], registry=reg)
    assert code == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    doc = json.loads(out)
    assert doc["command"] == "web-crawler doctor"
    assert len(doc["channels"]) == 1
    assert doc["channels"][0]["channel"] == "rss"

    # --strict returns 1 when xueqiu is unconfigured
    strict_code = run_channels_cli(
        ["channels", "doctor", "--channel", "xueqiu", "--strict", "--json"],
        registry=reg,
    )
    assert strict_code == 1
    strict_doc = json.loads(capsys.readouterr().out)
    assert strict_doc["channels"][0]["status"] == "unconfigured"

    # Top-level app.crawler.main() -> web-crawler doctor --json
    monkeypatch.setattr(sys, "argv", ["web-crawler", "doctor", "--channel", "rss", "--json"])
    with pytest.raises(SystemExit) as excinfo:
        app_crawler.main()
    assert excinfo.value.code == 0
    assert json.loads(capsys.readouterr().out)["channels"][0]["channel"] == "rss"

    # Human text mode & quiet mode & error exit code 1
    assert run_channels_cli(["doctor", "--channel", "rss"], registry=reg) == 0
    assert "web-crawler channel doctor" in capsys.readouterr().out
    assert run_channels_cli(["doctor", "--channel", "rss", "-q"], registry=reg) == 0
    assert capsys.readouterr().out == ""

    monkeypatch.setenv("HTTP_PROXY", "invalid-proxy")
    assert run_channels_cli(["doctor", "--channel", "rss"], registry=reg) == 1
    assert "Fix:" in capsys.readouterr().out
    monkeypatch.delenv("HTTP_PROXY", raising=False)

    # Fallback version when metadata unavailable + default _default_get_version check
    no_ver = inspect_backends(find_spec=_all_backends_present, get_version=lambda _: None)
    assert all(b.version == "installed" for b in no_ver)
    real_backends = inspect_backends()
    assert len(real_backends) == 5
