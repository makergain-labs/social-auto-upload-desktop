"""Threads independent web session and video/image publishing via patchright."""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from patchright.async_api import Playwright, async_playwright

from conf import LOCAL_CHROME_PATH, YT_PROXY
from utils.sau_events import emit_sau_event

THREADS_HOME_URL = "https://www.threads.com/"
THREADS_LOGIN_URL = "https://www.threads.com/login"
THREADS_PROXY = os.environ.get("SAU_THREADS_PROXY") or YT_PROXY

_CREATE_SELECTOR = (
    'svg[aria-label="创建"], svg[aria-label="Create"], '
    '[role="button"]:has-text("发帖"), [role="button"]:has-text("Post")'
)
_POST_BTN_SELECTORS = (
    'div[role="dialog"] [role="button"]:text-is("发布")',
    'div[role="dialog"] button:text-is("发布")',
    'div[role="dialog"] [role="button"]:text-is("Post")',
    'div[role="dialog"] button:text-is("Post")',
)
_POST_URL_RE = re.compile(r"https?://(?:www\.)?threads\.(?:com|net)/[^/\s\"']+/post/[\w-]+", re.IGNORECASE)


async def _verify_expected_threads_uid(context, page: Page) -> str | None:
    expected_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
    if not expected_uid:
        return None
    cookies = await context.cookies()
    threads_ids: set[str] = set()
    ig_ids: set[str] = set()
    for ck in cookies:
        if str(ck.get("name") or "") != "ds_user_id":
            continue
        domain = str(ck.get("domain") or "").strip().lower().lstrip(".")
        val = str(ck.get("value") or "").strip()
        if not val:
            continue
        if domain in {"threads.net", "threads.com"} or domain.endswith((".threads.net", ".threads.com")):
            threads_ids.add(val)
        elif domain == "instagram.com" or domain.endswith(".instagram.com"):
            ig_ids.add(val)
    if len(threads_ids) > 1 or (threads_ids and ig_ids and threads_ids != ig_ids):
        raise RuntimeError("检测到 Threads 与 Instagram 会话身份冲突，已阻止发布")
    if expected_uid.startswith("threads:"):
        exp_handle = expected_uid.removeprefix("threads:").strip().lstrip("@").lower()
        actual_handle = ""
        try:
            prof = page.locator("a[href^='/@'][aria-label*='个人主页'], a[href^='/@'][aria-label*='Profile']").first
            if await prof.count() > 0:
                href = await prof.get_attribute("href") or ""
                if href.startswith("/@"):
                    actual_handle = href.split("?", 1)[0].strip("/").lstrip("@").lower()
        except Exception:
            actual_handle = ""
        if not actual_handle or actual_handle != exp_handle:
            raise RuntimeError(
                f"Threads 当前账号（@{actual_handle or '未知'}）与绑定账号（@{exp_handle}）不一致，已阻止发布"
            )
        return expected_uid
    if len(threads_ids) != 1 or next(iter(threads_ids)) != expected_uid:
        actual = next(iter(threads_ids)) if len(threads_ids) == 1 else "未知"
        raise RuntimeError(
            f"Threads 当前账号（{actual}）与绑定 UID（{expected_uid}）不一致，已阻止发布"
        )
    return expected_uid


def _proxy_options(proxy: str | None) -> dict[str, str] | None:
    address = (THREADS_PROXY if proxy is None else proxy) or ""
    address = address.strip()
    return {"server": address} if address else None


def _launch_kwargs(*, headless: bool, proxy: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"headless": headless, "proxy": _proxy_options(proxy)}
    if LOCAL_CHROME_PATH and Path(LOCAL_CHROME_PATH).is_file():
        kwargs["executable_path"] = LOCAL_CHROME_PATH
    else:
        kwargs["channel"] = "chrome"
    if not headless:
        kwargs["args"] = ["--start-maximized"]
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


def _compose_body(title: str, description: str, tags: list[str]) -> str:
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
        low = body.lower()
        missing = [tok for tok in tag_tokens if tok.lower() not in low]
        if missing:
            body = (body + "\n" + " ".join(missing)).strip() if body else " ".join(missing)
    return body


async def _is_logged_in(page: Any) -> bool:
    if "/login" in page.url.lower():
        return False
    return await page.locator(_CREATE_SELECTOR).count() > 0


async def _upload_in_progress(page: Any) -> bool:
    if await page.locator('div[role="dialog"] [role="progressbar"]').count() > 0:
        return True
    try:
        return bool(
            await page.evaluate(
                """() => {
                    const dlg = document.querySelector('div[role="dialog"]');
                    return /正在上传|上传中|Uploading/i.test(dlg?.innerText || '');
                }"""
            )
        )
    except Exception:
        return False


async def threads_cookie_auth(account_file: str | Path, *, proxy: str | None = None) -> bool:
    path = Path(account_file)
    if not path.is_file():
        return False
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=True, proxy=proxy))
        try:
            context = await browser.new_context(storage_state=str(path))
            page = await context.new_page()
            page.set_default_timeout(30_000)
            await page.goto(THREADS_HOME_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(3500)
            ok = await _is_logged_in(page)
            if ok:
                from utils.account_identity import extract_and_write_platform_identity
                await extract_and_write_platform_identity(
                    "threads", page, context, path, allow_fallback_goto=False
                )
            return ok
        finally:
            await browser.close()


async def threads_setup(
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
    if await threads_cookie_auth(target, proxy=proxy):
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
            await page.goto(THREADS_LOGIN_URL, wait_until="domcontentloaded", timeout=90_000)
            emit_sau_event("waiting_human", reason="qr_login", message="请在打开的 Threads 浏览器窗口完成登录")

            deadline = asyncio.get_running_loop().time() + timeout_seconds
            logged_in = False
            while asyncio.get_running_loop().time() < deadline:
                if await _is_logged_in(page):
                    logged_in = True
                    break
                await asyncio.sleep(2.0)

            if not logged_in:
                res = {"success": False, "status": "timeout", "message": "等待 Threads 登录超时"}
                return res if return_detail else False

            await _save_state_atomic(context, target)
            from utils.account_identity import extract_and_write_platform_identity
            await extract_and_write_platform_identity(
                "threads", page, context, target, allow_fallback_goto=False
            )
            res = {"success": True, "status": "login_saved", "account_file": str(target)}
            return res if return_detail else True
        finally:
            await browser.close()


class ThreadsUploader:
    """Publishes video or image posts on Threads."""

    def __init__(
        self,
        account_file: str | Path,
        *,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        video_file: Path | None = None,
        image_files: list[Path] | None = None,
        proxy: str | None = None,
        headless: bool = False,
        result_file: Path | None = None,
    ) -> None:
        self.account_file = Path(account_file)
        self.title = title
        self.description = description
        self.tags = list(tags or [])
        self.video_file = Path(video_file) if video_file else None
        self.image_files = [Path(p) for p in (image_files or [])]
        self.proxy = proxy
        self.headless = headless
        self.result_file = Path(result_file) if result_file else None

    async def _run(self, playwright: Playwright) -> dict[str, Any]:
        files = [self.video_file] if self.video_file else list(self.image_files)
        if not files:
            raise ValueError("Threads upload requires a video file or at least one image file")

        browser = await playwright.chromium.launch(**_launch_kwargs(headless=self.headless, proxy=self.proxy))
        try:
            context = await browser.new_context(storage_state=str(self.account_file))
            page = await context.new_page()
            page.set_default_timeout(30_000)

            emit_sau_event("progress", percent=20, phase="navigating")
            await page.goto(THREADS_HOME_URL, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(2500)
            if not await _is_logged_in(page):
                raise RuntimeError("Threads cookie is missing or expired, please login again")
            await _verify_expected_threads_uid(context, page)

            create_btn = page.locator(_CREATE_SELECTOR).first
            await create_btn.wait_for(state="visible", timeout=25_000)
            await create_btn.click(timeout=8_000)

            emit_sau_event("progress", percent=40, phase="filling_metadata")
            box = page.locator('div[role="dialog"] [contenteditable="true"]').first
            await box.wait_for(state="visible", timeout=15_000)
            await box.click()
            body = _compose_body(self.title, self.description, self.tags)
            lines = body.split("\n")
            for idx, line in enumerate(lines):
                if line:
                    await page.keyboard.insert_text(line)
                if idx < len(lines) - 1:
                    await page.keyboard.press("Enter")
                await page.wait_for_timeout(50)

            emit_sau_event("progress", percent=55, phase="uploading")
            file_input = page.locator('div[role="dialog"] input[type="file"]').first
            await file_input.wait_for(state="attached", timeout=15_000)
            str_files = [str(f.resolve()) for f in files]
            await file_input.set_input_files(str_files if len(str_files) > 1 else str_files[0])

            deadline = asyncio.get_running_loop().time() + 180
            preview_seen = False
            media_ready = False
            while asyncio.get_running_loop().time() < deadline:
                has_media = (
                    await page.locator('div[role="dialog"] video, div[role="dialog"] img').count() > 0
                )
                in_prog = await _upload_in_progress(page)
                if has_media:
                    preview_seen = True
                if preview_seen and not in_prog:
                    media_ready = True
                    break
                await asyncio.sleep(1.5)

            if not media_ready:
                raise RuntimeError("Threads media upload/preview timed out before ready; aborting to avoid text-only post")

            post_btn = None
            for sel in _POST_BTN_SELECTORS:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    post_btn = loc
                    break
            if post_btn is None:
                raise RuntimeError("Threads publish button not found in composer dialog")

            pre_links: set[str] = set()
            try:
                existing_links = await page.evaluate(
                    "() => Array.from(document.querySelectorAll('a[href*=\"/post/\"]')).map(a => a.href)"
                )
                for href in existing_links or []:
                    m = _POST_URL_RE.search(str(href))
                    if m:
                        pre_links.add(m.group(0))
            except Exception:
                pass
            own_handle = ""
            try:
                prof_href = await page.evaluate(
                    "() => { const a = document.querySelector('a[href^=\"/@\"]'); return a ? a.getAttribute('href') : ''; }"
                )
                if isinstance(prof_href, str) and prof_href.startswith("/@"):
                    own_handle = prof_href.split("/", 2)[1].lstrip("@").lower()
            except Exception:
                own_handle = ""

            from utils.manual_publish import commit_click, confirm_seconds

            await _verify_expected_threads_uid(context, page)
            await commit_click(page, post_btn, message="即将点击 Threads 发布按钮", timeout=10_000)

            work_url = None
            end = asyncio.get_running_loop().time() + confirm_seconds(60)
            confirmed = False
            while asyncio.get_running_loop().time() < end:
                body_text = await page.evaluate("() => document.body?.innerText || ''")
                if "已发布" in body_text or "Posted" in body_text:
                    confirmed = True
                    break
                if await page.locator('div[role="dialog"]').count() == 0:
                    confirmed = True
                    break
                await asyncio.sleep(1.0)

            if not confirmed:
                raise RuntimeError("Threads publish confirmation timeout; check account before retrying")

            html_links = await page.evaluate(
                "() => Array.from(document.querySelectorAll('a[href*=\"/post/\"]')).map(a => a.href)"
            )
            for href in html_links or []:
                m = _POST_URL_RE.search(str(href))
                if not m:
                    continue
                cand = m.group(0)
                if cand in pre_links:
                    continue
                if own_handle and f"/@{own_handle}/" not in cand.lower():
                    continue
                work_url = cand
                break
            work_id = work_url.rstrip("/").split("/")[-1] if work_url else None

            await _save_state_atomic(context, self.account_file)
            result = {
                "platform": "threads",
                "status": "success",
                "work_id": work_id,
                "work_url": work_url,
            }
            _write_result(self.result_file, result)
            return result
        finally:
            await browser.close()

    async def upload(self) -> dict[str, Any]:
        async with async_playwright() as playwright:
            return await self._run(playwright)
