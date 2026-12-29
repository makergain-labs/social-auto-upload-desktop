# -*- coding: utf-8 -*-
"""iQIYI (爱奇艺号 / creator.iqiyi.com) video uploader & login helper via Patchright."""

from __future__ import annotations

import asyncio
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

from conf import LOCAL_CHROME_PATH, YT_PROXY
from uploader.base_video import BaseVideoUploader
from utils.log import iqiyi_logger
from utils.sau_events import emit_sau_event

IQIYI_LOGIN_URL = "https://creator.iqiyi.com/"
IQIYI_CREATOR_URL = "https://creator.iqiyi.com/"
IQIYI_UPLOAD_URL = "https://creator.iqiyi.com/publish/video/wemedia"

_LOGIN_TEXT_MARKERS = ("扫码登录", "短信登录", "密码登录", "获取验证码")
_UPLOAD_ENTRY_SELECTORS = (
    ".creation-portal-title:has-text('发布短视频')",
    "text=发布短视频",
    ".aside-publishBtn:has-text('发布作品')",
    "button:has-text('发布作品')",
    "a:has-text('发布作品')",
    "div:has-text('发布作品')",
    "button:has-text('发布视频')",
    "a:has-text('发布视频')",
    "button:has-text('上传视频')",
    "a:has-text('上传视频')",
)
_IMAGE_ACCEPT_TOKENS = ("image", ".jpg", ".jpeg", ".png", ".webp", ".gif")
_TITLE_SELECTORS = (
    "input[placeholder*='标题']",
    "textarea[placeholder*='标题']",
)
_DESC_SELECTORS = (
    "textarea[placeholder*='简介']",
    "textarea[placeholder*='描述']",
    "div[contenteditable='true'][data-placeholder*='简介']",
    "div[contenteditable='true'][data-placeholder*='描述']",
)
_TAG_SELECTORS = (
    "input[placeholder*='标签']",
    "input[placeholder*='话题']",
)
_SUCCESS_TEXTS = ("发布成功", "提交成功", "审核中", "定时发布成功", "已保存草稿", "保存成功")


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


def _has_iqiyi_auth_cookie(cookies: list[dict[str, Any]]) -> bool:
    for ck in cookies:
        domain = str(ck.get("domain") or "").lower().lstrip(".")
        name = str(ck.get("name") or "")
        val = str(ck.get("value") or "").strip()
        if val and name == "P00001" and (domain == "iqiyi.com" or domain.endswith(".iqiyi.com")):
            return True
    return False


async def _is_login_panel_visible(page: Page) -> bool:
    try:
        body_text = await page.evaluate("() => document.body?.innerText || ''")
    except Exception:
        body_text = ""
    hits = sum(1 for marker in _LOGIN_TEXT_MARKERS if marker in body_text)
    return hits >= 2


async def _is_logged_in(page: Page, context: Any) -> bool:
    cookies = await context.cookies()
    if not _has_iqiyi_auth_cookie(cookies):
        return False
    if await _is_login_panel_visible(page):
        return False
    return True


async def iqiyi_cookie_auth(account_file: str | Path, *, proxy: str | None = None) -> bool:
    """Verify whether saved iQIYI creator cookies are still valid."""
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
            await page.goto(IQIYI_CREATOR_URL, wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(3000)
            if await _is_logged_in(page, context):
                from utils.account_identity import extract_and_write_platform_identity

                await extract_and_write_platform_identity("iqiyi", page, context, path)
                return True
            return False
        except Exception as exc:
            iqiyi_logger.warning(f"爱奇艺登录态核验异常: {exc}")
            return False
        finally:
            await browser.close()


async def iqiyi_setup(
    account_file: str | Path,
    *,
    handle: bool = False,
    proxy: str | None = None,
    headless: bool = False,
    return_detail: bool = False,
    timeout_seconds: int = 900,
):
    """Validate iQIYI cookies or open an interactive browser login window."""
    target = Path(account_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    if await iqiyi_cookie_auth(target, proxy=proxy):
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
            await page.goto(IQIYI_LOGIN_URL, wait_until="domcontentloaded", timeout=60_000)
            emit_sau_event(
                "waiting_human",
                reason="qr_login",
                message="请在弹出的爱奇艺号页面完成扫码或短信登录，完成后会自动保存",
            )
            iqiyi_logger.info("请在弹出的浏览器中登录爱奇艺号（creator.iqiyi.com）")
            max_checks = max(30, int(timeout_seconds // 2))
            for _ in range(max_checks):
                await page.wait_for_timeout(2000)
                if await _is_logged_in(page, context):
                    await page.wait_for_timeout(2000)
                    await _save_state_atomic(context, target)
                    from utils.account_identity import extract_and_write_platform_identity

                    await extract_and_write_platform_identity("iqiyi", page, context, target)
                    iqiyi_logger.success(f"爱奇艺号登录成功，凭证已保存: {target}")
                    res = {
                        "success": True,
                        "status": "logged_in",
                        "message": "爱奇艺号登录成功，凭证已保存",
                        "account_file": str(target),
                    }
                    return res if return_detail else True
            res = {
                "success": False,
                "status": "timeout",
                "message": "等待爱奇艺号登录超时",
                "account_file": str(target),
            }
            return res if return_detail else False
        finally:
            await browser.close()


def _sanitize_page_path(url: str) -> str:
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return ""
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}{parts.path}"
    return parts.path or ""


def _is_image_only_accept(accept: str | None) -> bool:
    low = str(accept or "").strip().lower()
    if not low:
        return False
    if "video" in low or ".mp4" in low or "mp4" in low or ".mov" in low or ".mkv" in low:
        return False
    return any(tok in low for tok in _IMAGE_ACCEPT_TOKENS)


async def _find_video_file_input(page: Any) -> Any | None:
    """Locate a video upload ``input[type=file]`` across main frame and child frames, never matching image inputs."""
    frames: list[Any] = []
    try:
        page_frames = getattr(page, "frames", None)
        if isinstance(page_frames, list) and page_frames:
            frames.extend(page_frames)
    except Exception:
        pass
    if not frames:
        frames = [page]

    explicit_selector = (
        "input[type='file'][accept*='video'], "
        "input[type='file'][accept*='.mp4'], "
        "input[type='file'][accept*='mp4']"
    )
    for target in frames:
        try:
            loc = target.locator(explicit_selector).first
            if await loc.count() > 0:
                return loc
        except Exception:
            continue

    for target in frames:
        try:
            all_inputs = target.locator("input[type='file']")
            cnt = await all_inputs.count()
            for idx in range(min(cnt, 10)):
                cand = all_inputs.nth(idx)
                try:
                    accept = await cand.get_attribute("accept")
                except Exception:
                    accept = None
                if _is_image_only_accept(accept):
                    continue
                return cand
        except Exception:
            continue
    return None


def _page_diag_summary(page: Any, context: Any) -> tuple[str, int, int]:
    safe_path = _sanitize_page_path(getattr(page, "url", ""))
    pages = getattr(context, "pages", None)
    page_count = len(pages) if isinstance(pages, list) else 1
    frames = getattr(page, "frames", None)
    frame_count = len(frames) if isinstance(frames, list) else 1
    return safe_path or "<unknown>", page_count, frame_count


async def _poll_video_file_input(page: Any, *, timeout_s: float = 10.0) -> Any | None:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        found = await _find_video_file_input(page)
        if found is not None:
            return found
        if asyncio.get_running_loop().time() >= deadline:
            return None
        await page.wait_for_timeout(500)


async def _enter_video_upload_input(page: Any, context: Any) -> tuple[Any, Any]:
    """Reach the iQIYI video upload page and return ``(target_page, video_file_input)``."""
    found = await _find_video_file_input(page)
    if found is not None:
        return page, found

    # 1) Try direct navigation to the verified creator video upload route.
    try:
        iqiyi_logger.info(f"当前页未见视频上传控件，尝试直达上传页: {IQIYI_UPLOAD_URL}")
        await page.goto(IQIYI_UPLOAD_URL, wait_until="domcontentloaded", timeout=45_000)
        found = await _poll_video_file_input(page, timeout_s=6.0)
        if found is not None:
            safe_path, page_count, frame_count = _page_diag_summary(page, context)
            iqiyi_logger.info(
                f"已通过直达路由找到视频上传控件 (path={safe_path}, pages={page_count}, frames={frame_count})"
            )
            return page, found
    except Exception as exc:
        iqiyi_logger.warning(f"直达爱奇艺上传页异常: {exc}")

    # 2) Fallback: click a visible upload entry on the creator dashboard.
    entry = await _find_first_visible(page, _UPLOAD_ENTRY_SELECTORS, timeout_ms=2500)
    if entry is None:
        safe_path, page_count, frame_count = _page_diag_summary(page, context)
        iqiyi_logger.error(
            f"未找到爱奇艺号视频上传入口 (path={safe_path}, pages={page_count}, frames={frame_count})"
        )
        raise RuntimeError(
            f"未找到爱奇艺号视频上传入口（当前路径: {safe_path}, 窗口数: {page_count}, frame数: {frame_count}）"
        )

    pages_before = list(getattr(context, "pages", []) or [])
    await entry.click()
    await page.wait_for_timeout(2500)
    pages_after = list(getattr(context, "pages", []) or [])
    target_page = pages_after[-1] if len(pages_after) > len(pages_before) else page
    if target_page is not page:
        try:
            await target_page.wait_for_load_state("domcontentloaded", timeout=15_000)
        except Exception:
            pass

    found = await _poll_video_file_input(target_page, timeout_s=10.0)
    safe_path, page_count, frame_count = _page_diag_summary(target_page, context)
    if found is None:
        iqiyi_logger.error(
            f"已点击上传入口但未找到视频上传控件 (path={safe_path}, pages={page_count}, frames={frame_count})"
        )
        raise RuntimeError(
            f"已点击爱奇艺号上传入口但未找到视频上传控件（当前路径: {safe_path}, 窗口数: {page_count}, frame数: {frame_count}）"
        )

    iqiyi_logger.info(
        f"已点击上传入口并找到视频上传控件 (path={safe_path}, pages={page_count}, frames={frame_count})"
    )
    return target_page, found


async def _wait_for_upload_complete(page: Any, *, timeout_s: float = 180.0) -> None:
    """Wait until iQIYI finishes uploading (never break early on '重新上传' shown during upload)."""
    await page.wait_for_timeout(2000)
    deadline = asyncio.get_running_loop().time() + timeout_s
    stable_done = 0
    while True:
        try:
            body_text = await page.evaluate("() => document.body?.innerText || ''")
        except Exception:
            body_text = ""
        if "上传失败" in body_text:
            detail = ""
            for raw_line in body_text.splitlines():
                line = re.sub(r"\s+", " ", raw_line).strip()
                if "上传失败" in line:
                    detail = line[:120]
                    break
            if detail and detail != "上传失败":
                raise RuntimeError(f"爱奇艺号视频上传失败（{detail}）")
            raise RuntimeError("爱奇艺号视频上传失败")

        progress_visible = False
        try:
            prog = page.locator(".up-progress-row").first
            if await prog.count() > 0 and await prog.is_visible(timeout=300):
                progress_visible = True
        except Exception:
            progress_visible = False

        transcoding_ready = (
            "转码过程中可正常发布" in body_text or "视频转码中" in body_text
        )
        if not progress_visible or transcoding_ready:
            stable_done += 1
            if stable_done >= 2:
                iqiyi_logger.info("爱奇艺号视频上传阶段已就绪")
                return
        else:
            stable_done = 0

        if asyncio.get_running_loop().time() >= deadline:
            iqiyi_logger.warning(f"爱奇艺号视频上传等待超时（>{timeout_s}s），尝试继续提交前校验")
            return
        await page.wait_for_timeout(1000)


async def _inspect_iqiyi_declaration_state(page: Any, target_label: str) -> dict[str, Any] | None:
    """Inspect ``.form-declare-group`` via DOM evaluation to detect custom radio checked state."""
    if not hasattr(page, "evaluate"):
        return None
    try:
        state = await page.evaluate(
            """(targetText) => {
                const group = document.querySelector('.form-declare-group');
                if (!group) return null;

                const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                const hasActiveClass = (el) => {
                    const cls = (typeof el.className === 'string' ? el.className : (el.getAttribute('class') || '')).toLowerCase();
                    if (!cls) return false;
                    return cls.split(/\\s+/).some((tok) => {
                        if (!tok || tok.includes('uncheck') || tok.includes('inactive') || tok.includes('disabled')) return false;
                        return tok === 'is-checked' || tok === 'checked' || tok === 'selected' || tok === 'active' || tok === 'cur'
                            || tok.includes('checked') || tok.includes('selected') || tok.includes('-active');
                    });
                };

                const explicitChecked = Boolean(
                    group.querySelector('input:checked, [aria-checked="true"], .is-checked')
                );

                // Collect candidate option containers inside the declare group
                const candidateSet = new Set();
                for (const node of group.querySelectorAll('label, [role="radio"], li, [class*="radio"], [class*="item"], [class*="option"]')) {
                    const txt = norm(node.innerText || node.textContent);
                    if (txt && txt.length <= 24) {
                        candidateSet.add(node);
                    }
                }
                const candidates = Array.from(candidateSet);
                const matchesLabel = (el) => norm(el.innerText || el.textContent).includes(targetText);
                const targetCandidates = candidates.filter(matchesLabel);
                targetCandidates.sort((a, b) => (a.innerHTML?.length || 0) - (b.innerHTML?.length || 0));
                const target = targetCandidates[0] || null;

                const readSig = (el) => {
                    if (!el) return '';
                    const parts = [];
                    const pushEl = (node) => {
                        const cs = window.getComputedStyle ? window.getComputedStyle(node) : null;
                        const cls = typeof node.className === 'string' ? node.className : (node.getAttribute('class') || '');
                        const bg = cs ? cs.backgroundColor : '';
                        const bc = cs ? cs.borderColor : '';
                        const col = cs ? cs.color : '';
                        const aria = node.getAttribute('aria-checked') || '';
                        const chk = node.tagName === 'INPUT' ? String(Boolean(node.checked)) : '';
                        parts.push([node.tagName, cls, aria, chk, bg, bc, col].join('|'));
                    };
                    pushEl(el);
                    for (const child of el.querySelectorAll('input, span, i, em, svg, div')) {
                        if (parts.length >= 10) break;
                        pushEl(child);
                    }
                    return parts.join(';');
                };

                let targetActive = false;
                let visuallyDistinct = false;
                let signature = '';

                if (target) {
                    signature = readSig(target);
                    if (hasActiveClass(target) || target.getAttribute('aria-checked') === 'true') {
                        targetActive = true;
                    }
                    for (const node of target.querySelectorAll('*')) {
                        if (node.getAttribute('aria-checked') === 'true' || (node.tagName === 'INPUT' && node.checked) || hasActiveClass(node)) {
                            targetActive = true;
                            break;
                        }
                    }

                    // Compare indicator fill/border against sibling options with same tagName/depth
                    const siblings = candidates.filter((el) => el !== target && !target.contains(el) && !el.contains(target) && el.tagName === target.tagName);
                    if (siblings.length > 0) {
                        const sigCount = new Map();
                        for (const sib of siblings) {
                            const s = readSig(sib);
                            sigCount.set(s, (sigCount.get(s) || 0) + 1);
                        }
                        if (signature && !sigCount.has(signature)) {
                            // Ensure target has a distinct indicator background/border/class rather than hover text only
                            const targetEls = [target, ...Array.from(target.querySelectorAll('span, i, em, div'))].slice(0, 6);
                            const isColoredDot = targetEls.some((el) => {
                                const cs = window.getComputedStyle ? window.getComputedStyle(el) : null;
                                if (!cs) return false;
                                const bg = (cs.backgroundColor || '').replace(/\\s+/g, '');
                                return bg && bg !== 'rgba(0,0,0,0)' && bg !== 'transparent' && bg !== 'rgb(255,255,255)' && bg !== 'rgba(255,255,255,1)';
                            });
                            if (isColoredDot) {
                                visuallyDistinct = true;
                            }
                        }
                    }
                }

                return {
                    selected: explicitChecked || targetActive || visuallyDistinct,
                    signature,
                };
            }""",
            target_label,
        )
        if isinstance(state, dict):
            return {
                "selected": bool(state.get("selected")),
                "signature": str(state.get("signature") or ""),
            }
    except Exception:
        return None
    return None


async def _select_creation_declaration(page: Any, *, ai_declaration: bool) -> None:
    """Select the required iQIYI creation declaration radio inside ``.form-declare-group``."""
    target_label = "含AI生成内容" if ai_declaration else "内容无需标注"
    group = page.locator(".form-declare-group").first
    try:
        present = await group.count() > 0
        if not present:
            await group.wait_for(state="attached", timeout=2000)
            present = await group.count() > 0
    except Exception:
        present = False
    if not present:
        return

    before_state = await _inspect_iqiyi_declaration_state(page, target_label)

    clicked = False
    for sel in (
        f".form-declare-group label:has-text('{target_label}')",
        f".form-declare-group [role='radio']:has-text('{target_label}')",
        f".form-declare-group li:has-text('{target_label}')",
        f".form-declare-group :text-is('{target_label}')",
        f".form-declare-group :text('{target_label}')",
    ):
        opt = page.locator(sel).first
        try:
            if await opt.count() > 0 and await opt.is_visible(timeout=1500):
                if hasattr(opt, "scroll_into_view_if_needed"):
                    try:
                        await opt.scroll_into_view_if_needed()
                    except Exception:
                        pass
                await opt.click(timeout=5000)
                clicked = True
                break
        except Exception:
            continue

    if hasattr(page, "wait_for_timeout"):
        try:
            await page.wait_for_timeout(300)
        except Exception:
            pass

    checked = page.locator(
        ".form-declare-group .is-checked, .form-declare-group input:checked, .form-declare-group [aria-checked='true']"
    )
    try:
        is_selected = await checked.count() > 0
    except Exception:
        is_selected = False

    if not is_selected:
        after_state = await _inspect_iqiyi_declaration_state(page, target_label)
        if after_state is not None:
            is_selected = bool(after_state.get("selected")) or (
                clicked
                and before_state is not None
                and after_state.get("signature") != before_state.get("signature")
            )

    if not is_selected:
        raise ValueError(
            f"爱奇艺号要求选择「创作声明」（目标：{target_label}），未能确认选中，已中止后续提交"
        )
    iqiyi_logger.info(f"已选择爱奇艺号创作声明: {target_label}")


def _is_iqiyi_edit_or_upload_url(url: str) -> bool:
    return bool(re.search(r"/videoPublish/add|/publish/video|/upload|/edit", url or "", re.IGNORECASE))


async def _upload_cover_image(page: Any, thumbnail_path: Path | None) -> None:
    """Open iQIYI ``.setCover-sideBar`` cover panel, upload image (or pick first auto frame), and click 完成."""
    from utils.selector_registry import get_selectors

    trigger = None
    for sel in get_selectors(
        "iqiyi",
        "cover_entries",
        (
            "button:has-text('选择封面')",
            ":text-is('选择封面')",
            "[class*='cover'] :text('选择封面')",
            ":text('选择封面')",
        ),
    ):
        loc = page.locator(sel).first
        try:
            if await loc.count() > 0 and await loc.is_visible(timeout=1500):
                trigger = loc
                break
        except Exception:
            continue

    if trigger is None:
        if thumbnail_path is not None:
            raise RuntimeError("未找到爱奇艺号「选择封面」按钮，已在点击发布前中止")
        return

    if hasattr(trigger, "scroll_into_view_if_needed"):
        try:
            await trigger.scroll_into_view_if_needed()
        except Exception:
            pass
    await trigger.click(timeout=8000)

    # Wait for cover sidebar / dialog to open
    sidebar = None
    sidebar_selectors = (
        "div.setCover-sideBar",
        "div.setCover-popup",
        ".el-dialog:visible",
        "[role='dialog']:visible",
    )
    for _ in range(16):
        for s_sel in sidebar_selectors:
            loc = page.locator(s_sel).first
            try:
                if await loc.count() > 0 and await loc.is_visible(timeout=250):
                    sidebar = loc
                    break
            except Exception:
                continue
        if sidebar is not None:
            break
        await page.wait_for_timeout(250)

    scope: Any = sidebar if sidebar is not None else page

    if thumbnail_path is not None:
        img_input = None
        for inp_sel in (
            ".setCover-sideBar input[type='file']",
            "input[type='file'][accept*='jpg']",
            "input[type='file'][accept*='jpeg']",
            "input[type='file'][accept*='png']",
            "input[type='file'][accept*='image']",
        ):
            loc = scope.locator(inp_sel)
            try:
                cnt = await loc.count()
            except Exception:
                cnt = 0
            for idx in range(cnt):
                cand = loc.nth(idx) if hasattr(loc, "nth") and cnt > 1 else loc.first
                try:
                    acc = (await cand.get_attribute("accept") or "").lower()
                except Exception:
                    acc = ""
                if "video" in acc or "mp4" in acc:
                    continue
                img_input = cand
                break
            if img_input is not None:
                break

        if img_input is not None:
            await img_input.set_input_files(str(thumbnail_path))
        else:
            upload_btn = None
            for b_sel in (
                "button:has-text('选择图片')",
                ":text('本地上传图片')",
                "button:has-text('上传封面')",
            ):
                b = scope.locator(b_sel).first
                try:
                    if await b.count() > 0 and await b.is_visible(timeout=500):
                        upload_btn = b
                        break
                except Exception:
                    continue
            if upload_btn is None:
                raise RuntimeError("爱奇艺号封面侧栏中未找到图片上传控件，已在点击发布前中止")
            async with page.expect_file_chooser(timeout=10_000) as fc_info:
                await upload_btn.click(timeout=5000)
            fc = await fc_info.value
            await fc.set_files(str(thumbnail_path))

        # Wait for uploaded preview image or save button enabled
        for _ in range(20):
            ready = False
            try:
                preview = scope.locator(".selImg-wrap img").first
                if await preview.count() > 0 and await preview.is_visible(timeout=200):
                    ready = True
            except Exception:
                pass
            if not ready:
                try:
                    save_probe = scope.locator("div.setCover-btn button").first
                    if await save_probe.count() > 0:
                        dis = await save_probe.get_attribute("disabled")
                        if dis is None:
                            ready = True
                except Exception:
                    pass
            if ready:
                break
            await page.wait_for_timeout(500)

        # Optional intermediate crop confirmation
        for crop_sel in ("button:has-text('确认裁剪')", "button:has-text('裁剪')"):
            try:
                crop_btn = page.locator(crop_sel).first
                if await crop_btn.count() > 0 and await crop_btn.is_visible(timeout=300):
                    await crop_btn.click(timeout=4000)
                    await page.wait_for_timeout(400)
                    break
            except Exception:
                continue
    else:
        # No explicit thumbnail: pick first auto-generated cover frame inside sidebar
        first_frame = scope.locator(".selCover-list li").first
        picked = False
        for _ in range(20):
            try:
                if await first_frame.count() > 0 and await first_frame.is_visible(timeout=250):
                    await first_frame.click(timeout=4000)
                    picked = True
                    break
            except Exception:
                pass
            await page.wait_for_timeout(500)
        if not picked:
            raise RuntimeError("爱奇艺号未提供自定义封面且未生成推荐封面帧，已在点击发布前中止")

    # Click save/confirm (完成 / 确定 / 保存)
    saved = False
    for save_sel in (
        "div.setCover-btn button",
        "div.setCover-sideBar button:has-text('完成')",
        "div.setCover-sideBar button:has-text('确定')",
        ".el-dialog:visible button:has-text('完成')",
        ".el-dialog:visible button:has-text('确定')",
        "button:has-text('完成')",
        "button:has-text('保存')",
    ):
        btn = scope.locator(save_sel).first
        try:
            if await btn.count() > 0 and await btn.is_visible(timeout=500):
                dis = await btn.get_attribute("disabled")
                if dis is not None:
                    continue
                await btn.click(timeout=5000)
                saved = True
                break
        except Exception:
            continue

    if not saved:
        raise RuntimeError("爱奇艺号封面设置侧栏未找到可用的「完成」按钮，已在点击发布前中止")

    # Wait for sidebar to close
    if sidebar is not None:
        for _ in range(10):
            try:
                if await sidebar.count() == 0 or not await sidebar.is_visible(timeout=250):
                    break
            except Exception:
                break
            await page.wait_for_timeout(500)
    else:
        await page.wait_for_timeout(500)

    # Confirm no persistent "请设置封面" error remains
    try:
        err = page.locator(".el-form-item__error:has-text('请设置封面')").first
        if await err.count() > 0 and await err.is_visible(timeout=300):
            raise RuntimeError("爱奇艺号封面设置未生效（仍提示请设置封面），已在点击发布前中止")
    except RuntimeError:
        raise
    except Exception:
        pass
    iqiyi_logger.info("已设置爱奇艺号视频封面")


async def _wait_for_publish_confirmation(page: Any, *, timeout_s: float = 25.0) -> str | None:
    """Confirm iQIYI publish succeeded via redirect or explicit success toast; raise on failure."""
    last_tip: str | None = None
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        cur_url = str(getattr(page, "url", "") or "")
        if "/wemedia/video/index" in cur_url:
            iqiyi_logger.success("爱奇艺号已跳转至视频管理列表，发布成功")
            return None
        if cur_url and not _is_iqiyi_edit_or_upload_url(cur_url):
            return cur_url

        try:
            final_text = await page.evaluate("() => document.body?.innerText || ''")
        except Exception:
            final_text = ""
        if any(m in final_text for m in ("发布成功，正在跳转列表", "发布成功", "提交成功")):
            iqiyi_logger.success("爱奇艺号检测到发布成功提示")
            return None

        for err_sel in (
            ".el-form-item__error",
            ".el-message--error",
            ".el-message--warning",
            "[class*='toast']",
        ):
            try:
                loc = page.locator(err_sel).first
                if await loc.count() > 0 and await loc.is_visible(timeout=200):
                    tip = (await loc.inner_text() or "").strip()
                    if tip and tip != last_tip and not any(ok_w in tip for ok_w in ("发布成功", "提交成功", "保存成功")):
                        last_tip = tip
                        iqiyi_logger.warning(f"爱奇艺号发布提示: {tip}")
            except Exception:
                continue

        if asyncio.get_running_loop().time() >= deadline:
            break
        await page.wait_for_timeout(1000)

    safe_path = _sanitize_page_path(getattr(page, "url", "")) or "<unknown>"
    if last_tip:
        raise RuntimeError(f"爱奇艺号点击发布后未确认成功，平台提示：{last_tip}（当前路径: {safe_path}）")
    raise RuntimeError(f"爱奇艺号点击发布后未检测到成功跳转或提示（当前路径: {safe_path}）")


async def _find_first_visible(page: Page, selectors: tuple[str, ...], timeout_ms: int = 1200):
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if await loc.is_visible(timeout=timeout_ms):
                return loc
        except Exception:
            continue
    return None


class IqiyiVideo(BaseVideoUploader):
    """Upload and publish one video to iQIYI Creator Studio (creator.iqiyi.com)."""

    def __init__(
        self,
        title: str,
        file_path: str | Path,
        account_file: str | Path,
        *,
        description: str = "",
        tags: list[str] | None = None,
        thumbnail_path: str | Path | None = None,
        publish_date: datetime | None = None,
        ai_declaration: bool = False,
        prepare_only: bool = False,
        proxy: str | None = None,
        result_file: str | Path | None = None,
        headless: bool = True,
    ) -> None:
        self.title = (title or "").strip()[:30]
        self.file_path = self.validate_video_file(file_path)
        self.account_file = Path(account_file)
        self.description = (description or "").strip()[:500]
        self.tags = [t.strip().lstrip("#") for t in (tags or []) if t.strip()][:5]
        self.thumbnail_path = self.validate_image_file(thumbnail_path) if thumbnail_path else None
        self.publish_date = publish_date
        self.ai_declaration = bool(ai_declaration)
        self.prepare_only = bool(prepare_only)
        self.proxy = proxy
        self.result_file = Path(result_file) if result_file else None
        self.headless = bool(headless)

    async def main(self) -> dict[str, Any]:
        if not self.account_file.is_file():
            raise RuntimeError("爱奇艺号登录态不存在，请先扫码登录")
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
                emit_sau_event("progress", percent=10, phase="preparing", message="正在打开爱奇艺号创作后台")
                await page.goto(IQIYI_CREATOR_URL, wait_until="domcontentloaded", timeout=60_000)
                await page.wait_for_timeout(3000)
                if not await _is_logged_in(page, context):
                    raise RuntimeError("爱奇艺号登录态已失效，请重新登录")

                page, video_input = await _enter_video_upload_input(page, context)
                emit_sau_event("progress", percent=25, phase="uploading", message="正在上传视频至爱奇艺号")
                await video_input.set_input_files(str(self.file_path))
                await page.wait_for_timeout(4000)

                emit_sau_event("progress", percent=60, phase="filling_metadata", message="正在填写爱奇艺号标题与简介")
                title_loc = await _find_first_visible(page, _TITLE_SELECTORS, timeout_ms=10_000)
                if title_loc is not None and self.title:
                    await title_loc.click()
                    await page.keyboard.press(_select_all_key())
                    await page.keyboard.press("Delete")
                    await title_loc.fill(self.title)

                if self.description:
                    desc_loc = await _find_first_visible(page, _DESC_SELECTORS, timeout_ms=3_000)
                    if desc_loc is not None:
                        await desc_loc.click()
                        await page.keyboard.press(_select_all_key())
                        await page.keyboard.press("Delete")
                        await desc_loc.fill(self.description)

                if self.tags:
                    tag_loc = await _find_first_visible(page, _TAG_SELECTORS, timeout_ms=2_000)
                    if tag_loc is not None:
                        for tag in self.tags:
                            try:
                                await tag_loc.click()
                                await tag_loc.fill(tag)
                                await page.keyboard.press("Enter")
                                await page.wait_for_timeout(300)
                            except Exception:
                                break

                await _select_creation_declaration(page, ai_declaration=self.ai_declaration)

                if self.publish_date is not None:
                    try:
                        sched_toggle = page.locator("text=/定时发布/").first
                        if await sched_toggle.is_visible(timeout=2000):
                            await sched_toggle.click()
                            await page.wait_for_timeout(500)
                            time_input = page.locator(
                                "input[placeholder*='时间'], input[placeholder*='日期']"
                            ).first
                            if await time_input.is_visible(timeout=2000):
                                await time_input.fill(self.publish_date.strftime("%Y-%m-%d %H:%M"))
                                await page.keyboard.press("Enter")
                    except Exception as exc:
                        iqiyi_logger.warning(f"爱奇艺号定时时间设置异常: {exc}")

                await _wait_for_upload_complete(page)
                await _upload_cover_image(page, self.thumbnail_path)

                if self.prepare_only:
                    draft_btn = await _find_first_visible(
                        page,
                        (
                            ".catalog-btn-box-left button:has-text('保存草稿')",
                            "button:has-text('存草稿')",
                            "button:has-text('保存草稿')",
                        ),
                        timeout_ms=3000,
                    )
                    if draft_btn is not None:
                        await draft_btn.click()
                        await page.wait_for_timeout(2000)
                    draft_url = None if _is_iqiyi_edit_or_upload_url(page.url) else page.url
                    payload = {
                        "platform": "iqiyi",
                        "status": "draft_saved",
                        "title": self.title,
                        "url": draft_url,
                    }
                    _write_result(self.result_file, payload)
                    emit_sau_event("receipt", status="success", work_url=draft_url, message="爱奇艺号草稿已保存")
                    return payload

                from utils.publish_helpers import finalize_stop_before_commit, is_stop_before_commit
                from utils.selector_registry import get_selectors

                publish_btn = await _find_first_visible(
                    page,
                    get_selectors(
                        "iqiyi",
                        "publish_buttons",
                        (
                            ".catalog-btn-box-left button:has-text('发布作品')",
                            ".catalog-btn-box-left button.el-button--success",
                            "button.el-button--success:has-text('发布作品')",
                            "button:has-text('提交发布')",
                        ),
                    ),
                    timeout_ms=10_000,
                )
                if publish_btn is None:
                    raise RuntimeError("未找到爱奇艺号发布按钮，请检查页面结构或改用有头模式确认")

                if is_stop_before_commit():
                    return await finalize_stop_before_commit(
                        page,
                        platform="iqiyi",
                        publish_btn=publish_btn,
                        checks={"title": self.title, "ai_declaration": self.ai_declaration},
                        result_file=self.result_file,
                    )

                from utils.manual_publish import commit_click, confirm_seconds

                await commit_click(page, publish_btn, message="即将点击爱奇艺号发布按钮")
                work_url = await _wait_for_publish_confirmation(page, timeout_s=confirm_seconds(25.0))

                payload = {
                    "platform": "iqiyi",
                    "status": "submitted",
                    "title": self.title,
                    "work_url": work_url,
                }
                _write_result(self.result_file, payload)
                emit_sau_event("progress", percent=100, phase="verifying")
                emit_sau_event("receipt", status="success", work_url=work_url, message="爱奇艺号视频发布已提交")
                return payload
            finally:
                await browser.close()
