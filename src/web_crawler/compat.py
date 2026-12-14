"""可选依赖探测。

Scrapling 风格架构：核心解析器与自适应引擎只依赖 Python 标准库加
``lxml``/``cssselect``（必装项）。重型能力（TLS 指纹隐身抓取、JavaScript
渲染）由可选的第三方包支撑，缺失时优雅降级。

探测采用 :func:`importlib.util.find_spec` 仅检查顶层包是否存在，不在导入
``compat`` 时急切加载 ``curl_cffi`` / ``playwright`` / ``camoufox`` 等重型
依赖，确保 ``from web_crawler import Fetcher`` 保持轻量且不触发未用后端的
导入期副作用。
"""

from __future__ import annotations

import importlib.util
import sys


def _has_package(name: str) -> bool:
    """无副作用探测顶层包 ``name`` 是否可导入（不执行包初始化代码）。"""
    if name in sys.modules:
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


HAS_CURL_CFFI: bool = _has_package("curl_cffi")
HAS_PLAYWRIGHT: bool = _has_package("playwright")
HAS_HTTPX: bool = _has_package("httpx")
HAS_CAMOUFOX: bool = _has_package("camoufox")


def require_curl_cffi() -> None:
    """``curl_cffi`` 未安装时抛出带安装指引的异常。"""
    if not HAS_CURL_CFFI:
        raise ImportError(
            "curl_cffi is required for stealth HTTP fetching with TLS "
            "fingerprint impersonation. Install it with: pip install curl_cffi"
        )


def require_playwright() -> None:
    """``playwright`` 未安装时抛出带安装指引的异常。"""
    if not HAS_PLAYWRIGHT:
        raise ImportError(
            "playwright is required for JavaScript-rendered fetching. "
            "Install it with: pip install playwright && playwright install chromium"
        )


def require_camoufox() -> None:
    """``camoufox`` 未安装时抛出带安装指引的异常。"""
    if not HAS_CAMOUFOX:
        raise ImportError(
            "camoufox is required for the anti-fingerprint Firefox fetcher. "
            "Install it with: pip install camoufox[geoip] && camoufox fetch"
        )


__all__ = [
    "HAS_CAMOUFOX",
    "HAS_CURL_CFFI",
    "HAS_HTTPX",
    "HAS_PLAYWRIGHT",
    "require_camoufox",
    "require_curl_cffi",
    "require_playwright",
]
