"""Tests for the 4 newly completed platforms (toutiao, tiktok, threads, x) & X OAuth 2.0 PKCE."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.protocol import RunnerRequest
from sadou.sau_runner import _validate_local_credential_file, execute_request
from sadou.security import generate_token
from sadou.upstream_bridge import VENDORED_SAU_DIR


def _ensure_vendor_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))


@pytest.fixture(autouse=True)
def _isolate_vendor_modules():
    before = {k for k in sys.modules if k == "conf" or k == "uploader" or k.startswith("uploader.")}
    yield
    for name in list(sys.modules):
        if (name == "conf" or name == "uploader" or name.startswith("uploader.")) and name not in before:
            sys.modules.pop(name, None)


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any] | None = None, text: str | None = None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text if text is not None else json.dumps(self._payload)
        self.content = self.text.encode("utf-8")

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> dict[str, Any]:
        return self._payload


def test_x_pkce_pair_and_authorize_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.x_uploader.main import X_OAUTH2_SCOPES, build_oauth2_authorize_url, generate_pkce_pair

    verifier, challenge = generate_pkce_pair()
    assert len(verifier) >= 43
    assert "=" not in verifier and "=" not in challenge
    url = build_oauth2_authorize_url(
        client_id="cid_demo",
        redirect_uri="http://127.0.0.1:8787/callback",
        state="state_123",
        code_challenge=challenge,
    )
    parsed = urlsplit(url)
    qs = parse_qs(parsed.query)
    assert parsed.netloc == "x.com"
    assert qs["client_id"] == ["cid_demo"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"] == ["state_123"]
    assert set(qs["scope"][0].split()) == set(X_OAUTH2_SCOPES)


def test_x_oauth2_code_exchange_public_and_confidential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.x_uploader import main as x_mod

    seen_headers: list[dict[str, str]] = []

    def fake_post(url: str, headers=None, data=None, **kwargs):
        assert url == x_mod.X_OAUTH2_TOKEN_URL
        seen_headers.append(dict(headers or {}))
        return _FakeResponse(200, {"access_token": "tok_ok", "refresh_token": "ref_ok"})

    monkeypatch.setattr(x_mod.requests, "post", fake_post)

    # Public client (no client_secret)
    r_pub = x_mod.exchange_oauth2_code(
        client_id="pub_cid",
        code="c1",
        redirect_uri="http://127.0.0.1:8787/callback",
        code_verifier="ver1",
    )
    assert r_pub["access_token"] == "tok_ok"
    assert "Authorization" not in seen_headers[0]

    # Confidential client (Basic auth header)
    r_conf = x_mod.exchange_oauth2_code(
        client_id="conf_cid",
        client_secret="conf_sec",
        code="c2",
        redirect_uri="http://127.0.0.1:8787/callback",
        code_verifier="ver2",
    )
    assert r_conf["refresh_token"] == "ref_ok"
    assert seen_headers[1].get("Authorization", "").startswith("Basic ")


def test_x_oauth2_pkce_loopback_login_saves_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.x_uploader import main as x_mod

    creds_path = tmp_path / "x_credentials.json"

    def fake_post(url: str, headers=None, data=None, **kwargs):
        assert url == x_mod.X_OAUTH2_TOKEN_URL
        assert data["code"] == "test_auth_code"
        return _FakeResponse(200, {"access_token": "pkce_tok", "refresh_token": "pkce_ref"})

    def fake_request(method: str, url: str, headers=None, **kwargs):
        assert url == x_mod.X_USERS_ME_URL
        assert headers["Authorization"] == "Bearer pkce_tok"
        return _FakeResponse(200, {"data": {"id": "77", "username": "sadou_pkce"}})

    monkeypatch.setattr(x_mod.requests, "post", fake_post)
    monkeypatch.setattr(x_mod.requests, "request", fake_request)

    callback_error: list[Exception] = []
    cancel_event = threading.Event()

    def hit_callback(auth_url: str) -> None:
        qs = parse_qs(urlsplit(auth_url).query)
        redirect_uri = qs["redirect_uri"][0]
        state = qs["state"][0]

        def _send() -> None:
            try:
                urllib.request.urlopen(
                    f"{redirect_uri}?state={state}&code=test_auth_code", timeout=5
                ).read()
            except Exception as exc:
                callback_error.append(exc)
                if isinstance(exc, OSError):
                    cancel_event.set()

        threading.Thread(target=_send, daemon=True).start()

    try:
        res = x_mod.run_oauth2_pkce_login(
            creds_path,
            client_id="cid_loopback",
            port=0,
            timeout_seconds=10,
            open_browser=False,
            on_auth_url=hit_callback,
            cancel_event=cancel_event,
        )
    except PermissionError:
        pytest.skip("Loopback socket blocked in sandbox")
    except RuntimeError:
        if callback_error and isinstance(callback_error[0], OSError):
            pytest.skip(f"Loopback HTTP request blocked in sandbox: {callback_error[0]}")
        raise
    if callback_error and isinstance(callback_error[0], OSError):
        pytest.skip(f"Loopback HTTP request blocked in sandbox: {callback_error[0]}")

    assert not callback_error
    assert res["ok"] is True
    assert res["username"] == "sadou_pkce"
    assert res["has_refresh_token"] is True
    stored = json.loads(creds_path.read_text(encoding="utf-8"))
    assert stored["oauth2_access_token"] == "pkce_tok"
    assert stored["oauth2_refresh_token"] == "pkce_ref"
    if os.name != "nt":
        assert stat.S_IMODE(creds_path.stat().st_mode) == 0o600


def test_x_oauth2_upload_image_video_create_verify_delete_and_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.x_uploader import main as x_mod

    creds_path = tmp_path / "x_credentials.json"
    x_mod.save_x_credentials(
        creds_path,
        {
            "oauth2_access_token": "expired_tok",
            "oauth2_refresh_token": "ref_old",
            "oauth2_client_id": "client_123",
            "oauth2_client_secret": "secret_456",
        },
    )
    img = tmp_path / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n1234")
    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"0" * 16)

    calls: list[tuple[str, str]] = []

    def fake_request(method: str, url: str, headers=None, **kwargs):
        calls.append((method, url))
        auth_h = (headers or {}).get("Authorization", "")
        if url == x_mod.X_USERS_ME_URL:
            if "expired_tok" in auth_h:
                return _FakeResponse(401, {"error": "unauthorized"})
            return _FakeResponse(200, {"data": {"id": "42", "username": "sadou_dev"}})
        if url == x_mod.X_MEDIA_UPLOAD_V2_URL and method == "POST":
            return _FakeResponse(200, {"data": {"id": "media_img_1"}})
        if url == f"{x_mod.X_MEDIA_UPLOAD_V2_URL}/initialize" and method == "POST":
            return _FakeResponse(200, {"data": {"id": "media_vid_1"}})
        if url == x_mod.X_TWEET_CREATE_URL and method == "POST":
            return _FakeResponse(201, {"data": {"id": "999888777"}})
        if url == f"{x_mod.X_TWEET_CREATE_URL}/999888777" and method == "GET":
            return _FakeResponse(200, {"data": {"id": "999888777", "text": "hello world"}})
        if url == f"{x_mod.X_TWEET_CREATE_URL}/999888777" and method == "DELETE":
            return _FakeResponse(200, {"data": {"deleted": True}})
        raise AssertionError(f"Unexpected request: {method} {url}")

    def fake_post(url: str, headers=None, **kwargs):
        calls.append(("POST", url))
        if url == x_mod.X_OAUTH2_TOKEN_URL:
            return _FakeResponse(200, {"access_token": "fresh_tok", "refresh_token": "ref_new"})
        if url == f"{x_mod.X_MEDIA_UPLOAD_V2_URL}/media_vid_1/append":
            return _FakeResponse(204, {}, text="")
        if url == f"{x_mod.X_MEDIA_UPLOAD_V2_URL}/media_vid_1/finalize":
            return _FakeResponse(
                200,
                {"data": {"processing_info": {"state": "pending", "check_after_secs": 1}}},
            )
        raise AssertionError(f"Unexpected post: {url}")

    def fake_get(url: str, headers=None, **kwargs):
        calls.append(("GET", url))
        if "command=STATUS" in url and "media_vid_1" in url:
            return _FakeResponse(200, {"data": {"processing_info": {"state": "succeeded"}}})
        raise AssertionError(f"Unexpected get: {url}")

    monkeypatch.setattr(x_mod.requests, "request", fake_request)
    monkeypatch.setattr(x_mod.requests, "post", fake_post)
    monkeypatch.setattr(x_mod.requests, "get", fake_get)
    monkeypatch.setattr(x_mod.time, "sleep", lambda _s: None)

    check = x_mod.x_check_auth(creds_path)
    assert check["ok"] is True
    assert check["username"] == "sadou_dev"
    rotated = x_mod.load_x_credentials(creds_path)
    assert rotated["oauth2_access_token"] == "fresh_tok"
    assert rotated["oauth2_refresh_token"] == "ref_new"

    assert x_mod.upload_image(img, rotated, creds_path=creds_path) == "media_img_1"
    mid_vid = x_mod.upload_video(vid, rotated, creds_path=creds_path, chunk_bytes=6)
    assert mid_vid == "media_vid_1"
    assert sum(1 for _m, u in calls if u.endswith("/append")) == 3

    created = x_mod.create_tweet("hello world", [mid_vid], creds_path, rotated)
    assert created["work_url"] == "https://x.com/sadou_dev/status/999888777"
    assert x_mod.verify_tweet(created["work_url"], creds_path)["status"] == "verified"
    assert x_mod.delete_tweet(created["work_url"], creds_path)["deleted"] is True


def test_x_credentials_api_oauth2_only_and_authorize_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_vendor_path(monkeypatch, tmp_path)
    settings = Settings(home_dir=tmp_path / "sau", port=17931)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17931)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17931") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "x", "display_name": "MakerGain X"},
        ).json()
        aid = acc["id"]

        r0 = client.get(f"/api/v1/accounts/{aid}/x-credentials", headers=headers)
        assert r0.status_code == 200
        assert r0.json()["configured"] is False
        assert r0.json()["callback_uri"] == "http://127.0.0.1:8787/callback"

        # Save manual OAuth 2.0 credentials
        r1 = client.put(
            f"/api/v1/accounts/{aid}/x-credentials",
            headers=headers,
            json={
                "oauth2_client_id": "cid_1234567890",
                "oauth2_client_secret": "SUPER_SECRET_CLIENT",
                "oauth2_access_token": "SUPER_SECRET_ACCESS",
                "oauth2_refresh_token": "SUPER_SECRET_REFRESH",
                "verify_now": False,
            },
        )
        assert r1.status_code == 200
        body = r1.json()
        assert body["configured"] is True
        assert body["has_oauth2_refresh_token"] is True
        assert body["oauth2_client_id_masked"] == "cid_****7890"
        assert "SUPER_SECRET_CLIENT" not in r1.text
        assert "SUPER_SECRET_ACCESS" not in r1.text
        assert "SUPER_SECRET_REFRESH" not in r1.text

        cred_file = Path(acc["profile_dir"]) / "x_credentials.json"
        if os.name != "nt":
            assert stat.S_IMODE(cred_file.stat().st_mode) == 0o600
        assert _validate_local_credential_file("x", cred_file)[0] is True

        # Mock run_oauth2_pkce_login for POST /x-oauth2/authorize
        from uploader.x_uploader import main as x_mod

        def fake_pkce(cpath, *, client_id, client_secret, port, proxy, timeout_seconds, cancel_event=None):
            x_mod.save_x_credentials(
                cpath,
                {
                    "oauth2_client_id": client_id,
                    "oauth2_client_secret": client_secret,
                    "oauth2_access_token": "new_pkce_tok",
                    "oauth2_refresh_token": "new_pkce_ref",
                    "username": "sadou_official",
                    "user_id": "101",
                },
            )
            return {"ok": True, "username": "sadou_official", "user_id": "101"}

        monkeypatch.setattr(x_mod, "run_oauth2_pkce_login", fake_pkce)
        r_auth = client.post(
            f"/api/v1/accounts/{aid}/x-oauth2/authorize",
            headers=headers,
            json={"oauth2_client_id": "cid_1234567890"},
        )
        assert r_auth.status_code == 200
        assert r_auth.json()["verified"] is True
        assert r_auth.json()["username"] == "sadou_official"

        acc_after = client.get("/api/v1/accounts", headers=headers).json()[0]
        assert acc_after["health_status"] == "ok"

        r_del = client.delete(f"/api/v1/accounts/{aid}/x-credentials", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["configured"] is False
        assert not cred_file.exists()


def test_x_runner_works_without_chrome_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mock_sau = tmp_path / "mock_x_sau.py"
    mock_sau.write_text(
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if 'login' in args or 'check' in args:\n"
        "    print('valid (oauth2, @sadou)', flush=True)\n"
        "else:\n"
        "    print('@@SAU_EVENT@@ {\"event\":\"commit_point\",\"message\":\"sending tweet\"}', flush=True)\n"
        "    print('https://x.com/sadou/status/123456789', flush=True)\n",
        encoding="utf-8",
    )
    mock_sau.chmod(mock_sau.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("SAU_UPSTREAM_BIN", str(mock_sau))

    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / "x_credentials.json").write_text(
        json.dumps({"oauth2_access_token": "tok_abc"}), encoding="utf-8"
    )
    img = tmp_path / "img.png"
    img.write_bytes(b"png")

    rc_login = execute_request(
        RunnerRequest(
            action="login_account",
            platform="x",
            account_id="acc_x",
            profile_dir=str(prof),
            chrome_executable=None,
        )
    )
    assert rc_login == 0
    assert '"status": "success"' in capsys.readouterr().out

    rc_pub = execute_request(
        RunnerRequest(
            action="publish_note",
            content_type="image_note",
            platform="x",
            account_id="acc_x",
            profile_dir=str(prof),
            chrome_executable=None,
            media_paths=[str(img)],
            title="Hello X",
            dry_run=False,
        )
    )
    assert rc_pub == 0
    out = capsys.readouterr().out
    assert "https://x.com/sadou/status/123456789" in out
    assert '"event": "commit_point"' in out


class _FakeLocator:
    def __init__(
        self,
        *,
        visible: bool = True,
        exists: bool = True,
        items: list["_FakeLocator"] | None = None,
        on_click=None,
        on_set_input_files=None,
        input_value: str = "",
        children: dict[str, "_FakeLocator"] | None = None,
    ):
        self._visible = visible
        self._exists = exists
        self._items = items
        self._on_click = on_click
        self._on_set_input_files = on_set_input_files
        self._input_value = input_value
        self._children = children or {}

    @property
    def first(self) -> "_FakeLocator":
        if self._items is not None:
            return self._items[0] if self._items else _FakeLocator(visible=False, exists=False)
        return self

    @property
    def last(self) -> "_FakeLocator":
        if self._items is not None:
            return self._items[-1] if self._items else _FakeLocator(visible=False, exists=False)
        return self

    def nth(self, idx: int) -> "_FakeLocator":
        if self._items is not None:
            return self._items[idx]
        return self

    async def count(self) -> int:
        if self._items is not None:
            return len(self._items)
        return 1 if self._exists else 0

    async def is_visible(self) -> bool:
        return self._visible and self._exists

    async def input_value(self) -> str:
        return self._input_value

    async def click(self, timeout: int = 5000) -> None:
        if self._on_click is not None:
            self._on_click()

    async def set_input_files(self, path: str) -> None:
        if self._on_set_input_files is not None:
            self._on_set_input_files(path)

    def locator(self, selector: str) -> "_FakeLocator":
        return self._children.get(selector, _FakeLocator(visible=False, exists=False))

    def get_by_text(self, text: str, exact: bool = False) -> "_FakeLocator":
        return self._children.get(f"text:{text}", _FakeLocator(visible=False, exists=False))

    def get_by_role(self, role: str, name: str = "") -> "_FakeLocator":
        return self._children.get(f"role:{role}:{name}", _FakeLocator(visible=False, exists=False))


def test_toutiao_upload_cover_handles_dialog_container_two_step_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import asyncio

    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.toutiao_uploader.main import ToutiaoUploader, _DIALOG_SELECTOR

    cover = tmp_path / "cover.png"
    cover.write_bytes(b"png")
    events: list[str] = []
    state = {"dialogs": 0, "tab_local": False, "uploaded": False, "confirm_step": 0}

    def _open_modal() -> None:
        events.append("open")
        state["dialogs"] = 1

    def _switch_local() -> None:
        events.append("local_tab")
        state["tab_local"] = True

    def _set_file(path: str) -> None:
        events.append(f"upload:{Path(path).name}")
        state["uploaded"] = True
        state["confirm_step"] = 1

    def _confirm_click() -> None:
        events.append(f"confirm:{state['confirm_step']}")
        if state["confirm_step"] == 1:
            state["confirm_step"] = 2
            state["dialogs"] = 2
        else:
            state["dialogs"] = 0

    class _DynamicDialog:
        def __init__(self, idx: int) -> None:
            self._idx = idx

        async def is_visible(self) -> bool:
            return self._idx < state["dialogs"]

        def get_by_text(self, text: str, exact: bool = False) -> _FakeLocator:
            if text == "本地上传":
                return _FakeLocator(
                    visible=state["confirm_step"] == 0,
                    exists=state["confirm_step"] == 0,
                    on_click=_switch_local,
                )
            return _FakeLocator(visible=False, exists=False)

        def locator(self, selector: str) -> _FakeLocator:
            if "input[type='file']" in selector:
                return _FakeLocator(
                    visible=state["tab_local"],
                    exists=state["tab_local"],
                    on_set_input_files=_set_file,
                )
            return _FakeLocator(visible=False, exists=False)

        def get_by_role(self, role: str, name: str = "") -> _FakeLocator:
            if role == "button" and name == "确定":
                ready = state["uploaded"] and self._idx == state["dialogs"] - 1
                return _FakeLocator(visible=ready, exists=ready, on_click=_confirm_click)
            return _FakeLocator(visible=False, exists=False)

    class _FakePage:
        async def wait_for_timeout(self, ms: int) -> None:
            return None

        def get_by_text(self, text: str, exact: bool = False) -> _FakeLocator:
            if text == "上传封面":
                return _FakeLocator(on_click=_open_modal)
            return _FakeLocator(visible=False, exists=False)

        def locator(self, selector: str) -> _FakeLocator:
            if selector == _DIALOG_SELECTOR:
                if state["dialogs"] == 0:
                    return _FakeLocator(items=[])
                return _FakeLocator(items=[_DynamicDialog(idx) for idx in range(state["dialogs"])])
            return _FakeLocator(visible=False, exists=False)

    uploader = ToutiaoUploader(tmp_path / "state.json", title="t", thumbnail=cover)
    asyncio.run(uploader._upload_cover(_FakePage()))
    assert events == ["open", "local_tab", "upload:cover.png", "confirm:1", "confirm:2"]
    assert state["dialogs"] == 0
    assert "[toutiao] cover uploaded" in capsys.readouterr().out


def test_toutiao_upload_cover_dismisses_modal_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import asyncio

    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.toutiao_uploader.main import (
        ToutiaoUploader,
        _DIALOG_CLOSE_SELECTOR,
        _DIALOG_SELECTOR,
    )

    cover = tmp_path / "cover.png"
    cover.write_bytes(b"png")
    state = {"open": False, "closed_clicked": False}

    def _close_modal() -> None:
        state["open"] = False
        state["closed_clicked"] = True

    class _FakePage:
        async def wait_for_timeout(self, ms: int) -> None:
            return None

        def get_by_text(self, text: str, exact: bool = False) -> _FakeLocator:
            if text == "上传封面":
                return _FakeLocator(on_click=lambda: state.__setitem__("open", True))
            return _FakeLocator(visible=False, exists=False)

        def locator(self, selector: str) -> _FakeLocator:
            if selector == _DIALOG_SELECTOR and state["open"]:
                dialog = _FakeLocator(
                    visible=True,
                    exists=True,
                    children={
                        "text:本地上传": _FakeLocator(visible=True, exists=True),
                        _DIALOG_CLOSE_SELECTOR: _FakeLocator(
                            visible=True, exists=True, on_click=_close_modal
                        ),
                    },
                )
                return _FakeLocator(items=[dialog])
            return _FakeLocator(items=[] if selector == _DIALOG_SELECTOR else None, visible=False, exists=False)

    uploader = ToutiaoUploader(tmp_path / "state.json", title="t", thumbnail=cover)
    asyncio.run(uploader._upload_cover(_FakePage()))
    assert state["closed_clicked"] is True
    assert state["open"] is False
    assert "cover upload skipped" in capsys.readouterr().out


def test_toutiao_fill_tags_clears_stale_text_and_waits_for_chips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    _ensure_vendor_path(monkeypatch, tmp_path)
    from uploader.toutiao_uploader.main import ToutiaoUploader

    ops: list[tuple[str, str]] = []
    state = {"chips": 0, "input_val": "stale"}

    class _FakeKeyboard:
        async def press(self, key: str) -> None:
            ops.append(("press", key))
            if key == "Backspace":
                state["input_val"] = ""
            elif key == "Enter" and state["input_val"]:
                state["chips"] += 1
                state["input_val"] = ""

        async def insert_text(self, text: str) -> None:
            ops.append(("insert", text))
            state["input_val"] += text

    class _FakeTagInput:
        async def count(self) -> int:
            return 1

        async def is_visible(self) -> bool:
            return True

        async def click(self) -> None:
            ops.append(("click", "tag_input"))

        async def input_value(self) -> str:
            return state["input_val"]

        @property
        def first(self):
            return self

    class _FakeChips:
        async def count(self) -> int:
            return state["chips"]

    class _FakePage:
        keyboard = _FakeKeyboard()

        async def wait_for_timeout(self, ms: int) -> None:
            return None

        def locator(self, selector: str):
            if selector == ".hash-tag-editor input":
                return _FakeTagInput()
            if "arco-tag" in selector:
                return _FakeChips()
            return _FakeLocator(visible=False, exists=False)

    uploader = ToutiaoUploader(tmp_path / "state.json", title="t", tags=["科技", "效率工具"])
    asyncio.run(uploader._fill_tags(_FakePage()))
    assert state["chips"] == 2
    assert ("press", "Backspace") in ops
    assert ("insert", "科技") in ops
    assert ("insert", "效率工具") in ops
