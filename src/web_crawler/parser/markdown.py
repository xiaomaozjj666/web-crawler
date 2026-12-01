"""结构化 Markdown 提取、内容剪枝过滤（Pruning / BM25）与尾注引用转换。

对标 Crawl4AI 的 ``PruningContentFilterLXML``、``BM25ContentFilter`` 与
``DefaultMarkdownGenerator(citations=True)``，全部零新增依赖（仅使用既有的
``lxml`` 与 Python 标准库），为 LLM 摄取提供高信噪比的 ``fit_markdown`` 与
去重尾注链接：

- :func:`extract_markdown` — 保持 100% 向后兼容的正文 Markdown 提取入口；
- :class:`PruningContentFilter` — 基于文本密度、链接密度惩罚、标签权重与
  CJK 感知词数的确定性 DOM 剪枝（支持 ``dynamic`` / ``fixed`` 两种阈值模式）；
- :class:`BM25ContentFilter` — 纯 Python BM25Okapi（英文词 + CJK 单字/二元组
  分词），按查询词筛选最相关的正文块；
- :class:`MarkdownResult` / :func:`extract_markdown_result` — 统一返回
  ``raw_markdown``、``fit_markdown``、``markdown_with_citations`` 与
  ``references_markdown``，并把行内链接去重折叠为 ``[label][N]`` + ``[N]: url``。
"""

from __future__ import annotations

import copy
import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urljoin

from lxml import etree

from ..exceptions import ConfigError
from .rules import parse_html
from .selector import Selector

__all__ = [
    "BM25ContentFilter",
    "MarkdownResult",
    "PruningContentFilter",
    "convert_links_to_citations",
    "extract_markdown",
    "extract_markdown_result",
    "extract_readable_text",
    "tokenize_text",
]

# 可见文本低于该长度时尝试从内嵌 JSON 状态块兜底提取正文
_EMBEDDED_MIN_VISIBLE = 200
# 单个 script 状态块的读取上限（超长直接跳过，避免解析巨型 blob 拖慢后处理）
_MAX_EMBEDDED_SCRIPT_CHARS = 4 * 1024 * 1024
# 单条候选文本长度区间：太短是配置/标签，太长是代码块或序列化数据
_MIN_EMBEDDED_TEXT = 20
_MAX_EMBEDDED_TEXT = 20000
# 内嵌文本总量上限（防止超长状态块把正文文件撑爆）
_MAX_EMBEDDED_TOTAL = 200 * 1024

# 正文渲染时整棵剪掉的骨架标签：脚本/样式/表单控件，以及页面级导航、
# 页眉页脚、侧栏（boilerplate）。
_STRUCTURE_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "iframe",
        "form",
        "button",
        "select",
        # 文档头不进正文：候选根落到整个文档（页面没有 article/main/body
        # 容器）时避免 <title>/<head> 文案混入正文
        "head",
        "title",
        "meta",
        "link",
    }
)
_FORM_INPUT_TAGS = frozenset({"input", "textarea", "option", "label"})
_CHROME_TAGS = frozenset({"nav", "header", "footer", "aside"})
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "blockquote",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
_SKIP_ALL_TAGS = _STRUCTURE_TAGS | _FORM_INPUT_TAGS | _CHROME_TAGS
_LIST_MD_TAGS = frozenset({"ul", "ol"})
_HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
#: 行内渲染时整棵跳过的标签（脚本/控件/骨架/嵌套列表由块级渲染处理）
_SKIP_INLINE_TAGS = _SKIP_ALL_TAGS | _LIST_MD_TAGS

#: 中日韩表意文字区间（含扩展 A/B、兼容区、全角标点区）。
_CJK_RE = re.compile(
    r"[\u2e80-\u2eff\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    r"\uff00-\uffef\U00020000-\U0002ebef]"
)
#: 全角/CJK 标点：两侧都不补空格（「，。」「（」等）。
_CJK_PUNCT = frozenset("，。、；：！？…—～·「」『』（）【】《》〈〉“”‘’")

# 分词正则：英文/数字词 或 连续 CJK 表意字符段（不含标点）
_TOKEN_SPAN_RE = re.compile(
    r"[A-Za-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef]+"
)

# window.__INITIAL_STATE__ = {...} / window._ROUTER_DATA = {...}; 这类赋值
_STATE_ASSIGNMENT_RE = re.compile(
    r"^\s*(?:window\.|globalThis\.)?[\w.$]+\s*=\s*(\{.*\}|\[.*\])\s*;?\s*$", re.DOTALL
)

# PruningContentFilter 标签权重表
_TAG_WEIGHTS: dict[str, float] = {
    "article": 1.0,
    "main": 1.0,
    "pre": 1.0,
    "code": 0.95,
    "table": 0.95,
    "p": 0.95,
    "blockquote": 0.90,
    "h1": 0.88,
    "h2": 0.86,
    "h3": 0.84,
    "h4": 0.82,
    "h5": 0.80,
    "h6": 0.78,
    "figcaption": 0.75,
    "dd": 0.72,
    "dt": 0.72,
    "li": 0.65,
    "ul": 0.62,
    "ol": 0.62,
    "dl": 0.65,
    "section": 0.58,
    "div": 0.55,
}

# 典型噪音容器 class/id 关键词（按词段边界匹配，避免误伤正文的 "headline"/"readme" 等）
_NOISE_HINT_RE = re.compile(
    r"(?:^|[-_\s])("
    r"related|recommend|recommended|more-posts|read-more|also-read|"
    r"share|sharing|social|follow|subscribe|newsletter|signup|"
    r"sidebar|widget|promo|sponsor|sponsored|advert|advertisement|ads|ad-box|banner|"
    r"breadcrumb|breadcrumbs|pagination|pager|tag-list|tags|tag-cloud|"
    r"author-bio|author-card|comment|comments|cookie|consent|toc|nav|menu|footer"
    r")(?:$|[-_\s])",
    re.IGNORECASE,
)
_CONTENT_HINT_RE = re.compile(
    r"(?:^|[-_\s])(article|content|prose|markdown|post-body|entry-content|doc-content|main)(?:$|[-_\s])",
    re.IGNORECASE,
)

# 行内 Markdown 链接（仅用于纯文本/SSR 兜底剪枝的链接密度估算）
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)]+)\)")


def _extraction_selector(source: str | Selector) -> Selector:
    return parse_html(source) if isinstance(source, str) else source


def _visible_text(selector: Selector) -> str:
    parts = selector.element.xpath(
        ".//text()[not(ancestor::script or ancestor::style or ancestor::template)]",
        smart_strings=False,
    )
    return " ".join(" ".join(parts).split())


def _select_content_root(selector: Selector) -> Any:
    """在候选容器里选正文根节点（article/main/常见容器/body，近峰值取优先）。"""
    candidates: list[Selector] = []
    candidates.extend(selector.css("article"))
    candidates.extend(
        selector.css(
            "main, #content, #article, #main-content, #post-content, "
            ".content, .post-content, .article-content, .entry-content, .main-content"
        )
    )
    body = selector.css_first("body")
    if body is not None:
        candidates.append(body)
    if not candidates:
        candidates.append(selector)

    volumes = [len(_visible_text(node)) for node in candidates]
    peak = max(volumes, default=0)
    threshold = peak * 0.9
    root = candidates[-1]
    for node, volume in zip(candidates, volumes, strict=False):
        if volume >= threshold:
            root = node
            break
    return root.element


def _looks_like_prose(value: str) -> bool:
    """判断 JSON 字符串值像不像正文（而非 URL / 代码 / 配置值）。"""
    lowered = value.lower()
    if lowered.startswith(("http://", "https://", "data:", "/", "./")):
        return False
    if any(marker in value for marker in ("{", "}", "function ", "=>", "<div", "var ")):
        return False
    if len(value.split()) < 4 and not any("\u4e00" <= ch <= "\u9fff" for ch in value):
        return False
    meaningful = sum(
        1
        for ch in value
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff" or ch in " ，。！？、；：,.!?;:'\"（）()"
    )
    return meaningful >= len(value) * 0.7


def _collect_delta_text(node: dict[str, Any], out: list[str], seen: set[str]) -> None:
    """Quill delta（``{"ops":[{"insert":"..."}]}``）按顺序拼接成正文行。"""
    ops = node.get("ops")
    if not isinstance(ops, list):
        return
    parts = [
        str(op.get("insert"))
        for op in ops
        if isinstance(op, dict) and isinstance(op.get("insert"), str)
    ]
    text = "".join(parts)
    if len(text) < _MIN_EMBEDDED_TEXT:
        return
    for line in text.splitlines():
        value = " ".join(line.split())
        if len(value) >= 2 and value not in seen:
            seen.add(value)
            out.append(value)


def _collect_prose(node: object, out: list[str], seen: set[str], depth: int = 0) -> None:
    """递归收集 JSON 树中的正文候选字符串（保持文档顺序，跳过去重）。"""
    if depth > 24:
        return
    if isinstance(node, str):
        value = node.strip()
        if not (_MIN_EMBEDDED_TEXT <= len(value) <= _MAX_EMBEDDED_TEXT):
            return
        if value.startswith(("{", "[")):
            try:
                _collect_prose(json.loads(value), out, seen, depth + 1)
            except (json.JSONDecodeError, ValueError):
                pass
            return
        if value not in seen and _looks_like_prose(value):
            seen.add(value)
            out.append(value)
        return
    if isinstance(node, dict):
        _collect_delta_text(node, out, seen)
        for value in node.values():
            _collect_prose(value, out, seen, depth + 1)
    elif isinstance(node, list):
        if node and all(isinstance(item, dict) and "insert" in item for item in node):
            _collect_delta_text({"ops": node}, out, seen)
        for value in node:
            _collect_prose(value, out, seen, depth + 1)


def _parse_state_blob(raw: str, kind: str) -> object | None:
    """把 script 内容解析成 JSON 对象；不是状态块时返回 None。"""
    stripped = raw.lstrip()
    if "json" in kind or stripped.startswith(("{", "[")):
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            pass
    match = _STATE_ASSIGNMENT_RE.match(raw)
    if match is None:
        return None
    try:
        return json.loads(match.group(1))
    except (json.JSONDecodeError, ValueError):
        return None


def _embedded_json_text(selector: Selector) -> str:
    """从内嵌 JSON 状态块提取正文候选文本。"""
    collected: list[str] = []
    seen: set[str] = set()
    for script in selector.css("script"):
        element = script.element
        if element.get("src"):
            continue
        raw = element.text or ""
        if not raw or len(raw) > _MAX_EMBEDDED_SCRIPT_CHARS:
            continue
        payload = _parse_state_blob(raw, (element.get("type") or "").lower())
        if payload is None:
            continue
        _collect_prose(payload, collected, seen)
        if sum(len(item) for item in collected) >= _MAX_EMBEDDED_TOTAL:
            break
    text = "\n".join(collected)
    return text[:_MAX_EMBEDDED_TOTAL]


def _is_cjk(char: str) -> bool:
    return bool(char) and bool(_CJK_RE.match(char))


def _inline_separator(left: str, right: str) -> str:
    """两个相邻行内文本片段之间是否需要分隔空格。"""
    if not left or not right:
        return ""
    lchar, rchar = left[-1], right[0]
    if lchar.isspace() or rchar.isspace():
        return " "
    if lchar in _CJK_PUNCT or rchar in _CJK_PUNCT:
        return ""
    l_cjk, r_cjk = _is_cjk(lchar), _is_cjk(rchar)
    if l_cjk and r_cjk:
        return ""
    if l_cjk or r_cjk:
        return " "
    return " " if (lchar.isalnum() and rchar.isalnum()) else ""


def _join_inline_parts(parts: list[str]) -> str:
    """按 :func:`_inline_separator` 的规则拼接相邻行内文本片段。"""
    out = ""
    pending_space = False
    for part in parts:
        if not part:
            continue
        if not part.strip():
            pending_space = pending_space or bool(out)
            continue
        if part[:1].isspace():
            pending_space = pending_space or bool(out)
        stripped = part.strip()
        if not out:
            out = stripped
        else:
            separator = " " if pending_space else _inline_separator(out, stripped)
            out += separator + stripped
        pending_space = part[-1:].isspace()
    return out


def _render_blocks(element: Any) -> str:
    """把 DOM 子树渲染成一行一块的正文文本（块级标签换行，行内不打断）。"""
    lines: list[str] = []

    def emit(value: object) -> None:
        text = " ".join(str(value or "").split())
        if text:
            lines.append(text)

    def has_block_child(node: Any) -> bool:
        return any(
            isinstance(child.tag, str) and child.tag.lower() in _BLOCK_TAGS for child in node
        )

    def leaf_text(node: Any) -> str:
        parts: list[str] = []
        if node.text:
            parts.append(node.text)
        for child in node:
            if isinstance(child.tag, str) and child.tag.lower() in _SKIP_ALL_TAGS:
                if child.tail:
                    parts.append(child.tail)
                continue
            parts.append(leaf_text(child))
            if child.tail:
                parts.append(child.tail)
        return _join_inline_parts(parts)

    def emit_pre(node: Any) -> None:
        raw = "".join(node.itertext())
        if not raw:
            return
        raw_lines = [line.rstrip() for line in raw.replace("\r\n", "\n").split("\n")]
        while raw_lines and not raw_lines[0].strip():
            raw_lines.pop(0)
        while raw_lines and not raw_lines[-1].strip():
            raw_lines.pop()
        if raw_lines:
            lines.append("\n".join(raw_lines))

    def emit_row(node: Any) -> None:
        cells: list[str] = []
        for cell in node:
            if not isinstance(cell.tag, str) or cell.tag.lower() not in ("td", "th"):
                continue
            text = " ".join("".join(cell.itertext()).split())
            if text:
                cells.append(text)
        row = " | ".join(cells)
        if row:
            lines.append(row)

    def walk(node: Any) -> None:
        tag = node.tag if isinstance(node.tag, str) else ""
        if not tag:
            return
        lowered = tag.lower()
        if lowered in _SKIP_ALL_TAGS:
            return
        if lowered == "pre":
            emit_pre(node)
            return
        if lowered == "tr":
            emit_row(node)
            return
        if has_block_child(node):
            emit(node.text)
            for child in node:
                walk(child)
                emit(child.tail)
            return
        emit(leaf_text(node))

    walk(element)
    result: list[str] = []
    for line in lines:
        if line and result and result[-1] == line:
            continue
        result.append(line)
    return "\n".join(result)


def _apply_inline_markup(node: Any, lowered: str, inner: str) -> str:
    """给行内元素套上 Markdown 标记（链接/强调/行内代码），其余原样返回。"""
    if lowered == "a":
        href = str(node.get("href") or "").strip()
        return f"[{inner}]({href})" if href and inner else inner
    if lowered in ("strong", "b"):
        return f"**{inner}**" if inner.strip() else inner
    if lowered in ("em", "i"):
        return f"*{inner}*" if inner.strip() else inner
    if lowered == "code":
        return f"`{inner.strip()}`" if inner.strip() else inner
    return inner


def _inline_visible_text(node: Any) -> str:
    """行内元素子树的可见文本（不含骨架/控件标签），用于分隔符边界判定。"""
    pieces: list[str] = [node.text or ""]
    for child in node:
        if isinstance(child.tag, str) and child.tag.lower() not in _SKIP_INLINE_TAGS:
            pieces.append(_inline_visible_text(child))
        pieces.append(child.tail or "")
    return "".join(pieces)


def _join_markdown_parts(parts: list[tuple[str, str]]) -> str:
    """拼接 ``(渲染文本, 可见文本)`` 片段，按可见字符类决定分隔空格。"""
    out = ""
    pending_space = False
    last_visible = ""
    for rendered, visible in parts:
        if not rendered:
            continue
        if not rendered.strip():
            pending_space = pending_space or bool(out)
            continue
        if rendered[:1].isspace():
            pending_space = pending_space or bool(out)
        stripped = rendered.strip()
        visible_edges = visible.strip()
        if not out:
            out = stripped
        else:
            if pending_space:
                separator = " "
            elif visible_edges and last_visible:
                separator = _inline_separator(last_visible, visible_edges[0])
            else:
                separator = _inline_separator(out, stripped)
            out += separator + stripped
        pending_space = rendered[-1:].isspace()
        if visible_edges:
            last_visible = visible_edges[-1]
    return out


def _leaf_markdown(node: Any, *, skip_block_children: bool = False) -> str:
    """叶子子树渲染为行内 Markdown：链接/强调/行内代码带标记，其余纯文本。"""
    parts: list[tuple[str, str]] = []
    if node.text:
        parts.append((node.text, node.text))
    for child in node:
        if not isinstance(child.tag, str):
            text = child.text or ""
            if text:
                parts.append((text, text))
            if child.tail:
                parts.append((child.tail, child.tail))
            continue
        lowered = child.tag.lower()
        if lowered in _SKIP_INLINE_TAGS or (skip_block_children and lowered in _BLOCK_TAGS):
            if child.tail:
                parts.append((child.tail, child.tail))
            continue
        inner = _leaf_markdown(child)
        rendered = _apply_inline_markup(child, lowered, inner)
        if rendered:
            parts.append((rendered, _inline_visible_text(child) or inner))
        if child.tail:
            parts.append((child.tail, child.tail))
    return _join_markdown_parts(parts)


def _render_markdown(element: Any) -> str:
    """把 DOM 子树渲染成 Markdown（标题/列表/链接/表格/代码围栏/引用）。"""
    lines: list[str] = []

    def emit(out: list[str], value: object) -> None:
        text = " ".join(str(value or "").split())
        if text:
            out.append(text)

    def has_block_child(node: Any) -> bool:
        return any(
            isinstance(child.tag, str) and child.tag.lower() in _BLOCK_TAGS for child in node
        )

    def emit_pre(out: list[str], node: Any) -> None:
        raw = "".join(node.itertext())
        if not raw.strip():
            return
        raw_lines = [line.rstrip() for line in raw.replace("\r\n", "\n").split("\n")]
        while raw_lines and not raw_lines[0].strip():
            raw_lines.pop(0)
        while raw_lines and not raw_lines[-1].strip():
            raw_lines.pop()
        if raw_lines:
            out.append("```")
            out.extend(raw_lines)
            out.append("```")

    def emit_table(out: list[str], node: Any) -> None:
        rows: list[list[str]] = []
        for tr in node.iter("tr"):
            cells: list[str] = []
            for cell in tr:
                if not isinstance(cell.tag, str) or cell.tag.lower() not in ("td", "th"):
                    continue
                cells.append(" ".join("".join(cell.itertext()).split()).replace("|", "\\|"))
            if cells:
                rows.append(cells)
        if not rows:
            return
        width = max(len(row) for row in rows)
        out.append("| " + " | ".join(rows[0] + [""] * (width - len(rows[0]))) + " |")
        out.append("| " + " | ".join(["---"] * width) + " |")
        for row in rows[1:]:
            out.append("| " + " | ".join(row + [""] * (width - len(row))) + " |")

    def emit_list(out: list[str], items: Any, ordered: bool, depth: int) -> None:
        index = 0
        indent = "  " * depth
        for child in items:
            if not isinstance(child.tag, str) or child.tag.lower() != "li":
                continue
            index += 1
            marker = f"{index}. " if ordered else "- "
            head = _leaf_markdown(child, skip_block_children=True)
            item_lines = [line.strip() for line in head.split("\n") if line.strip()]
            nested: list[Any] = []
            for sub in child:
                if not isinstance(sub.tag, str):
                    continue
                sub_lower = sub.tag.lower()
                if sub_lower in _LIST_MD_TAGS:
                    nested.append(sub)
                elif sub_lower in _BLOCK_TAGS:
                    block_lines: list[str] = []
                    emit_block(block_lines, sub)
                    item_lines.extend(line.strip() for line in block_lines if line.strip())
            if item_lines:
                out.append(indent + marker + item_lines[0])
                out.extend(indent + "  " + line for line in item_lines[1:])
            else:
                out.append(indent + marker.rstrip())
            for sub in nested:
                emit_list(out, sub, sub.tag.lower() == "ol", depth + 1)

    def emit_block(out: list[str], node: Any) -> None:
        tag = node.tag if isinstance(node.tag, str) else ""
        if not tag:
            return
        lowered = tag.lower()
        if lowered in _SKIP_ALL_TAGS:
            return
        if out and out[-1].strip():
            out.append("")
        if lowered == "pre":
            emit_pre(out, node)
            return
        if lowered == "table":
            emit_table(out, node)
            return
        if lowered == "hr":
            out.append("---")
            return
        if lowered in _HEADING_LEVELS:
            text = _leaf_markdown(node)
            if text.strip():
                out.append("#" * _HEADING_LEVELS[lowered] + " " + " ".join(text.split()))
            return
        if lowered == "blockquote":
            if has_block_child(node):
                inner_lines: list[str] = []
                emit(inner_lines, node.text)
                for child in node:
                    emit_block(inner_lines, child)
                    if child.tail and child.tail.strip():
                        emit(inner_lines, child.tail)
                for line in inner_lines:
                    if line.strip():
                        out.append("> " + line)
            else:
                for line in _leaf_markdown(node).split("\n"):
                    if line.strip():
                        out.append("> " + line.strip())
            return
        if lowered == "ul":
            emit_list(out, node, False, 0)
            return
        if lowered == "ol":
            emit_list(out, node, True, 0)
            return
        if lowered == "li":
            emit_list(out, [node], False, 0)
            return
        if has_block_child(node):
            emit(out, node.text)
            for child in node:
                emit_block(out, child)
                if child.tail and child.tail.strip():
                    emit(out, child.tail)
            return
        emit(out, _apply_inline_markup(node, lowered, _leaf_markdown(node)))

    if element.text and element.text.strip():
        emit(lines, element.text)
    for child in element:
        if isinstance(child.tag, str) and child.tag.lower() in _CHROME_TAGS:
            if child.tail and child.tail.strip():
                emit(lines, child.tail)
            continue
        emit_block(lines, child)
        if child.tail and child.tail.strip():
            emit(lines, child.tail)
    result: list[str] = []
    for line in lines:
        if line and result and result[-1] == line:
            continue
        result.append(line)
    return "\n".join(result)


def extract_readable_text(html: str | Selector) -> str:
    """优先提取 article、main 或常见正文容器的可见文本（含 SSR JSON 兜底）。"""
    selector = _extraction_selector(html)
    root = _select_content_root(selector)
    visible = _render_blocks(root)
    if len(visible) >= _EMBEDDED_MIN_VISIBLE:
        return visible
    embedded = _embedded_json_text(selector)
    if len(embedded) >= 40 and len(embedded) > len(visible) + 20:
        return embedded
    return visible


def extract_markdown(html: str | Selector) -> str:
    """把正文容器渲染成结构化 Markdown（100% 向后兼容）。"""
    selector = _extraction_selector(html)
    root = _select_content_root(selector)
    markdown = _render_markdown(root)
    if len(markdown) >= _EMBEDDED_MIN_VISIBLE:
        return markdown
    embedded = _embedded_json_text(selector)
    if len(embedded) >= 40 and len(embedded) > len(markdown) + 20:
        return embedded
    return markdown


# ── 分词与词数统计（CJK + EN）────────────────────────────────────────────────


def tokenize_text(text: str) -> list[str]:
    """中英混合分词：ASCII/数字小写词 + CJK 单字与相邻二元组。

    二元组（bigram）使多字中文查询（如 ``"异步并发"``、``"爬虫框架"``）在
    BM25 中无需外部分词器即可获得高区分度，同时保留单字以兼容单字查询。
    """
    tokens: list[str] = []
    for match in _TOKEN_SPAN_RE.finditer(text):
        span = match.group(0)
        if span[0].isascii():
            tokens.append(span.lower())
        else:
            tokens.extend(span)
            if len(span) >= 2:
                tokens.extend(span[i : i + 2] for i in range(len(span) - 1))
    return tokens


def _word_count(text: str) -> int:
    """CJK 感知词数：每个 ASCII 字母数字词计 1，每个 CJK 汉字计 1。"""
    total = 0
    for match in _TOKEN_SPAN_RE.finditer(text):
        span = match.group(0)
        total += 1 if span[0].isascii() else len(span)
    return total


# ── PruningContentFilter（Crawl4AI 风格 DOM 密度剪枝）────────────────────────


def _element_text_metrics(element: Any) -> tuple[str, int, int]:
    """返回 ``(可见文本, 可见字符数, 链接内可见字符数)``（排除骨架/控件标签）。"""
    text_parts: list[str] = []
    anchor_chars = 0

    def walk(node: Any, in_anchor: bool) -> None:
        nonlocal anchor_chars
        tag = node.tag if isinstance(node.tag, str) else ""
        lowered = tag.lower()
        if lowered in _SKIP_ALL_TAGS:
            return
        here_anchor = in_anchor or lowered == "a"
        if node.text:
            cleaned = " ".join(node.text.split())
            if cleaned:
                text_parts.append(cleaned)
                if here_anchor:
                    anchor_chars += len(cleaned)
        for child in node:
            walk(child, here_anchor)
            if child.tail:
                cleaned_tail = " ".join(child.tail.split())
                if cleaned_tail:
                    text_parts.append(cleaned_tail)
                    if here_anchor:
                        anchor_chars += len(cleaned_tail)

    walk(element, False)
    full_text = " ".join(text_parts)
    return full_text, len(full_text), anchor_chars


def _element_class_factor(element: Any) -> tuple[float, bool]:
    """根据 class / id 提示返回 ``(乘数, 是否命中噪音特征)``。"""
    attr_text = f"{element.get('class') or ''} {element.get('id') or ''}".strip()
    if not attr_text:
        return 1.0, False
    if _NOISE_HINT_RE.search(attr_text):
        return 0.35, True
    if _CONTENT_HINT_RE.search(attr_text):
        return 1.08, False
    return 1.0, False


def _has_rich_prose_descendant(element: Any, min_words: int) -> bool:
    """判断容器子树内是否包含长段落、代码块或表格，避免误剪外层正文容器。"""
    prose_floor = max(15, min_words * 3)
    for desc in element.iter():
        if desc is element or not isinstance(desc.tag, str):
            continue
        tag = desc.tag.lower()
        if tag in ("pre", "table"):
            if "".join(desc.itertext()).strip():
                return True
        elif tag in ("p", "blockquote"):
            text, text_len, anchor_chars = _element_text_metrics(desc)
            if text_len > 0 and _word_count(text) >= prose_floor:
                if (anchor_chars / text_len) < 0.35:
                    return True
    return False


def _validate_finite_float(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number, got {value!r}")
    num = float(value)
    if not math.isfinite(num):
        raise ConfigError(f"{name} must be finite, got {value!r}")
    return num


class PruningContentFilter:
    """基于文本密度、链接密度、标签权重与词数的确定性 DOM 剪枝过滤器。

    对标 Crawl4AI ``PruningContentFilterLXML``：在正文容器内部进一步剪除
    高链接密度相关推荐网格、社交分享挂件、订阅/作者卡片与极短模板噪音，
    同时完好保留正文段落、标题、表格与代码块。

    Parameters
    ----------
    threshold:
        保留分数阈值，取值 ``[0.0, 1.0]``，默认 ``0.48``。值越高剪枝越严格。
    threshold_type:
        ``"dynamic"``（默认）按节点链接密度、标签权重与词数微调有效阈值；
        ``"fixed"`` 直接与 ``threshold`` 比较。
    min_word_threshold:
        非标题/非代码/非表格叶块的最少词数（CJK 按字计），默认 ``5``。
    """

    def __init__(
        self,
        threshold: float = 0.48,
        threshold_type: Literal["dynamic", "fixed"] = "dynamic",
        min_word_threshold: int = 5,
    ) -> None:
        thr = _validate_finite_float("threshold", threshold)
        if not 0.0 <= thr <= 1.0:
            raise ConfigError(f"threshold must be in [0.0, 1.0], got {threshold!r}")
        if threshold_type not in ("dynamic", "fixed"):
            raise ConfigError(
                f"threshold_type must be 'dynamic' or 'fixed', got {threshold_type!r}"
            )
        if isinstance(min_word_threshold, bool) or not isinstance(min_word_threshold, int):
            raise ConfigError(f"min_word_threshold must be an integer, got {min_word_threshold!r}")
        if min_word_threshold < 0:
            raise ConfigError(f"min_word_threshold must be >= 0, got {min_word_threshold!r}")

        self.threshold = thr
        self.threshold_type: Literal["dynamic", "fixed"] = threshold_type
        self.min_word_threshold = min_word_threshold

    def score_element(self, element: Any) -> float:
        """计算单个 lxml 元素的正文置信分（``[0.0, 1.0]``）。"""
        tag = element.tag.lower() if isinstance(element.tag, str) else ""
        if not tag or tag in _SKIP_ALL_TAGS:
            return 0.0
        text, text_len, anchor_chars = _element_text_metrics(element)
        if text_len == 0:
            return 0.0
        words = _word_count(text)
        link_density = min(1.0, anchor_chars / text_len)
        non_link_ratio = max(0.0, 1.0 - link_density)
        markup_len = max(text_len, len(etree.tostring(element, encoding="unicode")))
        text_density = min(1.0, (text_len / markup_len) * 1.4)
        tag_weight = _TAG_WEIGHTS.get(tag, 0.45)
        richness = min(1.0, math.log1p(words) / math.log1p(50))
        class_factor, _ = _element_class_factor(element)

        raw = 0.45 * non_link_ratio + 0.25 * text_density + 0.20 * tag_weight + 0.10 * richness
        if link_density >= 0.6 and tag not in ("pre", "table"):
            raw *= max(0.15, non_link_ratio)
        raw *= class_factor
        return max(0.0, min(1.0, raw))

    def _effective_threshold(
        self,
        *,
        tag: str,
        link_density: float,
        tag_weight: float,
        words: int,
    ) -> float:
        if self.threshold_type == "fixed":
            return self.threshold
        eff = self.threshold + 0.15 * link_density - 0.08 * (tag_weight - 0.5)
        if words >= 40:
            eff -= 0.06
        elif words < 12 and tag not in _HEADING_LEVELS and tag not in ("pre", "table"):
            eff += 0.10
        return max(0.15, min(0.95, eff))

    def filter_element(self, root: Any) -> Any:
        """返回剪枝后的 lxml 根节点深拷贝（绝不修改调用方原始 DOM）。"""
        cloned = copy.deepcopy(root)
        self._prune_subtree(cloned, is_root=True)
        return cloned

    def _prune_subtree(self, node: Any, *, is_root: bool) -> bool:
        """递归剪枝；返回 ``True`` 表示节点保留，``False`` 表示应从父节点移除。"""
        tag = node.tag.lower() if isinstance(node.tag, str) else ""
        if not tag:
            return True
        if not is_root and tag in _SKIP_ALL_TAGS:
            return False

        # 代码块与表格作为完整语义原子处理，不拆内部子节点
        if not is_root and tag in ("pre", "table"):
            score = self.score_element(node)
            if score <= 0.0:
                return False
            text, text_len, anchor_chars = _element_text_metrics(node)
            link_density = min(1.0, anchor_chars / text_len) if text_len else 1.0
            eff = self._effective_threshold(
                tag=tag,
                link_density=link_density,
                tag_weight=_TAG_WEIGHTS[tag],
                words=_word_count(text),
            )
            return score >= eff

        block_children = [
            child
            for child in list(node)
            if isinstance(child.tag, str) and child.tag.lower() in _BLOCK_TAGS
        ]

        if not is_root and block_children:
            # 识别整块噪音容器（相关文章列表、分享栏、高链接密度导航块等）
            text, text_len, anchor_chars = _element_text_metrics(node)
            if text_len == 0:
                return False
            link_density = min(1.0, anchor_chars / text_len)
            _, is_noise_class = _element_class_factor(node)
            can_prune_container = (
                tag in ("ul", "ol") or is_noise_class or link_density >= 0.65
            ) and not _has_rich_prose_descendant(node, self.min_word_threshold)
            if can_prune_container:
                score = self.score_element(node)
                eff = self._effective_threshold(
                    tag=tag,
                    link_density=link_density,
                    tag_weight=_TAG_WEIGHTS.get(tag, 0.55),
                    words=_word_count(text),
                )
                if score < eff:
                    return False

        if block_children or is_root:
            for child in list(node):
                if not isinstance(child.tag, str):
                    continue
                child_tag = child.tag.lower()
                if child_tag in _SKIP_ALL_TAGS:
                    self._remove_preserving_tail(node, child)
                    continue
                if child_tag in _BLOCK_TAGS or child_tag in ("a", "span"):
                    if not self._prune_subtree(child, is_root=False):
                        self._remove_preserving_tail(node, child)
            if not is_root:
                self._drop_trailing_orphan_headings(node)
                _, remaining_len, _ = _element_text_metrics(node)
                if remaining_len == 0:
                    return False
            else:
                self._drop_trailing_orphan_headings(node)
            return True

        # 叶子块（p / h1-h6 / li / blockquote / 叶 div 等）
        text, text_len, anchor_chars = _element_text_metrics(node)
        if text_len == 0:
            return False
        words = _word_count(text)
        link_density = min(1.0, anchor_chars / text_len)
        _, is_noise_class = _element_class_factor(node)

        if tag in _HEADING_LEVELS:
            score = self.score_element(node)
            eff = self._effective_threshold(
                tag=tag,
                link_density=link_density,
                tag_weight=_TAG_WEIGHTS[tag],
                words=words,
            )
            if is_noise_class or link_density >= 0.5:
                return score >= eff
            # 正常章节标题通常词数很少，只要满足降权后阈值即保留
            return words >= 1 and score >= eff * 0.75

        if self.min_word_threshold > 0 and words < self.min_word_threshold:
            return False

        score = self.score_element(node)
        eff = self._effective_threshold(
            tag=tag,
            link_density=link_density,
            tag_weight=_TAG_WEIGHTS.get(tag, 0.45),
            words=words,
        )
        return score >= eff

    @staticmethod
    def _remove_preserving_tail(parent: Any, child: Any) -> None:
        """移除子元素时保留其 ``tail`` 文本，避免吞掉紧随其后的裸文本。"""
        tail = child.tail
        if tail:
            prev = child.getprevious()
            if prev is not None:
                prev.tail = (prev.tail or "") + tail
            else:
                parent.text = (parent.text or "") + tail
        parent.remove(child)

    @staticmethod
    def _drop_trailing_orphan_headings(container: Any) -> None:
        """若剪枝导致末尾残留孤立子标题（h2-h6 后无任何内容），一并清理。"""
        children = [c for c in container if isinstance(c.tag, str)]
        while children and children[-1].tag.lower() in {"h2", "h3", "h4", "h5", "h6"}:
            orphan = children.pop()
            if orphan.tail and orphan.tail.strip():
                break
            container.remove(orphan)

    def filter_markdown(self, markdown: str) -> str:
        """对纯 Markdown / SSR 兜底文本执行块级密度剪枝。"""
        blocks = _split_markdown_blocks(markdown)
        if not blocks:
            return ""
        kept: list[str] = []
        for block in blocks:
            stripped = block.strip()
            if not stripped:
                continue
            if stripped.startswith(("```", "~~~", "|", "#")):
                kept.append(block)
                continue
            link_chars = sum(len(m.group(1)) for m in _MD_LINK_RE.finditer(stripped))
            plain = _MD_LINK_RE.sub(r"\1", stripped)
            words = _word_count(plain)
            if self.min_word_threshold > 0 and words < self.min_word_threshold:
                continue
            link_density = min(1.0, link_chars / max(1, len(plain)))
            non_link = max(0.0, 1.0 - link_density)
            richness = min(1.0, math.log1p(words) / math.log1p(50))
            score = 0.65 * non_link + 0.20 * 0.9 + 0.15 * richness
            if link_density >= 0.6:
                score *= max(0.15, non_link)
            eff = self._effective_threshold(
                tag="p", link_density=link_density, tag_weight=0.9, words=words
            )
            if score >= eff:
                kept.append(block)
        return "\n\n".join(kept)


# ── BM25ContentFilter（纯 Python BM25Okapi 查询相关性过滤）────────────────────


def _split_markdown_blocks(markdown: str) -> list[str]:
    """按空行切分 Markdown 为逻辑块，保持代码围栏内部完整不被拆断。"""
    if not markdown or not markdown.strip():
        return []
    blocks: list[str] = []
    current: list[str] = []
    in_fence = False
    fence_marker = ""

    for line in markdown.replace("\r\n", "\n").split("\n"):
        stripped = line.lstrip()
        if not in_fence:
            if stripped.startswith(("```", "~~~")):
                in_fence = True
                fence_marker = stripped[:3]
                current.append(line)
                continue
            if not line.strip():
                if current:
                    blocks.append("\n".join(current))
                    current = []
                continue
            current.append(line)
        else:
            current.append(line)
            if stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""

    if current:
        blocks.append("\n".join(current))
    # 单换行拼接的纯文本/SSR JSON 兜底正文（无空行且非代码围栏/表格）：按行拆成独立块
    if len(blocks) == 1 and "\n" in blocks[0]:
        single = blocks[0]
        first = single.lstrip()
        if not first.startswith(("```", "~~~", "|")):
            lines = [line for line in single.split("\n") if line.strip()]
            if len(lines) > 1:
                return lines
    return blocks


class BM25ContentFilter:
    """基于纯 Python BM25Okapi 的查询导向 Markdown 内容过滤器。

    按逻辑块对正文建倒排统计并结合 CJK+EN 混合分词打分，只保留 BM25 分数
    达到 ``bm25_threshold`` 的高相关块（保持原始文档顺序）。

    Parameters
    ----------
    user_query:
        查询字符串（支持中英文混合）。为空或纯空白时原样保留全部内容。
    bm25_threshold:
        BM25 相关性下限（``>= 0.0``），默认 ``1.0``。
    k1:
        词频饱和参数（``>= 0.0``），默认 ``1.2``。
    b:
        文档长度归一化参数（``[0.0, 1.0]``），默认 ``0.75``。
    """

    def __init__(
        self,
        user_query: str,
        bm25_threshold: float = 1.0,
        k1: float = 1.2,
        b: float = 0.75,
    ) -> None:
        if not isinstance(user_query, str):
            raise ConfigError(f"user_query must be a string, got {type(user_query).__name__}")
        thr = _validate_finite_float("bm25_threshold", bm25_threshold)
        if thr < 0.0:
            raise ConfigError(f"bm25_threshold must be >= 0.0, got {bm25_threshold!r}")
        k1_val = _validate_finite_float("k1", k1)
        if k1_val < 0.0:
            raise ConfigError(f"k1 must be >= 0.0, got {k1!r}")
        b_val = _validate_finite_float("b", b)
        if not 0.0 <= b_val <= 1.0:
            raise ConfigError(f"b must be in [0.0, 1.0], got {b!r}")

        self.user_query = user_query
        self.bm25_threshold = thr
        self.k1 = k1_val
        self.b = b_val

    def score_blocks(self, blocks: Sequence[str]) -> list[tuple[str, float]]:
        """对每个逻辑块计算 BM25Okapi 分数，返回 ``[(block, score), ...]``。"""
        if not blocks:
            return []
        query_tokens = list(dict.fromkeys(tokenize_text(self.user_query)))
        if not query_tokens:
            return [(block, 0.0) for block in blocks]

        tokenized = [tokenize_text(block) for block in blocks]
        n_docs = len(tokenized)
        lengths = [len(toks) for toks in tokenized]
        avgdl = sum(lengths) / n_docs if n_docs else 0.0
        if avgdl == 0.0:
            return [(block, 0.0) for block in blocks]

        doc_freqs: Counter[str] = Counter()
        term_counts: list[Counter[str]] = []
        for toks in tokenized:
            counts = Counter(toks)
            term_counts.append(counts)
            for term in counts:
                doc_freqs[term] += 1

        # Lucene / rank_bm25 非负 IDF 变体：小文档集合下不会出现负 IDF
        idfs = {
            term: math.log((n_docs - doc_freqs[term] + 0.5) / (doc_freqs[term] + 0.5) + 1.0)
            for term in query_tokens
            if doc_freqs[term] > 0
        }
        if not idfs:
            return [(block, 0.0) for block in blocks]

        k1 = self.k1
        b = self.b
        scored: list[tuple[str, float]] = []
        for block, counts, dl in zip(blocks, term_counts, lengths, strict=False):
            if dl == 0:
                scored.append((block, 0.0))
                continue
            norm = k1 * (1.0 - b + b * (dl / avgdl))
            total = 0.0
            for term, idf in idfs.items():
                tf = counts.get(term, 0)
                if tf > 0:
                    total += idf * (tf * (k1 + 1.0)) / (tf + norm)
            scored.append((block, total))
        return scored

    def filter_markdown(self, markdown: str) -> str:
        """按 BM25 分数筛选保留相关块，按原文档顺序拼接输出。"""
        if not self.user_query.strip():
            return markdown
        blocks = _split_markdown_blocks(markdown)
        if not blocks:
            return ""
        scored = self.score_blocks(blocks)
        kept = [block for block, score in scored if score >= self.bm25_threshold]
        return "\n\n".join(kept)


# ── 尾注引用转换（[label](href) -> [label][N] + [N]: url）─────────────────────


def _extract_link_url(raw_target: str) -> str:
    """从 Markdown 链接目标中提取 URL（剥离可选的尖括号与标题部分）。"""
    target = raw_target.strip()
    if not target:
        return ""
    if target.startswith("<"):
        end = target.find(">")
        if end != -1:
            return target[1:end].strip()
    # 去掉末尾可选标题：url "title" 或 url 'title'
    parts = target.split(None, 1)
    return parts[0] if parts else ""


def _convert_line_citations(
    line: str,
    base_url: str,
    url_to_idx: dict[str, int],
) -> str:
    """单行转换行内链接为尾注引用，跳过行内代码 span 与图片 ``![...](...)``。"""
    out: list[str] = []
    n = len(line)
    i = 0
    while i < n:
        ch = line[i]
        # 行内代码 span（支持单/多反引号）：原样跳过
        if ch == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            ticks = line[i:j]
            close = line.find(ticks, j)
            if close != -1:
                out.append(line[i : close + len(ticks)])
                i = close + len(ticks)
                continue
            out.append(ticks)
            i = j
            continue

        # 图片语法 ![alt](src)：原样跳过，避免误改图片链接
        if ch == "!" and i + 1 < n and line[i + 1] == "[":
            out.append("![")
            i += 2
            continue

        # Markdown 超链接 [label](target)
        if ch == "[":
            # 查找配对的 ']'（允许 label 内嵌套括号与转义）
            depth = 1
            j = i + 1
            while j < n and depth > 0:
                if line[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if line[j] == "[":
                    depth += 1
                elif line[j] == "]":
                    depth -= 1
                j += 1
            if depth == 0 and j < n and line[j] == "(":
                label = line[i + 1 : j - 1]
                # 查找配对的 ')'（支持 URL 内成对括号，如 Wikipedia 链接）
                pdepth = 1
                k = j + 1
                while k < n and pdepth > 0:
                    if line[k] == "\\" and k + 1 < n:
                        k += 2
                        continue
                    if line[k] == "(":
                        pdepth += 1
                    elif line[k] == ")":
                        pdepth -= 1
                    k += 1
                if pdepth == 0:
                    raw_target = line[j + 1 : k - 1]
                    href = _extract_link_url(raw_target)
                    if href:
                        resolved = urljoin(base_url, href) if base_url else href
                        idx = url_to_idx.get(resolved)
                        if idx is None:
                            idx = len(url_to_idx) + 1
                            url_to_idx[resolved] = idx
                        out.append(f"[{label}][{idx}]")
                        i = k
                        continue
        out.append(ch)
        i += 1
    return "".join(out)


def convert_links_to_citations(markdown: str, *, base_url: str = "") -> tuple[str, str]:
    """把 Markdown 中的行内链接折叠为去重尾注引用 ``[label][N]`` + ``[N]: url``。

    代码块围栏（```` ``` ```` / ``~~~``）、行内代码（`` `...` ``）与图片
    （``![alt](src)``）原样保留。传入 ``base_url`` 时按 RFC 3986 绝对化相对
    链接并按规范化后的 URL 去重。

    Returns
    -------
    tuple[str, str]
        ``(markdown_with_citations, references_markdown)``；若无链接，
        ``references_markdown`` 为空字符串。
    """
    if not markdown:
        return "", ""
    url_to_idx: dict[str, int] = {}
    out_lines: list[str] = []
    in_fence = False
    fence_marker = ""

    for line in markdown.replace("\r\n", "\n").split("\n"):
        stripped = line.lstrip()
        if not in_fence:
            if stripped.startswith(("```", "~~~")):
                in_fence = True
                fence_marker = stripped[:3]
                out_lines.append(line)
                continue
            out_lines.append(_convert_line_citations(line, base_url, url_to_idx))
        else:
            out_lines.append(line)
            if stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""

    references = "\n".join(f"[{idx}]: {url}" for url, idx in url_to_idx.items())
    return "\n".join(out_lines), references


# ── MarkdownResult 与统一提取入口 ────────────────────────────────────────────


@dataclass(slots=True)
class MarkdownResult:
    """结构化 Markdown 提取结果（对标 Crawl4AI ``MarkdownGenerationResult``）。

    Attributes:
        raw_markdown: 未经剪枝的完整正文 Markdown（与 :func:`extract_markdown` 一致）。
        fit_markdown: 应用内容过滤器后的高信噪比 Markdown；未传过滤器时等于 ``raw_markdown``。
        markdown_with_citations: 行内链接替换为 ``[label][N]`` 后的正文（仅 ``citations=True`` 填充）。
        references_markdown: 去重后的 ``[N]: url`` 尾注列表（仅 ``citations=True`` 且存在链接时填充）。
    """

    raw_markdown: str
    fit_markdown: str
    markdown_with_citations: str = ""
    references_markdown: str = ""


ContentFilter = PruningContentFilter | BM25ContentFilter


def _effective_base_url(selector: Selector, base_url: str) -> str:
    """结合页面 ``<base href>`` 与调用方 ``base_url`` 计算最终解析基准。"""
    base_node = selector.css_first("base[href]")
    if base_node is None:
        return base_url
    href = (base_node.attr("href") or "").strip()
    if not href:
        return base_url
    return urljoin(base_url, href) if base_url else href


def extract_markdown_result(
    html: str | Selector,
    *,
    base_url: str = "",
    content_filter: ContentFilter | Sequence[ContentFilter] | None = None,
    citations: bool = False,
) -> MarkdownResult:
    """从 HTML 提取完整 Markdown、可选 ``fit_markdown`` 及去重尾注引用。

    Parameters
    ----------
    html:
        HTML 字符串或已解析的 :class:`~web_crawler.parser.selector.Selector`。
    base_url:
        当前页面 URL，用于把尾注中的相对链接解析为绝对 URL（遵循页面 ``<base>``）。
    content_filter:
        单个过滤器（:class:`PruningContentFilter` 或 :class:`BM25ContentFilter`）
        或按顺序执行的过滤器列表（例如先剪枝再 BM25 检索）。
    citations:
        为 ``True`` 时将 ``fit_markdown`` 里的行内链接转换为去重尾注引用。
    """
    if isinstance(html, str) and not html.strip():
        return MarkdownResult(raw_markdown="", fit_markdown="")

    selector = _extraction_selector(html)
    root = _select_content_root(selector)
    visible_md = _render_markdown(root)
    used_embedded = False
    if len(visible_md) >= _EMBEDDED_MIN_VISIBLE:
        raw_markdown = visible_md
    else:
        embedded = _embedded_json_text(selector)
        if len(embedded) >= 40 and len(embedded) > len(visible_md) + 20:
            raw_markdown = embedded
            used_embedded = True
        else:
            raw_markdown = visible_md

    filters: list[ContentFilter]
    if content_filter is None:
        filters = []
    elif isinstance(content_filter, (PruningContentFilter, BM25ContentFilter)):
        filters = [content_filter]
    else:
        filters = list(content_filter)

    fit_markdown = raw_markdown
    current_root = root
    dom_active = not used_embedded

    for flt in filters:
        if isinstance(flt, PruningContentFilter):
            if dom_active:
                current_root = flt.filter_element(current_root)
                fit_markdown = _render_markdown(current_root)
            else:
                fit_markdown = flt.filter_markdown(fit_markdown)
        elif isinstance(flt, BM25ContentFilter):
            fit_markdown = flt.filter_markdown(fit_markdown)
            dom_active = False
        else:
            raise ConfigError(f"unsupported content_filter type: {type(flt).__name__}")

    if citations:
        resolved_base = _effective_base_url(selector, base_url)
        md_with_citations, references_md = convert_links_to_citations(
            fit_markdown, base_url=resolved_base
        )
    else:
        md_with_citations, references_md = "", ""

    return MarkdownResult(
        raw_markdown=raw_markdown,
        fit_markdown=fit_markdown,
        markdown_with_citations=md_with_citations,
        references_markdown=references_md,
    )
