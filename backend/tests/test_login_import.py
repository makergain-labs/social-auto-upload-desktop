"""导入登录和账号搬家：只用虚构的 Cookie，不访问任何平台。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from test_auth_auto_recovery import _make_app, _ScriptedAdapter

from sadou import login_import as li
from sadou.adapters.base import RunnerResult
from sadou.protocol import make_error_event, make_receipt_event
from sadou.upstream_bridge import VENDORED_SAU_DIR

ORIGIN = {"Origin": f"chrome-extension://{li.EXTENSION_ID}"}


def _ck(name: str, domain: str, value: str = "v") -> dict[str, Any]:
    return {
        "name": name, "value": value, "domain": domain, "path": "/", "secure": True,
        "httpOnly": True, "hostOnly": not domain.startswith("."), "sameSite": "no_restriction",
        "expirationDate": time.time() + 86400,
    }


DOUYIN = [_ck("sessionid", ".douyin.com", "dy"), _ck("other", ".example.com")]


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(li.LoginImportManager.__init__, "__kwdefaults__", {"on_received": None, "ports": (0,)})
    replies: dict[str, Any] = {"message": None, "uids": {}}

    async def handler(req: Any, on_event: Any, _idx: int) -> RunnerResult:
        if req.action == "seed_browser_profile":
            await on_event(make_receipt_event("success", message="ok"))
            return RunnerResult(exit_code=0, saw_receipt=True)
        state = json.loads((Path(req.profile_dir) / "storage_state.json").read_text("utf-8"))
        value = state["cookies"][0]["value"]
        if value in replies["uids"]:
            import hashlib

            sha = hashlib.sha256((Path(req.profile_dir) / "storage_state.json").read_bytes()).hexdigest()
            (Path(req.profile_dir) / ".sau_verified_identity.json").write_text(
                json.dumps({"platform": req.platform, "platform_uid": replies["uids"][value],
                            "platform_nickname": f"昵称{replies['uids'][value]}", "storage_state_sha256": sha}), "utf-8")
        if replies["message"]:
            await on_event(make_error_event("auth_required", replies["message"]))
            return RunnerResult(exit_code=1, saw_error=True)
        await on_event(make_receipt_event("success", message="在线登录态校验通过"))
        return RunnerResult(exit_code=0, saw_receipt=True)

    client, headers = _make_app(tmp_path, _ScriptedAdapter(handler))
    with client:
        client.app.state.adapter = _ScriptedAdapter(handler)
        client.headers.update(headers)
        yield client, replies


def _send(client: Any, cookies: list[dict[str, Any]], headers: dict[str, str] = ORIGIN) -> httpx.Response:
    port = client.app.state.login_import.port
    return httpx.post(
        f"http://127.0.0.1:{port}/sadou/login", json={"browser": "Chrome", "cookies": cookies}, headers=headers,
        trust_env=False,
    )


def _items(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {it["platform"]: it for it in state["items"]}


def test_receiver_only_trusts_the_extension_and_closes_after_one_delivery(app: Any) -> None:
    client, _ = app
    assert client.app.state.login_import.port is None
    assert client.post("/api/v1/login-import/start").json()["waiting"] is True
    port = client.app.state.login_import.port
    for headers in ({}, {"Origin": "https://evil.example"}, {"Origin": "chrome-extension://" + "a" * 32},
                    {**ORIGIN, "Host": "evil.example"}):
        assert _send(client, DOUYIN, headers).status_code == 403
    assert _send(client, [_ck("x", ".example.com")]).status_code == 400
    assert _send(client, DOUYIN).json()["count"] == 1
    state = client.get("/api/v1/login-import").json()
    assert state["waiting"] is False and list(_items(state)) == ["douyin"]
    time.sleep(0.6)
    with pytest.raises(httpx.HTTPError):
        httpx.post(f"http://127.0.0.1:{port}/sadou/ping", headers=ORIGIN, trust_env=False, timeout=2)
    client.delete("/api/v1/login-import")
    assert client.get("/api/v1/login-import").json()["items"] == []


def test_import_creates_account_with_only_that_platforms_cookies(app: Any) -> None:
    client, replies = app
    replies["uids"] = {"dy": "1001"}
    state = client.post("/api/v1/login-import/paste", json={"text": json.dumps(DOUYIN)}).json()
    res = client.post("/api/v1/login-import/apply", json={"inbox_id": state["inbox_id"], "platform": "douyin"})
    assert res.status_code == 200 and res.json()["ok"] is True
    account = client.app.state.service.get_account(res.json()["account_id"])
    assert account["health_status"] == "ok" and account["display_name"] == "昵称1001"
    saved = json.loads((Path(account["profile_dir"]) / "storage_state.json").read_text("utf-8"))
    assert [c["name"] for c in saved["cookies"]] == ["sessionid"]


def test_same_login_is_not_added_twice(app: Any) -> None:
    client, replies = app
    replies["uids"] = {"dy": "1001"}
    state = client.post("/api/v1/login-import/paste", json={"text": json.dumps(DOUYIN)}).json()
    body = {"inbox_id": state["inbox_id"], "platform": "douyin"}
    assert client.post("/api/v1/login-import/apply", json=body).status_code == 200
    again = client.get("/api/v1/login-import").json()
    assert _items(again)["douyin"]["needs_choice"] is True
    res = client.post("/api/v1/login-import/apply", json=body)
    assert res.status_code == 409 and "已有的「昵称1001」" in res.json()["detail"]
    assert len(client.app.state.service.list_accounts()) == 1


def test_wrong_account_in_browser_puts_the_old_login_back(app: Any) -> None:
    client, replies = app
    replies["uids"] = {"dy": "1001", "other": "2002"}
    state = client.post("/api/v1/login-import/paste", json={"text": json.dumps(DOUYIN)}).json()
    acc = client.post("/api/v1/login-import/apply", json={"inbox_id": state["inbox_id"], "platform": "douyin"}).json()
    state = client.post("/api/v1/login-import/paste", json={"text": json.dumps([_ck("sessionid", ".douyin.com", "other")])}).json()
    res = client.post("/api/v1/login-import/apply", json={
        "inbox_id": state["inbox_id"], "platform": "douyin", "account_id": acc["account_id"]}).json()
    assert res["ok"] is False and "已放回原来的登录" in res["message"]
    account = client.app.state.service.get_account(acc["account_id"])
    assert account["platform_uid"] == "1001" and account["health_status"] == "ok"
    assert json.loads((Path(account["profile_dir"]) / "storage_state.json").read_text("utf-8"))["cookies"][0]["value"] == "dy"


def test_login_detection_ignores_visitors_and_sibling_sites() -> None:
    def detect(platform: str, *cookies: dict[str, Any]) -> str:
        return li.detect_login(platform, li.normalize_cookies(list(cookies)))

    assert detect("weibo", _ck("SUB", ".weibo.com")) == "no"
    assert detect("weibo", _ck("SUB", ".weibo.com"), _ck("ALF", ".weibo.com")) == "yes"
    assert detect("tencent", _ck("sessionid", "docs.qq.com")) == "no"
    assert detect("tencent", _ck("sessionid", "channels.weixin.qq.com")) == "yes"
    assert detect("xiaoyuzhou", _ck("anything", ".xiaoyuzhoufm.com")) == "maybe"
    expired = {**_ck("sessionid", ".douyin.com"), "expirationDate": 1000}
    assert detect("douyin", expired) == "no"
    assert not {"youtube", "bilibili", "x", "xiaohongshu"} & set(li.importable_platforms())


def test_pasted_formats() -> None:
    netscape = "# Netscape HTTP Cookie File\n#HttpOnly_.zhihu.com\tTRUE\t/\tTRUE\t4102444800\tz_c0\tabc\n"
    cookies, _ = li.parse_cookie_text(netscape)
    norm = li.normalize_cookies(cookies)
    assert norm[0]["httpOnly"] is True and norm[0]["domain"] == ".zhihu.com" and li.detect_login("zhihu", norm) == "yes"
    cookies, _ = li.parse_cookie_text("Cookie: z_c0=abc==; d_c0=1", "zhihu")
    assert {c["name"]: c["value"] for c in cookies} == {"z_c0": "abc==", "d_c0": "1"}
    _, origins = li.parse_cookie_text(json.dumps({
        "cookies": [_ck("a", ".zhihu.com")],
        "origins": [{"origin": "https://www.zhihu.com", "localStorage": [{"name": "k", "value": "v"}]}]}))
    assert origins == {"https://www.zhihu.com": [["k", "v"]]}
    for bad in ("", "[", "你好", "z_c0=abc"):
        with pytest.raises(ValueError):
            li.parse_cookie_text(bad)


def test_write_login_clears_the_old_browser_login(tmp_path: Path) -> None:
    cookies_db = tmp_path / "browser_profile" / "Default" / "Network" / "Cookies"
    cookies_db.parent.mkdir(parents=True)
    cookies_db.write_bytes(b"old")
    (tmp_path / "storage_state.json").write_text('{"cookies": [1]}', "utf-8")
    previous = li.write_login("zhihu", tmp_path, li.normalize_cookies([_ck("z_c0", ".zhihu.com")]), {})
    assert previous == b'{"cookies": [1]}' and not cookies_db.exists()
    assert (tmp_path / li.BIND_MARKER).is_file()


def test_imported_login_is_bound_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    from uploader.zhihu_uploader.session import load_zhihu_identity
    from utils.import_binding import MARKER, load_binding, save_binding

    assert MARKER == li.BIND_MARKER
    state = tmp_path / "storage_state.json"
    with pytest.raises(FileNotFoundError):
        load_binding(state, load_zhihu_identity)
    (tmp_path / MARKER).write_text("1", "utf-8")
    assert load_binding(state, load_zhihu_identity) is None
    save_binding(state, {"name": "a", "avatar_path": "/a"})
    assert not (tmp_path / MARKER).exists()
    assert load_binding(state, load_zhihu_identity) == {"name": "a", "avatar_path": "/a"}


def test_extension_matches_the_app(tmp_path: Path) -> None:
    import base64
    import hashlib
    import re

    manifest = json.loads((li.EXTENSION_DIR / "manifest.json").read_text("utf-8"))
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    assert "".join(chr(97 + int(c, 16)) for c in digest) == li.EXTENSION_ID
    popup = (li.EXTENSION_DIR / "popup.js").read_text("utf-8")
    assert tuple(map(int, re.search(r"PORTS = \[([^\]]+)\]", popup)[1].split(","))) == li.RECEIVER_PORTS
    script = (li.EXTENSION_DIR / "platforms.js").read_text("utf-8")
    for platform in li.importable_platforms():
        hosts = li._LOGIN_HOSTS.get(platform) or li.allowed_domains_for_platform(platform)
        assert all(h in script for h in hosts), platform
    folder = li.install_extension_files(tmp_path)
    assert (folder / "manifest.json").is_file() and li.install_extension_files(tmp_path) == folder


def test_move_accounts_to_another_computer(tmp_path: Path) -> None:
    def computer(name: str) -> Any:
        async def unused(*_a: Any) -> RunnerResult:
            raise AssertionError

        client, headers = _make_app(tmp_path / name, _ScriptedAdapter(unused))
        client.headers.update(headers)
        return client

    password = "correct horse"
    with computer("old") as old:
        svc = old.app.state.service
        dy = svc.create_account("douyin", "旅行", proxy_url="http://u:p@127.0.0.1:8080", notes="主号")
        yt = svc.create_account("youtube", "频道")
        for acc in (dy, yt):
            (Path(acc["profile_dir"]) / "storage_state.json").write_text('{"cookies": ["secret-cookie"]}', "utf-8")
        svc.create_account_group("主号组", default_tags=["旅行"], account_ids=[dy["id"], yt["id"]])
        assert old.post("/api/v1/account-move/export", json={"password": "short", "directory": str(tmp_path)}).status_code == 400
        out = old.post("/api/v1/account-move/export", json={"password": password, "directory": str(tmp_path)}).json()
        assert out["count"] == 2
        blob = Path(out["path"]).read_bytes()
        assert b"secret-cookie" not in blob and "旅行".encode() not in blob
        second = old.post("/api/v1/account-move/export", json={"password": password, "directory": str(tmp_path)}).json()
        assert second["path"] != out["path"]
    with computer("new") as new:
        bad = new.post("/api/v1/account-move/import", json={"password": "wrong password", "path": out["path"]})
        assert bad.status_code == 400 and "密码不对" in bad.json()["detail"]
        svc = new.app.state.service
        assert svc.list_accounts() == []
        res = new.post("/api/v1/account-move/import", json={"password": password, "path": out["path"]}).json()
        assert {a["platform"]: a["state"] for a in res["accounts"]} == {"douyin": "check", "youtube": "login"}
        moved = svc.get_account(dy["id"])
        assert (Path(moved["profile_dir"]) / "storage_state.json").read_text("utf-8") == '{"cookies": ["secret-cookie"]}'
        assert svc.get_account_proxy_raw(dy["id"]) == "http://u:p@127.0.0.1:8080" and moved["notes"] == "主号"
        assert not (Path(svc.get_account(yt["id"])["profile_dir"]) / "storage_state.json").exists()
        group = svc.list_account_groups()[0]
        assert group["name"] == "主号组" and len(group["accounts"]) == 2
        svc.update_account_health(dy["id"], "ok", mark_ok=True)
        (Path(moved["profile_dir"]) / "storage_state.json").write_text("newer", "utf-8")
        again = new.post("/api/v1/account-move/import", json={"password": password, "path": out["path"]}).json()
        assert {a["platform"]: a["state"] for a in again["accounts"]} == {"douyin": "kept", "youtube": "login"}
        assert (Path(moved["profile_dir"]) / "storage_state.json").read_text("utf-8") == "newer"
        assert len(svc.list_accounts()) == 2 and len(svc.list_account_groups()) == 1
