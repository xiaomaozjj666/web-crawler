"""验证码检测/处理模块测试（mock page，不启动浏览器）。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from web_crawler.ai.captcha import (
    _GEETEST_SELECTORS,
    _HCAPTCHA_IFRAME,
    _RECAPTCHA_IFRAME,
    _TURNSTILE_IFRAMES,
    CaptchaDetector,
    CaptchaInfo,
    CaptchaManager,
    CaptchaSolver,
    CaptchaType,
    _first_query,
    _sitekey_from_url,
)
from web_crawler.ai.image_captcha import ClickSolution, ImageCaptchaSolver


def test_captcha_type_values() -> None:
    """CaptchaType 枚举值与预期集合一致。"""
    expected = {
        "hcaptcha",
        "turnstile",
        "recaptcha_v2",
        "recaptcha_v3",
        "geetest",
        "yidun",
        "unknown",
        "none",
    }
    assert {t.value for t in CaptchaType} == expected


def test_captcha_info_defaults() -> None:
    """CaptchaInfo 默认字段为空。"""
    info = CaptchaInfo(type=CaptchaType.NONE)
    assert info.type is CaptchaType.NONE
    assert info.iframe_url is None
    assert info.site_key is None
    assert info.container_selector is None
    assert info.detected_at > 0


def _make_page(selector_map: dict) -> MagicMock:
    """构造按 selector 返回预设元素（或 None）的 mock page。"""
    page = MagicMock()

    def query(sel: str):
        return selector_map.get(sel)

    page.query_selector.side_effect = query
    return page


def test_detector_no_captcha() -> None:
    # 页面上没有任何验证码特征元素
    """CaptchaDetector 无验证码时返回 None。"""
    page = _make_page({})
    assert CaptchaDetector().detect(page) is None


def test_detector_hcaptcha() -> None:
    """CaptchaDetector 识别 hCaptcha iframe。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://hcaptcha.com/?sitekey=abc123"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.HCAPTCHA
    assert info.iframe_url == "https://hcaptcha.com/?sitekey=abc123"
    assert info.site_key == "abc123"
    assert info.container_selector == _HCAPTCHA_IFRAME


def test_captcha_manager_no_captcha() -> None:
    # 无验证码时 manager.handle 直接返回 True
    """CaptchaManager 无验证码时直接返回真。"""
    page = _make_page({})
    assert CaptchaManager().handle(page) is True


def test_solve_url_leaves_fingerprint_os_to_host() -> None:
    """solve_url 不写死 Windows 指纹：Camoucat 标准版在 Linux / macOS 上会拒绝启动。"""
    captured: dict[str, object] = {}

    class _Fetcher:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        def __enter__(self) -> _Fetcher:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def fetch(self, url: str) -> None:
            return None

    with (
        patch("web_crawler.compat.require_camoufox"),
        patch("web_crawler.fetchers.camoufox.CamoufoxFetcher", _Fetcher),
    ):
        result = CaptchaManager().solve_url("https://example.com/login")

    assert "os" not in captured
    assert captured["humanize"] is True
    assert result["solved"] is None


# ---------------------------------------------------------------------------
# ImageCaptchaSolver 集成
# ---------------------------------------------------------------------------


def test_captcha_solver_accepts_image_solver() -> None:
    """CaptchaSolver 接受自定义图像求解器。"""
    img_solver = ImageCaptchaSolver(provider=None)
    solver = CaptchaSolver(image_solver=img_solver)
    assert solver.image_solver is img_solver


def test_captcha_solver_default_no_image_solver() -> None:
    """CaptchaSolver 默认无图像求解器。"""
    solver = CaptchaSolver()
    assert solver.image_solver is None


def test_captcha_manager_injects_image_solver_to_default_solver() -> None:
    """CaptchaManager 将图像求解器注入默认求解器。"""
    img_solver = ImageCaptchaSolver(provider=None)
    manager = CaptchaManager(image_solver=img_solver)
    assert manager.solver.image_solver is img_solver
    assert manager.image_solver is img_solver


def test_captcha_manager_injects_image_solver_to_custom_solver() -> None:
    """CaptchaManager 将图像求解器注入自定义求解器。"""
    img_solver = ImageCaptchaSolver(provider=None)
    custom_solver = CaptchaSolver(max_wait=10.0)
    manager = CaptchaManager(solver=custom_solver, image_solver=img_solver)
    assert manager.solver is custom_solver
    assert custom_solver.image_solver is img_solver


def test_captcha_manager_no_image_solver_default() -> None:
    """CaptchaManager 无图像求解器时各处为 None。"""
    manager = CaptchaManager()
    assert manager.solver.image_solver is None
    assert manager.image_solver is None


def test_solve_image_challenge_no_image_solver_returns_false() -> None:
    """无图像求解器时图像挑战返回假。"""
    solver = CaptchaSolver(image_solver=None)
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_no_iframe_returns_false() -> None:
    """无 iframe 时图像挑战返回假。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    page = _make_page({})  # 没有 iframe
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_no_bounding_box_returns_false() -> None:
    """无 iframe 边界框时图像挑战返回假。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    iframe = MagicMock()
    iframe.bounding_box.return_value = None
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_screenshot_failure_returns_false() -> None:
    """iframe 截图失败时图像挑战返回假。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.side_effect = RuntimeError("snapshot failed")
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_drag_prompt_skipped() -> None:
    """回归（2026-11-14 hCaptcha 实测）：拖拽连线类提示词 → 跳过点选求解。

    拖拽放置范式与点选不同，点选求解只会给出错误坐标并烧掉挑战次数——
    显式跳过交人工，且不得调用 solve_click。
    """
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.return_value = b"img"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    with patch.object(solver, "_read_challenge_prompt", return_value="请拖动右侧的线段以完成连线"):
        assert solver._solve_image_challenge(page, info) is False
    img_solver.solve_click.assert_not_called()


def test_solve_image_challenge_solve_click_returns_none_returns_false() -> None:
    """solve_click 返回 None 时图像挑战返回假。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = None
    solver = CaptchaSolver(image_solver=img_solver)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 50, "y": 50, "width": 300, "height": 300}
    iframe.screenshot.return_value = b"fake-png"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_solve_click_exception_returns_false() -> None:
    """solve_click 抛异常时图像挑战返回假。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.side_effect = RuntimeError("llm error")
    solver = CaptchaSolver(image_solver=img_solver)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.return_value = b"fake-png"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_clicks_points_and_returns_true() -> None:
    """图像挑战按点位点击并返回真。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = ClickSolution(
        points=[(10, 20), (30, 40)],
        labels=["A", "B"],
        method="llm",
    )
    solver = CaptchaSolver(image_solver=img_solver, humanize=False)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 100, "y": 200, "width": 300, "height": 300}
    iframe.screenshot.return_value = b"fake-png"
    # frame_locator 调用链用于 _read_challenge_prompt / _submit_challenge
    frame_locator = MagicMock()
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    page.frame_locator.return_value = frame_locator
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)

    result = solver._solve_image_challenge(page, info)

    assert result is True
    # 验证 solve_click 被调用，参数包含截图 bytes 和提示文字
    assert img_solver.solve_click.called
    call_args = img_solver.solve_click.call_args
    assert call_args.args[0] == b"fake-png"
    # 验证点击坐标按 LLM 给出的顺序触发，且加上了 iframe 在视口中的偏移
    expected_clicks = [(110, 220), (130, 240)]  # offset (100,200) + point
    actual_clicks = [call.args for call in page.mouse.click.call_args_list]
    assert actual_clicks == expected_clicks


def test_solve_image_challenge_humanize_adds_delay() -> None:
    """图像挑战开启人性化时点击后加延迟。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = ClickSolution(points=[(5, 5)])
    # humanize=True 会触发 time.sleep，但不应影响结果
    solver = CaptchaSolver(image_solver=img_solver, humanize=True)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.return_value = b"png"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    with patch("web_crawler.ai.captcha.time.sleep"):  # 不真实等待
        result = solver._solve_image_challenge(page, info)
    assert result is True


def test_geetest_detect_offset_no_image_solver_returns_none() -> None:
    """极验偏移检测无图像求解器时返回 None。"""
    solver = CaptchaSolver(image_solver=None)
    page = _make_page({})
    assert solver._geetest_detect_offset(page) is None


def test_geetest_detect_offset_panel_screenshot_failure_returns_none() -> None:
    """极验偏移检测背景 canvas 截图失败时返回 None。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    bg_el = MagicMock()
    bg_el.screenshot.side_effect = RuntimeError("snap fail")
    page = _make_page({".geetest_canvas_bg": bg_el})
    assert solver._geetest_detect_offset(page) is None


def test_geetest_detect_offset_no_slider_element_returns_none() -> None:
    """极验偏移检测无拼图件 canvas 时返回 None。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    bg_el = MagicMock()
    bg_el.screenshot.return_value = b"bg"
    page = _make_page({".geetest_canvas_bg": bg_el})  # 缺 slice canvas
    assert solver._geetest_detect_offset(page) is None


def test_geetest_detect_offset_returns_solver_x() -> None:
    """极验偏移检测返回求解器给出的 x 偏移。"""
    from web_crawler.ai.image_captcha import SliderSolution

    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_slider.return_value = SliderSolution(x=150, method="pillow")
    solver = CaptchaSolver(image_solver=img_solver)
    bg_el = MagicMock()
    bg_el.screenshot.return_value = b"bg"
    slice_el = MagicMock()
    slice_el.screenshot.return_value = b"slice"
    page = _make_page(
        {
            ".geetest_canvas_bg": bg_el,
            ".geetest_canvas_slice": slice_el,
        }
    )
    result = solver._geetest_detect_offset(page)
    assert result == 150.0


def test_geetest_detect_offset_solver_returns_none() -> None:
    """极验偏移检测求解器返回 None 时返回 None。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_slider.return_value = None
    solver = CaptchaSolver(image_solver=img_solver)
    bg_el = MagicMock()
    bg_el.screenshot.return_value = b"bg"
    slice_el = MagicMock()
    slice_el.screenshot.return_value = b"slice"
    page = _make_page(
        {
            ".geetest_canvas_bg": bg_el,
            ".geetest_canvas_slice": slice_el,
        }
    )
    assert solver._geetest_detect_offset(page) is None


# ===========================================================================
# 扩展：辅助函数 _first_query / _sitekey_from_url
# ===========================================================================


def test_first_query_returns_first_hit() -> None:
    """命中第一个选择器即返回。"""
    el = MagicMock()
    page = _make_page({"a": el, "b": MagicMock()})
    assert _first_query(page, ("a", "b")) is el


def test_first_query_skips_none_and_returns_later_hit() -> None:
    """前序选择器返回 None 时继续向后查询。"""
    el = MagicMock()
    page = _make_page({"a": None, "b": el})
    assert _first_query(page, ("a", "b")) is el


def test_first_query_all_miss_returns_none() -> None:
    """_first_query 全部选择器未命中时返回 None。"""
    page = _make_page({})
    assert _first_query(page, ("a", "b")) is None


def test_first_query_exception_treated_as_none() -> None:
    """query_selector 抛错时视为 None，继续后续选择器。"""
    el = MagicMock()
    page = MagicMock()

    def query(sel: str):
        if sel == "a":
            raise RuntimeError("boom")
        return el

    page.query_selector.side_effect = query
    assert _first_query(page, ("a", "b")) is el


def test_first_query_all_raise_returns_none() -> None:
    """_first_query 全部选择器抛异常时返回 None。"""
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("boom")
    assert _first_query(page, ("a", "b")) is None


def test_sitekey_from_url_empty_returns_none() -> None:
    """_sitekey_from_url 空 URL 返回 None。"""
    assert _sitekey_from_url("", "sitekey") is None


def test_sitekey_from_url_none_url_returns_none() -> None:
    """_sitekey_from_url None URL 返回 None。"""
    assert _sitekey_from_url(None, "sitekey") is None  # type: ignore[arg-type]


def test_sitekey_from_url_finds_key() -> None:
    """_sitekey_from_url 从 URL 查询串提取 sitekey。"""
    url = "https://hcaptcha.com/?sitekey=abc123&other=1"
    assert _sitekey_from_url(url, "sitekey") == "abc123"


def test_sitekey_from_url_falls_through_multiple_keys() -> None:
    """首个 key 不存在时继续尝试后续 key。"""
    url = "https://recaptcha.net/?foo=bar&k=SITEKEY_X"
    assert _sitekey_from_url(url, "sitekey", "k") == "SITEKEY_X"


def test_sitekey_from_url_no_match_returns_none() -> None:
    """_sitekey_from_url 无匹配时返回 None。"""
    url = "https://example.com/?foo=bar"
    assert _sitekey_from_url(url, "sitekey") is None


def test_sitekey_from_url_empty_value_skipped() -> None:
    """空值参数被跳过。"""
    url = "https://x.com/?sitekey=&k=REAL"
    assert _sitekey_from_url(url, "sitekey", "k") == "REAL"


# ===========================================================================
# 扩展：CaptchaDetector 各分支
# ===========================================================================


def test_detector_hcaptcha_with_data_sitekey_element() -> None:
    """data-sitekey 元素优先于 URL 解析。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://hcaptcha.com/?sitekey=url_key"
    sitekey_el = MagicMock()
    sitekey_el.get_attribute.return_value = "dom_key"
    page = _make_page({_HCAPTCHA_IFRAME: iframe, "[data-sitekey]": sitekey_el})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.HCAPTCHA
    assert info.site_key == "dom_key"


def test_detector_hcaptcha_empty_src_yields_none_iframe_url() -> None:
    """iframe src 为空时 iframe_url 应为 None。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = ""
    page = _make_page({_HCAPTCHA_IFRAME: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.iframe_url is None
    assert info.site_key is None


def test_detector_turnstile_first_selector() -> None:
    """CaptchaDetector 按首个选择器识别 Turnstile。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://challenges.cloudflare.com/?x=1"
    page = _make_page({_TURNSTILE_IFRAMES[0]: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.TURNSTILE
    assert info.container_selector == _TURNSTILE_IFRAMES[0]
    assert info.iframe_url == "https://challenges.cloudflare.com/?x=1"


def test_detector_turnstile_second_selector() -> None:
    """CaptchaDetector 按次选选择器识别 Turnstile。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://turnstile.example/?sitekey=ts_key"
    page = _make_page({_TURNSTILE_IFRAMES[1]: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.TURNSTILE
    assert info.container_selector == _TURNSTILE_IFRAMES[1]
    assert info.site_key == "ts_key"


def test_detector_turnstile_query_exception_falls_through() -> None:
    """第一个选择器查询抛错时应继续尝试第二个。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = ""
    page = MagicMock()

    def query(sel: str):
        if sel == _TURNSTILE_IFRAMES[0]:
            raise RuntimeError("boom")
        if sel == _TURNSTILE_IFRAMES[1]:
            return iframe
        return None

    page.query_selector.side_effect = query

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.TURNSTILE


def test_detector_recaptcha_v2_anchor_path() -> None:
    """含 /anchor 的 iframe → reCAPTCHA v2。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://recaptcha.google.com/recaptcha/api2/anchor?k=v2key"
    page = _make_page({_RECAPTCHA_IFRAME: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V2
    assert info.site_key == "v2key"


def test_detector_recaptcha_v2_with_data_sitekey() -> None:
    """CaptchaDetector 识别 reCAPTCHA v2 并取 data-sitekey。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://recaptcha.google.com/anchor"
    sitekey_el = MagicMock()
    sitekey_el.get_attribute.return_value = "dom_v2"
    page = _make_page({_RECAPTCHA_IFRAME: iframe, "[data-sitekey]": sitekey_el})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V2
    assert info.site_key == "dom_v2"


def test_detector_recaptcha_v3_enterprise_path() -> None:
    """含 /enterprise/ 且不含 /anchor → reCAPTCHA v3。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://recaptcha.net/recaptcha/enterprise.js?render=v3key"
    page = _make_page({_RECAPTCHA_IFRAME: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V3
    assert info.site_key == "v3key"


def test_detector_recaptcha_v3_render_param() -> None:
    """render=<key>（非 explicit）→ reCAPTCHA v3。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://google.com/recaptcha/api.js?render=v3render"
    page = _make_page({_RECAPTCHA_IFRAME: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V3
    assert info.site_key == "v3render"


def test_detector_recaptcha_v3_render_explicit_is_v2() -> None:
    """render=explicit 不视为 v3（走 v2 路径）。"""
    iframe = MagicMock()
    iframe.get_attribute.return_value = "https://google.com/recaptcha/api.js?render=explicit"
    page = _make_page({_RECAPTCHA_IFRAME: iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V2


def test_detector_geetest_each_selector() -> None:
    """三种极验选择器任一命中即识别为 GEETEST。"""
    for sel in _GEETEST_SELECTORS:
        el = MagicMock()
        page = _make_page({sel: el})
        info = CaptchaDetector().detect(page)
        assert info is not None
        assert info.type is CaptchaType.GEETEST
        assert info.container_selector == sel


def test_detector_geetest_query_exception_falls_through() -> None:
    """极验首个选择器抛错时继续后续选择器。"""
    el = MagicMock()
    page = MagicMock()

    def query(sel: str):
        if sel == _GEETEST_SELECTORS[0]:
            raise RuntimeError("boom")
        if sel == _GEETEST_SELECTORS[1]:
            return el
        return None

    page.query_selector.side_effect = query
    info = CaptchaDetector().detect(page)
    assert info is not None
    assert info.type is CaptchaType.GEETEST


def test_detector_read_data_sitekey_no_element() -> None:
    """_read_data_sitekey 无元素时返回 None。"""
    page = _make_page({})
    assert CaptchaDetector._read_data_sitekey(page) is None


def test_detector_read_data_sitekey_exception_returns_none() -> None:
    """_read_data_sitekey 异常时返回 None。"""
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("boom")
    assert CaptchaDetector._read_data_sitekey(page) is None


def test_detector_priority_hcaptcha_before_turnstile() -> None:
    """同时存在 hcaptcha 与 turnstile 时优先返回 hcaptcha。"""
    hcaptcha_iframe = MagicMock()
    hcaptcha_iframe.get_attribute.return_value = "https://hcaptcha.com/?sitekey=h"
    turnstile_iframe = MagicMock()
    turnstile_iframe.get_attribute.return_value = "https://challenges.cloudflare.com/"
    page = _make_page({_HCAPTCHA_IFRAME: hcaptcha_iframe, _TURNSTILE_IFRAMES[0]: turnstile_iframe})

    info = CaptchaDetector().detect(page)

    assert info is not None
    assert info.type is CaptchaType.HCAPTCHA


# ===========================================================================
# 扩展：CaptchaSolver.solve 调度
# ===========================================================================


def test_solve_none_type_returns_true() -> None:
    """solve 对 NONE 类型直接返回真。"""
    solver = CaptchaSolver()
    info = CaptchaInfo(type=CaptchaType.NONE)
    assert solver.solve(MagicMock(), info) is True


def test_solve_unknown_type_returns_false() -> None:
    """solve 对 UNKNOWN 类型返回假。"""
    solver = CaptchaSolver()
    info = CaptchaInfo(type=CaptchaType.UNKNOWN)
    assert solver.solve(MagicMock(), info) is False


def test_solve_handler_exception_returns_false() -> None:
    """处理器抛错时 solve 捕获并返回 False。"""
    solver = CaptchaSolver()
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    with patch.object(solver, "_solve_turnstile", side_effect=RuntimeError("boom")):
        assert solver.solve(MagicMock(), info) is False


def test_solve_dispatches_turnstile() -> None:
    """solve 将 Turnstile 类型分发到对应方法。"""
    solver = CaptchaSolver()
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    with patch.object(solver, "_solve_turnstile", return_value=True) as mock_fn:
        assert solver.solve(MagicMock(), info) is True
    mock_fn.assert_called_once()


# ===========================================================================
# 扩展：_solve_turnstile
# ===========================================================================


def test_solve_turnstile_auto_token_pass() -> None:
    """首次等待 token 即通过，无需点击。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    with patch.object(solver, "_wait_for_token", return_value=True) as mock_wait:
        result = solver._solve_turnstile(MagicMock(), info)
    assert result is True
    assert mock_wait.call_count == 1


def test_solve_turnstile_click_then_token_pass() -> None:
    """首次失败 → 点击复选框 → 二次等待通过。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    checkbox = MagicMock()
    checkbox.bounding_box.return_value = {"x": 0, "y": 0, "width": 30, "height": 30}
    page = _make_page({'input[type="checkbox"][name="cf-turnstile-response"]': checkbox})
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    with patch.object(solver, "_wait_for_token", side_effect=[False, True]):
        result = solver._solve_turnstile(page, info)
    assert result is True
    page.mouse.click.assert_called_once()


def test_solve_turnstile_no_checkbox_token_fail_returns_false() -> None:
    """无复选框 + token 失败 → False。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    page = _make_page({})  # 无 checkbox
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    with patch.object(solver, "_wait_for_token", return_value=False):
        result = solver._solve_turnstile(page, info)
    assert result is False


def test_solve_turnstile_click_but_token_fail_returns_false() -> None:
    """点击复选框后 token 仍失败 → False。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    checkbox = MagicMock()
    checkbox.bounding_box.return_value = None
    page = _make_page({".cf-turnstile": checkbox})
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    with (
        patch.object(solver, "_wait_for_token", side_effect=[False, False]),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_turnstile(page, info)
    assert result is False


# ===========================================================================
# 扩展：_solve_hcaptcha / _solve_recaptcha_v2 / _solve_recaptcha_v3
# ===========================================================================


def test_solve_hcaptcha_no_checkbox_returns_false() -> None:
    """hCaptcha 无复选框时返回假。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = MagicMock()
    page.frame_locator.side_effect = RuntimeError("no frame")  # _find_hcaptcha_checkbox → None
    assert solver._solve_hcaptcha(page, info) is False


def test_solve_hcaptcha_auto_token_pass() -> None:
    """hCaptcha 自动获取 token 时判定通过。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = MagicMock()
    # _find_hcaptcha_checkbox 返回元素
    checkbox = MagicMock()
    checkbox.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = checkbox
    with (
        patch.object(solver, "_wait_for_token", return_value=True),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_hcaptcha(page, info)
    assert result is True


def test_solve_hcaptcha_image_challenge_path_success() -> None:
    """token 失败但有 image_solver，图片挑战成功 → 二次 token 通过。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    page = MagicMock()
    checkbox = MagicMock()
    checkbox.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = checkbox
    with (
        patch.object(solver, "_wait_for_token", side_effect=[False, True]),
        patch.object(solver, "_solve_image_challenge", return_value=True) as mock_img,
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_hcaptcha(page, info)
    assert result is True
    mock_img.assert_called_once()


def test_solve_hcaptcha_token_fail_no_image_solver_returns_false() -> None:
    """hCaptcha token 失败且无图像求解器时返回假。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = MagicMock()
    checkbox = MagicMock()
    checkbox.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = checkbox
    with (
        patch.object(solver, "_wait_for_token", return_value=False),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_hcaptcha(page, info)
    assert result is False


def test_solve_recaptcha_v2_no_anchor_returns_false() -> None:
    """reCAPTCHA v2 无 anchor 时返回假。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2)
    page = MagicMock()
    page.frame_locator.side_effect = RuntimeError("no frame")  # _find_recaptcha_anchor → None
    assert solver._solve_recaptcha_v2(page, info) is False


def test_solve_recaptcha_v2_auto_token_pass() -> None:
    """reCAPTCHA v2 自动获取 token 时判定通过。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2)
    page = MagicMock()
    anchor = MagicMock()
    anchor.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = anchor
    with (
        patch.object(solver, "_wait_for_token", return_value=True),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_recaptcha_v2(page, info)
    assert result is True


def test_solve_recaptcha_v2_image_challenge_path_success() -> None:
    """reCAPTCHA v2 图像挑战路径成功（挑战 iframe 可见时才走图像求解）。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2, container_selector=_RECAPTCHA_IFRAME)
    page = MagicMock()
    anchor = MagicMock()
    anchor.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = anchor
    # 挑战 iframe 可见（风控放行）：_recaptcha_challenge_visible 依赖
    # query_selector('iframe[src*="bframe"]') 的 bounding_box
    bframe = MagicMock()
    bframe.bounding_box.return_value = {"x": 10.0, "y": 300.0, "width": 300.0, "height": 150.0}
    page.query_selector.side_effect = lambda sel: bframe if "bframe" in sel else None
    with (
        patch.object(solver, "_wait_for_token", side_effect=[False, True]),
        patch.object(solver, "_solve_image_challenge", return_value=True),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_recaptcha_v2(page, info)
    assert result is True


def test_solve_recaptcha_v2_risk_gated_returns_false_early() -> None:
    """回归（2026-11-14 Google demo 实测）：风控拦截时挑战 iframe 停在屏外，
    应提前显式失败（不空跑图片挑战）。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2, container_selector=_RECAPTCHA_IFRAME)
    page = MagicMock()
    anchor = MagicMock()
    anchor.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = anchor
    # 挑战 iframe 停在屏外（y=-9999，实测的风控拦截特征）
    bframe = MagicMock()
    bframe.bounding_box.return_value = {"x": 1.0, "y": -9999.0, "width": 300.0, "height": 150.0}
    page.query_selector.side_effect = lambda sel: bframe if "bframe" in sel else None
    with (
        patch.object(solver, "_wait_for_token", return_value=False),
        patch.object(solver, "_solve_image_challenge") as mock_challenge,  # 不应被调用
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_recaptcha_v2(page, info)
    assert result is False
    mock_challenge.assert_not_called()


def test_solve_recaptcha_v2_token_fail_no_image_solver_returns_false() -> None:
    """reCAPTCHA v2 token 失败且无图像求解器时返回假。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2)
    page = MagicMock()
    anchor = MagicMock()
    anchor.bounding_box.return_value = None
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = anchor
    with (
        patch.object(solver, "_wait_for_token", return_value=False),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        result = solver._solve_recaptcha_v2(page, info)
    assert result is False


def test_solve_recaptcha_v3_waits_for_token() -> None:
    """v3 是无感验证，直接等 token。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V3)
    with patch.object(solver, "_wait_for_token", return_value=True) as mock_wait:
        result = solver._solve_recaptcha_v3(MagicMock(), info)
    assert result is True
    # v3 用全部 max_wait 等待
    assert mock_wait.call_args.kwargs["timeout"] == 10.0


def test_solve_recaptcha_v3_token_timeout_returns_false() -> None:
    """reCAPTCHA v3 token 超时时返回假。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V3)
    with patch.object(solver, "_wait_for_token", return_value=False):
        assert solver._solve_recaptcha_v3(MagicMock(), info) is False


# ===========================================================================
# 扩展：_solve_geetest
# ===========================================================================


def test_solve_geetest_no_slider_returns_false() -> None:
    """极验无滑块时返回假。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    page = _make_page({})  # 无滑块
    with patch.object(solver, "_wait_for_token", return_value=False):
        assert solver._solve_geetest(page, info) is False


def test_solve_geetest_no_bounding_box_returns_false() -> None:
    """极验无滑块边界框时返回假。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.return_value = None
    page = _make_page({".geetest_slider_button": slider})
    with patch.object(solver, "_wait_for_token", return_value=False):
        assert solver._solve_geetest(page, info) is False


def test_solve_geetest_bounding_box_exception_returns_false() -> None:
    """bounding_box 抛错 → box=None → False。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.side_effect = RuntimeError("snap fail")
    page = _make_page({".geetest_slider_button": slider})
    with patch.object(solver, "_wait_for_token", return_value=False):
        assert solver._solve_geetest(page, info) is False


def test_solve_geetest_with_image_solver_no_slider_returns_false() -> None:
    """image_solver 已注入但页面上无滑块元素 → 交人工返回 False。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    page = _make_page({})  # 无滑块元素
    assert solver._solve_geetest(page, info) is False


def test_solve_geetest_with_image_solver_bounding_box_exception_returns_false() -> None:
    """image_solver 已注入但 bounding_box 抛错 → box=None → 交人工返回 False。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.side_effect = RuntimeError("snap fail")
    page = _make_page({".geetest_slider_button": slider})
    assert solver._solve_geetest(page, info) is False


def test_solve_geetest_with_image_solver_no_bounding_box_returns_false() -> None:
    """image_solver 已注入但 bounding_box 返回 None → 交人工返回 False。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.return_value = None
    page = _make_page({".geetest_slider_button": slider})
    assert solver._solve_geetest(page, info) is False


def test_solve_geetest_with_image_solver_offset_drags_and_passes() -> None:
    """image_solver 识别缺口偏移 → 按按钮半宽修正后拖拽 → token 通过。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.return_value = {"x": 10, "y": 20, "width": 40, "height": 40}
    page = _make_page({".geetest_slider_button": slider})
    with (
        patch.object(solver, "_geetest_detect_offset", return_value=250.0),
        patch.object(solver, "_humanize_drag") as mock_drag,
        patch.object(solver, "_wait_for_token", return_value=True),
    ):
        result = solver._solve_geetest(page, info)
    assert result is True
    mock_drag.assert_called_once()
    # 按钮半宽修正：拖拽距离 = 缺口偏移 250 - 按钮半宽 (40/2=20) = 230
    start, end = mock_drag.call_args.args[1:]
    assert end[0] == start[0] + 230.0


def test_solve_geetest_no_image_solver_hands_off() -> None:
    """无 image_solver 时不随机盲拖，直接交人工（返回 False）。"""
    solver = CaptchaSolver(max_wait=10.0, humanize=False)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.return_value = {"x": 0, "y": 0, "width": 50, "height": 50}
    page = _make_page({".geetest_slider_button": slider})
    with (
        patch.object(solver, "_humanize_drag") as mock_drag,
        patch.object(solver, "_wait_for_token") as mock_wait,
    ):
        result = solver._solve_geetest(page, info)
    assert result is False
    mock_drag.assert_not_called()
    mock_wait.assert_not_called()


def test_solve_geetest_offset_failure_hands_off() -> None:
    """image_solver 存在但缺口识别失败 → 交人工，不随机拖拽。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.return_value = {"x": 10, "y": 20, "width": 40, "height": 40}
    page = _make_page({".geetest_slider_button": slider})
    with (
        patch.object(solver, "_geetest_detect_offset", return_value=None),
        patch.object(solver, "_humanize_drag") as mock_drag,
        patch.object(solver, "_wait_for_token") as mock_wait,
    ):
        result = solver._solve_geetest(page, info)
    assert result is False
    mock_drag.assert_not_called()
    mock_wait.assert_not_called()


def test_solve_geetest_token_fail_returns_false() -> None:
    """极验 token 失败时返回假。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(max_wait=10.0, humanize=False, image_solver=img_solver)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    slider = MagicMock()
    slider.bounding_box.return_value = {"x": 0, "y": 0, "width": 50, "height": 50}
    page = _make_page({".geetest_slider_button": slider})
    with (
        patch.object(solver, "_geetest_detect_offset", return_value=280.0),
        patch.object(solver, "_humanize_drag"),
        patch.object(solver, "_wait_for_token", return_value=False),
    ):
        result = solver._solve_geetest(page, info)
    assert result is False


def test_geetest_detect_offset_solver_exception_returns_none() -> None:
    """solve_slider 抛错 → 返回 None。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_slider.side_effect = RuntimeError("llm fail")
    solver = CaptchaSolver(image_solver=img_solver)
    panel = MagicMock()
    panel.screenshot.return_value = b"bg"
    slider_el = MagicMock()
    slider_el.screenshot.return_value = b"slider"
    page = _make_page({".geetest_panel": panel, ".geetest_slider_button": slider_el})
    assert solver._geetest_detect_offset(page) is None


def test_geetest_detect_offset_slider_screenshot_exception_returns_none() -> None:
    """slice canvas 截图抛错 → 返回 None。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    bg_el = MagicMock()
    bg_el.screenshot.return_value = b"bg"
    slice_el = MagicMock()
    slice_el.screenshot.side_effect = RuntimeError("snap fail")
    page = _make_page({".geetest_canvas_bg": bg_el, ".geetest_canvas_slice": slice_el})
    assert solver._geetest_detect_offset(page) is None


# ===========================================================================
# 扩展：_wait_for_token
# ===========================================================================


def _make_token_element(value: str = "token123") -> MagicMock:
    """构造一个 evaluate 返回 token 值的元素。"""
    el = MagicMock()
    el.evaluate.return_value = value
    return el


def test_wait_for_token_found_in_textarea() -> None:
    """_wait_for_token 从 textarea 找到 token。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    el = _make_token_element("h-captcha-token")
    page = _make_page({'textarea[name="h-captcha-response"]': el})
    assert solver._wait_for_token(page, info, timeout=5.0) is True


def test_wait_for_token_found_in_input() -> None:
    """_wait_for_token 从 input 找到 token。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    el = _make_token_element("cf-token")
    page = _make_page({'input[name="cf-turnstile-response"]': el})
    assert solver._wait_for_token(page, info, timeout=5.0) is True


def test_wait_for_token_evaluate_exception_falls_back_to_attribute() -> None:
    """evaluate 抛错时用 get_attribute 兜底。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2)
    el = MagicMock()
    el.evaluate.side_effect = RuntimeError("no context")
    el.get_attribute.return_value = "attr-token"
    page = _make_page({'textarea[name="g-recaptcha-response"]': el})
    assert solver._wait_for_token(page, info, timeout=5.0) is True


def test_wait_for_token_empty_value_times_out_returns_false() -> None:
    """token 值为空 → 超时返回 False（timeout=0 避免真实等待）。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    el = _make_token_element("")  # 空值
    page = _make_page({'textarea[name="h-captcha-response"]': el})
    with patch("web_crawler.ai.captcha.time.sleep"):
        assert solver._wait_for_token(page, info, timeout=0.0) is False


def test_wait_for_token_no_element_times_out_returns_false() -> None:
    """_wait_for_token 无元素时超时返回假。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = _make_page({})  # 无元素
    with patch("web_crawler.ai.captcha.time.sleep"):
        assert solver._wait_for_token(page, info, timeout=0.0) is False


def test_wait_for_token_query_exception_times_out_returns_false() -> None:
    """query_selector 抛错时视为 None，超时返回 False。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("boom")
    with patch("web_crawler.ai.captcha.time.sleep"):
        assert solver._wait_for_token(page, info, timeout=0.0) is False


def test_wait_for_token_geetest_success_selector_returns_true() -> None:
    """极验类型用通用成功标记，命中即返回 True。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    el = MagicMock()
    page = _make_page({".geetest_success_radar_tip": el})
    assert solver._wait_for_token(page, info, timeout=5.0) is True


def test_wait_for_token_geetest_no_success_times_out_returns_false() -> None:
    """_wait_for_token 极验无成功标志时超时返回假。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    page = _make_page({})
    with patch("web_crawler.ai.captcha.time.sleep"):
        assert solver._wait_for_token(page, info, timeout=0.0) is False


def test_wait_for_token_unknown_type_uses_geetest_path() -> None:
    """UNKNOWN 类型无 token 字段，走通用成功标记路径。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.UNKNOWN)
    el = MagicMock()
    page = _make_page({".geetest_commit_tip": el})
    assert solver._wait_for_token(page, info, timeout=5.0) is True


def test_wait_for_token_geetest_polls_then_times_out() -> None:
    """GEETEST 轮询循环执行 sleep 后超时返回 False。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.GEETEST)
    page = _make_page({})
    # monotonic: deadline=0, first check=0(<0 False → 进入循环), second check=100(>=0 → 退出)
    monotonic_values = iter([0.0, 0.0, 100.0])
    with (
        patch("web_crawler.ai.captcha.time.monotonic", side_effect=lambda: next(monotonic_values)),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        assert solver._wait_for_token(page, info, timeout=0.001) is False


def test_wait_for_token_main_loop_sleeps_then_times_out() -> None:
    """主 token 循环执行 sleep 后超时返回 False。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = _make_page({})
    # monotonic: deadline=0, first check=0, second check=100
    monotonic_values = iter([0.0, 0.0, 100.0])
    with (
        patch("web_crawler.ai.captcha.time.monotonic", side_effect=lambda: next(monotonic_values)),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        assert solver._wait_for_token(page, info, timeout=0.001) is False


def test_wait_for_token_query_exception_in_loop() -> None:
    """主循环中 query_selector 抛异常时 el 设为 None，继续轮询。"""
    solver = CaptchaSolver(max_wait=10.0)
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("boom")
    # monotonic: deadline=0, first check=0, second check=100
    monotonic_values = iter([0.0, 0.0, 100.0])
    with (
        patch("web_crawler.ai.captcha.time.monotonic", side_effect=lambda: next(monotonic_values)),
        patch("web_crawler.ai.captcha.time.sleep"),
    ):
        assert solver._wait_for_token(page, info, timeout=0.001) is False


# ===========================================================================
# 扩展：_humanize_click / _humanize_drag / _bezier_points
# ===========================================================================


def test_humanize_click_with_bounding_box_humanize_off() -> None:
    """humanize=False + 有 bounding_box → 直接 mouse.click。"""
    solver = CaptchaSolver(humanize=False)
    selector = MagicMock()
    selector.bounding_box.return_value = {"x": 100, "y": 100, "width": 20, "height": 20}
    page = MagicMock()
    with patch("web_crawler.ai.captcha.random.uniform", return_value=0.0):
        solver._humanize_click(page, selector)
    page.mouse.click.assert_called_once()
    # 中心点 110, 110 + 偏移 0
    call_args = page.mouse.click.call_args.args
    assert call_args == (110.0, 110.0)


def test_humanize_click_with_bounding_box_humanize_on() -> None:
    """humanize=True + 有 bounding_box → 贝塞尔移动 + 点击 + sleep。"""
    solver = CaptchaSolver(humanize=True)
    selector = MagicMock()
    selector.bounding_box.return_value = {"x": 0, "y": 0, "width": 10, "height": 10}
    page = MagicMock()
    with (
        patch.object(solver, "_bezier_move") as mock_bezier,
        patch("web_crawler.ai.captcha.time.sleep"),
        patch("web_crawler.ai.captcha.random.uniform", return_value=2.0),
    ):
        solver._humanize_click(page, selector)
    mock_bezier.assert_called_once()
    page.mouse.click.assert_called_once()


def test_humanize_click_no_bounding_box_falls_back_to_element_click() -> None:
    """无 bounding_box → 退化为元素原生 click。"""
    solver = CaptchaSolver(humanize=False)
    selector = MagicMock()
    selector.bounding_box.return_value = None
    page = MagicMock()
    solver._humanize_click(page, selector)
    selector.click.assert_called_once()


def test_humanize_click_no_bounding_box_humanize_on_sleeps() -> None:
    """无 bounding_box + humanize=True → 元素 click + sleep。"""
    solver = CaptchaSolver(humanize=True)
    selector = MagicMock()
    selector.bounding_box.return_value = None
    page = MagicMock()
    with patch("web_crawler.ai.captcha.time.sleep"):
        solver._humanize_click(page, selector)
    selector.click.assert_called_once()


def test_humanize_click_no_bounding_box_element_click_exception_swallows() -> None:
    """元素 click 抛错时静默返回。"""
    solver = CaptchaSolver(humanize=False)
    selector = MagicMock()
    selector.bounding_box.return_value = None
    selector.click.side_effect = RuntimeError("detached")
    page = MagicMock()
    # 不应抛错
    solver._humanize_click(page, selector)


def test_humanize_drag_calls_mouse_sequence() -> None:
    """_humanize_drag 应依次调用 move/down/move.../up。"""
    solver = CaptchaSolver(humanize=True)
    page = MagicMock()
    with (
        patch("web_crawler.ai.captcha.time.sleep"),
        patch("web_crawler.ai.captcha.random.uniform", return_value=0.1),
    ):
        solver._humanize_drag(page, (0.0, 0.0), (100.0, 0.0))
    page.mouse.move.assert_called()
    page.mouse.down.assert_called_once()
    page.mouse.up.assert_called_once()


def test_bezier_points_returns_steps_plus_one_points() -> None:
    """贝塞尔曲线应返回 steps+1 个点（含起止）。"""
    points = CaptchaSolver._bezier_points((0.0, 0.0), (100.0, 0.0), steps=10)
    assert len(points) == 11
    # 起点
    assert points[0] == (0.0, 0.0)
    # 终点
    assert points[-1] == (100.0, 0.0)


def test_bezier_points_zero_distance_handles_degenerate_norm() -> None:
    """起止重合时 norm<1e-6，控制点偏移为 0，不抛错。"""
    points = CaptchaSolver._bezier_points((50.0, 50.0), (50.0, 50.0), steps=5)
    assert len(points) == 6


def test_bezier_move_calls_mouse_move_repeatedly() -> None:
    """_bezier_move 应多次调用 page.mouse.move。"""
    solver = CaptchaSolver(humanize=True)
    page = MagicMock()
    with (
        patch("web_crawler.ai.captcha.time.sleep"),
        patch("web_crawler.ai.captcha.random.uniform", return_value=0.01),
    ):
        solver._bezier_move(page, 200.0, 200.0)
    assert page.mouse.move.call_count >= 1


# ===========================================================================
# 扩展：_find_hcaptcha_checkbox / _find_recaptcha_anchor
# ===========================================================================


def test_find_hcaptcha_checkbox_returns_element() -> None:
    """_find_hcaptcha_checkbox 返回复选框元素。"""
    page = MagicMock()
    el = MagicMock()
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = el
    assert CaptchaSolver._find_hcaptcha_checkbox(page) is el


def test_find_hcaptcha_checkbox_exception_returns_none() -> None:
    """_find_hcaptcha_checkbox 异常时返回 None。"""
    page = MagicMock()
    page.frame_locator.side_effect = RuntimeError("no frame")
    assert CaptchaSolver._find_hcaptcha_checkbox(page) is None


def test_find_recaptcha_anchor_returns_element() -> None:
    """_find_recaptcha_anchor 返回 anchor 元素。"""
    page = MagicMock()
    el = MagicMock()
    page.frame_locator.return_value.locator.return_value.element_handle.return_value = el
    assert CaptchaSolver._find_recaptcha_anchor(page) is el


def test_find_recaptcha_anchor_exception_returns_none() -> None:
    """_find_recaptcha_anchor 异常时返回 None。"""
    page = MagicMock()
    page.frame_locator.return_value.locator.side_effect = RuntimeError("no frame")
    assert CaptchaSolver._find_recaptcha_anchor(page) is None


# ===========================================================================
# 扩展：_read_challenge_prompt / _submit_challenge / _find_challenge_frame
# ===========================================================================


def test_read_challenge_prompt_hcaptcha_returns_text() -> None:
    """_read_challenge_prompt 读取 hCaptcha 提示文本。"""
    page = MagicMock()
    frame = MagicMock()
    loc = MagicMock()
    loc.text_content.return_value = "请点击所有自行车"
    frame.locator.return_value.first = loc
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert CaptchaSolver._read_challenge_prompt(page, info) == "请点击所有自行车"


def test_read_challenge_prompt_recaptcha_v2_returns_text() -> None:
    """_read_challenge_prompt 读取 reCAPTCHA v2 提示文本。"""
    page = MagicMock()
    frame = MagicMock()
    loc = MagicMock()
    loc.text_content.return_value = "select all traffic lights"
    frame.locator.return_value.first = loc
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2, container_selector=_RECAPTCHA_IFRAME)
    assert CaptchaSolver._read_challenge_prompt(page, info) == "select all traffic lights"


def test_read_challenge_prompt_no_selector_map_returns_empty() -> None:
    """不在 selector_map 中的类型（如 TURNSTILE）返回空串。"""
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.TURNSTILE, container_selector=_TURNSTILE_IFRAMES[0])
    assert CaptchaSolver._read_challenge_prompt(page, info) == ""


def test_read_challenge_prompt_no_container_selector_returns_empty() -> None:
    """_read_challenge_prompt 无容器选择器时返回空。"""
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=None)
    assert CaptchaSolver._read_challenge_prompt(page, info) == ""


def test_read_challenge_prompt_frame_locator_exception_returns_empty() -> None:
    """_read_challenge_prompt frame_locator 异常时返回空。"""
    page = MagicMock()
    page.frame_locator.side_effect = RuntimeError("no frame")
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert CaptchaSolver._read_challenge_prompt(page, info) == ""


def test_read_challenge_prompt_all_text_empty_returns_empty() -> None:
    """所有选择器 text_content 为空时返回空串。"""
    page = MagicMock()
    frame = MagicMock()
    loc = MagicMock()
    loc.text_content.return_value = ""  # 空
    frame.locator.return_value.first = loc
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert CaptchaSolver._read_challenge_prompt(page, info) == ""


def test_submit_challenge_hcaptcha_clicks_button() -> None:
    """_submit_challenge 点击 hCaptcha 提交按钮。"""
    page = MagicMock()
    frame = MagicMock()
    btn = MagicMock()
    frame.locator.return_value.first = btn
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    CaptchaSolver._submit_challenge(page, info)
    btn.click.assert_called_once()


def test_submit_challenge_recaptcha_v2_clicks_button() -> None:
    """_submit_challenge 点击 reCAPTCHA v2 提交按钮。"""
    page = MagicMock()
    frame = MagicMock()
    btn = MagicMock()
    frame.locator.return_value.first = btn
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.RECAPTCHA_V2, container_selector=_RECAPTCHA_IFRAME)
    CaptchaSolver._submit_challenge(page, info)
    btn.click.assert_called_once()


def test_submit_challenge_no_selector_map_does_nothing() -> None:
    """不在 selector_map 的类型不做任何操作。"""
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.TURNSTILE, container_selector=_TURNSTILE_IFRAMES[0])
    CaptchaSolver._submit_challenge(page, info)
    page.frame_locator.assert_not_called()


def test_submit_challenge_no_container_selector_does_nothing() -> None:
    """_submit_challenge 无容器选择器时不操作。"""
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=None)
    CaptchaSolver._submit_challenge(page, info)
    page.frame_locator.assert_not_called()


def test_submit_challenge_frame_locator_exception_swallows() -> None:
    """_submit_challenge frame_locator 异常时吞掉。"""
    page = MagicMock()
    page.frame_locator.side_effect = RuntimeError("no frame")
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    # 不应抛错
    CaptchaSolver._submit_challenge(page, info)


def test_submit_challenge_all_buttons_fail_silently() -> None:
    """所有提交按钮 click 都抛错时静默。"""
    page = MagicMock()
    frame = MagicMock()
    btn = MagicMock()
    btn.click.side_effect = RuntimeError("detached")
    frame.locator.return_value.first = btn
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    CaptchaSolver._submit_challenge(page, info)  # 不抛错


def test_find_challenge_frame_returns_element() -> None:
    """_find_challenge_frame 返回挑战框架元素。"""
    page = MagicMock()
    el = MagicMock()
    page.query_selector.return_value = el
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert CaptchaSolver._find_challenge_frame(page, info) is el


def test_find_challenge_frame_no_container_returns_none() -> None:
    """_find_challenge_frame 无容器选择器时返回 None。"""
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=None)
    assert CaptchaSolver._find_challenge_frame(page, info) is None


def test_find_challenge_frame_exception_returns_none() -> None:
    """_find_challenge_frame 异常时返回 None。"""
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("boom")
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert CaptchaSolver._find_challenge_frame(page, info) is None


def test_solve_image_challenge_bounding_box_exception_returns_false() -> None:
    """bounding_box 抛错 → box=None → False。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    iframe = MagicMock()
    iframe.bounding_box.side_effect = RuntimeError("detached")
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_mouse_click_exception_returns_false() -> None:
    """点击坐标抛错 → 返回 False。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = ClickSolution(points=[(10, 20)])
    solver = CaptchaSolver(image_solver=img_solver, humanize=False)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.return_value = b"png"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    page.mouse.click.side_effect = RuntimeError("detached")
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_empty_points_returns_false() -> None:
    """solve_click 返回空 points → False。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = ClickSolution(points=[])
    solver = CaptchaSolver(image_solver=img_solver, humanize=False)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.return_value = b"png"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    assert solver._solve_image_challenge(page, info) is False


def test_solve_image_challenge_reads_prompt_from_page() -> None:
    """_read_challenge_prompt 命中提示文字时传给 solve_click。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = ClickSolution(points=[(1, 2)])
    solver = CaptchaSolver(image_solver=img_solver, humanize=False)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 0, "y": 0, "width": 100, "height": 100}
    iframe.screenshot.return_value = b"png"
    frame = MagicMock()
    loc = MagicMock()
    loc.text_content.return_value = "点击所有猫"
    frame.locator.return_value.first = loc
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    result = solver._solve_image_challenge(page, info)
    assert result is True
    # solve_click 第二个参数应是提示文字
    assert img_solver.solve_click.call_args.args[1] == "点击所有猫"


# ===========================================================================
# 扩展：CaptchaManager.handle（检测到验证码的分支）
# ===========================================================================


def test_captcha_manager_handle_with_captcha_calls_solver() -> None:
    """检测到验证码时调用 solver.solve。"""
    manager = CaptchaManager()
    info = CaptchaInfo(type=CaptchaType.TURNSTILE)
    page = MagicMock()
    with (
        patch.object(manager.detector, "detect", return_value=info),
        patch.object(manager.solver, "solve", return_value=True) as mock_solve,
    ):
        result = manager.handle(page)
    assert result is True
    mock_solve.assert_called_once_with(page, info)


def test_captcha_manager_handle_solver_returns_false() -> None:
    """solver 返回 False 时 manager.handle 返回 False。"""
    manager = CaptchaManager()
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA)
    page = MagicMock()
    with (
        patch.object(manager.detector, "detect", return_value=info),
        patch.object(manager.solver, "solve", return_value=False),
    ):
        result = manager.handle(page)
    assert result is False


def test_captcha_manager_handle_none_info_returns_true() -> None:
    """未检测到验证码（info=None）时返回 True。"""
    manager = CaptchaManager()
    page = MagicMock()
    with patch.object(manager.detector, "detect", return_value=None):
        assert manager.handle(page) is True


def test_captcha_manager_handle_none_type_returns_true() -> None:
    """检测到 NONE 类型时返回 True（无需处理）。"""
    manager = CaptchaManager()
    page = MagicMock()
    info = CaptchaInfo(type=CaptchaType.NONE)
    with (
        patch.object(manager.detector, "detect", return_value=info),
        patch.object(manager.solver, "solve") as mock_solve,
    ):
        assert manager.handle(page) is True
    mock_solve.assert_not_called()


# ===========================================================================
# 扩展：补充边界分支（提升覆盖率）
# ===========================================================================


def test_geetest_detect_offset_image_solver_but_no_panel_returns_none() -> None:
    """image_solver 已注入但页面上无极验面板 → panel None → 返回 None。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    solver = CaptchaSolver(image_solver=img_solver)
    page = _make_page({})  # 无 geetest 面板
    assert solver._geetest_detect_offset(page) is None


def test_read_challenge_prompt_text_content_exception_returns_empty() -> None:
    """text_content 抛错时该选择器视为无文本，继续后续选择器。"""
    page = MagicMock()
    frame = MagicMock()
    # 第一次 locator().first.text_content 抛错，第二次返回文本
    failing_loc = MagicMock()
    failing_loc.first.text_content.side_effect = RuntimeError("timeout")
    good_loc = MagicMock()
    good_loc.first.text_content.return_value = "最终提示"
    frame.locator.side_effect = [failing_loc, good_loc]
    page.frame_locator.return_value = frame
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)
    result = CaptchaSolver._read_challenge_prompt(page, info)
    assert result == "最终提示"


def test_humanize_click_bounding_box_exception_falls_back_to_none() -> None:
    """bounding_box() 抛错时 box=None，退化为元素 click 路径。"""
    solver = CaptchaSolver(humanize=False)
    selector = MagicMock()
    selector.bounding_box.side_effect = RuntimeError("detached")
    page = MagicMock()
    solver._humanize_click(page, selector)
    # box=None 分支 → 调用元素原生 click
    selector.click.assert_called_once()


def test_humanize_click_bounding_box_exception_humanize_on_sleeps() -> None:
    """bounding_box 抛错 + humanize=True → 元素 click + sleep。"""
    solver = CaptchaSolver(humanize=True)
    selector = MagicMock()
    selector.bounding_box.side_effect = RuntimeError("detached")
    page = MagicMock()
    with patch("web_crawler.ai.captcha.time.sleep"):
        solver._humanize_click(page, selector)
    selector.click.assert_called_once()


# ===========================================================================
# 回归：点击坐标钳制到 iframe 范围
# ===========================================================================


def test_solve_image_challenge_clamps_out_of_bounds_coords() -> None:
    """LLM 返回越界坐标时钳制到 iframe 可视范围内再点击。"""
    img_solver = MagicMock(spec=ImageCaptchaSolver)
    img_solver.solve_click.return_value = ClickSolution(points=[(5000, 5000)])
    solver = CaptchaSolver(image_solver=img_solver, humanize=False)
    iframe = MagicMock()
    iframe.bounding_box.return_value = {"x": 100, "y": 200, "width": 300, "height": 300}
    iframe.screenshot.return_value = b"png"
    page = _make_page({_HCAPTCHA_IFRAME: iframe})
    info = CaptchaInfo(type=CaptchaType.HCAPTCHA, container_selector=_HCAPTCHA_IFRAME)

    result = solver._solve_image_challenge(page, info)

    assert result is True
    # offset(100,200) + 钳制后 (299,299) → (399,499)
    assert page.mouse.click.call_args.args == (399.0, 499.0)


# ===========================================================================
# 回归：hcaptcha/recaptcha 探测分支的 query_selector 异常保护
# ===========================================================================


def test_detector_hcaptcha_query_exception_returns_none() -> None:
    """hcaptcha 分支 query_selector 抛错应返回 None 而非向上抛。"""
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("context destroyed")
    assert CaptchaDetector()._detect_hcaptcha(page) is None


def test_detector_recaptcha_query_exception_returns_none() -> None:
    """recaptcha 分支 query_selector 抛错应返回 None 而非向上抛。"""
    page = MagicMock()
    page.query_selector.side_effect = RuntimeError("context destroyed")
    assert CaptchaDetector()._detect_recaptcha(page) is None


# ===========================================================================
# 异步页面版探测（Playwright async API）：与同步版语义一致，全程 await
# ===========================================================================


class _AsyncEl:
    """异步元素桩：只实现 get_attribute。"""

    def __init__(self, attrs: dict[str, str]) -> None:
        self._attrs = attrs

    async def get_attribute(self, name: str) -> str | None:
        return self._attrs.get(name)


class _AsyncPage:
    """异步页面桩：按 selector 返回预设元素，未登记的 selector 返回 None。"""

    def __init__(self, selector_map: dict[str, _AsyncEl]) -> None:
        self._map = selector_map

    async def query_selector(self, selector: str) -> _AsyncEl | None:
        return self._map.get(selector)


async def test_detect_async_no_captcha() -> None:
    """异步版：页面上无验证码特征元素时返回 None。"""
    assert await CaptchaDetector().detect_async(_AsyncPage({})) is None


async def test_detect_async_hcaptcha() -> None:
    """异步版：识别 hCaptcha iframe 并从 URL 取到 sitekey。"""
    page = _AsyncPage({_HCAPTCHA_IFRAME: _AsyncEl({"src": "https://hcaptcha.com/?sitekey=abc"})})
    info = await CaptchaDetector().detect_async(page)
    assert info is not None
    assert info.type is CaptchaType.HCAPTCHA
    assert info.site_key == "abc"
    assert info.container_selector == _HCAPTCHA_IFRAME


async def test_detect_async_turnstile_second_selector() -> None:
    """异步版：首个 Turnstile 选择器未命中时回退到次选。"""
    src = "https://challenges.cloudflare.com/turnstile?sitekey=k2"
    page = _AsyncPage({_TURNSTILE_IFRAMES[1]: _AsyncEl({"src": src})})
    info = await CaptchaDetector().detect_async(page)
    assert info is not None
    assert info.type is CaptchaType.TURNSTILE
    assert info.site_key == "k2"
    assert info.container_selector == _TURNSTILE_IFRAMES[1]


async def test_detect_async_recaptcha_v3() -> None:
    """异步版：URL 带 render= 时判定为 reCAPTCHA v3。"""
    page = _AsyncPage({_RECAPTCHA_IFRAME: _AsyncEl({"src": "https://g.com/api.js?render=k3"})})
    info = await CaptchaDetector().detect_async(page)
    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V3
    assert info.site_key == "k3"


async def test_detect_async_recaptcha_v2() -> None:
    """异步版：anchor 入口判定为 reCAPTCHA v2，sitekey 取 k 参数。"""
    page = _AsyncPage({_RECAPTCHA_IFRAME: _AsyncEl({"src": "https://g.com/api2/anchor?k=k2"})})
    info = await CaptchaDetector().detect_async(page)
    assert info is not None
    assert info.type is CaptchaType.RECAPTCHA_V2
    assert info.site_key == "k2"


async def test_detect_async_recaptcha_v2_reads_data_sitekey() -> None:
    """异步版：URL 无 sitekey 时回退到页面上的 data-sitekey 元素。"""
    page = _AsyncPage(
        {
            _RECAPTCHA_IFRAME: _AsyncEl({"src": "https://g.com/api2/anchor"}),
            "[data-sitekey]": _AsyncEl({"data-sitekey": "from-dom"}),
        }
    )
    info = await CaptchaDetector().detect_async(page)
    assert info is not None
    assert info.site_key == "from-dom"


async def test_detect_async_geetest() -> None:
    """异步版：识别 GeeTest 容器选择器。"""
    page = _AsyncPage({_GEETEST_SELECTORS[0]: _AsyncEl({})})
    info = await CaptchaDetector().detect_async(page)
    assert info is not None
    assert info.type is CaptchaType.GEETEST
    assert info.container_selector == _GEETEST_SELECTORS[0]


async def test_detect_async_probe_errors_are_tolerated() -> None:
    """异步版：query_selector 抛错按未命中处理，不向上冒泡。"""

    class _BoomPage:
        async def query_selector(self, selector: str) -> None:
            raise RuntimeError("context destroyed")

    assert await CaptchaDetector().detect_async(_BoomPage()) is None
