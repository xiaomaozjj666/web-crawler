"""compat 模块可选依赖检测的单元测试。

覆盖 require_curl_cffi / require_playwright / require_camoufox 在依赖
缺失时抛 ImportError 的分支，通过 mock HAS_* 标志实现（测试环境已安装
全部可选依赖，这些分支在真实环境下不会触发）。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import pytest

from web_crawler import compat


def test_require_curl_cffi_passes_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """HAS_CURL_CFFI=True 时不抛异常。"""
    monkeypatch.setattr(compat, "HAS_CURL_CFFI", True)
    compat.require_curl_cffi()  # 不应抛


def test_require_curl_cffi_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """HAS_CURL_CFFI=False 时抛 ImportError。"""
    monkeypatch.setattr(compat, "HAS_CURL_CFFI", False)
    with pytest.raises(ImportError, match="curl_cffi"):
        compat.require_curl_cffi()


def test_require_playwright_passes_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """playwright 可用时 require_playwright 通过。"""
    monkeypatch.setattr(compat, "HAS_PLAYWRIGHT", True)
    compat.require_playwright()


def test_require_playwright_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """playwright 缺失时 require_playwright 抛出异常。"""
    monkeypatch.setattr(compat, "HAS_PLAYWRIGHT", False)
    with pytest.raises(ImportError, match="playwright"):
        compat.require_playwright()


def test_require_camoufox_passes_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """camoufox 可用时 require_camoufox 通过。"""
    monkeypatch.setattr(compat, "HAS_CAMOUFOX", True)
    compat.require_camoufox()


def test_require_camoufox_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """camoufox 缺失时 require_camoufox 抛出异常。"""
    monkeypatch.setattr(compat, "HAS_CAMOUFOX", False)
    with pytest.raises(ImportError, match="camoufox"):
        compat.require_camoufox()


def test_has_package_handles_sys_modules_and_find_spec_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_has_package 正确处理已加载、置空桩、缺失包与 find_spec 异常分支。"""
    assert compat._has_package("sys") is True

    monkeypatch.setitem(sys.modules, "_fake_blocked_pkg", None)
    assert compat._has_package("_fake_blocked_pkg") is False

    assert compat._has_package("_nonexistent_web_crawler_dep_xyz") is False

    def _raise_value_error(_name: str) -> object:
        raise ValueError("broken spec")

    monkeypatch.setattr(importlib.util, "find_spec", _raise_value_error)
    assert compat._has_package("_unloaded_broken_pkg") is False


def test_compat_import_does_not_eagerly_load_optional_deps() -> None:
    """导入 web_crawler.compat 仅用 find_spec 探测，不急切加载重型可选依赖。"""
    code = (
        "import sys\n"
        "import web_crawler.compat\n"
        "loaded = [m for m in ('curl_cffi', 'playwright', 'httpx', 'camoufox') "
        "if m in sys.modules]\n"
        "assert not loaded, f'optional deps eagerly loaded: {loaded}'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
