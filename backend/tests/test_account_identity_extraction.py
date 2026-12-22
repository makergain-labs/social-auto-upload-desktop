"""Unit tests for cross-platform nickname & avatar extraction and snapshot binding."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sadou.config import Settings
from sadou.db import Database
from sadou.sau_runner import _extract_verified_identity_payload
from sadou.service import ControlPlaneService, _extract_identity_from_profile
from sadou.vendor.upstream_sau.utils import account_identity as ai


class _FakeResp:
    def __init__(self, payload: dict, ok: bool = True, status_code: int = 200) -> None:
        self._payload = payload
        self.ok = ok
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    async def json(self) -> dict:
        return self._payload


class _FakeRequestCtx:
    def __init__(self, responses: dict[str, _FakeResp]) -> None:
        self._responses = responses

    async def get(self, url: str, **_kwargs) -> _FakeResp:
        for key, resp in self._responses.items():
            if key in url:
                return resp
        return _FakeResp({}, ok=False, status_code=404)

    async def post(self, url: str, **_kwargs) -> _FakeResp:
        return await self.get(url)


class _FakeContext:
    def __init__(self, responses: dict[str, _FakeResp]) -> None:
        self.request = _FakeRequestCtx(responses)


def test_normalize_avatar_and_clean_nickname() -> None:
    assert ai.normalize_avatar_url("//i0.hdslb.com/bfs/face/abc.jpg") == "https://i0.hdslb.com/bfs/face/abc.jpg"
    assert ai.normalize_avatar_url("https://example.com/a.png") == "https://example.com/a.png"
    assert ai.normalize_avatar_url("data:image/png;base64,AAAA") is None
    assert ai.normalize_avatar_url("not-a-url") is None

    assert ai.clean_nickname("  志玲姐姐  聊财经  ") == "志玲姐姐 聊财经"
    assert ai.clean_nickname("创作者中心") is None
    assert ai.clean_nickname("https://example.com") is None
    assert ai.clean_nickname("   ") is None


def test_bilibili_identity_fetch_and_service_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bili_file = tmp_path / "biliup_cookies.json"
    bili_file.write_text(
        json.dumps(
            {
                "cookie_info": {
                    "cookies": [
                        {"name": "DedeUserID", "value": "998877", "domain": ".bilibili.com"},
                        {"name": "SESSDATA", "value": "secret", "domain": ".bilibili.com"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    fake_resp = MagicMock()
    fake_resp.ok = True
    fake_resp.json.return_value = {
        "code": 0,
        "data": {
            "isLogin": True,
            "mid": 998877,
            "uname": "测试UP主",
            "face": "//i0.hdslb.com/bfs/face/test.jpg",
        },
    }
    # Reproduce macOS system SOCKS proxy env vars without crashing requests.
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1080")
    captured: list[tuple[bool, dict[str, str]]] = []

    def fake_session_get(self, *_args, **_kwargs):
        captured.append((self.trust_env, dict(self.proxies)))
        return fake_resp

    monkeypatch.setattr(ai.requests.Session, "get", fake_session_get)

    assert ai.fetch_and_write_bilibili_identity(bili_file) is True
    assert captured == [(False, {})]
    extracted = _extract_identity_from_profile("bilibili", tmp_path)
    assert extracted["platform_uid"] == "998877"
    assert extracted["platform_nickname"] == "测试UP主"
    assert extracted["platform_avatar_url"] == "https://i0.hdslb.com/bfs/face/test.jpg"

    # Mutating biliup_cookies.json invalidates the stale snapshot.
    bili_file.write_text(
        json.dumps({"cookie_info": {"cookies": [{"name": "DedeUserID", "value": "112233"}]}}),
        encoding="utf-8",
    )
    stale_extracted = _extract_identity_from_profile("bilibili", tmp_path)
    assert stale_extracted["platform_uid"] == "112233"
    assert stale_extracted["platform_nickname"] is None
    assert stale_extracted["platform_avatar_url"] is None


def test_x_check_auth_persists_avatar_and_save_resets_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    vendored = str(Path(__file__).resolve().parents[1] / "src" / "sadou" / "vendor" / "upstream_sau")
    if vendored not in sys.path:
        sys.path.insert(0, vendored)
    from uploader.x_uploader import main as x_mod

    x_resp = MagicMock()
    x_resp.ok = True
    x_resp.status_code = 200
    x_resp.text = "{}"
    x_resp.json.return_value = {
        "data": {
            "id": "42",
            "username": "maker_gain",
            "profile_image_url": "https://pbs.twimg.com/profile_images/1/abc_normal.jpg",
        }
    }
    monkeypatch.setattr(x_mod.requests, "request", lambda *_args, **_kwargs: x_resp)

    settings = Settings(home_dir=tmp_path / "data")
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        acc = svc.create_account(platform="x", display_name="X号")
        x_file = Path(acc["profile_dir"]) / "x_credentials.json"
        x_file.write_text(json.dumps({"oauth2_access_token": "tok_A"}), encoding="utf-8")

        me = x_mod.x_check_auth(x_file)
        assert me["avatar_url"] == "https://pbs.twimg.com/profile_images/1/abc_400x400.jpg"

        extracted = _extract_identity_from_profile("x", Path(acc["profile_dir"]))
        assert extracted["platform_uid"] == "42"
        assert extracted["platform_nickname"] == "@maker_gain"
        assert extracted["platform_avatar_url"] == "https://pbs.twimg.com/profile_images/1/abc_400x400.jpg"

        # Changing OAuth token clears stale avatar_url along with user_id/username.
        svc.save_x_credentials(acc["id"], {"oauth2_access_token": "tok_B"})
        saved = json.loads(x_file.read_text(encoding="utf-8"))
        assert "avatar_url" not in saved
        assert "user_id" not in saved
        assert "username" not in saved
    finally:
        db.close()


def test_snapshot_nickname_avatar_wins_over_localstorage_but_cookie_uid_wins(tmp_path: Path) -> None:
    state_file = tmp_path / "storage_state.json"
    state_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "uid_tt", "value": "LIVE_COOKIE_UID", "domain": ".douyin.com"},
                ],
                "origins": [
                    {
                        "origin": "https://creator.douyin.com",
                        "localStorage": [
                            {"name": "nickname", "value": "NOISY_LOCALSTORAGE_NAME"},
                            {"name": "avatar_url", "value": "https://noisy.example/old.png"},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert ai.write_verified_identity_snapshot(
        state_file,
        platform="douyin",
        uid="SNAPSHOT_UID",
        nickname="真实创作者",
        avatar_url="https://p3.douyinpic.com/real.jpg",
    )
    extracted = _extract_identity_from_profile("douyin", tmp_path)
    assert extracted["platform_uid"] == "LIVE_COOKIE_UID"
    assert extracted["platform_nickname"] == "真实创作者"
    assert extracted["platform_avatar_url"] == "https://p3.douyinpic.com/real.jpg"


def test_fetch_api_identity_for_domestic_platforms() -> None:
    async def _run() -> None:
        # Tencent 视频号
        ctx = _FakeContext(
            {
                "auth_data": _FakeResp(
                    {
                        "errCode": 0,
                        "data": {
                            "finderUser": {
                                "finderUsername": "v2_finder",
                                "nickname": "视频号大咖",
                                "headImgUrl": "//wx.qlogo.cn/head.jpg",
                            }
                        },
                    }
                )
            }
        )
        assert await ai.fetch_api_identity("tencent", ctx) == (
            "v2_finder",
            "视频号大咖",
            "https://wx.qlogo.cn/head.jpg",
        )

        # Toutiao 头条号
        ctx = _FakeContext(
            {
                "get_media_info": _FakeResp(
                    {
                        "data": {
                            "media": {
                                "display_name": "头条媒体",
                                "https_avatar_url": "https://p1.toutiaoimg.com/a.jpg",
                            }
                        }
                    }
                )
            }
        )
        assert await ai.fetch_api_identity("toutiao", ctx) == (
            None,
            "头条媒体",
            "https://p1.toutiaoimg.com/a.jpg",
        )

        # Baijiahao 百家号
        ctx = _FakeContext(
            {
                "appinfo": _FakeResp(
                    {
                        "data": {
                            "user": {
                                "name": "百家作者",
                                "avatar_unify": "https://pic.rmb.bdstatic.com/b.jpg",
                            }
                        }
                    }
                )
            }
        )
        assert await ai.fetch_api_identity("baijiahao", ctx) == (
            None,
            "百家作者",
            "https://pic.rmb.bdstatic.com/b.jpg",
        )

        # Xiaohongshu 小红书
        ctx = _FakeContext(
            {
                "galaxy/user/info": _FakeResp(
                    {
                        "data": {
                            "userName": "小红书博主",
                            "userAvatar": "https://sns-avatar-qc.xhscdn.com/c.jpg",
                        }
                    }
                )
            }
        )
        assert await ai.fetch_api_identity("xiaohongshu", ctx) == (
            None,
            "小红书博主",
            "https://sns-avatar-qc.xhscdn.com/c.jpg",
        )

        # Douyin 抖音
        ctx = _FakeContext(
            {
                "media/user/info": _FakeResp(
                    {
                        "user": {
                            "nickname": "MakerGain",
                            "avatar_larger": {"url_list": ["https://p11.douyinpic.com/d.jpg"]},
                        }
                    }
                )
            }
        )
        assert await ai.fetch_api_identity("douyin", ctx) == (
            None,
            "MakerGain",
            "https://p11.douyinpic.com/d.jpg",
        )

    asyncio.run(_run())


def test_clean_login_payload_includes_scraped_nickname_and_avatar() -> None:
    payload = _extract_verified_identity_payload(
        "youtube",
        "https://studio.youtube.com/channel/UC1234567890",
        [],
        {
            "channel_id": "UC1234567890",
            "scraped_nickname": "My YT Channel",
            "scraped_avatar_url": "//yt3.ggpht.com/avatar=s88",
        },
    )
    assert payload is not None
    assert payload["platform_uid"] == "yt_channel:UC1234567890"
    assert payload["platform_nickname"] == "My YT Channel"
    assert payload["platform_avatar_url"] == "https://yt3.ggpht.com/avatar=s88"


def test_snapshot_hash_binding_rejects_unbound_file(tmp_path: Path) -> None:
    state_file = tmp_path / "storage_state.json"
    state_file.write_text('{"cookies": []}', encoding="utf-8")
    assert ai.write_verified_identity_snapshot(
        state_file,
        platform="xiaohongshu",
        nickname="小红书账号",
        avatar_url="https://sns-avatar-qc.xhscdn.com/avatar.jpg",
    )
    snap = json.loads((tmp_path / ".sau_verified_identity.json").read_text(encoding="utf-8"))
    assert snap["storage_state_sha256"] == hashlib.sha256(state_file.read_bytes()).hexdigest()


def test_placeholder_display_name_syncs_from_platform_nickname(tmp_path: Path) -> None:
    db = Database(tmp_path / "sau.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")

    # 1. check_identity_change_and_apply replaces placeholder display_name with extracted nickname.
    ks_acc = svc.create_account(platform="kuaishou", display_name="快手账号")
    ks_state = Path(ks_acc["profile_dir"]) / "storage_state.json"
    ks_state.write_text('{"cookies": []}', encoding="utf-8")
    assert ai.write_verified_identity_snapshot(
        ks_state,
        platform="kuaishou",
        uid="19367432",
        nickname="志玲姐姐聊财经",
    )
    res_ks = svc.check_identity_change_and_apply(ks_acc["id"])
    assert res_ks["ok"] is True
    assert res_ks["account"]["display_name"] == "志玲姐姐聊财经"
    assert res_ks["account"]["platform_nickname"] == "志玲姐姐聊财经"

    # 2. verify_account_identity promotes placeholder ("B 站账号") and tracks nickname renames.
    bili_acc = svc.create_account(platform="bilibili", display_name="B 站账号")
    v1 = svc.verify_account_identity(
        bili_acc["id"],
        platform_nickname="初始昵称",
        platform_uid="10086",
    )
    assert v1["account"]["display_name"] == "初始昵称"
    v2 = svc.verify_account_identity(
        bili_acc["id"],
        platform_nickname="改名后昵称",
        platform_uid="10086",
    )
    assert v2["account"]["display_name"] == "改名后昵称"

    # 3. Custom user display_name is preserved and never overwritten by platform_nickname.
    custom_acc = svc.create_account(platform="douyin", display_name="我的财经主号")
    v_custom = svc.verify_account_identity(
        custom_acc["id"],
        platform_nickname="MakerGain",
        platform_uid="2bc4c0cb",
    )
    assert v_custom["account"]["display_name"] == "我的财经主号"
    assert v_custom["account"]["platform_nickname"] == "MakerGain"

    # 4. sync_placeholder_display_names backfills legacy rows while preserving custom names
    #    and refusing placeholder nicknames.
    legacy_dy = svc.create_account(platform="douyin", display_name="抖音账号")
    legacy_xhs = svc.create_account(platform="xiaohongshu", display_name="小红书账号")
    legacy_custom = svc.create_account(platform="douyin", display_name="抖音")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE accounts SET platform_nickname = 'MakerGain' WHERE id = ?",
            (legacy_dy["id"],),
        )
        conn.execute(
            "UPDATE accounts SET platform_nickname = '小红书账号' WHERE id = ?",
            (legacy_xhs["id"],),
        )
        conn.execute(
            "UPDATE accounts SET platform_nickname = '某个真实昵称' WHERE id = ?",
            (legacy_custom["id"],),
        )
    updated_count = svc.sync_placeholder_display_names()
    assert updated_count == 1
    assert svc.get_account(legacy_dy["id"])["display_name"] == "MakerGain"
    assert svc.get_account(legacy_xhs["id"])["display_name"] == "小红书账号"
    assert svc.get_account(legacy_custom["id"])["display_name"] == "抖音"

    # 5. list_account_groups returns resolved member display_name, nickname, and avatar URL.
    with db.transaction() as conn:
        conn.execute(
            "UPDATE accounts SET display_name = '快手账号', platform_avatar_url = 'https://example.com/ks.jpg' WHERE id = ?",
            (ks_acc["id"],),
        )
    grp = svc.create_account_group(name="测试分组", account_ids=[ks_acc["id"]])
    listed = svc.list_account_groups()
    matched_grp = next(g for g in listed if g["id"] == grp["id"])
    member = matched_grp["accounts"][0]
    assert member["display_name"] == "志玲姐姐聊财经"
    assert member["platform_nickname"] == "志玲姐姐聊财经"
    assert member["platform_avatar_url"] == "https://example.com/ks.jpg"
