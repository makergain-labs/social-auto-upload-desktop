"""Per-account manual browser launcher sharing each account's isolated persistent profile and lock."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from sadou.account_locks import AccountLease, AccountLockManager
from sadou.browser import (
    BrowserInfo,
    build_lean_chrome_args,
    cleanup_ephemeral_chrome_cache_dir,
    create_ephemeral_chrome_cache_dir,
    detect_preferred_browser,
    is_chromium_profile_locked,
    parse_proxy_url,
    prune_browser_profile_caches,
    resolve_headless_browser_executable,
    windows_no_window_flags,
)
from sadou.cdp_client import CDPClient
from sadou.config import exclude_from_macos_backup
from sadou.embedded_sync import (
    UNSUPPORTED_SYNC_PLATFORMS,
    allowed_domains_for_platform,
    canonical_cookie_key,
    sync_embedded_session,
)
from sadou.events import EventBus
from sadou.open_window_login import LIVE_IDENTITY_PLATFORMS, read_window_identity
from sadou.platforms import platform_cookie_domains_map
from sadou.services.identity import _cookie_domain_matches
from sadou.login_sessions import (
    _activate_macos_app,
    _activate_macos_process_by_pid,
    _is_pgid_alive,
    build_clean_native_chrome_args,
)
from sadou.protocol import RunnerRequest, parse_runner_event
from sadou.sau_runner import (
    _load_cookies_for_profile_seed,
    _normalize_cookies_for_persistent_seed,
)
from sadou.service import ControlPlaneService

logger = logging.getLogger("sadou.browser_sessions")

_MOCK_KEYCHAIN_MARKER = ".sau_mock_keychain_v1"
_CHROME_COOKIE_SYNC_MARKER = ".sau_chrome_cookie_sync_v2"
_HUB_SYNC_MARKER = ".sau_hub_cookies_synced"


def _has_device_bound_sessions(browser_profile: Path) -> bool:
    """Return True if a Chrome user_data_dir contains a DBSC database (e.g. Google/YouTube)."""
    try:
        return (browser_profile / "Default" / "Device Bound Sessions").is_file()
    except OSError:
        return False


def _has_live_bound_sessions(browser_profile: Path) -> bool:
    """这个账号是不是真的把登录绑定到了设备上。

    macOS / Windows 版 Chrome 会给每个配置都建 ``Device Bound Sessions`` 文件，所以要看里面有没有记录。
    读不出来时按“有”处理：单独开窗口总是安全的。
    """
    if not _has_device_bound_sessions(browser_profile):
        return False
    import sqlite3

    db_path = browser_profile / "Default" / "Device Bound Sessions"
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0)
        try:
            return conn.execute("SELECT 1 FROM dbsc_session_tbl LIMIT 1").fetchone() is not None
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return True


def _profile_has_v10_cookies(browser_profile: Path) -> bool:
    """Return True on macOS if Cookies DB contains legacy v10 rows unreadable by full Chrome 160."""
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

PLATFORM_CREATOR_URLS: dict[str, str] = {
    "douyin": "https://creator.douyin.com/creator-micro/home",
    "tencent": "https://channels.weixin.qq.com/platform",
    "bilibili": "https://member.bilibili.com/platform/home",
    "kuaishou": "https://cp.kuaishou.com/article/manage/video",
    "xiaohongshu": "https://creator.xiaohongshu.com/new/home",
    "baijiahao": "https://baijiahao.baidu.com/builder/rc/home",
    "toutiao": "https://mp.toutiao.com/profile_v4/index",
    "wechat": "https://mp.weixin.qq.com/",
    "weibo": "https://weibo.com/",
    "dayu": "https://mp.dayu.com/dashboard/index",
    "zhihu": "https://www.zhihu.com/creator",
    "alipay": "https://c.alipay.com/",
    "hupu": "https://my.hupu.com/",
    "xueqiu": "https://xueqiu.com/",
    "youtube": "https://studio.youtube.com/",
    "tiktok": "https://www.tiktok.com/tiktokstudio",
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "facebook-page": "https://business.facebook.com/",
    "threads": "https://www.threads.net/",
    "x": "https://x.com/home",
    "iqiyi": "https://creator.iqiyi.com/",
    "xiaoyuzhou": "https://podcaster.xiaoyuzhoufm.com/podcast",
}


def _validate_target_url(platform: str, custom_url: str | None) -> str:
    if custom_url is not None and str(custom_url).strip():
        raw = str(custom_url).strip()
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("仅支持有效的 http:// 或 https:// 页面地址")
        return raw
    return PLATFORM_CREATOR_URLS.get(platform.strip().lower(), "about:blank")


def _activate_windows_process_by_pid(pid: int) -> bool:
    """Bring a visible top-level window belonging to pid to the foreground on Windows."""
    if os.name != "nt" or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        target_hwnd: list[int] = []
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            win_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
            if win_pid.value == pid:
                target_hwnd.append(hwnd)
                return False
            return True

        user32.EnumWindows(enum_proc_type(_enum_cb), 0)
        if not target_hwnd:
            return False
        hwnd = target_hwnd[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _fetch_cdp_ws_url(port: int) -> str | None:
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        ws_url = data.get("webSocketDebuggerUrl") if isinstance(data, dict) else None
        return str(ws_url) if ws_url else None
    except Exception:
        return None


def _get_latest_cred_mtime(platform: str, profile_dir: Path) -> float:
    plat = (platform or "").strip().lower()
    candidates = (
        (profile_dir / "biliup_cookies.json", profile_dir / "cookies.json")
        if plat == "bilibili"
        else (profile_dir / "storage_state.json",)
    )
    mtimes: list[float] = []
    for p in candidates:
        try:
            if p.is_file():
                mtimes.append(p.stat().st_mtime)
        except OSError:
            continue
    return max(mtimes) if mtimes else 0.0


def _load_origins_for_profile_seed(
    platform: str, profile_dir: Path
) -> dict[str, list[tuple[str, str]]]:
    """Load localStorage entries per origin from storage_state.json."""
    if (platform or "").strip().lower() == "bilibili":
        return {}
    state_file = profile_dir / "storage_state.json"
    if not state_file.is_file():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    origins = data.get("origins") if isinstance(data, dict) else None
    if not isinstance(origins, list):
        return {}
    result: dict[str, list[tuple[str, str]]] = {}
    for entry in origins:
        if not isinstance(entry, dict):
            continue
        origin = str(entry.get("origin") or "").strip().rstrip("/")
        if not origin.startswith(("http://", "https://")):
            continue
        ls_items = entry.get("localStorage")
        if not isinstance(ls_items, list):
            continue
        pairs: list[tuple[str, str]] = []
        for item in ls_items:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            value = item.get("value")
            if isinstance(name, str) and name and isinstance(value, str):
                pairs.append((name, value))
        if pairs:
            result[origin] = pairs
    return result


def _to_cdp_cookie(cookie: dict[str, Any]) -> dict[str, Any] | None:
    """Convert a Playwright storage_state cookie dict into a CDP CookieParam dict."""
    name = str(cookie.get("name") or "").strip()
    domain = str(cookie.get("domain") or "").strip()
    if not name or not domain:
        return None
    param: dict[str, Any] = {
        "name": name,
        "value": str(cookie.get("value") or ""),
        "domain": domain,
        "path": str(cookie.get("path") or "/") or "/",
        "secure": bool(cookie.get("secure", False)),
        "httpOnly": bool(cookie.get("httpOnly", False)),
    }
    same_site = cookie.get("sameSite")
    if isinstance(same_site, str) and same_site in {"Strict", "Lax", "None"}:
        if same_site == "None" and not param["secure"]:
            param["secure"] = True
        param["sameSite"] = same_site
    exp = cookie.get("expires")
    if isinstance(exp, (int, float)) and exp > 0:
        param["expires"] = float(exp)
    return param


@dataclass
class _ChromeHub:
    proc: Any
    pgid: int | None
    port: int
    browser_name: str
    user_data_dir: Path
    cache_dir: Path
    cdp: CDPClient
    default_ctx_platform_owner: dict[str, str] = field(default_factory=dict)
    reusable_initial_target_id: str | None = None


@dataclass
class _OpenBrowserEntry:
    account_id: str
    platform: str
    url: str
    browser_name: str
    browser_profile: Path
    proc: Any
    pgid: int | None
    lease: AccountLease
    display_name: str = ""
    opened_at: str = ""
    cache_dir: Path | None = None
    watcher: asyncio.Task[None] | None = None
    is_hub_tab: bool = False
    target_id: str | None = None
    session_id: str | None = None
    browser_context_id: str | None = None
    cred_mtime: float = 0.0
    injected_cookie_keys: list[str] = field(default_factory=list)
    different_login_logged: bool = False


def _domains_overlap(d1: tuple[str, ...], d2: tuple[str, ...]) -> bool:
    for a in d1:
        a_clean = a.strip().lower().lstrip(".")
        if not a_clean:
            continue
        for b in d2:
            b_clean = b.strip().lower().lstrip(".")
            if not b_clean:
                continue
            if a_clean == b_clean or a_clean.endswith("." + b_clean) or b_clean.endswith("." + a_clean):
                return True
    return False


def _taskkill_tree(pid: int, *, force: bool = False) -> None:
    """Best effort: on a busy PC taskkill can time out, and the caller still has to carry on and kill the browser."""
    try:
        subprocess.run(
            ["taskkill", *(["/F"] if force else []), "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
            creationflags=windows_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        pass


class ManualBrowserSessionManager:
    """Launch and track per-account visible browsers under AccountLockManager mutual exclusion."""

    def __init__(
        self,
        *,
        service: ControlPlaneService,
        account_locks: AccountLockManager,
        event_bus: EventBus,
        recheck_login: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self._service = service
        self._recheck_login = recheck_login
        self._account_locks = account_locks
        self._event_bus = event_bus
        self._entries: dict[str, _OpenBrowserEntry] = {}
        self._embedded_leases: dict[str, AccountLease] = {}
        self._recent_embedded_releases: dict[str, tuple[str, float]] = {}
        self._hub: _ChromeHub | None = None
        self._hub_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn_bg_task(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _is_hub_alive(self) -> bool:
        return (
            self._hub is not None
            and self._hub.proc is not None
            and self._hub.proc.poll() is None
            and self._hub.cdp.connected
        )

    def _reap(self, account_id: str) -> bool:
        entry = self._entries.get(account_id)
        if entry is None:
            return True
        if entry.is_hub_tab:
            if self._is_hub_alive():
                return False
            self._entries.pop(account_id, None)
            self._account_locks.release(entry.lease)
            return True
        if entry.proc is not None and entry.proc.poll() is None:
            return False
        pgid_alive = os.name != "nt" and entry.pgid is not None and _is_pgid_alive(entry.pgid)
        lock_held = os.name != "nt" and is_chromium_profile_locked(entry.browser_profile)
        if pgid_alive or lock_held:
            return False
        self._cleanup_entry_resources(entry)
        self._entries.pop(account_id, None)
        self._account_locks.release(entry.lease)
        return True

    def _focus_entry(self, entry: _OpenBrowserEntry) -> bool:
        raw_pid = getattr(entry.proc, "pid", None)
        if sys.platform == "darwin":
            if isinstance(raw_pid, int) and raw_pid > 0 and _activate_macos_process_by_pid(raw_pid):
                return True
            if entry.browser_name and _activate_macos_app(entry.browser_name):
                return True
        elif os.name == "nt":
            if isinstance(raw_pid, int) and raw_pid > 0 and _activate_windows_process_by_pid(raw_pid):
                return True
        return False

    def _publish_open_browsers(self) -> None:
        try:
            self._event_bus.publish("open_browsers_updated", {"items": self.list_open()})
        except Exception:
            logger.debug("Failed to publish open_browsers_updated event", exc_info=True)

    def _cleanup_entry_resources(self, entry: _OpenBrowserEntry) -> None:
        for stream_name in ("stdout", "stderr"):
            stream = getattr(entry.proc, stream_name, None)
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        if entry.cache_dir is not None:
            try:
                cleanup_ephemeral_chrome_cache_dir(entry.cache_dir)
            except Exception:
                pass
        try:
            prune_browser_profile_caches(entry.browser_profile)
        except Exception:
            pass

    async def _terminate_entry_process(self, entry: _OpenBrowserEntry) -> None:
        proc = entry.proc
        if proc is None:
            return
        raw_pid = getattr(proc, "pid", None)
        if os.name == "nt":
            if isinstance(raw_pid, int) and raw_pid > 0 and proc.poll() is None:
                await asyncio.to_thread(_taskkill_tree, raw_pid)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    return
                await asyncio.sleep(0.1)
            if isinstance(raw_pid, int) and raw_pid > 0 and proc.poll() is None:
                await asyncio.to_thread(_taskkill_tree, raw_pid, force=True)
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            return

        # POSIX: terminate process group first, then escalate to SIGKILL if needed.
        if entry.pgid is not None and _is_pgid_alive(entry.pgid):
            try:
                os.killpg(entry.pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        elif proc.poll() is None:
            try:
                proc.terminate()
            except (ProcessLookupError, PermissionError, OSError):
                pass

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            proc_done = proc.poll() is not None
            pgid_done = entry.pgid is None or not _is_pgid_alive(entry.pgid)
            lock_free = not is_chromium_profile_locked(entry.browser_profile)
            if proc_done and pgid_done and lock_free:
                return
            await asyncio.sleep(0.1)

        if entry.pgid is not None and _is_pgid_alive(entry.pgid):
            try:
                os.killpg(entry.pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        elif proc.poll() is None:
            try:
                proc.kill()
            except (ProcessLookupError, PermissionError, OSError):
                pass

        kill_deadline = time.monotonic() + 1.5
        while time.monotonic() < kill_deadline:
            proc_done = proc.poll() is not None
            pgid_done = entry.pgid is None or not _is_pgid_alive(entry.pgid)
            lock_free = not is_chromium_profile_locked(entry.browser_profile)
            if proc_done and pgid_done and lock_free:
                return
            await asyncio.sleep(0.1)

    def _spawn_native_chrome(self, args: list[str]) -> Any:
        return subprocess.Popen(
            args,
            start_new_session=(os.name != "nt"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    async def _seed_profile_cookies(
        self,
        *,
        platform: str,
        profile_dir: str,
        chrome_executable: str,
        proxy_url: str | None,
    ) -> bool:
        req = RunnerRequest(
            action="seed_browser_profile",
            job_id=f"seed_{uuid.uuid4().hex[:8]}",
            platform=platform,
            profile_dir=profile_dir,
            chrome_executable=chrome_executable,
            headless_chrome_executable=None,
            proxy_url=proxy_url,
            headless=True,
            timeout_seconds=25,
        )
        spawn_kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name != "nt":
            spawn_kwargs["start_new_session"] = True
        else:
            spawn_kwargs["creationflags"] = windows_no_window_flags(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "sadou.sau_runner",
            **spawn_kwargs,
        )
        payload = (req.model_dump_json() + "\n").encode("utf-8")
        try:
            _stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=25)
        except asyncio.TimeoutError:
            if os.name != "nt":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            else:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        check=False,
                        creationflags=windows_no_window_flags(),
                    )
                except Exception:
                    pass
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except (asyncio.TimeoutError, ProcessLookupError, OSError):
                pass
            logger.warning("Timed out seeding browser profile cookies for %s", platform)
            return False
        if proc.returncode == 0:
            return True
        err_tail = (stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
        logger.warning(
            "Failed seeding browser profile cookies for %s (exit_code=%s)%s",
            platform,
            proc.returncode,
            f": {err_tail}" if err_tail else "",
        )
        return False

    def _spawn_managed_browser_runner(
        self,
        *,
        platform: str,
        profile_dir: str,
        chrome_executable: str,
        proxy_url: str | None,
        target_url: str,
    ) -> Any:
        req = RunnerRequest(
            action="open_browser",
            job_id=f"browser_{uuid.uuid4().hex[:8]}",
            platform=platform,
            profile_dir=profile_dir,
            chrome_executable=chrome_executable,
            proxy_url=proxy_url,
            target_url=target_url,
            headless=False,
            timeout_seconds=3600,
        )
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        else:
            popen_kwargs["creationflags"] = windows_no_window_flags(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        proc = subprocess.Popen(
            [sys.executable, "-m", "sadou.sau_runner"],
            **popen_kwargs,
        )
        assert proc.stdin is not None
        proc.stdin.write(req.model_dump_json() + "\n")
        proc.stdin.flush()
        proc.stdin.close()
        return proc

    async def _wait_for_managed_startup(self, proc: Any, timeout: float = 25.0) -> None:
        stdout = getattr(proc, "stdout", None)
        if stdout is None:
            return
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                try:
                    proc.terminate()
                except OSError:
                    pass
                raise RuntimeError("打开创作后台超时，请重试")
            try:
                raw_line = await asyncio.wait_for(asyncio.to_thread(stdout.readline), timeout=remaining)
            except asyncio.TimeoutError as exc:
                try:
                    proc.terminate()
                except OSError:
                    pass
                raise RuntimeError("打开创作后台超时，请重试") from exc
            if not raw_line:
                err_tail = ""
                stderr = getattr(proc, "stderr", None)
                if stderr is not None:
                    try:
                        err_tail = (stderr.read() or "").strip()[-300:]
                    except Exception:
                        err_tail = ""
                rc = proc.poll()
                raise RuntimeError(
                    f"打开创作后台进程异常退出（exit_code={rc}）"
                    + (f"：{err_tail}" if err_tail else "")
                )
            evt = parse_runner_event(raw_line)
            if evt is None:
                continue
            if evt.event == "receipt" and evt.status == "success":
                return
            if evt.event == "error":
                try:
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                raise RuntimeError(evt.message or "打开创作后台失败")

    async def _ensure_hub(self, preferred: BrowserInfo) -> _ChromeHub:
        async with self._hub_lock:
            if self._is_hub_alive() and self._hub is not None:
                return self._hub
            if self._hub is not None:
                await self._shutdown_hub_locked()

            port = _allocate_loopback_port()
            hub_dir = Path(tempfile.mkdtemp(prefix=f"sadou_hub_{uuid.uuid4().hex[:8]}_"))
            if os.name != "nt":
                try:
                    os.chmod(hub_dir, 0o700)
                except OSError:
                    pass
            exclude_from_macos_backup(hub_dir)
            cache_dir = create_ephemeral_chrome_cache_dir()
            args = [
                preferred.executable_path,
                f"--user-data-dir={hub_dir}",
                f"--remote-debugging-port={port}",
                "--no-first-run",
                "--no-default-browser-check",
                "--use-mock-keychain",
                "--password-store=basic",
                "--disable-blink-features=AutomationControlled",
                "--new-window",
                *build_lean_chrome_args(cache_dir),
                "about:blank",
            ]
            try:
                proc = self._spawn_native_chrome(args)
            except Exception:
                cleanup_ephemeral_chrome_cache_dir(cache_dir)
                shutil.rmtree(hub_dir, ignore_errors=True)
                raise

            ws_url: str | None = None
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                ws_url = await asyncio.to_thread(_fetch_cdp_ws_url, port)
                if ws_url:
                    break
                await asyncio.sleep(0.15)
            if not ws_url:
                raw_pid = getattr(proc, "pid", None)
                pgid = raw_pid if isinstance(raw_pid, int) and raw_pid > 0 else None
                dummy_entry = _OpenBrowserEntry(
                    account_id="_hub",
                    platform="_hub",
                    url="about:blank",
                    browser_name=preferred.name,
                    browser_profile=hub_dir,
                    proc=proc,
                    pgid=pgid,
                    lease=AccountLease(
                        profile_key="_hub",
                        account_id="_hub",
                        owner_kind="hub",
                        owner_id="_hub",
                        label="hub",
                        acquired_at="",
                    ),
                )
                await self._terminate_entry_process(dummy_entry)
                cleanup_ephemeral_chrome_cache_dir(cache_dir)
                shutil.rmtree(hub_dir, ignore_errors=True)
                raise RuntimeError("启动共享 Chrome 窗口失败（未能连接本地调试端口）")

            cdp = await CDPClient.connect(ws_url, timeout=10.0)
            await cdp.send("Target.setDiscoverTargets", {"discover": True})
            reusable_id: str | None = None
            try:
                targets_res = await cdp.send("Target.getTargets")
                for tgt in targets_res.get("targetInfos") or []:
                    if (
                        isinstance(tgt, dict)
                        and tgt.get("type") == "page"
                        and str(tgt.get("url") or "").startswith(("about:blank", "chrome://newtab"))
                    ):
                        reusable_id = str(tgt.get("targetId") or "") or None
                        if reusable_id:
                            break
            except Exception:
                reusable_id = None

            raw_pid = getattr(proc, "pid", None)
            pgid = raw_pid if isinstance(raw_pid, int) and raw_pid > 0 else None
            hub = _ChromeHub(
                proc=proc,
                pgid=pgid,
                port=port,
                browser_name=preferred.name,
                user_data_dir=hub_dir,
                cache_dir=cache_dir,
                cdp=cdp,
                reusable_initial_target_id=reusable_id,
            )

            def _on_event(method: str, params: dict[str, Any], _session_id: str | None) -> None:
                if method == "Target.targetDestroyed":
                    tid = params.get("targetId")
                    if isinstance(tid, str) and tid:
                        self._spawn_bg_task(self._handle_hub_target_destroyed(tid))

            def _on_disconnect() -> None:
                if self._hub is hub:
                    self._spawn_bg_task(self._handle_hub_disconnected(hub))

            cdp.on_event(_on_event)
            cdp.on_disconnect(_on_disconnect)
            self._hub = hub
            return hub

    async def _shutdown_hub_locked(self) -> None:
        hub = self._hub
        self._hub = None
        if hub is None:
            return
        try:
            if hub.cdp.connected:
                await hub.cdp.send("Browser.close", timeout=2.0)
        except Exception:
            pass
        try:
            await hub.cdp.close()
        except Exception:
            pass
        dummy_entry = _OpenBrowserEntry(
            account_id="_hub",
            platform="_hub",
            url="about:blank",
            browser_name=hub.browser_name,
            browser_profile=hub.user_data_dir,
            proc=hub.proc,
            pgid=hub.pgid,
            lease=AccountLease(
                profile_key="_hub",
                account_id="_hub",
                owner_kind="hub",
                owner_id="_hub",
                label="hub",
                acquired_at="",
            ),
        )
        try:
            await self._terminate_entry_process(dummy_entry)
        except Exception:
            pass
        try:
            cleanup_ephemeral_chrome_cache_dir(hub.cache_dir)
        except Exception:
            pass
        try:
            shutil.rmtree(hub.user_data_dir, ignore_errors=True)
        except Exception:
            pass

    async def _shutdown_hub(self) -> None:
        async with self._hub_lock:
            await self._shutdown_hub_locked()

    async def _handle_hub_target_destroyed(self, target_id: str) -> None:
        matched_aid: str | None = None
        for aid, entry in list(self._entries.items()):
            if entry.is_hub_tab and entry.target_id == target_id:
                matched_aid = aid
                break
        if matched_aid is None:
            return
        entry = self._entries.pop(matched_aid, None)
        if entry is None:
            return
        hub = self._hub
        if hub is not None and hub.cdp.connected:
            await self._sync_hub_entry_cookies(hub, entry)
        if hub is not None and entry.browser_context_id and hub.cdp.connected:
            try:
                await hub.cdp.send(
                    "Target.disposeBrowserContext",
                    {"browserContextId": entry.browser_context_id},
                    timeout=3.0,
                )
            except Exception:
                pass
        self._account_locks.release(entry.lease)
        self._recheck_after_close(entry.account_id)
        has_hub_tabs = any(e.is_hub_tab for e in self._entries.values())
        if not has_hub_tabs and self._hub is not None:
            await self._shutdown_hub()
        self._publish_open_browsers()

    async def _handle_hub_disconnected(self, hub: _ChromeHub) -> None:
        removed = False
        for aid, entry in list(self._entries.items()):
            if entry.is_hub_tab:
                self._entries.pop(aid, None)
                self._account_locks.release(entry.lease)
                removed = True
        if self._hub is hub:
            await self._shutdown_hub()
        if removed:
            self._publish_open_browsers()

    async def _sync_hub_entry_cookies(
        self, hub: _ChromeHub, entry: _OpenBrowserEntry, *, same_account_confirmed: bool = False
    ) -> bool:
        """Fail-soft sync of rotated cookies from a Hub tab back into storage_state.json."""
        try:
            if not hub.cdp.connected or entry.platform in UNSUPPORTED_SYNC_PLATFORMS:
                return False
            params: dict[str, Any] = {}
            if entry.browser_context_id:
                params["browserContextId"] = entry.browser_context_id
            res = await hub.cdp.send("Storage.getCookies", params, timeout=3.0)
            raw_cookies = res.get("cookies") if isinstance(res, dict) else None
            if not isinstance(raw_cookies, list) or not raw_cookies:
                return False
            expected_uid: str | None = None
            try:
                acc = self._service.get_account(entry.account_id)
                expected_uid = str(acc.get("platform_uid") or "").strip() or None
            except Exception:
                expected_uid = None
            changed = await asyncio.to_thread(
                sync_embedded_session,
                platform=entry.platform,
                profile_dir=entry.browser_profile.parent,
                base_injected_keys=list(entry.injected_cookie_keys),
                raw_cookies=raw_cookies,
                raw_origins=None,
                expected_platform_uid=None if same_account_confirmed else expected_uid,
                allow_empty_wipe=False,
            )
            if changed.get("ok") and not changed.get("skipped_empty_wipe"):
                # 投稿用的是账号自己的浏览器空间，看到这个标记才会换上共用 Chrome 里更新过的登录态
                (entry.browser_profile.parent / _HUB_SYNC_MARKER).write_text("1\n", encoding="utf-8")
                return True
            if changed.get("rejected_reason") == "account_mismatch":
                self._log_different_login(entry)
        except Exception as exc:
            logger.debug(
                "Failed to sync hub tab cookies for %s (%s): %s",
                entry.account_id,
                entry.platform,
                exc,
            )
        return False

    def _needs_login(self, account_id: str) -> bool:
        try:
            return self._service.get_account(account_id).get("health_status") != "ok"
        except Exception:
            return False

    def _log_different_login(self, entry: _OpenBrowserEntry) -> None:
        if entry.different_login_logged:
            return
        entry.different_login_logged = True
        self._service.append_system_log(
            level="warning",
            category="account_check",
            action="confirm_login_in_window",
            platform=entry.platform,
            account_id=entry.account_id,
            error_code="platform_risk",
            message="后台窗口里登录的和原来绑定的不是同一个账号，没有保存这次登录，账号状态不变",
        )

    async def _watch_login_in_window(self, entry: _OpenBrowserEntry) -> None:
        """后台窗口开着时，认出同一个账号已登录，就保存登录并恢复账号状态。"""
        for delay in itertools.chain((4, 4, 6, 10, 15), itertools.repeat(30)):
            await asyncio.sleep(delay)
            hub = self._hub
            if (
                self._entries.get(entry.account_id) is not entry
                or hub is None
                or not hub.cdp.connected
            ):
                return
            try:
                if await self._confirm_login_in_window(hub, entry):
                    return
            except Exception as exc:
                logger.debug("Login not confirmed in window for %s: %s", entry.account_id, exc)

    async def _confirm_login_in_window(self, hub: _ChromeHub, entry: _OpenBrowserEntry) -> bool:
        found = await read_window_identity(hub.cdp, str(entry.session_id), entry.platform)
        if found is None:
            return False
        account = self._service.get_account(entry.account_id)
        bound_uid = str(account.get("platform_uid") or "").strip()
        bound_nick = str(account.get("platform_nickname") or "").strip()
        # 有的平台只能拿 Cookie 里的编号当账号编号，重新登录后可能会变。平台接口刚报出的昵称
        # 和绑定的一样，而且软件里同平台没有重名账号，就认定是同一个账号，不再只看编号
        same_account = bool(bound_nick) and found.nickname == bound_nick and not any(
            a["id"] != entry.account_id
            and a["platform"] == entry.platform
            and bound_nick in (a.get("platform_nickname"), a.get("display_name"))
            for a in self._service.list_accounts()
        )
        if not same_account and found.uid and bound_uid and found.uid != bound_uid:
            self._log_different_login(entry)
            return False
        if not await self._sync_hub_entry_cookies(hub, entry, same_account_confirmed=same_account):
            return False
        if self._entries.get(entry.account_id) is not entry:
            return False

        from sadou.adapters._engine_loader import load_engine_module

        identity = load_engine_module("utils.account_identity")
        state_file = entry.browser_profile.parent / "storage_state.json"
        spec = identity.PLATFORM_IDENTITY_SPECS[entry.platform]
        cookies = json.loads(state_file.read_text(encoding="utf-8")).get("cookies") or []
        cookie_uid = identity.extract_cookie_uid(
            cookies, names=spec.cookie_uid_names, domains=spec.cookie_domains
        )
        identity.write_verified_identity_snapshot(
            state_file,
            platform=entry.platform,
            uid=cookie_uid or found.uid,
            nickname=found.nickname,
            avatar_url=found.avatar_url,
        )
        if same_account:
            self._service.verify_account_identity(
                entry.account_id, source="open_window", allow_uid_change=True
            )
        result = self._service.check_identity_change_and_apply(
            entry.account_id,
            require_uid_to_release_quarantine=True,
            quarantine_on_failure=False,
        )
        ok = bool(result.get("ok"))
        if ok:
            load_engine_module("utils.login_check").mark_window_confirmed(entry.browser_profile.parent)
        if ok and account.get("health_status") == "ok":
            return True
        if ok or not entry.different_login_logged:
            entry.different_login_logged = not ok
            self._service.append_system_log(
                level="info" if ok else "warning",
                category="account_check",
                action="confirm_login_in_window",
                platform=entry.platform,
                account_id=entry.account_id,
                error_code=None if ok else "platform_risk",
                message="后台窗口里已登录，账号状态已恢复" if ok else str(result.get("message") or ""),
            )
        self._event_bus.publish("account_updated", result["account"])
        return ok

    def _recheck_after_close(self, account_id: str) -> None:
        """关掉后台时账号还没恢复，就用刚保存的登录再检测一次。"""
        if self._recheck_login is None or not self._needs_login(account_id):
            return

        async def _run() -> None:
            try:
                await self._recheck_login(account_id)
            except Exception as exc:
                logger.info("Login recheck after closing the window skipped for %s: %s", account_id, exc)

        self._spawn_bg_task(_run())

    async def _inject_hub_session_state(
        self,
        hub: _ChromeHub,
        session_id: str,
        platform: str,
        profile_path: Path,
    ) -> tuple[int, list[str]]:
        raw_cookies = _load_cookies_for_profile_seed(platform, profile_path)
        cookies = _normalize_cookies_for_persistent_seed(raw_cookies)
        cdp_cookies = [c for ck in cookies if (c := _to_cdp_cookie(ck)) is not None]
        injected = 0
        injected_params: list[dict[str, Any]] = []
        if cdp_cookies:
            try:
                await hub.cdp.send(
                    "Network.setCookies",
                    {"cookies": cdp_cookies},
                    session_id=session_id,
                    timeout=15.0,
                )
                injected = len(cdp_cookies)
                injected_params = cdp_cookies
            except Exception:
                for param in cdp_cookies:
                    try:
                        await hub.cdp.send(
                            "Network.setCookie",
                            param,
                            session_id=session_id,
                            timeout=5.0,
                        )
                        injected += 1
                        injected_params.append(param)
                    except Exception:
                        continue
        allowed = allowed_domains_for_platform(platform)
        injected_keys = sorted(
            {
                canonical_cookie_key(
                    str(ck["name"]), str(ck["domain"]), str(ck.get("path") or "/")
                )
                for ck in injected_params
                if (not allowed or _cookie_domain_matches(str(ck.get("domain") or ""), allowed))
            }
        )
        origins_map = _load_origins_for_profile_seed(platform, profile_path)
        if origins_map:
            js_map = json.dumps(origins_map, ensure_ascii=False)
            script = (
                "(() => { try { "
                f"const _m = {js_map}; "
                "const _entries = _m[window.location.origin]; "
                "if (!_entries) return; "
                "for (const [k, v] of _entries) { "
                "if (window.localStorage.getItem(k) === null) window.localStorage.setItem(k, v); "
                "} } catch (e) {} })();"
            )
            try:
                await hub.cdp.send(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": script},
                    session_id=session_id,
                    timeout=5.0,
                )
            except Exception:
                logger.debug("Failed to register localStorage seed script for %s", platform)
        return injected, injected_keys

    async def _watch_exit(self, account_id: str) -> None:
        try:
            while account_id in self._entries:
                await asyncio.sleep(1.0)
                if self._reap(account_id):
                    self._publish_open_browsers()
                    self._recheck_after_close(account_id)
                    break
        except asyncio.CancelledError:
            return

    async def open(self, account_id: str, *, custom_url: str | None = None) -> dict[str, Any]:
        account = self._service.get_account(account_id)
        platform = str(account["platform"]).strip().lower()
        display_name = str(
            account.get("display_name") or account.get("platform_nickname") or account_id
        ).strip()
        self._service.assert_no_profile_dir_conflict(account_id, action_label="打开浏览器")
        target_url = _validate_target_url(platform, custom_url)

        if account_id in self._entries and not self._reap(account_id):
            existing = self._entries[account_id]
            if existing.is_hub_tab and self._is_hub_alive() and self._hub is not None and existing.target_id:
                try:
                    await self._hub.cdp.send(
                        "Target.activateTarget", {"targetId": existing.target_id}, timeout=5.0
                    )
                except Exception:
                    pass
            await asyncio.to_thread(self._focus_entry, existing)
            return {
                "account_id": account_id,
                "platform": platform,
                "display_name": existing.display_name or display_name,
                "ok": True,
                "already_open": True,
                "url": existing.url,
                "pid": getattr(existing.proc, "pid", None),
                "message": f"已将「{existing.display_name or display_name}」的浏览器窗口切到前台",
            }

        lease = self._account_locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="manual_browser",
            owner_id=f"browser_{uuid.uuid4().hex[:8]}",
            label="浏览器查看/操作",
        )
        try:
            preferred = detect_preferred_browser()
            if preferred is None:
                raise RuntimeError("未检测到本机 Chrome / Edge / Brave 浏览器，请先安装后再试")

            profile_path = Path(account["profile_dir"]).expanduser()
            browser_profile = profile_path / "browser_profile"
            browser_profile.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                try:
                    os.chmod(browser_profile, 0o700)
                except OSError:
                    pass
            exclude_from_macos_backup(browser_profile)
            if os.name != "nt" and is_chromium_profile_locked(browser_profile):
                raise RuntimeError(
                    "该账号的浏览器窗口仍在运行，请先关闭已打开的浏览器窗口后再点击「进后台」"
                )

            raw_proxy = self._service.get_account_proxy_raw(account_id)
            requires_persistent_profile = (
                platform == "youtube" or _has_live_bound_sessions(browser_profile)
            )
            if not (raw_proxy and str(raw_proxy).strip()) and not requires_persistent_profile:
                # Path A: Single-Process Shared Chrome Hub (1 Dock/Taskbar icon total).
                hub = await self._ensure_hub(preferred)
                browser_context_id: str | None = None
                target_id: str | None = None
                owner = hub.default_ctx_platform_owner.get(platform)
                use_default_ctx = owner is None or owner == account_id
                if use_default_ctx:
                    domains_map = platform_cookie_domains_map()
                    my_domains = domains_map.get(platform, ())
                    if my_domains:
                        for other_plat, other_owner in hub.default_ctx_platform_owner.items():
                            if other_plat == platform or other_owner == account_id:
                                continue
                            if _domains_overlap(my_domains, domains_map.get(other_plat, ())):
                                use_default_ctx = False
                                break
                if use_default_ctx:
                    hub.default_ctx_platform_owner[platform] = account_id
                    if hub.reusable_initial_target_id:
                        candidate_id = hub.reusable_initial_target_id
                        hub.reusable_initial_target_id = None
                        try:
                            targets_res = await hub.cdp.send("Target.getTargets", timeout=5.0)
                            if any(
                                isinstance(t, dict) and t.get("targetId") == candidate_id
                                for t in (targets_res.get("targetInfos") or [])
                            ):
                                target_id = candidate_id
                        except Exception:
                            target_id = None
                    if not target_id:
                        created = await hub.cdp.send(
                            "Target.createTarget", {"url": "about:blank"}, timeout=10.0
                        )
                        target_id = str(created.get("targetId") or "")
                else:
                    ctx_res = await hub.cdp.send("Target.createBrowserContext", {}, timeout=10.0)
                    browser_context_id = str(ctx_res.get("browserContextId") or "") or None
                    create_params: dict[str, Any] = {"url": "about:blank"}
                    if browser_context_id:
                        create_params["browserContextId"] = browser_context_id
                    created = await hub.cdp.send(
                        "Target.createTarget", create_params, timeout=10.0
                    )
                    target_id = str(created.get("targetId") or "")

                if not target_id:
                    if browser_context_id:
                        try:
                            await hub.cdp.send(
                                "Target.disposeBrowserContext",
                                {"browserContextId": browser_context_id},
                                timeout=3.0,
                            )
                        except Exception:
                            pass
                    raise RuntimeError("在共享 Chrome 窗口中创建标签页失败")

                try:
                    attach_res = await hub.cdp.send(
                        "Target.attachToTarget",
                        {"targetId": target_id, "flatten": True},
                        timeout=10.0,
                    )
                    session_id = str(attach_res.get("sessionId") or "")
                    if not session_id:
                        raise RuntimeError("附加到浏览器标签页失败")
                    await hub.cdp.send("Page.enable", {}, session_id=session_id, timeout=5.0)
                    await hub.cdp.send("Network.enable", {}, session_id=session_id, timeout=5.0)
                    _injected_count, injected_keys = await self._inject_hub_session_state(
                        hub, session_id, platform, profile_path
                    )
                    if target_url != "about:blank":
                        await hub.cdp.send(
                            "Page.navigate",
                            {"url": target_url},
                            session_id=session_id,
                            timeout=15.0,
                        )
                    await hub.cdp.send(
                        "Target.activateTarget", {"targetId": target_id}, timeout=5.0
                    )
                except Exception:
                    try:
                        await hub.cdp.send(
                            "Target.closeTarget", {"targetId": target_id}, timeout=3.0
                        )
                    except Exception:
                        pass
                    if browser_context_id:
                        try:
                            await hub.cdp.send(
                                "Target.disposeBrowserContext",
                                {"browserContextId": browser_context_id},
                                timeout=3.0,
                            )
                        except Exception:
                            pass
                    if not any(e.is_hub_tab for e in self._entries.values()):
                        await self._shutdown_hub()
                    raise

                raw_pid = getattr(hub.proc, "pid", None)
                entry = _OpenBrowserEntry(
                    account_id=account_id,
                    platform=platform,
                    url=target_url,
                    browser_name=hub.browser_name,
                    browser_profile=browser_profile,
                    proc=hub.proc,
                    pgid=hub.pgid,
                    lease=lease,
                    display_name=display_name,
                    opened_at=datetime.now(timezone.utc).isoformat(),
                    is_hub_tab=True,
                    target_id=target_id,
                    session_id=session_id,
                    browser_context_id=browser_context_id,
                    cred_mtime=_get_latest_cred_mtime(platform, profile_path),
                    injected_cookie_keys=injected_keys,
                )
                self._entries[account_id] = entry
                if platform in LIVE_IDENTITY_PLATFORMS:
                    self._spawn_bg_task(self._watch_login_in_window(entry))
                await asyncio.to_thread(self._focus_entry, entry)
                self._publish_open_browsers()
                return {
                    "account_id": account_id,
                    "platform": platform,
                    "display_name": display_name,
                    "ok": True,
                    "already_open": False,
                    "url": target_url,
                    "pid": raw_pid,
                    "message": f"已在共享 Chrome 窗口打开「{display_name}」后台标签；使用完请关闭标签再执行自动发布",
                }

            # Path B: Explicit per-account proxy uses isolated standalone browser process.
            parsed_proxy = parse_proxy_url(raw_proxy, allow_auth=True) if raw_proxy else None
            has_auth_proxy = bool(
                parsed_proxy and (parsed_proxy.get("username") or parsed_proxy.get("password"))
            )

            use_clean_native = not has_auth_proxy
            ephemeral_cache_dir: Path | None = None
            if use_clean_native:
                cookie_files = [
                    p
                    for p in (
                        profile_path / "storage_state.json",
                        profile_path / "biliup_cookies.json",
                        profile_path / "cookies.json",
                    )
                    if p.is_file()
                ]
                cookie_dbs = [
                    p
                    for p in (
                        browser_profile / "Default" / "Cookies",
                        browser_profile / "Default" / "Network" / "Cookies",
                    )
                    if p.is_file()
                ]
                marker_file = browser_profile / _MOCK_KEYCHAIN_MARKER
                sync_marker_file = browser_profile / _CHROME_COOKIE_SYNC_MARKER
                needs_seed = False
                has_dbsc = _has_device_bound_sessions(browser_profile)
                if cookie_files:
                    if has_dbsc and cookie_dbs and not _profile_has_v10_cookies(browser_profile):
                        # Never purge/overwrite live DBSC-rotated cookies with an older storage_state snapshot.
                        needs_seed = False
                    elif (
                        not cookie_dbs
                        or not marker_file.is_file()
                        or not sync_marker_file.is_file()
                        or _profile_has_v10_cookies(browser_profile)
                    ):
                        needs_seed = True
                    else:
                        try:
                            db_mtime = max(p.stat().st_mtime for p in cookie_dbs)
                            latest_cookie_mtime = max(p.stat().st_mtime for p in cookie_files)
                            needs_seed = latest_cookie_mtime > db_mtime
                        except OSError:
                            needs_seed = False
                if needs_seed:
                    seeded = await self._seed_profile_cookies(
                        platform=platform,
                        profile_dir=str(profile_path),
                        chrome_executable=preferred.executable_path,
                        proxy_url=raw_proxy,
                    )
                    if seeded:
                        for mf in (marker_file, sync_marker_file):
                            try:
                                mf.write_text("1\n", encoding="utf-8")
                                if os.name != "nt":
                                    os.chmod(mf, 0o600)
                            except OSError:
                                pass
                    else:
                        raise RuntimeError(
                            "同步账号登录态到独立浏览器失败，请关闭该账号已打开的浏览器窗口后重试"
                        )
                else:
                    for mf in (marker_file, sync_marker_file):
                        if not mf.is_file():
                            try:
                                mf.write_text("1\n", encoding="utf-8")
                                if os.name != "nt":
                                    os.chmod(mf, 0o600)
                            except OSError:
                                pass
                ephemeral_cache_dir = create_ephemeral_chrome_cache_dir()
                try:
                    args = build_clean_native_chrome_args(
                        preferred.executable_path,
                        browser_profile,
                        target_url,
                        proxy_url=raw_proxy,
                    )
                    if len(args) >= 2 and not any(str(a).startswith("--disk-cache-dir=") for a in args):
                        args = [*args[:-1], f"--disk-cache-dir={ephemeral_cache_dir}", args[-1]]
                    proc = self._spawn_native_chrome(args)
                except Exception:
                    cleanup_ephemeral_chrome_cache_dir(ephemeral_cache_dir)
                    raise
            else:
                proc = self._spawn_managed_browser_runner(
                    platform=platform,
                    profile_dir=str(profile_path),
                    chrome_executable=preferred.executable_path,
                    proxy_url=raw_proxy,
                    target_url=target_url,
                )
                try:
                    await self._wait_for_managed_startup(proc)
                except Exception:
                    for stream_name in ("stdout", "stderr"):
                        stream = getattr(proc, stream_name, None)
                        if stream is not None:
                            try:
                                stream.close()
                            except Exception:
                                pass
                    raise

            raw_pid = getattr(proc, "pid", None)
            pgid = raw_pid if isinstance(raw_pid, int) and raw_pid > 0 else None
            entry = _OpenBrowserEntry(
                account_id=account_id,
                platform=platform,
                url=target_url,
                browser_name=preferred.name,
                browser_profile=browser_profile,
                proc=proc,
                pgid=pgid,
                lease=lease,
                display_name=display_name,
                opened_at=datetime.now(timezone.utc).isoformat(),
                cache_dir=ephemeral_cache_dir,
            )
            self._entries[account_id] = entry
            entry.watcher = asyncio.create_task(self._watch_exit(account_id))
            self._publish_open_browsers()
            return {
                "account_id": account_id,
                "platform": platform,
                "display_name": display_name,
                "ok": True,
                "already_open": False,
                "url": target_url,
                "pid": raw_pid,
                "message": f"已以「{display_name}」的登录态进入平台创作后台；使用完请关闭窗口再执行自动发布",
            }
        except Exception:
            self._account_locks.release(lease)
            raise

    async def focus(self, account_id: str) -> dict[str, Any]:
        if account_id not in self._entries or self._reap(account_id):
            raise ValueError("该账号当前未打开后台窗口")
        entry = self._entries[account_id]
        if entry.is_hub_tab and self._is_hub_alive() and self._hub is not None and entry.target_id:
            try:
                await self._hub.cdp.send(
                    "Target.activateTarget", {"targetId": entry.target_id}, timeout=5.0
                )
            except Exception:
                pass
        focused = await asyncio.to_thread(self._focus_entry, entry)
        label = entry.display_name or account_id
        return {
            "account_id": account_id,
            "platform": entry.platform,
            "display_name": label,
            "ok": True,
            "focused": focused,
            "url": entry.url,
            "pid": getattr(entry.proc, "pid", None),
            "message": f"已将「{label}」后台窗口切到前台",
        }

    async def close(self, account_id: str, *, publish: bool = True) -> dict[str, Any]:
        if account_id not in self._entries or self._reap(account_id):
            if publish:
                self._publish_open_browsers()
            return {
                "account_id": account_id,
                "ok": True,
                "closed": True,
                "already_closed": True,
                "message": "窗口已关闭",
            }
        entry = self._entries.pop(account_id)
        if entry.watcher is not None and not entry.watcher.done():
            entry.watcher.cancel()
            try:
                await entry.watcher
            except asyncio.CancelledError:
                pass
        if entry.is_hub_tab:
            hub = self._hub
            if hub is not None and hub.cdp.connected:
                await self._sync_hub_entry_cookies(hub, entry)
                if entry.target_id:
                    try:
                        await hub.cdp.send(
                            "Target.closeTarget", {"targetId": entry.target_id}, timeout=3.0
                        )
                    except Exception:
                        pass
                if entry.browser_context_id:
                    try:
                        await hub.cdp.send(
                            "Target.disposeBrowserContext",
                            {"browserContextId": entry.browser_context_id},
                            timeout=3.0,
                        )
                    except Exception:
                        pass
            self._account_locks.release(entry.lease)
            self._recheck_after_close(account_id)
            if not any(e.is_hub_tab for e in self._entries.values()) and self._hub is not None:
                await self._shutdown_hub()
            if publish:
                self._publish_open_browsers()
            label = entry.display_name or account_id
            return {
                "account_id": account_id,
                "platform": entry.platform,
                "display_name": label,
                "ok": True,
                "closed": True,
                "already_closed": False,
                "message": f"已关闭「{label}」后台标签并释放账号锁",
            }
        try:
            await self._terminate_entry_process(entry)
        finally:
            self._cleanup_entry_resources(entry)
            self._account_locks.release(entry.lease)
            self._recheck_after_close(account_id)
        if publish:
            self._publish_open_browsers()
        label = entry.display_name or account_id
        return {
            "account_id": account_id,
            "platform": entry.platform,
            "display_name": label,
            "ok": True,
            "closed": True,
            "already_closed": False,
            "message": f"已关闭「{label}」后台窗口并释放账号锁",
        }

    async def close_all(self) -> dict[str, Any]:
        for aid in list(self._entries.keys()):
            self._reap(aid)
        ids = list(self._entries.keys())
        for aid in ids:
            await self.close(aid, publish=False)
        if self._hub is not None:
            await self._shutdown_hub()
        self._publish_open_browsers()
        return {
            "ok": True,
            "closed_count": len(ids),
            "closed_account_ids": ids,
            "message": (
                f"已关闭 {len(ids)} 个后台窗口并释放账号锁"
                if ids
                else "当前没有已打开的后台窗口"
            ),
        }

    async def refresh(self, account_id: str, *, custom_url: str | None = None) -> dict[str, Any]:
        is_open = account_id in self._entries and not self._reap(account_id)
        if is_open:
            entry = self._entries[account_id]
            if (
                entry.is_hub_tab
                and self._is_hub_alive()
                and self._hub is not None
                and entry.session_id
                and entry.target_id
            ):
                hub = self._hub
                profile_path = entry.browser_profile.parent
                latest_mtime = _get_latest_cred_mtime(entry.platform, profile_path)
                if latest_mtime > entry.cred_mtime:
                    _injected_count, injected_keys = await self._inject_hub_session_state(
                        hub, entry.session_id, entry.platform, profile_path
                    )
                    entry.injected_cookie_keys = injected_keys
                    entry.cred_mtime = latest_mtime
                url_changed = False
                if custom_url is not None and str(custom_url).strip():
                    next_url = _validate_target_url(entry.platform, custom_url)
                    await hub.cdp.send(
                        "Page.navigate",
                        {"url": next_url},
                        session_id=entry.session_id,
                        timeout=15.0,
                    )
                    url_changed = next_url != entry.url
                    entry.url = next_url
                else:
                    await hub.cdp.send(
                        "Page.reload",
                        {"ignoreCache": False},
                        session_id=entry.session_id,
                        timeout=15.0,
                    )
                try:
                    await hub.cdp.send(
                        "Target.activateTarget", {"targetId": entry.target_id}, timeout=5.0
                    )
                except Exception:
                    pass
                await asyncio.to_thread(self._focus_entry, entry)
                if url_changed:
                    self._publish_open_browsers()
                label = entry.display_name or account_id
                return {
                    "account_id": account_id,
                    "platform": entry.platform,
                    "display_name": label,
                    "ok": True,
                    "already_open": True,
                    "refreshed": True,
                    "url": entry.url,
                    "pid": getattr(entry.proc, "pid", None),
                    "message": f"已刷新「{label}」的平台后台标签",
                }
        target_url: str | None
        if custom_url is not None and str(custom_url).strip():
            account = self._service.get_account(account_id)
            target_url = _validate_target_url(str(account["platform"]), custom_url)
        elif is_open:
            target_url = self._entries[account_id].url
        else:
            target_url = None
        if is_open:
            await self.close(account_id, publish=False)
        res = await self.open(account_id, custom_url=target_url)
        label = res.get("display_name") or account_id
        return {
            **res,
            "refreshed": True,
            "message": f"已刷新「{label}」的平台后台窗口",
        }

    def list_open(self) -> list[dict[str, Any]]:
        for aid in list(self._entries.keys()):
            self._reap(aid)
        return [
            {
                "account_id": e.account_id,
                "platform": e.platform,
                "display_name": e.display_name or e.account_id,
                "url": e.url,
                "pid": getattr(e.proc, "pid", None),
                "browser_name": e.browser_name,
                "opened_at": e.opened_at,
            }
            for e in self._entries.values()
        ]

    def acquire_embedded(self, account_id: str, *, custom_url: str | None = None) -> dict[str, Any]:
        """Acquire an account lease and return normalized cookies/origins for Electron WebContentsView."""
        account = self._service.get_account(account_id)
        platform = str(account["platform"]).strip().lower()
        display_name = str(
            account.get("display_name") or account.get("platform_nickname") or account_id
        ).strip()
        self._service.assert_no_profile_dir_conflict(account_id, action_label="软件内打开后台")
        target_url = _validate_target_url(platform, custom_url)

        existing = self._embedded_leases.get(account_id)
        if existing is None:
            lease = self._account_locks.try_acquire(
                account["profile_dir"],
                account_id=account_id,
                owner_kind="embedded_browser",
                owner_id=f"embedded_{uuid.uuid4().hex[:8]}",
                label="软件内浏览后台",
            )
            self._embedded_leases[account_id] = lease
        else:
            lease = existing

        profile_path = Path(account["profile_dir"]).expanduser()
        raw_proxy = self._service.get_account_proxy_raw(account_id)
        cookies = _normalize_cookies_for_persistent_seed(
            _load_cookies_for_profile_seed(platform, profile_path)
        )
        origins = _load_origins_for_profile_seed(platform, profile_path)
        return {
            "ok": True,
            "account_id": account_id,
            "platform": platform,
            "display_name": display_name,
            "url": target_url,
            "proxy_url": raw_proxy,
            "lease_id": lease.owner_id,
            "cookies": cookies,
            "origins": origins,
        }

    def release_embedded(self, account_id: str, *, lease_id: str | None = None) -> dict[str, Any]:
        """Release an embedded browser account lease idempotently."""
        existing = self._embedded_leases.get(account_id)
        if existing is None:
            return {"ok": True, "account_id": account_id, "released": False}
        if lease_id and existing.owner_id != lease_id:
            return {"ok": True, "account_id": account_id, "released": False}
        self._embedded_leases.pop(account_id, None)
        self._recent_embedded_releases[account_id] = (existing.owner_id, time.monotonic())
        self._account_locks.release(existing)
        return {"ok": True, "account_id": account_id, "released": True}

    def sync_embedded_session(
        self,
        account_id: str,
        *,
        lease_id: str | None = None,
        base_injected_keys: list[str] | None = None,
        cookies: list[dict[str, Any]] | None = None,
        origins: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate lease ownership and safely 3-way merge Electron cookies back to storage_state.json."""
        from sadou.embedded_sync import sync_embedded_session as _do_sync

        account = self._service.get_account(account_id)
        clean_lease = str(lease_id or "").strip()
        active_lease = self._embedded_leases.get(account_id)
        lease_ok = False
        if active_lease is not None:
            if clean_lease and active_lease.owner_id == clean_lease:
                lease_ok = True
        elif clean_lease and not self._account_locks.is_busy(account["profile_dir"]):
            recent = self._recent_embedded_releases.get(account_id)
            if recent is not None and recent[0] == clean_lease and (time.monotonic() - recent[1]) <= 60.0:
                lease_ok = True
        if not lease_ok:
            raise ValueError("内嵌浏览器会话租约无效或已过期，已拒绝回写登录态")

        platform = str(account["platform"]).strip().lower()
        profile_path = Path(account["profile_dir"]).expanduser()
        expected_uid = str(account.get("platform_uid") or "").strip() or None
        result = _do_sync(
            platform=platform,
            profile_dir=profile_path,
            base_injected_keys=list(base_injected_keys or []),
            raw_cookies=list(cookies or []),
            raw_origins=origins if isinstance(origins, dict) else None,
            expected_platform_uid=expected_uid,
        )
        return result

    def release_all_embedded(self) -> dict[str, Any]:
        """Release all embedded browser account leases."""
        items = list(self._embedded_leases.items())
        self._embedded_leases.clear()
        now_mono = time.monotonic()
        for aid, lease in items:
            self._recent_embedded_releases[aid] = (lease.owner_id, now_mono)
            self._account_locks.release(lease)
        return {"ok": True, "released_count": len(items)}

    async def shutdown(self) -> None:
        for aid, entry in list(self._entries.items()):
            if entry.watcher is not None and not entry.watcher.done():
                entry.watcher.cancel()
                try:
                    await entry.watcher
                except asyncio.CancelledError:
                    pass
            self._entries.pop(aid, None)
            self._account_locks.release(entry.lease)
        self.release_all_embedded()
        if self._hub is not None:
            await self._shutdown_hub()
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
