"""Per-account manual browser launcher sharing each account's isolated persistent profile and lock."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sau_desktop.account_locks import AccountLease, AccountLockManager
from sau_desktop.browser import (
    cleanup_ephemeral_chrome_cache_dir,
    create_ephemeral_chrome_cache_dir,
    detect_preferred_browser,
    is_chromium_profile_locked,
    parse_proxy_url,
    prune_browser_profile_caches,
    resolve_headless_browser_executable,
    windows_no_window_flags,
)
from sau_desktop.config import exclude_from_macos_backup
from sau_desktop.events import EventBus
from sau_desktop.login_sessions import (
    _activate_macos_app,
    _activate_macos_process_by_pid,
    _is_pgid_alive,
    build_clean_native_chrome_args,
)
from sau_desktop.protocol import RunnerRequest, parse_runner_event
from sau_desktop.service import ControlPlaneService

logger = logging.getLogger("sau_desktop.browser_sessions")

_MOCK_KEYCHAIN_MARKER = ".sau_mock_keychain_v1"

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
}


def _validate_target_url(platform: str, custom_url: str | None) -> str:
    if custom_url is not None and str(custom_url).strip():
        raw = str(custom_url).strip()
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("仅支持有效的 http:// 或 https:// 页面地址")
        return raw
    return PLATFORM_CREATOR_URLS.get(platform.strip().lower(), "about:blank")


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
    cache_dir: Path | None = None
    watcher: asyncio.Task[None] | None = None


class ManualBrowserSessionManager:
    """Launch and track per-account visible browsers under AccountLockManager mutual exclusion."""

    def __init__(
        self,
        *,
        service: ControlPlaneService,
        account_locks: AccountLockManager,
        event_bus: EventBus,
    ) -> None:
        self._service = service
        self._account_locks = account_locks
        self._event_bus = event_bus
        self._entries: dict[str, _OpenBrowserEntry] = {}

    def _reap(self, account_id: str) -> bool:
        entry = self._entries.get(account_id)
        if entry is None:
            return True
        if entry.proc is not None and entry.proc.poll() is None:
            return False
        pgid_alive = os.name != "nt" and entry.pgid is not None and _is_pgid_alive(entry.pgid)
        lock_held = os.name != "nt" and is_chromium_profile_locked(entry.browser_profile)
        if pgid_alive or lock_held:
            return False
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
        self._entries.pop(account_id, None)
        self._account_locks.release(entry.lease)
        return True

    def _focus_entry(self, entry: _OpenBrowserEntry) -> bool:
        if sys.platform == "darwin":
            raw_pid = getattr(entry.proc, "pid", None)
            if isinstance(raw_pid, int) and raw_pid > 0 and _activate_macos_process_by_pid(raw_pid):
                return True
            if entry.browser_name and _activate_macos_app(entry.browser_name):
                return True
        return False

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
            headless_chrome_executable=resolve_headless_browser_executable(chrome_executable),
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
            "sau_desktop.sau_runner",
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
            [sys.executable, "-m", "sau_desktop.sau_runner"],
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

    async def _watch_exit(self, account_id: str) -> None:
        try:
            while account_id in self._entries:
                await asyncio.sleep(1.0)
                if self._reap(account_id):
                    break
        except asyncio.CancelledError:
            return

    async def open(self, account_id: str, *, custom_url: str | None = None) -> dict[str, Any]:
        account = self._service.get_account(account_id)
        platform = str(account["platform"]).strip().lower()
        self._service.assert_no_profile_dir_conflict(account_id, action_label="打开浏览器")
        target_url = _validate_target_url(platform, custom_url)

        if account_id in self._entries and not self._reap(account_id):
            existing = self._entries[account_id]
            self._focus_entry(existing)
            return {
                "account_id": account_id,
                "platform": platform,
                "ok": True,
                "already_open": True,
                "url": existing.url,
                "pid": getattr(existing.proc, "pid", None),
                "message": "已将该账号的浏览器窗口切到前台",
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
                needs_seed = False
                if cookie_files:
                    if not cookie_dbs or not marker_file.is_file():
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
                        try:
                            marker_file.write_text("1\n", encoding="utf-8")
                            if os.name != "nt":
                                os.chmod(marker_file, 0o600)
                        except OSError:
                            pass
                    else:
                        raise RuntimeError(
                            "同步账号登录态到独立浏览器失败，请关闭该账号已打开的浏览器窗口后重试"
                        )
                elif not marker_file.is_file():
                    try:
                        marker_file.write_text("1\n", encoding="utf-8")
                        if os.name != "nt":
                            os.chmod(marker_file, 0o600)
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
                cache_dir=ephemeral_cache_dir,
            )
            self._entries[account_id] = entry
            entry.watcher = asyncio.create_task(self._watch_exit(account_id))
            return {
                "account_id": account_id,
                "platform": platform,
                "ok": True,
                "already_open": False,
                "url": target_url,
                "pid": raw_pid,
                "message": f"已以「{account['display_name']}」的登录态进入平台创作后台；使用完请关闭窗口再执行自动发布",
            }
        except Exception:
            self._account_locks.release(lease)
            raise

    def list_open(self) -> list[dict[str, Any]]:
        for aid in list(self._entries.keys()):
            self._reap(aid)
        return [
            {
                "account_id": e.account_id,
                "platform": e.platform,
                "url": e.url,
                "pid": getattr(e.proc, "pid", None),
            }
            for e in self._entries.values()
        ]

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
