"""Toutiao (今日头条) uploader using battle-tested selectors via patchright + Chrome."""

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
from utils.article_render import load_article
from utils.manual_publish import commit_click, confirm_seconds, is_manual_publish
from utils.sau_events import emit_sau_event

TOUTIAO_LOGIN_URL = "https://mp.toutiao.com/"
TOUTIAO_VIDEO_URL = "https://mp.toutiao.com/profile_v4/xigua/upload-video"
TOUTIAO_NOTE_URL = "https://mp.toutiao.com/profile_v4/weitoutiao/publish"
TOUTIAO_ARTICLE_URL = "https://mp.toutiao.com/profile_v4/graphic/publish"
TOUTIAO_MEDIA_INFO_URL = "https://mp.toutiao.com/mp/agw/media/get_media_info"

_LOGIN_URL_FRAGMENTS = ("/login", "passport", "sso")
_LOGIN_TEXTS = ("扫码登录", "手机号登录", "验证码登录")

_TITLE_SELECTORS = (
    "input[placeholder*='1～30 个字符']",
    "input[placeholder*='1~30 个字符']",
    "input[placeholder*='30 个字符']",
    "input[placeholder*='作品标题']",
    "input[placeholder*='视频标题']",
    "input[placeholder*='标题']",
    "textarea[placeholder*='标题']",
)
_DESC_SELECTORS = (
    "div[contenteditable='true'][data-placeholder*='简介']",
    "div[contenteditable='true'][data-placeholder*='描述']",
    "textarea[placeholder*='视频简介']",
    "textarea[placeholder*='简介']",
)
_TAG_SELECTORS = (
    ".hash-tag-editor input",
    "input.arco-input-tag-input",
    "input[placeholder*='添加标签']",
    "input[placeholder*='搜索标签']",
    "input[placeholder*='话题']",
)
_DIALOG_SELECTOR = ".Dialog-container, [role='dialog'], .byte-modal, .arco-modal"
_DIALOG_CLOSE_SELECTOR = (
    "svg.close, .byte-modal-close-icon, .arco-modal-close-btn, "
    "[aria-label='Close'], [aria-label='关闭']"
)
_SUCCESS_TEXTS = ("发布成功", "视频发布成功", "全部发表成功", "发表成功", "定时发布成功")


def _proxy_options(proxy: str | None) -> dict[str, str] | None:
    address = (YT_PROXY if proxy is None else proxy) or ""
    address = address.strip()
    return {"server": address} if address else None


def _launch_kwargs(*, headless: bool, proxy: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"headless": headless, "proxy": _proxy_options(proxy)}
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


def _select_all_key() -> str:
    return "Meta+A" if os.name == "posix" and os.uname().sysname == "Darwin" else "Control+A"


async def _is_logged_out(page: Any) -> bool:
    url_low = page.url.lower()
    if any(frag in url_low for frag in _LOGIN_URL_FRAGMENTS):
        return True
    try:
        body_text = await page.evaluate("() => document.body?.innerText || ''")
    except Exception:
        body_text = ""
    if any(text in body_text for text in _LOGIN_TEXTS) and "/profile_v4/" not in url_low:
        return True
    return False


async def _check_media_info_api(context: Any) -> dict[str, Any] | None:
    try:
        resp = await context.request.get(TOUTIAO_MEDIA_INFO_URL, timeout=6_000)
        if not resp.ok:
            return None
        data = await resp.json()
        if isinstance(data, dict) and data.get("code") == 0 and isinstance(data.get("data"), dict):
            return data["data"]
    except Exception:
        return None
    return None


async def toutiao_cookie_auth(account_file: str | Path, *, proxy: str | None = None) -> bool:
    path = Path(account_file)
    if not path.is_file():
        return False
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=True, proxy=proxy))
        try:
            context = await browser.new_context(storage_state=str(path))
            page = await context.new_page()
            page.set_default_timeout(30_000)
            await page.goto(TOUTIAO_VIDEO_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(3000)
            if await _is_logged_out(page):
                return False
            info = await _check_media_info_api(context)
            if info is not None or "/profile_v4/" in page.url.lower():
                from utils.account_identity import extract_and_write_platform_identity
                await extract_and_write_platform_identity("toutiao", page, context, path)
                return True
            return False
        finally:
            await browser.close()


async def toutiao_setup(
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
    if await toutiao_cookie_auth(target, proxy=proxy):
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
            await page.goto(TOUTIAO_LOGIN_URL, wait_until="domcontentloaded", timeout=90_000)
            emit_sau_event("waiting_human", reason="qr_login", message="请在打开的今日头条浏览器窗口完成扫码登录")

            deadline = asyncio.get_running_loop().time() + timeout_seconds
            logged_in = False
            while asyncio.get_running_loop().time() < deadline:
                if "/profile_v4/" in page.url.lower() and not await _is_logged_out(page):
                    info = await _check_media_info_api(context)
                    if info is not None or await page.locator("input[type='file']").count() > 0:
                        logged_in = True
                        break
                    await page.goto(TOUTIAO_VIDEO_URL, wait_until="domcontentloaded", timeout=60_000)
                    await page.wait_for_timeout(1500)
                    if "/profile_v4/" in page.url.lower() and not await _is_logged_out(page):
                        logged_in = True
                        break
                await asyncio.sleep(2.0)

            if not logged_in:
                res = {"success": False, "status": "timeout", "message": "等待今日头条登录超时"}
                return res if return_detail else False

            await _save_state_atomic(context, target)
            from utils.account_identity import extract_and_write_platform_identity
            await extract_and_write_platform_identity("toutiao", page, context, target)
            res = {"success": True, "status": "login_saved", "account_file": str(target)}
            return res if return_detail else True
        finally:
            await browser.close()


class ToutiaoUploader:
    """Publishes video, weitoutiao note, and long article on 今日头条."""

    def __init__(
        self,
        account_file: str | Path,
        *,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        video_file: Path | None = None,
        image_files: list[Path] | None = None,
        content_file: Path | None = None,
        theme: str = "default",
        thumbnail: Path | None = None,
        publish_date: datetime | int = 0,
        prepare_only: bool = False,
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
        self.content_file = Path(content_file) if content_file else None
        self.theme = theme
        self.thumbnail = Path(thumbnail) if thumbnail else None
        self.publish_date = publish_date
        self.prepare_only = prepare_only
        self.proxy = proxy
        self.headless = headless
        self.result_file = Path(result_file) if result_file else None

    async def _first_visible(self, page: Any, selectors: tuple[str, ...]):
        for sel in selectors:
            loc = page.locator(sel).first
            if await loc.count() > 0:
                try:
                    if await loc.is_visible():
                        return loc
                except Exception:
                    continue
        return None

    async def _fill_title_and_desc(self, page: Any) -> None:
        clean_title = (self.title or "").strip()
        if len(clean_title) > 30:
            raise ValueError(f"今日头条视频标题不能超过 30 字（当前 {len(clean_title)} 字），已拒绝自动截断")
        title_box = await self._first_visible(page, _TITLE_SELECTORS)
        if title_box is not None:
            await title_box.click()
            await page.keyboard.press(_select_all_key())
            await page.keyboard.insert_text(clean_title)
            await page.wait_for_timeout(300)

        if self.description:
            desc_box = await self._first_visible(page, _DESC_SELECTORS)
            if desc_box is not None:
                await desc_box.click()
                await page.keyboard.press(_select_all_key())
                await page.keyboard.insert_text(self.description)
                await page.wait_for_timeout(300)

    async def _fill_tags(self, page: Any) -> None:
        if not self.tags:
            return
        if len(self.tags) > 5:
            raise ValueError(f"今日头条视频标签最多支持 5 个（当前 {len(self.tags)} 个），已拒绝自动丢弃")
        tag_input = await self._first_visible(page, _TAG_SELECTORS)
        if tag_input is None:
            return
        tag_chips = page.locator(".hash-tag-editor .arco-tag, .arco-input-tag-tag")
        for tag in self.tags:
            clean = tag.strip().lstrip("#")
            if not clean:
                continue
            tag_input = await self._first_visible(page, _TAG_SELECTORS)
            if tag_input is None:
                break
            before_count = await tag_chips.count()
            await tag_input.click()
            try:
                existing_val = await tag_input.input_value()
            except Exception:
                existing_val = ""
            if existing_val:
                await page.keyboard.press(_select_all_key())
                await page.keyboard.press("Backspace")
                await page.wait_for_timeout(150)
            await page.keyboard.insert_text(clean)
            await page.wait_for_timeout(600)
            await page.keyboard.press("Enter")
            # Wait for Arco tag chip to commit so the next tag does not collide with stale input text.
            committed = False
            deadline = asyncio.get_running_loop().time() + 3.0
            retried_enter = False
            while asyncio.get_running_loop().time() < deadline:
                if await tag_chips.count() > before_count:
                    committed = True
                    break
                elapsed_left = deadline - asyncio.get_running_loop().time()
                if not retried_enter and elapsed_left < 1.8:
                    retried_enter = True
                    opt = page.locator(
                        ".arco-dropdown-popup-visible .arco-dropdown-option, "
                        ".arco-dropdown-open [role='option']"
                    ).first
                    try:
                        if await opt.count() > 0 and await opt.is_visible():
                            await opt.click(timeout=2_000)
                        else:
                            await page.keyboard.press("Enter")
                    except Exception:
                        await page.keyboard.press("Enter")
                await asyncio.sleep(0.15)
            if not committed:
                print(f"[toutiao] tag commit timed out: {clean}", flush=True)
            await page.wait_for_timeout(200)

    async def _last_visible_dialog(self, page: Any):
        dialogs = page.locator(_DIALOG_SELECTOR)
        count = await dialogs.count()
        for idx in range(count - 1, -1, -1):
            candidate = dialogs.nth(idx)
            try:
                if await candidate.is_visible():
                    return candidate
            except Exception:
                continue
        return None

    async def _dismiss_cover_dialogs(self, page: Any) -> None:
        """Best-effort cleanup so a failed/lingering cover modal never masks submit/draft buttons."""
        for _ in range(3):
            dialog = await self._last_visible_dialog(page)
            if dialog is None:
                return
            closed = False
            try:
                close_btn = dialog.locator(_DIALOG_CLOSE_SELECTOR).first
                if await close_btn.count() > 0 and await close_btn.is_visible():
                    await close_btn.click(timeout=2_000)
                    closed = True
            except Exception:
                pass
            if not closed:
                try:
                    cancel_btn = dialog.get_by_role("button", name="取消").last
                    if await cancel_btn.count() > 0 and await cancel_btn.is_visible():
                        await cancel_btn.click(timeout=2_000)
                        closed = True
                except Exception:
                    pass
            if not closed:
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
            await page.wait_for_timeout(400)

    async def _upload_cover(self, page: Any) -> None:
        if not self.thumbnail or not self.thumbnail.is_file():
            return
        opened_dialog = False
        try:
            trigger = page.get_by_text("上传封面", exact=True).first
            if await trigger.count() == 0:
                trigger = page.get_by_text("上传封面", exact=False).first
            if await trigger.count() == 0:
                return
            await trigger.click(timeout=5_000)
            opened_dialog = True
            await page.wait_for_timeout(800)

            dialog = await self._last_visible_dialog(page)
            if dialog is None:
                raise RuntimeError("点击「上传封面」后未检测到封面弹窗")

            local_tab = dialog.get_by_text("本地上传", exact=True).last
            if await local_tab.count() > 0:
                await local_tab.click(timeout=5_000)
                await page.wait_for_timeout(500)

            img_input = dialog.locator(
                "input[type='file'][accept*='image'], input[type='file'][accept*='.png'], "
                "input[type='file'][accept*='.jpg'], input[type='file'][accept*='.jpeg']"
            ).first
            if await img_input.count() == 0:
                raise RuntimeError("封面弹窗中未找到本地图片上传控件")
            await img_input.set_input_files(str(self.thumbnail.resolve()))

            # Wait for the cover editor confirm button to appear after local upload.
            editor_deadline = asyncio.get_running_loop().time() + 10.0
            editor_ready = False
            while asyncio.get_running_loop().time() < editor_deadline:
                dialog = await self._last_visible_dialog(page)
                if dialog is None:
                    editor_ready = True
                    break
                for btn_name in ("确定", "完成", "确认"):
                    confirm = dialog.get_by_role("button", name=btn_name)
                    if await confirm.count() > 0 and await confirm.last.is_visible():
                        editor_ready = True
                        break
                if editor_ready:
                    break
                await asyncio.sleep(0.3)

            # Confirm up to 3 stacked modal steps (e.g. cover editor "确定" -> final confirm "确定").
            for _ in range(3):
                dialog = await self._last_visible_dialog(page)
                if dialog is None:
                    break
                clicked_confirm = False
                for btn_name in ("确定", "完成", "确认"):
                    confirm = dialog.get_by_role("button", name=btn_name)
                    if await confirm.count() > 0 and await confirm.last.is_visible():
                        await confirm.last.click(timeout=5_000)
                        await page.wait_for_timeout(900)
                        clicked_confirm = True
                        break
                if not clicked_confirm:
                    break

            if await self._last_visible_dialog(page) is not None:
                raise RuntimeError("封面确认后弹窗仍未关闭")
            print("[toutiao] cover uploaded", flush=True)
        except Exception as exc:
            print(f"[toutiao] cover upload skipped: {exc}", flush=True)
        finally:
            if opened_dialog:
                await self._dismiss_cover_dialogs(page)

    async def _configure_schedule_and_submit(self, page: Any, desired: datetime) -> None:
        opener = page.locator(".video-batch-footer .action-footer-btn.timer").first
        await opener.wait_for(state="visible", timeout=10_000)
        await opener.click()
        modal = page.locator(".common-timing-picker.video-publish-timer-picker").first
        await modal.wait_for(state="visible", timeout=8_000)

        for selector, name in (
            (".day-select", f"{desired.month:02d}月{desired.day:02d}日"),
            (".hour-select", str(desired.hour)),
            (".minute-select", str(desired.minute)),
        ):
            field = modal.locator(selector).first
            await field.click()
            choice = page.get_by_role("option", name=name, exact=True).first
            if await choice.count() == 0:
                choice = page.locator(".byte-select-option").filter(
                    has_text=re.compile("^" + re.escape(name) + "$")
                ).first
            await choice.click(timeout=5_000)

        confirm_btn = page.locator("button, [role='button']").filter(
            has_text=re.compile(r"^\s*定时发布\s*$")
        ).last
        await commit_click(page, confirm_btn, message="即将点击今日头条定时发布按钮", timeout=10_000)

    async def _wait_for_success(self, page: Any, timeout_seconds: int = 45) -> bool:
        deadline = asyncio.get_running_loop().time() + confirm_seconds(timeout_seconds)
        while asyncio.get_running_loop().time() < deadline:
            text = await page.evaluate("() => document.body?.innerText || ''")
            if any(marker in text for marker in _SUCCESS_TEXTS):
                return True
            if "/manage" in page.url.lower() or "/content" in page.url.lower():
                return True
            await asyncio.sleep(1.0)
        return False

    async def _upload_video(self, playwright: Playwright) -> dict[str, Any]:
        if not self.video_file or not self.video_file.is_file():
            raise FileNotFoundError(f"Video file not found: {self.video_file}")
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=self.headless, proxy=self.proxy))
        try:
            context = await browser.new_context(storage_state=str(self.account_file))
            page = await context.new_page()
            page.set_default_timeout(30_000)
            emit_sau_event("progress", percent=20, phase="navigating")
            await page.goto(TOUTIAO_VIDEO_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(2500)
            if await _is_logged_out(page):
                raise RuntimeError("Toutiao cookie is missing or expired, please login again")

            emit_sau_event("progress", percent=35, phase="uploading")
            file_input = page.locator("input[type='file']").first
            await file_input.wait_for(state="attached", timeout=30_000)
            await file_input.set_input_files(str(self.video_file.resolve()))

            # Wait for title form to appear
            deadline = asyncio.get_running_loop().time() + 120
            while asyncio.get_running_loop().time() < deadline:
                if await self._first_visible(page, _TITLE_SELECTORS) is not None:
                    break
                await asyncio.sleep(1.0)

            emit_sau_event("progress", percent=60, phase="filling_metadata")
            await self._fill_title_and_desc(page)
            await self._fill_tags(page)
            await self._upload_cover(page)

            if self.prepare_only:
                await self._save_draft_and_confirm(page, kind="视频")
                await _save_state_atomic(context, self.account_file)
                res = {"platform": "toutiao", "status": "draft", "work_url": page.url}
                _write_result(self.result_file, res)
                return res

            if isinstance(self.publish_date, datetime):
                await self._configure_schedule_and_submit(page, self.publish_date)
            else:
                submit_btn = page.locator(".video-batch-footer .submit").first
                if await submit_btn.count() == 0:
                    submit_btn = page.get_by_role("button", name=re.compile(r"^(发布|立即发布)$")).first
                await submit_btn.wait_for(state="visible", timeout=20_000)
                from utils.publish_helpers import (
                    dismiss_platform_interstitials,
                    finalize_stop_before_commit,
                    is_stop_before_commit,
                )
                await dismiss_platform_interstitials(page, "toutiao")
                if is_stop_before_commit():
                    return await finalize_stop_before_commit(
                        page,
                        platform="toutiao",
                        publish_btn=submit_btn,
                        checks={"title": self.title},
                        result_file=self.result_file,
                    )
                await commit_click(page, submit_btn, message="即将点击今日头条发布按钮", timeout=10_000)

            if not await self._wait_for_success(page):
                raise RuntimeError("Toutiao publish confirmation timeout; verify creator studio before retrying")

            await _save_state_atomic(context, self.account_file)
            res = {"platform": "toutiao", "status": "success", "work_url": page.url}
            _write_result(self.result_file, res)
            return res
        finally:
            await browser.close()

    async def _upload_note(self, playwright: Playwright) -> dict[str, Any]:
        if not self.image_files:
            raise ValueError("Toutiao note upload requires at least one image")
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=self.headless, proxy=self.proxy))
        try:
            context = await browser.new_context(storage_state=str(self.account_file))
            page = await context.new_page()
            page.set_default_timeout(30_000)
            emit_sau_event("progress", percent=20, phase="navigating")
            await page.goto(TOUTIAO_NOTE_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(2500)
            if await _is_logged_out(page):
                raise RuntimeError("Toutiao cookie is missing or expired, please login again")

            emit_sau_event("progress", percent=45, phase="filling_metadata")
            editor = page.locator('.ProseMirror, [contenteditable="true"]').first
            await editor.wait_for(state="visible", timeout=20_000)
            await editor.click()
            body = f"{self.title}\n{self.description}".strip() if self.description else self.title
            if self.tags:
                tag_str = " ".join(f"#{t.strip().lstrip('#')}" for t in self.tags if t.strip())
                body = f"{body}\n{tag_str}".strip()
            await page.keyboard.insert_text(body)

            emit_sau_event("progress", percent=65, phase="uploading")
            img_input = page.locator("input[type='file'][accept*='image']").first
            await img_input.wait_for(state="attached", timeout=15_000)
            await img_input.set_input_files([str(p.resolve()) for p in self.image_files])
            await page.wait_for_timeout(2500)

            if self.prepare_only:
                await self._save_draft_and_confirm(page, kind="微头条")
                await _save_state_atomic(context, self.account_file)
                res = {"platform": "toutiao", "status": "draft", "work_url": page.url}
                _write_result(self.result_file, res)
                return res

            pub_btn = page.get_by_role("button", name=re.compile(r"^(发布|发表)$")).first
            await pub_btn.wait_for(state="visible", timeout=15_000)
            await commit_click(page, pub_btn, message="即将点击今日头条微头条发布按钮", timeout=10_000)
            if not await self._wait_for_success(page):
                raise RuntimeError("Toutiao note publish confirmation timeout")

            await _save_state_atomic(context, self.account_file)
            res = {"platform": "toutiao", "status": "success", "work_url": page.url}
            _write_result(self.result_file, res)
            return res
        finally:
            await browser.close()

    async def _upload_article(self, playwright: Playwright) -> dict[str, Any]:
        if not self.content_file or not self.content_file.is_file():
            raise FileNotFoundError(f"Article file not found: {self.content_file}")
        clean_title = (self.title or "").strip()
        if len(clean_title) > 30:
            raise ValueError(f"今日头条文章标题不能超过 30 字（当前 {len(clean_title)} 字），已拒绝自动截断")
        article_theme = (
            (self.theme or "default")
            if self.content_file.suffix.lower() in {".md", ".markdown"}
            else None
        )
        doc = load_article(self.content_file, theme=article_theme)
        if doc.images:
            raise ValueError(
                f"今日头条文章暂不支持自动上传正文内嵌本地图片（检测到 {len(doc.images)} 张），请移除正文内嵌图片后再发布"
            )
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=self.headless, proxy=self.proxy))
        try:
            context = await browser.new_context(storage_state=str(self.account_file))
            page = await context.new_page()
            page.set_default_timeout(30_000)
            emit_sau_event("progress", percent=20, phase="navigating")
            await page.goto(TOUTIAO_ARTICLE_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(2500)
            if await _is_logged_out(page):
                raise RuntimeError("Toutiao cookie is missing or expired, please login again")

            emit_sau_event("progress", percent=45, phase="filling_metadata")
            title_box = page.locator("textarea[placeholder*='标题'], input[placeholder*='标题']").first
            await title_box.wait_for(state="visible", timeout=20_000)
            await title_box.click()
            await page.keyboard.press(_select_all_key())
            await page.keyboard.insert_text(clean_title)

            editor = page.locator('.ProseMirror, [contenteditable="true"]').first
            await editor.wait_for(state="visible", timeout=20_000)
            await editor.click()
            await editor.evaluate(
                """(el, html) => {
                    el.focus();
                    document.execCommand('insertHTML', false, html);
                }""",
                doc.content_html,
            )
            await page.wait_for_timeout(1200)
            if self.thumbnail:
                await self._upload_cover(page)

            if self.prepare_only:
                await self._save_draft_and_confirm(page, kind="文章")
                await _save_state_atomic(context, self.account_file)
                res = {"platform": "toutiao", "status": "draft", "work_url": page.url}
                _write_result(self.result_file, res)
                return res

            pub_btn = page.get_by_role("button", name=re.compile(r"^(预览并发布|发布|发表)$")).first
            await pub_btn.wait_for(state="visible", timeout=15_000)
            await commit_click(page, pub_btn, message="即将点击今日头条文章发布按钮", timeout=10_000)
            await page.wait_for_timeout(1200)
            confirm_btn = page.get_by_role("button", name=re.compile(r"^(确认发布|发布)$")).last
            if (
                not is_manual_publish()
                and await confirm_btn.count() > 0
                and await confirm_btn.is_visible()
            ):
                await confirm_btn.click(timeout=10_000)
            if not await self._wait_for_success(page):
                raise RuntimeError("Toutiao article publish confirmation timeout")

            await _save_state_atomic(context, self.account_file)
            res = {"platform": "toutiao", "status": "success", "work_url": page.url}
            _write_result(self.result_file, res)
            return res
        finally:
            await browser.close()

    async def _save_draft_and_confirm(self, page: Any, *, kind: str) -> None:
        draft_btn = page.get_by_role("button", name=re.compile(r"^(存草稿|保存草稿|保存至草稿箱)$")).first
        if await draft_btn.count() == 0:
            raise RuntimeError(f"今日头条{kind}页面未找到「存草稿/保存草稿」按钮，无法确认平台草稿已保存")
        await draft_btn.wait_for(state="visible", timeout=10_000)
        await draft_btn.click(timeout=10_000)
        deadline = asyncio.get_running_loop().time() + 15.0
        while asyncio.get_running_loop().time() < deadline:
            cur_url = page.url or ""
            if "draft" in cur_url.lower():
                return
            try:
                body_text = await page.evaluate("() => document.body?.innerText || ''")
                if any(tok in body_text for tok in ("已保存至草稿", "草稿保存成功", "已存草稿", "保存成功")):
                    return
            except Exception:
                pass
            await asyncio.sleep(0.5)
        raise RuntimeError(f"今日头条{kind}草稿保存确认超时，未检测到保存成功信号")

    async def upload_video(self) -> dict[str, Any]:
        async with async_playwright() as playwright:
            return await self._upload_video(playwright)

    async def upload_note(self) -> dict[str, Any]:
        async with async_playwright() as playwright:
            return await self._upload_note(playwright)

    async def upload_article(self) -> dict[str, Any]:
        async with async_playwright() as playwright:
            return await self._upload_article(playwright)
