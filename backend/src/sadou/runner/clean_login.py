"""Runner module: clean_login."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TextIO
from urllib.parse import parse_qs, urlsplit

from sadou.browser import (
    NON_BROWSER_PROFILE_PLATFORMS,
    ProfileLockError,
    acquire_profile_lock,
    build_desktop_chrome_user_agent,
    build_lean_chrome_args,
    cleanup_ephemeral_chrome_cache_dir,
    create_ephemeral_chrome_cache_dir,
    merge_chrome_args,
    parse_proxy_url,
    prune_browser_profile_caches,
    resolve_headless_browser_executable,
    should_enable_chromium_sandbox,
    windows_no_window_flags,
)
from sadou.config import configure_utf8_stdio
from sadou.logging_store import parse_upstream_log_line, redact_secrets, strip_ansi
from sadou.platforms import list_platform_specs
from sadou.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_log_event,
    make_progress_event,
    make_receipt_event,
    make_waiting_human_event,
    parse_runner_event,
)
from sadou.upstream_bridge import (
    ENGINE_SUPPORTED_PLATFORMS,
    SAU_EVENT_PREFIX,
    VENDORED_SAU_CLI,
    VENDORED_SAU_DIR,
    account_credential_path,
    build_upstream_command,
    check_engine_dependencies,
    extract_work_url,
    is_vendored_engine_available,
    parse_result_json,
    resolve_upstream_sau_executable,
)

from sadou.runner.events import _chmod_private, _emit

_CLEAN_LOGIN_VERIFY_URLS: dict[str, str] = {
    "youtube": "https://studio.youtube.com/",
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "facebook-page": "https://business.facebook.com/",
    "threads": "https://www.threads.net/",
}


_YOUTUBE_CHANNEL_PATH_RE = re.compile(r"^/channel/([A-Za-z0-9_-]{8,})(?:/.*)?$")


_GOOGLE_AUTH_COOKIES = frozenset({"SID", "SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"})


_CHALLENGE_OR_AUTH_URL_MARKERS: tuple[str, ...] = (
    "/login",
    "/signin",
    "accounts.google.com",
    "/checkpoint",
    "/challenge",
    "two_step_verification",
    "two_factor",
    "/recover",
    "/suspended",
    "/consent",
)


_ACCOUNT_MISMATCH_MARKERS: tuple[str, ...] = (
    "与账号绑定",
    "账号不一致",
    "绑定平台 uid",
    "绑定专页",
    "uid mismatch",
    "account mismatch",
)


def _parse_proxy_for_playwright(proxy_url: str | None) -> dict[str, str] | None:
    return parse_proxy_url(proxy_url, allow_auth=True)


def _domain_matches(domain: str, suffixes: tuple[str, ...]) -> bool:
    clean = (domain or "").strip().lower().lstrip(".")
    if not clean:
        return False
    return any(clean == s or clean.endswith("." + s) for s in suffixes)


def _extract_yt_channel_id(url: str) -> str | None:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or (parts.hostname or "").lower() != "studio.youtube.com":
        return None
    m = _YOUTUBE_CHANNEL_PATH_RE.match(parts.path or "")
    return m.group(1) if m else None


def _extract_fb_page_asset_id(url: str, signals: dict[str, Any] | None = None) -> str | None:
    try:
        parts = urlsplit(url or "")
        qs = parse_qs(parts.query)
        asset_vals = [str(v).strip() for v in (qs.get("asset_id") or []) if str(v).strip()]
        if asset_vals:
            distinct = set(asset_vals)
            if len(distinct) != 1:
                return None
            only = next(iter(distinct))
            return only if only.isdigit() else None
    except ValueError:
        pass
    if signals:
        sig_id = str(signals.get("page_asset_id") or "").strip()
        if sig_id.isdigit():
            return sig_id
    return None


def _evaluate_clean_login_auth(
    platform: str,
    url: str,
    cookie_names: set[str],
    *,
    page_signals: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False, f"无效的 {platform} 页面 URL"
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    low = (url or "").lower()
    if scheme != "https" or not host:
        return False, f"尚未进入有效的 {platform} HTTPS 业务页面，请完成登录后再核验"
    if any(marker in low for marker in _CHALLENGE_OR_AUTH_URL_MARKERS):
        return False, f"检测到 {platform} 登录拦截或安全验证页面，请在原生浏览器中完成验证后再核验"
    signals = page_signals or {}
    if signals.get("has_login_form"):
        return False, f"检测到 {platform} 仍停留在登录表单页面，请先完成登录"

    if platform == "youtube":
        channel_id = _extract_yt_channel_id(url)
        if not channel_id:
            return False, "尚未进入 YouTube Studio 具体频道页面（需为 https://studio.youtube.com/channel/<ID>），请在原生浏览器中完成登录并选择频道"
        if not (_GOOGLE_AUTH_COOKIES & cookie_names):
            return False, "未检测到有效的 Google 登录会话 Cookie，请在原生浏览器中完成登录"
        if signals.get("has_business_nav") is not True:
            return False, "未检测到 YouTube Studio 已登录工作台界面（可能是 404 或未加载完成），请确认频道后重试核验"
        return True, "ok"
    if platform == "instagram":
        if _domain_matches(host, ("instagram.com",)) and {"ds_user_id", "sessionid"} <= cookie_names and signals.get("has_business_nav"):
            return True, "ok"
        return False, "尚未检测到 Instagram 已登录业务导航或完整会话 Cookie，请完成登录后再核验"
    if platform == "facebook-page":
        asset_id = _extract_fb_page_asset_id(url, signals)
        if _domain_matches(host, ("business.facebook.com",)) and {"c_user", "xs"} <= cookie_names and signals.get("has_business_nav") and asset_id:
            return True, "ok"
        if not asset_id:
            return False, "未能识别唯一且有效的 Facebook 专页 ID（asset_id），请在 Meta Business Suite 中切换至目标专页后再核验"
        return False, "尚未检测到 Facebook 专页已登录业务导航或完整会话 Cookie，请完成登录后再核验"
    if platform == "facebook":
        if _domain_matches(host, ("facebook.com",)) and {"c_user", "xs"} <= cookie_names and signals.get("has_business_nav"):
            return True, "ok"
        return False, "尚未检测到 Facebook 已登录业务导航或完整会话 Cookie，请完成登录后再核验"
    if platform == "threads":
        if signals.get("has_guest_login"):
            return False, "当前 Threads 仍处于访客登录态，请在原生浏览器中完成登录"
        if _domain_matches(host, ("threads.net", "threads.com")) and ({"ds_user_id", "sessionid"} & cookie_names) and signals.get("has_business_nav"):
            return True, "ok"
        return False, "尚未检测到 Threads 已登录业务导航或会话 Cookie，请完成登录后再核验"
    return False, f"不支持的纯净原生登录平台：{platform}"


def _is_clean_login_authenticated(
    platform: str,
    url: str,
    cookie_names: set[str],
    *,
    page_signals: dict[str, Any] | None = None,
) -> bool:
    ok, _reason = _evaluate_clean_login_auth(platform, url, cookie_names, page_signals=page_signals)
    return ok


async def _collect_clean_login_signals(platform: str, page: Any) -> dict[str, Any]:
    signals: dict[str, Any] = {
        "has_login_form": False,
        "has_business_nav": False,
        "has_guest_login": False,
        "page_asset_id": None,
        "channel_id": None,
        "threads_handle": None,
        "scraped_nickname": None,
        "scraped_avatar_url": None,
    }
    try:
        if await page.locator('input[name="email"], input[name="username"], input[type="password"]').first.is_visible(timeout=300):
            signals["has_login_form"] = True
    except Exception:
        pass
    try:
        if platform == "youtube":
            signals["channel_id"] = _extract_yt_channel_id(str(page.url))
            try:
                path_low = urlsplit(str(page.url)).path.rstrip("/").lower()
                if not path_low.endswith("/404"):
                    if await page.locator("ytcp-navigation-drawer, #create-icon, ytcp-entity-page").first.is_visible(timeout=500):
                        signals["has_business_nav"] = True
            except Exception:
                pass
        elif platform == "instagram":
            if await page.locator('a[href^="/direct/inbox/"]').count() > 0:
                signals["has_business_nav"] = True
        elif platform == "facebook-page":
            asset_id = _extract_fb_page_asset_id(str(page.url))
            home_link = page.locator('a[href*="/latest/home"]').filter(visible=True)
            if await home_link.count() > 0:
                signals["has_business_nav"] = True
                if not asset_id:
                    found_ids: set[str] = set()
                    link_count = min(await home_link.count(), 10)
                    for i in range(link_count):
                        href = await home_link.nth(i).get_attribute("href")
                        if href:
                            aid = _extract_fb_page_asset_id(href)
                            if aid:
                                found_ids.add(aid)
                    if len(found_ids) == 1:
                        asset_id = next(iter(found_ids))
            signals["page_asset_id"] = asset_id
        elif platform == "facebook":
            if await page.locator('a[href*="/me/"], [aria-label*="Account"], [aria-label*="账号"], [role="navigation"]').count() > 0:
                signals["has_business_nav"] = True
        elif platform == "threads":
            if await page.locator("a[href*='/login'], button:has-text('登录'), button:has-text('Log in')").first.is_visible(timeout=300):
                signals["has_guest_login"] = True
            profile_loc = page.locator("a[href^='/@'][aria-label*='个人主页'], a[href^='/@'][aria-label*='Profile']").first
            if await profile_loc.is_visible(timeout=300):
                signals["has_business_nav"] = True
                href = await profile_loc.get_attribute("href")
                if href and href.startswith("/@"):
                    signals["threads_handle"] = href.split("?", 1)[0].strip("/")
            elif await page.locator("svg[aria-label='创建'], svg[aria-label='Create']").first.is_visible(timeout=300):
                signals["has_business_nav"] = True
    except Exception:
        pass
    try:
        from sadou.vendor.upstream_sau.utils.account_identity import (
            PLATFORM_IDENTITY_SPECS,
            scrape_dom_identity,
        )
        spec = PLATFORM_IDENTITY_SPECS.get(platform)
        if spec is not None:
            s_nick, s_avatar = await scrape_dom_identity(
                page,
                name_selectors=spec.name_selectors,
                avatar_selectors=spec.avatar_selectors,
                bg_selectors=spec.bg_selectors,
                alt_cleanup=spec.alt_cleanup,
            )
            signals["scraped_nickname"] = s_nick
            signals["scraped_avatar_url"] = s_avatar
    except Exception:
        pass
    return signals


def _extract_verified_identity_payload(
    platform: str,
    url: str,
    cookies: list[dict[str, Any]],
    page_signals: dict[str, Any],
) -> dict[str, Any] | None:
    uid: str | None = None
    nick: str | None = None
    if platform == "youtube":
        cid = _extract_yt_channel_id(url) or str(page_signals.get("channel_id") or "").strip()
        if cid:
            uid = f"yt_channel:{cid}"
    elif platform == "facebook-page":
        aid = _extract_fb_page_asset_id(url, page_signals)
        if aid:
            uid = f"fbpage:{aid}"
    elif platform == "facebook":
        for c in cookies:
            if str(c.get("name") or "") == "c_user" and _domain_matches(str(c.get("domain") or ""), ("facebook.com",)):
                val = str(c.get("value") or "").strip()
                if val:
                    uid = val
                    break
    elif platform == "instagram":
        for c in cookies:
            if str(c.get("name") or "") == "ds_user_id" and _domain_matches(str(c.get("domain") or ""), ("instagram.com",)):
                val = str(c.get("value") or "").strip()
                if val:
                    uid = val
                    break
    elif platform == "threads":
        threads_ids: set[str] = set()
        ig_ids: set[str] = set()
        for c in cookies:
            if str(c.get("name") or "") != "ds_user_id":
                continue
            val = str(c.get("value") or "").strip()
            dom = str(c.get("domain") or "")
            if not val:
                continue
            if _domain_matches(dom, ("threads.net", "threads.com")):
                threads_ids.add(val)
            elif _domain_matches(dom, ("instagram.com",)):
                ig_ids.add(val)
        if len(threads_ids) > 1 or (threads_ids and ig_ids and threads_ids != ig_ids):
            return None
        if len(threads_ids) == 1:
            uid = next(iter(threads_ids))
        handle = str(page_signals.get("threads_handle") or "").strip()
        if handle:
            nick = handle
            if not uid:
                uid = f"threads:{handle.lstrip('@')}"
    if not uid:
        return None
    avatar_url: str | None = None
    try:
        from sadou.vendor.upstream_sau.utils.account_identity import (
            clean_nickname,
            normalize_avatar_url,
        )
        if not nick:
            nick = clean_nickname(page_signals.get("scraped_nickname"))
        avatar_url = normalize_avatar_url(page_signals.get("scraped_avatar_url"))
    except Exception:
        pass
    return {
        "platform": platform,
        "platform_uid": uid,
        "platform_nickname": nick,
        "platform_avatar_url": avatar_url,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


async def _verify_clean_login_async(req: RunnerRequest, browser_profile: Path, cred_file: Path) -> tuple[bool, str]:
    from patchright.async_api import async_playwright

    platform = req.platform.strip().lower()
    target_url = _CLEAN_LOGIN_VERIFY_URLS.get(platform)
    if not target_url:
        return False, f"不支持的纯净原生登录平台：{platform}"
    effective_exe = req.headless_chrome_executable or resolve_headless_browser_executable(
        req.chrome_executable
    )
    launch_kwargs: dict = {
        "headless": True,
        "executable_path": effective_exe,
        "locale": "zh-CN",
        "user_agent": build_desktop_chrome_user_agent(effective_exe),
        "chromium_sandbox": should_enable_chromium_sandbox(),
    }
    proxy_cfg = _parse_proxy_for_playwright(req.proxy_url)
    if proxy_cfg:
        launch_kwargs["proxy"] = proxy_cfg
    platform_domains: dict[str, tuple[str, ...]] = {
        "youtube": ("google.com", "youtube.com"),
        "instagram": ("instagram.com",),
        "facebook": ("facebook.com",),
        "facebook-page": ("facebook.com",),
        "threads": ("threads.net", "threads.com", "instagram.com"),
    }
    cache_dir = create_ephemeral_chrome_cache_dir()
    launch_kwargs["args"] = merge_chrome_args(
        launch_kwargs.get("args"),
        build_lean_chrome_args(cache_dir) + ["--use-mock-keychain", "--password-store=basic"],
    )
    allowed_suffixes = platform_domains.get(platform, ())
    try:
        async with async_playwright() as playwright:
            context = await playwright.chromium.launch_persistent_context(
                str(browser_profile), **launch_kwargs
            )
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)
                if platform == "youtube":
                    for _ in range(16):
                        cur_url = str(page.url or "")
                        if any(marker in cur_url.lower() for marker in _CHALLENGE_OR_AUTH_URL_MARKERS):
                            break
                        if _extract_yt_channel_id(cur_url):
                            try:
                                path_low = urlsplit(cur_url).path.rstrip("/").lower()
                                if not path_low.endswith("/404") and await page.locator(
                                    "ytcp-navigation-drawer, #create-icon, ytcp-entity-page"
                                ).first.is_visible(timeout=400):
                                    break
                            except Exception:
                                pass
                        await page.wait_for_timeout(500)
                else:
                    await page.wait_for_timeout(3000)
                cookies = await context.cookies()
                scoped_cookies = [
                    c for c in cookies
                    if c.get("value") and _domain_matches(str(c.get("domain") or ""), allowed_suffixes)
                ]
                cookie_names = {str(c.get("name") or "") for c in scoped_cookies}
                page_signals = await _collect_clean_login_signals(platform, page)
                ok, reason = _evaluate_clean_login_auth(
                    platform, page.url, cookie_names, page_signals=page_signals
                )
                if ok:
                    verified_payload = _extract_verified_identity_payload(
                        platform, page.url, scoped_cookies, page_signals
                    )
                    if verified_payload is None:
                        return False, f"未能提取 {platform} 的可信发布身份标识，请确认账号/频道选择后重试"
                    await context.storage_state(path=str(cred_file))
                    _chmod_private(cred_file)
                    try:
                        verified_payload["storage_state_sha256"] = hashlib.sha256(cred_file.read_bytes()).hexdigest()
                    except OSError as exc:
                        return False, f"无法校验登录态文件完整性，核验已中止：{exc}"
                    verified_path = cred_file.parent / ".sau_verified_identity.json"
                    tmp_verified = verified_path.with_name(f".sau_verified_identity.{os.getpid()}.tmp")
                    tmp_verified.write_text(json.dumps(verified_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                    _chmod_private(tmp_verified)
                    tmp_verified.replace(verified_path)
                    return True, f"{platform} 纯净原生登录核验通过，登录态已保存"
                try:
                    parsed = urlsplit(str(page.url or ""))
                    safe_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
                except ValueError:
                    safe_url = ""
                _emit(
                    make_log_event(
                        f"纯净原生登录核验未通过: url={safe_url or '<empty>'} reason={reason}",
                        level="warning",
                    )
                )
                return False, reason
            finally:
                await context.close()
    finally:
        cleanup_ephemeral_chrome_cache_dir(cache_dir)
        try:
            prune_browser_profile_caches(browser_profile)
        except Exception:
            pass


def _run_verify_clean_login(req: RunnerRequest) -> int:
    platform = req.platform.strip().lower()
    if not req.chrome_executable:
        _emit(make_error_event("user_input", "未检测到本机 Chrome/Edge/Brave，请先安装浏览器", retryable=False))
        return 1
    profile = Path(req.profile_dir).expanduser().resolve()
    browser_profile = profile / "browser_profile"
    browser_profile.mkdir(parents=True, exist_ok=True)
    cred_file = account_credential_path(platform, profile)
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请先关闭窗口后重试：{exc}"))
        return 1
    try:
        _emit(make_log_event(f"正在核验 {platform} 纯净原生登录态..."))
        ok, msg = asyncio.run(_verify_clean_login_async(req, browser_profile, cred_file))
        if ok:
            _emit(make_receipt_event(status="success", message=msg))
            return 0
        _emit(make_error_event("auth_required", msg, retryable=False))
        return 1
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"核验 {platform} 登录态异常：{exc}", retryable=False))
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)


def is_account_mismatch_error(message: str | None) -> bool:
    """Return True when an error message indicates a bound UID/account mismatch rather than stale cookies."""
    low = (message or "").lower()
    return any(marker in low for marker in _ACCOUNT_MISMATCH_MARKERS)

