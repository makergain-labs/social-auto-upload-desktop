"""真实投稿失败后的修复：定时没核对上不发布、弹窗不挡路、白屏不算登录失效、封面窗口会关掉。

用真实浏览器和模拟页面，不访问任何平台。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from test_auth_auto_recovery import _make_app, _ScriptedAdapter
from test_manual_publish_browser import _CHROME, _page

from sadou.adapters.base import RunnerResult
from sadou.runner.error_classifier import _classify_upstream_error
from sadou.protocol import make_error_event
from sadou.upstream_bridge import VENDORED_SAU_DIR

needs_chrome = pytest.mark.skipif(_CHROME is None, reason="没有可用的 Chrome")
TARGET = datetime(2027, 1, 5, 9, 0)


@pytest.fixture(autouse=True)
def _vendor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    for key in ("SAU_EXPECTED_PLATFORM_UID", "SAU_BROWSER_USER_DATA_DIR", "SAU_STOP_BEFORE_COMMIT"):
        monkeypatch.delenv(key, raising=False)


def _schedule_html(fields: str, script: str = "") -> str:
    return (
        "<!doctype html><meta charset=utf-8><button id=t>定时发布</button>"
        f"<div id=f hidden>{fields}</div>"
        "<script>t.onclick=()=>{f.hidden=false};" + script + "</script>"
    )


@needs_chrome
@pytest.mark.parametrize(
    "html",
    [
        _schedule_html("<input placeholder=选择日期时间>"),
        _schedule_html("<input placeholder=选择日期><input placeholder=选择时间>"),
    ],
)
def test_schedule_is_filled_and_read_back(html: str) -> None:
    async def run() -> None:
        from utils.web_schedule import ensure_web_schedule, set_web_schedule

        async with _page(html=html) as page:
            await set_web_schedule(page, TARGET, label="爱奇艺")
            await page.evaluate("document.querySelector('input').value = ''")
            with pytest.raises(RuntimeError, match="没有核对上"):
                await ensure_web_schedule(page, TARGET, label="爱奇艺")

    asyncio.run(run())


@needs_chrome
@pytest.mark.parametrize(
    ("html", "reason"),
    [
        ("<button>发布</button>", "没有找到「定时发布」"),
        (_schedule_html(""), "没有找到定时时间输入框"),
        # 控件不认填进去的时间，失去焦点就清空
        (_schedule_html("<input id=i placeholder=选择时间>", "i.onblur=()=>{i.value=''}"), "没有核对上"),
    ],
)
def test_unconfirmed_schedule_stops_before_publishing(html: str, reason: str) -> None:
    async def run() -> None:
        from utils.web_schedule import set_web_schedule

        async with _page(html=html) as page:
            with pytest.raises(RuntimeError, match=reason) as err:
                await set_web_schedule(page, TARGET, label="小宇宙")
            assert "没有点发布" in str(err.value)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("2027-01-05 09:00", True),
        ("2027年1月5日 9:00", True),
        ("2027/01/05 09:00:00", True),
        ("2027-01-05 19:00", False),
        ("2027-01-06 09:00", False),
        ("2027-01-05", False),
        ("", False),
    ],
)
def test_schedule_text_matching(text: str, ok: bool) -> None:
    from utils.web_schedule import schedule_text_matches

    assert schedule_text_matches(text, TARGET) is ok


_XYZ = """<!doctype html><meta charset=utf-8><body><input placeholder=单集标题>
<div contenteditable=true style="height:80px;border:1px solid"></div><p>上传成功 a 00:10</p>
<input type=file accept="audio/*"><label>__SCHED__</label><button id=pub onclick="document.body.dataset.published=1">创建</button>
<script>
document.querySelector('input').addEventListener('input', () => setTimeout(() => {
  const d = document.createElement('div'); d.id='pop';
  d.style='position:fixed;inset:0;background:#fff'; d.innerHTML='选择节目分类<button>稍后再说</button>';
  d.querySelector('button').onclick=()=>d.remove(); document.body.append(d);
}, 0));
</script>"""


async def _run_xiaoyuzhou(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, html: str, **kwargs: Any) -> Any:
    from uploader.xiaoyuzhou_uploader import main as xyz

    audio, state = tmp_path / "a.mp3", tmp_path / "s.json"
    audio.write_bytes(b"x")
    state.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("SAU_COMMIT_MODE", "auto")
    async with _page("https://podcaster.xiaoyuzhoufm.com/podcast/abc/episode/create", html) as page:
        context = SimpleNamespace(new_page=lambda: asyncio.sleep(0, page))
        browser = SimpleNamespace(
            new_context=lambda **_k: asyncio.sleep(0, context), close=lambda: asyncio.sleep(0)
        )

        class _Pw:
            chromium = SimpleNamespace(launch=lambda **_k: asyncio.sleep(0, browser))

            async def __aenter__(self) -> Any:
                return self

            async def __aexit__(self, *_a: Any) -> None:
                return None

        monkeypatch.setattr(xyz, "async_playwright", _Pw)
        error = None
        try:
            await xyz.XiaoyuzhouAudio("标题", audio, state, description="简介", **kwargs).main()
        except RuntimeError as exc:
            error = exc
        return error, await page.evaluate("[+(document.body.dataset.published || 0), document.querySelector('[contenteditable]').innerText]")


@needs_chrome
def test_xiaoyuzhou_closes_popup_that_covers_the_editor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    error, (published, text) = asyncio.run(_run_xiaoyuzhou(monkeypatch, tmp_path, _XYZ))
    assert error is None and published == 1 and text.strip() == "简介"


@needs_chrome
def test_xiaoyuzhou_never_publishes_without_the_schedule(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    error, (published, _) = asyncio.run(_run_xiaoyuzhou(monkeypatch, tmp_path, _XYZ, publish_date=TARGET))
    assert "没有点发布" in str(error) and published == 0


_STUDIO = "https://studio.youtube.com/channel/UC_TEST_123456"



@pytest.fixture
def yt(monkeypatch: pytest.MonkeyPatch) -> Any:
    from uploader.youtube_uploader import main as mod

    monkeypatch.setattr(mod, "_LOGIN_PAGE_GRACE_SECONDS", 1.5)
    monkeypatch.setattr(mod, "_STUDIO_LOAD_SECONDS", 1.5)
    monkeypatch.setattr(mod, "_UPLOAD_INPUT_SECONDS", 1.0)
    return mod


async def _serve(page: Any, bodies: list[str]) -> list[str]:
    """第 N 次打开页面返回第 N 份内容，最后一份一直重复。"""
    visits: list[str] = []

    async def handler(route: Any) -> None:
        visits.append(route.request.url)
        body = bodies[min(len(visits), len(bodies)) - 1]
        await route.fulfill(status=200, content_type="text/html", body=body)

    await page.route("**/*", handler)
    return visits


@needs_chrome
def test_youtube_blank_page_is_not_reported_as_logged_out(yt: Any) -> None:
    async def run() -> None:
        ready = "<div id=create-icon>x</div>"
        async with _page(html="") as page:
            await _serve(page, ["", ready])
            assert await yt._wait_studio_channel(page, _STUDIO) == "UC_TEST_123456"
        async with _page(html="") as page:
            await _serve(page, [""])
            with pytest.raises(yt.YouTubePageNotLoaded) as err:
                await yt._wait_studio_channel(page, _STUDIO)
            line = f"{type(err.value).__name__}: {err.value}"
            assert _classify_upstream_error([line], 1)[0] == "network"

    asyncio.run(run())


@needs_chrome
def test_youtube_login_page_counts_only_when_it_stays(yt: Any) -> None:
    async def run() -> None:
        bounce = f"<script>setTimeout(()=>location='{_STUDIO}',300)</script>"
        login = "https://accounts.google.com/ServiceLogin"
        async with _page(html="") as page:
            await _serve(page, [bounce, "<div id=create-icon>x</div>"])
            assert await yt._wait_studio_channel(page, login) == "UC_TEST_123456"
        async with _page(html="") as page:
            await _serve(page, ["登录"])
            assert await yt._wait_studio_channel(page, login) is None

    asyncio.run(run())


@needs_chrome
def test_youtube_upload_page_reopens_when_blank(yt: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        monkeypatch.setattr(yt, "UPLOAD_URL", _STUDIO)
        video = yt.YouTubeVideo("t", "v.mp4", [], "s.json")
        async with _page(html="") as page:
            visits = await _serve(page, ["", "<input type=file>"])
            assert await video._open_upload_page(page) is not None
            assert len(visits) == 2
            monkeypatch.setenv("SAU_EXPECTED_PLATFORM_UID", "yt_channel:UC_OTHER_999999")
            with pytest.raises(RuntimeError, match="不一致"):
                await video._open_upload_page(page)
        async with _page(html="") as page:
            visits = await _serve(page, [""])
            with pytest.raises(yt.YouTubePageNotLoaded, match="视频还没有上传"):
                await video._open_upload_page(page)
            assert len(visits) == 3

    asyncio.run(run())


@pytest.mark.parametrize(("code", "health"), [("network", "ok"), ("auth_required", "auth_required")])
def test_page_load_error_keeps_the_account_usable(tmp_path: Path, code: str, health: str) -> None:
    async def handler(_req: Any, on_event: Any, _idx: int) -> RunnerResult:
        await on_event(make_error_event(code, "x"))
        return RunnerResult(exit_code=1, saw_error=True)

    adapter = _ScriptedAdapter(handler)
    client, headers = _make_app(tmp_path, adapter)
    with client:
        client.app.state.adapter = adapter
        svc = client.app.state.service
        acc = svc.create_account("youtube", "YT", account_id="acc_yt_1")
        svc.update_account_health(acc["id"], "ok", mark_ok=True)
        body = client.post(f"/api/v1/accounts/{acc['id']}/check?online=true", headers=headers).json()
        assert body["ok"] is False and body["health_status"] == health


_COVER = """<!doctype html><meta charset=utf-8>
<div class=horizontal-cover-wrap onclick="d.style.display='block'">4:3</div>
<div id=d class=weui-desktop-dialog style="display:none;position:fixed;inset:0;background:#fff">编辑封面
<div class=single-cover-uploader-wrap><input type=file __ONFILE__></div>
<div class=weui-desktop-dialog__ft><button onclick="d.style.display='none'">取消</button>
<button class=weui-desktop-btn_primary __OK__>确认</button></div></div>
<div id=crop class=weui-desktop-dialog style="display:none;position:fixed;inset:0;background:#fff">裁剪封面图
<div class=weui-desktop-dialog__ft><button class=weui-desktop-btn_primary onclick="crop.style.display='none';document.body.dataset.cropped=1">确定</button></div></div>"""


@needs_chrome
@pytest.mark.parametrize("works", [True, False])
def test_tencent_cover_window_never_stays_open(tmp_path: Path, works: bool) -> None:
    async def run() -> None:
        from uploader.tencent_uploader.main import TencentVideo

        cover = tmp_path / "c.png"
        cover.write_bytes(b"x")
        html = _COVER.replace("__ONFILE__", "onchange=\"crop.style.display='block'\"" if works else "")
        html = html.replace("__OK__", "onclick=\"d.style.display='none'\"" if works else "style='display:none'")
        uploader = TencentVideo.__new__(TencentVideo)
        async with _page(html=html) as page:
            await uploader.set_single_thumbnail(page, str(cover), ["div.horizontal-cover-wrap"], ["编辑封面"], "4:3 横版")
            assert await page.locator("div.weui-desktop-dialog:visible").count() == 0
            assert await page.evaluate("+(document.body.dataset.cropped || 0)") == (1 if works else 0)

    asyncio.run(run())
