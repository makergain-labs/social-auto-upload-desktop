"""Runner module: profile_browser."""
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

from sadou.runner.clean_login import _parse_proxy_for_playwright
from sadou.runner.events import _chmod_private, _emit, _validate_official_api_credential

def _load_cookies_for_profile_seed(platform: str, profile_dir: Path) -> list[dict[str, Any]]:
    """Load cookies from storage_state.json or Bilibili biliup_cookies.json/cookies.json for persistent profile seeding."""
    plat = (platform or "").strip().lower()
    raw_cookies: list[dict[str, Any]] = []
    if plat == "bilibili":
        bili_file = profile_dir / "biliup_cookies.json"
        if not bili_file.is_file():
            bili_file = profile_dir / "cookies.json"
        if bili_file.is_file():
            try:
                data = json.loads(bili_file.read_text(encoding="utf-8", errors="replace"))
                entries = (
                    data.get("cookie_info", {}).get("cookies", [])
                    if isinstance(data, dict)
                    else []
                )
                for ck in entries:
                    if not isinstance(ck, dict):
                        continue
                    name = str(ck.get("name") or "").strip()
                    if not name:
                        continue
                    domain = str(ck.get("domain") or ".bilibili.com").strip() or ".bilibili.com"
                    item: dict[str, Any] = {
                        "name": name,
                        "value": str(ck.get("value") or ""),
                        "domain": domain,
                        "path": str(ck.get("path") or "/") or "/",
                        "httpOnly": bool(ck.get("http_only") or ck.get("httpOnly") or False),
                        "secure": bool(ck.get("secure") or False),
                    }
                    exp = ck.get("expires")
                    if isinstance(exp, (int, float)) and exp > 0:
                        item["expires"] = float(exp)
                    raw_cookies.append(item)
            except Exception:
                return []
            return raw_cookies

    state_file = profile_dir / "storage_state.json"
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            entries = data.get("cookies") if isinstance(data, dict) else []
            if isinstance(entries, list):
                for ck in entries:
                    if not isinstance(ck, dict):
                        continue
                    name = str(ck.get("name") or "").strip()
                    domain = str(ck.get("domain") or "").strip()
                    if not name or not domain:
                        continue
                    raw_cookies.append(ck)
        except Exception:
            return []
    return raw_cookies


def _normalize_cookies_for_persistent_seed(
    cookies: list[dict[str, Any]],
    *,
    now: float | None = None,
    session_ttl_seconds: int = 24 * 3600,
) -> list[dict[str, Any]]:
    """Drop already-expired cookies and promote session cookies so Chromium persists them to disk."""
    now_ts = time.time() if now is None else float(now)
    normalized: list[dict[str, Any]] = []
    for ck in cookies:
        item = dict(ck)
        exp = item.get("expires")
        if isinstance(exp, (int, float)) and 0 < exp < now_ts:
            continue
        if not isinstance(exp, (int, float)) or exp <= 0:
            item["expires"] = now_ts + session_ttl_seconds
        normalized.append(item)
    return normalized


def _has_incompatible_v10_cookies(browser_profile: Path) -> bool:
    """Return True on macOS if browser_profile Cookies DB contains v10 rows unreadable by Chrome 160."""
    if sys.platform != "darwin":
        return False
    import sqlite3

    for db_path in (
        browser_profile / "Default" / "Cookies",
        browser_profile / "Default" / "Network" / "Cookies",
    ):
        if not db_path.is_file():
            continue
        conn = None
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            row = conn.execute(
                "SELECT 1 FROM cookies WHERE substr(encrypted_value, 1, 3) = X'763130' LIMIT 1"
            ).fetchone()
            if row is not None:
                return True
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return False


def has_syncable_local_cookies(platform: str, profile_dir: str | Path) -> bool:
    """Return True if the account has non-expired local browser cookies that can be synced to a profile."""
    plat = (platform or "").strip().lower()
    if plat in NON_BROWSER_PROFILE_PLATFORMS:
        return False
    profile = Path(profile_dir).expanduser()
    api_ok, _api_path = _validate_official_api_credential(plat, profile)
    if api_ok:
        return False
    cookies = _normalize_cookies_for_persistent_seed(
        _load_cookies_for_profile_seed(plat, profile)
    )
    return bool(cookies)


def _purge_cookie_db_files(browser_profile: Path) -> None:
    """Remove stale Cookies SQLite files so Chrome recreates a clean v11 database before seeding."""
    for base in (browser_profile / "Default", browser_profile / "Default" / "Network"):
        for name in ("Cookies", "Cookies-journal", "Cookies-wal", "Cookies-shm"):
            p = base / name
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass


def _unlink_migration_marker(profile_path: Path) -> None:
    marker = profile_path / ".sau_cookie_migrated.json"
    try:
        if marker.is_file():
            marker.unlink()
    except OSError:
        pass


async def _seed_browser_profile_async(req: RunnerRequest, browser_profile: Path, profile_dir: Path) -> int:
    from patchright.async_api import async_playwright

    cookies = _normalize_cookies_for_persistent_seed(
        _load_cookies_for_profile_seed(req.platform, profile_dir)
    )
    if not cookies:
        return 0
    browser_profile.mkdir(parents=True, exist_ok=True)
    _chmod_private(browser_profile)
    # Clear stale headless sibling profile state so chrome-headless-shell cleanly re-imports fresh cookies.
    headless_profile = profile_dir / "browser_profile_headless"
    _purge_cookie_db_files(headless_profile)
    _unlink_migration_marker(headless_profile)
    _unlink_migration_marker(browser_profile)
    # Purge any stale or legacy v10 rows written by chrome-headless-shell on macOS before Chrome 160 seeds v11.
    state_file = profile_dir / "storage_state.json"
    rev_file = browser_profile / ".sau_state_sync_rev"
    expected_state_sha: str | None = None
    rev_mismatch = False
    if state_file.is_file():
        try:
            expected_state_sha = hashlib.sha256(state_file.read_bytes()).hexdigest()
        except OSError:
            expected_state_sha = None
    if expected_state_sha and rev_file.is_file():
        try:
            current_rev = rev_file.read_text(encoding="utf-8", errors="replace").strip()
            rev_mismatch = bool(current_rev != expected_state_sha)
        except OSError:
            rev_mismatch = True
    elif expected_state_sha and req.force_resync:
        rev_mismatch = True
    if req.force_resync or rev_mismatch or _has_incompatible_v10_cookies(browser_profile):
        _purge_cookie_db_files(browser_profile)
    proxy_cfg = _parse_proxy_for_playwright(req.proxy_url)
    kwargs: dict[str, Any] = {
        "headless": True,
        "chromium_sandbox": should_enable_chromium_sandbox(),
    }
    # Always seed browser_profile with full Chrome (NEVER chrome-headless-shell) so Cookie
    # encryption format matches ManualBrowserSessionManager.open() on macOS (v11 vs v10).
    effective_exe = (req.chrome_executable or "").strip()
    if effective_exe and Path(effective_exe).is_file():
        kwargs["executable_path"] = effective_exe
    else:
        kwargs["channel"] = "chrome"
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
    cache_dir = create_ephemeral_chrome_cache_dir()
    kwargs["args"] = merge_chrome_args(
        ["--use-mock-keychain", "--password-store=basic"],
        build_lean_chrome_args(cache_dir),
    )
    added = 0
    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(str(browser_profile), **kwargs)
            try:
                try:
                    await context.add_cookies(cookies)
                    added = len(cookies)
                except Exception:
                    for ck in cookies:
                        try:
                            await context.add_cookies([ck])
                            added += 1
                        except Exception:
                            continue
            finally:
                await context.close()
        if added > 0:
            for marker_name in (".sau_mock_keychain_v1", ".sau_chrome_cookie_sync_v2"):
                marker_path = browser_profile / marker_name
                try:
                    marker_path.write_text("ok\n", encoding="utf-8")
                    _chmod_private(marker_path)
                except OSError:
                    pass
        # Always stamp rev after a clean seed attempt so expired-only cookie sets do not loop-purge.
        if expected_state_sha:
            try:
                rev_file.write_text(expected_state_sha + "\n", encoding="utf-8")
                _chmod_private(rev_file)
            except OSError:
                pass
    finally:
        cleanup_ephemeral_chrome_cache_dir(cache_dir)
        try:
            prune_browser_profile_caches(browser_profile)
        except Exception:
            pass
    return added


def _run_seed_browser_profile(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir).expanduser()
    browser_profile = profile / "browser_profile"
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用：{exc}"))
        return 1
    try:
        count = asyncio.run(_seed_browser_profile_async(req, browser_profile, profile))
        _emit(make_receipt_event(status="success", message=f"已同步 {count} 条 Cookie 到独立浏览器空间"))
        return 0
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"同步 Cookie 到浏览器空间失败：{exc}", retryable=False))
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)


async def _open_browser_async(req: RunnerRequest, browser_profile: Path, profile_dir: Path) -> None:
    from patchright.async_api import async_playwright

    target_url = str(req.target_url or "about:blank").strip()
    if not target_url.startswith(("http://", "https://", "about:")):
        raise ValueError("仅支持 http/https 页面地址")
    browser_profile.mkdir(parents=True, exist_ok=True)
    _chmod_private(browser_profile)
    proxy_cfg = _parse_proxy_for_playwright(req.proxy_url)
    kwargs: dict[str, Any] = {
        "headless": False,
        "no_viewport": True,
        "chromium_sandbox": should_enable_chromium_sandbox(),
        "ignore_default_args": ["--enable-automation"],
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    }
    if req.chrome_executable and Path(req.chrome_executable).is_file():
        kwargs["executable_path"] = req.chrome_executable
    else:
        kwargs["channel"] = "chrome"
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
    cache_dir = create_ephemeral_chrome_cache_dir()
    kwargs["args"] = merge_chrome_args(
        kwargs.get("args"),
        build_lean_chrome_args(cache_dir),
    )
    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(str(browser_profile), **kwargs)
            try:
                cookies = _load_cookies_for_profile_seed(req.platform, profile_dir)
                if cookies:
                    try:
                        await context.add_cookies(cookies)
                    except Exception:
                        for ck in cookies:
                            try:
                                await context.add_cookies([ck])
                            except Exception:
                                continue
                page = context.pages[0] if context.pages else await context.new_page()
                if target_url != "about:blank":
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                _emit(make_receipt_event(status="success", message="已打开独立浏览器窗口"))
                closed_event = asyncio.Event()
                context.on("close", lambda *_: closed_event.set())
                while not closed_event.is_set():
                    if not context.pages:
                        break
                    await asyncio.sleep(0.5)
            finally:
                try:
                    await context.close()
                except Exception:
                    pass
    finally:
        cleanup_ephemeral_chrome_cache_dir(cache_dir)
        try:
            prune_browser_profile_caches(browser_profile)
        except Exception:
            pass


def _run_open_browser(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir).expanduser()
    browser_profile = profile / "browser_profile"
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请先关闭窗口后重试：{exc}"))
        return 1
    try:
        asyncio.run(_open_browser_async(req, browser_profile, profile))
        return 0
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"打开浏览器失败：{exc}", retryable=False))
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)

