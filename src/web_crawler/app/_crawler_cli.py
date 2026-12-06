"""爬虫的 CLI 参数解析（``build_parser``）。

从 :mod:`app.crawler` 拆出的命令行解析层；``main()`` 入口保留在
``app.crawler`` 本体（``python -m web_crawler.app.crawler`` 用法不变）。

本模块是叶子模块，仅依赖 :mod:`app._crawler_context` 提供的默认值常量与
包级 ``__version__``（``-V/--version`` 版本标志），不导入 ``app.crawler``。
"""

from __future__ import annotations

import argparse
import os
import re

from web_crawler import __version__
from web_crawler._cli import add_output_arguments
from web_crawler.app._crawler_context import (
    DEFAULT_USER_AGENT,
    DEFAULT_WORKERS,
    MAX_RENDER_WORKERS,
    MAX_WORKERS,
)


def _positive_int(value: str) -> int:
    """argparse 类型：>=1 的整数。非法时给中文提示并以退出码 2 结束，不甩 traceback。"""
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需要整数，收到 {value!r}") from exc
    if number < 1:
        raise argparse.ArgumentTypeError(f"需要 >= 1 的整数，收到 {number}")
    return number


def _worker_count(value: str) -> int:
    """argparse 类型：1..MAX_WORKERS 的整数（线程/连接池/浏览器进程随其线性增长）。"""
    number = _positive_int(value)
    if number > MAX_WORKERS:
        raise argparse.ArgumentTypeError(
            f"并发数上限为 {MAX_WORKERS}，收到 {number}（每个 worker 一条连接池；"
            "--render-js 还会各起一个 Chromium）"
        )
    return number


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需要整数，收到 {value!r}") from exc
    if number < 0:
        raise argparse.ArgumentTypeError(f"需要 >= 0 的整数，收到 {number}")
    return number


def _non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需要数字，收到 {value!r}") from exc
    if number < 0:
        raise argparse.ArgumentTypeError(f"需要 >= 0 的数字，收到 {number}")
    return number


def _regex_arg(value: str) -> str:
    """argparse 类型：可编译的正则。坏正则在解析期报错，而不是下载阶段抛 traceback。"""
    try:
        re.compile(value)
    except re.error as exc:
        raise argparse.ArgumentTypeError(f"无效的正则表达式 {value!r}：{exc}") from exc
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download resources referenced by web pages.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --url https://example.com
  %(prog)s --url https://example.com --workers 16 --include-css-urls
  %(prog)s --url https://example.com --sitemap --same-domain --max-pages 50
  %(prog)s --load-config my_project.json
  %(prog)s --url https://example.com --save-config my_project.json
  %(prog)s --verify-offline ./crawler_output --json
  %(prog)s channels list --json
  %(prog)s doctor --json
        """,
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"web-crawler {__version__}",
        help="Show version and exit.",
    )
    parser.add_argument("--url", help="Start page URL.")
    parser.add_argument(
        "--verify-offline",
        metavar="DIRECTORY",
        help="Check static references in an exported offline package.",
    )
    parser.add_argument(
        "--out", default=os.path.join(os.getcwd(), "crawler_output"), help="Output directory."
    )
    parser.add_argument(
        "--same-domain", action="store_true", help="Only scan/download same-domain URLs."
    )
    parser.add_argument(
        "--crawl-pages",
        action="store_true",
        help="Follow same-domain page links (non-HTML responses such as PDF/CSV/ZIP are skipped).",
    )
    parser.add_argument("--max-pages", type=_positive_int, default=1, help="Maximum pages to scan.")
    parser.add_argument(
        "--max-resources",
        type=_non_negative_int,
        default=0,
        help="Cap total resources before download; 0 disables.",
    )
    parser.add_argument(
        "--include-css-urls",
        action="store_true",
        help="Download CSS url(...) and @import resources.",
    )
    parser.add_argument(
        "--rewrite-html",
        action="store_true",
        help="Write offline HTML with downloaded absolute URLs rewritten.",
    )
    parser.add_argument(
        "--strip-overlays",
        action="store_true",
        help="Remove overlay/popup/paywall elements from saved HTML (use with --rewrite-html).",
    )
    parser.add_argument(
        "--decrypt",
        action="store_true",
        help="Decrypt AES-128 encrypted m3u8 segments (requires pycryptodome).",
    )
    parser.add_argument(
        "--video-mode",
        action="store_true",
        help="Also write video_manifest files for video/playlist/subtitle/poster resources.",
    )
    parser.add_argument(
        "--video-only",
        action="store_true",
        help="Only list/download video/playlist/subtitle/poster resources.",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Only list discovered resources in manifests; do not download resource files.",
    )
    parser.add_argument(
        "--expand-playlists",
        action="store_true",
        help="Expand unencrypted m3u8/mpd playlists into nested media entries.",
    )
    parser.add_argument(
        "--respect-robots", action="store_true", help="Respect robots.txt crawl rules."
    )
    parser.add_argument(
        "--timeout", type=_positive_int, default=20, help="Request timeout in seconds."
    )
    parser.add_argument(
        "--retries",
        type=_non_negative_int,
        default=1,
        help="Retries per URL after a failed request.",
    )
    parser.add_argument(
        "--delay",
        type=_non_negative_float,
        default=0.5,
        help="Delay between requests (per-domain adaptive).",
    )
    parser.add_argument(
        "--workers",
        type=_worker_count,
        default=DEFAULT_WORKERS,
        help=(
            f"Concurrent page-scan/download threads (1-{MAX_WORKERS}). "
            "Each thread keeps its own connection pool; --render-js starts one "
            f"Chromium per worker (page scan capped at {MAX_RENDER_WORKERS})."
        ),
    )
    parser.add_argument(
        "--max-bytes",
        type=_non_negative_int,
        default=0,
        help="Skip files larger than this many bytes; 0 disables.",
    )
    parser.add_argument("--encoding", help="Force text decoding, e.g. utf-8 or gbk.")
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT, help="HTTP User-Agent header.")
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        help="Extra request header, e.g. 'Cookie: name=value' (repeatable).",
    )
    parser.add_argument(
        "--block-keyword",
        action="append",
        default=[],
        help="Skip URLs containing this keyword/domain (repeatable).",
    )
    parser.add_argument(
        "--include-pattern", type=_regex_arg, help="Only download URLs matching this regex pattern."
    )
    parser.add_argument(
        "--exclude-pattern", type=_regex_arg, help="Skip URLs matching this regex pattern."
    )
    parser.add_argument("--proxy", help="HTTP/HTTPS proxy address, e.g. http://127.0.0.1:7890")
    parser.add_argument(
        "--stealth",
        action="store_true",
        help="Use the library's curl_cffi TLS-fingerprint fetcher (browser JA3/JA4 "
        "impersonation) for page HTML and non-resumable fetches. Defeats fingerprint "
        "blocking that plain urllib cannot. Resumable/large downloads keep streaming.",
    )
    parser.add_argument(
        "--impersonate",
        default="chrome131",
        help="Browser fingerprint to impersonate in --stealth mode (default: chrome131). "
        "See curl_cffi BrowserType for the full list (chrome120, edge101, firefox135, ...).",
    )
    parser.add_argument(
        "--render-js",
        action="store_true",
        help="Render pages with headless Chromium (library DynamicFetcher) before "
        "parsing, for JS-heavy single-page sites or bot-managed pages that reject "
        "plain HTTP. Falls back to plain HTTP when rendering fails. Page scanning "
        "only; resource downloads stay on the streaming path. Requires [all] extra.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume interrupted downloads using .part files and HTTP Range.",
    )
    parser.add_argument(
        "--organize", action="store_true", help="Save resources into category/page-title folders."
    )
    parser.add_argument(
        "--dedup", action="store_true", help="Skip downloading files with identical SHA256 content."
    )
    parser.add_argument(
        "--sitemap", action="store_true", help="Discover pages from /sitemap.xml before crawling."
    )
    parser.add_argument(
        "--download-linked-data",
        action="store_true",
        help="Treat <a href> links to data files (.csv/.xlsx/.json/.parquet/.db ...) as "
        "downloadable resources (they are not scanned as HTML pages). "
        "Off by default to avoid mass-downloading ordinary links.",
    )
    parser.add_argument(
        "--smart-extract", action="store_true", help="Extract structured data from scanned pages."
    )
    parser.add_argument(
        "--resume-crawl", action="store_true", help="Resume interrupted crawl from saved state."
    )
    parser.add_argument(
        "--cache",
        action="store_true",
        help="Revalidate instead of re-downloading: send If-None-Match/If-Modified-Since "
        "from <out>/.cache/validators.json and reuse the previous artifact on HTTP 304. "
        "Off by default.",
    )
    parser.add_argument(
        "--extract-text",
        action="store_true",
        help="Extract readable article text from saved HTML pages.",
    )
    parser.add_argument(
        "--extract-markdown",
        dest="extract_markdown",
        action="store_true",
        help="Extract structured Markdown (headings/lists/links/tables/code) into extracted_markdown/.",
    )
    parser.add_argument(
        "--fit-markdown",
        dest="fit_markdown",
        action="store_true",
        help=(
            "Prune noisy/high-link-density boilerplate blocks (PruningContentFilter) when "
            "extracting Markdown into extracted_markdown/."
        ),
    )
    parser.add_argument(
        "--markdown-citations",
        dest="markdown_citations",
        action="store_true",
        help=(
            "Convert inline Markdown links into deduplicated reference citations ([label][N] "
            "+ [N]: url) when extracting Markdown."
        ),
    )
    parser.add_argument("--rules", help="Apply a JSON field rule file to each scanned page.")
    parser.add_argument(
        "--sample", help="Validate rules on a local HTML file. --url labels the result if supplied."
    )
    parser.add_argument("--save-config", help="Save crawl configuration to a JSON file and exit.")
    parser.add_argument("--load-config", help="Load crawl configuration from a JSON file.")
    add_output_arguments(parser)
    return parser
