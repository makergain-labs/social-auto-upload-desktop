"""手动发布：软件把内容填好，最后一下“发布”由用户自己点。

每个上传器在点最终发布按钮的地方调用 :func:`commit_click`：

- 自动发布（默认的引擎行为）：发出 ``commit_point`` 事件，然后由软件点击；
- 手动发布（``SAU_COMMIT_MODE=manual``）：软件不碰发布按钮，只等用户在窗口里点它。
  看到用户点了，才发出 ``commit_point``，之后沿用原来的结果判断。

桌面端通过一个控制文件（``SAU_CONTROL_FILE``）请求“把这个窗口放到最前面”。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from utils import quiet_window, sau_events

WAIT_REASON = "confirm_publish"
DEFAULT_WAIT_SECONDS = 2 * 60 * 60
_CONFIRM_AFTER_CLICK_SECONDS = 600.0
_POLL_SECONDS = 0.25


class ManualPublishAborted(RuntimeError):
    """用户没有点发布（关掉窗口或等待超时）。内容没有发出去。"""


def is_manual_publish() -> bool:
    return os.environ.get("SAU_COMMIT_MODE", "").strip().lower() == "manual"


def is_window_visible() -> bool:
    """桌面端默认打开看得见的窗口，这时验证码交给用户在窗口里处理。"""
    return os.environ.get("SAU_HEADLESS", "").strip() == "0"


def manual_wait_seconds() -> float:
    try:
        value = float(os.environ.get("SAU_MANUAL_WAIT_SECONDS", "") or DEFAULT_WAIT_SECONDS)
    except ValueError:
        value = float(DEFAULT_WAIT_SECONDS)
    return max(1.0, value)


def confirm_seconds(default: float) -> float:
    """点击之后等结果的秒数。手动时用户可能还要点确认弹窗或过验证码，所以给得更久。"""
    return max(float(default), _CONFIRM_AFTER_CLICK_SECONDS) if is_manual_publish() else float(default)


def commit_timeout_ms(default_ms: float) -> float:
    """包住“点击 + 等响应”的超时：手动时要把等用户点击的时间算进去。"""
    if not is_manual_publish():
        return default_ms
    return (manual_wait_seconds() + _CONFIRM_AFTER_CLICK_SECONDS) * 1000


def read_control() -> dict[str, Any]:
    raw = os.environ.get("SAU_CONTROL_FILE", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(Path(raw).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# 运行在隔离环境里的监听器，只记录“用户点没点发布按钮”，不改页面，也不拦截点击。
_ARM_JS = """(el) => {
  const norm = (s) => (s || '').replace(/\\s+/g, '').slice(0, 24);
  const prev = window.__sadouManual;
  if (prev && prev.off) prev.off();
  const state = { el, text: norm(el.innerText || el.textContent), clicked: !!(prev && prev.clicked) };
  const disabled = (n) => !!(n && n.nodeType === 1 && (n.disabled === true
    || n.getAttribute('aria-disabled') === 'true'
    || /(^|[\\s_-])(is-)?disabled(\\s|$)/i.test(String(n.className && n.className.baseVal === undefined ? n.className : ''))));
  const handler = (ev) => {
    if (!ev.isTrusted) return;
    const path = (ev.composedPath ? ev.composedPath() : []).slice(0, 8);
    let hit = path.includes(state.el);
    if (!hit && state.text) hit = path.slice(0, 6).some((n) => n.nodeType === 1 && norm(n.innerText) === state.text);
    if (!hit && state.el.isConnected) {
      const r = state.el.getBoundingClientRect();
      hit = r.width > 0 && r.height > 0 && ev.clientX >= r.left && ev.clientX <= r.right
        && ev.clientY >= r.top && ev.clientY <= r.bottom;
    }
    if (hit && !disabled(state.el) && !path.slice(0, 4).some(disabled)) state.clicked = true;
  };
  const doc = el.ownerDocument;
  doc.addEventListener('click', handler, true);
  state.off = () => doc.removeEventListener('click', handler, true);
  window.__sadouManual = state;
  return true;
}"""

_POLL_JS = """() => {
  const s = window.__sadouManual;
  if (!s) return 'lost';
  if (s.clicked) return 'clicked';
  return s.el.isConnected ? 'waiting' : 'detached';
}"""


def _page_closed(page: Any) -> bool:
    try:
        return bool(page.is_closed())
    except Exception:
        return True


def _url_key(page: Any) -> tuple[str, str]:
    parts = urlsplit(str(getattr(page, "url", "") or ""))
    return parts.netloc, parts.path.rstrip("/")


_user_checks = 0


def is_user_check_active() -> bool:
    """用户正在窗口里处理验证。"""
    return _user_checks > 0


@contextmanager
def user_check() -> Iterator[None]:
    global _user_checks
    _user_checks += 1
    quiet_window.mark_shown(True)
    try:
        yield
    finally:
        _user_checks -= 1
        quiet_window.mark_shown(_user_checks > 0)


async def put_window_back(page: Any) -> None:
    """用户处理完了，不打扰模式下把窗口收回去。"""
    await quiet_window.tuck_away(page)


async def bring_window_to_front(page: Any) -> None:
    """把窗口放到最前面；最小化的窗口会先还原。"""
    try:
        cdp = await page.context.new_cdp_session(page)
        try:
            info = await cdp.send("Browser.getWindowForTarget")
            window_id = info.get("windowId")
            state = (info.get("bounds") or {}).get("windowState")
            if window_id is not None and (os.name == "nt" or state == "minimized"):
                # Windows 不允许后台程序直接抢前台，先最小化再还原才能让窗口露出来。
                if state != "minimized":
                    await cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": {"windowState": "minimized"}},
                    )
                restore = state if state in {"maximized", "fullscreen"} else "normal"
                await cdp.send(
                    "Browser.setWindowBounds",
                    {"windowId": window_id, "bounds": {"windowState": restore}},
                )
        finally:
            await cdp.detach()
    except Exception:
        pass
    try:
        await page.bring_to_front()
    except Exception:
        pass


async def _arm(button: Any) -> Any | None:
    """挂上监听器，返回按钮所在的 frame。"""
    try:
        loc = getattr(button, "first", button)
        handle = await loc.element_handle(timeout=3000)
        if handle is None:
            return None
        frame = await handle.owner_frame()
        await handle.evaluate(_ARM_JS)
        return frame
    except Exception:
        return None


async def _button_present(button: Any) -> bool:
    try:
        return await button.count() > 0
    except Exception:
        return False


async def wait_for_user_publish(page: Any, button: Any, *, message: str = "") -> None:
    """等用户点发布按钮。用户关窗口或等太久则抛出 :class:`ManualPublishAborted`。"""
    frame = await _arm(button)
    start_url = _url_key(page)
    focus_seen = read_control().get("focus")
    sau_events.emit_sau_event(
        "waiting_human",
        reason=WAIT_REASON,
        message=message or "内容填好了。请在打开的窗口里看一遍，再点发布",
    )
    deadline = time.monotonic() + manual_wait_seconds()
    gone_rounds = 0
    while True:
        if _page_closed(page):
            _abort("你关掉了发布窗口，这条没有发出去。想发的话点「重试」，软件会重新填一遍")
        if time.monotonic() >= deadline:
            hours = max(1, round(manual_wait_seconds() / 3600))
            _abort(f"等了约 {hours} 小时没有人点发布，窗口已关闭，这条没有发出去。想发的话点「重试」")

        focus = read_control().get("focus")
        if focus is not None and focus != focus_seen:
            focus_seen = focus
            await bring_window_to_front(page)

        state = "lost"
        if frame is not None:
            try:
                state = await frame.evaluate(_POLL_JS)
            except Exception:
                state = "lost"
        if state == "clicked":
            break
        if state in {"lost", "detached"} and not _page_closed(page):
            if await _button_present(button):
                gone_rounds = 0
                frame = await _arm(button) or frame
            elif _url_key(page) != start_url:
                # 按钮没了、页面也跳走了：多半是刚点了发布就跳转。按“已点击”处理，
                # 后面确认不了结果会标成“待核对”，绝不会自动重发。
                gone_rounds += 1
                if gone_rounds >= 3:
                    break
        await asyncio.sleep(_POLL_SECONDS)
    sau_events.emit_sau_event("commit_point", message="你已点击发布，正在确认结果")


def _abort(message: str) -> None:
    sau_events.emit_sau_event("error", code="user_input", message=message)
    raise ManualPublishAborted(message)


async def commit_click(
    page: Any,
    button: Any,
    *,
    message: str,
    js_click: bool = False,
    **click_kwargs: Any,
) -> None:
    """最终发布动作的唯一入口。"""
    if is_manual_publish():
        await wait_for_user_publish(page, button)
        return
    sau_events.emit_sau_event("commit_point", message=message)
    if js_click:
        await button.evaluate("el => el.click()")
    else:
        await button.click(**click_kwargs)


async def wait_for_user_check(
    page: Any,
    box: Any,
    *,
    reason: str,
    message: str,
    timeout_seconds: float = 600.0,
) -> bool:
    """平台弹出验证时提醒用户处理，等它消失。没有弹出则返回 False。软件不代填、不代点。"""

    async def _visible() -> bool:
        try:
            return await box.count() > 0 and await box.is_visible()
        except Exception:
            return False

    if not await _visible():
        return False
    sau_events.emit_sau_event("waiting_human", reason=reason, message=message)
    with user_check():
        await bring_window_to_front(page)
        focus_seen = read_control().get("focus")
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if _page_closed(page):
                raise RuntimeError("验证还没完成，窗口就关掉了")
            if not await _visible():
                sau_events.emit_sau_event("progress", percent=95, phase="verifying", message="验证完成，继续发布")
                break
            focus = read_control().get("focus")
            if focus is not None and focus != focus_seen:
                focus_seen = focus
                await bring_window_to_front(page)
            await asyncio.sleep(0.5)
        else:
            raise RuntimeError("等了 10 分钟没有完成验证")
    await put_window_back(page)
    return True
