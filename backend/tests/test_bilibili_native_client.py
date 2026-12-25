"""Unit tests for pure-Python Bilibili native_client and NativeApiAdapter integration."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sadou.adapters.native_api import NativeApiAdapter
from sadou.protocol import RunnerEvent, RunnerRequest

VENDOR_ROOT = Path(__file__).resolve().parents[1] / "src" / "sadou" / "vendor" / "upstream_sau"


def _load_native_client():
    s = str(VENDOR_ROOT)
    if s not in sys.path:
        sys.path.insert(0, s)
    from uploader.bilibili_uploader import native_client

    return native_client


def _sample_creds(sess: str = "sess_old", csrf: str = "csrf_old") -> dict[str, Any]:
    return {
        "platform": "BiliTV",
        "token_info": {
            "mid": 1001,
            "access_token": "acc_old",
            "refresh_token": "ref_old",
            "expires_in": 15552000,
        },
        "cookie_info": {
            "cookies": [
                {"name": "DedeUserID", "value": "1001"},
                {"name": "SESSDATA", "value": sess},
                {"name": "bili_jct", "value": csrf},
            ]
        },
    }


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload or {}

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    def __init__(self, handlers: dict[str, Any]) -> None:
        self.handlers = handlers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.cookies: dict[str, str] = {}
        self.headers: dict[str, str] = {}
        self.proxies: dict[str, str] = {}
        self.trust_env = False

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def get(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append(("GET", url, kwargs))
        return self.handlers["GET"](url, **kwargs)

    def post(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append(("POST", url, kwargs))
        return self.handlers["POST"](url, **kwargs)

    def put(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append(("PUT", url, kwargs))
        return self.handlers["PUT"](url, **kwargs)


def test_bilibili_check_auth_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nc = _load_native_client()
    cred_file = tmp_path / "biliup_cookies.json"
    cred_file.write_text(json.dumps(_sample_creds()), encoding="utf-8")

    sess = _FakeSession(
        {
            "GET": lambda _u, **_kw: _FakeResponse(
                200,
                {"code": 0, "data": {"isLogin": True, "mid": 1001, "uname": "测试UP", "face": "https://img/face.jpg"}},
            )
        }
    )
    monkeypatch.setattr(nc, "_create_session", lambda cookies=None, proxy=None: sess)

    res = nc.bilibili_check_auth(cred_file)
    assert res["valid"] is True
    assert res["mid"] == 1001
    assert res["uname"] == "测试UP"
    assert res["refreshed"] is False


def test_bilibili_check_auth_refreshes_expired_cookie(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nc = _load_native_client()
    cred_file = tmp_path / "biliup_cookies.json"
    cred_file.write_text(json.dumps(_sample_creds("sess_exp", "csrf_exp")), encoding="utf-8")

    nav_calls = {"n": 0}

    def _fake_get(_u, **_kw):
        nav_calls["n"] += 1
        if nav_calls["n"] == 1:
            return _FakeResponse(200, {"code": -101, "message": "账号未登录", "data": {"isLogin": False}})
        return _FakeResponse(200, {"code": 0, "data": {"isLogin": True, "mid": 1001, "uname": "续期UP"}})

    def _fake_post(_u, **_kw):
        return _FakeResponse(
            200,
            {
                "code": 0,
                "data": {
                    "token_info": {"mid": 1001, "access_token": "acc_new", "refresh_token": "ref_new"},
                    "cookie_info": {
                        "cookies": [
                            {"name": "DedeUserID", "value": "1001"},
                            {"name": "SESSDATA", "value": "sess_new"},
                            {"name": "bili_jct", "value": "csrf_new"},
                        ]
                    },
                },
            },
        )

    monkeypatch.setattr(nc, "_create_session", lambda cookies=None, proxy=None: _FakeSession({"GET": _fake_get, "POST": _fake_post}))

    res = nc.bilibili_check_auth(cred_file, allow_refresh=True)
    assert res["valid"] is True
    assert res["refreshed"] is True
    assert res["uname"] == "续期UP"
    saved = json.loads(cred_file.read_text(encoding="utf-8"))
    assert saved["token_info"]["access_token"] == "acc_new"


def test_bilibili_upos_upload_multi_chunk_with_progress(tmp_path: Path) -> None:
    nc = _load_native_client()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"A" * 1024 + b"B" * 512)

    put_parts: list[tuple[str, int]] = []
    progress_events: list[tuple[int, str, str]] = []

    def _get(url: str, **kw):
        assert url == nc.BILIBILI_PREUPLOAD_URL
        return _FakeResponse(
            200,
            {
                "OK": 1,
                "upos_uri": "upos://ugcfxever/abc123.mp4",
                "endpoint": "//upos-cs-upcdntx.bilivideo.com",
                "auth": "upos_auth_tok",
                "chunk_size": 1024,
                "biz_id": 42,
            },
        )

    def _post(url: str, **kw):
        params = kw.get("params") or {}
        if "uploads" in params:
            return _FakeResponse(200, {"OK": 1, "upload_id": "uid_999"})
        assert kw["json"]["parts"] == [
            {"partNumber": 1, "eTag": "etag"},
            {"partNumber": 2, "eTag": "etag"},
        ]
        return _FakeResponse(200, {"OK": 1})

    def _put(url: str, **kw):
        put_parts.append((kw["params"]["partNumber"], len(kw["data"])))
        return _FakeResponse(200, {"OK": 1})

    sess = _FakeSession({"GET": _get, "POST": _post, "PUT": _put})
    res = nc.bilibili_upos_upload_video(
        sess,
        video,
        on_progress=lambda pct, phase, msg: progress_events.append((pct, phase, msg)),
    )
    assert res["filename"] == "abc123"
    assert res["chunks"] == 2
    assert put_parts == [("1", 1024), ("2", 512)]
    assert progress_events[-1][0] == 80


def test_bilibili_publish_video_stop_before_commit_never_submits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nc = _load_native_client()
    cred_file = tmp_path / "biliup_cookies.json"
    cred_file.write_text(json.dumps(_sample_creds()), encoding="utf-8")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-bytes")
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg-bytes")

    monkeypatch.setenv("SAU_STOP_BEFORE_COMMIT", "1")
    monkeypatch.setenv("SAU_PREFLIGHT_DIR", str(tmp_path / "preflight"))

    post_urls: list[str] = []
    commit_called = {"v": False}

    def _get(url: str, **kw):
        return _FakeResponse(
            200,
            {
                "OK": 1,
                "upos_uri": "upos://ugcfxever/pre123.mp4",
                "endpoint": "//upos-cs-upcdntx.bilivideo.com",
                "auth": "tok",
                "chunk_size": 1024 * 1024,
                "biz_id": 7,
            },
        )

    def _post(url: str, **kw):
        post_urls.append(url)
        if nc.BILIBILI_WEB_ADD_V3_URL in url:
            raise AssertionError("Must NEVER POST to /x/vu/web/add/v3 when SAU_STOP_BEFORE_COMMIT=1")
        if nc.BILIBILI_COVER_UP_URL in url:
            return _FakeResponse(200, {"code": 0, "data": {"url": "https://archive.biliimg.com/c.jpg"}})
        if "uploads" in (kw.get("params") or {}):
            return _FakeResponse(200, {"OK": 1, "upload_id": "uid_pre"})
        return _FakeResponse(200, {"OK": 1})

    def _put(url: str, **kw):
        return _FakeResponse(200, {"OK": 1})

    monkeypatch.setattr(nc, "_create_session", lambda cookies=None, proxy=None: _FakeSession({"GET": _get, "POST": _post, "PUT": _put}))

    res_path = tmp_path / "result.json"
    res = nc.bilibili_publish_video(
        cred_file,
        video_file=video,
        title="Preflight Title",
        description="desc",
        tid=207,
        tags=["AI"],
        thumbnail_file=cover,
        result_file=res_path,
        on_commit_point=lambda: commit_called.__setitem__("v", True),
    )
    assert res["status"] == "preflight_ready"
    assert res["clicked_publish"] is False
    assert res["upload_completed"] is True
    assert res["upos_filename"] == "pre123"
    assert res["cover_url"] == "https://archive.biliimg.com/c.jpg"
    assert commit_called["v"] is False
    assert not any(nc.BILIBILI_WEB_ADD_V3_URL in u for u in post_urls)
    assert Path(res["report_json"]).is_file()
    assert res_path.is_file()


def test_bilibili_publish_video_normal_submit_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nc = _load_native_client()
    cred_file = tmp_path / "biliup_cookies.json"
    cred_file.write_text(json.dumps(_sample_creds()), encoding="utf-8")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-bytes")

    monkeypatch.delenv("SAU_STOP_BEFORE_COMMIT", raising=False)
    order: list[str] = []

    def _get(url: str, **kw):
        return _FakeResponse(
            200,
            {
                "OK": 1,
                "upos_uri": "upos://ugcfxever/pub123.mp4",
                "endpoint": "//upos-cs-upcdntx.bilivideo.com",
                "auth": "tok",
                "chunk_size": 1024 * 1024,
                "biz_id": 7,
            },
        )

    def _post(url: str, **kw):
        if nc.BILIBILI_WEB_ADD_V3_URL in url:
            order.append("add_v3")
            return _FakeResponse(200, {"code": 0, "data": {"aid": 12345, "bvid": "BV1TestBili"}})
        if "uploads" in (kw.get("params") or {}):
            return _FakeResponse(200, {"OK": 1, "upload_id": "uid_pub"})
        return _FakeResponse(200, {"OK": 1})

    monkeypatch.setattr(nc, "_create_session", lambda cookies=None, proxy=None: _FakeSession({"GET": _get, "POST": _post, "PUT": lambda *_a, **_kw: _FakeResponse(200, {"OK": 1})}))

    res = nc.bilibili_publish_video(
        cred_file,
        video_file=video,
        title="Live Title",
        description="desc",
        tid=207,
        on_commit_point=lambda: order.append("commit_point"),
    )
    assert order == ["commit_point", "add_v3"]
    assert res["status"] == "submitted"
    assert res["work_id"] == "BV1TestBili"
    assert res["work_url"] == "https://www.bilibili.com/video/BV1TestBili"


def test_native_api_adapter_bilibili_check_and_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof = tmp_path / "biliprof"
    prof.mkdir()
    video = tmp_path / "v.mp4"
    video.write_bytes(b"mp4")
    (prof / "biliup_cookies.json").write_text(json.dumps(_sample_creds()), encoding="utf-8")

    fake_bili = SimpleNamespace(
        bilibili_check_auth=lambda *_a, **_kw: {"valid": True, "mid": 1001, "uname": "李逍遥说说"},
        bilibili_publish_video=lambda *_a, on_progress=None, on_commit_point=None, **_kw: (
            on_progress(50, "uploading", "已上传分片 1/2"),
            on_commit_point(),
            {"status": "submitted", "work_id": "BV1abc", "work_url": "https://www.bilibili.com/video/BV1abc"},
        )[-1],
    )
    fake_id = SimpleNamespace(fetch_and_write_bilibili_identity=lambda *_a, **_kw: True)
    monkeypatch.setattr(
        "sadou.adapters.native_api.load_engine_module",
        lambda name: fake_id if "account_identity" in name else fake_bili,
    )

    events: list[RunnerEvent] = []

    async def _collect(evt: RunnerEvent) -> None:
        events.append(evt)

    adapter = NativeApiAdapter()
    chk = asyncio.run(adapter.run(RunnerRequest(action="check_account", platform="bilibili", profile_dir=str(prof)), _collect))
    assert chk.exit_code == 0
    assert chk.saw_receipt is True
    assert "李逍遥说说" in ([e.message for e in events if e.event == "receipt"][-1] or "")

    events.clear()
    pub = asyncio.run(
        adapter.run(
            RunnerRequest(action="publish_video", platform="bilibili", profile_dir=str(prof), video_path=str(video), title="T"),
            _collect,
        )
    )
    assert pub.exit_code == 0
    assert pub.saw_commit_point is True
    assert pub.saw_receipt is True
    receipt = [e for e in events if e.event == "receipt"][-1]
    assert receipt.work_id == "BV1abc"
    assert receipt.work_url == "https://www.bilibili.com/video/BV1abc"
