"""把填写放慢：打字有停顿，鼠标有移动过程，按下和松开之间有间隔。

只在桌面端投稿时启用（``SAU_HUMAN_INPUT=1``）。这里不改浏览器指纹，也不处理验证码。
每条投稿大约多花 30 到 60 秒；很长的正文会分成几个字一组输入，避免越长越慢。
"""

from __future__ import annotations

import asyncio
import math
import os
import random
import re
from typing import Any

_PAUSE_CHARS = frozenset("，。！？、；：,.!?;:\n")
# 单次输入最多花这么久，再长就几个字一组
_MAX_TYPING_SECONDS = 25.0
_DATE_LIKE = re.compile(r"^[\d\s:/.\-年月日时分]+$")
_MAX_TYPED_FILL_CHARS = 200
_INSTALLED = False


def is_human_input_enabled() -> bool:
    return os.environ.get("SAU_HUMAN_INPUT", "").strip() == "1"


def typing_plan(text: str, rng: random.Random | None = None) -> list[tuple[str, float]]:
    """把文字切成 (片段, 之后停多少秒)。总时长不超过 _MAX_TYPING_SECONDS。"""
    rng = rng or random.Random()
    if not text:
        return []
    size = max(1, math.ceil(len(text) / 220))
    plan: list[tuple[str, float]] = []
    for start in range(0, len(text), size):
        piece = text[start : start + size]
        delay = min(0.26, max(0.035, rng.gauss(0.095, 0.035)))
        if piece[-1] in _PAUSE_CHARS:
            delay += rng.uniform(0.18, 0.5)
        elif rng.random() < 0.03:
            delay += rng.uniform(0.35, 0.9)
        plan.append((piece, delay))
    total = sum(d for _, d in plan)
    if total > _MAX_TYPING_SECONDS:
        scale = _MAX_TYPING_SECONDS / total
        plan = [(piece, d * scale) for piece, d in plan]
    return plan


def mouse_path(
    start: tuple[float, float],
    end: tuple[float, float],
    rng: random.Random | None = None,
) -> list[tuple[float, float]]:
    """一条带弧度的路径：起步和收尾慢，中间快，最后一个点就是终点。"""
    rng = rng or random.Random()
    (x0, y0), (x3, y3) = start, end
    dist = math.hypot(x3 - x0, y3 - y0)
    if dist < 3:
        return [end]
    bend = min(120.0, dist * 0.25)
    nx, ny = -(y3 - y0) / dist, (x3 - x0) / dist
    b1, b2 = rng.uniform(-bend, bend), rng.uniform(-bend, bend)
    x1, y1 = x0 + (x3 - x0) * 0.3 + nx * b1, y0 + (y3 - y0) * 0.3 + ny * b1
    x2, y2 = x0 + (x3 - x0) * 0.7 + nx * b2, y0 + (y3 - y0) * 0.7 + ny * b2
    steps = int(min(32, max(8, dist / 25)))
    points: list[tuple[float, float]] = []
    for i in range(1, steps):
        t = i / steps
        t = t * t * (3 - 2 * t)
        u = 1 - t
        points.append(
            (
                u**3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3 + rng.uniform(-0.8, 0.8),
                u**3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3 + rng.uniform(-0.8, 0.8),
            )
        )
    points.append(end)
    return points


async def _move_mouse_to(page: Any, target: tuple[float, float]) -> None:
    last = getattr(page, "_sadou_mouse", None) or (random.uniform(200, 700), random.uniform(120, 420))
    points = mouse_path(last, target)
    duration = random.uniform(0.18, 0.5)
    for x, y in points:
        await page.mouse.move(x, y)
        await asyncio.sleep(duration / len(points))
    page._sadou_mouse = target


def _patch_module(module_name: str) -> None:
    try:
        mod = __import__(module_name, fromlist=["Locator", "Keyboard"])
        locator_cls, keyboard_cls = mod.Locator, mod.Keyboard
    except Exception:
        return
    if getattr(locator_cls, "_sadou_human_patched", False):
        return

    orig_type = keyboard_cls.type
    orig_insert = keyboard_cls.insert_text
    orig_click = locator_cls.click
    orig_fill = locator_cls.fill

    async def human_type(self: Any, text: str, *, delay: float | None = None) -> None:
        if not is_human_input_enabled() or delay is not None:
            return await orig_type(self, text, delay=delay)
        for piece, pause in typing_plan(text):
            await orig_type(self, piece)
            await asyncio.sleep(pause)

    async def human_insert(self: Any, text: str) -> None:
        # 带换行的整段交给页面按“粘贴”处理，拆开会改变段落
        if not is_human_input_enabled() or "\n" in text:
            return await orig_insert(self, text)
        for piece, pause in typing_plan(text):
            await orig_insert(self, piece)
            await asyncio.sleep(pause)

    async def human_click(self: Any, **kwargs: Any) -> None:
        if not is_human_input_enabled() or kwargs.get("trial"):
            return await orig_click(self, **kwargs)
        try:
            await asyncio.sleep(random.uniform(0.08, 0.35))
            if await self.count() == 1 and await self.is_visible():
                box = await self.bounding_box(timeout=800)
                size = self.page.viewport_size or await self.page.evaluate(
                    "() => ({width: innerWidth, height: innerHeight})"
                )
                if box and 0 <= box["y"] <= size["height"] and 0 <= box["x"] <= size["width"]:
                    await _move_mouse_to(
                        self.page,
                        (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2),
                    )
        except Exception:
            pass
        kwargs.setdefault("delay", random.uniform(45, 130))
        return await orig_click(self, **kwargs)

    async def human_fill(self: Any, value: str, **kwargs: Any) -> None:
        if (
            not is_human_input_enabled()
            or not value
            or len(value) > _MAX_TYPED_FILL_CHARS
            or "\n" in value
            or _DATE_LIKE.match(value)
        ):
            return await orig_fill(self, value, **kwargs)
        try:
            typeable = await self.count() == 1 and await self.evaluate(
                "el => (el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT'"
                " && ['text','search',''].includes(el.getAttribute('type') || ''))) && !el.readOnly"
            )
        except Exception:
            typeable = False
        if not typeable:
            return await orig_fill(self, value, **kwargs)
        await orig_fill(self, "", **kwargs)
        try:
            await self.focus(timeout=2000)
            await human_type(self.page.keyboard, value)
            if await self.input_value(timeout=2000) == value:
                return
        except Exception:
            pass
        # 页面改写了输入内容时，以原来的一次性填写为准，保证内容不错
        await orig_fill(self, value, **kwargs)

    keyboard_cls.type = human_type
    keyboard_cls.insert_text = human_insert
    locator_cls.click = human_click
    locator_cls.fill = human_fill
    locator_cls._sadou_human_patched = True


def install_human_input() -> None:
    global _INSTALLED
    if _INSTALLED or not is_human_input_enabled():
        return
    _INSTALLED = True
    _patch_module("patchright.async_api")
    _patch_module("playwright.async_api")
