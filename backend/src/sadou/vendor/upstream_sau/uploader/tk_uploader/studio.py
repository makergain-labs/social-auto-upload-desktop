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
        "[role='dialog'][data-state='open']",
        "[role='dialog'][aria-modal='true']",
        "div.cover-edit-panel:not(.hide-panel)",
    )
    _DIALOG_CLOSE_SELECTORS = (
        "button:has-text('取消')",
        "button:has-text('Cancel')",
        "button[aria-label='Close']",
        "button[aria-label='关闭']",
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
        for attempt in range(3):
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
            tab = self.locator_base.locator(
                ".cover-edit-container >> text=Upload cover, "
                ".cover-edit-container >> text=上传封面, "
                "[role='dialog'][data-state='open'] >> text=上传封面, "
                "[role='dialog'][data-state='open'] >> text=Upload cover"
            ).first
            if await tab.count() > 0:
                await tab.click(timeout=5_000)
            img_input = self.locator_base.locator('input[type="file"][accept*="image"]').first
            if await img_input.count() > 0:
                await img_input.set_input_files(str(self.thumbnail.resolve()))
            else:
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
            for save_sel in (
                "button:has-text('保存')",
                "button:has-text('Save')",
                "button:has-text('确认')",
                "button:has-text('Confirm')",
            ):
                btn = dlg.locator(save_sel).first
                try:
                    if await btn.count() > 0 and await btn.is_visible(timeout=2000):
                        await btn.click(timeout=5_000)
                        saved = True
                        tiktok_logger.info(f"已点击 TikTok 封面保存按钮: {save_sel}")
                        break
                except Exception:
                    continue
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
            for _ in range(10):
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

    async def _set_schedule_time(self, page: Any, publish_date: datetime) -> None:
        schedule_el = self.locator_base.get_by_label("Schedule")
        await schedule_el.wait_for(state="visible", timeout=15_000)
        await schedule_el.click(force=True)
        allow_btn = self.locator_base.locator("div.TUXButton-content >> text=Allow")
        if await allow_btn.count() > 0:
            await allow_btn.first.click()

        picker = self.locator_base.locator("div.scheduled-picker")
        await picker.locator("div.TUXInputBox").nth(1).click()

        def _parse_year_month(header_text: str, fallback_year: int) -> tuple[int, int]:
            cleaned = header_text.strip()
            for fmt in ("%B %Y", "%b %Y", "%Y-%m", "%Y %B"):
                try:
                    dt = datetime.strptime(cleaned, fmt)
                    return dt.year, dt.month
                except ValueError:
                    continue
            for fmt in ("%B", "%b"):
                try:
                    return fallback_year, datetime.strptime(cleaned, fmt).month
                except ValueError:
                    continue
            raise RuntimeError(f"无法解析 TikTok 排期日历标题：{header_text!r}")

        target_ym = (publish_date.year, publish_date.month)
        for _ in range(12):
            cal_title = (
                await self.locator_base.locator("div.calendar-wrapper span.month-title").inner_text()
            ).strip()
            year_el = self.locator_base.locator("div.calendar-wrapper span.year-title")
            if await year_el.count() > 0:
                year_txt = (await year_el.first.inner_text()).strip()
                if year_txt.isdigit():
                    cal_title = f"{cal_title} {year_txt}"
            cur_y, cur_m = _parse_year_month(cal_title, publish_date.year)
            # When year is absent from DOM, pick the shortest wrap-around delta across Dec/Jan.
            if not re.search(r"\b\d{4}\b", cal_title):
                diff = (publish_date.month - cur_m + 6) % 12 - 6
            else:
                diff = (target_ym[0] * 12 + target_ym[1]) - (cur_y * 12 + cur_m)
            if diff == 0:
                break
            arrow_idx = -1 if diff > 0 else 0
            await self.locator_base.locator("div.calendar-wrapper span.arrow").nth(arrow_idx).click()
            await page.wait_for_timeout(200)
        else:
            raise RuntimeError(
                f"TikTok 排期日历未能在 12 次翻页内到达目标月份 {publish_date.strftime('%Y-%m')}"
            )

        valid_days = self.locator_base.locator("div.calendar-wrapper span.day.valid")
        day_selected = False
        for i in range(await valid_days.count()):
            el = valid_days.nth(i)
            if (await el.inner_text()).strip() == str(publish_date.day):
                await el.click()
                day_selected = True
                break
        if not day_selected:
            raise RuntimeError(
                f"TikTok 排期日历中未找到可选日期 {publish_date.strftime('%Y-%m-%d')}，已中止提交"
            )

        await picker.locator("div.TUXInputBox").nth(0).click()
        hour_str = publish_date.strftime("%H")
        minute_val = (publish_date.minute // 5) * 5
        minute_str = f"{minute_val:02d}"
        await page.wait_for_timeout(600)
        await self.locator_base.locator(f"span.tiktok-timepicker-left:has-text('{hour_str}')").first.click()
        await page.wait_for_timeout(600)
        await self.locator_base.locator(f"span.tiktok-timepicker-right:has-text('{minute_str}')").first.click()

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
            "Manage your posts",
            "您的视频已发布",
            "视频已发布",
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
                    raise RuntimeError(
                        "TikTok Studio 仍有未关闭的弹窗遮挡发布按钮，已在点击发布前中止"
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

            emit_sau_event("commit_point", message="即将点击 TikTok 发布按钮")
            await post_btn.click()

            await self._await_publish_confirmation(page, post_btn, timeout_seconds=30.0)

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
