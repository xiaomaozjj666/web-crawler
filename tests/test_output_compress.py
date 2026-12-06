"""Comprehensive unit & integration tests for ``web_crawler.ai.output_compress``."""

from __future__ import annotations

import json
from typing import Any

import web_crawler
from web_crawler import ai as ai_pkg
from web_crawler.ai.dom_pruner import DomPruner
from web_crawler.ai.extractor import AIExtractor
from web_crawler.ai.llm import LLMResponse
from web_crawler.ai.loop import ContextCompressor
from web_crawler.ai.output_compress import CompressedPayload, compress_crawl_output
from web_crawler.parser.selector import Selector


def test_passthrough_for_empty_and_small_payloads() -> None:
    empty = compress_crawl_output("")
    assert empty.text == ""
    assert empty.original_chars == 0
    assert empty.saved_ratio == 0.0
    assert empty.strategy == "passthrough"

    small = "HTTP 200 OK\nsmall response body"
    res = compress_crawl_output(small, max_chars=500)
    assert res.text == small
    assert res.strategy == "passthrough"
    assert res.saved_chars == 0
    assert res.saved_ratio == 0.0
    d = res.to_dict()
    assert d["strategy"] == "passthrough"
    assert d["original_chars"] == len(small)


def test_json_array_compaction_schema_head_tail_and_anomaly_preservation() -> None:
    items: list[dict[str, Any]] = [
        {"id": i, "title": f"Item number {i}", "status": 200, "url": f"https://example.com/{i}"}
        for i in range(100)
    ]
    # Inject a 429 rate-limit error record, a CAPTCHA blocked record, and a schema-drift record
    items[42] = {
        "id": 42,
        "title": "Blocked page",
        "status": 429,
        "error": "HTTP 429 Too Many Requests: RATE_LIMIT triggered",
        "url": "https://example.com/42",
    }
    items[67] = {
        "id": 67,
        "title": "Challenge",
        "status": 403,
        "message": "BLOCKED by Cloudflare CAPTCHA verification",
        "url": "https://example.com/67",
    }
    items[80] = {
        "id": 80,
        "title": "Extra field record",
        "status": 200,
        "url": "https://example.com/80",
        "unexpected_extra_key": "drift-value",
    }

    res = compress_crawl_output(items, max_chars=2500, head_items=3, tail_items=2, max_anomalies=5)
    assert isinstance(res, CompressedPayload)
    assert res.strategy == "json_array"
    assert res.compressed_chars < res.original_chars
    assert res.saved_ratio > 0.5
    assert res.omitted_items == 100 - (3 + 3 + 2)

    envelope = json.loads(res.text)
    assert envelope["_compressed"] is True
    assert envelope["total_items"] == 100
    assert envelope["omitted_items"] == 92
    assert envelope["schema"]["id"] == "int"
    assert envelope["schema"]["title"] == "str"
    assert len(envelope["head"]) == 3
    assert len(envelope["tail"]) == 2
    assert envelope["head"][0]["id"] == 0
    assert envelope["tail"][-1]["id"] == 99

    # Byte-for-byte preservation of critical HTTP/CAPTCHA/BLOCKED anomaly records
    anomaly_indices = {entry["index"]: entry["record"] for entry in envelope["anomalies"]}
    assert 42 in anomaly_indices
    assert anomaly_indices[42] == items[42]
    assert 67 in anomaly_indices
    assert anomaly_indices[67] == items[67]
    assert 80 in anomaly_indices


def test_json_object_compacts_nested_arrays_and_keeps_top_level_diagnostics() -> None:
    payload = {
        "channel": "xueqiu",
        "diagnostic": "HTTP 503 Service Unavailable on upstream shard-2",
        "records": [{"id": i, "text": "x" * 120, "status": 200} for i in range(80)],
    }
    res = compress_crawl_output(json.dumps(payload), max_chars=1800, head_items=2, tail_items=2)
    assert res.strategy == "json_object"
    assert res.omitted_items == 76
    assert "HTTP 503 Service Unavailable on upstream shard-2" in res.text
    parsed = json.loads(res.text)
    assert parsed["channel"] == "xueqiu"
    assert parsed["records"]["_compressed"] is True
    assert parsed["records"]["omitted_items"] == 76


def test_dom_boilerplate_dedup_and_diagnostic_preservation() -> None:
    style_noise = "<style>" + (".btn { color: red; }\n" * 80) + "</style>"
    svg_noise = "<svg viewBox='0 0 100 100'>" + ("<path d='M0 0 L10 10'/>" * 60) + "</svg>"
    nav_items = "\n".join(
        f'<li class="nav-item"><a href="/p/{i}">Category Link {i}</a></li>' for i in range(60)
    )
    captcha_line = (
        '<div class="challenge">BLOCKED: Please complete Cloudflare CAPTCHA challenge</div>'
    )
    html = f"<html><head>{style_noise}</head><body>{svg_noise}<ul>\n{nav_items}\n</ul>\n{captcha_line}\n</body></html>"

    res = compress_crawl_output(html, max_chars=1600, head_items=2, tail_items=2)
    assert res.strategy == "dom_dedup"
    assert res.compressed_chars < res.original_chars
    assert res.saved_ratio > 0.5
    assert "omitted <style> block" in res.text
    assert "omitted <svg> block" in res.text
    assert "repeated <li.nav-item> boilerplate blocks" in res.text
    # Diagnostic line preserved byte-for-byte!
    assert captcha_line in res.text
    assert any("CAPTCHA" in line for line in res.preserved_diagnostics)


def test_minified_single_line_html_compression() -> None:
    minified = (
        "<html><body>"
        + "".join(f'<div class="card"><span>Item {i}</span></div>' for i in range(150))
        + "<div>FATAL: HTTP 403 Forbidden</div></body></html>"
    )
    res = compress_crawl_output(minified, max_chars=1200)
    assert res.strategy == "dom_dedup"
    assert res.compressed_chars < res.original_chars
    assert "FATAL: HTTP 403 Forbidden" in res.text


def test_log_dedup_preserves_errors_and_multiline_python_traceback_byte_for_byte() -> None:
    repeated_logs = [
        f"2026-12-06 14:00:{i:02d} [INFO] fetched page https://example.com/item/{i} bytes=1024"
        for i in range(55)
    ]
    tb_lines = [
        "Traceback (most recent call last):",
        '  File "/app/crawler.py", line 128, in fetch_page',
        "    resp = client.get(url)",
        "FetchError: HTTP 502 Bad Gateway from upstream",
    ]
    fatal_line = "2026-12-06 14:01:00 [FATAL] session BLOCKED by Turnstile CAPTCHA"
    trailing_logs = [
        f"2026-12-06 14:02:{i:02d} [INFO] retrying worker pool slot {i}" for i in range(25)
    ]
    full_log = "\n".join([*repeated_logs, *tb_lines, fatal_line, *trailing_logs])

    res = compress_crawl_output(full_log, max_chars=900)
    assert res.strategy == "log_dedup"
    assert res.omitted_lines > 50
    assert res.compressed_chars < res.original_chars
    # Full traceback & FATAL/BLOCKED/CAPTCHA line preserved byte-for-byte
    for expected in (*tb_lines, fatal_line):
        assert expected in res.text


def test_single_giant_non_diagnostic_line_head_tail_fallback() -> None:
    giant = "START_MARKER " + ("alpha beta gamma " * 400) + " END_MARKER"
    res = compress_crawl_output(giant, max_chars=400)
    assert res.compressed_chars < res.original_chars
    assert "START_MARKER" in res.text
    assert "END_MARKER" in res.text
    assert "omitted" in res.text


def test_ai_wiring_dom_pruner_extractor_and_context_compressor() -> None:
    # 1. Public & ai package exports
    assert web_crawler.CompressedPayload is CompressedPayload
    assert web_crawler.compress_crawl_output is compress_crawl_output
    assert ai_pkg.CompressedPayload is CompressedPayload
    assert ai_pkg.compress_crawl_output is compress_crawl_output

    # 2. DomPruner preserves CAPTCHA / HTTP 403 diagnostic under tight max_chars
    noisy_tags = "\n".join(
        f'<a class="menu" href="/cat/{i}">Category link item number {i}</a>' for i in range(40)
    )
    html = (
        "<html><body>"
        f"{noisy_tags}"
        '<form id="auth"><input name="sign" value="tok">BLOCKED: HTTP 403 CAPTCHA required</form>'
        "</body></html>"
    )
    pruned = DomPruner(max_chars=500, max_candidates=60).prune(html)
    assert pruned.truncated is True
    assert "<!-- pruned: char-limit -->" in pruned.text
    assert "CAPTCHA" in pruned.text

    # 3. AIExtractor uses structure-aware compression when HTML > max_html_chars
    class _StubProvider:
        model = "stub"

        def __init__(self) -> None:
            self.last_prompt = ""

        def chat(self, messages: Any, **kwargs: Any) -> LLMResponse:
            self.last_prompt = "\n".join(str(m.content) for m in messages)
            return LLMResponse(content='{"price": "span.price"}', model="stub")

    big_html = (
        "<html><body>"
        + "\n".join(f'<li class="row">Row boilerplate text {i}</li>' for i in range(120))
        + '\n<span class="price">$99.00</span></body></html>'
    )
    provider = _StubProvider()
    extractor = AIExtractor(provider=provider, max_html_chars=1200)
    result = extractor.extract(
        Selector(big_html, url="https://example.com"), {"price": "product price"}
    )
    assert result.ok
    assert result.data["price"] == "$99.00"
    # Tail element <span class="price"> survived into prompt instead of being chopped off!
    assert "$99.00" in provider.last_prompt

    # 4. ContextCompressor compacts oversized repetitive history while preserving error entry
    class _SummaryProvider:
        model = "stub"

        def __init__(self) -> None:
            self.seen_body = ""

        def chat(self, messages: Any, **kwargs: Any) -> LLMResponse:
            self.seen_body = str(messages[-1].content)
            return LLMResponse(content="compressed summary", model="stub")

    sp = _SummaryProvider()
    compressor = ContextCompressor(sp, max_history=10, compress_to=2)
    history = [
        {"step": i, "action": "scroll", "reasoning": "scrolling page " + ("x" * 200)}
        for i in range(50)
    ]
    history[25] = {"step": 25, "event": "act_error", "error": "FATAL: HTTP 429 CAPTCHA blocked"}
    new_hist, did_compress = compressor.maybe_compress(history)
    assert did_compress is True
    assert len(new_hist) == 3
    assert '"_compressed":true' in sp.seen_body
    assert "FATAL: HTTP 429 CAPTCHA blocked" in sp.seen_body


def test_output_compress_edge_cases_and_force_mode() -> None:
    # bytes & non-string scalar inputs
    b_res = compress_crawl_output(b"short bytes", max_chars=200)
    assert b_res.text == "short bytes"
    assert compress_crawl_output(12345, max_chars=200).text == "12345"  # type: ignore[arg-type]

    # Diverse JSON value types in schema inference + trimming long benign strings
    diverse_items: list[dict[str, Any]] = [
        {
            "id": i,
            "score": 1.5,
            "active": True,
            "empty": None,
            "tags": ["a", "b"],
            "meta": {"k": "v"},
            "mixed": i if i % 2 == 0 else "str",
            "blob": "benign " * 80,
        }
        for i in range(20)
    ]
    diverse_items[0]["nested_err"] = {"ok": False}
    diverse_items[10] = {
        "id": 10,
        "score": 0.0,
        "active": False,
        "empty": None,
        "tags": [],
        "meta": {"reason": "HTTP 403 Forbidden"},
        "mixed": "err",
        "blob": "FATAL: BLOCKED by WAF",
    }
    res = compress_crawl_output(diverse_items, max_chars=900, head_items=2, tail_items=1)
    env = json.loads(res.text)
    assert env["schema"]["empty"] == "null"
    assert env["schema"]["active"] == "bool"
    assert env["schema"]["score"] == "float"
    assert env["schema"]["tags"] == "list"
    assert env["schema"]["meta"] == "dict"
    assert env["schema"]["mixed"] == "mixed"
    # Anomaly record 10 untouched even while benign head blob was trimmed
    assert env["anomalies"][0]["record"]["blob"] == "FATAL: BLOCKED by WAF"
    assert "...[+" in env["head"][0]["blob"]

    # Small JSON array (too few items to compact) falls back to text bounding
    small_arr = [{"msg": "x" * 300}, {"msg": "y" * 300}]
    fb = compress_crawl_output(small_arr, max_chars=200, head_items=3, tail_items=2)
    assert fb.strategy == "text_structured"

    # JSON object without large list falls back cleanly
    flat_obj = {"a": "x" * 500, "b": "HTTP 500 Internal Server Error"}
    flat_res = compress_crawl_output(flat_obj, max_chars=250)
    assert "HTTP 500 Internal Server Error" in flat_res.text

    # Non-consecutive boilerplate lines (>= 4 occurrences) + preserve_diagnostics=False
    lines: list[str] = []
    for i in range(10):
        lines.append("Copyright 2026 Example Corp All Rights Reserved")
        lines.append(f"Unique article paragraph number {i} with distinct content")
    bp_res = compress_crawl_output("\n".join(lines), max_chars=400, force=True)
    assert "boilerplate repeated" in bp_res.text

    # preserve_diagnostics=False respects max_anomalies cap on JSON errors
    err_items = [{"id": i, "status": 500, "error": f"boom {i}"} for i in range(25)]
    capped = compress_crawl_output(
        err_items,
        max_chars=400,
        head_items=1,
        tail_items=1,
        max_anomalies=2,
        preserve_diagnostics=False,
    )
    assert len(json.loads(capped.text)["anomalies"]) == 2

    # Diagnostic inside <style> block is NOT stripped
    diag_dom = (
        "<style>/* FATAL BLOCKED CAPTCHA */" + ("a{}" * 200) + "</style>\n" + ("<p>hi</p>\n" * 40)
    )
    dom_res = compress_crawl_output(diag_dom, max_chars=500)
    assert "FATAL BLOCKED CAPTCHA" in dom_res.text

    # Malformed JSON starting with '{' gracefully falls back to text/log strategy
    bad_json = "{not valid json\n" + ("repeated line content here\n" * 40) + "ERROR: broken stream"
    bj_res = compress_crawl_output(bad_json, max_chars=300)
    assert "ERROR: broken stream" in bj_res.text

    # Traceback followed by a non-exception line resets traceback state cleanly
    tb_mixed = "\n".join(
        [
            "Traceback (most recent call last):",
            '  File "a.py", line 1, in f',
            "normal non-exception line",
            *(f"info line {i}" for i in range(40)),
        ]
    )
    tb_res = compress_crawl_output(tb_mixed, max_chars=250)
    assert "Traceback (most recent call last):" in tb_res.text
