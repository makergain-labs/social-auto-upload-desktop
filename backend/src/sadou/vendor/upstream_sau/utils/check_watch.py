"""自动发布时留意平台弹出的验证（滑块、点选、安全验证），提醒用户到窗口里处理。

只看常见验证组件有没有显示出来，不代填、不代点。各平台上传器自己认得的验证
（抖音短信、百家号安全验证）仍由它们处理，这里会让开。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from utils import manual_publish, sau_events

_POLL_SECONDS = 2.0

_FIND_JS = """() => {
  const shown = (el, minW, minH) => {
    if (!el.checkVisibility || !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    return r.width >= minW && r.height >= minH && x > 0 && y > 0 && x < innerWidth && y < innerHeight;
  };
  const widgets = [
    'iframe[src*="captcha.gtimg.com"]', 'iframe[src*="turing.captcha"]', '#tcaptcha_transform_dy',
    '.geetest_panel_box', '.geetest_popup_wrap .geetest_box', '.geetest_box_wrap .geetest_box',
    'iframe[src*="rmc.bytedance.com"]', 'iframe[src*="verifycenter"]', '.captcha_verify_container',
    '.captcha-verify-container', 'iframe[src*="captcha.zt.kuaishou.com"]', '.passMod_dialog-wrapper',
    'iframe[src*="recaptcha"][src*="bframe"]', 'iframe[src*="hcaptcha.com"][src*="challenge"]',
  ];
  for (const el of document.querySelectorAll(widgets.join(','))) if (shown(el, 120, 80)) return true;
  for (const el of document.querySelectorAll('.nc-container, #nc_1_wrapper')) if (shown(el, 120, 28)) return true;
  const title = /^(请?(先)?完成(下列|以下|下方)?(安全)?验证(后继续)?|(百度)?安全验证|身份验证|请?拖动(下方)?滑块.{0,12}|请按住滑块.{0,12}|向右滑动.{0,8}验证.{0,4})$/;
  const boxes = '[role="dialog"], [aria-modal="true"], [class*="dialog" i], [class*="modal" i], [class*="popup" i], [class*="captcha" i]';
  for (const box of document.querySelectorAll(boxes)) {
    if (!shown(box, 120, 80)) continue;
    for (const el of box.querySelectorAll('h1,h2,h3,h4,p,div,span')) {
      if (el.childElementCount === 0 && title.test((el.textContent || '').trim()) && shown(el, 10, 10)) return true;
    }
  }
  return false;
}"""


def should_watch() -> bool:
    return (
        manual_publish.is_window_visible()
        and not manual_publish.is_manual_publish()
        and os.environ.get("SAU_LOG_ACTION", "").startswith("publish_")
    )


async def _find(ctx: Any) -> Any | None:
    for page in list(ctx.pages):
        try:
            if not page.is_closed() and await asyncio.wait_for(page.evaluate(_FIND_JS), 5):
                return page
        except Exception:
            continue
    return None


async def _watch(ctx: Any) -> None:
    seen = 0
    while True:
        await asyncio.sleep(_POLL_SECONDS)
        if manual_publish.is_user_check_active():
            seen = 0
            continue
        page = await _find(ctx)
        seen = seen + 1 if page is not None else 0
        if seen < 2 or page is None:
            continue
        seen = 0
        await _hand_over(ctx, page)


async def _hand_over(ctx: Any, page: Any) -> None:
    sau_events.emit_sau_event(
        "waiting_human", reason="security_check", message="平台要做验证。请在打开的窗口里完成"
    )
    with manual_publish.user_check():
        await manual_publish.bring_window_to_front(page)
        focus_seen = manual_publish.read_control().get("focus")
        gone = 0
        while gone < 2:
            await asyncio.sleep(_POLL_SECONDS / 2)
            gone = gone + 1 if await _find(ctx) is None else 0
            focus = manual_publish.read_control().get("focus")
            if focus is not None and focus != focus_seen:
                focus_seen = focus
                await manual_publish.bring_window_to_front(page)
    sau_events.emit_sau_event(
        "progress", percent=sau_events.last_percent(), phase="verifying", message="验证完成，继续发布"
    )
    await manual_publish.put_window_back(page)


def start(ctx: Any) -> asyncio.Task[None] | None:
    return asyncio.ensure_future(_watch(ctx)) if should_watch() else None
