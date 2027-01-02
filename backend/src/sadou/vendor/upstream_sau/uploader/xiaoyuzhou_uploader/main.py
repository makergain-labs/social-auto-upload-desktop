# -*- coding: utf-8 -*-
"""Xiaoyuzhou (小宇宙播客 / podcaster.xiaoyuzhoufm.com) audio episode uploader & login helper."""

from __future__ import annotations

import json
import os
import platform
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from patchright.async_api import Page, async_playwright

from utils import login_check
from conf import LOCAL_CHROME_PATH, YT_PROXY
from utils.log import xiaoyuzhou_logger
from utils.sau_events import emit_sau_event
from utils.web_schedule import ensure_web_schedule, set_web_schedule

XIAOYUZHOU_LOGIN_URL = "https://podcaster.xiaoyuzhoufm.com/podcast"
XIAOYUZHOU_CREATOR_URL = "https://podcaster.xiaoyuzhoufm.com/podcast"
XIAOYUZHOU_AUDIO_EXTENSIONS = frozenset({".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"})

_CREATE_EPISODE_SELECTORS = (
    "button:has-text('创建单集')",
    "a:has-text('创建单集')",
    "button:has-text('发布单集')",
    "a:has-text('发布单集')",
    "button:has-text('新建单集')",
    "a:has-text('新建单集')",
    "button:has-text('上传音频')",
)
_TITLE_SELECTORS = (
    "input[placeholder*='单集标题']",
    "input[placeholder*='标题']",
    "textarea[placeholder*='标题']",
)
_SHOWNOTES_SELECTORS = (
    "div[contenteditable='true']",
    "textarea[placeholder*='简介']",
    "textarea[placeholder*='Shownotes']",
    "textarea[placeholder*='单集']",
)
_SUCCESS_TEXTS = ("发布成功", "已发布", "定时发布成功", "草稿已保存", "保存成功")


def _desktop_chrome_ua() -> str:
    norm = platform.system().lower()
    if norm == "darwin":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif norm == "windows":
        os_token = "Windows NT 10.0; Win64; x64"
    else:
        os_token = "X11; Linux x86_64"
    return (
        f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
    )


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


def _is_on_podcaster_dashboard(url: str) -> bool:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    path = (parts.path or "").lower()
    if host != "podcaster.xiaoyuzhoufm.com":
        return False
    if "/login" in path or "/signin" in path:
        return False
    return True


async def _is_logged_in(page: Page) -> bool:
    if not _is_on_podcaster_dashboard(page.url):
        return False
    try:
        body_text = await page.evaluate("() => document.body?.innerText || ''")
    except Exception:
        body_text = ""
    if "统一身份认证" in body_text or ("手机号登录" in body_text and "验证码" in body_text):
        return False
    return True


async def xiaoyuzhou_cookie_auth(account_file: str | Path, *, proxy: str | None = None) -> bool:
    """Verify whether saved Xiaoyuzhou podcaster cookies/storage remain valid."""
    path = Path(account_file)
    if not path.is_file():
        return False
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=True, proxy=proxy))
        try:
            context = await browser.new_context(
                storage_state=str(path),
                user_agent=_desktop_chrome_ua(),
                locale="zh-CN",
            )
            page = await context.new_page()
            page.set_default_timeout(30_000)
            await page.goto(XIAOYUZHOU_CREATOR_URL, wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(3500)
            if await _is_logged_in(page):
                from utils.account_identity import extract_and_write_platform_identity

                await extract_and_write_platform_identity(
                    "xiaoyuzhou", page, context, path, logger=xiaoyuzhou_logger
                )
                return True
            return False
        except Exception as exc:
            xiaoyuzhou_logger.warning(f"小宇宙登录态核验异常: {exc}")
            login_check.inconclusive(exc)
            return False
        finally:
            await browser.close()


async def xiaoyuzhou_setup(
    account_file: str | Path,
    *,
    handle: bool = False,
    proxy: str | None = None,
    headless: bool = False,
    return_detail: bool = False,
    timeout_seconds: int = 900,
):
    """Validate Xiaoyuzhou cookies or open an interactive login browser window."""
    target = Path(account_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    if await xiaoyuzhou_cookie_auth(target, proxy=proxy):
        res = {"success": True, "status": "cookie_valid", "account_file": str(target)}
        return res if return_detail else True
    if not handle:
        res = {"success": False, "status": "cookie_invalid", "account_file": str(target)}
        return res if return_detail else False

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_launch_kwargs(headless=headless, proxy=proxy))
        try:
            context = await browser.new_context(
                no_viewport=not headless,
                user_agent=_desktop_chrome_ua() if headless else None,
                locale="zh-CN",
            )
            page = await context.new_page()
            await page.goto(XIAOYUZHOU_LOGIN_URL, wait_until="domcontentloaded", timeout=60_000)
            emit_sau_event(
                "waiting_human",
                reason="qr_login",
                message="请在弹出的小宇宙统一身份认证页面完成扫码或手机号登录，完成后会自动保存",
            )
            xiaoyuzhou_logger.info("请在弹出的浏览器中登录小宇宙主播后台（podcaster.xiaoyuzhoufm.com）")
            max_checks = max(30, int(timeout_seconds // 2))
            for _ in range(max_checks):
                await page.wait_for_timeout(2000)
                if await _is_logged_in(page):
                    await page.wait_for_timeout(2000)
                    await _save_state_atomic(context, target)
                    from utils.account_identity import extract_and_write_platform_identity

                    await extract_and_write_platform_identity(
                        "xiaoyuzhou", page, context, target, logger=xiaoyuzhou_logger
                    )
                    xiaoyuzhou_logger.success(f"小宇宙主播后台登录成功，凭证已保存: {target}")
                    res = {
                        "success": True,
                        "status": "logged_in",
                        "message": "小宇宙主播后台登录成功，凭证已保存",
                        "account_file": str(target),
                    }
                    return res if return_detail else True
            res = {
                "success": False,
                "status": "timeout",
                "message": "等待小宇宙主播后台登录超时",
                "account_file": str(target),
            }
            return res if return_detail else False
        finally:
            await browser.close()


async def _find_first_visible(page: Page, selectors: tuple[str, ...], timeout_ms: int = 1500):
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if await loc.is_visible(timeout=timeout_ms):
                return loc
        except Exception:
            continue
    return None


def _extract_podcast_id(href_or_url: str) -> str | None:
    """Extract podcast ID from /podcast/<id>..., ignoring /podcast/create."""
    if not href_or_url:
        return None
    m = re.search(r"/podcast/([a-zA-Z0-9_-]+)", href_or_url)
    if not m:
        return None
    pid = m.group(1)
    if pid.lower() in {"create", "new", "edit", "setting"}:
        return None
    return pid


async def _dismiss_xiaoyuzhou_popups(page: Page) -> list[str]:
    """Dismiss non-blocking Xiaoyuzhou popups/QR help cards that can obscure footer controls."""
    dismissed: list[str] = []
    for sel in ("button:has-text('稍后再说')", "button:has-text('我知道了')"):
        try:
            loc = page.locator(sel).first
            if await loc.count() > 0 and await loc.is_visible(timeout=800):
                await loc.click(timeout=2000)
                dismissed.append(sel)
                await page.wait_for_timeout(300)
        except Exception:
            continue
    return dismissed


async def _click_past_popups(page: Page, target: Any, *, attempts: int = 4) -> None:
    """点输入框；弹窗可能晚几秒才冒出来，被挡住时先关弹窗再点，不干等 45 秒。"""
    for attempt in range(1, attempts + 1):
        await _dismiss_xiaoyuzhou_popups(page)
        try:
            await target.click(timeout=5000)
            return
        except Exception:
            if attempt == attempts:
                raise


async def _resolve_episode_create_url(page: Page, channel_name: str | None) -> str | None:
    """Resolve https://podcaster.xiaoyuzhoufm.com/podcast/<pid>/episode/create from current page."""
    cur_pid = _extract_podcast_id(str(getattr(page, "url", "") or ""))
    if cur_pid:
        return f"https://podcaster.xiaoyuzhoufm.com/podcast/{cur_pid}/episode/create"

    # Prefer named podcast card if channel_name is specified.
    if channel_name:
        try:
            named_links = page.locator(f"a[href*='/podcast/']:has-text('{channel_name}')")
            cnt = await named_links.count()
            for idx in range(cnt):
                href = (await named_links.nth(idx).get_attribute("href")) or ""
                pid = _extract_podcast_id(href)
                if pid:
                    return f"https://podcaster.xiaoyuzhoufm.com/podcast/{pid}/episode/create"
        except Exception:
            pass

    # Otherwise pick the first podcast link that is not /podcast/create.
    try:
        links = page.locator("a[href*='/podcast/']")
        cnt = await links.count()
        for idx in range(cnt):
            href = (await links.nth(idx).get_attribute("href")) or ""
            pid = _extract_podcast_id(href)
            if pid:
                return f"https://podcaster.xiaoyuzhoufm.com/podcast/{pid}/episode/create"
    except Exception:
        pass
    return None


class XiaoyuzhouAudio:
    """Upload and publish one podcast audio episode to Xiaoyuzhou podcaster console."""

    def __init__(
        self,
        title: str,
        audio_path: str | Path,
        account_file: str | Path,
        *,
        description: str = "",
        tags: list[str] | None = None,
        thumbnail_path: str | Path | None = None,
        channel_name: str | None = None,
        publish_date: datetime | None = None,
        prepare_only: bool = False,
        proxy: str | None = None,
        result_file: str | Path | None = None,
        headless: bool = True,
    ) -> None:
        p = Path(audio_path)
        if not p.is_file():
            raise FileNotFoundError(f"音频文件不存在: {p}")
        if p.suffix.lower() not in XIAOYUZHOU_AUDIO_EXTENSIONS:
            raise ValueError(
                f"不支持的音频格式: {p.suffix}，当前支持: {', '.join(sorted(XIAOYUZHOU_AUDIO_EXTENSIONS))}"
            )
        self.file_path = p
        self.title = (title or "").strip()[:100]
        self.account_file = Path(account_file)
        self.description = (description or "").strip()[:10000]
        self.tags = [t.strip().lstrip("#") for t in (tags or []) if t.strip()][:5]
        self.thumbnail_path = Path(thumbnail_path) if thumbnail_path else None
        if self.thumbnail_path is not None and not self.thumbnail_path.is_file():
            raise FileNotFoundError(f"封面图片不存在: {self.thumbnail_path}")
        self.channel_name = (channel_name or "").strip() or None
        self.publish_date = publish_date
        self.prepare_only = bool(prepare_only)
        self.proxy = proxy
        self.result_file = Path(result_file) if result_file else None
        self.headless = bool(headless)

    async def main(self) -> dict[str, Any]:
        if not self.account_file.is_file():
            raise RuntimeError("小宇宙登录态不存在，请先扫码登录")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                **_launch_kwargs(headless=self.headless, proxy=self.proxy)
            )
            try:
                ctx_kwargs: dict[str, Any] = {
                    "storage_state": str(self.account_file),
                    "locale": "zh-CN",
                }
                if self.headless:
                    ctx_kwargs["user_agent"] = _desktop_chrome_ua()
                context = await browser.new_context(**ctx_kwargs)
                page = await context.new_page()
                page.set_default_timeout(45_000)
                emit_sau_event("progress", percent=10, phase="preparing", message="正在打开小宇宙主播后台")
                await page.goto(XIAOYUZHOU_CREATOR_URL, wait_until="domcontentloaded", timeout=60_000)
                await page.wait_for_timeout(3500)
                if not await _is_logged_in(page):
                    raise RuntimeError("小宇宙登录态已失效，请重新登录")

                await _dismiss_xiaoyuzhou_popups(page)

                if "/episode/create" not in page.url:
                    create_url = await _resolve_episode_create_url(page, self.channel_name)
                    if create_url:
                        xiaoyuzhou_logger.info(f"直达小宇宙创建单集页面: {create_url}")
                        await page.goto(create_url, wait_until="domcontentloaded", timeout=60_000)
                        await page.wait_for_timeout(3000)
                    else:
                        # Fallback to clicking through podcast list -> episode list -> create button.
                        if self.channel_name:
                            show_loc = page.locator(f"text={self.channel_name}").first
                            try:
                                if await show_loc.is_visible(timeout=3000):
                                    await show_loc.click()
                                    await page.wait_for_timeout(2000)
                            except Exception:
                                pass
                        create_btn = await _find_first_visible(page, _CREATE_EPISODE_SELECTORS, timeout_ms=2500)
                        if create_btn is None:
                            episode_nav = page.locator("a[href*='/episode']").first
                            try:
                                if await episode_nav.is_visible(timeout=2500):
                                    await episode_nav.click()
                                    await page.wait_for_timeout(2500)
                            except Exception:
                                pass
                            create_btn = await _find_first_visible(page, _CREATE_EPISODE_SELECTORS, timeout_ms=3000)
                        if create_btn is not None:
                            await create_btn.click()
                            await page.wait_for_timeout(2500)

                await _dismiss_xiaoyuzhou_popups(page)

                audio_input = page.locator("input[type='file'][accept*='audio']").first
                if await audio_input.count() == 0:
                    # Click the podcast audio placeholder to open the Mantine upload modal containing audio input.
                    for trigger_sel in (
                        "[data-sentry-component='Placeholder'] button",
                        "text=点击上传播客",
                    ):
                        trigger = page.locator(trigger_sel).first
                        try:
                            if await trigger.count() > 0 and await trigger.is_visible(timeout=2500):
                                await trigger.click(timeout=5000)
                                await page.wait_for_timeout(1200)
                                if await audio_input.count() > 0:
                                    break
                        except Exception:
                            continue
                await audio_input.wait_for(state="attached", timeout=30_000)
                emit_sau_event("progress", percent=25, phase="uploading", message="正在上传音频文件至小宇宙")
                await audio_input.set_input_files(str(self.file_path))
                await page.wait_for_timeout(4000)

                # Wait for audio upload to complete before collapsing the modal.
                audio_stem = self.file_path.stem
                for _ in range(45):
                    try:
                        body_text = await page.evaluate("() => document.body?.innerText || ''")
                    except Exception:
                        body_text = ""
                    uploading = ("上传中" in body_text) or bool(re.search(r"\b\d{1,2}%\b", body_text))
                    has_done_marker = any(
                        m in body_text
                        for m in ("上传成功", "上传完成", "重新上传", "替换音频", "试听", "已上传")
                    ) or (audio_stem in body_text and "00:" in body_text)
                    if has_done_marker and not uploading:
                        break
                    await page.wait_for_timeout(2000)

                # Collapse/close the "上传播客" modal if it remains open so it never blocks form submission.
                try:
                    upload_modal = page.locator("[role='dialog']:has-text('上传播客')").first
                    if await upload_modal.count() > 0 and await upload_modal.is_visible(timeout=500):
                        collapse_btn = upload_modal.locator("button:has-text('收起'), button[aria-label='Close'], button[aria-label='关闭']").first
                        if await collapse_btn.count() > 0 and await collapse_btn.is_visible(timeout=500):
                            await collapse_btn.click(timeout=2000)
                        else:
                            await page.keyboard.press("Escape")
                        await page.wait_for_timeout(500)
                except Exception:
                    pass

                await _dismiss_xiaoyuzhou_popups(page)
                emit_sau_event("progress", percent=60, phase="filling_metadata", message="正在填写单集标题与 Shownotes")
                title_loc = await _find_first_visible(page, _TITLE_SELECTORS, timeout_ms=10_000)
                if title_loc is not None and self.title:
                    await _click_past_popups(page, title_loc)
                    await page.keyboard.press(_select_all_key())
                    await page.keyboard.press("Delete")
                    await title_loc.fill(self.title)

                if self.description:
                    desc_loc = await _find_first_visible(page, _SHOWNOTES_SELECTORS, timeout_ms=4_000)
                    if desc_loc is not None:
                        await _click_past_popups(page, desc_loc)
                        await page.keyboard.press(_select_all_key())
                        await page.keyboard.press("Delete")
                        try:
                            await desc_loc.fill(self.description)
                        except Exception:
                            await page.keyboard.insert_text(self.description)

                await _dismiss_xiaoyuzhou_popups(page)
                if self.thumbnail_path is not None:
                    try:
                        # Prefer the episode cover ResourceLibraryPicker input (index 0 is EditorToolbar inline image!).
                        img_input = page.locator(
                            "[data-sentry-component='ResourceLibraryPicker'] input[type='file'][accept*='image']"
                        ).first
                        if await img_input.count() == 0:
                            all_imgs = page.locator("input[type='file'][accept*='image']")
                            cnt = await all_imgs.count()
                            if cnt >= 2:
                                img_input = all_imgs.nth(cnt - 1)
                            elif cnt == 1:
                                img_input = all_imgs.first
                        if await img_input.count() > 0:
                            await img_input.set_input_files(str(self.thumbnail_path))
                            await page.wait_for_timeout(2000)
                            xiaoyuzhou_logger.info("已上传小宇宙单集方形封面")
                    except Exception as exc:
                        xiaoyuzhou_logger.warning(f"小宇宙封面上传跳过: {exc}")

                await _dismiss_xiaoyuzhou_popups(page)

                if self.publish_date is not None and not self.prepare_only:
                    shown = await set_web_schedule(page, self.publish_date, label="小宇宙")
                    xiaoyuzhou_logger.info(f"小宇宙定时时间已核对：{shown}")

                # Check the service agreement checkbox if present and unchecked.
                try:
                    cb = page.locator("input[type='checkbox'].mantine-Checkbox-input").first
                    if await cb.count() > 0 and not await cb.is_checked():
                        try:
                            await cb.click(force=True, timeout=2000)
                        except Exception:
                            agree_txt = page.locator("text=服务协议").first
                            if await agree_txt.count() > 0:
                                await agree_txt.click(timeout=2000)
                        await page.wait_for_timeout(300)
                except Exception as exc:
                    xiaoyuzhou_logger.warning(f"小宇宙服务协议勾选跳过: {exc}")

                if self.prepare_only:
                    draft_btn = await _find_first_visible(
                        page,
                        ("button:has-text('保存草稿')", "button:has-text('存为草稿')", "button:has-text('保存')"),
                        timeout_ms=3000,
                    )
                    if draft_btn is not None:
                        await draft_btn.click()
                        await page.wait_for_timeout(2000)
                    payload = {
                        "platform": "xiaoyuzhou",
                        "status": "draft_saved",
                        "title": self.title,
                        "url": page.url,
                    }
                    _write_result(self.result_file, payload)
                    emit_sau_event("receipt", status="success", work_url=page.url, message="小宇宙单集草稿已保存")
                    return payload

                publish_btn = None
                try:
                    exact_create = page.get_by_role("button", name="创建", exact=True).first
                    if await exact_create.count() > 0 and await exact_create.is_visible(timeout=5000):
                        publish_btn = exact_create
                except Exception:
                    publish_btn = None
                if publish_btn is None:
                    publish_btn = await _find_first_visible(
                        page,
                        (
                            "button:has-text('发布单集')",
                            "button:has-text('定时发布')",
                            "button:has-text('立即发布')",
                            "button:has-text('发布')",
                            "button:has-text('创建')",
                        ),
                        timeout_ms=10_000,
                    )
                if publish_btn is None:
                    raise RuntimeError("未找到小宇宙发布单集按钮，请检查页面结构或改用有头模式确认")

                late_dismissed = await _dismiss_xiaoyuzhou_popups(page)
                if late_dismissed:
                    await page.wait_for_timeout(300)

                if self.publish_date is not None:
                    await ensure_web_schedule(page, self.publish_date, label="小宇宙")

                from utils.publish_helpers import finalize_stop_before_commit, is_stop_before_commit
                if is_stop_before_commit():
                    return await finalize_stop_before_commit(
                        page,
                        platform="xiaoyuzhou",
                        publish_btn=publish_btn,
                        checks={"title": self.title},
                        result_file=self.result_file,
                    )

                from utils.manual_publish import commit_click

                await commit_click(page, publish_btn, message="即将点击小宇宙发布单集按钮")
                await page.wait_for_timeout(4000)

                work_url = page.url if not re.search(r"create|edit|new", page.url, re.IGNORECASE) else None
                try:
                    final_text = await page.evaluate("() => document.body?.innerText || ''")
                except Exception:
                    final_text = ""
                if not any(m in final_text for m in _SUCCESS_TEXTS):
                    xiaoyuzhou_logger.warning("小宇宙点击发布后未检测到明确成功文案，请前往后台复核")

                payload = {
                    "platform": "xiaoyuzhou",
                    "status": "submitted",
                    "title": self.title,
                    "work_url": work_url,
                }
                _write_result(self.result_file, payload)
                emit_sau_event("progress", percent=100, phase="verifying")
                emit_sau_event("receipt", status="success", work_url=work_url, message="小宇宙单集发布已提交")
                return payload
            finally:
                await browser.close()
