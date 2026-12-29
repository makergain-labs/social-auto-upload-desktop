"""TikTok Studio uploader modernized for patchright + local Chrome + proxy."""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from patchright.async_api import Playwright, async_playwright

from conf import LOCAL_CHROME_PATH, YT_PROXY
from utils.log import tiktok_logger
from utils.manual_publish import commit_click, confirm_seconds, is_manual_publish
from utils.sau_events import emit_sau_event

TIKTOK_LOGIN_URL = "https://www.tiktok.com/login?lang=en"
TIKTOK_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?lang=en"
TIKTOK_CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"
TIKTOK_PROXY = os.environ.get("SAU_TIKTOK_PROXY") or YT_PROXY

_AUTH_COOKIE_NAMES = frozenset({"sessionid", "sessionid_ss", "sid_tt"})


def _proxy_options(proxy: str | None) -> dict[str, str] | None:
    address = (TIKTOK_PROXY if proxy is None else proxy) or ""
    address = address.strip()
    return {"server": address} if address else None


def _launch_kwargs(*, headless: bool, proxy: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "headless": headless,
        "proxy": _proxy_options(proxy),
        "args": ["--lang=en-US"],
    }
    if LOCAL_CHROME_PATH and Path(LOCAL_CHROME_PATH).is_file():
        kwargs["executable_path"] = LOCAL_CHROME_PATH
    else:
        kwargs["channel"] = "chrome"
    return kwargs


def _chmod_private(path: Path) -> None:
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _write_result(result_file: Path | None, payload: dict[str, Any]) -> None:
    if result_file is None:
        return
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def _has_auth_cookies(context: Any) -> bool:
    cookies = await context.cookies("https://www.tiktok.com")
    return any(
        str(c.get("name") or "").lower() in _AUTH_COOKIE_NAMES and str(c.get("value") or "").strip()
        for c in cookies
    )


async def _save_state_atomic(context: Any, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.{uuid4().hex}.tmp")
    try:
        await context.storage_state(path=str(tmp))
        _chmod_private(tmp)
        tmp.replace(target)
        _chmod_private(target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


async def _choose_base_locator(page: Any):
    iframe = page.locator('iframe[data-tt="Upload_index_iframe"]')
    if await iframe.count() > 0:
        return page.frame_locator('iframe[data-tt="Upload_index_iframe"]')
    return page


async def tiktok_cookie_auth(account_file: str | Path, *, proxy: str | None = None) -> bool:
    path = Path(account_file)
    if not path.is_file():
        return False
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=True, proxy=proxy))
        try:
            context = await browser.new_context(storage_state=str(path))
            page = await context.new_page()
            page.set_default_timeout(30_000)
            await page.goto(TIKTOK_UPLOAD_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(3000)
            url_low = page.url.lower()
            if "/login" in url_low or "/signup" in url_low:
                tiktok_logger.info("TikTok cookie invalid: redirected to login/signup page")
                return False
            if not await _has_auth_cookies(context):
                tiktok_logger.info("TikTok cookie invalid: missing auth cookies")
                return False
            base = await _choose_base_locator(page)
            upload_markers = base.locator(
                'div.upload-container, [data-e2e="select_video_button"], input[type="file"], button:has-text("Select video")'
            )
            if await upload_markers.count() > 0:
                try:
                    await page.locator(
                        "img[src*='avt-'], div.upload-container, [data-e2e='select_video_button']"
                    ).first.wait_for(state="visible", timeout=5000)
                except Exception:
                    pass
                from utils.account_identity import extract_and_write_platform_identity
                await extract_and_write_platform_identity(
                    "tiktok",
                    page,
                    context,
                    path,
                    allow_fallback_goto=False,
                    logger=tiktok_logger,
                )
                tiktok_logger.success("TikTok cookie valid")
                return True
            login_inputs = page.locator('input[name="username"], a[href*="/login"]')
            ok = await login_inputs.count() == 0
            if ok:
                try:
                    await page.locator(
                        "img[src*='avt-'], div.upload-container, [data-e2e='select_video_button']"
                    ).first.wait_for(state="visible", timeout=5000)
                except Exception:
                    pass
                from utils.account_identity import extract_and_write_platform_identity
                await extract_and_write_platform_identity(
                    "tiktok",
                    page,
                    context,
                    path,
                    allow_fallback_goto=False,
                    logger=tiktok_logger,
                )
                tiktok_logger.success("TikTok cookie valid")
            else:
                tiktok_logger.info("TikTok cookie invalid: login prompt visible")
            return ok
        finally:
            await browser.close()


async def tiktok_setup(
    account_file: str | Path,
    *,
    handle: bool = False,
    proxy: str | None = None,
    headless: bool = False,
    return_detail: bool = False,
    timeout_seconds: int = 900,
):
    target = Path(account_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    if await tiktok_cookie_auth(target, proxy=proxy):
        res = {"success": True, "status": "cookie_valid", "account_file": str(target)}
        return res if return_detail else True
    if not handle:
        res = {"success": False, "status": "cookie_invalid", "account_file": str(target)}
        return res if return_detail else False

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=headless, proxy=proxy))
        try:
            context = await browser.new_context(no_viewport=not headless)
            page = await context.new_page()
            await page.goto(TIKTOK_LOGIN_URL, wait_until="domcontentloaded", timeout=90_000)
            tiktok_logger.info("请在弹出的浏览器窗口中完成 TikTok 登录")
            emit_sau_event("waiting_human", reason="qr_login", message="请在打开的 TikTok 浏览器窗口完成登录")

            deadline = asyncio.get_running_loop().time() + timeout_seconds
            logged_in = False
            while asyncio.get_running_loop().time() < deadline:
                if await _has_auth_cookies(context) and "/login" not in page.url.lower():
                    await page.goto(TIKTOK_UPLOAD_URL, wait_until="domcontentloaded", timeout=60_000)
                    await page.wait_for_timeout(2000)
                    if "/login" not in page.url.lower() and await _has_auth_cookies(context):
                        logged_in = True
                        break
                await asyncio.sleep(2.0)

            if not logged_in:
                tiktok_logger.warning("等待 TikTok 登录超时")
                res = {"success": False, "status": "timeout", "message": "等待 TikTok 登录超时"}
                return res if return_detail else False

            try:
                await page.locator(
                    "img[src*='avt-'], div.upload-container, [data-e2e='select_video_button']"
                ).first.wait_for(state="visible", timeout=5000)
            except Exception:
                pass
            await _save_state_atomic(context, target)
            from utils.account_identity import extract_and_write_platform_identity
            await extract_and_write_platform_identity(
                "tiktok",
                page,
                context,
                target,
                allow_fallback_goto=False,
                logger=tiktok_logger,
            )
            tiktok_logger.success(f"TikTok 登录成功，凭证已保存: {target}")
            res = {"success": True, "status": "login_saved", "account_file": str(target)}
            return res if return_detail else True
        finally:
            await browser.close()


_CN_MONTH_NUMS: dict[str, int] = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "十一": 11,
    "十二": 12,
}

_EN_MONTH_PREFIXES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_EN_MONTH_RE_PART = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_SCHEDULE_BTN_KEYWORDS = ("schedule", "预约", "預約", "定时", "定時", "排程", "排定")
_IMMEDIATE_BTN_KEYWORDS = ("post", "发布", "發佈", "立即发布", "立即發佈")


def _has_explicit_year_in_calendar_title(header_text: str) -> bool:
    return bool(re.search(r"(?:\b\d{4}\b|\d{4}\s*年)", header_text or ""))


def _parse_tiktok_calendar_ym(header_text: str, fallback_year: int) -> tuple[int, int]:
    cleaned = re.sub(r"\s+", " ", (header_text or "").strip())
    if not cleaned:
        raise RuntimeError(f"无法解析 TikTok 排期日历标题：{header_text!r}")

    # Chinese: "2026年12月", "2026 年 1 月"
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", cleaned)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return year, month

    # Chinese word month with year: "2026年十二月" or "2026 十二月"
    m = re.search(r"(\d{4})\s*(?:年|\s+)\s*(十二|十一|十|[一二三四五六七八九])\s*月", cleaned)
    if m:
        return int(m.group(1)), _CN_MONTH_NUMS[m.group(2)]

    # Chinese month before year (TikTok Studio popover): "十二月 2026"
    m = re.search(r"(十二|十一|十|[一二三四五六七八九])\s*月\s*(\d{4})", cleaned)
    if m:
        return int(m.group(2)), _CN_MONTH_NUMS[m.group(1)]

    # Numeric Chinese month before year: "12月 2026"
    m = re.search(r"(\d{1,2})\s*月\s*(\d{4})", cleaned)
    if m:
        month, year = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return year, month

    # Numeric year + space + Chinese month: "2026 12月"
    m = re.search(r"(\d{4})\s+(\d{1,2})\s*月", cleaned)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return year, month

    # Numeric YYYY-MM / YYYY/MM
    m = re.search(r"\b(\d{4})\s*[-/]\s*(\d{1,2})(?!\s*[-/]\s*\d)", cleaned)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return year, month

    # Numeric MM/YYYY
    m = re.match(r"^(\d{1,2})\s*/\s*(\d{4})$", cleaned)
    if m:
        month, year = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return year, month

    # English with year
    for fmt in ("%B %Y", "%b %Y", "%Y %B", "%Y %b"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.year, dt.month
        except ValueError:
            continue

    # Chinese month-only: "12月", "十二月"
    m = re.search(r"(\d{1,2})\s*月", cleaned)
    if m:
        month = int(m.group(1))
        if 1 <= month <= 12:
            return fallback_year, month

    m = re.search(r"(十二|十一|十|[一二三四五六七八九])\s*月", cleaned)
    if m:
        return fallback_year, _CN_MONTH_NUMS[m.group(1)]

    # English month-only
    for fmt in ("%B", "%b"):
        try:
            return fallback_year, datetime.strptime(cleaned, fmt).month
        except ValueError:
            continue

    raise RuntimeError(f"无法解析 TikTok 排期日历标题：{header_text!r}")


def _classify_schedule_trigger_text(text: str) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return "unknown"
    if re.search(r"(GMT|UTC|本地时间|Local\s*time|时区|Timezone)", cleaned, re.IGNORECASE):
        return "timezone"
    if re.search(
        rf"(\d{{4}}\s*年\s*\d{{1,2}}\s*月|\d{{1,2}}\s*月\s*\d{{1,2}}|"
        rf"\d{{4}}\s*[-/.]\s*\d{{1,2}}\s*[-/.]\s*\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}|"
        rf"\b{_EN_MONTH_RE_PART}\.?\s+\d{{1,2}}\b|\b\d{{1,2}}\s+{_EN_MONTH_RE_PART}\.?)",
        cleaned,
        re.IGNORECASE,
    ):
        return "date"
    if re.search(r"\b\d{1,2}:\d{2}(?:\s*[AP]M)?\b", cleaned, re.IGNORECASE):
        return "time"
    return "unknown"


def _date_text_matches(text: str, target: datetime) -> bool:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return False

    # Chinese full / truncated: "2026年12月26日" / "2026年12月26..."
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})", cleaned)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))) == (
            target.year,
            target.month,
            target.day,
        )

    # Chinese month/day only: "12月26日" / "12月26..."
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})", cleaned)
    if m:
        return (int(m.group(1)), int(m.group(2))) == (target.month, target.day)

    # ISO / dotted / slash YYYY-MM-DD
    m = re.search(r"(\d{4})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})", cleaned)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))) == (
            target.year,
            target.month,
            target.day,
        )

    # Slash MM/DD/YYYY
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", cleaned)
    if m:
        return (int(m.group(3)), int(m.group(1)), int(m.group(2))) == (
            target.year,
            target.month,
            target.day,
        )

    # English Month DD[, YYYY]
    m = re.search(rf"\b({_EN_MONTH_RE_PART})\.?\s+(\d{{1,2}})(?:\s*,?\s*(\d{{4}}))?", cleaned, re.IGNORECASE)
    if m:
        month = _EN_MONTH_PREFIXES[m.group(1)[:3].lower()]
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else target.year
        return (year, month, day) == (target.year, target.month, target.day)

    # English DD Month[ YYYY]
    m = re.search(rf"\b(\d{{1,2}})\s+({_EN_MONTH_RE_PART})\.?(?:\s*,?\s*(\d{{4}}))?", cleaned, re.IGNORECASE)
    if m:
        day = int(m.group(1))
        month = _EN_MONTH_PREFIXES[m.group(2)[:3].lower()]
        year = int(m.group(3)) if m.group(3) else target.year
        return (year, month, day) == (target.year, target.month, target.day)

    return False


def _format_tiktok_time_candidates(target: datetime) -> tuple[str, str, set[str]]:
    minute_val = (target.minute // 5) * 5
    hour_str = f"{target.hour:02d}"
    minute_str = f"{minute_val:02d}"
    h12 = target.hour % 12 or 12
    ampm = "AM" if target.hour < 12 else "PM"
    candidates = {
        f"{hour_str}:{minute_str}",
        f"{target.hour}:{minute_str}",
        f"{h12}:{minute_str} {ampm}",
        f"{h12}:{minute_str} {ampm.lower()}",
        f"{h12:02d}:{minute_str} {ampm}",
        f"{h12:02d}:{minute_str} {ampm.lower()}",
    }
    return hour_str, minute_str, candidates


def _time_text_matches(text: str, target: datetime) -> bool:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return False
    minute_val = (target.minute // 5) * 5
    m12 = re.search(r"\b(\d{1,2}):(\d{2})\s*([AP]M)\b", cleaned, re.IGNORECASE)
    if m12:
        hh = int(m12.group(1)) % 12
        if m12.group(3).upper() == "PM":
            hh += 12
        return (hh, int(m12.group(2))) == (target.hour, minute_val)
    m24 = re.search(r"\b(\d{1,2}):(\d{2})\b", cleaned)
    if m24:
        return (int(m24.group(1)), int(m24.group(2))) == (target.hour, minute_val)
    return False


def _is_schedule_button_text(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(k in low for k in _SCHEDULE_BTN_KEYWORDS)


def _is_immediate_post_button_text(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low or _is_schedule_button_text(low):
        return False
    return any(k in low for k in _IMMEDIATE_BTN_KEYWORDS)


def _compose_caption(title: str, description: str, tags: list[str]) -> str:
    parts: list[str] = []
    clean_title = (title or "").strip()
    clean_desc = (description or "").strip()
    if clean_title:
        parts.append(clean_title)
    if clean_desc and clean_desc != clean_title:
        parts.append(clean_desc)
    body = "\n".join(parts).strip()
    tag_tokens = [f"#{t.strip().lstrip('#')}" for t in tags if t and t.strip().lstrip("#")]
    if tag_tokens:
        existing_low = body.lower()
        missing = [tok for tok in tag_tokens if tok.lower() not in existing_low]
        if missing:
            body = (body + "\n" + " ".join(missing)).strip() if body else " ".join(missing)
    return body


class TikTokStudioUploader:
    """Uploads videos or photo carousels via TikTok Studio using patchright + Chrome."""

    def __init__(
        self,
        account_file: str | Path,
        *,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        video_file: Path | None = None,
        image_files: list[Path] | None = None,
        thumbnail: Path | None = None,
        publish_date: datetime | int = 0,
        proxy: str | None = None,
        headless: bool = True,
        result_file: Path | None = None,
    ) -> None:
        self.account_file = Path(account_file)
        self.title = title
        self.description = description
        self.tags = list(tags or [])
        self.video_file = Path(video_file) if video_file else None
        self.image_files = [Path(p) for p in (image_files or [])]
        self.thumbnail = Path(thumbnail) if thumbnail else None
        self.publish_date = publish_date
        self.proxy = proxy
        self.headless = headless
        self.result_file = Path(result_file) if result_file else None
        self.locator_base: Any = None

    async def _upload_media_files(self, page: Any, files: list[Path]) -> None:
        str_files = [str(f.resolve()) for f in files]
        file_input = self.locator_base.locator('input[type="file"]').first
        if await file_input.count() > 0:
            await file_input.set_input_files(str_files if len(str_files) > 1 else str_files[0])
            return
        upload_btn = self.locator_base.locator(
            'button:has-text("Select video"), button:has-text("Select media"), [data-e2e="select_video_button"]'
        ).first
        await upload_btn.wait_for(state="visible", timeout=20_000)
        async with page.expect_file_chooser(timeout=15_000) as fc_info:
            await upload_btn.click()
        fc = await fc_info.value
        await fc.set_files(str_files if len(str_files) > 1 else str_files[0])

    _OVERLAY_SELECTORS = (
        "#react-joyride-portal .react-joyride__overlay",
        ".react-joyride__overlay",
        "#react-joyride-portal [data-test-id='overlay']",
    )
    _OVERLAY_DISMISS_SELECTORS = (
        "#react-joyride-portal button:has-text('知道了')",
        "#react-joyride-portal button:has-text('Got it')",
        "#react-joyride-portal button:has-text('Skip')",
        "#react-joyride-portal button:has-text('跳过')",
        "#react-joyride-portal button[data-action='skip']",
        "#react-joyride-portal button[data-action='close']",
        "#react-joyride-portal button[data-action='primary']",
        "#react-joyride-portal [aria-label='Skip']",
        "#react-joyride-portal [aria-label='Close']",
        "#react-joyride-portal button:has-text('Close')",
        "#react-joyride-portal button:has-text('关闭')",
        "#react-joyride-portal button:has-text('Next')",
        "#react-joyride-portal button:has-text('下一步')",
        "[class*='react-joyride__tooltip'] button",
    )

    async def _is_overlay_visible(self, page: Any) -> bool:
        for sel in self._OVERLAY_SELECTORS:
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible(timeout=300):
                    return True
            except Exception:
                continue
        return False

    async def _dismiss_overlays(self, page: Any) -> None:
        """Dismiss TikTok Studio react-joyride onboarding overlays via normal buttons."""
        if not await self._is_overlay_visible(page):
            return
        tiktok_logger.info("检测到 TikTok Studio 新手引导遮罩，尝试正常关闭")
        for step in range(5):
            clicked = False
            for sel in self._OVERLAY_DISMISS_SELECTORS:
                try:
                    btn = page.locator(sel).first
                    if await btn.count() > 0 and await btn.is_visible(timeout=300):
                        await btn.click(timeout=3000)
                        clicked = True
                        tiktok_logger.info(f"已点击引导遮罩关闭按钮（第 {step + 1} 步）: {sel}")
                        break
                except Exception:
                    continue
            if not clicked:
                try:
                    await page.keyboard.press("Escape")
                    tiktok_logger.info(f"未命中引导按钮，已按 Escape 尝试关闭（第 {step + 1} 步）")
                except Exception:
                    pass
            # Wait briefly for overlay fade/unmount
            for _ in range(5):
                if not await self._is_overlay_visible(page):
                    tiktok_logger.info("TikTok Studio 新手引导遮罩已关闭")
                    return
                await page.wait_for_timeout(300)
        if await self._is_overlay_visible(page):
            raise RuntimeError(
                "TikTok Studio 页面被新手引导遮罩（react-joyride__overlay）阻塞且无法自动关闭，未能聚焦编辑框"
            )

    async def _fill_caption(self, page: Any) -> None:
        editor = self.locator_base.locator(
            'div.public-DraftEditor-content, [contenteditable="true"]'
        ).first
        await editor.wait_for(state="visible", timeout=30_000)
        await self._dismiss_overlays(page)
        await editor.click()
        await page.keyboard.press("Meta+A" if os.name == "posix" and os.uname().sysname == "Darwin" else "Control+A")
        await page.keyboard.press("Backspace")
        await page.wait_for_timeout(300)

        caption = _compose_caption(self.title, self.description, self.tags)
        lines = caption.split("\n")
        for idx, line in enumerate(lines):
            if line:
                await page.keyboard.insert_text(line)
            if idx < len(lines) - 1:
                await page.keyboard.press("Enter")
            await page.wait_for_timeout(80)

    _DIALOG_SELECTORS = (
        "div.common-modal-confirm-modal",
        "div.TUXModal",
        "[role='dialog'][data-state='open']",
        "[role='dialog'][aria-modal='true']",
        "div.cover-edit-panel:not(.hide-panel)",
    )
    _DIALOG_CLOSE_SELECTORS = (
        "button:has-text('放弃')",
        "button:has-text('Discard')",
        "button:has-text('暂不开启')",
        "button:has-text('以后再说')",
        "button:has-text('Not now')",
        "button:has-text('Got it')",
        "button:has-text('我知道了')",
        "button:has-text('Skip')",
        "button:has-text('跳过')",
        "button:has-text('取消')",
        "button:has-text('Cancel')",
        "button[aria-label='Close']",
        "button[aria-label='关闭']",
        ".TUXModal-closeButton",
    )

    async def _is_dialog_open(self, page: Any) -> bool:
        for sel in self._DIALOG_SELECTORS:
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible(timeout=300):
                    return True
            except Exception:
                continue
        return False

    async def _close_open_dialogs(self, page: Any) -> bool:
        """Close any open TikTok Studio modal dialogs so they cannot block the publish button."""
        if not await self._is_dialog_open(page):
            return True
        for attempt in range(4):
            clicked = False
            for d_sel in self._DIALOG_SELECTORS:
                dlg = page.locator(d_sel).first
                try:
                    if await dlg.count() == 0 or not await dlg.is_visible(timeout=300):
                        continue
                except Exception:
                    continue
                for btn_sel in self._DIALOG_CLOSE_SELECTORS:
                    try:
                        btn = dlg.locator(btn_sel).first
                        if await btn.count() > 0 and await btn.is_visible(timeout=300):
                            await btn.click(timeout=3000)
                            clicked = True
                            tiktok_logger.info(f"已点击弹窗关闭按钮（第 {attempt + 1} 次）: {btn_sel}")
                            break
                    except Exception:
                        continue
                if clicked:
                    break
            if not clicked:
                try:
                    await page.keyboard.press("Escape")
                    tiktok_logger.info(f"未命中弹窗关闭按钮，已按 Escape 尝试关闭（第 {attempt + 1} 次）")
                except Exception:
                    pass
            for _ in range(5):
                if not await self._is_dialog_open(page):
                    return True
                await page.wait_for_timeout(300)
        return not await self._is_dialog_open(page)

    async def _upload_thumbnail(self, page: Any) -> None:
        if not self.thumbnail or not self.thumbnail.is_file():
            return
        try:
            cover = self.locator_base.locator(
                ".cover-container, button:has-text('编辑封面'), button:has-text('Edit cover')"
            ).first
            if await cover.count() == 0:
                return
            await cover.click(timeout=5_000)
            dlg = page.locator(
                "[role='dialog'][data-state='open'], "
                "[role='dialog'][aria-modal='true'], "
                "div.cover-edit-panel:not(.hide-panel)"
            ).first
            try:
                await dlg.wait_for(state="visible", timeout=5_000)
            except Exception:
                pass

            # Wait up to 10s for Edit cover spinner to finish and an upload control/input to appear.
            img_input = dlg.locator('input[type="file"][accept*="image"]').first
            if await img_input.count() == 0:
                img_input = self.locator_base.locator('input[type="file"][accept*="image"]').first

            uploaded = False
            if await img_input.count() > 0:
                await img_input.set_input_files(str(self.thumbnail.resolve()))
                uploaded = True
            else:
                upload_ctrl = None
                ctrl_deadline = asyncio.get_running_loop().time() + 10.0
                while upload_ctrl is None and asyncio.get_running_loop().time() < ctrl_deadline:
                    for cand in (
                        dlg.get_by_text("Upload cover", exact=True).first,
                        dlg.get_by_text("上传封面", exact=True).first,
                        dlg.locator("button:has-text('Upload cover'), button:has-text('上传封面')").first,
                    ):
                        try:
                            if await cand.count() > 0 and await cand.is_visible(timeout=200):
                                upload_ctrl = cand
                                break
                        except Exception:
                            continue
                    if upload_ctrl is None:
                        check_in = dlg.locator('input[type="file"][accept*="image"]').first
                        try:
                            if await check_in.count() > 0:
                                img_input = check_in
                                break
                        except Exception:
                            pass
                        await page.wait_for_timeout(400)

                if await img_input.count() > 0:
                    await img_input.set_input_files(str(self.thumbnail.resolve()))
                    uploaded = True
                elif upload_ctrl is not None:
                    await upload_ctrl.click(timeout=5_000)
                    await page.wait_for_timeout(500)
                    for _ in range(8):
                        cand_in = dlg.locator('input[type="file"][accept*="image"]').first
                        if await cand_in.count() == 0:
                            cand_in = self.locator_base.locator('input[type="file"][accept*="image"]').first
                        if await cand_in.count() > 0:
                            await cand_in.set_input_files(str(self.thumbnail.resolve()))
                            uploaded = True
                            break
                        await page.wait_for_timeout(500)

                if not uploaded:
                    area = self.locator_base.locator(".upload-image-upload-area").first
                    if await area.count() == 0:
                        tiktok_logger.warning("未找到 TikTok 封面上传控件，跳过自定义封面并关闭弹窗")
                        return
                    async with page.expect_file_chooser(timeout=10_000) as fc_info:
                        await area.click()
                    fc = await fc_info.value
                    await fc.set_files(str(self.thumbnail.resolve()))

            dlg = page.locator(
                "[role='dialog'][data-state='open'], "
                "[role='dialog'][aria-modal='true'], "
                "div.cover-edit-panel:not(.hide-panel)"
            ).first
            saved = False
            save_sels = (
                "button:has-text('保存')",
                "button:has-text('Save')",
                "button:has-text('确认')",
                "button:has-text('Confirm')",
            )
            save_deadline = asyncio.get_running_loop().time() + 10.0
            while not saved and asyncio.get_running_loop().time() < save_deadline:
                for save_sel in save_sels:
                    btn = dlg.locator(save_sel).first
                    try:
                        if await btn.count() > 0 and await btn.is_visible(timeout=500):
                            disabled_attr = await btn.get_attribute("disabled")
                            aria_disabled = await btn.get_attribute("aria-disabled")
                            is_dis = False
                            if hasattr(btn, "is_disabled"):
                                is_dis = bool(await btn.is_disabled())
                            if not is_dis and disabled_attr is None and str(aria_disabled or "").lower() != "true":
                                await btn.click(timeout=5_000)
                                saved = True
                                tiktok_logger.info(f"已点击 TikTok 封面保存按钮: {save_sel}")
                                break
                    except Exception:
                        continue
                if not saved:
                    await page.wait_for_timeout(400)
            if not saved:
                # Fallback to role-based lookup inside dialog/panel
                try:
                    role_btn = dlg.get_by_role("button", name=re.compile(r"^(保存|Save|确认|Confirm)$")).first
                    await role_btn.wait_for(state="visible", timeout=5_000)
                    await role_btn.click(timeout=5_000)
                    saved = True
                    tiktok_logger.info("已点击 TikTok 封面保存按钮（role 匹配）")
                except Exception:
                    tiktok_logger.warning("未找到 TikTok 封面保存/确认按钮，准备关闭封面弹窗")
            for _ in range(24):
                if not await self._is_dialog_open(page):
                    break
                await page.wait_for_timeout(500)
            if saved:
                tiktok_logger.info("TikTok 自定义封面处理完成")
        except Exception as exc:
            tiktok_logger.warning(f"TikTok 封面上传跳过: {exc}")
        finally:
            if await self._is_dialog_open(page):
                closed = await self._close_open_dialogs(page)
                if not closed:
                    tiktok_logger.warning("TikTok 封面弹窗未能自动关闭")

    async def _safe_wait(self, page: Any, ms: int) -> None:
        if hasattr(page, "wait_for_timeout"):
            try:
                await page.wait_for_timeout(ms)
            except Exception:
                pass

    async def _safe_scroll(self, loc: Any) -> None:
        if hasattr(loc, "scroll_into_view_if_needed"):
            try:
                await loc.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass

    async def _read_control_text(self, loc: Any) -> str:
        parts: list[str] = []
        if hasattr(loc, "inner_text"):
            try:
                txt = (await loc.inner_text(timeout=800) or "").strip()
            except TypeError:
                try:
                    txt = (await loc.inner_text() or "").strip()
                except Exception:
                    txt = ""
            except Exception:
                txt = ""
            if txt:
                parts.append(txt)
        if not parts and hasattr(loc, "input_value"):
            try:
                val = (await loc.input_value(timeout=500) or "").strip()
                if val:
                    parts.append(val)
            except Exception:
                pass
        if not parts and hasattr(loc, "locator"):
            try:
                inp = loc.locator("input").first
                if await inp.count() > 0 and hasattr(inp, "input_value"):
                    val = (await inp.input_value(timeout=500) or "").strip()
                    if val:
                        parts.append(val)
            except Exception:
                pass
        return re.sub(r"\s+", " ", " ".join(parts)).strip()

    def _schedule_scopes(self, page: Any) -> list[Any]:
        scopes: list[Any] = []
        if self.locator_base is not None:
            scopes.append(self.locator_base)
        if page is not None and page is not self.locator_base:
            scopes.append(page)
        return scopes

    async def _activate_schedule_radio(self, page: Any) -> None:
        from utils.selector_registry import get_selectors

        radio_sels = get_selectors(
            "tiktok",
            "schedule_radio_selectors",
            (
                'input[type="radio"][value="schedule"]',
                '[role="radio"]:has-text("预约发布")',
                '[role="radio"]:has-text("定时发布")',
                '[role="radio"]:has-text("排程")',
                '[role="radio"]:has-text("Schedule")',
                'label:has-text("预约发布")',
                'label:has-text("定时发布")',
                'label:has-text("排程")',
                'label:has-text("Schedule")',
            ),
        )
        label_re = re.compile(r"^(Schedule|预约发布|預約發佈|排程發佈|排定發佈|定时发布)$", re.IGNORECASE)
        clicked = False

        for scope in self._schedule_scopes(page):
            candidates: list[Any] = []
            for sel in radio_sels:
                if hasattr(scope, "locator"):
                    candidates.append(scope.locator(sel).first)
            if hasattr(scope, "get_by_label"):
                candidates.append(scope.get_by_label(label_re))
                candidates.append(scope.get_by_label("Schedule"))
            for cand in candidates:
                try:
                    if await cand.count() == 0:
                        continue
                    target = cand.first if hasattr(cand, "first") else cand
                    if hasattr(target, "is_visible"):
                        try:
                            if not await target.is_visible(timeout=500):
                                continue
                        except Exception:
                            pass
                    await self._safe_scroll(target)
                    try:
                        await target.click(timeout=5000)
                    except Exception:
                        await target.click(force=True)
                    clicked = True
                    break
                except Exception:
                    continue
            if clicked:
                break

        if not clicked:
            raise RuntimeError("未找到 TikTok Studio「预约发布 / Schedule」选项，无法设置定时排期")

        await self._safe_wait(page, 400)
        allow_sels = get_selectors(
            "tiktok",
            "schedule_allow_buttons",
            (
                "div.TUXButton-content >> text=Allow",
                'button:has-text("Allow")',
                'button:has-text("允许")',
                'button:has-text("同意")',
            ),
        )
        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "locator"):
                continue
            for sel in allow_sels:
                try:
                    btn = scope.locator(sel).first
                    if await btn.count() > 0:
                        if hasattr(btn, "is_visible"):
                            try:
                                if not await btn.is_visible(timeout=300):
                                    continue
                            except Exception:
                                pass
                        await btn.click(timeout=3000)
                        await self._safe_wait(page, 300)
                        return
                except Exception:
                    continue

    async def _find_schedule_triggers(self, page: Any) -> tuple[Any, Any, str]:
        container_sels = (
            "div.scheduled-picker",
            '[class*="scheduled-picker"]',
            '[class*="schedule-picker"]',
            '[class*="SchedulePicker"]',
            'div:has(> :text("何时发布"))',
            'div:has(> :text("When to post"))',
        )
        trigger_sels = (
            "div.TUXInputBox",
            '[role="combobox"]',
            "button",
            'div[class*="Select"]',
            "input",
        )
        date_trigger: Any = None
        time_trigger: Any = None
        timezone_text = ""

        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "locator"):
                continue
            for c_sel in container_sels:
                try:
                    container = scope.locator(c_sel).first
                    if await container.count() == 0:
                        continue
                except Exception:
                    continue
                for t_sel in trigger_sels:
                    try:
                        items = container.locator(t_sel)
                        cnt = await items.count()
                    except Exception:
                        continue
                    if cnt == 0:
                        continue
                    for idx in range(cnt):
                        el = items.nth(idx)
                        try:
                            if hasattr(el, "is_visible") and not await el.is_visible(timeout=200):
                                continue
                        except Exception:
                            pass
                        txt = await self._read_control_text(el)
                        kind = _classify_schedule_trigger_text(txt)
                        if kind == "date" and date_trigger is None:
                            date_trigger = el
                        elif kind == "time" and time_trigger is None:
                            time_trigger = el
                        elif kind == "timezone" and not timezone_text:
                            timezone_text = txt
                    if date_trigger is not None and time_trigger is not None:
                        return date_trigger, time_trigger, timezone_text

            # Legacy fallback for classic [time, date] DOM or empty-text mocks
            try:
                legacy_boxes = scope.locator("div.scheduled-picker").locator("div.TUXInputBox")
                if await legacy_boxes.count() >= 2:
                    if date_trigger is None:
                        date_trigger = legacy_boxes.nth(1)
                    if time_trigger is None:
                        time_trigger = legacy_boxes.nth(0)
                    return date_trigger, time_trigger, timezone_text
            except Exception:
                continue

        if date_trigger is None or time_trigger is None:
            raise RuntimeError("未找到 TikTok Studio 预约发布的日期/时间选择控件")
        return date_trigger, time_trigger, timezone_text

    async def _select_schedule_date(self, page: Any, date_trigger: Any, publish_date: datetime) -> None:
        initial_text = await self._read_control_text(date_trigger)
        await self._safe_scroll(date_trigger)
        await date_trigger.click()
        await self._safe_wait(page, 300)

        cal_wrapper_sels = (
            "div.calendar-wrapper",
            '[class*="calendar-wrapper"]',
            '[class*="CalendarWrapper"]',
            ".TUXPopover-popover:has(span.day)",
            '[role="dialog"]:has([role="gridcell"])',
        )
        cal_scope: Any = None
        cal_wrapper: Any = None
        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "locator"):
                continue
            for sel in cal_wrapper_sels:
                try:
                    w = scope.locator(sel).first
                    if await w.count() > 0:
                        if hasattr(w, "is_visible"):
                            try:
                                if not await w.is_visible(timeout=300):
                                    continue
                            except Exception:
                                pass
                        cal_scope = scope
                        cal_wrapper = w
                        break
                except Exception:
                    continue
            if cal_wrapper is not None:
                break

        if cal_wrapper is not None and cal_scope is not None:
            target_ym = (publish_date.year, publish_date.month)
            for _ in range(12):
                cal_title = ""
                for title_sel in (
                    "span.month-title",
                    '[class*="month-title"]',
                    '[class*="calendar-header"]',
                    '[class*="CalendarHeader"]',
                ):
                    try:
                        t_loc = cal_wrapper.locator(title_sel).first
                        if await t_loc.count() == 0:
                            t_loc = cal_scope.locator(f"div.calendar-wrapper {title_sel}").first
                        if await t_loc.count() > 0:
                            cal_title = (await self._read_control_text(t_loc)).strip()
                            if cal_title:
                                break
                    except Exception:
                        continue
                year_el = cal_wrapper.locator("span.year-title, [class*='year-title']")
                try:
                    if await year_el.count() > 0:
                        year_txt = (await self._read_control_text(year_el.first)).strip()
                        if year_txt and year_txt not in cal_title and re.search(r"\d{4}", year_txt):
                            cal_title = f"{cal_title} {year_txt}".strip()
                except Exception:
                    pass
                if not cal_title:
                    for fb_sel in (
                        '[class*="month"]',
                        '[class*="Month"]',
                        '[class*="header"]',
                        '[class*="Header"]',
                        '[aria-live]',
                    ):
                        try:
                            fb_locs = cal_wrapper.locator(fb_sel)
                            fb_cnt = min(await fb_locs.count(), 4)
                        except Exception:
                            continue
                        for fb_i in range(fb_cnt):
                            cand_txt = (await self._read_control_text(fb_locs.nth(fb_i))).strip()
                            if not cand_txt:
                                continue
                            header_part = re.split(
                                r"(?:周[日一二三四五六]|星期[日一二三四五六]|\b(?:Sun|Mon|Tue|Wed|Thu|Fri|Sat)\b)",
                                cand_txt,
                                maxsplit=1,
                                flags=re.IGNORECASE,
                            )[0].strip()
                            if header_part:
                                try:
                                    _parse_tiktok_calendar_ym(header_part, publish_date.year)
                                    cal_title = header_part
                                    break
                                except RuntimeError:
                                    continue
                        if cal_title:
                            break
                if not cal_title:
                    wrapper_txt = (await self._read_control_text(cal_wrapper)).strip()
                    if wrapper_txt:
                        header_part = re.split(
                            r"(?:周[日一二三四五六]|星期[日一二三四五六]|\b(?:Sun|Mon|Tue|Wed|Thu|Fri|Sat)\b)",
                            wrapper_txt,
                            maxsplit=1,
                            flags=re.IGNORECASE,
                        )[0].strip()
                        if header_part:
                            cal_title = header_part
                cur_y, cur_m = _parse_tiktok_calendar_ym(cal_title, publish_date.year)
                if not _has_explicit_year_in_calendar_title(cal_title):
                    diff = (publish_date.month - cur_m + 6) % 12 - 6
                else:
                    diff = (target_ym[0] * 12 + target_ym[1]) - (cur_y * 12 + cur_m)
                if diff == 0:
                    break
                moved = False
                arrows = cal_wrapper.locator("span.arrow")
                try:
                    if await arrows.count() >= 2:
                        arrow_idx = -1 if diff > 0 else 0
                        await arrows.nth(arrow_idx).click()
                        moved = True
                except Exception:
                    pass
                if not moved:
                    nav_sels = (
                        (
                            'button[aria-label*="Next"]',
                            'button[aria-label*="下一"]',
                            'button[class*="next"]',
                        )
                        if diff > 0
                        else (
                            'button[aria-label*="Prev"]',
                            'button[aria-label*="上一"]',
                            'button[class*="prev"]',
                        )
                    )
                    for n_sel in nav_sels:
                        try:
                            n_btn = cal_wrapper.locator(n_sel).first
                            if await n_btn.count() > 0:
                                await n_btn.click()
                                moved = True
                                break
                        except Exception:
                            continue
                if not moved:
                    raise RuntimeError(
                        f"TikTok 排期日历无法翻页到达目标月份 {publish_date.strftime('%Y-%m')}"
                    )
                await self._safe_wait(page, 200)
            else:
                raise RuntimeError(
                    f"TikTok 排期日历未能在 12 次翻页内到达目标月份 {publish_date.strftime('%Y-%m')}"
                )

            day_selected = False
            for day_sel in (
                "span.day.valid",
                '[role="gridcell"]:not([aria-disabled="true"])',
                'button[class*="day"]:not([disabled])',
            ):
                try:
                    days = cal_wrapper.locator(day_sel)
                    cnt = await days.count()
                except Exception:
                    continue
                for i in range(cnt):
                    el = days.nth(i)
                    if (await self._read_control_text(el)) == str(publish_date.day):
                        await el.click()
                        day_selected = True
                        break
                if day_selected:
                    break
            if not day_selected:
                raise RuntimeError(
                    f"TikTok 排期日历中未找到可选日期 {publish_date.strftime('%Y-%m-%d')}，已中止提交"
                )
            return

        # Dropdown option list mode
        option_sels = (
            '[role="listbox"] [role="option"]',
            '[role="menuitem"]',
            '.TUXPopover-popover [role="option"]',
            '[data-floating-ui-portal] [role="option"]',
        )
        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "locator"):
                continue
            for o_sel in option_sels:
                try:
                    opts = scope.locator(o_sel)
                    cnt = await opts.count()
                except Exception:
                    continue
                for i in range(cnt):
                    el = opts.nth(i)
                    txt = await self._read_control_text(el)
                    if _date_text_matches(txt, publish_date):
                        await self._safe_scroll(el)
                        await el.click()
                        return

        if initial_text and _date_text_matches(initial_text, publish_date):
            tiktok_logger.info(f"TikTok 预约日期已处于目标值: {initial_text}")
            return
        raise RuntimeError(
            f"未找到 TikTok 预约日期选项 {publish_date.strftime('%Y-%m-%d')}，已中止提交"
        )

    async def _select_schedule_time(self, page: Any, time_trigger: Any, publish_date: datetime) -> None:
        initial_text = await self._read_control_text(time_trigger)
        await self._safe_scroll(time_trigger)
        await time_trigger.click()
        hour_str, minute_str, single_candidates = _format_tiktok_time_candidates(publish_date)
        lower_candidates = {c.lower() for c in single_candidates}
        await self._safe_wait(page, 400)

        # Two-column timepicker mode
        left_sels = ("span.tiktok-timepicker-left", '[class*="timepicker-left"]')
        right_sels = ("span.tiktok-timepicker-right", '[class*="timepicker-right"]')
        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "locator"):
                continue
            for l_sel, r_sel in zip(left_sels, right_sels):
                try:
                    left_all = scope.locator(l_sel)
                    right_all = scope.locator(r_sel)
                    l_cnt = await left_all.count()
                    r_cnt = await right_all.count()
                except Exception:
                    continue
                if l_cnt > 0 and r_cnt > 0:
                    hour_el = None
                    for i in range(l_cnt):
                        cand = left_all.nth(i)
                        if (await self._read_control_text(cand)) == hour_str:
                            hour_el = cand
                            break
                    if hour_el is None:
                        hour_el = scope.locator(f"{l_sel}:has-text('{hour_str}')").first
                    await self._safe_scroll(hour_el)
                    await hour_el.click()
                    await self._safe_wait(page, 300)

                    min_el = None
                    for i in range(r_cnt):
                        cand = right_all.nth(i)
                        if (await self._read_control_text(cand)) == minute_str:
                            min_el = cand
                            break
                    if min_el is None:
                        min_el = scope.locator(f"{r_sel}:has-text('{minute_str}')").first
                    await self._safe_scroll(min_el)
                    await min_el.click()
                    return

        # Single-list time dropdown mode
        option_sels = (
            '[role="listbox"] [role="option"]',
            '[role="menuitem"]',
            '.TUXPopover-popover [role="option"]',
            '[data-floating-ui-portal] [role="option"]',
        )
        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "locator"):
                continue
            for o_sel in option_sels:
                try:
                    opts = scope.locator(o_sel)
                    cnt = await opts.count()
                except Exception:
                    continue
                for i in range(cnt):
                    el = opts.nth(i)
                    txt = re.sub(r"\s+", " ", (await self._read_control_text(el)).strip()).lower()
                    if txt in lower_candidates:
                        await self._safe_scroll(el)
                        await el.click()
                        return

        # New TikTok Studio two-column wheel timepicker fallback (no legacy tiktok-timepicker-* classes)
        mark_js = """
        ([hourStr, minStr]) => {
            document.querySelectorAll('[data-sadou-tk-hour],[data-sadou-tk-minute]').forEach((el) => {
                el.removeAttribute('data-sadou-tk-hour');
                el.removeAttribute('data-sadou-tk-minute');
            });
            const isLeafNum = (el) => {
                if (el.children.length > 0) return false;
                const t = (el.textContent || '').trim();
                return /^\\d{2}$/.test(t);
            };
            const isVisibleContainer = (el) => {
                const r = el.getBoundingClientRect();
                if (r.width < 80 || r.height < 80) return false;
                const st = window.getComputedStyle(el);
                return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0;
            };
            const popovers = Array.from(document.querySelectorAll('[role="dialog"], .TUXPopover-popover, [data-floating-ui-portal], div'))
                .filter((el) => {
                    if (!isVisibleContainer(el)) return false;
                    const txt = (el.textContent || '');
                    if (!txt.includes(':')) return false;
                    const digitLeaves = Array.from(el.querySelectorAll('*')).filter(isLeafNum);
                    return digitLeaves.length >= 16 && digitLeaves.length <= 80;
                })
                .sort((a, b) => {
                    const ra = a.getBoundingClientRect();
                    const rb = b.getBoundingClientRect();
                    return (ra.width * ra.height) - (rb.width * rb.height);
                });
            const diags = [];
            for (const pop of popovers) {
                const leaves = Array.from(pop.querySelectorAll('*')).filter(isLeafNum);
                const colonEl = Array.from(pop.querySelectorAll('*')).find(
                    (el) => el.children.length === 0 && (el.textContent || '').trim() === ':'
                );
                const popRect = pop.getBoundingClientRect();
                const splitX = colonEl
                    ? (colonEl.getBoundingClientRect().left + colonEl.getBoundingClientRect().right) / 2
                    : (popRect.left + popRect.right) / 2;
                const leftItems = [];
                const rightItems = [];
                for (const el of leaves) {
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 && r.height === 0) continue;
                    const cx = (r.left + r.right) / 2;
                    if (cx < splitX) leftItems.push(el);
                    else if (cx > splitX) rightItems.push(el);
                }
                const leftTexts = new Set(leftItems.map((e) => (e.textContent || '').trim()));
                const rightTexts = new Set(rightItems.map((e) => (e.textContent || '').trim()));
                diags.push({
                    tag: pop.tagName,
                    cls: (pop.className || '').toString().slice(0, 40),
                    leaves: leaves.length,
                    hasColon: Boolean(colonEl),
                    left: leftTexts.size,
                    right: rightTexts.size,
                });
                if (leftTexts.size < 12 || rightTexts.size < 6) continue;
                const hEl = leftItems.find((e) => (e.textContent || '').trim() === hourStr);
                const mEl = rightItems.find((e) => (e.textContent || '').trim() === minStr);
                if (!hEl || !mEl) continue;
                hEl.setAttribute('data-sadou-tk-hour', '1');
                mEl.setAttribute('data-sadou-tk-minute', '1');
                return { ok: true, leftCount: leftTexts.size, rightCount: rightTexts.size };
            }
            return { ok: false, popCount: popovers.length, diags: diags.slice(0, 5) };
        }
        """
        clear_js = """
        () => {
            document.querySelectorAll('[data-sadou-tk-hour],[data-sadou-tk-minute]').forEach((el) => {
                el.removeAttribute('data-sadou-tk-hour');
                el.removeAttribute('data-sadou-tk-minute');
            });
        }
        """
        for scope in self._schedule_scopes(page):
            if not hasattr(scope, "evaluate") or not hasattr(scope, "locator"):
                continue
            try:
                mark_res = await scope.evaluate(mark_js, [hour_str, minute_str])
            except Exception:
                continue
            if isinstance(mark_res, dict) and mark_res.get("ok"):
                try:
                    hour_loc = scope.locator('[data-sadou-tk-hour="1"]').first
                    min_loc = scope.locator('[data-sadou-tk-minute="1"]').first
                    if await hour_loc.count() > 0 and await min_loc.count() > 0:
                        try:
                            await hour_loc.evaluate(
                                "(el) => el.scrollIntoView({block: 'center', inline: 'nearest'})"
                            )
                        except Exception:
                            pass
                        await self._safe_wait(page, 150)
                        await hour_loc.click(timeout=5000)
                        await self._safe_wait(page, 300)
                        try:
                            await min_loc.evaluate(
                                "(el) => el.scrollIntoView({block: 'center', inline: 'nearest'})"
                            )
                        except Exception:
                            pass
                        await self._safe_wait(page, 150)
                        await min_loc.click(timeout=5000)
                        await self._safe_wait(page, 300)
                        return
                finally:
                    try:
                        await scope.evaluate(clear_js)
                    except Exception:
                        pass
            else:
                tiktok_logger.warning(f"TikTok 双列时间滚轮兜底未命中: {mark_res}")

        if initial_text and _time_text_matches(initial_text, publish_date):
            tiktok_logger.info(f"TikTok 预约时间已处于目标值: {initial_text}")
            return
        raise RuntimeError(
            f"未找到 TikTok 预约时间选项 {hour_str}:{minute_str}，已中止提交"
        )

    async def _set_schedule_time(self, page: Any, publish_date: datetime) -> None:
        await self._dismiss_overlays(page)
        await self._activate_schedule_radio(page)
        date_trigger, time_trigger, timezone_text = await self._find_schedule_triggers(page)
        if timezone_text:
            tiktok_logger.info(f"TikTok 预约发布时区: {timezone_text}")

        await self._select_schedule_date(page, date_trigger, publish_date)
        await self._safe_wait(page, 250)
        await self._select_schedule_time(page, time_trigger, publish_date)
        await self._safe_wait(page, 250)

        # Read-back verification (only when trigger exposes readable text)
        hour_str, minute_str, _ = _format_tiktok_time_candidates(publish_date)
        date_text = await self._read_control_text(date_trigger)
        if date_text and not _date_text_matches(date_text, publish_date):
            raise RuntimeError(
                f"TikTok 预约日期回读校验失败：页面显示 {date_text!r}，预期 {publish_date.strftime('%Y-%m-%d')}"
            )
        time_text = await self._read_control_text(time_trigger)
        if time_text and not _time_text_matches(time_text, publish_date):
            raise RuntimeError(
                f"TikTok 预约时间回读校验失败：页面显示 {time_text!r}，预期 {hour_str}:{minute_str}"
            )
        tiktok_logger.info(
            f"TikTok 预约发布时间设置并校验完成: {publish_date.strftime('%Y-%m-%d')} {hour_str}:{minute_str}"
        )

    async def _wait_for_upload_ready(self, page: Any, timeout_seconds: int = 300) -> None:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            post_btn = self.locator_base.locator(
                'button[data-e2e="post_video_button"], '
                'div.button-group > button:has-text("Post"), '
                'div.button-group > button:has-text("Schedule"), '
                'div.button-group > button:has-text("发布"), '
                'div.button-group > button:has-text("预约发布")'
            ).first
            if await post_btn.count() > 0:
                disabled = await post_btn.get_attribute("disabled")
                aria_disabled = await post_btn.get_attribute("aria-disabled")
                if disabled is None and aria_disabled != "true":
                    return
            select_retry = self.locator_base.locator('button[aria-label="Select file"]')
            if await select_retry.count() > 0 and self.video_file:
                await self._upload_media_files(page, [self.video_file])
            await asyncio.sleep(2.0)
        raise TimeoutError("TikTok media upload did not finish within timeout")

    _CONFIRM_MODAL_SELECTORS = (
        "div.common-modal-confirm-modal",
        "[role='dialog'][data-state='open']",
        "[role='dialog'][aria-modal='true']",
        "div.TUXModal",
    )
    _CONFIRM_POST_BTN_SELECTORS = (
        "button:has-text('Post now')",
        "button:has-text('立即发布')",
        "button:has-text('Continue to post')",
        "button:has-text('继续发布')",
    )
    _CONFIRM_CANCEL_BTN_SELECTORS = (
        "button:has-text('Cancel')",
        "button:has-text('取消')",
    )

    async def _inspect_content_checks(self, page: Any) -> str:
        """Return TikTok Studio music copyright check state: checking | passed | issue | absent.

        Note: TikTok's 10-minute 'Content check lite' / '内容快速检查' is intentionally
        NOT treated as a blocking check because real publishing allows continuing while it runs.
        """
        if not hasattr(page, "evaluate"):
            return "absent"
        try:
            text = await page.evaluate(
                "() => (document.body && document.body.innerText) ? document.body.innerText : ''"
            )
        except Exception:
            return "absent"
        if not isinstance(text, str) or not text:
            return "absent"

        # Check explicit violation notices first (excluding '未发现问题')
        cleaned = text.replace("未发现问题", "")
        issue_markers = (
            "版权问题",
            "Copyright infringement",
            "Issues found",
            "发现问题",
        )
        if any(m in cleaned for m in issue_markers):
            return "issue"

        # Ignore the 10-minute Content Check Lite section when evaluating whether we should wait
        music_checking = False
        has_lite_ten_min = (
            "此过程大约需要 10 分钟" in text
            or "此过程大约需要10分钟" in text
            or "may take around 10 minutes" in text.lower()
            or "content check lite" in text.lower()
        )
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            if any(skip in s for skip in ("此过程大约需要", "10 分钟", "10分钟", "10 minutes", "内容快速检查", "Content check lite")):
                continue
            if any(m in s for m in ("正在检查", "检查中", "Running a copyright check", "Checks will begin", "Checking your video", "Checking...")):
                music_checking = True
                break
        if music_checking:
            return "checking"

        passed_markers = (
            "未发现问题",
            "No issues found",
            "Checks passed",
        )
        if any(m in text for m in passed_markers):
            return "passed"
        if has_lite_ten_min:
            return "absent"
        return "absent"

    async def _wait_for_content_checks(self, page: Any, timeout_seconds: float = 15.0) -> str:
        """Wait briefly (<=15s) for TikTok music copyright check before clicking publish."""
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        logged_wait = False
        while True:
            state = await self._inspect_content_checks(page)
            if state == "issue":
                raise RuntimeError("TikTok 版权或内容检查发现问题，已在点击发布前中止")
            if state != "checking":
                if logged_wait:
                    tiktok_logger.info(f"TikTok 版权检查结束，状态: {state}")
                return state
            if not logged_wait:
                tiktok_logger.info("等待 TikTok 音乐版权检查完成...")
                logged_wait = True
            if asyncio.get_running_loop().time() >= deadline:
                tiktok_logger.warning(f"TikTok 音乐版权检查等待超过 {timeout_seconds}s，继续提交发布")
                return "checking"
            await page.wait_for_timeout(1500)

    async def _find_confirm_modal(self, page: Any):
        scopes = [self.locator_base, page] if self.locator_base is not None and self.locator_base is not page else [page]
        for scope in scopes:
            for m_sel in self._CONFIRM_MODAL_SELECTORS:
                try:
                    modal = scope.locator(m_sel).first
                    if await modal.count() == 0 or not await modal.is_visible(timeout=200):
                        continue
                except Exception:
                    continue
                for b_sel in self._CONFIRM_POST_BTN_SELECTORS:
                    try:
                        btn = modal.locator(b_sel).first
                        if await btn.count() > 0 and await btn.is_visible(timeout=200):
                            return modal, btn, b_sel
                    except Exception:
                        continue
        return None, None, None

    async def _await_publish_confirmation(
        self,
        page: Any,
        post_btn: Any,
        *,
        timeout_seconds: float = 30.0,
    ) -> None:
        """Wait for /tiktokstudio/content redirect or explicit success text, handling English/Chinese confirm modals."""
        del post_btn
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        confirm_clicks = 0
        success_markers = (
            "Your video is being uploaded",
            "Your video has been uploaded",
            "Your video has been scheduled",
            "Video scheduled",
            "Your post has been scheduled",
            "Manage your posts",
            "您的视频已发布",
            "视频已发布",
            "已预约发布",
            "视频已预约",
            "预约发布成功",
            "定时发布成功",
            "管理你的作品",
        )
        while True:
            cur_url = str(getattr(page, "url", "") or "")
            if "/tiktokstudio/content" in cur_url:
                return

            if hasattr(page, "evaluate"):
                try:
                    body_text = await page.evaluate(
                        "() => (document.body && document.body.innerText) ? document.body.innerText : ''"
                    )
                    if isinstance(body_text, str) and any(m in body_text for m in success_markers):
                        tiktok_logger.info("检测到 TikTok 发布成功提示文案")
                        return
                except Exception:
                    pass

            if is_manual_publish():
                # 手动发布时，二次确认弹窗也由用户自己点。
                modal, confirm_btn, confirm_sel = None, None, None
            else:
                modal, confirm_btn, confirm_sel = await self._find_confirm_modal(page)
            if modal is not None and confirm_btn is not None:
                if isinstance(self.publish_date, datetime):
                    raise RuntimeError(
                        "TikTok scheduled publish confirmation modal appeared; refusing to click Post now / 立即发布 for a scheduled job"
                    )
                if confirm_clicks >= 2:
                    raise RuntimeError(
                        "TikTok 二次发布确认弹窗多次点击后仍未跳转，请在创作者后台确认"
                    )
                confirm_clicks += 1
                tiktok_logger.info(
                    f"检测到 TikTok 二次发布确认弹窗（第 {confirm_clicks} 次），点击确认: {confirm_sel}"
                )
                await confirm_btn.click(timeout=5000)
                deadline = asyncio.get_running_loop().time() + timeout_seconds
                await page.wait_for_timeout(500)
                continue

            if asyncio.get_running_loop().time() >= deadline:
                if isinstance(self.publish_date, datetime):
                    raise RuntimeError(
                        "TikTok scheduled publish confirmation timeout; refusing to click Post now for a scheduled job"
                    )
                raise RuntimeError("TikTok publish confirmation timeout; check creator studio before retrying")
            await page.wait_for_timeout(500)

    async def _extract_latest_video(self) -> tuple[str | None, str | None]:
        # Scheduled videos do not appear as the top published row; avoid misattributing an older post.
        if isinstance(self.publish_date, datetime):
            return None, None
        expected = re.sub(r"\s+", " ", (self.title or self.description or "").strip()).lower()
        if not expected:
            return None, None
        try:
            table = self.locator_base.locator('div[data-tt="components_PostTable_Container"]')
            if await table.count() == 0:
                return None, None
            cell = table.locator('div[data-tt="components_PostInfoCell_Container"]').first
            if await cell.count() == 0:
                return None, None
            cell_text = re.sub(r"\s+", " ", (await cell.inner_text() or "").strip()).lower()
            probe = expected[:24]
            if not cell_text or (probe not in cell_text and cell_text[:24] not in expected):
                return None, None
            link = cell.locator("a").first
            href = await link.get_attribute("href")
            if not href:
                return None, None
            m = re.search(r"video/(\d+)", href)
            vid = m.group(1) if m else None
            url = href if href.startswith("http") else f"https://www.tiktok.com{href}"
            return vid, url
        except Exception:
            return None, None

    async def _run(self, playwright: Playwright) -> dict[str, Any]:
        files = [self.video_file] if self.video_file else list(self.image_files)
        if not files:
            raise ValueError("TikTok upload requires a video file or at least one image file")

        browser = await playwright.chromium.launch(**_launch_kwargs(headless=self.headless, proxy=self.proxy))
        try:
            context = await browser.new_context(storage_state=str(self.account_file))
            page = await context.new_page()
            page.set_default_timeout(30_000)

            emit_sau_event("progress", percent=20, phase="navigating")
            await page.goto(TIKTOK_UPLOAD_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(2000)
            if "/login" in page.url.lower() or not await _has_auth_cookies(context):
                raise RuntimeError("TikTok cookie is missing or expired, please login again")

            self.locator_base = await _choose_base_locator(page)
            emit_sau_event("progress", percent=35, phase="uploading")
            await self._upload_media_files(page, files)

            emit_sau_event("progress", percent=60, phase="filling_metadata")
            await self._fill_caption(page)
            await self._wait_for_upload_ready(page)

            if self.video_file and self.thumbnail:
                await self._dismiss_overlays(page)
                await self._upload_thumbnail(page)

            if isinstance(self.publish_date, datetime):
                await self._set_schedule_time(page, self.publish_date)

            await self._dismiss_overlays(page)
            if await self._is_dialog_open(page):
                closed = await self._close_open_dialogs(page)
                if not closed:
                    hint_parts: list[str] = []
                    for d_sel in self._DIALOG_SELECTORS:
                        try:
                            dlg = page.locator(d_sel).first
                            if await dlg.count() > 0 and await dlg.is_visible(timeout=300):
                                txt = re.sub(r"\s+", " ", (await dlg.inner_text() or "").strip())[:120]
                                hint_parts.append(f"{d_sel}: {txt}" if txt else d_sel)
                                break
                        except Exception:
                            continue
                    hint = "；".join(hint_parts)
                    if hint:
                        tiktok_logger.warning(f"TikTok Studio 未关闭弹窗详情: {hint}")
                    raise RuntimeError(
                        "TikTok Studio 仍有未关闭的弹窗遮挡发布按钮，已在点击发布前中止"
                        + (f"（{hint}）" if hint else "")
                    )
            from utils.publish_helpers import finalize_stop_before_commit, is_stop_before_commit
            from utils.selector_registry import get_selectors

            post_btn = self.locator_base.locator(
                ", ".join(
                    get_selectors(
                        "tiktok",
                        "publish_buttons",
                        (
                            'button[data-e2e="post_video_button"]',
                            'div.button-group button:has-text("Post")',
                            'div.button-group button:has-text("Schedule")',
                            'div.button-group button:has-text("发布")',
                            'div.button-group button:has-text("预约发布")',
                        ),
                    )
                )
            ).first
            await post_btn.wait_for(state="visible", timeout=15_000)

            if isinstance(self.publish_date, datetime):
                btn_text = await self._read_control_text(post_btn)
                if btn_text and _is_immediate_post_button_text(btn_text):
                    raise RuntimeError(
                        "TikTok 预约发布模式未生效（主提交按钮仍为立即发布），已中止提交以免误立即发布"
                    )

            await self._wait_for_content_checks(page, timeout_seconds=15.0)

            if is_stop_before_commit():
                return await finalize_stop_before_commit(
                    page,
                    platform="tiktok",
                    publish_btn=post_btn,
                    checks={
                        "title": self.title,
                        "scheduled": isinstance(self.publish_date, datetime),
                    },
                    result_file=self.result_file,
                )

            await commit_click(page, post_btn, message="即将点击 TikTok 发布按钮")

            await self._await_publish_confirmation(page, post_btn, timeout_seconds=confirm_seconds(30.0))

            work_id, work_url = await self._extract_latest_video()
            await _save_state_atomic(context, self.account_file)
            result = {
                "platform": "tiktok",
                "status": "success",
                "work_id": work_id,
                "work_url": work_url or TIKTOK_CONTENT_URL,
            }
            _write_result(self.result_file, result)
            return result
        finally:
            await browser.close()

    async def upload(self) -> dict[str, Any]:
        async with async_playwright() as playwright:
            return await self._run(playwright)
