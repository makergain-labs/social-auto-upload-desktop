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
