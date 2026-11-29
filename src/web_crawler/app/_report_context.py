"""报告上下文构建与建议生成。

从 :mod:`app.crawler_report` 拆出：``build_report_context`` 把抓取结果
汇总成 JSON / Markdown / HTML 三种报告共用的上下文字典；
``build_recommendations`` 根据上下文生成带优先级的可操作建议。

依赖 :mod:`app._report_manifests` 提供格式化与错误分类工具。
"""

from __future__ import annotations

import time

from web_crawler._cli import PageScanSummary, crawl_status
from web_crawler.app._offline import OFFLINE_INDEX
from web_crawler.app._offline_verify import OfflineCheck
from web_crawler.app._report_manifests import _format_bytes, classify_error, format_duration
from web_crawler.app.crawler_models import ManifestRow

# pycryptodome 是否可用（build_recommendations 的加密提示文案用）。
# 与 app.crawler 中的探测保持一致。
try:
    # pycryptodome, not legacy pycrypto
    from Crypto.Cipher import AES as _AES  # noqa: F401  # nosec B413

    HAS_AES = True  # pragma: no cover - pycryptodome 未安装时不可达
except ImportError:
    HAS_AES = False


def _page_meta_fields(
    page_url: str, page_meta: dict[str, dict[str, object]] | None
) -> dict[str, object]:
    """取单页元数据字段；无记录时回落到 null / 空串（字段始终存在）。"""
    entry = page_meta.get(page_url) if page_meta else None
    if not isinstance(entry, dict):
        entry = {}
    status = entry.get("status_code")
    return {
        "status_code": (
            status if isinstance(status, int) and not isinstance(status, bool) else None
        ),
        "content_type": str(entry.get("content_type") or ""),
        "description": str(entry.get("description") or ""),
        "lang": str(entry.get("lang") or ""),
    }


def build_report_context(
    rows: list[ManifestRow],
    pages_scanned: int,
    start_time: float,
    end_time: float,
    config: dict[str, object] | None = None,
    *,
    page_scan: PageScanSummary | None = None,
    rule_results: dict[str, int] | None = None,
    offline_pages: int = 0,
    offline_check: OfflineCheck | None = None,
    page_meta: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    """从抓取结果构建一份完整的报告上下文字典，供 JSON / Markdown / HTML 共用。

    ``page_meta``（page_url -> 元数据）只为 ``top_pages`` 提供逐页状态码 /
    Content-Type / ``<meta name="description">`` / ``<html lang>``；缺失时
    这些字段回落到 null / 空串，保证 JSON 字段形状稳定。
    """
    status_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}
    category_bytes: dict[str, int] = {}
    page_resource_counts: dict[str, int] = {}
    page_title_map: dict[str, str] = {}
    error_classes: dict[str, int] = {}
    skip_classes: dict[str, int] = {}
    total_bytes = 0
    dedup_count = 0
    dedup_saved_bytes = 0
    listed_count = 0

    for row in rows:
        status_counts[row.status] = status_counts.get(row.status, 0) + 1
        category_counts[row.category] = category_counts.get(row.category, 0) + 1
        if row.status == "ok":
            total_bytes += row.bytes
            category_bytes[row.category] = category_bytes.get(row.category, 0) + row.bytes
        if "dedup" in row.status:
            dedup_count += 1
            dedup_saved_bytes += row.bytes
        if row.status == "listed only":
            listed_count += 1
        # 真正的请求失败（error:*）与跳过（skipped:*）分开统计，避免把去重/robots 当作失败
        if row.status.startswith("error"):
            cls = classify_error(row.status)
            error_classes[cls] = error_classes.get(cls, 0) + 1
        elif row.status.startswith("skipped"):
            cls = classify_error(row.status)
            skip_classes[cls] = skip_classes.get(cls, 0) + 1
        if row.page_url:
            page_resource_counts[row.page_url] = page_resource_counts.get(row.page_url, 0) + 1
            if row.page_title and row.page_url not in page_title_map:
                page_title_map[row.page_url] = row.page_title

    ok_count = sum(1 for row in rows if row.status.startswith("ok"))
    failed_rows = [row for row in rows if row.status.startswith("error")]
    skipped_rows = [row for row in rows if row.status.startswith("skipped")]
    skipped_count = len(skipped_rows)
    if rows:
        success_rate = round((ok_count + listed_count) * 100 / len(rows), 2)
    elif page_scan is not None and page_scan.get("failed"):
        # 没发现任何资源是因为页面本身失败（403/网络错误等）——报 0% 而不是
        # 假「100%」（2026-11 调研实测：1 页 403 + 0 资源曾显示 success_rate 100.0）
        success_rate = 0.0
    else:
        success_rate = 100.0
    duration = max(0.0, end_time - start_time)

    # 按页面资源数量排序，取前 15（携带真实页面标题）
    top_pages = sorted(page_resource_counts.items(), key=lambda item: item[1], reverse=True)[:15]

    # 按错误大类汇总失败项明细（每类取前若干条 URL）
    failures_by_class: dict[str, list[dict[str, str]]] = {}
    for row in failed_rows:
        cls = classify_error(row.status)
        failures_by_class.setdefault(cls, []).append(
            {
                "status": row.status,
                "url": row.url,
                "diagnostic": row.diagnostic,
                "page_url": row.page_url,
            }
        )
    for cls in failures_by_class:
        failures_by_class[cls] = failures_by_class[cls][:20]

    largest = [
        {
            "url": row.url,
            "saved_path": row.saved_path,
            "bytes": row.bytes,
            "size": _format_bytes(row.bytes),
            "category": row.category,
        }
        for row in sorted((r for r in rows if r.bytes > 0), key=lambda r: r.bytes, reverse=True)[
            :20
        ]
    ]

    return {
        "schema": 2,
        "generated_at": time.strftime(
            "%Y-%m-%dT%H:%M:%S%z", time.localtime(end_time or time.time())
        ),
        "start_time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(start_time))
        if start_time
        else "",
        "end_time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(end_time))
        if end_time
        else "",
        "duration_seconds": round(duration, 2),
        "duration_human": format_duration(duration),
        "pages_scanned": pages_scanned,
        "status": crawl_status(
            pages_scanned, page_scan, len(failed_rows), rule_results=rule_results
        ),
        "page_scan": page_scan
        or {"failed": 0, "skipped": 0, "first_error": "", "blocked_assets": 0},
        **({"offline_check": offline_check} if offline_check is not None else {}),
        **({"rule_results": rule_results} if rule_results is not None else {}),
        **(
            {"offline_pages": {"count": offline_pages, "index": OFFLINE_INDEX}}
            if offline_pages
            else {}
        ),
        "config": config or {},
        "resources": {
            "total": len(rows),
            "ok": ok_count,
            "listed_only": listed_count,
            "failed": len(failed_rows),
            "skipped": skipped_count,
            "deduped": dedup_count,
            "success_rate_percent": success_rate,
            "downloaded_bytes": total_bytes,
            "downloaded_size": _format_bytes(total_bytes),
            "dedup_saved_bytes": dedup_saved_bytes,
            "dedup_saved_size": _format_bytes(dedup_saved_bytes),
        },
        "by_status": dict(sorted(status_counts.items())),
        "by_category": {
            cat: {
                "count": category_counts.get(cat, 0),
                "bytes": category_bytes.get(cat, 0),
                "size": _format_bytes(category_bytes.get(cat, 0)),
            }
            for cat in sorted(category_counts)
        },
        "by_error_class": {cls: error_classes[cls] for cls in sorted(error_classes)},
        "by_skip_class": {cls: skip_classes[cls] for cls in sorted(skip_classes)},
        "top_pages": [
            {
                "page_url": url,
                "page_title": page_title_map.get(url, ""),
                "resource_count": count,
                **_page_meta_fields(url, page_meta),
            }
            for url, count in top_pages
        ],
        "largest_files": largest,
        "top_failures": [
            {
                "status": row.status,
                "url": row.url,
                "diagnostic": row.diagnostic,
                "page_url": row.page_url,
            }
            for row in failed_rows[:50]
        ],
        "failures_by_class": failures_by_class,
    }


def build_recommendations(ctx: dict[str, object]) -> list[dict[str, str]]:
    """根据报告上下文生成带优先级的、可操作的建议清单。"""
    recs: list[dict[str, str]] = []
    resources = ctx["resources"]
    assert isinstance(resources, dict)
    by_error: dict[str, int] = ctx.get("by_error_class", {})  # type: ignore[assignment]
    total = int(resources.get("total", 0))

    def add(priority: str, title: str, detail: str) -> None:
        recs.append({"priority": priority, "title": title, "detail": detail})

    # 安全门禁拦截（子资源/WS）：解释「为什么某些资源没下载」，不是失败
    page_scan = ctx.get("page_scan")
    blocked_assets = page_scan.get("blocked_assets") if isinstance(page_scan, dict) else 0
    if isinstance(blocked_assets, int) and blocked_assets > 0:
        add(
            "中",
            f"{blocked_assets} 个子资源被安全门禁拦截",
            "这些请求指向与入口文档不同 host 的私网/环回地址或非 http(s) 协议，"
            "已按 SSRF 防护阻断（不影响页面正文提取）。若目标站点确有可信的私网"
            "资源，请确认地址后在受控环境设置 WEB_CRAWLER_POWER_MODE=1（仅放行 "
            "http/https，非 http(s) 协议仍会被拦）；其余情况属于预期防护。",
        )

    # 无资源
    if total == 0:
        add(
            "高",
            "未发现任何资源",
            "确认起始 URL 可正常访问；开启「扫描站内页面」「抓 CSS 内资源」或「从 Sitemap 发现页面」可扩大发现范围。",
        )
        return recs

    # 认证/权限
    if by_error.get("auth"):
        n = by_error["auth"]
        add(
            "高",
            f"{n} 个资源因 401/403 被拒",
            "确认账号已获得授权，在请求头里填入有效 Cookie / Authorization / Referer。请勿尝试绕过登录或付费墙。",
        )

    # 限流
    if by_error.get("rate_limit"):
        n = by_error["rate_limit"]
        add(
            "高",
            f"{n} 个资源触发 429 限流",
            "减少并发线程数 (workers)、增大请求间隔 (delay)；程序已自动按 Retry-After 退避，但过高的并发仍会持续触发。",
        )

    # 超时
    if by_error.get("timeout"):
        n = by_error["timeout"]
        add(
            "中",
            f"{n} 个资源请求超时",
            "提高 --timeout、减少并发、增加重试次数 (--retries)；对慢速大文件可单独提高超时。",
        )

    # 网络
    if by_error.get("network"):
        n = by_error["network"]
        add(
            "中",
            f"{n} 个资源出现网络/连接错误",
            "检查网络与代理设置；部分 CDN 域名可能需要加入同域名白名单或关闭 same-domain 限制。",
        )

    # 不存在
    if by_error.get("not_found"):
        n = by_error["not_found"]
        add(
            "低",
            f"{n} 个资源返回 404",
            "这些 URL 可能已过期或来自过期页面；通常无需处理，可在 failed_resources.csv 中查看明细。",
        )

    # 大小限制
    if by_error.get("size_limit"):
        n = by_error["size_limit"]
        add(
            "低",
            f"{n} 个资源超过单文件大小上限",
            "如需下载，请调大 --max-bytes 或设为 0（不限制）。",
        )

    # 加密播放清单
    if by_error.get("encrypted"):
        n = by_error["encrypted"]
        tip = (
            "安装 pycryptodome 并开启 --decrypt 以尝试解密"
            if not HAS_AES
            else "开启 --decrypt 以解密分片"
        )
        add(
            "中",
            f"{n} 个加密播放清单未展开",
            f"检测到 AES-128 加密的 m3u8。{tip}；受版权保护的播放清单不会被绕过。",
        )

    # 去重效果提示
    deduped = int(resources.get("deduped", 0))
    if deduped:
        saved = str(resources.get("dedup_saved_size", "0"))
        add(
            "信息",
            f"内容去重节省 {saved}",
            f"共跳过 {deduped} 个 SHA256 重复文件，未重复写入磁盘。",
        )

    # 成功率低
    rate = float(resources.get("success_rate_percent", 100.0))
    if total > 10 and rate < 80 and not by_error.get("auth"):
        add(
            "中",
            f"整体成功率仅 {rate}%",
            "失败比例较高，建议结合上面的分类建议逐项排查；查看 failed_resources.csv 可获取每条失败的诊断信息。",
        )

    # 仅列出模式：total>0 但没有任何下载，"状态正常"容易被误读为下载全成功
    listed_only = int(resources.get("listed_only", 0))
    if total and listed_only == total:
        add(
            "信息",
            "本次仅生成资源清单（--list-only）",
            "未下载任何资源；确认这是预期行为。需要落盘时去掉 --list-only。",
        )

    # 正常
    if not recs:
        add(
            "信息",
            "本次运行状态正常",
            "可根据需要开启离线 HTML 重写 (--rewrite-html)、正文提取 (--extract-text) 或视频资源清单 (--video-mode)。",
        )

    priority_order = {"高": 0, "中": 1, "低": 2, "信息": 3}
    recs.sort(key=lambda r: priority_order.get(r["priority"], 9))
    return recs
