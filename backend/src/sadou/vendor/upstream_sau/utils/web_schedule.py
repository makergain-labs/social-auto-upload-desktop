"""网页定时：把时间填进去、读回来核对。没核对上就报错，绝不能接着点发布，否则内容会提前公开。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

_FIELD_SELECTOR = "input[placeholder*='时间'], input[placeholder*='日期']"
_DATE_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_TIME_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)")


class ScheduleNotConfirmed(RuntimeError):
    """没能确认定时已经设好。内容没有发出去。"""


def schedule_text_matches(text: str, target: datetime) -> bool:
    """读回来的文字里要同时有正确的日期和时间。"""
    date = _DATE_RE.search(text or "")
    if date is None or tuple(map(int, date.groups())) != (target.year, target.month, target.day):
        return False
    time = _TIME_RE.search(text, date.end())
    return time is not None and (int(time.group(1)), int(time.group(2))) == (target.hour, target.minute)


async def _visible(locator: Any) -> list[Any]:
    found = []
    for idx in range(await locator.count()):
        item = locator.nth(idx)
        if await item.is_visible():
            found.append(item)
    return found


async def _read(page: Any) -> str:
    values = [(await f.input_value()).strip() for f in await _visible(page.locator(_FIELD_SELECTOR))]
    return " ".join(v for v in values if v)


async def _commit(page: Any, field: Any, text: str) -> None:
    await field.fill(text, timeout=5000)
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(300)


async def set_web_schedule(page: Any, target: datetime, *, label: str) -> str:
    """打开「定时发布」，填入时间并读回核对，返回页面上显示的时间。"""
    expected = target.strftime("%Y-%m-%d %H:%M")
    try:
        toggles = await _visible(page.locator("text=/定时发布/"))
        if not toggles:
            raise ScheduleNotConfirmed(f"{label}页面上没有找到「定时发布」")
        await toggles[0].click(timeout=5000)
        await page.wait_for_timeout(500)
        fields = await _visible(page.locator(_FIELD_SELECTOR))
        if not fields:
            raise ScheduleNotConfirmed(f"{label}页面上没有找到定时时间输入框")
        if len(fields) == 1:
            await _commit(page, fields[0], expected)
        else:
            # 日期和时间分成两个框
            await _commit(page, fields[0], target.strftime("%Y-%m-%d"))
            await _commit(page, fields[1], target.strftime("%H:%M"))
        # 失去焦点后再读：控件不认的内容这时会被它自己清掉
        await page.evaluate("() => document.activeElement && document.activeElement.blur()")
        await page.wait_for_timeout(500)
    except ScheduleNotConfirmed as exc:
        raise ScheduleNotConfirmed(f"{exc}，没有点发布，内容没有发出去") from None
    except Exception as exc:
        raise ScheduleNotConfirmed(f"{label}定时没有设置成功，没有点发布，内容没有发出去：{exc}") from exc
    return await ensure_web_schedule(page, target, label=label)


async def ensure_web_schedule(page: Any, target: datetime, *, label: str) -> str:
    """点发布前再核对一次页面上的定时时间。"""
    try:
        actual = await _read(page)
    except Exception as exc:
        raise ScheduleNotConfirmed(f"{label}定时时间读不出来，没有点发布，内容没有发出去：{exc}") from exc
    if not schedule_text_matches(actual, target):
        raise ScheduleNotConfirmed(
            f"{label}定时时间没有核对上：应为 {target:%Y-%m-%d %H:%M}，页面显示「{actual or '空'}」，"
            "没有点发布，内容没有发出去"
        )
    return actual
