"""Local mock tests for TikTok overlay dismissal, iQIYI upload entry/input lookup,
Baijiahao creation-declaration pre-check, and runner error summary preservation."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("SAU_UPSTREAM_DATA_DIR", tempfile.mkdtemp(prefix="sadou_test_upstream_"))

VENDORED = str(Path(__file__).resolve().parents[1] / "src" / "sadou" / "vendor" / "upstream_sau")
if VENDORED not in sys.path:
    sys.path.insert(0, VENDORED)

from sadou.sau_runner import (
    _infer_progress_from_log_line,
    _pick_error_summary_line,
    _should_emit_fallback_commit,
)
from uploader.baijiahao_uploader import main as bjh_mod
from uploader.iqiyi_uploader import main as iqiyi_mod
from uploader.tk_uploader.studio import TikTokStudioUploader


class _FakeLocator:
    def __init__(
        self,
        *,
        visible: bool = False,
        present: bool = True,
        text: str = "",
        accept: str | None = None,
        on_click=None,
    ) -> None:
        self._visible = visible
        self._present = present
        self._text = text
        self._accept = accept
        self._on_click = on_click
        self.first = self

    def nth(self, _idx: int) -> "_FakeLocator":
        return self

    async def count(self) -> int:
        return 1 if self._present else 0

    async def is_visible(self, **_kwargs: Any) -> bool:
        return self._visible

    async def wait_for(self, **_kwargs: Any) -> None:
        if not self._present and not self._visible:
            raise TimeoutError("not visible")

    async def scroll_into_view_if_needed(self, **_kwargs: Any) -> None:
        return None

    async def click(self, **_kwargs: Any) -> None:
        if self._on_click is not None:
            self._on_click()

    async def inner_text(self, **_kwargs: Any) -> str:
        return self._text

    async def get_attribute(self, name: str, **_kwargs: Any) -> str | None:
        if name == "accept":
            return self._accept
        return None


class _FakeKeyboard:
    def __init__(self, on_press=None) -> None:
        self.pressed: list[str] = []
        self.inserted: list[str] = []
        self._on_press = on_press

    async def press(self, key: str) -> None:
        self.pressed.append(key)
        if self._on_press is not None:
            self._on_press(key)

    async def insert_text(self, text: str) -> None:
        self.inserted.append(text)


# ---------------------------------------------------------------------------
# 1. TikTok overlay dismissal & runner error summary preservation
# ---------------------------------------------------------------------------


def test_tiktok_dismisses_joyride_overlay_single_and_multi_step(tmp_path: Path) -> None:
    account_file = tmp_path / "state.json"
    account_file.write_text("{}", encoding="utf-8")

    class _JoyridePage:
        def __init__(self, steps_needed: int) -> None:
            self.steps_remaining = steps_needed
            self.clicks: list[str] = []
            self.keyboard = _FakeKeyboard()

        def locator(self, sel: str) -> _FakeLocator:
            if "react-joyride__overlay" in sel or "data-test-id='overlay'" in sel:
                active = self.steps_remaining > 0
                return _FakeLocator(visible=active, present=active)
            if "知道了" in sel and self.steps_remaining == 1:
                return _FakeLocator(
                    visible=True,
                    present=True,
                    on_click=lambda: self._advance(sel),
                )
            if "下一步" in sel and self.steps_remaining > 1:
                return _FakeLocator(
                    visible=True,
                    present=True,
                    on_click=lambda: self._advance(sel),
                )
            if "public-DraftEditor-content" in sel:
                def _assert_clear() -> None:
                    if self.steps_remaining > 0:
                        raise AssertionError("editor clicked while overlay still active")
                    self.clicks.append("editor")

                return _FakeLocator(visible=True, present=True, on_click=_assert_clear)
            return _FakeLocator(visible=False, present=False)

        def _advance(self, sel: str) -> None:
            self.clicks.append(sel)
            self.steps_remaining -= 1

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _run() -> None:
        uploader = TikTokStudioUploader(account_file, title="测试标题", description="正文")

        # No overlay
        p0 = _JoyridePage(0)
        uploader.locator_base = p0
        await uploader._fill_caption(p0)
        assert p0.clicks == ["editor"]

        # Single-step overlay
        p1 = _JoyridePage(1)
        uploader.locator_base = p1
        await uploader._fill_caption(p1)
        assert p1.clicks[-1] == "editor"
        assert len(p1.clicks) == 2

        # Multi-step overlay (Next -> Got it)
        p2 = _JoyridePage(2)
        uploader.locator_base = p2
        await uploader._fill_caption(p2)
        assert p2.steps_remaining == 0
        assert p2.clicks[-1] == "editor"
        assert len(p2.clicks) == 3

    asyncio.run(_run())


def test_tiktok_stuck_overlay_reports_blocking_element(tmp_path: Path) -> None:
    account_file = tmp_path / "state.json"
    account_file.write_text("{}", encoding="utf-8")

    class _StuckOverlayPage:
        def __init__(self) -> None:
            self.keyboard = _FakeKeyboard()

        def locator(self, sel: str) -> _FakeLocator:
            if "react-joyride__overlay" in sel or "data-test-id='overlay'" in sel:
                return _FakeLocator(visible=True, present=True)
            if "public-DraftEditor-content" in sel:
                return _FakeLocator(visible=True, present=True)
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _run() -> None:
        uploader = TikTokStudioUploader(account_file, title="测试标题")
        page = _StuckOverlayPage()
        uploader.locator_base = page
        with pytest.raises(RuntimeError, match="react-joyride__overlay"):
            await uploader._fill_caption(page)

    asyncio.run(_run())


def test_runner_error_summary_preserves_pointer_interception() -> None:
    lines = [
        "patchright._impl._errors.TimeoutError: Locator.click: Timeout 30000ms exceeded.",
        "Call log:",
        '  - waiting for locator("div.public-DraftEditor-content").first',
        "    - locator resolved to <div contenteditable='true'>…</div>",
        "  - attempting click action",
        "    - waiting for element to be visible, enabled and stable",
        "    - element is visible, enabled and stable",
        "    - scrolling into view if needed",
        "    - done scrolling",
        '    - <div class="react-joyride__overlay"></div> from <div id="react-joyride-portal"> subtree intercepts pointer events',
        "  - retrying click action",
        "    - waiting 500ms",
    ]
    summary = _pick_error_summary_line(lines, 1)
    assert "waiting 500ms" not in summary
    assert "TimeoutError" in summary
    assert "intercepts pointer events" in summary


# ---------------------------------------------------------------------------
# 2. iQIYI upload entry navigation, iframe + video-only input matching, diagnostics
# ---------------------------------------------------------------------------


class _FakeFrame:
    def __init__(self, url: str, inputs: list[dict[str, str | None]]) -> None:
        self.url = url
        self._inputs = inputs

    def locator(self, sel: str):
        if "accept*=" in sel:
            video_inputs = [
                i for i in self._inputs if i.get("accept") and ("video" in i["accept"] or "mp4" in i["accept"])
            ]
            return _FakeListLocator(video_inputs)
        if sel == "input[type='file']":
            return _FakeListLocator(self._inputs)
        return _FakeLocator(visible=False, present=False)


class _FakeListLocator:
    def __init__(self, items: list[dict[str, str | None]]) -> None:
        self._items = items
        self.first = _FakeLocator(
            present=bool(items),
            accept=items[0].get("accept") if items else None,
        )

    async def count(self) -> int:
        return len(self._items)

    def nth(self, idx: int) -> _FakeLocator:
        return _FakeLocator(present=True, accept=self._items[idx].get("accept"))


class _FakeIqiyiPage:
    def __init__(
        self,
        url: str,
        *,
        frames: list[_FakeFrame],
        has_entry: bool = False,
        goto_frames: list[_FakeFrame] | None = None,
        goto_url: str | None = None,
        entry_opens_page: "_FakeIqiyiPage | None" = None,
        entry_frames: list[_FakeFrame] | None = None,
        context: Any = None,
    ) -> None:
        self.url = url
        self.frames = frames
        self._has_entry = has_entry
        self._goto_frames = goto_frames
        self._goto_url = goto_url
        self._entry_opens_page = entry_opens_page
        self._entry_frames = entry_frames
        self._context = context
        self.visited: list[str] = []

    def locator(self, sel: str):
        if "发布短视频" in sel and self._has_entry:
            def _click_entry() -> None:
                if self._entry_opens_page is not None and self._context is not None:
                    self._context.pages.append(self._entry_opens_page)
                elif self._entry_frames is not None:
                    self.frames = self._entry_frames
                    self.url = "https://creator.iqiyi.com/publish/video/wemedia?from=btn"

            return _FakeLocator(visible=True, present=True, on_click=_click_entry)
        if self.frames:
            return self.frames[0].locator(sel)
        return _FakeLocator(visible=False, present=False)

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.visited.append(url)
        if self._goto_url is not None:
            self.url = self._goto_url
        if self._goto_frames is not None:
            self.frames = self._goto_frames

    async def wait_for_load_state(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def wait_for_timeout(self, _ms: int) -> None:
        return None


class _FakeContext:
    def __init__(self, pages: list[_FakeIqiyiPage]) -> None:
        self.pages = pages


def test_iqiyi_finds_video_input_rejects_image_and_supports_new_tab_iframe() -> None:
    async def _run() -> None:
        # 1. Image-only file input must NEVER be treated as a video input.
        img_only_frame = _FakeFrame(
            "https://creator.iqiyi.com/",
            [{"accept": "image/png,image/jpeg"}],
        )
        p_img = _FakeIqiyiPage("https://creator.iqiyi.com/?token=secret", frames=[img_only_frame])
        assert await iqiyi_mod._find_video_file_input(p_img) is None

        # 2. Direct route navigation succeeds when video input exists.
        video_frame = _FakeFrame(
            iqiyi_mod.IQIYI_UPLOAD_URL,
            [{"accept": ".mp4,.mov,.mkv"}],
        )
        p_direct = _FakeIqiyiPage(
            "https://creator.iqiyi.com/",
            frames=[img_only_frame],
            goto_url=iqiyi_mod.IQIYI_UPLOAD_URL,
            goto_frames=[video_frame],
        )
        ctx_direct = _FakeContext([p_direct])
        target_p, v_inp = await iqiyi_mod._enter_video_upload_input(p_direct, ctx_direct)
        assert target_p is p_direct
        assert await v_inp.get_attribute("accept") == ".mp4,.mov,.mkv"
        assert p_direct.visited == [iqiyi_mod.IQIYI_UPLOAD_URL]

        # 3. Fallback clicks 发布短视频, opens a new tab containing video input inside a child iframe.
        popup_main = _FakeFrame("https://creator.iqiyi.com/publish", [])
        popup_iframe = _FakeFrame("https://creator.iqiyi.com/iframe-upload", [{"accept": "video/*"}])
        popup_page = _FakeIqiyiPage(
            "https://creator.iqiyi.com/publish",
            frames=[popup_main, popup_iframe],
        )
        ctx_popup = _FakeContext([])
        dash_page = _FakeIqiyiPage(
            "https://creator.iqiyi.com/",
            frames=[],
            has_entry=True,
            goto_url="https://creator.iqiyi.com/",
            goto_frames=[],
            entry_opens_page=popup_page,
            context=ctx_popup,
        )
        ctx_popup.pages.append(dash_page)
        target_p2, v_inp2 = await iqiyi_mod._enter_video_upload_input(dash_page, ctx_popup)
        assert target_p2 is popup_page
        assert await v_inp2.get_attribute("accept") == "video/*"

    asyncio.run(_run())


def test_iqiyi_distinguishes_missing_entry_vs_missing_input_with_sanitized_diag(monkeypatch) -> None:
    # Speed up polling in unit test
    async def _fast_poll(page, *, timeout_s: float = 10.0):
        return await iqiyi_mod._find_video_file_input(page)

    monkeypatch.setattr(iqiyi_mod, "_poll_video_file_input", _fast_poll)

    async def _run() -> None:
        # Missing entry
        p_no_entry = _FakeIqiyiPage(
            "https://creator.iqiyi.com/home?secret=xyz",
            frames=[_FakeFrame("https://creator.iqiyi.com/home?secret=xyz", [])],
            has_entry=False,
        )
        with pytest.raises(RuntimeError) as exc1:
            await iqiyi_mod._enter_video_upload_input(p_no_entry, _FakeContext([p_no_entry]))
        msg1 = str(exc1.value)
        assert "未找到爱奇艺号视频上传入口" in msg1
        assert "secret=xyz" not in msg1
        assert "窗口数: 1" in msg1
        assert "frame数: 1" in msg1

        # Entry clicked, still no video input
        p_no_inp = _FakeIqiyiPage(
            "https://creator.iqiyi.com/home?secret=abc",
            frames=[_FakeFrame("https://creator.iqiyi.com/home", [])],
            has_entry=True,
            entry_frames=[_FakeFrame("https://creator.iqiyi.com/publish/video/wemedia?tok=1", [])],
        )
        with pytest.raises(RuntimeError) as exc2:
            await iqiyi_mod._enter_video_upload_input(p_no_inp, _FakeContext([p_no_inp]))
        msg2 = str(exc2.value)
        assert "已点击爱奇艺号上传入口但未找到视频上传控件" in msg2
        assert "tok=1" not in msg2
        assert "窗口数: 1" in msg2

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Baijiahao creation declaration pre-check & platform tip propagation
# ---------------------------------------------------------------------------


def test_baijiahao_stops_before_commit_when_declaration_required_and_unselected(
    tmp_path: Path, monkeypatch
) -> None:
    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    uploader = bjh_mod.BaiJiaHaoVideo(
        title="这是一个合规的百家号测试标题",
        file_path=str(video),
        tags=[],
        account_file=str(tmp_path / "state.json"),
        thumbnail_path=str(thumb),
    )

    class _DeclPage:
        def __init__(self, eval_state: dict[str, bool]) -> None:
            self._eval_state = eval_state
            self.clicked = False

        async def evaluate(self, _script: str):
            return self._eval_state

    async def _run() -> None:
        p_missing = _DeclPage({"present": True, "required": True, "selected": False})
        with pytest.raises(ValueError, match="创作声明类型"):
            await uploader._ensure_creation_declaration_ready(p_missing)
        assert p_missing.clicked is False

        p_selected = _DeclPage({"present": True, "required": True, "selected": True})
        await uploader._ensure_creation_declaration_ready(p_selected)

        p_absent = _DeclPage({"present": False, "required": False, "selected": False})
        await uploader._ensure_creation_declaration_ready(p_absent)

    asyncio.run(_run())


def test_baijiahao_submit_preserves_platform_tip_and_emits_commit_point(
    tmp_path: Path, monkeypatch
) -> None:
    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    emitted: list[str] = []
    import utils.sau_events as sau_events

    monkeypatch.setattr(sau_events, "emit_sau_event", lambda evt, **_kw: emitted.append(evt))

    # Avoid real 30s loop
    clock = {"t": 0.0}
    monkeypatch.setattr(bjh_mod.time, "monotonic", lambda: clock["t"])

    class _TipPage:
        url = "https://baijiahao.baidu.com/builder/rc/edit?type=videoV2"

        def locator(self, sel: str) -> _FakeLocator:
            if "cheetah-modal-wrap" in sel or "百度安全验证" in sel:
                return _FakeLocator(visible=False, present=False)
            if "publish-btn" in sel:
                return _FakeLocator(visible=True, present=True)
            if "cheetah-message-error" in sel:
                return _FakeLocator(visible=True, present=True, text="请选择创作声明类型")
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            clock["t"] += 15.0

    async def _run() -> None:
        uploader = bjh_mod.BaiJiaHaoVideo(
            title="这是一个合规的百家号测试标题",
            file_path=str(video),
            tags=[],
            account_file=str(tmp_path / "state.json"),
            thumbnail_path=str(thumb),
        )
        with pytest.raises(RuntimeError, match="请选择创作声明类型"):
            await uploader._submit_publish(_TipPage())
        assert "commit_point" in emitted

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. TikTok cover modal closing & pre-commit dialog guard
# ---------------------------------------------------------------------------


def test_tiktok_upload_thumbnail_clicks_chinese_save_and_closes_dialog(tmp_path: Path) -> None:
    account_file = tmp_path / "state.json"
    account_file.write_text("{}", encoding="utf-8")
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg")

    class _CoverLocator(_FakeLocator):
        def __init__(self, *, on_click=None, on_set_files=None, **kw: Any) -> None:
            super().__init__(on_click=on_click, **kw)
            self._on_set_files = on_set_files

        async def set_input_files(self, _path: str) -> None:
            if self._on_set_files is not None:
                self._on_set_files()

        def locator(self, sel: str):
            return self._parent.dialog_locator(sel)

        def get_by_role(self, *_args: Any, **_kwargs: Any):
            return _FakeLocator(visible=False, present=False)

    class _CoverPage:
        def __init__(self, *, save_present: bool = True, cancel_works: bool = True) -> None:
            self.dialog_open = False
            self.save_present = save_present
            self.cancel_works = cancel_works
            self.saved_clicked = False
            self.cancel_clicked = False
            self.keyboard = _FakeKeyboard(on_press=self._on_key)

        def _on_key(self, key: str) -> None:
            if key == "Escape" and self.cancel_works:
                self.dialog_open = False

        def dialog_locator(self, sel: str):
            if ("保存" in sel or "Save" in sel) and self.save_present:
                def _save() -> None:
                    self.saved_clicked = True
                    self.dialog_open = False

                return _FakeLocator(visible=self.dialog_open, present=self.dialog_open, on_click=_save)
            if "取消" in sel and self.cancel_works:
                def _cancel() -> None:
                    self.cancel_clicked = True
                    self.dialog_open = False

                return _FakeLocator(visible=self.dialog_open, present=self.dialog_open, on_click=_cancel)
            return _FakeLocator(visible=False, present=False)

        def locator(self, sel: str):
            if "cover-container" in sel or "编辑封面" in sel:
                return _FakeLocator(
                    visible=True,
                    present=True,
                    on_click=lambda: setattr(self, "dialog_open", True),
                )
            if 'input[type="file"][accept*="image"]' in sel:
                return _CoverLocator(present=True, visible=True)
            if "role='dialog'" in sel or 'role="dialog"' in sel or "cover-edit-panel" in sel:
                loc = _CoverLocator(visible=self.dialog_open, present=self.dialog_open)
                loc._parent = self  # type: ignore[attr-defined]
                return loc
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _run() -> None:
        uploader = TikTokStudioUploader(account_file, title="测试", thumbnail=cover)

        # Normal Chinese 保存 flow closes dialog cleanly
        p_ok = _CoverPage(save_present=True, cancel_works=True)
        uploader.locator_base = p_ok
        await uploader._upload_thumbnail(p_ok)
        assert p_ok.saved_clicked is True
        assert p_ok.dialog_open is False

        # Missing Save button -> finally closes stuck dialog via 取消
        p_stuck = _CoverPage(save_present=False, cancel_works=True)
        uploader.locator_base = p_stuck
        await uploader._upload_thumbnail(p_stuck)
        assert p_stuck.saved_clicked is False
        assert p_stuck.cancel_clicked is True
        assert p_stuck.dialog_open is False

        # Unclosable dialog -> _close_open_dialogs returns False (so _run aborts BEFORE commit_point)
        p_unclosable = _CoverPage(save_present=False, cancel_works=False)
        p_unclosable.dialog_open = True
        assert await uploader._close_open_dialogs(p_unclosable) is False

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. iQIYI upload wait, required creation declaration, and strict confirm
# ---------------------------------------------------------------------------


def test_iqiyi_upload_wait_declaration_and_strict_confirmation(monkeypatch) -> None:
    clock = {"t": 0.0}
    monkeypatch.setattr(
        asyncio,
        "get_running_loop",
        lambda: type("_L", (), {"time": lambda _self: clock["t"]})(),
    )

    class _UploadPage:
        def __init__(self, states: list[tuple[bool, str]]) -> None:
            self._states = list(states)
            self._idx = 0

        async def evaluate(self, _script: str) -> str:
            return self._states[min(self._idx, len(self._states) - 1)][1]

        def locator(self, sel: str):
            prog = self._states[min(self._idx, len(self._states) - 1)][0]
            if ".up-progress-row" in sel:
                return _FakeLocator(visible=prog, present=prog)
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, ms: int) -> None:
            clock["t"] += ms / 1000.0
            if self._idx < len(self._states) - 1:
                self._idx += 1

    async def _run() -> None:
        # Must NOT break early when 重新上传 text is present while .up-progress-row is still visible
        p_wait = _UploadPage(
            [
                (True, "重新上传 30%"),
                (True, "重新上传 80%"),
                (False, "重新上传"),
                (False, "重新上传"),
            ]
        )
        await iqiyi_mod._wait_for_upload_complete(p_wait, timeout_s=30.0)
        assert p_wait._idx >= 2

        # Upload failure raises immediately
        p_fail = _UploadPage([(True, "上传失败")])
        with pytest.raises(RuntimeError, match="上传失败"):
            await iqiyi_mod._wait_for_upload_complete(p_fail, timeout_s=10.0)

        # Creation declaration selection
        class _DeclPage:
            def __init__(self, *, click_selects: bool = True) -> None:
                self.clicked: list[str] = []
                self.selected = False
                self._click_selects = click_selects

            def locator(self, sel: str):
                if sel == ".form-declare-group":
                    return _FakeLocator(visible=True, present=True)
                if "is-checked" in sel:
                    return _FakeLocator(visible=self.selected, present=self.selected)
                if "内容无需标注" in sel or "含AI生成内容" in sel:
                    def _pick() -> None:
                        self.clicked.append(sel)
                        if self._click_selects:
                            self.selected = True

                    return _FakeLocator(visible=True, present=True, on_click=_pick)
                return _FakeLocator(visible=False, present=False)

        d_plain = _DeclPage()
        await iqiyi_mod._select_creation_declaration(d_plain, ai_declaration=False)
        assert d_plain.selected is True
        assert any("内容无需标注" in s for s in d_plain.clicked)

        d_ai = _DeclPage()
        await iqiyi_mod._select_creation_declaration(d_ai, ai_declaration=True)
        assert d_ai.selected is True
        assert any("含AI生成内容" in s for s in d_ai.clicked)

        d_unselectable = _DeclPage(click_selects=False)
        with pytest.raises(ValueError, match="创作声明"):
            await iqiyi_mod._select_creation_declaration(d_unselectable, ai_declaration=False)

        # Strict publish confirmation: stuck on /videoPublish/add/RUGC MUST raise with tip
        class _ConfirmPage:
            def __init__(self, url: str, body: str, tip: str = "") -> None:
                self.url = url
                self._body = body
                self._tip = tip

            async def evaluate(self, _script: str) -> str:
                return self._body

            def locator(self, sel: str):
                if ".el-form-item__error" in sel and self._tip:
                    return _FakeLocator(visible=True, present=True, text=self._tip)
                return _FakeLocator(visible=False, present=False)

            async def wait_for_timeout(self, ms: int) -> None:
                clock["t"] += ms / 1000.0

        clock["t"] = 0.0
        with pytest.raises(RuntimeError, match="请选择创作声明"):
            await iqiyi_mod._wait_for_publish_confirmation(
                _ConfirmPage(
                    "https://creator.iqiyi.com/wemedia/videoPublish/add/RUGC?foo=1",
                    "发布作品",
                    tip="请选择创作声明",
                ),
                timeout_s=2.0,
            )

        clock["t"] = 0.0
        assert (
            await iqiyi_mod._wait_for_publish_confirmation(
                _ConfirmPage("https://creator.iqiyi.com/wemedia/video/index", "视频管理"),
                timeout_s=2.0,
            )
            is None
        )

        clock["t"] = 0.0
        assert (
            await iqiyi_mod._wait_for_publish_confirmation(
                _ConfirmPage(
                    "https://creator.iqiyi.com/wemedia/videoPublish/add/RUGC",
                    "发布成功，正在跳转列表...",
                ),
                timeout_s=2.0,
            )
            is None
        )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. Runner fallback commit_point & progress inference negation guards
# ---------------------------------------------------------------------------


def test_runner_fallback_commit_and_progress_ignore_aborts_and_exceptions() -> None:
    # Never clicked / ordinary preparation logs -> no commit_point
    assert _should_emit_fallback_commit("正在填写标题和描述", "info", "正在填写标题和描述") is False
    assert _should_emit_fallback_commit("已上传视频 80%", "info", "已上传视频 80%") is False

    # Pre-commit abort message containing "点击发布" must NEVER emit commit_point or jump to 92%
    abort_msg = "ValueError: 爱奇艺号要求选择「创作声明」（目标：内容无需标注），未能选中，已在点击发布前中止"
    assert _should_emit_fallback_commit(abort_msg, "info", abort_msg) is False
    assert _should_emit_fallback_commit(abort_msg, "error", abort_msg) is False
    assert _infer_progress_from_log_line(abort_msg, 60) is None

    # Traceback / raise / RuntimeError lines mentioning 点击发布 must be ignored
    tb_line = 'raise ValueError("已在点击发布前中止")'
    assert _should_emit_fallback_commit(tb_line, "info", tb_line) is False
    assert _infer_progress_from_log_line(tb_line, 60) is None
    err_line = "RuntimeError: 点击发布失败，未提交"
    assert _should_emit_fallback_commit(err_line, "info", err_line) is False
    assert _infer_progress_from_log_line(err_line, 60) is None

    # Positive action log on a non-structured fallback uploader still emits commit_point
    ok_line = "正在点击发布按钮"
    assert _should_emit_fallback_commit(ok_line, "info", ok_line) is True
    prog = _infer_progress_from_log_line("即将点击发布按钮", 60)
    assert prog is not None and prog[0] == 92


# ---------------------------------------------------------------------------
# 7. iQIYI custom radio checked-state detection (DOM signature fallback)
# ---------------------------------------------------------------------------


def test_iqiyi_declaration_accepts_custom_radio_dom_state_without_is_checked() -> None:
    class _CustomRadioPage:
        def __init__(self, *, click_changes_state: bool = True) -> None:
            self.click_changes_state = click_changes_state
            self.clicked = False
            self.selected_visual = False

        def locator(self, sel: str):
            if sel == ".form-declare-group":
                return _FakeLocator(visible=True, present=True)
            if "is-checked" in sel or "input:checked" in sel or "aria-checked" in sel:
                # Simulate iQIYI custom radio where standard selectors NEVER match
                return _FakeLocator(visible=False, present=False)
            if "内容无需标注" in sel:
                def _pick() -> None:
                    self.clicked = True
                    if self.click_changes_state:
                        self.selected_visual = True

                return _FakeLocator(visible=True, present=True, on_click=_pick)
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        async def evaluate(self, _script: str, _target: str):
            if self.selected_visual:
                return {"selected": True, "signature": "SPAN|radio-dot|bg:rgb(0,190,6)"}
            return {"selected": False, "signature": "SPAN|radio-dot|bg:rgba(0,0,0,0)"}

    async def _run() -> None:
        p_ok = _CustomRadioPage(click_changes_state=True)
        await iqiyi_mod._select_creation_declaration(p_ok, ai_declaration=False)
        assert p_ok.clicked is True
        assert p_ok.selected_visual is True

        p_fail = _CustomRadioPage(click_changes_state=False)
        with pytest.raises(ValueError, match="未能确认选中"):
            await iqiyi_mod._select_creation_declaration(p_fail, ai_declaration=False)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 8. Baijiahao smart-copy popover dismissal before _fill_title
# ---------------------------------------------------------------------------


def test_baijiahao_dismisses_smart_copy_popover_before_fill_title(tmp_path: Path) -> None:
    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    uploader = bjh_mod.BaiJiaHaoVideo(
        title="这是一个合规的百家号测试标题",
        file_path=str(video),
        tags=[],
        account_file=str(tmp_path / "state.json"),
        thumbnail_path=str(thumb),
    )

    class _PopoverLocator(_FakeLocator):
        def __init__(self, page: "_PopoverPage", *, visible: bool, present: bool) -> None:
            super().__init__(visible=visible, present=present)
            self._page = page

        def locator(self, sel: str):
            if sel in {"button", '[class*="close"]', ':text-is("×")'} and self._page.popover_visible:
                def _close() -> None:
                    if self._page.dismissible:
                        self._page.popover_visible = False
                        self._page.events.append("closed_popover")

                return _FakeLocator(visible=True, present=True, on_click=_close)
            return _FakeLocator(visible=False, present=False)

    class _TitleLocator(_FakeLocator):
        def __init__(self, page: "_PopoverPage") -> None:
            super().__init__(visible=True, present=True)
            self._page = page

        async def click(self, **_kwargs: Any) -> None:
            if self._page.popover_visible:
                raise AssertionError("contentEditable clicked while cheetah-popover-inner still visible")
            self._page.events.append("clicked_title")

        async def fill(self, value: str, **_kwargs: Any) -> None:
            self._page.filled = value

        async def inner_text(self, **_kwargs: Any) -> str:
            return self._page.filled

    class _PopoverPage:
        def __init__(self, *, dismissible: bool = True) -> None:
            self.popover_visible = True
            self.dismissible = dismissible
            self.events: list[str] = []
            self.filled = ""
            self.keyboard = _FakeKeyboard()

        def locator(self, sel: str):
            if "cheetah-popover-inner" in sel:
                return _PopoverLocator(self, visible=self.popover_visible, present=self.popover_visible)
            if "contentEditable" in sel or "data-lexical-editor" in sel:
                return _TitleLocator(self)
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _run() -> None:
        p_ok = _PopoverPage(dismissible=True)
        await uploader._fill_title(p_ok)
        assert p_ok.events == ["closed_popover", "clicked_title"]
        assert p_ok.filled == "这是一个合规的百家号测试标题"

        p_stuck = _PopoverPage(dismissible=False)
        with pytest.raises(RuntimeError, match="新增智能文案"):
            await uploader._fill_title(p_stuck)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 9. TikTok copyright check wait & Chinese secondary confirmation modal
# ---------------------------------------------------------------------------


def test_tiktok_waits_for_checks_and_handles_chinese_confirm_modal(tmp_path: Path, monkeypatch) -> None:
    from datetime import datetime

    account_file = tmp_path / "state.json"
    account_file.write_text("{}", encoding="utf-8")

    clock = {"t": 0.0}
    monkeypatch.setattr(
        asyncio,
        "get_running_loop",
        lambda: type("_L", (), {"time": lambda _self: clock["t"]})(),
    )

    class _CheckWaitPage:
        def __init__(self, texts: list[str]) -> None:
            self._texts = texts
            self._idx = 0

        async def evaluate(self, _script: str) -> str:
            return self._texts[min(self._idx, len(self._texts) - 1)]

        async def wait_for_timeout(self, ms: int) -> None:
            clock["t"] += ms / 1000.0
            if self._idx < len(self._texts) - 1:
                self._idx += 1

    class _ModalLocator(_FakeLocator):
        def __init__(self, page: "_ConfirmModalPage", *, visible: bool, text: str) -> None:
            super().__init__(visible=visible, present=visible, text=text)
            self._page = page

        def locator(self, sel: str):
            if "立即发布" in sel or "Post now" in sel:
                def _post_now() -> None:
                    self._page.actions.append("confirm_post_now")
                    self._page.modal_visible = False
                    self._page.url = "https://www.tiktok.com/tiktokstudio/content"

                return _FakeLocator(visible=True, present=True, on_click=_post_now)
            if "取消" in sel or "Cancel" in sel:
                def _cancel() -> None:
                    self._page.actions.append("cancel_incomplete")
                    self._page.modal_visible = False
                    if self._page.checks_finish_on_cancel:
                        self._page.body_text = "音乐版权检查\n未发现问题。\n内容快速检查\n未发现问题。"

                return _FakeLocator(visible=True, present=True, on_click=_cancel)
            return _FakeLocator(visible=False, present=False)

    class _ConfirmModalPage:
        def __init__(
            self,
            *,
            body_text: str,
            modal_text: str = "继续发布？\n版权检查未完成。现在发布你的视频将会停止检查。\n取消\n立即发布",
            checks_finish_on_cancel: bool = False,
            reclick_succeeds: bool = False,
        ) -> None:
            self.url = "https://www.tiktok.com/tiktokstudio/upload?lang=en"
            self.body_text = body_text
            self.modal_text = modal_text
            self.modal_visible = True
            self.checks_finish_on_cancel = checks_finish_on_cancel
            self.reclick_succeeds = reclick_succeeds
            self.actions: list[str] = []

        def locator(self, sel: str):
            if "common-modal-confirm-modal" in sel or "role='dialog'" in sel:
                return _ModalLocator(self, visible=self.modal_visible, text=self.modal_text)
            return _FakeLocator(visible=False, present=False)

        async def evaluate(self, _script: str) -> str:
            return self.body_text

        async def wait_for_timeout(self, ms: int) -> None:
            clock["t"] += ms / 1000.0

    class _PostBtn:
        def __init__(self, page: _ConfirmModalPage) -> None:
            self._page = page

        async def click(self) -> None:
            self._page.actions.append("reclick_post")
            if self._page.reclick_succeeds:
                self._page.url = "https://www.tiktok.com/tiktokstudio/content"

    async def _run() -> None:
        # (a) 10-minute Content Check Lite does NOT block publishing
        uploader = TikTokStudioUploader(account_file, title="测试")
        clock["t"] = 0.0
        p_lite = _CheckWaitPage([
            "音乐版权检查\n未发现问题。\n内容快速检查\n正在检查。此过程大约需要 10 分钟。较长的视频可能需要花费更多时间。"
        ])
        assert await uploader._wait_for_content_checks(p_lite, timeout_seconds=10.0) == "passed"
        assert p_lite._idx == 0

        # (a2) Music copyright check waits briefly until passed
        clock["t"] = 0.0
        p_check = _CheckWaitPage(["音乐版权检查\n正在检查", "音乐版权检查\n正在检查", "音乐版权检查\n未发现问题。"])
        assert await uploader._wait_for_content_checks(p_check, timeout_seconds=10.0) == "passed"
        assert p_check._idx == 2

        # (a3) Explicit copyright violation aborts BEFORE commit_point
        clock["t"] = 0.0
        p_issue = _CheckWaitPage(["音乐版权检查\n发现版权问题"])
        with pytest.raises(RuntimeError, match="发现问题"):
            await uploader._wait_for_content_checks(p_issue, timeout_seconds=10.0)

        # (b) Checks already passed + Chinese modal -> clicks 立即发布 and succeeds
        clock["t"] = 0.0
        p_passed = _ConfirmModalPage(body_text="音乐版权检查\n未发现问题。\n内容快速检查\n未发现问题。")
        uploader.locator_base = p_passed
        await uploader._await_publish_confirmation(p_passed, _PostBtn(p_passed), timeout_seconds=5.0)
        assert p_passed.actions == ["confirm_post_now"]

        # (c) Immediate publish with 10-min Content Check Lite still running clicks 立即发布 directly
        clock["t"] = 0.0
        p_lite_modal = _ConfirmModalPage(
            body_text="音乐版权检查\n未发现问题。\n内容快速检查\n正在检查。此过程大约需要 10 分钟。",
        )
        uploader.locator_base = p_lite_modal
        await uploader._await_publish_confirmation(p_lite_modal, _PostBtn(p_lite_modal), timeout_seconds=5.0)
        assert p_lite_modal.actions == ["confirm_post_now"]

        # (d) Scheduled publish strictly refuses to click 立即发布 / Post now
        sched_uploader = TikTokStudioUploader(
            account_file,
            title="定时测试",
            publish_date=datetime(2026, 12, 30, 12, 0),
        )
        clock["t"] = 0.0
        p_sched = _ConfirmModalPage(body_text="未发现问题。")
        sched_uploader.locator_base = p_sched
        with pytest.raises(RuntimeError, match="refusing to click Post now"):
            await sched_uploader._await_publish_confirmation(p_sched, _PostBtn(p_sched), timeout_seconds=5.0)
        assert p_sched.actions == []

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 10. Baijiahao neutral declaration selection & multi-label cover entry
# ---------------------------------------------------------------------------


def test_baijiahao_selects_creation_declaration_and_finds_set_cover(
    tmp_path: Path, monkeypatch
) -> None:
    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    monkeypatch.delenv("SAU_CREATION_STATEMENT", raising=False)
    monkeypatch.delenv("SAU_AI_DECLARATION", raising=False)
    assert bjh_mod._resolve_baijiahao_creation_statement() == "无需声明"
    monkeypatch.setenv("SAU_AI_DECLARATION", "1")
    assert bjh_mod._resolve_baijiahao_creation_statement() == "含AI生成内容"
    monkeypatch.setenv("SAU_CREATION_STATEMENT", "个人观点，仅供参考")
    assert bjh_mod._resolve_baijiahao_creation_statement() == "个人观点，仅供参考"

    class _DeclTrigger(_FakeLocator):
        def __init__(self, page: "_DeclModalPage") -> None:
            super().__init__(visible=True, present=True)
            self._page = page

        async def scroll_into_view_if_needed(self, **_kw: Any) -> None:
            return None

        async def input_value(self, **_kw: Any) -> str:
            return self._page.value

        async def click(self, **_kw: Any) -> None:
            self._page.modal_open = True

    class _DeclModal(_FakeLocator):
        def __init__(self, page: "_DeclModalPage") -> None:
            super().__init__(visible=page.modal_open, present=page.modal_open)
            self._page = page

        def locator(self, sel: str):
            if "无需声明" in sel:
                def _pick() -> None:
                    self._page.picked = "无需声明"

                return _FakeLocator(visible=True, present=True, on_click=_pick)
            if "确定" in sel:
                def _ok() -> None:
                    self._page.value = self._page.picked
                    self._page.modal_open = False

                return _FakeLocator(visible=True, present=True, on_click=_ok)
            return _FakeLocator(visible=False, present=False)

    class _DeclModalPage:
        def __init__(self) -> None:
            self.value = ""
            self.picked = ""
            self.modal_open = False
            self.keyboard = _FakeKeyboard()

        def locator(self, sel: str):
            if "请选择创作声明" in sel:
                return _DeclTrigger(self)
            if "cheetah-popover-inner" in sel:
                return _FakeLocator(visible=False, present=False)
            if "必选声明" in sel or "cheetah-modal-wrap" in sel:
                return _DeclModal(self)
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    class _SetCoverInput(_FakeLocator):
        def __init__(self, page: "_CoverEntryPage") -> None:
            super().__init__(visible=True, present=True)
            self._page = page

        async def set_input_files(self, path: str) -> None:
            self._page.uploaded_path = path

    class _CoverEntryPage:
        def __init__(self) -> None:
            self.clicked_entry = False
            self.uploaded_path = ""
            self.confirmed = False

        def locator(self, sel: str):
            if sel == 'text="设置封面"':
                return _FakeLocator(
                    visible=True,
                    present=True,
                    on_click=lambda: setattr(self, "clicked_entry", True),
                )
            if "accept*=" in sel:
                return _SetCoverInput(self)
            if 'button:has-text("确定")' in sel:
                return _FakeLocator(
                    visible=True,
                    present=True,
                    on_click=lambda: setattr(self, "confirmed", True),
                )
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _run() -> None:
        uploader = bjh_mod.BaiJiaHaoVideo(
            title="这是一个合规的百家号测试标题",
            file_path=str(video),
            tags=[],
            account_file=str(tmp_path / "state.json"),
            thumbnail_path=str(thumb),
        )
        dp = _DeclModalPage()
        assert await uploader._select_creation_declaration(dp, "无需声明") is True
        assert dp.value == "无需声明"

        cp = _CoverEntryPage()
        await uploader._upload_thumbnail(cp)
        assert cp.clicked_entry is True
        assert cp.uploaded_path == str(thumb)
        assert cp.confirmed is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 11. iQIYI .setCover-sideBar cover upload & pre-commit guard
# ---------------------------------------------------------------------------


def test_iqiyi_uploads_cover_via_sidebar_and_stops_if_missing(tmp_path: Path) -> None:
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg")

    class _CoverFileInput(_FakeLocator):
        def __init__(self, page: "_IqiyiCoverPage") -> None:
            super().__init__(visible=True, present=True, accept=".jpg,.jpeg,.png")
            self._page = page

        async def set_input_files(self, path: str) -> None:
            self._page.uploaded = path

    class _SidebarLoc(_FakeLocator):
        def __init__(self, page: "_IqiyiCoverPage") -> None:
            super().__init__(visible=page.sidebar_open, present=page.sidebar_open)
            self._page = page

        def locator(self, sel: str):
            if "input[type='file']" in sel:
                return _CoverFileInput(self._page)
            if ".selImg-wrap img" in sel:
                return _FakeLocator(visible=bool(self._page.uploaded), present=bool(self._page.uploaded))
            if "setCover-btn button" in sel:
                def _save() -> None:
                    self._page.saved = True
                    self._page.sidebar_open = False

                return _FakeLocator(visible=bool(self._page.uploaded), present=True, on_click=_save)
            return _FakeLocator(visible=False, present=False)

    class _IqiyiCoverPage:
        def __init__(self, *, has_trigger: bool = True, persistent_error: bool = False) -> None:
            self.has_trigger = has_trigger
            self.persistent_error = persistent_error
            self.sidebar_open = False
            self.uploaded = ""
            self.saved = False

        def locator(self, sel: str):
            if "选择封面" in sel:
                return _FakeLocator(
                    visible=self.has_trigger,
                    present=self.has_trigger,
                    on_click=lambda: setattr(self, "sidebar_open", True),
                )
            if "setCover-sideBar" in sel:
                return _SidebarLoc(self)
            if "请设置封面" in sel:
                return _FakeLocator(visible=self.persistent_error, present=self.persistent_error)
            return _FakeLocator(visible=False, present=False)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    async def _run() -> None:
        p_ok = _IqiyiCoverPage()
        await iqiyi_mod._upload_cover_image(p_ok, cover)
        assert p_ok.uploaded == str(cover)
        assert p_ok.saved is True
        assert p_ok.sidebar_open is False

        p_err = _IqiyiCoverPage(persistent_error=True)
        with pytest.raises(RuntimeError, match="封面设置未生效"):
            await iqiyi_mod._upload_cover_image(p_err, cover)

        p_no_btn = _IqiyiCoverPage(has_trigger=False)
        with pytest.raises(RuntimeError, match="选择封面"):
            await iqiyi_mod._upload_cover_image(p_no_btn, cover)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 12. External selector registry, DOM clues, and stop-before-commit helpers
# ---------------------------------------------------------------------------


def test_selector_registry_loads_defaults_and_merges_override(
    tmp_path: Path, monkeypatch
) -> None:
    from utils import selector_registry

    monkeypatch.delenv("SAU_SELECTOR_REGISTRY_PATH", raising=False)
    selector_registry.reload_selector_registry()
    bjh_covers = selector_registry.get_selectors("baijiahao", "cover_entries")
    assert any("设置封面" in s for s in bjh_covers)
    iqiyi_saves = selector_registry.get_selectors("iqiyi", "cover_save_buttons")
    assert any("setCover-btn" in s for s in iqiyi_saves)

    override_file = tmp_path / "override.json"
    override_file.write_text(
        '{"baijiahao": {"cover_entries": ["button.custom-cover"]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("SAU_SELECTOR_REGISTRY_PATH", str(override_file))
    selector_registry.reload_selector_registry()
    assert selector_registry.get_selectors("baijiahao", "cover_entries") == ("button.custom-cover",)
    # Non-overridden keys stay intact
    assert selector_registry.get_selectors("iqiyi", "cover_save_buttons") == iqiyi_saves

    monkeypatch.delenv("SAU_SELECTOR_REGISTRY_PATH", raising=False)
    selector_registry.reload_selector_registry()


def test_publish_helpers_audit_and_stop_before_commit_never_emits_commit(
    tmp_path: Path, monkeypatch
) -> None:
    import json
    from utils import publish_helpers, sau_events

    emitted: list[str] = []
    monkeypatch.setattr(sau_events, "emit_sau_event", lambda evt, **_kw: emitted.append(evt))
    monkeypatch.setattr(publish_helpers, "emit_sau_event", lambda evt, **_kw: emitted.append(evt))
    monkeypatch.setenv("SAU_STOP_BEFORE_COMMIT", "1")
    monkeypatch.setenv("SAU_PREFLIGHT_DIR", str(tmp_path / "pf"))

    class _PreflightPage:
        url = "https://creator.iqiyi.com/wemedia/videoPublish/add/RUGC"

        def __init__(self, *, has_error: bool = False, has_overlay: bool = False) -> None:
            self.has_error = has_error
            self.has_overlay = has_overlay

        async def title(self) -> str:
            return "爱奇艺测试页"

        def locator(self, sel: str):
            if self.has_error and "el-form-item__error" in sel:
                return _FakeLocator(visible=True, present=True, text="请设置封面")
            if self.has_overlay and "setCover-sideBar" in sel:
                return _FakeLocator(visible=True, present=True)
            return _FakeLocator(visible=False, present=False)

        async def evaluate(self, script: str):
            if "document.querySelector('input[type=\"password\"]')" in script:
                return False
            if "visible_errors" in script:
                return {
                    "visible_errors": ["请设置封面"] if self.has_error else [],
                    "visible_dialogs": [],
                    "file_inputs": [{"accept": ".jpg,.png", "visible": False}],
                    "visible_buttons": ["发布作品"],
                }
            return "发布作品"

        async def screenshot(self, path: str, **_kw: Any) -> None:
            Path(path).write_bytes(b"PNG")

    class _PubBtn(_FakeLocator):
        def __init__(self, *, disabled: bool = False) -> None:
            super().__init__(visible=True, present=True)
            self._disabled = disabled
            self.clicked = False

        async def is_disabled(self) -> bool:
            return self._disabled

        async def click(self, **_kw: Any) -> None:
            self.clicked = True
            raise AssertionError("publish button must NEVER be clicked in stop-before-commit mode")

    async def _run() -> None:
        assert publish_helpers.is_stop_before_commit() is True
        btn_ok = _PubBtn()
        res_file = tmp_path / "pf_result.json"
        res = await publish_helpers.finalize_stop_before_commit(
            _PreflightPage(),
            platform="iqiyi",
            publish_btn=btn_ok,
            checks={"title": "测试"},
            result_file=res_file,
        )
        assert res["status"] == "preflight_ready"
        assert res["clicked_publish"] is False
        assert btn_ok.clicked is False
        assert "commit_point" not in emitted
        assert Path(res["screenshot"]).is_file()
        rep = json.loads(Path(res["report_json"]).read_text(encoding="utf-8"))
        assert rep["clicked_publish"] is False
        assert rep["dom_clues"]["visible_buttons"] == ["发布作品"]
        assert json.loads(res_file.read_text(encoding="utf-8"))["status"] == "preflight_ready"

        # Blocked case raises clearly AND still captures screenshot + report without clicking publish
        btn_blk = _PubBtn()
        with pytest.raises(RuntimeError, match="请设置封面"):
            await publish_helpers.finalize_stop_before_commit(
                _PreflightPage(has_error=True, has_overlay=True),
                platform="iqiyi",
                publish_btn=btn_blk,
            )
        assert btn_blk.clicked is False
        assert "commit_point" not in emitted

    asyncio.run(_run())


def test_baijiahao_stop_before_commit_skips_publish_click(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    monkeypatch.setenv("SAU_STOP_BEFORE_COMMIT", "1")
    monkeypatch.setenv("SAU_PREFLIGHT_DIR", str(tmp_path / "pf_bjh"))

    class _BjhBtn(_FakeLocator):
        def __init__(self) -> None:
            super().__init__(visible=True, present=True)
            self.clicked = False

        async def is_disabled(self) -> bool:
            return False

        async def click(self, **_kw: Any) -> None:
            self.clicked = True
            raise AssertionError("Baijiahao publish button must NOT be clicked")

    class _BjhPreflightPage:
        url = "https://baijiahao.baidu.com/builder/rc/edit?type=videoV2"

        def __init__(self) -> None:
            self.btn = _BjhBtn()

        async def title(self) -> str:
            return "百家号"

        def locator(self, sel: str):
            if "publish-btn" in sel:
                return self.btn
            return _FakeLocator(visible=False, present=False)

        async def evaluate(self, script: str):
            if "document.querySelector('input[type=\"password\"]')" in script:
                return False
            if "visible_errors" in script:
                return {"visible_errors": [], "visible_dialogs": [], "file_inputs": [], "visible_buttons": ["发布"]}
            return "作品描述"

        async def screenshot(self, path: str, **_kw: Any) -> None:
            Path(path).write_bytes(b"PNG")

    async def _run() -> None:
        uploader = bjh_mod.BaiJiaHaoVideo(
            title="这是一个合规的百家号测试标题",
            file_path=str(video),
            tags=[],
            account_file=str(tmp_path / "state.json"),
            thumbnail_path=str(thumb),
        )
        p = _BjhPreflightPage()
        await uploader._submit_publish(p)
        assert p.btn.clicked is False

    asyncio.run(_run())


def test_sadou_cli_parses_preflight_page_subcommand() -> None:
    from sadou.cli import _build_parser

    parser = _build_parser()
    args = parser.parse_args(
        [
            "--json",
            "preflight-page",
            "--video",
            "/tmp/demo.mp4",
            "--account",
            "acc_1",
            "--title",
            "演示标题",
            "--tags",
            "搞笑,测试",
            "--timeout",
            "120",
        ]
    )
    assert args.command == "preflight-page"
    assert args.accounts == ["acc_1"]
    assert args.title == "演示标题"
    assert args.timeout == 120


# ---------------------------------------------------------------------------
# 11. TikTok Studio native scheduling (ZH/EN layouts, read-back, button guard)
# ---------------------------------------------------------------------------


def test_tiktok_schedule_helpers_zh_and_en() -> None:
    from datetime import datetime
    from uploader.tk_uploader.studio import (
        _classify_schedule_trigger_text,
        _date_text_matches,
        _is_immediate_post_button_text,
        _is_schedule_button_text,
        _parse_tiktok_calendar_ym,
        _time_text_matches,
    )

    assert _parse_tiktok_calendar_ym("2026年12月", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("12月", 2026) == (2026, 12)
    assert _parse_tiktok_calendar_ym("十二月", 2026) == (2026, 12)
    assert _parse_tiktok_calendar_ym("十二月 2026", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("12月 2026", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("2026 十二月", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("2026 12月", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("2026 年 1 月", 2025) == (2026, 1)
    assert _parse_tiktok_calendar_ym("2026-12", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("December 2026", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("Dec 2026", 2025) == (2026, 12)
    assert _parse_tiktok_calendar_ym("Jan", 2027) == (2027, 1)

    assert _classify_schedule_trigger_text("2026年12月26...") == "date"
    assert _classify_schedule_trigger_text("00:05") == "time"
    assert _classify_schedule_trigger_text("(GMT+8) 本地时间") == "timezone"
    assert _classify_schedule_trigger_text("Dec 26, 2026") == "date"
    assert _classify_schedule_trigger_text("2:30 PM") == "time"
    assert _classify_schedule_trigger_text("(UTC+8) Local time") == "timezone"

    target_cn = datetime(2026, 12, 26, 0, 7)
    assert _date_text_matches("2026年12月26...", target_cn) is True
    assert _date_text_matches("2026年12月26日", target_cn) is True
    assert _date_text_matches("2026年12月25日", target_cn) is False
    assert _time_text_matches("00:05", target_cn) is True
    assert _time_text_matches("12:05 AM", target_cn) is True
    assert _time_text_matches("00:10", target_cn) is False

    target_en = datetime(2026, 12, 26, 14, 32)
    assert _date_text_matches("Dec 26, 2026", target_en) is True
    assert _time_text_matches("2:30 PM", target_en) is True
    assert _time_text_matches("14:30", target_en) is True

    assert _is_immediate_post_button_text("发布") is True
    assert _is_immediate_post_button_text("Post") is True
    assert _is_immediate_post_button_text("立即发布") is True
    assert _is_immediate_post_button_text("预约发布") is False
    assert _is_immediate_post_button_text("Schedule") is False
    assert _is_schedule_button_text("预约发布") is True
    assert _is_schedule_button_text("Schedule") is True
    assert _is_schedule_button_text("发布") is False


def test_tiktok_set_schedule_time_zh_en_and_readback_mismatch(tmp_path: Path) -> None:
    from datetime import datetime

    class _Item:
        def __init__(self, text: str = "", on_click=None, visible: bool = True) -> None:
            self._text = text
            self._on_click = on_click
            self._visible = visible

        @property
        def first(self) -> "_Item":
            return self

        async def count(self) -> int:
            return 1

        async def is_visible(self, timeout: int = 0) -> bool:
            del timeout
            return self._visible

        async def scroll_into_view_if_needed(self, timeout: int = 0) -> None:
            del timeout

        async def inner_text(self, timeout: int = 0) -> str:
            del timeout
            return self._text

        async def click(self, timeout: int = 0, force: bool = False) -> None:
            del timeout, force
            if self._on_click:
                self._on_click()

    class _Collection:
        def __init__(self, items: list[_Item]) -> None:
            self._items = items

        @property
        def first(self) -> _Item:
            return self._items[0] if self._items else _Item(visible=False)

        def nth(self, idx: int) -> _Item:
            return self._items[idx]

        async def count(self) -> int:
            return len(self._items)

        async def is_visible(self, timeout: int = 0) -> bool:
            return bool(self._items) and await self._items[0].is_visible(timeout=timeout)

        async def click(self, timeout: int = 0, force: bool = False) -> None:
            if self._items:
                await self._items[0].click(timeout=timeout, force=force)

    class _CalendarWrapper:
        def __init__(self, state: dict[str, Any], months: list[tuple[str, str]], days: list[str]) -> None:
            self._state = state
            self._months = months
            self._days = days

        @property
        def first(self) -> "_CalendarWrapper":
            return self

        async def count(self) -> int:
            return 1 if self._state.get("cal_open") else 0

        async def is_visible(self, timeout: int = 0) -> bool:
            del timeout
            return bool(self._state.get("cal_open"))

        def locator(self, sel: str):
            if "month-title" in sel:
                m_title, _ = self._months[self._state["cal_idx"]]
                return _Collection([_Item(m_title)])
            if "year-title" in sel:
                _, y_title = self._months[self._state["cal_idx"]]
                return _Collection([_Item(y_title)] if y_title else [])
            if "span.arrow" in sel:
                def _prev() -> None:
                    self._state["cal_idx"] = max(0, self._state["cal_idx"] - 1)

                def _next() -> None:
                    self._state["cal_idx"] = min(len(self._months) - 1, self._state["cal_idx"] + 1)

                return _Collection([_Item("<", _prev), _Item(">", _next)])
            if "span.day.valid" in sel:
                day_items = []
                for d in self._days:
                    def _pick_day(day_val: str = d) -> None:
                        self._state["selected_day"] = day_val
                        self._state["cal_open"] = False
                        self._state["date_after_cb"]()

                    day_items.append(_Item(d, _pick_day))
                return _Collection(day_items)
            return _Collection([])

    class _PickerContainer:
        def __init__(self, boxes: list[_Item]) -> None:
            self._boxes = boxes

        @property
        def first(self) -> "_PickerContainer":
            return self

        async def count(self) -> int:
            return 1

        def locator(self, sel: str):
            if sel == "div.TUXInputBox":
                return _Collection(self._boxes)
            return _Collection([])

    class _MockSchedulePage:
        def __init__(self, *, mode: str, mismatch_readback: bool = False) -> None:
            self.mode = mode
            self.actions: list[str] = []
            self.state: dict[str, Any] = {
                "cal_open": False,
                "cal_idx": 0,
                "time_open": False,
                "selected_day": None,
                "selected_time": None,
                "date_after_cb": lambda: None,
            }
            if mode == "zh":
                self.date_box = _Item("2026年12月25...", on_click=self._open_cal)
                self.time_box = _Item("00:00", on_click=self._open_time)
                self.tz_box = _Item("(GMT+8) 本地时间")
                self.boxes = [self.date_box, self.time_box, self.tz_box]
                self.months = [("2026年12月", "")]
                self.days = ["25", "26", "27"]
                self.state["date_after_cb"] = lambda: setattr(
                    self.date_box,
                    "_text",
                    "2026年12月25..." if mismatch_readback else "2026年12月26...",
                )
            else:
                self.time_box = _Item("12:00 AM", on_click=self._open_time)
                self.date_box = _Item("Dec 25, 2026", on_click=self._open_cal)
                self.boxes = [self.time_box, self.date_box]
                self.months = [("November", "2026"), ("December", "2026")]
                self.days = ["25", "26", "27"]
                self.state["date_after_cb"] = lambda: setattr(
                    self.date_box,
                    "_text",
                    "Dec 26, 2026",
                )
            self.cal = _CalendarWrapper(self.state, self.months, self.days)

        def _open_cal(self) -> None:
            self.actions.append("open_cal")
            self.state["cal_open"] = True

        def _open_time(self) -> None:
            self.actions.append("open_time")
            self.state["time_open"] = True

        async def wait_for_timeout(self, ms: int) -> None:
            del ms

        def get_by_label(self, label):
            if self.mode == "en" and label == "Schedule":
                return _Item("Schedule", on_click=lambda: self.actions.append("radio_en"))
            return _Collection([])

        def locator(self, sel: str):
            if self.mode == "zh" and '[role="radio"]:has-text("预约发布")' in sel:
                return _Collection([_Item("预约发布", on_click=lambda: self.actions.append("radio_zh"))])
            if sel == "div.scheduled-picker":
                return _PickerContainer(self.boxes)
            if sel == "div.calendar-wrapper":
                return self.cal
            if self.mode == "zh" and self.state["time_open"] and '[role="listbox"] [role="option"]' in sel:
                def _pick_opt() -> None:
                    self.state["selected_time"] = "00:05"
                    self.time_box._text = "00:05"
                    self.state["time_open"] = False

                return _Collection([_Item("00:00"), _Item("00:05", on_click=_pick_opt), _Item("00:10")])
            if self.mode == "en" and self.state["time_open"]:
                if sel == "span.tiktok-timepicker-left":
                    return _Collection([
                        _Item("13"),
                        _Item("14", on_click=lambda: self.actions.append("pick_hour_14")),
                    ])
                if sel == "span.tiktok-timepicker-right":
                    def _pick_min() -> None:
                        self.actions.append("pick_min_30")
                        self.time_box._text = "2:30 PM"
                        self.state["time_open"] = False

                    return _Collection([_Item("25"), _Item("30", on_click=_pick_min)])
            return _Collection([])

    account_file = tmp_path / "state.json"
    account_file.write_text("{}", encoding="utf-8")

    async def _run() -> None:
        # 1) New Chinese TikTok Studio layout: [Date, Time, Timezone] + single-list dropdown
        p_zh = _MockSchedulePage(mode="zh")
        u_zh = TikTokStudioUploader(account_file, title="定时", publish_date=datetime(2026, 12, 26, 0, 5))
        u_zh.locator_base = p_zh
        await u_zh._set_schedule_time(p_zh, datetime(2026, 12, 26, 0, 5))
        assert p_zh.actions == ["radio_zh", "open_cal", "open_time"]
        assert p_zh.state["selected_day"] == "26"
        assert p_zh.state["selected_time"] == "00:05"

        # 2) Classic English TikTok Studio layout: [Time, Date] + two-column timepicker
        p_en = _MockSchedulePage(mode="en")
        u_en = TikTokStudioUploader(account_file, title="Sched", publish_date=datetime(2026, 12, 26, 14, 32))
        u_en.locator_base = p_en
        await u_en._set_schedule_time(p_en, datetime(2026, 12, 26, 14, 32))
        assert p_en.actions == ["radio_en", "open_cal", "open_time", "pick_hour_14", "pick_min_30"]
        assert p_en.state["cal_idx"] == 1
        assert p_en.state["selected_day"] == "26"

        # 3) Mismatched read-back aborts with RuntimeError
        p_bad = _MockSchedulePage(mode="zh", mismatch_readback=True)
        u_bad = TikTokStudioUploader(account_file, title="错配", publish_date=datetime(2026, 12, 26, 0, 5))
        u_bad.locator_base = p_bad
        with pytest.raises(RuntimeError, match="回读校验失败"):
            await u_bad._set_schedule_time(p_bad, datetime(2026, 12, 26, 0, 5))

        # 4) Scheduled confirmation recognizes Chinese success text
        class _SuccessPage:
            url = "https://www.tiktok.com/tiktokstudio/upload?lang=en"

            def locator(self, _sel: str):
                return _FakeLocator(visible=False, present=False)

            async def evaluate(self, _script: str) -> str:
                return "您的视频已预约发布，届时将自动上线。"

            async def wait_for_timeout(self, ms: int) -> None:
                del ms

        p_ok = _SuccessPage()
        u_zh.locator_base = p_ok
        await u_zh._await_publish_confirmation(p_ok, None, timeout_seconds=2.0)

    asyncio.run(_run())


def test_tiktok_schedule_popover_fallbacks_zh_month_year_and_wheel_time(tmp_path: Path) -> None:
    """Verify fallback parsing for '十二月 2026' calendar header and generic 2-column wheel timepicker."""
    from datetime import datetime

    account_file = tmp_path / "state.json"
    account_file.write_text("{}", encoding="utf-8")

    class _Elem:
        def __init__(self, text: str = "", on_click=None) -> None:
            self._text = text
            self._on_click = on_click

        @property
        def first(self) -> "_Elem":
            return self

        async def count(self) -> int:
            return 1

        async def is_visible(self, timeout: int = 0) -> bool:
            del timeout
            return True

        async def scroll_into_view_if_needed(self, timeout: int = 0) -> None:
            del timeout

        async def inner_text(self, timeout: int = 0) -> str:
            del timeout
            return self._text

        async def evaluate(self, _script: str) -> None:
            return None

        async def click(self, timeout: int = 0, force: bool = False) -> None:
            del timeout, force
            if self._on_click:
                self._on_click()

    class _Coll:
        def __init__(self, items: list[_Elem]) -> None:
            self._items = items

        @property
        def first(self) -> _Elem:
            return self._items[0] if self._items else _Empty()

        def nth(self, idx: int) -> _Elem:
            return self._items[idx]

        async def count(self) -> int:
            return len(self._items)

    class _Empty:
        @property
        def first(self) -> "_Empty":
            return self

        async def count(self) -> int:
            return 0

    class _PopoverCalWrapper:
        def __init__(self, on_pick_day) -> None:
            self._on_pick_day = on_pick_day

        @property
        def first(self) -> "_PopoverCalWrapper":
            return self

        async def count(self) -> int:
            return 1

        async def is_visible(self, timeout: int = 0) -> bool:
            del timeout
            return True

        async def inner_text(self, timeout: int = 0) -> str:
            del timeout
            return "十二月 2026 周日 周一 周二 周三 周四 周五 周六 26 27 28 29 30 31"

        def locator(self, sel: str):
            if sel == '[role="gridcell"]:not([aria-disabled="true"])':
                return _Coll([_Elem("27"), _Elem("28", on_click=self._on_pick_day)])
            return _Empty()

    class _FallbackPage:
        def __init__(self) -> None:
            self.actions: list[str] = []
            self.cleared = False
            self.marked_args: list[str] | None = None

        async def wait_for_timeout(self, ms: int) -> None:
            del ms

        async def evaluate(self, script: str, arg=None):
            if "data-sadou-tk-hour" in script and arg is not None:
                self.marked_args = list(arg)
                return {"ok": True, "leftCount": 24, "rightCount": 12}
            if "removeAttribute" in script and arg is None:
                self.cleared = True
            return None

        def locator(self, sel: str):
            if sel == '[role="dialog"]:has([role="gridcell"])':
                return _PopoverCalWrapper(lambda: self.actions.append("day_28"))
            if sel == '[data-sadou-tk-hour="1"]':
                return _Elem("09", on_click=lambda: self.actions.append("hour_09"))
            if sel == '[data-sadou-tk-minute="1"]':
                return _Elem("00", on_click=lambda: self.actions.append("min_00"))
            return _Empty()

    async def _run() -> None:
        page = _FallbackPage()
        uploader = TikTokStudioUploader(account_file, title="兜底测试", publish_date=datetime(2026, 12, 28, 9, 0))
        uploader.locator_base = page
        await uploader._select_schedule_date(page, _Elem("2026年12月26日"), datetime(2026, 12, 28, 9, 0))
        await uploader._select_schedule_time(page, _Elem("01:30"), datetime(2026, 12, 28, 9, 0))
        assert page.actions == ["day_28", "hour_09", "min_00"]
        assert page.marked_args == ["09", "00"]
        assert page.cleared is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 14. Baijiahao native platform scheduling
# ---------------------------------------------------------------------------


def test_baijiahao_schedule_policy_and_bridge_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone
    from sadou.policies import (
        get_platform_policy,
        resolve_schedule_strategy,
        validate_publish_payload,
    )
    from sadou.protocol import RunnerRequest
    from sadou.upstream_bridge import build_upstream_command

    pol = get_platform_policy("baijiahao")
    assert pol.supports_platform_schedule is True
    assert pol.supports_platform_schedule_for("video") is True
    assert pol.schedule_min_lead_seconds == 3600
    assert pol.schedule_max_lead_seconds == 7 * 86400
    assert resolve_schedule_strategy("baijiahao", content_type="video") == "platform"

    now = datetime(2026, 12, 26, 1, 0, tzinfo=timezone(timedelta(hours=8)))
    too_soon = (now + timedelta(minutes=30)).isoformat()
    too_late = (now + timedelta(days=7, minutes=10)).isoformat()
    valid_ts = (now + timedelta(hours=2)).isoformat()

    res_soon = validate_publish_payload(
        "baijiahao",
        content_type="video",
        video_path="v.mp4",
        title="这是一个合规的百家号测试标题",
        publish_mode="scheduled",
        scheduled_at=too_soon,
        now=now,
    )
    assert any("1 小时" in e for e in res_soon["errors"])

    res_late = validate_publish_payload(
        "baijiahao",
        content_type="video",
        video_path="v.mp4",
        title="这是一个合规的百家号测试标题",
        publish_mode="scheduled",
        scheduled_at=too_late,
        now=now,
    )
    assert any("7 天" in e for e in res_late["errors"])

    res_ok = validate_publish_payload(
        "baijiahao",
        content_type="video",
        video_path="v.mp4",
        title="这是一个合规的百家号测试标题",
        publish_mode="scheduled",
        scheduled_at=valid_ts,
        now=now,
    )
    assert res_ok["errors"] == []

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "runtime"))
    prof = tmp_path / "prof"
    prof.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")
    thumb = tmp_path / "cover.jpg"
    thumb.write_bytes(b"jpg")

    # 2026-12-26 18:19 UTC == 2026-12-27 02:19 Beijing time
    req = RunnerRequest(
        action="publish_video",
        content_type="video",
        platform="baijiahao",
        account_id="acc_bjh",
        profile_dir=str(prof),
        video_path=str(video),
        cover_path=str(thumb),
        title="这是一个合规的百家号测试标题",
        publish_mode="scheduled",
        schedule_strategy="platform",
        scheduled_at="2026-12-26T18:19:00+00:00",
    )
    cmd, _env = build_upstream_command(req, work_dir=tmp_path / "work", sau_bin=["sau"])
    assert "--schedule" in cmd
    idx = cmd.index("--schedule")
    assert cmd[idx + 1] == "2026-12-27 02:19"

    import sau_cli

    parser = sau_cli.build_parser()
    parsed = parser.parse_args(cmd[1:])
    assert parsed.platform == "baijiahao"
    assert parsed.action == "upload-video"
    assert parsed.schedule == datetime(2026, 12, 27, 2, 19)


def test_validate_baijiahao_schedule_boundaries() -> None:
    from datetime import datetime, timedelta, timezone

    bj_tz = timezone(timedelta(hours=8))
    now = datetime(2026, 12, 26, 1, 19, tzinfo=bj_tz)

    assert bjh_mod.validate_baijiahao_schedule(0, now=now) is None
    assert bjh_mod.validate_baijiahao_schedule(None, now=now) is None

    with pytest.raises(ValueError, match="晚于当前时间"):
        bjh_mod.validate_baijiahao_schedule(datetime(2026, 12, 26, 1, 0), now=now)

    with pytest.raises(ValueError, match="1 小时"):
        bjh_mod.validate_baijiahao_schedule(datetime(2026, 12, 26, 2, 0), now=now)

    with pytest.raises(ValueError, match="7 天"):
        bjh_mod.validate_baijiahao_schedule(datetime(2027, 1, 2, 1, 20), now=now)

    ok_naive = bjh_mod.validate_baijiahao_schedule(datetime(2026, 12, 26, 2, 19), now=now)
    assert ok_naive == datetime(2026, 12, 26, 2, 19, tzinfo=bj_tz)

    ok_utc = bjh_mod.validate_baijiahao_schedule(
        datetime(2026, 12, 26, 18, 19, tzinfo=timezone.utc),
        now=now,
    )
    assert ok_utc == datetime(2026, 12, 27, 2, 19, tzinfo=bj_tz)


class _BjhSchedOption:
    def __init__(self, text: str, on_click, *, disabled: bool = False) -> None:
        self._text = text
        self._on_click = on_click
        self._disabled = disabled

    @property
    def first(self):
        return self

    async def count(self) -> int:
        return 1

    async def is_visible(self, **_kw: Any) -> bool:
        return True

    async def inner_text(self, **_kw: Any) -> str:
        return self._text

    async def get_attribute(self, name: str, **_kw: Any) -> str | None:
        if name == "aria-disabled":
            return "true" if self._disabled else "false"
        if name == "class":
            return "cheetah-select-item-option cheetah-select-item-option-disabled" if self._disabled else "cheetah-select-item-option"
        return None

    async def scroll_into_view_if_needed(self, **_kw: Any) -> None:
        return None

    async def click(self, **_kw: Any) -> None:
        self._on_click(self._text)


class _BjhOptionList:
    def __init__(self, items: list[_BjhSchedOption]) -> None:
        self._items = items

    @property
    def first(self):
        return self._items[0] if self._items else _FakeLocator(visible=False, present=False)

    def nth(self, idx: int):
        return self._items[idx]

    async def count(self) -> int:
        return len(self._items)


class _BjhDropdown:
    def __init__(self, options: list[_BjhSchedOption]) -> None:
        self._options = options

    @property
    def first(self):
        return self

    @property
    def last(self):
        return self

    async def count(self) -> int:
        return 1

    async def is_visible(self, **_kw: Any) -> bool:
        return True

    def locator(self, sel: str):
        if "option" in sel:
            return _BjhOptionList(self._options)
        return _FakeLocator(visible=False, present=False)


class _BjhSelect:
    def __init__(self, page: "_BjhSchedulePage", key: str, value: str, options: list[str]) -> None:
        self._page = page
        self._key = key
        self.value = value
        self._options = options

    @property
    def first(self):
        return self

    async def count(self) -> int:
        return 1

    async def is_visible(self, **_kw: Any) -> bool:
        return True

    async def inner_text(self, **_kw: Any) -> str:
        return self.value

    async def scroll_into_view_if_needed(self, **_kw: Any) -> None:
        return None

    async def click(self, **_kw: Any) -> None:
        def _pick(chosen: str) -> None:
            self._page.picked.append((self._key, chosen))
            if not self._page.freeze_readback:
                self.value = chosen
            self._page.active_dropdown = None

        self._page.active_dropdown = _BjhDropdown(
            [_BjhSchedOption(opt, _pick) for opt in self._options]
        )

    def locator(self, sel: str):
        if "selection-item" in sel:
            return _FakeLocator(visible=True, present=True, text=self.value)
        if "selector" in sel:
            return self
        return _FakeLocator(visible=False, present=False)


class _BjhSelectCollection:
    def __init__(self, items: list[_BjhSelect]) -> None:
        self._items = items

    def nth(self, idx: int):
        return self._items[idx]

    async def count(self) -> int:
        return len(self._items)


class _BjhScheduleModal:
    def __init__(self, page: "_BjhSchedulePage") -> None:
        self._page = page

    @property
    def first(self):
        return self

    async def count(self) -> int:
        return 1 if self._page.modal_open else 0

    async def is_visible(self, **_kw: Any) -> bool:
        return self._page.modal_open

    def locator(self, sel: str):
        if "cheetah-select" in sel:
            return _BjhSelectCollection(self._page.selects)
        if "定时发布" in sel or "确定" in sel:
            return self._page.confirm_btn
        return _FakeLocator(visible=False, present=False)


class _BjhSchedulePage:
    def __init__(
        self,
        *,
        error_on_open: str | None = None,
        freeze_readback: bool = False,
        redirect_on_confirm: bool = True,
    ) -> None:
        self.url = "https://baijiahao.baidu.com/builder/rc/edit?type=videoV2"
        self.modal_open = False
        self.error_on_open = error_on_open
        self.error_visible = False
        self.freeze_readback = freeze_readback
        self.redirect_on_confirm = redirect_on_confirm
        self.active_dropdown: _BjhDropdown | None = None
        self.picked: list[tuple[str, str]] = []
        self.open_clicked = False
        self.confirm_clicked = False

        self.selects = [
            _BjhSelect(self, "date", "2026-12-26", ["2026-12-26", "2026-12-27", "2026-12-28"]),
            # Include 12点 and 22点 BEFORE 2点 to prove exact matching never picks substring matches
            _BjhSelect(self, "hour", "5点", ["12点", "22点", "2点", "3点"]),
            _BjhSelect(self, "minute", "0分", ["0分", "19分", "30分"]),
        ]
        self.confirm_btn = _FakeLocator(
            visible=True,
            present=True,
            text="定时发布",
            on_click=self._on_confirm,
        )

    def _on_open(self) -> None:
        self.open_clicked = True
        if self.error_on_open:
            self.error_visible = True
        else:
            self.modal_open = True

    def _on_confirm(self) -> None:
        self.confirm_clicked = True
        if self.redirect_on_confirm:
            self.url = "https://baijiahao.baidu.com/builder/rc/clue?id=999"

    async def title(self) -> str:
        return "百家号"

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def screenshot(self, path: str, **_kw: Any) -> None:
        Path(path).write_bytes(b"PNG")

    def locator(self, sel: str):
        if "cheetah-select-dropdown" in sel or 'role="listbox"' in sel or "ant-select-dropdown" in sel:
            if self.active_dropdown is not None:
                return self.active_dropdown
            return _FakeLocator(visible=False, present=False)
        if "定时发文" in sel or ('has-text("定时")' in sel):
            return _BjhScheduleModal(self)
        if "cheetah-modal-wrap:visible" in sel:
            # No stale modal at start; active modal reported only after open_btn click
            return _BjhScheduleModal(self)
        if "schedule-btn" in sel or "timing-btn" in sel or "定时发布" in sel:
            return _FakeLocator(visible=True, present=True, text="定时发布", on_click=self._on_open)
        if "cheetah-message-error" in sel:
            if self.error_visible and self.error_on_open:
                return _FakeLocator(visible=True, present=True, text=self.error_on_open)
            return _FakeLocator(visible=False, present=False)
        return _FakeLocator(visible=False, present=False)


def test_baijiahao_scheduled_submit_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    emitted: list[str] = []
    import utils.sau_events as sau_events

    monkeypatch.setattr(sau_events, "emit_sau_event", lambda evt, **_kw: emitted.append(evt))
    monkeypatch.delenv("SAU_STOP_BEFORE_COMMIT", raising=False)

    bj_tz = timezone(timedelta(hours=8))
    now = datetime(2026, 12, 26, 1, 0, tzinfo=bj_tz)
    target = datetime(2026, 12, 27, 2, 19, tzinfo=bj_tz)
    monkeypatch.setattr(
        bjh_mod,
        "validate_baijiahao_schedule",
        lambda val, now=now: datetime(2026, 12, 27, 2, 19, tzinfo=bj_tz) if val else None,
    )

    page = _BjhSchedulePage()

    async def _run() -> None:
        uploader = bjh_mod.BaiJiaHaoVideo(
            title="这是一个合规的百家号测试标题",
            file_path=str(video),
            tags=[],
            account_file=str(tmp_path / "state.json"),
            thumbnail_path=str(thumb),
            publish_date=target,
        )
        await uploader._submit_publish(page)

    asyncio.run(_run())
    assert page.open_clicked is True
    assert page.picked == [("date", "2026-12-27"), ("hour", "2点"), ("minute", "19分")]
    assert "commit_point" in emitted
    assert page.confirm_clicked is True


def test_baijiahao_scheduled_stop_before_commit_skips_confirm_and_ignores_modal_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    emitted: list[str] = []
    import utils.sau_events as sau_events

    monkeypatch.setattr(sau_events, "emit_sau_event", lambda evt, **_kw: emitted.append(evt))
    monkeypatch.setenv("SAU_STOP_BEFORE_COMMIT", "1")
    monkeypatch.setenv("SAU_PREFLIGHT_DIR", str(tmp_path / "pf_bjh_sched"))

    bj_tz = timezone(timedelta(hours=8))
    target = datetime(2026, 12, 27, 2, 19, tzinfo=bj_tz)
    monkeypatch.setattr(
        bjh_mod,
        "validate_baijiahao_schedule",
        lambda val, now=None: target if val else None,
    )

    page = _BjhSchedulePage()

    async def _run() -> None:
        uploader = bjh_mod.BaiJiaHaoVideo(
            title="这是一个合规的百家号测试标题",
            file_path=str(video),
            tags=[],
            account_file=str(tmp_path / "state.json"),
            thumbnail_path=str(thumb),
            publish_date=target,
        )
        await uploader._submit_publish(page)

    asyncio.run(_run())
    assert page.open_clicked is True
    assert page.picked == [("date", "2026-12-27"), ("hour", "2点"), ("minute", "19分")]
    assert page.confirm_clicked is False
    assert "commit_point" not in emitted


def test_baijiahao_scheduled_guards_readback_mismatch_and_error_toast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "v.mp4"
    thumb = tmp_path / "t.jpg"
    video.write_bytes(b"mp4")
    thumb.write_bytes(b"jpg")

    emitted: list[str] = []
    import utils.sau_events as sau_events

    monkeypatch.setattr(sau_events, "emit_sau_event", lambda evt, **_kw: emitted.append(evt))
    monkeypatch.delenv("SAU_STOP_BEFORE_COMMIT", raising=False)

    bj_tz = timezone(timedelta(hours=8))
    target = datetime(2026, 12, 27, 2, 19, tzinfo=bj_tz)
    monkeypatch.setattr(
        bjh_mod,
        "validate_baijiahao_schedule",
        lambda val, now=None: target if val else None,
    )

    async def _run() -> None:
        uploader = bjh_mod.BaiJiaHaoVideo(
            title="这是一个合规的百家号测试标题",
            file_path=str(video),
            tags=[],
            account_file=str(tmp_path / "state.json"),
            thumbnail_path=str(thumb),
            publish_date=target,
        )

        # 1) Readback mismatch aborts before commit_point and confirm click
        p_mismatch = _BjhSchedulePage(freeze_readback=True)
        with pytest.raises(RuntimeError, match="回读"):
            await uploader._submit_publish(p_mismatch)
        assert p_mismatch.confirm_clicked is False
        assert "commit_point" not in emitted

        # 2) Platform error toast preventing modal open preserves tip and aborts before commit_point
        p_err = _BjhSchedulePage(error_on_open="请选择创作声明类型")
        with pytest.raises(RuntimeError, match="请选择创作声明类型"):
            await uploader._submit_publish(p_err)
        assert p_err.confirm_clicked is False
        assert "commit_point" not in emitted

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 15. YouTube native platform scheduling (API + Studio browser)
# ---------------------------------------------------------------------------


def test_youtube_schedule_policy_and_bridge_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone
    from sadou.policies import (
        get_platform_policy,
        resolve_schedule_strategy,
        validate_publish_payload,
    )
    from sadou.protocol import RunnerRequest
    from sadou.upstream_bridge import build_upstream_command

    pol = get_platform_policy("youtube")
    assert pol.supports_platform_schedule is True
    assert pol.supports_platform_schedule_for("video") is True
    assert pol.schedule_min_lead_seconds == 900
    assert resolve_schedule_strategy("youtube", content_type="video") == "platform"

    now = datetime(2026, 12, 26, 1, 0, tzinfo=timezone(timedelta(hours=8)))
    res_soon = validate_publish_payload(
        "youtube",
        content_type="video",
        video_path="v.mp4",
        title="YT Schedule Test",
        publish_mode="scheduled",
        scheduled_at=(now + timedelta(minutes=10)).isoformat(),
        now=now,
    )
    assert any("15 分钟" in e for e in res_soon["errors"])

    res_ok = validate_publish_payload(
        "youtube",
        content_type="video",
        video_path="v.mp4",
        title="YT Schedule Test",
        publish_mode="scheduled",
        scheduled_at=(now + timedelta(minutes=30)).isoformat(),
        now=now,
    )
    assert res_ok["errors"] == []

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "runtime"))
    prof = tmp_path / "prof"
    prof.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    req = RunnerRequest(
        action="publish_video",
        content_type="video",
        platform="youtube",
        account_id="acc_yt",
        profile_dir=str(prof),
        video_path=str(video),
        title="YT Schedule Test",
        publish_mode="scheduled",
        schedule_strategy="platform",
        scheduled_at="2026-12-26T18:30:00+00:00",  # 2026-12-27 02:30 Beijing time
    )
    cmd, _env = build_upstream_command(req, work_dir=tmp_path / "work", sau_bin=["sau"])
    assert "--schedule" in cmd
    idx = cmd.index("--schedule")
    assert cmd[idx + 1] == "2026-12-27 02:30"

    import sau_cli

    parsed = sau_cli.build_parser().parse_args(cmd[1:])
    assert parsed.platform == "youtube"
    assert parsed.action == "upload-video"
    assert parsed.schedule == datetime(2026, 12, 27, 2, 30)


def test_youtube_schedule_validation_and_locale_helpers() -> None:
    from datetime import datetime, timedelta, timezone
    from uploader.youtube_uploader import main as yt_mod

    bj_tz = timezone(timedelta(hours=8))
    now = datetime(2026, 12, 26, 1, 0, tzinfo=bj_tz)

    assert yt_mod.validate_youtube_schedule(0, now=now) is None
    assert yt_mod.validate_youtube_schedule(None, now=now) is None

    with pytest.raises(ValueError, match="晚于当前时间"):
        yt_mod.validate_youtube_schedule(datetime(2026, 12, 26, 0, 50), now=now)

    with pytest.raises(ValueError, match="15 分钟"):
        yt_mod.validate_youtube_schedule(datetime(2026, 12, 26, 1, 10), now=now)

    ok_dt = yt_mod.validate_youtube_schedule(datetime(2026, 12, 26, 1, 20), now=now)
    assert ok_dt == datetime(2026, 12, 26, 1, 20, tzinfo=bj_tz)

    target = datetime(2026, 12, 27, 14, 30, tzinfo=bj_tz)
    midnight = datetime(2026, 12, 27, 0, 0, tzinfo=bj_tz)
    noon = datetime(2026, 12, 27, 12, 30, tzinfo=bj_tz)

    # Date formats & round-trip parsing
    for sample, expected in (
        ("2026年12月26日", "2026年12月27日"),
        ("Dec 26, 2026", "Dec 27, 2026"),
        ("2026/12/26", "2026/12/27"),
        ("2026-12-26", "2026-12-27"),
    ):
        formatted = yt_mod._format_yt_date_matching_sample(target, sample)
        assert formatted == expected
        assert yt_mod._parse_yt_date_text(formatted) == (2026, 12, 27)

    # Time formats & 12h edge cases
    assert yt_mod._format_yt_time_matching_sample(target, "09:00") == "14:30"
    assert yt_mod._parse_yt_time_text("14:30") == (14, 30)

    assert yt_mod._format_yt_time_matching_sample(target, "9:00 AM") == "2:30 PM"
    assert yt_mod._parse_yt_time_text("2:30 PM") == (14, 30)

    assert yt_mod._format_yt_time_matching_sample(midnight, "9:00 AM") == "12:00 AM"
    assert yt_mod._parse_yt_time_text("12:00 AM") == (0, 0)

    assert yt_mod._format_yt_time_matching_sample(noon, "9:00 AM") == "12:30 PM"
    assert yt_mod._parse_yt_time_text("12:30 PM") == (12, 30)

    assert yt_mod._format_yt_time_matching_sample(target, "上午9:00") == "下午2:30"
    assert yt_mod._parse_yt_time_text("下午2:30") == (14, 30)


def test_youtube_browser_configure_schedule_locales_and_readback_guard(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone
    from uploader.youtube_uploader import main as yt_mod

    class _YtInput:
        def __init__(self, value: str, *, freeze: bool = False) -> None:
            self.value = value
            self.freeze = freeze
            self.filled: list[str] = []

        @property
        def first(self):
            return self

        async def count(self) -> int:
            return 1

        async def is_visible(self, **_kw: Any) -> bool:
            return True

        async def click(self, **_kw: Any) -> None:
            return None

        async def input_value(self, **_kw: Any) -> str:
            return self.value

        async def inner_text(self, **_kw: Any) -> str:
            return self.value

        async def fill(self, val: str) -> None:
            self.filled.append(val)
            if not self.freeze:
                self.value = val

    class _YtSchedulePage:
        def __init__(self, date_sample: str, time_sample: str, *, freeze_time: bool = False) -> None:
            self.keyboard = _FakeKeyboard()
            self.radio_clicked = False
            self.date_input = _YtInput(date_sample)
            self.time_input = _YtInput(time_sample, freeze=freeze_time)
            self.date_trigger = _FakeLocator(visible=True, present=True, text=date_sample)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        async def evaluate(self, _script: str):
            return None

        def locator(self, sel: str):
            if "schedule-radio-button" in sel or 'name="SCHEDULE"' in sel or "second-container-expand-button" in sel:
                return _FakeLocator(
                    visible=True,
                    present=True,
                    on_click=lambda: setattr(self, "radio_clicked", True),
                )
            if "datepicker-trigger" in sel:
                return _FakeLocator(
                    visible=True,
                    present=True,
                    text=self.date_input.value,
                )
            if "ytcp-date-picker" in sel:
                return self.date_input
            if "time-of-day" in sel:
                return self.time_input
            return _FakeLocator(visible=False, present=False)

    bj_tz = timezone(timedelta(hours=8))
    target = datetime(2026, 12, 27, 14, 30, tzinfo=bj_tz)

    async def _run() -> None:
        uploader = yt_mod.YouTubeVideo(
            "YT Browser Sched",
            str(tmp_path / "v.mp4"),
            [],
            str(tmp_path / "state.json"),
            publish_date=target,
        )

        # Chinese locale
        p_zh = _YtSchedulePage("2026年12月26日", "下午1:00")
        rb_zh = await uploader._configure_schedule(p_zh, target)
        assert p_zh.radio_clicked is True
        assert p_zh.date_input.filled == ["2026年12月27日"]
        assert p_zh.time_input.filled == ["下午2:30"]
        assert "2026年12月27日" in rb_zh and "下午2:30" in rb_zh

        # English locale
        p_en = _YtSchedulePage("Dec 26, 2026", "9:00 AM")
        rb_en = await uploader._configure_schedule(p_en, target)
        assert p_en.date_input.filled == ["Dec 27, 2026"]
        assert p_en.time_input.filled == ["2:30 PM"]
        assert "Dec 27, 2026" in rb_en and "2:30 PM" in rb_en

        # Readback mismatch guard
        p_bad = _YtSchedulePage("Dec 26, 2026", "9:00 AM", freeze_time=True)
        with pytest.raises(RuntimeError, match="回读不一致"):
            await uploader._configure_schedule(p_bad, target)

    asyncio.run(_run())


def test_youtube_persistent_profile_and_known_channel_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from uploader.youtube_uploader import main as yt_mod

    state_file = tmp_path / "storage_state.json"
    state_file.write_text("{}", encoding="utf-8")
    snap_file = tmp_path / ".sau_verified_identity.json"
    snap_file.write_text(
        json.dumps({"platform": "youtube", "platform_uid": "yt_channel:UC_SNAP_123456"}),
        encoding="utf-8",
    )

    monkeypatch.delenv("SAU_EXPECTED_PLATFORM_UID", raising=False)
    assert yt_mod._known_youtube_channel_id(state_file) == "UC_SNAP_123456"
    monkeypatch.setenv("SAU_EXPECTED_PLATFORM_UID", "yt_channel:UC_ENV_999999")
    assert yt_mod._known_youtube_channel_id(state_file) == "UC_ENV_999999"

    monkeypatch.delenv("SAU_DISABLE_PERSISTENT_PROFILE", raising=False)
    monkeypatch.delenv("SAU_BROWSER_USER_DATA_DIR", raising=False)
    assert yt_mod._resolve_youtube_persistent_profile(state_file) is None

    bp = tmp_path / "browser_profile"
    (bp / "Default").mkdir(parents=True)
    assert yt_mod._resolve_youtube_persistent_profile(state_file) == bp.resolve()

    monkeypatch.setenv("SAU_BROWSER_USER_DATA_DIR", str(bp))
    assert yt_mod._resolve_youtube_persistent_profile(state_file) is None

    monkeypatch.delenv("SAU_BROWSER_USER_DATA_DIR", raising=False)
    monkeypatch.setenv("SAU_DISABLE_PERSISTENT_PROFILE", "1")
    assert yt_mod._resolve_youtube_persistent_profile(state_file) is None

    # Also verify YouTube Studio narrow no-break space (\u202f) before PM parses cleanly
    assert yt_mod._parse_yt_time_text("2:30\u202fPM") == (14, 30)
