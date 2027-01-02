"""抖音登录检测：页面没打开不算登录失效，真到了登录页才算。

用真实浏览器和本机模拟页面，不访问抖音。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from test_manual_publish_browser import _CHROME

from sadou.runner.error_classifier import _classify_upstream_error
from sadou.upstream_bridge import VENDORED_SAU_DIR

needs_chrome = pytest.mark.skipif(_CHROME is None, reason="没有可用的 Chrome")
_LOGIN = "<p>扫码登录</p>"
_READY = "<p>发布视频</p>"


@pytest.fixture
def dy(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    import uploader.douyin_uploader.main as mod

    async def _no_identity(*_args: Any) -> None:
        return None

    monkeypatch.setattr(mod, "_extract_and_write_douyin_identity", _no_identity)
    monkeypatch.setattr(mod, "_build_launch_kwargs", lambda *_a, **_k: {"headless": True, "executable_path": _CHROME})
    return mod


@pytest.fixture
def account(tmp_path: Path) -> str:
    path = tmp_path / "storage_state.json"
    path.write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")
    return str(path)


def _serve(monkeypatch: pytest.MonkeyPatch, mod: Any, bodies: list[str | None]) -> list[str]:
    """第 N 次打开返回第 N 份内容，None 表示断网。"""
    visits: list[str] = []
    real = mod.set_init_script

    async def patched(context: Any) -> Any:
        context = await real(context)

        async def handler(route: Any) -> None:
            if route.request.resource_type != "document":
                await route.abort()
                return
            visits.append(route.request.url)
            body = bodies[min(len(visits), len(bodies)) - 1]
            if body is None:
                await route.abort("internetdisconnected")
            else:
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        await context.route("**/*", handler)
        return context

    monkeypatch.setattr(mod, "set_init_script", patched)
    return visits


@needs_chrome
def test_offline_is_reported_as_network_not_logged_out(dy: Any, account: str, monkeypatch: pytest.MonkeyPatch) -> None:
    visits = _serve(monkeypatch, dy, [None])
    with pytest.raises(dy.DouyinPageNotLoaded) as err:
        asyncio.run(dy.cookie_auth(account))
    assert len(visits) == 3
    line = f"{type(err.value).__name__}: {err.value}"
    assert _classify_upstream_error([line], 1)[0] == "network"


@needs_chrome
def test_login_page_is_still_logged_out(dy: Any, account: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, dy, [_LOGIN])
    assert asyncio.run(dy.cookie_auth(account)) is False


@needs_chrome
def test_login_page_seen_once_wins_over_later_network_errors(
    dy: Any, account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, dy, [_LOGIN, None])
    assert asyncio.run(dy.cookie_auth(account)) is False


@needs_chrome
def test_recovers_when_a_retry_loads(dy: Any, account: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, dy, [None, _READY])
    assert asyncio.run(dy.cookie_auth(account)) is True


def test_setup_still_opens_login_but_never_calls_it_expired(
    dy: Any, account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def offline(_path: str) -> bool:
        raise dy.DouyinPageNotLoaded("timeout")

    async def login(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"success": True}

    monkeypatch.setattr(dy, "cookie_auth", offline)
    monkeypatch.setattr(dy, "douyin_cookie_gen", login)
    assert asyncio.run(dy.douyin_setup(account, handle=True)) is True
    with pytest.raises(dy.DouyinPageNotLoaded):
        asyncio.run(dy.douyin_setup(account, handle=False))


@needs_chrome
def test_account_known_to_douyin_is_valid_even_with_login_words_on_page(
    dy: Any, account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, dy, [_LOGIN])

    async def known(_context: Any) -> tuple[bool, int]:
        return True, 200

    monkeypatch.setattr(dy, "_douyin_api_user", known)
    assert asyncio.run(dy.cookie_auth(account)) is True


@needs_chrome
def test_expired_login_says_why(
    dy: Any, account: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(monkeypatch, dy, [_LOGIN])
    assert asyncio.run(dy.cookie_auth(account)) is False
    out = capsys.readouterr().out
    assert "[login-check] expired: 页面停在 /creator-micro/content/upload，出现登录提示" in out
    assert "没有登录凭据" in out


def test_posting_goes_on_when_the_open_window_was_signed_in(
    dy: Any, account: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_recognised(_file: str) -> bool:
        return False

    monkeypatch.setattr(dy, "cookie_auth", not_recognised)
    assert asyncio.run(dy.douyin_setup(account)) is False
    dy.login_check.mark_window_confirmed(Path(account).parent)
    assert asyncio.run(dy.douyin_setup(account)) is True
