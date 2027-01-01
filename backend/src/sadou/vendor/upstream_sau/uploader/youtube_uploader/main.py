# -*- coding: utf-8 -*-
"""YouTube uploader (browser automation via YouTube Studio).

Unlike the other platforms here, YouTube also offers an official Data API. We deliberately
use browser automation instead, because videos uploaded through an *unaudited* API project
are force-locked to private and cannot be made public without passing Google's compliance
audit (which is impractical for personal/single-channel use). Browser automation has no such
restriction and can publish public videos right away, and it matches the cookie-based pattern
used by every other uploader in this project.

Login is interactive (Google account, no QR code): the browser opens, the user signs in, and
the storage_state is saved. Reuse it afterwards for fully unattended uploads.
"""
import asyncio
import os
import platform
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from patchright.async_api import Error as PlaywrightError
from patchright.async_api import Page, Playwright, async_playwright

from conf import DEBUG_MODE
from uploader.base_video import BaseVideoUploader
from utils.base_social_media import select_all_shortcut, set_init_script
from utils.log import youtube_logger

try:
    # 国内直连 youtube.com 会超时，且 patchright 启的 chromium 不吃系统代理。
    # 在 conf.py 设 YT_PROXY = "http://127.0.0.1:7890"（本地代理端口）即可；不设则不走代理。
    from conf import YT_PROXY
except Exception:
    YT_PROXY = None

STUDIO_URL = "https://studio.youtube.com"
UPLOAD_URL = "https://www.youtube.com/upload"
VISIBILITY = {"public": "PUBLIC", "unlisted": "UNLISTED", "private": "PRIVATE"}
YOUTUBE_TIMEZONE = timezone(timedelta(hours=8))
YOUTUBE_SCHEDULE_MIN_LEAD = timedelta(minutes=15)
_EN_MONTHS_SHORT: tuple[str, ...] = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_EN_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def validate_youtube_schedule(
    value: datetime | int | str | None,
    now: datetime | None = None,
) -> datetime | None:
    """Validate YouTube native schedule time (Beijing time, >= now + 15 minutes).

    Naive datetimes and ``YYYY-MM-DD HH:MM`` strings are interpreted as Beijing time (UTC+8).
    """
    if value is None or value == 0:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d %H:%M")
        except ValueError:
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(
                    f"YouTube 定时时间格式无效: {raw}（预期 YYYY-MM-DD HH:MM 或 ISO-8601）"
                ) from exc
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ValueError("YouTube 定时时间必须为 datetime、ISO 字符串或 0")

    target = dt.replace(tzinfo=YOUTUBE_TIMEZONE) if dt.tzinfo is None else dt.astimezone(YOUTUBE_TIMEZONE)
    current = (
        datetime.now(YOUTUBE_TIMEZONE)
        if now is None
        else (now.replace(tzinfo=YOUTUBE_TIMEZONE) if now.tzinfo is None else now.astimezone(YOUTUBE_TIMEZONE))
    )
    if target <= current:
        raise ValueError("YouTube 定时发布时间必须晚于当前时间")
    if target < current + YOUTUBE_SCHEDULE_MIN_LEAD:
        raise ValueError("YouTube 定时发布需在当前时间 15 分钟后")
    return target


def _format_yt_date_matching_sample(target: datetime, sample: str) -> str:
    """Format ``target`` date matching YouTube Studio's existing UI locale string."""
    s = (sample or "").strip()
    if re.search(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日", s):
        return f"{target.year}年{target.month}月{target.day}日"
    if re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}", s):
        return f"{target.year}/{target.month}/{target.day}"
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", s):
        return target.strftime("%Y-%m-%d")
    if re.search(r"[A-Za-z]{3,9}\s+\d{1,2},\s*\d{4}", s):
        return f"{_EN_MONTHS_SHORT[target.month - 1]} {target.day}, {target.year}"
    if re.search(r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}", s):
        return f"{target.day} {_EN_MONTHS_SHORT[target.month - 1]} {target.year}"
    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", s):
        return f"{target.month}/{target.day}/{target.year}"
    return f"{_EN_MONTHS_SHORT[target.month - 1]} {target.day}, {target.year}"


def _parse_yt_date_text(text: str) -> tuple[int, int, int] | None:
    """Parse (year, month, day) from YouTube Studio locale date strings."""
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),\s*(\d{4})", s)
    if m and m.group(1).lower() in _EN_MONTH_MAP:
        return int(m.group(3)), _EN_MONTH_MAP[m.group(1).lower()], int(m.group(2))
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})", s)
    if m and m.group(2).lower() in _EN_MONTH_MAP:
        return int(m.group(3)), _EN_MONTH_MAP[m.group(2).lower()], int(m.group(1))
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        return int(m.group(3)), int(m.group(1)), int(m.group(2))
    return None


def _format_yt_time_matching_sample(target: datetime, sample: str) -> str:
    """Format ``target`` time matching YouTube Studio's existing 12h/24h locale string."""
    s = (sample or "").strip()
    if re.search(r"\b(?:AM|PM)\b", s, flags=re.IGNORECASE):
        h12 = target.hour % 12 or 12
        mer = "AM" if target.hour < 12 else "PM"
        return f"{h12}:{target.minute:02d} {mer}"
    if "上午" in s or "下午" in s:
        h12 = target.hour % 12 or 12
        prefix = "上午" if target.hour < 12 else "下午"
        return f"{prefix}{h12}:{target.minute:02d}"
    return f"{target.hour:02d}:{target.minute:02d}"


def _parse_yt_time_text(text: str) -> tuple[int, int] | None:
    """Parse (hour24, minute) from YouTube Studio 12h/24h/Chinese time strings."""
    s = (text or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(AM|PM)", s, flags=re.IGNORECASE)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2))
        mer = m.group(3).upper()
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        if mer == "AM":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return hour, minute
    m = re.fullmatch(r"(上午|下午)\s*(\d{1,2}):(\d{2})", s)
    if m:
        mer, hour_s, min_s = m.group(1), m.group(2), m.group(3)
        hour = int(hour_s)
        minute = int(min_s)
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        if mer == "上午":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return hour, minute
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        return hour, minute
    return None


def _msg(emoji: str, text: str) -> str:
    return f"{emoji} {text}"


def _build_login_result(success, status, message, account_file, current_url=""):
    return {
        "success": success,
        "status": status,
        "message": message,
        "account_file": str(account_file),
        "current_url": current_url,
    }


_YT_CHANNEL_PATH_RE = re.compile(r"^/channel/([A-Za-z0-9_-]{8,})(?:/.*)?$")


def _extract_studio_channel_id(raw_url: str) -> str | None:
    try:
        parts = urlsplit(raw_url or "")
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or (parts.hostname or "").lower() != "studio.youtube.com":
        return None
    match = _YT_CHANNEL_PATH_RE.match(parts.path or "")
    return match.group(1) if match else None


def _desktop_chrome_ua() -> str:
    norm_plat = platform.system().lower()
    if norm_plat == "darwin":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif norm_plat == "windows":
        os_token = "Windows NT 10.0; Win64; x64"
    else:
        os_token = "X11; Linux x86_64"
    return (
        f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
    )


def _known_youtube_channel_id(account_file: str | Path) -> str | None:
    """Return bound YouTube channel ID from env or .sau_verified_identity.json next to account_file."""
    env_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
    if env_uid:
        cid = env_uid.removeprefix("yt_channel:").strip()
        if cid:
            return cid
    try:
        snap_path = Path(account_file).expanduser().resolve().parent / ".sau_verified_identity.json"
        if snap_path.is_file():
            import json as _json

            snap = _json.loads(snap_path.read_text(encoding="utf-8"))
            if (
                isinstance(snap, dict)
                and str(snap.get("platform") or "").strip().lower() == "youtube"
            ):
                raw_uid = str(snap.get("platform_uid") or "").strip()
                cid = raw_uid.removeprefix("yt_channel:").strip()
                if cid:
                    return cid
    except Exception:
        pass
    return None


def _resolve_youtube_persistent_profile(account_file: str | Path) -> Path | None:
    """Return sibling browser_profile dir when direct persistent launch should be used.

    Returns None when disabled explicitly or when SAU_BROWSER_USER_DATA_DIR is set
    (in which case browser_hook.py transparently backs launch()/new_context() with
    the persistent profile).
    """
    disabled = os.environ.get("SAU_DISABLE_PERSISTENT_PROFILE", "").strip().lower()
    if disabled in {"1", "true", "yes"}:
        return None
    if os.environ.get("SAU_BROWSER_USER_DATA_DIR", "").strip():
        return None
    try:
        candidate = Path(account_file).expanduser().resolve().parent / "browser_profile"
        if candidate.is_dir() and (candidate / "Default").is_dir():
            return candidate
    except OSError:
        return None
    return None


_LOGIN_PAGE_GRACE_SECONDS = 6.0
_STUDIO_LOAD_SECONDS = 15.0
_UPLOAD_INPUT_SECONDS = 30.0
_UPLOAD_PAGE_ATTEMPTS = 3


class YouTubePageNotLoaded(RuntimeError):
    """页面没加载出来，不代表登录失效。"""


def _is_google_login_url(url: str) -> bool:
    parts = urlsplit(url or "")
    return (parts.hostname or "").lower() == "accounts.google.com" or "/signin" in parts.path.lower()


async def _stays_on_login_page(page: Page) -> bool:
    """Google 续期登录时会短暂经过登录页再跳回来，停住不走才算没登录。"""
    deadline = asyncio.get_running_loop().time() + _LOGIN_PAGE_GRACE_SECONDS
    while _is_google_login_url(page.url):
        if asyncio.get_running_loop().time() >= deadline:
            return True
        await page.wait_for_timeout(500)
    return False


async def _wait_studio_channel(page: Page, url: str) -> str | None:
    """打开 Studio 并返回频道 ID；没登录返回 None；没加载出来时重试一次，仍不行就抛错。"""
    reason = ""
    for attempt in range(2):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        else:
            reason = "页面一直空白"
            deadline = asyncio.get_running_loop().time() + _STUDIO_LOAD_SECONDS
            while asyncio.get_running_loop().time() < deadline:
                if await _stays_on_login_page(page):
                    return None
                cid = _extract_studio_channel_id(page.url)
                if cid and not urlsplit(page.url).path.rstrip("/").endswith("/404"):
                    try:
                        loc = page.locator("ytcp-navigation-drawer, #create-icon, ytcp-entity-page").first
                        if await loc.is_visible():
                            return cid
                    except Exception:
                        pass
                await page.wait_for_timeout(500)
        if attempt == 0:
            youtube_logger.warning(_msg("🔄", "YouTube Studio 没加载出来，正在重新打开"))
    raise YouTubePageNotLoaded(f"YouTube Studio 页面没有加载出来（timeout），暂时无法判断登录状态：{reason}")


async def cookie_auth(account_file) -> bool:
    """登录态是否仍有效：优先挂载 persistent browser_profile 以支持 Google DBSC 自动续期。"""
    persistent_profile = _resolve_youtube_persistent_profile(account_file)
    proxy_cfg = {"server": YT_PROXY} if YT_PROXY else None
    known_cid = _known_youtube_channel_id(account_file)
    check_url = f"{STUDIO_URL}/channel/{known_cid}" if known_cid else STUDIO_URL
    use_persistent = bool(
        persistent_profile is not None or os.environ.get("SAU_BROWSER_USER_DATA_DIR", "").strip()
    )
    async with async_playwright() as playwright:
        browser = None
        context = None
        try:
            if persistent_profile is not None:
                context = await playwright.chromium.launch_persistent_context(
                    str(persistent_profile),
                    headless=True,
                    channel="chrome",
                    proxy=proxy_cfg,
                    user_agent=_desktop_chrome_ua(),
                )
            else:
                browser = await playwright.chromium.launch(
                    headless=True,
                    channel="chrome",
                    proxy=proxy_cfg,
                )
                context = await browser.new_context(
                    storage_state=account_file,
                    user_agent=_desktop_chrome_ua(),
                )
            context = await set_init_script(context)
            page = context.pages[0] if getattr(context, "pages", None) else await context.new_page()
            cid = await _wait_studio_channel(page, check_url)
            if cid is None:
                return False
            if use_persistent:
                try:
                    await context.storage_state(path=account_file)
                except Exception:
                    pass
            from utils.account_identity import extract_and_write_platform_identity
            await extract_and_write_platform_identity(
                "youtube",
                page,
                context,
                account_file,
                known_uid=f"yt_channel:{cid}",
                allow_fallback_goto=False,
            )
            return True
        finally:
            if browser is not None:
                await browser.close()
            elif context is not None:
                await context.close()


async def youtube_cookie_gen(account_file, headless: bool = False):
    """交互式登录：开浏览器让用户登录 Google/YouTube，进入频道页后保存 storage_state。"""
    async with async_playwright() as playwright:
        # 登录必须显形，让用户输账号密码/二步验证
        browser = await playwright.chromium.launch(
            headless=False,
            channel="chrome",
            proxy={"server": YT_PROXY} if YT_PROXY else None,
        )
        context = await browser.new_context()
        context = await set_init_script(context)
        page = await context.new_page()
        await page.goto(STUDIO_URL, wait_until="domcontentloaded")
        youtube_logger.info(_msg("🔐", "请在弹出的浏览器里登录 Google / YouTube 账号，登录后会自动保存"))
        ok = False
        for _ in range(600):  # 最多等 10 分钟
            if "/channel/" in page.url:
                await page.wait_for_timeout(2000)  # 让 cookie 落定
                ok = True
                break
            await asyncio.sleep(1)
        if ok:
            await context.storage_state(path=account_file)
            cid = _extract_studio_channel_id(page.url)
            if cid:
                from utils.account_identity import extract_and_write_platform_identity
                await extract_and_write_platform_identity(
                    "youtube",
                    page,
                    context,
                    account_file,
                    known_uid=f"yt_channel:{cid}",
                    allow_fallback_goto=False,
                )
            youtube_logger.success(_msg("✅", f"YouTube 登录态已保存: {account_file}"))
        else:
            youtube_logger.error(_msg("😵", "等待登录超时，未保存登录态"))
        await browser.close()
        return _build_login_result(ok, "logged_in" if ok else "timeout",
                                   "登录成功" if ok else "登录超时", account_file, page.url)


async def youtube_setup(account_file, handle: bool = False, return_detail: bool = False, headless: bool = False):
    """校验登录态，失效且 handle=True 时拉起交互式登录。"""
    try:
        ready = Path(account_file).exists() and await cookie_auth(account_file)
    except YouTubePageNotLoaded:
        if not handle:
            raise
        ready = False
    if not ready:
        if not handle:
            result = _build_login_result(False, "cookie_invalid", "登录态不存在或已失效", account_file)
            return result if return_detail else False
        youtube_logger.info(_msg("🥹", "YouTube 登录态不存在或失效，准备打开浏览器登录"))
        result = await youtube_cookie_gen(account_file, headless=headless)
        return result if return_detail else result["success"]
    result = _build_login_result(True, "cookie_valid", "登录态有效", account_file)
    return result if return_detail else True


async def _dismiss_autocomplete(page: Page):
    """关掉 # 话题 / @ 提及 自动补全下拉浮层（会挡住后续“继续/发布”按钮）。

    先 blur 失焦；若浮层仍可见再补一次 Escape——仅在检测到浮层时才按，
    避免在没有浮层时误关掉整个上传对话框。"""
    try:
        await page.evaluate("() => { const a = document.activeElement; if (a && a.blur) a.blur(); }")
    except Exception:
        pass
    try:
        dropdown = page.locator("tp-yt-iron-dropdown:visible")
        if await dropdown.count() > 0:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(200)
    except Exception:
        pass


async def _fill_editable(page: Page, selector: str, text: str):
    """填 YouTube Studio 的 contenteditable 富文本框（标题/简介），先清空再输入。

    用 fill() 一次性灌入而非逐字 type()：标题/简介里的 # 字符（如 #Shorts）会触发
    YouTube 的话题自动补全下拉浮层；逐字输入会让浮层持续跟随光标弹出、盖住输入框与
    后续“继续/发布”按钮，导致上传流程卡死。fill() 一次性写入不会逐字触发补全。"""
    box = page.locator(selector).first
    await box.wait_for(state="visible", timeout=30000)
    await box.click()
    await page.keyboard.press(select_all_shortcut())
    await page.keyboard.press("Delete")
    try:
        await box.fill(text)            # 一次性灌入，不逐字触发 # 话题自动补全
    except Exception:
        await box.type(text, delay=6)   # 个别 contenteditable 不支持 fill 时退回逐字输入
    await page.wait_for_timeout(400)
    await _dismiss_autocomplete(page)   # 收尾关掉可能弹出的补全浮层


async def _click_if_present(page: Page, selector: str, timeout: int = 4000) -> bool:
    try:
        el = page.locator(selector).first
        await el.wait_for(state="visible", timeout=timeout)
        await el.click()
        return True
    except Exception:
        return False


async def _wait_upload_complete(page: Page, max_polls: int = 360) -> bool:
    """等网页上传从 X% 跑到 100% 再发布。浏览器上传靠窗口开着才传得完，
    若上传到一半就点发布并关闭浏览器，上传会被掐断卡在中途（如 76%）。
    出现“处理/检查/上传完成”或不再“正在上传”即视为传完。max_polls*5s=30min 上限。"""
    last = ""
    for _ in range(max_polls):
        txt = ""
        for sel in (".progress-label", "span.progress-label", "ytcp-video-upload-progress"):
            loc = page.locator(sel).first
            try:
                if await loc.count():
                    txt = (await loc.inner_text()).strip()
                    if txt:
                        break
            except Exception:
                pass
        if txt:
            if any(k in txt for k in ("处理", "检查", "上传完成", "已上传", "Processing", "complete", "Checks", "Finished")):
                youtube_logger.info(_msg("✅", f"上传完成: {txt[:40]}"))
                return True
            if txt != last:
                youtube_logger.info(_msg("⏳", f"上传中: {txt[:40]}"))
                last = txt
        await page.wait_for_timeout(5000)
    youtube_logger.warning(_msg("⚠️", "等上传超时(30min)，仍尝试发布"))
    return False


class YouTubeVideo(BaseVideoUploader):
    MIN_SCHEDULE_LEAD_TIME = YOUTUBE_SCHEDULE_MIN_LEAD

    def __init__(self, title, file_path, tags, account_file, *,
                 description="", thumbnail_path=None, playlist=None,
                 visibility="public", publish_date=0, debug=DEBUG_MODE, headless=False):
        self.title = title
        self.file_path = str(file_path)
        self.tags = tags or []
        self.account_file = str(account_file)
        self.description = description or ""
        self.thumbnail_path = str(thumbnail_path) if thumbnail_path else None
        self.playlist = playlist
        self.visibility = visibility if visibility in VISIBILITY else "public"
        self.publish_date = publish_date
        self.debug = debug
        self.headless = headless

    async def _first_visible_locator(self, page: Page, selectors: tuple[str, ...], timeout: int = 800) -> Any | None:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible(timeout=timeout):
                    return loc
            except Exception:
                continue
        return None

    async def _read_locator_value_or_text(self, loc: Any) -> str:
        if hasattr(loc, "input_value"):
            try:
                val = (await loc.input_value() or "").strip()
                if val:
                    return val
            except Exception:
                pass
        if hasattr(loc, "inner_text"):
            try:
                return (await loc.inner_text() or "").strip()
            except Exception:
                pass
        return ""

    async def _configure_schedule(self, page: Page, target: datetime) -> str:
        """Enable YouTube Studio Schedule radio, set date & time, and verify readback."""
        from utils.selector_registry import get_selectors

        radio_sels = get_selectors(
            "youtube",
            "schedule_radio_buttons",
            (
                "#schedule-radio-button",
                "tp-yt-paper-radio-button#schedule-radio-button",
                'tp-yt-paper-radio-button[name="SCHEDULE"]',
                "#second-container-expand-button",
            ),
        )
        radio = await self._first_visible_locator(page, radio_sels, timeout=3000)
        if radio is None:
            raise RuntimeError("未找到 YouTube Studio「安排时间 / Schedule」选项")
        await radio.click(timeout=10000)
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(400)

        date_trigger_sels = get_selectors(
            "youtube",
            "schedule_date_triggers",
            (
                "#datepicker-trigger",
                "ytcp-text-dropdown-trigger#datepicker-trigger",
                "ytcp-datetime-picker #datepicker-trigger",
            ),
        )
        date_trigger = await self._first_visible_locator(page, date_trigger_sels, timeout=5000)
        if date_trigger is None:
            raise RuntimeError("未找到 YouTube Studio 定时日期选择器（#datepicker-trigger）")

        date_sample = await self._read_locator_value_or_text(date_trigger)
        await date_trigger.click(timeout=8000)
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(300)

        date_input_sels = get_selectors(
            "youtube",
            "schedule_date_inputs",
            (
                "ytcp-date-picker input",
                "tp-yt-paper-dialog ytcp-date-picker input",
                "ytcp-date-picker tp-yt-iron-input input",
            ),
        )
        date_input = await self._first_visible_locator(page, date_input_sels, timeout=5000)
        if date_input is None:
            raise RuntimeError("点击日期选择器后未找到 YouTube Studio 日期输入框")

        input_sample = await self._read_locator_value_or_text(date_input)
        formatted_date = _format_yt_date_matching_sample(target, input_sample or date_sample)
        await date_input.click(timeout=5000)
        await page.keyboard.press(select_all_shortcut())
        await date_input.fill(formatted_date)
        await page.keyboard.press("Enter")
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(400)

        date_actual = await self._read_locator_value_or_text(date_trigger)
        parsed_date = _parse_yt_date_text(date_actual)
        if parsed_date != (target.year, target.month, target.day):
            input_actual = await self._read_locator_value_or_text(date_input)
            if _parse_yt_date_text(input_actual) == (target.year, target.month, target.day):
                date_actual = input_actual
                parsed_date = (target.year, target.month, target.day)
        if parsed_date != (target.year, target.month, target.day):
            raise RuntimeError(
                f"YouTube 定时日期回读不一致：期望 {target.strftime('%Y-%m-%d')}，实际为「{date_actual or '空'}」"
            )

        time_input_sels = get_selectors(
            "youtube",
            "schedule_time_inputs",
            (
                "#time-of-day-container input",
                "ytcp-form-input-container#time-of-day-container input",
                "ytcp-datetime-picker #time-of-day-container input",
                "#time-of-day-trigger input",
            ),
        )
        time_input = await self._first_visible_locator(page, time_input_sels, timeout=5000)
        if time_input is None:
            raise RuntimeError("未找到 YouTube Studio 定时时间输入框")

        time_sample = await self._read_locator_value_or_text(time_input)
        formatted_time = _format_yt_time_matching_sample(target, time_sample)
        await time_input.click(timeout=5000)
        await page.keyboard.press(select_all_shortcut())
        await time_input.fill(formatted_time)
        await page.keyboard.press("Enter")
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(300)
        await _dismiss_autocomplete(page)

        time_actual = await self._read_locator_value_or_text(time_input)
        if _parse_yt_time_text(time_actual) != (target.hour, target.minute):
            raise RuntimeError(
                f"YouTube 定时时间回读不一致：期望 {target.strftime('%H:%M')}，实际为「{time_actual or '空'}」"
            )

        readback = f"{date_actual} {time_actual}".strip()
        youtube_logger.info(_msg("🕒", f"YouTube Studio 定时时间已回读确认：{readback}"))
        return readback

    async def _open_upload_page(self, page: Page) -> Any:
        """打开上传页并返回选文件的控件；白屏时重新打开。这时还没选文件，重开不会重复投稿。"""
        for attempt in range(1, _UPLOAD_PAGE_ATTEMPTS + 1):
            try:
                await page.goto(UPLOAD_URL, wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(3000)
                if await _stays_on_login_page(page):
                    raise RuntimeError("YouTube 登录态失效，请重新执行 login")
                file_input = page.locator('input[type="file"]').first
                await file_input.wait_for(state="attached", timeout=_UPLOAD_INPUT_SECONDS * 1000)
            except PlaywrightError as exc:
                if await _stays_on_login_page(page):
                    raise RuntimeError("YouTube 登录态失效，请重新执行 login") from exc
                if attempt == _UPLOAD_PAGE_ATTEMPTS:
                    raise YouTubePageNotLoaded(
                        f"YouTube 上传页面没有加载出来（timeout），已重新打开 {attempt - 1} 次，视频还没有上传"
                    ) from exc
                youtube_logger.warning(_msg("🔄", f"YouTube 上传页面没加载出来，正在重新打开（{attempt}/{_UPLOAD_PAGE_ATTEMPTS - 1}）"))
                continue
            await self._ensure_expected_channel(page)
            return file_input

    async def _ensure_expected_channel(self, page: Page) -> None:
        expected_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
        if not expected_uid:
            return
        expected_cid = expected_uid.removeprefix("yt_channel:").strip()
        actual_cid = _extract_studio_channel_id(page.url)
        for _ in range(10):  # 跳转可能还没落定
            if actual_cid:
                break
            await page.wait_for_timeout(500)
            actual_cid = _extract_studio_channel_id(page.url)
        if not actual_cid or actual_cid != expected_cid:
            raise RuntimeError(
                f"YouTube 当前频道（{actual_cid or '未知'}）与账号绑定频道（{expected_cid}）不一致，已阻止上传"
            )

    async def upload(self, playwright: Playwright) -> None:
        target_schedule = validate_youtube_schedule(self.publish_date)
        persistent_profile = _resolve_youtube_persistent_profile(self.account_file)
        proxy_cfg = {"server": YT_PROXY} if YT_PROXY else None
        browser = None
        context = None
        try:
            if persistent_profile is not None:
                p_kwargs: dict[str, Any] = {
                    "headless": self.headless,
                    "channel": "chrome",
                    "proxy": proxy_cfg,
                }
                if target_schedule is not None:
                    p_kwargs["timezone_id"] = "Asia/Shanghai"
                if self.headless:
                    p_kwargs["user_agent"] = _desktop_chrome_ua()
                context = await playwright.chromium.launch_persistent_context(
                    str(persistent_profile), **p_kwargs
                )
            else:
                browser = await playwright.chromium.launch(
                    headless=self.headless,
                    channel="chrome",
                    proxy=proxy_cfg,
                )
                ctx_kwargs: dict[str, Any] = {"storage_state": self.account_file}
                if target_schedule is not None:
                    ctx_kwargs["timezone_id"] = "Asia/Shanghai"
                if self.headless:
                    ctx_kwargs["user_agent"] = _desktop_chrome_ua()
                context = await browser.new_context(**ctx_kwargs)
            context = await set_init_script(context)
            page = context.pages[0] if getattr(context, "pages", None) else await context.new_page()
            page.set_default_timeout(60000)

            youtube_logger.info(_msg("🎬", f"开始上传: {Path(self.file_path).name}"))
            file_input = await self._open_upload_page(page)

            # 1) 选择视频文件
            await file_input.set_input_files(self.file_path)

            # 2) 等详情对话框
            await page.locator("#title-textarea").wait_for(state="visible", timeout=120000)

            # 3) 标题
            youtube_logger.info(_msg("✍️", "填写标题"))
            await _fill_editable(page, "#title-textarea #textbox", self.title[:100])

            # 4) 简介
            if self.description.strip():
                youtube_logger.info(_msg("✍️", "填写简介"))
                await _fill_editable(page, "#description-textarea #textbox", self.description)

            # 5) 封面（处理到一定进度才允许传，失败不致命）
            if self.thumbnail_path and Path(self.thumbnail_path).exists():
                try:
                    thumb_input = page.locator(
                        "#file-loader input[type='file'], ytcp-thumbnail-uploader input[type='file']"
                    ).first
                    await thumb_input.wait_for(state="attached", timeout=20000)
                    await thumb_input.set_input_files(self.thumbnail_path)
                    await page.wait_for_timeout(2000)
                    youtube_logger.info(_msg("🖼️", "封面已上传"))
                except Exception as exc:
                    youtube_logger.warning(_msg("⚠️", f"封面上传跳过（不影响发布）: {exc}"))

            # 6) 加入播放列表（连载/系列追更）。弹窗务必关闭，否则挡住后续步骤。
            if self.playlist:
                try:
                    await _click_if_present(
                        page, "#basics ytcp-text-dropdown-trigger, ytcp-video-metadata-playlists ytcp-dropdown-trigger", 8000)
                    await page.wait_for_timeout(1200)
                    existing = page.locator(
                        f"tp-yt-paper-checkbox:has-text('{self.playlist}'), "
                        f"ytcp-checkbox-group:has-text('{self.playlist}')").first
                    if await existing.count():
                        await existing.click()
                    else:
                        if await _click_if_present(page, "ytcp-button:has-text('New playlist'), ytcp-button:has-text('创建播放列表')", 4000):
                            await page.wait_for_timeout(800)
                            await _click_if_present(page, "tp-yt-paper-item:has-text('New playlist'), tp-yt-paper-item:has-text('新建播放列表')", 3000)
                            title_box = page.locator("ytcp-playlist-metadata-editor #textbox, #create-playlist-form #textbox").first
                            if await title_box.count():
                                await title_box.click()
                                await title_box.type(self.playlist, delay=6)
                                await _click_if_present(page, "ytcp-button#create-button, tp-yt-paper-dialog ytcp-button:has-text('Create'), tp-yt-paper-dialog ytcp-button:has-text('创建')", 4000)
                except Exception as exc:
                    youtube_logger.warning(_msg("⚠️", f"播放列表处理跳过（不影响发布）: {exc}"))
                finally:
                    await _click_if_present(page, "ytcp-playlist-dialog #save-button, ytcp-button:has-text('Done'), ytcp-button:has-text('完成')", 3000)
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(600)

            # 7) 受众：非儿童向（必填）
            if not await _click_if_present(page, "tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']", 10000):
                await _click_if_present(page, "tp-yt-paper-radio-button:has-text('not made for kids'), tp-yt-paper-radio-button:has-text('不是面向儿童')", 6000)

            # 8) 标签（“显示更多”里）
            if self.tags:
                try:
                    await _click_if_present(page, "#toggle-button", 6000)
                    await page.wait_for_timeout(800)
                    tag_input = page.locator("#tags-container #text-input, ytcp-form-input-container#tags-container input").first
                    await tag_input.click()
                    await tag_input.type(",".join(self.tags)[:500] + ",", delay=4)
                except Exception as exc:
                    youtube_logger.warning(_msg("⚠️", f"标签填写跳过（不影响发布）: {exc}"))

            # 9) 连点 Next 到“可见性”步骤
            for _ in range(5):
                vis = page.locator("tp-yt-paper-radio-button[name='PUBLIC']")
                if await vis.count() and await vis.first.is_visible():
                    break
                if not await _click_if_present(page, "#next-button", 6000):
                    await page.wait_for_timeout(1200)
                await page.wait_for_timeout(1000)

            # 10) 可见性 / 定时排期
            schedule_readback = ""
            if target_schedule is not None:
                youtube_logger.info(_msg("🕒", f"设置 YouTube 定时发布：{target_schedule.strftime('%Y-%m-%d %H:%M')}"))
                schedule_readback = await self._configure_schedule(page, target_schedule)
            else:
                youtube_logger.info(_msg("🌐", f"设置可见性 = {self.visibility}"))
                if not await _click_if_present(page, f"tp-yt-paper-radio-button[name='{VISIBILITY[self.visibility]}']", 10000):
                    raise RuntimeError(f"未能选择 YouTube 可见性选项: {self.visibility}")

            # 10.5) 关键：等上传真正传完再发布。浏览器上传靠窗口开着传，
            #       传到一半就点发布+关浏览器 = 上传被掐断卡在中途（如 76%）。
            youtube_logger.info(_msg("📤", "等待上传完成（传完才发布）…"))
            upload_done = await _wait_upload_complete(page)
            if not upload_done:
                raise RuntimeError("YouTube 视频上传超时未完成，已中止发布")

            # 11) 发布 / 安排定时发布
            await page.wait_for_timeout(1200)
            from utils.publish_helpers import finalize_stop_before_commit, is_stop_before_commit
            if is_stop_before_commit():
                done_btn = page.locator("#done-button").first
                checks: dict[str, Any] = {
                    "title": self.title,
                    "visibility": "scheduled" if target_schedule is not None else self.visibility,
                }
                if target_schedule is not None:
                    checks["scheduled_at"] = target_schedule.strftime("%Y-%m-%d %H:%M")
                    checks["schedule_readback"] = schedule_readback
                await finalize_stop_before_commit(
                    page,
                    platform="youtube",
                    publish_btn=done_btn,
                    checks=checks,
                )
                return
            from utils.manual_publish import confirm_seconds, is_manual_publish, wait_for_user_publish
            from utils.sau_events import emit_sau_event
            manual = is_manual_publish()
            if manual:
                await wait_for_user_publish(page, page.locator("#done-button").first)
            else:
                emit_sau_event(
                    "commit_point",
                    message=(
                        f"即将点击 YouTube 定时发布按钮（{target_schedule.strftime('%Y-%m-%d %H:%M')}）"
                        if target_schedule is not None
                        else "即将点击 YouTube 发布按钮"
                    ),
                )
            if not manual and not await _click_if_present(page, "#done-button", 15000):
                raise RuntimeError("未找到或无法点击 YouTube 发布按钮（#done-button），未完成提交")

            confirmed = False
            video_url = ""
            confirm_deadline = asyncio.get_running_loop().time() + confirm_seconds(30.0)
            while asyncio.get_running_loop().time() < confirm_deadline and not page.is_closed():
                try:
                    link = page.locator("a[href*='youtu.be'], a[href*='watch?v=']").first
                    if await link.count():
                        href = await link.get_attribute("href") or ""
                        if href:
                            video_url = href
                            confirmed = True
                            break
                except Exception:
                    pass
                try:
                    body_txt = await page.evaluate("() => document.body?.innerText || ''")
                    if any(
                        k in body_txt
                        for k in (
                            "Video published",
                            "视频已发布",
                            "已发布",
                            "Video scheduled",
                            "视频已安排定时发布",
                            "已安排定时发布",
                            "已定时发布",
                            "scheduled to become public",
                        )
                    ):
                        confirmed = True
                        break
                except Exception:
                    pass
                try:
                    done_btn = page.locator("#done-button").first
                    if await done_btn.count() == 0 or not await done_btn.is_visible():
                        confirmed = True
                        break
                except Exception:
                    pass
                await asyncio.sleep(1.5)
            if not confirmed:
                raise RuntimeError("YouTube 发布后没有检测到确认信号，请前往 YouTube Studio 核实")
            await _click_if_present(page, "ytcp-button:has-text('Close'), ytcp-button:has-text('关闭'), #close-button", 8000)
            youtube_logger.success(_msg("🥳", f"发布完成（{self.visibility}）{(' ' + video_url) if video_url else ''}"))

            # 刷新 cookie
            try:
                await context.storage_state(path=self.account_file)
                live_cid = _extract_studio_channel_id(page.url)
                if live_cid:
                    import hashlib, json as _json
                    state_path = Path(self.account_file)
                    snap_path = state_path.parent / ".sau_verified_identity.json"
                    if snap_path.is_file() and state_path.is_file():
                        snap = _json.loads(snap_path.read_text(encoding="utf-8"))
                        if (
                            isinstance(snap, dict)
                            and str(snap.get("platform") or "").strip().lower() == "youtube"
                            and str(snap.get("platform_uid") or "").strip() == f"yt_channel:{live_cid}"
                        ):
                            snap["storage_state_sha256"] = hashlib.sha256(state_path.read_bytes()).hexdigest()
                            tmp = snap_path.with_name(f".sau_verified_identity.{os.getpid()}.tmp")
                            tmp.write_text(_json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
                            if os.name != "nt":
                                os.chmod(tmp, 0o600)
                            tmp.replace(snap_path)
            except Exception:
                pass
            await page.wait_for_timeout(2000)
        finally:
            if browser is not None:
                await browser.close()
            elif context is not None:
                await context.close()

    async def main(self):
        async with async_playwright() as playwright:
            await self.upload(playwright)
