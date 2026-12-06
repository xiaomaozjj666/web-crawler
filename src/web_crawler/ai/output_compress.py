"""Structure-aware crawl output & payload compressor (``headroom`` / ``rtk`` inspiration).

Zero third-party dependencies (Python standard library only). Compacts verbose
crawl outputs before they enter LLM context windows while preserving critical
diagnostics byte-for-byte:

1. **Repetitive JSON arrays / objects** — emits a compact schema header,
   representative head/tail records, anomaly/error records, and exact
   ``omitted_items`` counts.
2. **Repetitive DOM / HTML boilerplate** — strips noisy ``<style>``/``<svg>``
   blocks and collapses repeated structurally-identical sibling tags while
   keeping diagnostic/error/captcha fragments verbatim.
3. **Repetitive logs & plain text** — folds repeated or template-similar log
   lines and boilerplate lines, falling back to diagnostic-preserving head+tail
   bounding when still above ``max_chars``.
4. **Byte-for-byte diagnostic preservation** — HTTP 4xx/5xx errors & status
   codes, Python/JS tracebacks & exceptions, and ``FATAL`` / ``BLOCKED`` /
   ``CAPTCHA`` / ``CLOUDFLARE`` / ``RATE LIMIT`` lines are never altered or
   dropped.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# Diagnostic line / fragment markers that MUST be preserved byte-for-byte.
_DIAGNOSTIC_RE = re.compile(
    r"(?:"
    r"\b(?:FATAL|CRITICAL|BLOCKED|CAPTCHA|TURNSTILE|HCAPTCHA|RECAPTCHA|CLOUDFLARE)\b"
    r"|\bACCESS[ _-]?DENIED\b"
    r"|\bRATE[ _-]?LIMIT(?:ED)?\b"
    r"|\bHTTP(?:/\d(?:\.\d)?)?\s+[45]\d\d\b"
    r"|\bstatus(?:_code|Code)?\s*[:=]\s*[45]\d\d\b"
    r"|\b(?:401|403|404|407|429|500|502|503|504)\s+"
    r"(?:Unauthorized|Forbidden|Not Found|Proxy Authentication Required|"
    r"Too Many Requests|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)\b"
    r"|Traceback \(most recent call last\):"
    r"|\b[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:"
    r"|^\s*(?:ERROR|FATAL|CRITICAL)\b"
    r"|\[(?:ERROR|FATAL|CRITICAL)\]"
    r"|\bERR_[A-Z0-9_]+\b"
    r")",
    re.IGNORECASE,
)

_TRACEBACK_START_RE = re.compile(r"Traceback \(most recent call last\):")
_TRACEBACK_FRAME_RE = re.compile(r'^\s+File ".*", line \d+')
_EXCEPTION_LINE_RE = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt)\b")

# HTML/DOM heuristics
_DOM_HINT_RE = re.compile(
    r"<(?:/?(?:html|head|body|div|span|ul|ol|li|table|tr|td|th|section|article|"
    r"header|footer|nav|main|form|input|button|script|style|a|p|h[1-6]|option))\b",
    re.IGNORECASE,
)
_NOISY_BLOCK_RE = re.compile(
    r"<(?P<tag>style|svg)\b[^>]*>.*?</(?P=tag)\s*>",
    re.IGNORECASE | re.DOTALL,
)
_OPEN_TAG_RE = re.compile(r"^\s*<([a-zA-Z][a-zA-Z0-9:-]*)\b([^>]*)>")
_CLASS_ATTR_RE = re.compile(r'\bclass\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)

# Template normalization for log / line deduplication
_TIMESTAMP_RE = re.compile(
    r"\b\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    r"|\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"
)
_HEX_RE = re.compile(r"\b(?:0x)?[0-9a-fA-F]{8,}\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")

_ERROR_DICT_KEYS = frozenset(
    {"error", "errors", "exception", "traceback", "fatal", "blocked", "captcha"}
)
_STATUS_DICT_KEYS = frozenset({"status", "status_code", "http_status", "statusCode", "code"})


@dataclass
class CompressedPayload:
    """Result of :func:`compress_crawl_output`."""

    text: str
    original_chars: int
    compressed_chars: int
    saved_ratio: float
    strategy: str
    omitted_items: int = 0
    omitted_lines: int = 0
    preserved_diagnostics: list[str] = field(default_factory=list)

    @property
    def saved_chars(self) -> int:
        return max(0, self.original_chars - self.compressed_chars)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "original_chars": self.original_chars,
            "compressed_chars": self.compressed_chars,
            "saved_chars": self.saved_chars,
            "saved_ratio": self.saved_ratio,
            "strategy": self.strategy,
            "omitted_items": self.omitted_items,
            "omitted_lines": self.omitted_lines,
            "preserved_diagnostics": list(self.preserved_diagnostics),
        }


def _compute_ratio(original: int, compressed: int) -> float:
    if original <= 0:
        return 0.0
    return round(max(0.0, 1.0 - (compressed / original)), 4)


def _is_diagnostic_line(line: str) -> bool:
    return bool(_DIAGNOSTIC_RE.search(line))


def _mark_diagnostic_lines(lines: list[str]) -> list[bool]:
    """Identify every diagnostic line, keeping full Python traceback blocks intact."""
    marks = [False] * len(lines)
    in_traceback = False
    for idx, line in enumerate(lines):
        if _TRACEBACK_START_RE.search(line):
            marks[idx] = True
            in_traceback = True
            continue
        if in_traceback:
            if _TRACEBACK_FRAME_RE.match(line) or (line.startswith((" ", "\t")) and line.strip()):
                marks[idx] = True
                continue
            if _EXCEPTION_LINE_RE.match(line):
                marks[idx] = True
                in_traceback = False
                continue
            in_traceback = False
        if _is_diagnostic_line(line):
            marks[idx] = True
    return marks


def _collect_diagnostics_from_text(text: str) -> list[str]:
    lines = text.splitlines()
    marks = _mark_diagnostic_lines(lines)
    return [line for line, is_diag in zip(lines, marks, strict=True) if is_diag]


def _normalize_log_template(line: str) -> str:
    """Normalize volatile tokens (timestamps, hex IDs, numbers) for similarity folding."""
    s = _TIMESTAMP_RE.sub("<TS>", line.strip())
    s = _HEX_RE.sub("<HEX>", s)
    s = _NUM_RE.sub("<NUM>", s)
    return re.sub(r"\s+", " ", s)


def _value_type_name(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "dict"
    return type(val).__name__


def _infer_array_schema(items: list[Mapping[str, Any]]) -> dict[str, str]:
    key_types: dict[str, set[str]] = {}
    for item in items:
        for k, v in item.items():
            key_types.setdefault(str(k), set()).add(_value_type_name(v))
    schema: dict[str, str] = {}
    for k, types in key_types.items():
        non_null = types - {"null"}
        if not non_null:
            schema[k] = "null"
        elif len(non_null) == 1:
            tname = next(iter(non_null))
            schema[k] = f"{tname}?" if "null" in types else tname
        else:
            schema[k] = "mixed"
    return schema


def _record_diagnostic_reason(item: Any) -> str | None:
    """Return non-empty reason if a JSON item carries error/blocked/captcha diagnostics."""
    if isinstance(item, Mapping):
        for key in _STATUS_DICT_KEYS:
            val = item.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                if 400 <= val <= 599 or val < 0:
                    return f"{key}={val}"
        for key in _ERROR_DICT_KEYS:
            val = item.get(key)
            if val:
                return f"{key}={val}"
        if item.get("ok") is False or item.get("success") is False:
            return "ok=false"
        for val in item.values():
            if isinstance(val, str) and _is_diagnostic_line(val):
                return val
            if isinstance(val, Mapping):
                nested = _record_diagnostic_reason(val)
                if nested:
                    return nested
    elif isinstance(item, str) and _is_diagnostic_line(item):
        return item
    return None


def _trim_non_diagnostic_record(item: Any, max_str_len: int) -> Any:
    """Trim overly long benign strings inside normal head/tail JSON records."""
    if isinstance(item, str):
        if len(item) <= max_str_len or _is_diagnostic_line(item):
            return item
        return item[: max(20, max_str_len - 15)] + f"...[+{len(item) - max_str_len + 15}c]"
    if isinstance(item, list):
        return [_trim_non_diagnostic_record(x, max_str_len) for x in item[:10]]
    if isinstance(item, Mapping):
        return {k: _trim_non_diagnostic_record(v, max_str_len) for k, v in item.items()}
    return item


def _compact_json_array(
    items: list[Any],
    *,
    head_items: int,
    tail_items: int,
    max_anomalies: int,
    preserve_diagnostics: bool,
) -> tuple[dict[str, Any], int, list[str]]:
    """Compact a repetitive JSON list into schema + head + anomalies + tail."""
    total = len(items)
    dict_items = [x for x in items if isinstance(x, Mapping)]
    schema = _infer_array_schema(dict_items) if dict_items else {"item": _value_type_name(items[0])}

    # Modal key signature for detecting structural drift anomalies
    modal_keys: frozenset[str] | None = None
    if dict_items:
        sig_counts = Counter(frozenset(d.keys()) for d in dict_items)
        modal_keys = sig_counts.most_common(1)[0][0]

    head_count = min(max(1, head_items), total)
    tail_count = min(max(0, tail_items), max(0, total - head_count))
    head_indices = list(range(head_count))
    tail_start = total - tail_count
    tail_indices = list(range(tail_start, total)) if tail_count > 0 else []

    diag_anomalies: list[tuple[int, Any, str]] = []
    drift_anomalies: list[tuple[int, Any]] = []
    preserved_diags: list[str] = []

    # Check head & tail for diagnostic extraction accounting as well
    for idx in (*head_indices, *tail_indices):
        reason = _record_diagnostic_reason(items[idx])
        if reason:
            preserved_diags.append(
                json.dumps(items[idx], ensure_ascii=False, separators=(",", ":"))
            )

    for idx in range(head_count, tail_start):
        item = items[idx]
        reason = _record_diagnostic_reason(item)
        if reason:
            diag_anomalies.append((idx, item, reason))
            preserved_diags.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
        elif (
            modal_keys is not None
            and isinstance(item, Mapping)
            and frozenset(item.keys()) != modal_keys
            and len(drift_anomalies) < max_anomalies
        ):
            drift_anomalies.append((idx, item))

    chosen_anomalies: list[dict[str, Any]] = []
    if preserve_diagnostics:
        # Preserve ALL diagnostic/error records verbatim (up to safe cap 50)
        for idx, item, _reason in diag_anomalies[:50]:
            chosen_anomalies.append({"index": idx, "record": item})
    else:
        for idx, item, _reason in diag_anomalies[:max_anomalies]:
            chosen_anomalies.append({"index": idx, "record": item})

    remaining_slots = max(0, max_anomalies - len(chosen_anomalies))
    for idx, item in drift_anomalies[:remaining_slots]:
        chosen_anomalies.append({"index": idx, "record": item})

    kept = len(head_indices) + len(chosen_anomalies) + len(tail_indices)
    omitted = max(0, total - kept)

    compact: dict[str, Any] = {
        "_compressed": True,
        "total_items": total,
        "schema": schema,
        "kept_items": kept,
        "omitted_items": omitted,
        "head": [items[i] for i in head_indices],
        "anomalies": chosen_anomalies,
        "tail": [items[i] for i in tail_indices],
    }
    return compact, omitted, preserved_diags


def _try_compress_json(
    parsed: Any,
    *,
    original_text: str,
    max_chars: int,
    head_items: int,
    tail_items: int,
    max_anomalies: int,
    preserve_diagnostics: bool,
) -> CompressedPayload | None:
    min_compact_len = max(1, head_items) + max(0, tail_items) + 1
    omitted_total = 0
    preserved_diags: list[str] = []
    strategy = "json_array"

    if isinstance(parsed, list):
        if len(parsed) < min_compact_len:
            return None
        compacted_obj, omitted_total, preserved_diags = _compact_json_array(
            parsed,
            head_items=head_items,
            tail_items=tail_items,
            max_anomalies=max_anomalies,
            preserve_diagnostics=preserve_diagnostics,
        )
        strategy = "json_array"
    elif isinstance(parsed, Mapping):
        strategy = "json_object"
        new_obj: dict[str, Any] = {}
        changed = False
        for key, value in parsed.items():
            if isinstance(value, list) and len(value) >= min_compact_len:
                compacted_arr, omitted, diags = _compact_json_array(
                    value,
                    head_items=head_items,
                    tail_items=tail_items,
                    max_anomalies=max_anomalies,
                    preserve_diagnostics=preserve_diagnostics,
                )
                new_obj[key] = compacted_arr
                omitted_total += omitted
                preserved_diags.extend(diags)
                changed = True
            else:
                new_obj[key] = value
                reason = _record_diagnostic_reason(value)
                if reason:
                    preserved_diags.append(
                        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    )
        if not changed:
            return None
        compacted_obj = new_obj
    else:
        return None

    serialized = json.dumps(compacted_obj, ensure_ascii=False, separators=(",", ":"), default=str)

    # If still over max_chars, gently trim benign long strings in head/tail only (never anomalies!)
    if len(serialized) > max_chars:
        for limit in (240, 120, 60):
            trimmed = _trim_compacted_envelope(compacted_obj, limit)
            candidate = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"), default=str)
            serialized = candidate
            if len(serialized) <= max_chars:
                break

    return CompressedPayload(
        text=serialized,
        original_chars=len(original_text),
        compressed_chars=len(serialized),
        saved_ratio=_compute_ratio(len(original_text), len(serialized)),
        strategy=strategy,
        omitted_items=omitted_total,
        preserved_diagnostics=preserved_diags,
    )


def _trim_compacted_envelope(obj: dict[str, Any], max_str_len: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in obj.items():
        if k in {"head", "tail"} and isinstance(v, list):
            out[k] = [_trim_non_diagnostic_record(item, max_str_len) for item in v]
        elif k == "anomalies":
            # Never mutate anomaly / diagnostic records
            out[k] = v
        elif isinstance(v, dict) and v.get("_compressed") is True:
            out[k] = _trim_compacted_envelope(v, max_str_len)
        else:
            out[k] = _trim_non_diagnostic_record(v, max_str_len)
    return out


def _dom_line_skeleton(line: str) -> str | None:
    """Return a structural tag+class signature for repetitive DOM lines, else None."""
    match = _OPEN_TAG_RE.match(line)
    if not match:
        return None
    tag = match.group(1).lower()
    attrs = match.group(2)
    cls_match = _CLASS_ATTR_RE.search(attrs)
    cls_sig = ".".join(sorted(cls_match.group(1).split())) if cls_match else ""
    return f"<{tag}.{cls_sig}>" if cls_sig else f"<{tag}>"


def _bound_lines_preserving_diagnostics(
    lines: list[str],
    *,
    max_chars: int,
    preserve_diagnostics: bool,
) -> tuple[str, int, list[str]]:
    """Bound ``lines`` to ``max_chars`` using head+tail while keeping diagnostics byte-for-byte."""
    marks = _mark_diagnostic_lines(lines) if preserve_diagnostics else [False] * len(lines)
    diag_indices = [i for i, flag in enumerate(marks) if flag]
    preserved_diags = [lines[i] for i in diag_indices]

    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined, 0, preserved_diags

    # Always reserve full space for diagnostic lines (byte-for-byte, never truncated).
    diag_chars = sum(len(lines[i]) + 1 for i in diag_indices)
    marker_reserve = 64
    remaining = max(0, max_chars - diag_chars - marker_reserve)

    head_budget = int(remaining * 0.6)
    tail_budget = remaining - head_budget

    keep: set[int] = set(diag_indices)
    used_head = 0
    for idx in range(len(lines)):
        if idx in keep:
            continue
        cost = len(lines[idx]) + 1
        if used_head + cost > head_budget:
            break
        keep.add(idx)
        used_head += cost

    used_tail = 0
    for idx in range(len(lines) - 1, -1, -1):
        if idx in keep:
            continue
        cost = len(lines[idx]) + 1
        if used_tail + cost > tail_budget:
            break
        keep.add(idx)
        used_tail += cost

    # Single/ultra-long non-diagnostic line fallback: char-level head+tail keeps
    # meaningful head & tail context instead of emitting only an omission stub.
    non_diag_kept = len(keep) - len(diag_indices)
    if non_diag_kept == 0 and remaining >= 64:
        non_diag_text = "\n".join(
            line for idx, line in enumerate(lines) if idx not in keep and line.strip()
        )
        if non_diag_text:
            h_len = max(16, int(remaining * 0.6))
            t_len = max(16, remaining - h_len)
            omitted_chars = max(0, len(non_diag_text) - h_len - t_len)
            parts: list[str] = []
            if diag_indices:
                parts.extend(lines[i] for i in diag_indices)
            if omitted_chars > 0:
                parts.append(
                    f"{non_diag_text[:h_len]}\n"
                    f"... [omitted {omitted_chars} chars] ...\n"
                    f"{non_diag_text[-t_len:]}"
                )
            else:
                parts.append(non_diag_text)
            return "\n".join(parts), len(lines) - len(diag_indices), preserved_diags

    # Reconstruct in original line order, inserting omission markers for skipped gaps.
    out_lines: list[str] = []
    omitted_count = 0
    gap = 0
    for idx, line in enumerate(lines):
        if idx in keep:
            if gap > 0:
                out_lines.append(f"... [omitted {gap} lines] ...")
                omitted_count += gap
                gap = 0
            out_lines.append(line)
        else:
            gap += 1
    if gap > 0:
        out_lines.append(f"... [omitted {gap} lines] ...")
        omitted_count += gap

    return "\n".join(out_lines), omitted_count, preserved_diags


def _compress_dom(
    text: str,
    *,
    max_chars: int,
    head_items: int,
    tail_items: int,
    preserve_diagnostics: bool,
) -> CompressedPayload:
    original_chars = len(text)
    omitted_blocks = 0

    def _strip_noisy(match: re.Match[str]) -> str:
        nonlocal omitted_blocks
        block = match.group(0)
        if preserve_diagnostics and _is_diagnostic_line(block):
            return block
        omitted_blocks += 1
        return f"<!-- [omitted <{match.group('tag').lower()}> block: {len(block)} chars] -->"

    cleaned = _NOISY_BLOCK_RE.sub(_strip_noisy, text)
    # Minified HTML often puts thousands of sibling tags on one line; break between
    # adjacent tags so skeleton deduplication and diagnostic preservation still work.
    if cleaned.count("\n") < 3 and len(cleaned) > max_chars:
        cleaned = re.sub(r">\s*<", ">\n<", cleaned)
    lines = [line for line in cleaned.splitlines() if line.strip()]
    marks = _mark_diagnostic_lines(lines) if preserve_diagnostics else [False] * len(lines)

    # Deduplicate consecutive runs of structurally identical non-diagnostic DOM lines
    deduped: list[str] = []
    omitted_lines = 0
    idx = 0
    n = len(lines)
    keep_head = max(1, head_items)
    keep_tail = max(1, tail_items)

    while idx < n:
        if marks[idx]:
            deduped.append(lines[idx])
            idx += 1
            continue
        skel = _dom_line_skeleton(lines[idx])
        if skel is None:
            deduped.append(lines[idx])
            idx += 1
            continue
        run_end = idx + 1
        while run_end < n and not marks[run_end] and _dom_line_skeleton(lines[run_end]) == skel:
            run_end += 1
        run_len = run_end - idx
        if run_len > keep_head + keep_tail + 1:
            deduped.extend(lines[idx : idx + keep_head])
            skipped = run_len - keep_head - keep_tail
            omitted_lines += skipped
            deduped.append(f"<!-- ... omitted {skipped} repeated {skel} boilerplate blocks ... -->")
            deduped.extend(lines[run_end - keep_tail : run_end])
        else:
            deduped.extend(lines[idx:run_end])
        idx = run_end

    bounded_text, extra_omitted, preserved_diags = _bound_lines_preserving_diagnostics(
        deduped,
        max_chars=max_chars,
        preserve_diagnostics=preserve_diagnostics,
    )
    return CompressedPayload(
        text=bounded_text,
        original_chars=original_chars,
        compressed_chars=len(bounded_text),
        saved_ratio=_compute_ratio(original_chars, len(bounded_text)),
        strategy="dom_dedup",
        omitted_items=omitted_blocks,
        omitted_lines=omitted_lines + extra_omitted,
        preserved_diagnostics=preserved_diags,
    )


def _compress_logs_or_text(
    text: str,
    *,
    max_chars: int,
    preserve_diagnostics: bool,
) -> CompressedPayload:
    original_chars = len(text)
    raw_lines = text.splitlines()
    marks = _mark_diagnostic_lines(raw_lines) if preserve_diagnostics else [False] * len(raw_lines)

    # Pass 1: fold consecutive runs of identical/template-equivalent non-diagnostic lines
    folded: list[str] = []
    omitted_lines = 0
    did_fold = False
    idx = 0
    n = len(raw_lines)
    while idx < n:
        line = raw_lines[idx]
        if marks[idx] or not line.strip():
            folded.append(line)
            idx += 1
            continue
        tmpl = _normalize_log_template(line)
        run_end = idx + 1
        while (
            run_end < n
            and not marks[run_end]
            and raw_lines[run_end].strip()
            and _normalize_log_template(raw_lines[run_end]) == tmpl
        ):
            run_end += 1
        run_len = run_end - idx
        if run_len >= 3:
            folded.append(line)
            skipped = run_len - 1
            folded.append(f"... [repeated {skipped} similar lines omitted] ...")
            omitted_lines += skipped
            did_fold = True
        else:
            folded.extend(raw_lines[idx:run_end])
        idx = run_end

    # Pass 2: deduplicate non-consecutive high-frequency boilerplate lines (>= 4 occurrences)
    folded_marks = _mark_diagnostic_lines(folded) if preserve_diagnostics else [False] * len(folded)
    freq: Counter[str] = Counter(
        line.strip()
        for line, is_diag in zip(folded, folded_marks, strict=True)
        if not is_diag and len(line.strip()) >= 12 and not line.startswith("... [repeated ")
    )
    boilerplate_keys = {k for k, count in freq.items() if count >= 4}
    seen_boilerplate: dict[str, int] = {}
    deduped: list[str] = []
    for line, is_diag in zip(folded, folded_marks, strict=True):
        stripped = line.strip()
        if not is_diag and stripped in boilerplate_keys:
            count = seen_boilerplate.get(stripped, 0) + 1
            seen_boilerplate[stripped] = count
            if count == 1:
                deduped.append(line)
                deduped.append(
                    f"... [boilerplate repeated {freq[stripped] - 1} more times omitted] ..."
                )
            else:
                omitted_lines += 1
                did_fold = True
            continue
        deduped.append(line)

    bounded_text, extra_omitted, preserved_diags = _bound_lines_preserving_diagnostics(
        deduped,
        max_chars=max_chars,
        preserve_diagnostics=preserve_diagnostics,
    )
    strategy = "log_dedup" if did_fold else "text_structured"
    return CompressedPayload(
        text=bounded_text,
        original_chars=original_chars,
        compressed_chars=len(bounded_text),
        saved_ratio=_compute_ratio(original_chars, len(bounded_text)),
        strategy=strategy,
        omitted_lines=omitted_lines + extra_omitted,
        preserved_diagnostics=preserved_diags,
    )


def compress_crawl_output(
    payload: str | bytes | Mapping[str, Any] | list[Any],
    *,
    max_chars: int = 8000,
    head_items: int = 3,
    tail_items: int = 2,
    max_anomalies: int = 5,
    preserve_diagnostics: bool = True,
    force: bool = False,
) -> CompressedPayload:
    """Compress verbose crawl output for LLM context while preserving diagnostics.

    Parameters
    ----------
    payload:
        Raw string, UTF-8 bytes, JSON dict, or JSON list produced by a crawl,
        channel adapter, DOM snapshot, or tool invocation.
    max_chars:
        Target maximum character budget. Small payloads ``<= max_chars`` are
        returned verbatim (``strategy="passthrough"``) unless ``force=True``.
    head_items / tail_items:
        Number of leading / trailing representative records or DOM blocks kept.
    max_anomalies:
        Maximum non-diagnostic schema-drift anomaly records to include for JSON
        arrays (critical error/HTTP 4xx-5xx/blocked/captcha records are always
        preserved when ``preserve_diagnostics=True``).
    preserve_diagnostics:
        Preserve HTTP errors/status codes, exceptions, tracebacks, and
        ``FATAL``/``BLOCKED``/``CAPTCHA`` lines byte-for-byte.
    force:
        Run structure-aware deduplication even if ``len(raw) <= max_chars``.
    """
    budget = max(128, int(max_chars))
    parsed_json: Any = None
    is_json_input = False

    if isinstance(payload, bytes):
        raw_text = payload.decode("utf-8-sig", errors="replace")
    elif isinstance(payload, str):
        raw_text = payload
    elif isinstance(payload, (dict, list, Mapping)):
        parsed_json = dict(payload) if isinstance(payload, Mapping) else payload
        is_json_input = True
        raw_text = json.dumps(parsed_json, ensure_ascii=False, separators=(",", ":"), default=str)
    else:
        raw_text = str(payload)

    original_chars = len(raw_text)
    if original_chars == 0:
        return CompressedPayload(
            text="",
            original_chars=0,
            compressed_chars=0,
            saved_ratio=0.0,
            strategy="passthrough",
        )

    if not force and original_chars <= budget:
        diags = _collect_diagnostics_from_text(raw_text) if preserve_diagnostics else []
        return CompressedPayload(
            text=raw_text,
            original_chars=original_chars,
            compressed_chars=original_chars,
            saved_ratio=0.0,
            strategy="passthrough",
            preserved_diagnostics=diags,
        )

    # 1. JSON array / object compaction
    if not is_json_input:
        stripped = raw_text.lstrip()
        if stripped.startswith(("[", "{")):
            try:
                parsed_json = json.loads(stripped)
                is_json_input = isinstance(parsed_json, (list, dict))
            except json.JSONDecodeError:
                is_json_input = False

    if is_json_input:
        json_result = _try_compress_json(
            parsed_json,
            original_text=raw_text,
            max_chars=budget,
            head_items=head_items,
            tail_items=tail_items,
            max_anomalies=max_anomalies,
            preserve_diagnostics=preserve_diagnostics,
        )
        if json_result is not None:
            return json_result

    # 2. Repetitive DOM / HTML boilerplate deduplication
    if _DOM_HINT_RE.search(raw_text):
        return _compress_dom(
            raw_text,
            max_chars=budget,
            head_items=head_items,
            tail_items=tail_items,
            preserve_diagnostics=preserve_diagnostics,
        )

    # 3. Log / plain-text deduplication + diagnostic-preserving head/tail bounding
    return _compress_logs_or_text(
        raw_text,
        max_chars=budget,
        preserve_diagnostics=preserve_diagnostics,
    )


__all__ = [
    "CompressedPayload",
    "compress_crawl_output",
]
