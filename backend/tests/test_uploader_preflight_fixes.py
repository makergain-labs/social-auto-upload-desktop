"""Regression unit tests for uploader preflight fixes (iqiyi, bilibili, xiaoyuzhou, tiktok, toutiao)."""

from __future__ import annotations

import asyncio
import importlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

VENDOR_ROOT = Path(__file__).resolve().parents[1] / "src" / "sadou" / "vendor" / "upstream_sau"


def _ensure_vendor_path() -> None:
    s = str(VENDOR_ROOT)
    if s not in sys.path:
        sys.path.insert(0, s)


class _FakeLocator:
    def __init__(self, *, visible: bool = False, count: int = 0, on_click=None) -> None:
        self._visible = visible
        self._count = count
        self._on_click = on_click
        self.clicked = 0

    @property
    def first(self) -> _FakeLocator:
        return self

    async def count(self) -> int:
        return self._count

    async def is_visible(self, timeout: int = 0) -> bool:
        del timeout
        return self._visible

    def locator(self, selector: str) -> _FakeLocator:
        if callable(self._on_click):
            return self._on_click(selector)
        return _FakeLocator()

    async def click(self, timeout: int = 0) -> None:
        del timeout
        self.clicked += 1
        if callable(self._on_click):
            self._on_click("__click__")


def test_iqiyi_wait_for_upload_complete_surfaces_specific_failure_reason() -> None:
    _ensure_vendor_path()
    mod = importlib.import_module("uploader.iqiyi_uploader.main")

    class _FakePage:
        async def wait_for_timeout(self, ms: int) -> None:
            del ms

        async def evaluate(self, script: str) -> str:
            del script
            return "test_clip.mp4\n上传失败：视频时长过短，无法上传\n视频大小：10KB"

    with pytest.raises(RuntimeError, match="视频时长过短，无法上传"):
        asyncio.run(mod._wait_for_upload_complete(_FakePage(), timeout_s=5.0))


def test_bilibili_check_account_handles_timeout_cleanly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import requests

    _ensure_vendor_path()
    mod = importlib.import_module("sau_commands.bilibili")
    native_client = importlib.import_module("uploader.bilibili_uploader.native_client")
    cookie_file = tmp_path / "biliup_cookies.json"
    cookie_file.write_text(
        '{"cookie_info": {"cookies": [{"name": "SESSDATA", "value": "sess"}, {"name": "bili_jct", "value": "csrf"}]}}',
        encoding="utf-8",
    )

    captured: dict[str, object] = {}

    def _fake_probe(cookies, *, proxy=None, timeout=15.0):
        del cookies, proxy
        captured["timeout"] = timeout
        raise requests.Timeout("timed out")

    monkeypatch.setattr(mod, "resolve_account_file", lambda platform, account: cookie_file)
    monkeypatch.setattr(native_client, "_probe_nav", _fake_probe)

    ok = asyncio.run(mod.check_bilibili_account("acc_test"))
    assert ok is False
    assert captured["timeout"] == 15.0


def test_xiaoyuzhou_extract_podcast_id_ignores_create_route() -> None:
    _ensure_vendor_path()
    mod = importlib.import_module("uploader.xiaoyuzhou_uploader.main")

    assert mod._extract_podcast_id("/podcast/67b4c3ef5d8f42b35ac54993") == "67b4c3ef5d8f42b35ac54993"
    assert mod._extract_podcast_id("/podcast/67b4c3ef5d8f42b35ac54993/episode") == "67b4c3ef5d8f42b35ac54993"
    assert mod._extract_podcast_id("https://podcaster.xiaoyuzhoufm.com/podcast/67b4c3ef5d8f42b35ac54993") == "67b4c3ef5d8f42b35ac54993"
    assert mod._extract_podcast_id("/podcast/create") is None
    assert mod._extract_podcast_id("/podcast/new") is None
    assert mod._extract_podcast_id("") is None


def test_tiktok_dialog_selector_and_discard_priority() -> None:
    _ensure_vendor_path()
    mod = importlib.import_module("uploader.tk_uploader.studio")
    cls = mod.TikTokStudioUploader

    # Topmost confirm/TUX modals must be checked BEFORE background Dialog__content.
    idx_confirm = cls._DIALOG_SELECTORS.index("div.common-modal-confirm-modal")
    idx_tux = cls._DIALOG_SELECTORS.index("div.TUXModal")
    idx_open = cls._DIALOG_SELECTORS.index("[role='dialog'][data-state='open']")
    assert idx_confirm < idx_open
    assert idx_tux < idx_open

    # Discard / 放弃 must precede Not now / Cancel to avoid Cancel <-> Not now ping-pong.
    idx_discard_zh = cls._DIALOG_CLOSE_SELECTORS.index("button:has-text('放弃')")
    idx_discard_en = cls._DIALOG_CLOSE_SELECTORS.index("button:has-text('Discard')")
    idx_not_now = cls._DIALOG_CLOSE_SELECTORS.index("button:has-text('Not now')")
    idx_cancel = cls._DIALOG_CLOSE_SELECTORS.index("button:has-text('Cancel')")
    assert idx_discard_zh < idx_not_now < idx_cancel
    assert idx_discard_en < idx_not_now < idx_cancel

    # Verify _close_open_dialogs clicks Discard (never Not now) on a mocked confirm modal.
    state = {"open": True, "clicked": []}

    class _MockButton:
        def __init__(self, sel: str) -> None:
            self._sel = sel

        @property
        def first(self) -> _MockButton:
            return self

        async def count(self) -> int:
            return 1 if self._sel in {"button:has-text('Not now')", "button:has-text('Discard')"} else 0

        async def is_visible(self, timeout: int = 0) -> bool:
            del timeout
            return state["open"] and self._sel in {"button:has-text('Not now')", "button:has-text('Discard')"}

        async def click(self, timeout: int = 0) -> None:
            del timeout
            state["clicked"].append(self._sel)
            if self._sel == "button:has-text('Discard')":
                state["open"] = False

    class _MockDialog:
        def __init__(self, sel: str) -> None:
            self._sel = sel

        @property
        def first(self) -> _MockDialog:
            return self

        async def count(self) -> int:
            return 1 if state["open"] and self._sel == "div.common-modal-confirm-modal" else 0

        async def is_visible(self, timeout: int = 0) -> bool:
            del timeout
            return state["open"] and self._sel == "div.common-modal-confirm-modal"

        def locator(self, btn_sel: str) -> _MockButton:
            return _MockButton(btn_sel)

    class _MockPage:
        def locator(self, d_sel: str) -> _MockDialog:
            return _MockDialog(d_sel)

        async def wait_for_timeout(self, ms: int) -> None:
            del ms

        keyboard = SimpleNamespace(press=lambda key: None)

    uploader = object.__new__(cls)
    closed = asyncio.run(uploader._close_open_dialogs(_MockPage()))
    assert closed is True
    assert state["clicked"] == ["button:has-text('Discard')"]


def test_toutiao_dismiss_platform_interstitials_clicks_got_it() -> None:
    _ensure_vendor_path()
    mod = importlib.import_module("utils.publish_helpers")

    clicked_sels: list[str] = []

    class _FakePage:
        def locator(self, sel: str) -> _FakeLocator:
            def _on_click(_: str) -> None:
                clicked_sels.append(sel)

            return _FakeLocator(visible=(sel == ":text-is('我知道了')"), count=(1 if sel == ":text-is('我知道了')" else 0), on_click=_on_click)

        async def wait_for_timeout(self, ms: int) -> None:
            del ms

    dismissed = asyncio.run(mod.dismiss_platform_interstitials(_FakePage(), "toutiao"))
    assert dismissed == [":text-is('我知道了')"]
    assert clicked_sels == [":text-is('我知道了')"]
