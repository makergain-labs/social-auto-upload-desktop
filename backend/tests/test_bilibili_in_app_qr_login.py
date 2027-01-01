from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from sadou import bilibili_qr_login as bql
from sadou import sau_runner
from sadou.app import create_app
from sadou.config import Settings
from sadou.protocol import RunnerEvent, RunnerRequest, parse_runner_event


def _sample_poll_data() -> dict:
    return {
        "token_info": {
            "mid": 998877,
            "access_token": "acc_tok_123",
            "refresh_token": "ref_tok_456",
            "expires_in": 15552000,
        },
        "cookie_info": {
            "cookies": [
                {"name": "DedeUserID", "value": "998877", "domain": ".bilibili.com"},
                {"name": "SESSDATA", "value": "sess_val", "domain": ".bilibili.com"},
                {"name": "bili_jct", "value": "jct_val", "domain": ".bilibili.com"},
            ]
        },
        "sso": ["https://passport.bilibili.com/api/v2/sso"],
    }


def test_sign_tv_params_sorted_md5() -> None:
    signed = bql.sign_tv_params({"auth_code": "abc_code"}, ts=1700000000)
    assert list(signed.keys()) == ["appkey", "auth_code", "local_id", "ts", "sign"]
    expected_base = urlencode(
        [
            ("appkey", bql.TV_APPKEY),
            ("auth_code", "abc_code"),
            ("local_id", "0"),
            ("ts", "1700000000"),
        ]
    )
    expected_sign = hashlib.md5(f"{expected_base}{bql.TV_APPSEC}".encode("utf-8")).hexdigest()
    assert signed["sign"] == expected_sign


def test_render_qr_png_data_url_and_protocol_accepts() -> None:
    data_url = bql.render_qr_png_data_url("https://passport.bilibili.com/h5-app/passport/login/scan?navhide=1")
    assert data_url.startswith("data:image/png;base64,")
    line = json.dumps(
        {
            "event": "waiting_human",
            "reason": "qr_login",
            "message": "ready",
            "qr_data_url": data_url,
        }
    )
    evt = parse_runner_event(line)
    assert evt is not None
    assert evt.qr_data_url == data_url


def test_build_biliup_cookie_payload_variants() -> None:
    full = bql.build_biliup_cookie_payload(_sample_poll_data())
    assert full["platform"] == "BiliTV"
    assert full["token_info"]["access_token"] == "acc_tok_123"
    assert full["cookie_info"]["cookies"][0]["name"] == "DedeUserID"

    # Synthesize token_info from top-level fields.
    top_level = {
        "mid": 123,
        "access_token": "a1",
        "refresh_token": "r1",
        "expires_in": 3600,
        "cookie_info": {"cookies": [{"name": "SESSDATA", "value": "s1"}]},
    }
    synthesized = bql.build_biliup_cookie_payload(top_level)
    assert synthesized["platform"] == "BiliTV"
    assert synthesized["token_info"] == {
        "mid": 123,
        "access_token": "a1",
        "refresh_token": "r1",
        "expires_in": 3600,
    }

    with pytest.raises(ValueError):
        bql.build_biliup_cookie_payload({"cookie_info": {"cookies": [{"name": "SESSDATA", "value": "s1"}]}})
    with pytest.raises(ValueError):
        bql.build_biliup_cookie_payload(
            {"token_info": {"access_token": "a1", "refresh_token": "r1"}, "cookie_info": {"cookies": []}}
        )


def test_create_http_session_disables_trust_env_and_sets_proxy() -> None:
    plain = bql.create_http_session(None)
    assert plain.trust_env is False
    assert plain.proxies == {}
    plain.close()

    proxied = bql.create_http_session("http://127.0.0.1:7890")
    assert proxied.trust_env is False
    assert proxied.proxies == {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    proxied.close()


def _install_fake_native_check(monkeypatch: pytest.MonkeyPatch, check_fn) -> None:
    vendored = str(sau_runner.VENDORED_SAU_DIR)
    if vendored not in sys.path:
        sys.path.insert(0, vendored)
    from uploader.bilibili_uploader import native_client, runtime as bili_runtime

    # Ensure normal in-app QR login NEVER attempts to prepare or download biliup.
    def _forbid_biliup(*_a, **_kw):
        raise AssertionError("ensure_biliup_binary must not be called for in_app_qr")

    monkeypatch.setattr(bili_runtime, "ensure_biliup_binary", _forbid_biliup)
    monkeypatch.setattr(native_client, "bilibili_check_auth", check_fn)


def test_in_app_qr_login_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = tmp_path / "profiles" / "acc_bili"
    emitted: list[RunnerEvent] = []
    from sadou.runner import bilibili_login

    monkeypatch.setattr(bilibili_login, "_emit", lambda evt, stream=None: emitted.append(evt))
    monkeypatch.setattr(bilibili_login.time, "sleep", lambda _s: None)

    popen_mock = MagicMock(side_effect=AssertionError("subprocess.Popen must not be called for in_app_qr"))
    monkeypatch.setattr(bilibili_login.subprocess, "Popen", popen_mock)

    identity_calls: list[tuple[Path, str | None]] = []
    import sadou.vendor.upstream_sau.utils.account_identity as ai_mod

    monkeypatch.setattr(
        ai_mod,
        "fetch_and_write_bilibili_identity",
        lambda path, proxy_url=None: (identity_calls.append((Path(path), proxy_url)) or True),
    )

    check_calls: list[Path] = []

    def fake_check(cred_path, **_kwargs):
        check_calls.append(Path(cred_path))
        return {"valid": True, "mid": 998877, "uname": "测试UP"}

    _install_fake_native_check(monkeypatch, fake_check)

    monkeypatch.setattr(
        bql,
        "request_tv_qrcode",
        lambda _s, timeout=15.0: bql.BilibiliQrSession(
            url="https://example.com/qr1",
            auth_code="auth_1",
            qr_data_url="data:image/png;base64,AAAA",
        ),
    )
    poll_seq = iter(
        [
            bql.BilibiliPollResult(status="waiting", code=86039),
            bql.BilibiliPollResult(status="scanned", code=86090),
            bql.BilibiliPollResult(status="success", code=0, data=_sample_poll_data()),
        ]
    )
    monkeypatch.setattr(bql, "poll_tv_qrcode", lambda _s, _code, timeout=15.0: next(poll_seq))

    req = RunnerRequest(
        action="login_account",
        platform="bilibili",
        profile_dir=str(profile),
        login_mode="in_app_qr",
        timeout_seconds=60,
    )
    rc = sau_runner._run_bilibili_in_app_qr_login(req)
    assert rc == 0
    assert popen_mock.call_count == 0
    assert len(check_calls) == 1

    cred_file = profile / "biliup_cookies.json"
    assert cred_file.is_file()
    saved = json.loads(cred_file.read_text(encoding="utf-8"))
    assert saved["platform"] == "BiliTV"
    assert saved["token_info"]["access_token"] == "acc_tok_123"
    assert len(identity_calls) == 1
    assert identity_calls[0][0] == cred_file

    waiting_msgs = [e.message for e in emitted if e.event == "waiting_human"]
    assert any("二维码已就绪" in (m or "") for m in waiting_msgs)
    assert any("已扫码" in (m or "") for m in waiting_msgs)
    assert any(e.event == "receipt" and e.status == "success" for e in emitted)


def test_in_app_qr_login_refreshes_expired_qr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = tmp_path / "profiles" / "acc_bili_exp"
    emitted: list[RunnerEvent] = []
    from sadou.runner import bilibili_login

    monkeypatch.setattr(bilibili_login, "_emit", lambda evt, stream=None: emitted.append(evt))
    monkeypatch.setattr(bilibili_login.time, "sleep", lambda _s: None)
    _install_fake_native_check(
        monkeypatch,
        lambda _p, **_kw: {"valid": True, "mid": 998877, "uname": "测试UP"},
    )
    # A successful login also looks up the nickname; without this the test asks the real Bilibili.
    import sadou.vendor.upstream_sau.utils.account_identity as ai_mod

    monkeypatch.setattr(ai_mod, "fetch_and_write_bilibili_identity", lambda _path, proxy_url=None: True)

    qr_seq = iter(
        [
            bql.BilibiliQrSession("https://example.com/qr1", "auth_1", "data:image/png;base64,AAAA"),
            bql.BilibiliQrSession("https://example.com/qr2", "auth_2", "data:image/png;base64,BBBB"),
        ]
    )
    monkeypatch.setattr(bql, "request_tv_qrcode", lambda _s, timeout=15.0: next(qr_seq))

    seen_auth_codes: list[str] = []
    poll_seq = iter(
        [
            bql.BilibiliPollResult(status="expired", code=86038),
            bql.BilibiliPollResult(status="success", code=0, data=_sample_poll_data()),
        ]
    )

    def fake_poll(_s, auth_code: str, timeout: float = 15.0):
        seen_auth_codes.append(auth_code)
        return next(poll_seq)

    monkeypatch.setattr(bql, "poll_tv_qrcode", fake_poll)

    req = RunnerRequest(
        action="login_account",
        platform="bilibili",
        profile_dir=str(profile),
        login_mode="in_app_qr",
        timeout_seconds=60,
    )
    rc = sau_runner._run_bilibili_in_app_qr_login(req)
    assert rc == 0
    assert seen_auth_codes == ["auth_1", "auth_2"]
    qr_urls = [e.qr_data_url for e in emitted if e.event == "waiting_human"]
    assert "data:image/png;base64,AAAA" in qr_urls
    assert "data:image/png;base64,BBBB" in qr_urls


def test_in_app_qr_login_renew_failure_leaves_cred_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "profiles" / "acc_bili_fail"
    emitted: list[RunnerEvent] = []
    from sadou.runner import bilibili_login

    monkeypatch.setattr(bilibili_login, "_emit", lambda evt, stream=None: emitted.append(evt))
    monkeypatch.setattr(bilibili_login.time, "sleep", lambda _s: None)
    _install_fake_native_check(
        monkeypatch,
        lambda _p, **_kw: {"valid": False, "reason": "invalid cookie", "network_error": False},
    )

    monkeypatch.setattr(
        bql,
        "request_tv_qrcode",
        lambda _s, timeout=15.0: bql.BilibiliQrSession("https://example.com/qr", "auth_x", "data:image/png;base64,AAAA"),
    )
    monkeypatch.setattr(
        bql,
        "poll_tv_qrcode",
        lambda _s, _c, timeout=15.0: bql.BilibiliPollResult(status="success", code=0, data=_sample_poll_data()),
    )

    req = RunnerRequest(
        action="login_account",
        platform="bilibili",
        profile_dir=str(profile),
        login_mode="in_app_qr",
        timeout_seconds=60,
    )
    rc = sau_runner._run_bilibili_in_app_qr_login(req)
    assert rc == 1
    assert not (profile / "biliup_cookies.json").exists()
    errors = [e for e in emitted if e.event == "error"]
    assert errors
    assert "备用终端登录" in (errors[-1].message or "")


def test_bilibili_gui_login_dispatches_by_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sadou.runner import bilibili_login

    called: list[str] = []
    monkeypatch.setattr(bilibili_login, "_run_bilibili_in_app_qr_login", lambda _r: (called.append("in_app") or 0))
    monkeypatch.setattr(bilibili_login, "_run_bilibili_terminal_login", lambda _r: (called.append("terminal") or 0))
    monkeypatch.setattr(bilibili_login.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(bilibili_login.sys.stdout, "isatty", lambda: False)

    base = dict(action="login_account", platform="bilibili", profile_dir=str(tmp_path))
    assert sau_runner._run_bilibili_gui_login(RunnerRequest(**base)) == 0
    assert sau_runner._run_bilibili_gui_login(RunnerRequest(**base, login_mode="in_app_qr")) == 0
    assert sau_runner._run_bilibili_gui_login(RunnerRequest(**base, login_mode="terminal_fallback")) == 0
    assert called == ["in_app", "in_app", "terminal"]


def test_api_bilibili_login_start_and_focus_modes(tmp_path: Path) -> None:
    class _HoldingAdapter:
        def __init__(self) -> None:
            self.requests: list[RunnerRequest] = []

        async def run(self, req: RunnerRequest, on_event, cancel_event=None):
            self.requests.append(req)
            await on_event(
                RunnerEvent(
                    event="waiting_human",
                    reason="qr_login",
                    message="B 站二维码已就绪，请使用 B 站 App 扫码确认",
                    qr_data_url="data:image/png;base64,AAAA",
                )
            )
            while cancel_event is not None and not cancel_event.is_set():
                await asyncio.sleep(0.02)
            return SimpleNamespace(exit_code=1, cancelled=True, stderr_tail="")

    settings = Settings(home_dir=tmp_path / "sau", port=17990)
    token = "test_token_bili_qr"
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(settings, token=token, bound_port=17990, enable_scheduler=False)
    adapter = _HoldingAdapter()

    with TestClient(app, base_url="http://127.0.0.1:17990") as client:
        app.state.login_sessions._adapter_provider = lambda: adapter
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "bilibili", "display_name": "B站扫码测试号"},
        ).json()

        # Default start uses in_app_qr with can_focus=False.
        started = client.post(f"/api/v1/accounts/{acc['id']}/login/start", headers=headers)
        assert started.status_code == 200
        body = started.json()
        assert body["login_mode"] == "in_app_qr"
        assert body["can_focus"] is False

        focus = client.post(f"/api/v1/accounts/{acc['id']}/login/focus", headers=headers)
        assert focus.status_code == 200
        assert focus.json()["focused"] is False

        cancelled = client.post(
            f"/api/v1/accounts/{acc['id']}/login/cancel",
            headers=headers,
            json={"session_id": body["session_id"]},
        )
        assert cancelled.status_code == 200

        # Explicit terminal_fallback start uses can_focus=True and passes login_mode to runner.
        fb = client.post(
            f"/api/v1/accounts/{acc['id']}/login/start",
            headers=headers,
            json={"login_mode": "terminal_fallback"},
        )
        assert fb.status_code == 200
        fb_body = fb.json()
        assert fb_body["login_mode"] == "terminal_fallback"
        assert fb_body["can_focus"] is True

        client.post(
            f"/api/v1/accounts/{acc['id']}/login/cancel",
            headers=headers,
            json={"session_id": fb_body["session_id"]},
        )

    assert [r.login_mode for r in adapter.requests] == ["in_app_qr", "terminal_fallback"]


def test_bilibili_category_map_and_aliases_resolve_to_leaf_tids() -> None:
    from sadou.policies import PLATFORM_POLICIES
    from sadou.upstream_bridge import (
        BILIBILI_CATEGORY_TID_MAP,
        BILIBILI_DEFAULT_TID,
        BILIBILI_LEAF_TIDS,
        build_upstream_command,
        resolve_bilibili_tid,
    )

    assert len(BILIBILI_LEAF_TIDS) == 120
    for name, tid in BILIBILI_CATEGORY_TID_MAP.items():
        assert tid in BILIBILI_LEAF_TIDS, f"{name} -> {tid} is not a leaf tid"

    for cat in PLATFORM_POLICIES["bilibili"].categories:
        resolved = resolve_bilibili_tid(cat)
        assert resolved in BILIBILI_LEAF_TIDS, f"policy category {cat} -> {resolved} is not a leaf tid"

    # Broad aliases and legacy parent IDs normalize to valid leaf tids.
    assert resolve_bilibili_tid("科技") == 95
    assert resolve_bilibili_tid("知识") == 201
    assert resolve_bilibili_tid("生活") == 21
    assert resolve_bilibili_tid("财经") == 207
    assert resolve_bilibili_tid("188") == 95
    assert resolve_bilibili_tid("36") == 201
    assert resolve_bilibili_tid("160") == 21
    assert resolve_bilibili_tid("5") == 241
    assert resolve_bilibili_tid("181") == 261
    assert resolve_bilibili_tid("4") == 17

    # Empty, slash-separated, and parenthesized formats.
    assert resolve_bilibili_tid(None) == BILIBILI_DEFAULT_TID
    assert resolve_bilibili_tid("") == BILIBILI_DEFAULT_TID
    assert resolve_bilibili_tid("知识 / 财经商业") == 207
    assert resolve_bilibili_tid("财经商业 (207)") == 207

    # Multi-platform template compatibility across Bilibili and Zhihu.
    work_dir = Path("/tmp/sau_multi_plat_tpl_test")
    for cat, expected_tid in (("财经商业", 207), ("软件应用", 230)):
        bili_cmd, _ = build_upstream_command(
            RunnerRequest(
                action="publish_video",
                platform="bilibili",
                profile_dir="/tmp/p_bili",
                video_path="/tmp/v.mp4",
                title="测试标题",
                description="测试简介",
                category=cat,
            ),
            work_dir=work_dir,
            sau_bin=["sau"],
        )
        tid_idx = bili_cmd.index("--tid") + 1
        assert bili_cmd[tid_idx] == str(expected_tid)

        zhihu_cmd, _ = build_upstream_command(
            RunnerRequest(
                action="publish_video",
                platform="zhihu",
                profile_dir="/tmp/p_zhihu",
                video_path="/tmp/v.mp4",
                title="测试标题",
                description="测试简介",
                category=cat,
            ),
            work_dir=work_dir,
            sau_bin=["sau"],
        )
        assert "--category" in zhihu_cmd
