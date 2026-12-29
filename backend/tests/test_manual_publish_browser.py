"""用真实浏览器和模拟发布页验证手动发布、放慢填写和结果判断。不访问任何平台。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from sadou.upstream_bridge import VENDORED_SAU_DIR

pytest.importorskip("patchright")


def _find_chrome() -> str | None:
    from sadou.browser import detect_preferred_browser

    explicit = os.environ.get("SAU_CHROME_EXECUTABLE", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    found = detect_preferred_browser()
    return str(found.executable_path) if found is not None else None


_CHROME = _find_chrome()
pytestmark = pytest.mark.skipif(_CHROME is None, reason="没有可用的 Chrome")

_PAGE = """<!doctype html><meta charset=utf-8><title>模拟发布页</title>
<input id=title placeholder=标题><div id=body contenteditable style="min-height:40px;border:1px solid"></div>
<button id=other>发布设置</button>
<button id=pub><span>发布</span></button>
<script>
  window.moves = 0; window.clicks = 0; window.trusted = [];
  addEventListener('mousemove', () => window.moves++);
  document.getElementById('pub').addEventListener('click', (e) => {
    window.clicks++; window.trusted.push(e.isTrusted);
    if (window.onPub) window.onPub();
  });
</script>"""


@pytest.fixture
def vendor(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    from utils import sau_events

    events: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(sau_events, "emit_sau_event", lambda evt, **kw: events.append((evt, kw)))
    monkeypatch.delenv("SAU_STOP_BEFORE_COMMIT", raising=False)
    monkeypatch.setenv("SAU_COMMIT_MODE", "manual")
    monkeypatch.setenv("SAU_HEADLESS", "0")
    monkeypatch.setenv("SAU_MANUAL_WAIT_SECONDS", "15")
    return events


@asynccontextmanager
async def _page(url: str = "https://mock.test/create", html: str = _PAGE):
    from patchright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=_CHROME, headless=True)
        try:
            context = await browser.new_context()

            async def _serve(route: Any) -> None:
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

            await context.route("**/*", _serve)
            page = await context.new_page()
            await page.goto(url)
            yield page
        finally:
            await browser.close()


def _names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _ in events]


async def _until(cond: Any, seconds: float = 8.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("等待超时")


async def _user_click(page: Any, selector: str) -> None:
    box = await page.locator(selector).first.bounding_box()
    await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def test_manual_waits_for_the_users_own_click(vendor: list) -> None:
    async def run() -> None:
        from utils.manual_publish import commit_click

        async with _page() as page:
            button = page.get_by_role("button", name="发布", exact=True)
            task = asyncio.create_task(commit_click(page, button, message="x"))
            await _until(lambda: "waiting_human" in _names(vendor))
            # 点别的按钮、脚本触发的点击，都不算用户点了发布
            await _user_click(page, "#other")
            await page.evaluate("() => document.getElementById('pub').click()")
            await asyncio.sleep(0.8)
            assert not task.done()
            assert "commit_point" not in _names(vendor)
            await _user_click(page, "#pub")
            await asyncio.wait_for(task, 5)
            assert _names(vendor)[-1] == "commit_point"
            # 软件自己没有再点一次
            assert await page.evaluate("() => window.trusted.filter(Boolean).length", isolated_context=False) == 1

    asyncio.run(run())


def test_click_is_seen_after_the_page_redraws_the_button(vendor: list) -> None:
    async def run() -> None:
        from utils.manual_publish import commit_click

        async with _page() as page:
            button = page.get_by_role("button", name="发布", exact=True)
            task = asyncio.create_task(commit_click(page, button, message="x"))
            await _until(lambda: "waiting_human" in _names(vendor))
            await page.evaluate(
                "() => { const b = document.getElementById('pub'); const c = b.cloneNode(true); b.replaceWith(c); }"
            )
            await asyncio.sleep(0.7)
            await _user_click(page, "#pub")
            await asyncio.wait_for(task, 5)
            assert _names(vendor)[-1] == "commit_point"

    asyncio.run(run())


def test_instant_redirect_after_click_counts_as_clicked(vendor: list) -> None:
    done = "<!doctype html><meta charset=utf-8><p>作品管理</p>"

    async def run() -> None:
        from utils.manual_publish import commit_click

        async with _page() as page:
            button = page.get_by_role("button", name="发布", exact=True)
            task = asyncio.create_task(commit_click(page, button, message="x"))
            await _until(lambda: "waiting_human" in _names(vendor))
            await page.context.unroute_all()

            async def _done(route: Any) -> None:
                await route.fulfill(status=200, content_type="text/html", body=done)

            await page.context.route("**/*", _done)
            await page.evaluate(
                "() => { window.onPub = () => { location.href = '/manage'; }; }", isolated_context=False
            )
            await _user_click(page, "#pub")
            await asyncio.wait_for(task, 6)
            assert _names(vendor)[-1] == "commit_point"

    asyncio.run(run())


def test_closing_the_window_means_not_published(vendor: list) -> None:
    async def run() -> None:
        from utils.manual_publish import ManualPublishAborted, commit_click

        async with _page() as page:
            task = asyncio.create_task(
                commit_click(page, page.get_by_role("button", name="发布", exact=True), message="x")
            )
            await _until(lambda: "waiting_human" in _names(vendor))
            await page.close()
            with pytest.raises(ManualPublishAborted):
                await asyncio.wait_for(task, 5)
        assert "commit_point" not in _names(vendor)
        assert vendor[-1][0] == "error" and vendor[-1][1]["code"] == "user_input"
        assert "没有发出去" in vendor[-1][1]["message"]

    asyncio.run(run())


def test_waiting_too_long_stops_without_publishing(vendor: list, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAU_MANUAL_WAIT_SECONDS", "1")

    async def run() -> None:
        from utils.manual_publish import ManualPublishAborted, commit_click

        async with _page() as page:
            with pytest.raises(ManualPublishAborted):
                await commit_click(page, page.get_by_role("button", name="发布", exact=True), message="x")
        assert "commit_point" not in _names(vendor)

    asyncio.run(run())


def test_auto_mode_clicks_once_after_commit_point(vendor: list, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAU_COMMIT_MODE", "auto")

    async def run() -> None:
        from utils.manual_publish import commit_click

        async with _page() as page:
            await commit_click(page, page.get_by_role("button", name="发布", exact=True), message="即将点击")
            assert await page.evaluate("() => window.clicks", isolated_context=False) == 1
        assert _names(vendor) == ["commit_point"]

    asyncio.run(run())


def test_sms_box_asks_the_user_and_continues_when_gone(vendor: list) -> None:
    html = _PAGE + '<div id=sms><input placeholder="请输入验证码"><button>验证</button></div>'

    async def run() -> None:
        from uploader.douyin_uploader.main import wait_for_user_sms

        async with _page(html=html) as page:
            task = asyncio.create_task(wait_for_user_sms(page))
            await _until(lambda: "waiting_human" in _names(vendor))
            assert vendor[0][1]["reason"] == "sms_code"
            await page.evaluate("() => document.getElementById('sms').remove()")
            assert await asyncio.wait_for(task, 5) is True
            assert await wait_for_user_sms(page) is False
            assert vendor[-1][0] == "progress"

    asyncio.run(run())


def test_channels_uploader_leaves_publish_to_the_user(vendor: list) -> None:
    html = """<!doctype html><meta charset=utf-8><button id=pub class=weui-desktop-btn>发表</button>
    <script>document.getElementById('pub').onclick = () => { window.n = (window.n||0)+1;
      setTimeout(() => history.pushState({}, '', '/platform/post/list'), 300); };</script>"""

    async def run() -> None:
        from uploader.tencent_uploader.main import TencentBaseUploader

        async with _page("https://channels.weixin.qq.com/platform/post/create", html) as page:
            up = TencentBaseUploader.__new__(TencentBaseUploader)
            up.title, up.is_draft = "标题", False
            task = asyncio.create_task(up.submit_publish(page))
            await _until(lambda: "waiting_human" in _names(vendor))
            await asyncio.sleep(0.5)
            assert not task.done()
            await _user_click(page, "#pub")
            await asyncio.wait_for(task, 8)
            assert await page.evaluate("() => window.n", isolated_context=False) == 1

    asyncio.run(run())


def test_weibo_uploader_leaves_dialogs_to_the_user(vendor: list) -> None:
    html = """<!doctype html><meta charset=utf-8>
    <div class="_check_2z30i_81"><button id=pub><span>发布</span></button></div>
    <div id=dlg class=woo-dialog-main style="display:none"><button id=ok><span>确定</span></button></div>
    <button id=again style="display:none"><span>再发一条视频</span></button>
    <script>
      pub.onclick = () => { dlg.style.display = 'block'; };
      ok.onclick = (e) => { window.okTrusted = e.isTrusted; dlg.style.display='none'; again.style.display='block'; };
    </script>"""

    async def run() -> None:
        from uploader.weibo_uploader.main import WeiBoVideo

        async with _page("https://weibo.com/upload/channel", html) as page:
            up = WeiBoVideo.__new__(WeiBoVideo)
            task = asyncio.create_task(up._submit_publish(page))
            await _until(lambda: "waiting_human" in _names(vendor))
            await _user_click(page, "#pub")
            await _until(lambda: "commit_point" in _names(vendor))
            await asyncio.sleep(2.5)
            assert not task.done(), "确认弹窗应该留给用户点"
            await _user_click(page, "#ok")
            await asyncio.wait_for(task, 6)

    asyncio.run(run())


def test_human_input_types_slowly_and_keeps_text_exact(vendor: list) -> None:
    """放慢填写不能改变内容。跑在子进程里，避免改写其他测试用的输入方法。"""
    import subprocess

    code = f"""
import asyncio, json, os, sys, time
os.environ['SAU_HUMAN_INPUT'] = '1'
sys.path.insert(0, {str(VENDORED_SAU_DIR)!r})
from utils.human_input import install_human_input
install_human_input()
from patchright.async_api import async_playwright
HTML = {_PAGE!r}
async def main():
    async with async_playwright() as pw:
        b = await pw.chromium.launch(executable_path={_CHROME!r}, headless=True)
        page = await b.new_page()
        async def serve(r): await r.fulfill(status=200, content_type='text/html', body=HTML)
        await page.route('**/*', serve)
        await page.goto('https://mock.test/create')
        title = '周末去公园，拍到一只猫！'
        t = time.monotonic()
        await page.locator('#title').fill(title)
        fill_s = time.monotonic() - t
        await page.locator('#body').click()
        body = '今天天气很好。\\n带上相机出门，走了很远。#日常 '
        t = time.monotonic()
        await page.keyboard.type(body)
        type_s = time.monotonic() - t
        await page.get_by_role('button', name='发布', exact=True).click()
        ev = lambda js: page.evaluate(js, isolated_context=False)
        print(json.dumps({{'title': await page.locator('#title').input_value(),
          'body': await page.locator('#body').inner_text(), 'fill_s': fill_s, 'type_s': type_s,
          'moves': await ev('() => window.moves'), 'clicks': await ev('() => window.clicks')}}, ensure_ascii=False))
        await b.close()
asyncio.run(main())
"""
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert out.returncode == 0, out.stderr[-1500:]
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["title"] == "周末去公园，拍到一只猫！"
    assert "".join(data["body"].split()) == "今天天气很好。带上相机出门，走了很远。#日常"
    assert data["fill_s"] > 0.6 and data["type_s"] > 1.0
    assert data["moves"] >= 12
    assert data["clicks"] == 1
