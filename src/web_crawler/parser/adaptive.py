"""自适应抓取引擎：元素指纹 + 相似度匹配。

这是 Scrapling 的招牌特性。网站标记变化时，硬编码的 CSS/XPath 选择器会
失效。``adaptive=True`` 不需要重写抓取器，而是取出先前存储的元素指纹，
按结构相似度重新定位元素——完全不需要 AI。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from difflib import SequenceMatcher
from typing import Any

from lxml import etree

from .storage import AdaptiveStorage

# 把各字段相似度聚合为单一得分时使用的权重。
_WEIGHTS: dict[str, float] = {
    "tag": 2.0,
    "text_sample": 2.5,
    "attrs": 1.5,
    "class_tokens": 1.5,
    "child_tags": 1.2,
    "sibling_tags": 0.8,
    "path_signature": 1.5,
    "depth": 0.5,
}
_TOTAL_WEIGHT: float = sum(_WEIGHTS.values())

_TEXT_RE = re.compile(r"\s+")


def _ignored_attributes(values: Iterable[str] | str | None) -> frozenset[str]:
    """把单个属性名或可迭代集合归一为属性忽略集合。"""
    if values is None:
        return frozenset()
    if isinstance(values, str):
        return frozenset((values,))
    return frozenset(values)


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return _TEXT_RE.sub(" ", value).strip()[:200]


def _class_tokens(class_attr: str | None) -> list[str]:
    if not class_attr:
        return []
    return sorted({tok for tok in class_attr.split() if tok})


def _path_signature_and_depth(element: etree._Element) -> tuple[str, int]:
    """单趟向上遍历同时返回祖先标签路径（``div>section>article``）与深度。"""
    parts: list[str] = []
    append = parts.append
    node: etree._Element | None = element
    while node is not None and isinstance(node.tag, str):
        append(node.tag)
        node = node.getparent()
    depth = len(parts)
    parts.reverse()
    return ">".join(parts), depth


def _path_signature(element: etree._Element) -> str:
    """仅含标签的祖先路径，如 ``div>section>article``。"""
    return _path_signature_and_depth(element)[0]


def _fingerprint_dict(
    element: etree._Element,
    ignored: frozenset[str],
) -> dict[str, Any]:
    """构建结构指纹字典（供序列化或直接相似度比对复用，省去中间 JSON 编解码）。"""
    if ignored:
        attribs = {k: v for k, v in element.attrib.items() if k not in ignored}
    else:
        attribs = dict(element.attrib)
    class_attr = attribs.get("class", "")
    text_sample = _normalize_text("".join(element.itertext()))
    child_tags = [c.tag for c in element if isinstance(c.tag, str)]
    parent = element.getparent()
    sibling_tags = [c.tag for c in parent if isinstance(c.tag, str)] if parent is not None else []
    path_signature, depth = _path_signature_and_depth(element)
    return {
        "tag": element.tag if isinstance(element.tag, str) else "",
        "text_sample": text_sample,
        "attrs": attribs,
        "class_tokens": _class_tokens(class_attr),
        "child_tags": child_tags,
        "sibling_tags": sibling_tags,
        "path_signature": path_signature,
        "depth": depth,
    }


def compute_fingerprint(
    element: etree._Element,
    ignore_attributes: Iterable[str] | str | None = None,
) -> str:
    """为 ``element`` 计算可 JSON 序列化的结构指纹。

    ``ignore_attributes`` 中的属性名不参与 ``attrs`` 与 ``class_tokens``。
    默认不忽略任何属性，保持既有指纹格式与评分结果不变。
    """
    fingerprint = _fingerprint_dict(element, _ignored_attributes(ignore_attributes))
    return json.dumps(fingerprint, ensure_ascii=False, sort_keys=True)


def _ratio(a: Any, b: Any) -> float:
    """字符串的 SequenceMatcher 比率；列表/字符串相等时为 1.0。"""
    if isinstance(a, str) and isinstance(b, str):
        if a == b:
            return 1.0
        if not a or not b:
            return 0.0
        return SequenceMatcher(None, a, b).ratio()
    if isinstance(a, list) and isinstance(b, list):
        if a == b:
            return 1.0
        if not a or not b:
            return 0.0
        return SequenceMatcher(None, a, b).ratio()
    return 1.0 if a == b else 0.0


def _score_dicts(a: dict[str, Any], b: dict[str, Any]) -> float:
    """计算两个已解析指纹字典之间的 0..1 相似度得分。"""
    acc = 0.0
    for key, weight in _WEIGHTS.items():
        if key == "attrs":
            # 属性名与 class 分开比较，粒度更细。
            keys_a = sorted((a.get("attrs") or {}).keys())
            keys_b = sorted((b.get("attrs") or {}).keys())
            acc += weight * _ratio(keys_a, keys_b)
        else:
            acc += weight * _ratio(a.get(key), b.get(key))
    return acc / _TOTAL_WEIGHT


def similarity_score(fp_a: str, fp_b: str) -> float:
    """返回两个指纹 JSON 字符串之间 0..1 的相似度得分。"""
    try:
        a = json.loads(fp_a)
        b = json.loads(fp_b)
    except (json.JSONDecodeError, TypeError):
        return 0.0
    if not isinstance(a, dict) or not isinstance(b, dict):
        return 0.0
    return _score_dicts(a, b)


def best_match(
    candidates: list[etree._Element],
    stored_fp: str,
    threshold: float = 0.5,
    ignore_attributes: Iterable[str] | str | None = None,
) -> tuple[etree._Element | None, float]:
    """从 ``candidates`` 中返回 ``(最佳元素, 得分)``，无匹配时 ``(None, 0)``。"""
    try:
        stored_dict = json.loads(stored_fp)
    except (json.JSONDecodeError, TypeError):
        return None, 0.0
    if not isinstance(stored_dict, dict):
        return None, 0.0
    ignored = _ignored_attributes(ignore_attributes)
    best: etree._Element | None = None
    best_score = 0.0
    for cand in candidates:
        score = _score_dicts(_fingerprint_dict(cand, ignored), stored_dict)
        if score > best_score:
            best_score = score
            best = cand
    if best_score < threshold:
        return None, best_score
    return best, best_score


__all__ = [
    "AdaptiveStorage",
    "best_match",
    "compute_fingerprint",
    "similarity_score",
]
