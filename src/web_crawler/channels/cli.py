"""CLI subcommand handlers for ``web-crawler channels ...`` and ``web-crawler doctor``.

Designed so that existing ``web-crawler --url ...`` invocations are 100%
unaffected: :func:`is_channels_invocation` detects leading ``channels`` /
``doctor`` subcommands (optionally preceded by ``-q``/``--quiet``/``-v``/
``--verbose``/``--json``) and dispatches cleanly while preserving the
``--json`` single-JSON-document stdout contract.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .._cli import (
    add_output_arguments,
    configure_logging,
    emit_error,
    emit_json,
    output_mode,
)
from .doctor import diagnose_channels
from .registry import ChannelRegistry, get_default_registry

_LEADING_OUTPUT_FLAGS = frozenset({"-q", "--quiet", "-v", "--verbose", "--json"})
_SUBCOMMAND_ROOTS = frozenset({"channels", "doctor"})


def is_channels_invocation(argv: Sequence[str]) -> bool:
    """Return True iff ``argv`` targets the ``channels`` or ``doctor`` subcommand."""
    idx = 0
    while idx < len(argv) and argv[idx] in _LEADING_OUTPUT_FLAGS:
        idx += 1
    return idx < len(argv) and argv[idx] in _SUBCOMMAND_ROOTS


def _normalize_output_flags(argv: Sequence[str]) -> list[str]:
    """Allow ``--json``/``-q``/``-v`` both before and after subcommands cleanly."""
    extracted: list[str] = []
    rest: list[str] = []
    for token in argv:
        if token in _LEADING_OUTPUT_FLAGS:
            extracted.append(token)
        else:
            rest.append(token)
    return [*extracted, *rest]


def build_channels_parser() -> argparse.ArgumentParser:
    """Build parser for ``web-crawler channels ...`` and ``web-crawler doctor``."""
    parser = argparse.ArgumentParser(
        prog="web-crawler",
        description="Site-adapter channels registry and channel health diagnostics.",
    )
    add_output_arguments(parser)
    sub = parser.add_subparsers(dest="root_command", required=True)

    # Top-level shortcut: web-crawler doctor
    doctor_p = sub.add_parser(
        "doctor",
        help="Run runtime backend, proxy/env, and per-channel health diagnostics.",
    )
    doctor_p.add_argument(
        "--channel",
        action="append",
        dest="channels",
        default=None,
        help="Restrict diagnostics to specific channel name(s) (repeatable).",
    )
    doctor_p.add_argument(
        "--probe",
        action="store_true",
        help="Perform live HTTP connectivity probes for channels with probe URLs.",
    )
    doctor_p.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero on degraded/unconfigured as well as error.",
    )

    # Nested group: web-crawler channels list|doctor|parse|fetch
    ch_p = sub.add_parser("channels", help="Inspect, diagnose, parse, or fetch site channels.")
    ch_sub = ch_p.add_subparsers(dest="channels_command", required=True)

    ch_sub.add_parser("list", help="List all registered site-adapter channels.")

    ch_doc = ch_sub.add_parser(
        "doctor",
        help="Run channel & backend readiness diagnostics.",
    )
    ch_doc.add_argument(
        "--channel",
        action="append",
        dest="channels",
        default=None,
        help="Restrict diagnostics to specific channel name(s) (repeatable).",
    )
    ch_doc.add_argument(
        "--probe",
        action="store_true",
        help="Perform live HTTP connectivity probes.",
    )
    ch_doc.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero on degraded/unconfigured as well as error.",
    )

    ch_parse = ch_sub.add_parser(
        "parse",
        help="Offline-parse a raw JSON/XML payload file (or '-' for stdin) with a channel adapter.",
    )
    ch_parse.add_argument(
        "channel", help="Channel name (e.g. xueqiu, announcement, v2ex, bilibili, github, rss)."
    )
    ch_parse.add_argument(
        "--input",
        required=True,
        help="Path to raw payload file, or '-' to read from stdin.",
    )
    ch_parse.add_argument("--action", default=None, help="Channel action name (optional).")
    ch_parse.add_argument(
        "--symbol", default="", help="Optional stock symbol context (e.g. SH600519)."
    )
    ch_parse.add_argument("--url", default="", help="Optional source URL metadata.")
    ch_parse.add_argument("--bvid", default="", help="Optional Bilibili BVID context.")

    ch_fetch = ch_sub.add_parser(
        "fetch",
        help="Live-fetch and parse structured records from a channel (SSRF-guarded).",
    )
    ch_fetch.add_argument("channel", help="Channel name.")
    ch_fetch.add_argument("--action", default=None, help="Channel action name (optional).")
    ch_fetch.add_argument("--symbol", default="", help="Stock symbol (xueqiu / announcement).")
    ch_fetch.add_argument("--query", default="", help="Search query.")
    ch_fetch.add_argument("--repo", default="", help="GitHub repo slug (owner/name).")
    ch_fetch.add_argument("--bvid", default="", help="Bilibili BVID.")
    ch_fetch.add_argument("--cid", default="", help="Bilibili CID.")
    ch_fetch.add_argument("--topic-id", default="", help="V2EX topic id.")
    ch_fetch.add_argument("--node", default="", help="V2EX node name.")
    ch_fetch.add_argument("--art-code", default="", help="Announcement art_code.")
    ch_fetch.add_argument("--url", default="", help="Feed/direct URL (e.g. rss).")
    ch_fetch.add_argument("--count", type=int, default=20, help="Item count / page size.")
    ch_fetch.add_argument("--page", type=int, default=1, help="Page number.")
    ch_fetch.add_argument("--timeout", type=int, default=20, help="HTTP timeout in seconds.")

    return parser


def _render_channel_list(channels: list[dict[str, Any]], args: argparse.Namespace) -> int:
    if output_mode(args) == "json":
        emit_json(
            {
                "schema_version": 1,
                "command": "web-crawler channels list",
                "count": len(channels),
                "channels": channels,
            }
        )
        return 0
    if output_mode(args) == "quiet":
        for ch in channels:
            print(ch["name"])
        return 0
    print(f"Registered channels ({len(channels)}):")
    for ch in channels:
        actions = ", ".join(ch["actions"])
        auth = "auth-required" if ch["requires_auth"] else "public"
        print(f"  {ch['name']:14s} [{auth:13s}] actions={actions} — {ch['label']}")
    return 0


def _render_doctor(
    args: argparse.Namespace,
    *,
    registry: ChannelRegistry,
) -> int:
    report = diagnose_channels(
        registry=registry,
        channels=args.channels,
        probe=bool(args.probe),
    )
    if output_mode(args) == "json":
        emit_json(report.to_dict())
    elif output_mode(args) != "quiet":
        print(report.format_text())
    if report.status == "error":
        return 1
    if getattr(args, "strict", False) and report.status != "healthy":
        return 1
    return 0


def _render_result(result_dict: dict[str, Any], args: argparse.Namespace) -> int:
    if output_mode(args) == "json":
        emit_json(result_dict)
        return 0
    if output_mode(args) == "quiet":
        return 0
    print(f"[{result_dict['channel']}:{result_dict['action']}] {result_dict['count']} record(s)")
    for idx, rec in enumerate(result_dict["records"], start=1):
        sym = f" [{rec['symbol']}]" if rec.get("symbol") else ""
        date = f" ({rec['publishedAt']})" if rec.get("publishedAt") else ""
        print(f"  {idx}. {rec['title']}{sym}{date}")
        if rec.get("url"):
            print(f"     {rec['url']}")
    return 0


def run_channels_cli(
    argv: Sequence[str],
    *,
    registry: ChannelRegistry | None = None,
) -> int:
    """Execute ``web-crawler channels ...`` or ``web-crawler doctor ...`` and return exit code."""
    reg = get_default_registry() if registry is None else registry
    normalized = _normalize_output_flags(argv)
    want_json = "--json" in normalized
    parser = build_channels_parser()
    try:
        args = parser.parse_args(normalized)
    except SystemExit as exc:
        if exc.code == 2 and want_json:
            emit_error(
                ValueError("命令行参数无效，请检查 stderr 中的用法提示"),
                argparse.Namespace(json_output=True),
                context="--args",
            )
        return int(exc.code) if isinstance(exc.code, int) else 1

    configure_logging(args)

    try:
        if args.root_command == "doctor":
            return _render_doctor(args, registry=reg)

        subcmd = args.channels_command
        if subcmd == "list":
            return _render_channel_list(reg.list_channels(), args)
        if subcmd == "doctor":
            return _render_doctor(args, registry=reg)
        if subcmd == "parse":
            if args.input == "-":
                raw_payload: str | bytes = sys.stdin.read()
            else:
                path = Path(args.input)
                if not path.is_file():
                    raise ValueError(f"输入文件不存在：{args.input}")
                raw_payload = path.read_bytes()
            extra: dict[str, Any] = {}
            if args.symbol:
                extra["symbol"] = args.symbol
            if args.bvid:
                extra["bvid"] = args.bvid
            result = reg.parse(
                args.channel,
                raw_payload,
                action=args.action,
                source_url=args.url or "",
                **extra,
            )
            return _render_result(result.to_dict(), args)
        if subcmd == "fetch":
            params: dict[str, Any] = {
                "count": args.count,
                "page": args.page,
            }
            for key, attr in (
                ("symbol", "symbol"),
                ("query", "query"),
                ("repo", "repo"),
                ("bvid", "bvid"),
                ("cid", "cid"),
                ("topic_id", "topic_id"),
                ("node", "node"),
                ("art_code", "art_code"),
                ("url", "url"),
            ):
                val = getattr(args, attr, "")
                if val:
                    params[key] = val
            result = reg.fetch(
                args.channel,
                action=args.action,
                timeout=args.timeout,
                **params,
            )
            return _render_result(result.to_dict(), args)
    except Exception as exc:
        emit_error(exc, args, context=f"channels/{args.root_command}")
        return 2 if isinstance(exc, ValueError) else 1
    return 0  # pragma: no cover - argparse enforces required subcommands


__all__ = [
    "build_channels_parser",
    "is_channels_invocation",
    "run_channels_cli",
]
