"""由 test_quiet_window.py 在单独进程里运行：用真的 Chrome 窗口检查“收到后面 / 到前面”。"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from typing import Any

vendored, chrome, profile = sys.argv[1:4]
sys.path.insert(0, vendored)
os.environ.update(
    SAU_HEADLESS="0",
    SAU_QUIET_WINDOW="1",
    SAU_COMMIT_MODE="auto",
    SAU_LOG_ACTION="publish_video",
    SAU_CHROME_EXECUTABLE=chrome,
    SAU_BROWSER_USER_DATA_DIR=profile,
)

PAGE = """<!doctype html><meta charset=utf-8><title>mock</title><input id=t><button id=b onclick="window.n=(window.n||0)+1">x</button>
<button id=pop onclick="window.open('/pop','_blank','width=400,height=300')">pop</button>"""


def front_is_ours() -> bool:
    from utils import quiet_window as q

    if sys.platform == "darwin":
        pid = q._mac_front_pid()
        return bool(pid and q._is_own_child(pid))
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(pid))
    return q._descends_from(int(pid.value), os.getpid(), q._win_parents())


async def main() -> None:
    from patchright.async_api import async_playwright
    from utils import manual_publish
    from utils.browser_hook import install_browser_executable_override

    checks_focus = sys.platform == "darwin" or os.name == "nt"
    if sys.platform == "darwin":
        os.system("open -a TextEdit")
        await asyncio.sleep(3)
    install_browser_executable_override()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context()

        async def serve(route: Any) -> None:
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGE)

        await context.route("**/*", serve)
        page = await context.new_page()
        await page.goto("https://mock.test/")
        await asyncio.sleep(1)

        async def expect(ours: bool, when: str) -> None:
            if not checks_focus:
                return
            for _ in range(20):
                if front_is_ours() is ours:
                    print("ok", when, flush=True)
                    return
                await asyncio.sleep(0.25)
            raise AssertionError(f"{when}: 窗口{'没有到前面' if ours else '挡在了前面'}")

        await expect(False, "after opening")
        start = time.monotonic()
        await page.fill("#t", "标题")
        await page.mouse.move(5, 5)
        await page.mouse.move(120, 90, steps=10)
        await page.click("#b")
        took = time.monotonic() - start
        print("actions", round(took, 2), flush=True)
        assert took < 4, f"收起后操作太慢：{took:.1f}s"

        second = await context.new_page()
        await second.goto("https://mock.test/second")
        await asyncio.sleep(1)
        await expect(False, "after a new tab")
        async with page.expect_popup() as popup:
            await page.click("#pop")
        await (await popup.value).wait_for_load_state()
        await asyncio.sleep(1.5)
        await expect(False, "after a popup")

        with manual_publish.user_check():
            await manual_publish.bring_window_to_front(page)
            await expect(True, "for a check")
        assert await page.input_value("#t") == "标题"
        await manual_publish.put_window_back(page)
        await expect(False, "after the check")
        await context.close()
        await browser.close()


asyncio.run(main())
