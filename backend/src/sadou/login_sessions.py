"""Async per-account QR login session manager with focus, cancel, QR streaming, lease locking, and zero-CDP clean native login."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import subprocess
import sys
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from sadou.account_locks import AccountBusyError, AccountLease, AccountLockManager
from sadou.adapters.sau_adapter import SauAdapter
from sadou.browser import (
    ProfileLockError,
    acquire_profile_lock,
    build_lean_chrome_args,
    check_chrome_profile_compatibility,
    cleanup_ephemeral_chrome_cache_dir,
    create_ephemeral_chrome_cache_dir,
    detect_preferred_browser,
    is_chromium_profile_locked,
    parse_proxy_url,
    prune_browser_profile_caches,
    read_chromium_singleton_pid,
    resolve_headless_browser_executable,
)
from sadou.config import exclude_from_macos_backup
from sadou.events import EventBus
from sadou.protocol import RunnerEvent, RunnerRequest
from sadou.service import ControlPlaneService

logger = logging.getLogger("sadou.login_sessions")

DEFAULT_LOGIN_TIMEOUT_SECONDS = 20 * 60
LoginSessionStatus = Literal[
    "idle",
    "starting",
    "waiting_human",
    "closing",
    "verifying",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
]
LoginMode = Literal["standard", "clean_native", "in_app_qr", "terminal_fallback"]
_ACTIVE_STATUSES = frozenset({"starting", "waiting_human", "closing", "verifying", "cancelling"})


def _default_login_mode(platform: str) -> LoginMode:
    plat = platform.strip().lower()
    if plat in CLEAN_NATIVE_LOGIN_PLATFORMS:
        return "clean_native"
    if plat == "bilibili":
        return "in_app_qr"
    return "standard"

CLEAN_NATIVE_LOGIN_PLATFORMS: frozenset[str] = frozenset(
    {"youtube", "instagram", "facebook", "facebook-page", "threads"}
)
CLEAN_LOGIN_START_URLS: dict[str, str] = {
    "youtube": "https://studio.youtube.com/",
    "instagram": "https://www.instagram.com/accounts/login/",
    "facebook": "https://www.facebook.com/login",
    "facebook-page": "https://business.facebook.com/",
    "threads": "https://www.threads.net/login",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_transcript(
    events: list[dict[str, Any]],
    *,
    exit_code: int | None = None,
    stderr_tail: str = "",
) -> str:
    lines: list[str] = []
    for evt in events:
        etype = evt.get("event", "")
        if etype == "log":
            lvl = str(evt.get("level") or "info").upper()
            lines.append(f"[{lvl}] {evt.get('message') or ''}")
        elif etype == "progress":
            lines.append(f"[PROGRESS {evt.get('percent', 0)}%] {evt.get('phase') or ''}")
        elif etype == "waiting_human":
            suffix = " [QR_IMAGE]" if evt.get("qr_data_url") else ""
            lines.append(f"[WAITING_HUMAN:{evt.get('reason') or ''}]{suffix} {evt.get('message') or ''}")
        elif etype == "commit_point":
            lines.append(f"[COMMIT_POINT] {evt.get('message') or ''}")
        elif etype == "error":
            lines.append(f"[ERROR:{evt.get('code') or ''}] {evt.get('message') or ''}")
        elif etype == "receipt":
            lines.append(f"[RECEIPT:{evt.get('status') or ''}] {evt.get('message') or ''}")
    if exit_code is not None:
        lines.append(f"[EXIT_CODE] {exit_code}")
    if stderr_tail:
        lines.append(f"[STDERR]\n{stderr_tail}")
    return "\n".join(lines)


def _activate_macos_process_by_pid(pid: int) -> bool:
    script = f'tell application "System Events" to set frontmost of first process whose unix id is {int(pid)} to true'
    try:
        res = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _activate_macos_app(app_name: str) -> bool:
    try:
        res = subprocess.run(
            ["open", "-a", app_name],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def validate_clean_native_proxy(proxy_url: str | None) -> str | None:
    """Validate proxy for native Chrome; strictly forbid silent bypass of auth proxies."""
    cfg = parse_proxy_url(proxy_url, allow_auth=False)
    return cfg["server"] if cfg is not None else None


def build_clean_native_chrome_args(
    chrome_executable: str,
    browser_profile: Path,
    start_url: str,
    *,
    proxy_url: str | None = None,
    cache_dir: Path | str | None = None,
) -> list[str]:
    """Build zero-CDP native Chrome launch flags (never passes --remote-debugging-port)."""
    normalized_proxy = validate_clean_native_proxy(proxy_url)
    args = [
        chrome_executable,
        f"--user-data-dir={browser_profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--use-mock-keychain",
        "--password-store=basic",
    ]
    args.extend(build_lean_chrome_args(cache_dir))
    if normalized_proxy:
        args.append(f"--proxy-server={normalized_proxy}")
    args.append(start_url)
    return args


def _terminate_pid(
    pid: int,
    *,
    graceful_timeout: float = 5.0,
    deadline: float | None = None,
) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    term_sig = getattr(signal, "SIGTERM", None)
    if term_sig is None:
        return
    try:
        os.kill(pid, term_sig)
    except (ProcessLookupError, PermissionError, OSError):
        return
    eff_deadline = (
        min(time.monotonic() + max(0.5, graceful_timeout), deadline)
        if deadline is not None
        else time.monotonic() + max(0.5, graceful_timeout)
    )
    while time.monotonic() < eff_deadline:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError, OSError):
            return
        time.sleep(0.15)
    kill_sig = getattr(signal, "SIGKILL", None)
    if kill_sig is not None:
        try:
            os.kill(pid, kill_sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _is_pgid_alive(pgid: int) -> bool:
    if os.name == "nt" or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True


def _is_pid_owned_by_proc(proc: Any, candidate_pid: int) -> bool:
    """Confirm candidate_pid belongs to the session's launched process or process group."""
    proc_pid = getattr(proc, "pid", None)
    if not isinstance(proc_pid, int) or proc_pid <= 0:
        return False
    if candidate_pid == proc_pid:
        return True
    if os.name != "nt":
        try:
            return os.getpgid(candidate_pid) == proc_pid
        except (ProcessLookupError, PermissionError, OSError):
            return False
    return False


def _terminate_native_chrome(
    proc: Any,
    browser_profile: Path,
    *,
    graceful_timeout: float = 6.0,
    allow_force_kill: bool = True,
    deadline: float | None = None,
) -> bool:
    """Stop our native Chrome process cleanly and report whether process, group & lock are released."""
    now = time.monotonic()
    eff_deadline = min(now + max(0.05, graceful_timeout), deadline) if deadline is not None else now + max(0.05, graceful_timeout)
    known_pgid: int | None = None
    if proc is not None:
        raw_pid = getattr(proc, "pid", None)
        if isinstance(raw_pid, int) and raw_pid > 0:
            known_pgid = raw_pid
        try:
            if proc.poll() is None:
                if os.name != "nt" and known_pgid is not None:
                    try:
                        os.killpg(known_pgid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError, OSError, AttributeError):
                        proc.terminate()
                elif allow_force_kill:
                    proc.terminate()
        except Exception:
            pass
    if os.name != "nt":
        lock_pid = read_chromium_singleton_pid(browser_profile)
        if lock_pid is not None and _is_pid_owned_by_proc(proc, lock_pid):
            if allow_force_kill:
                rem = max(0.05, eff_deadline - time.monotonic())
                _terminate_pid(lock_pid, graceful_timeout=rem, deadline=eff_deadline)
            else:
                try:
                    os.kill(lock_pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
    if proc is not None:
        try:
            proc.wait(timeout=max(0.05, eff_deadline - time.monotonic()))
        except Exception:
            if allow_force_kill:
                try:
                    if os.name != "nt" and known_pgid is not None:
                        os.killpg(known_pgid, signal.SIGKILL)
                    else:
                        proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=min(3.0, max(0.1, (eff_deadline + 3.0) - time.monotonic())))
                except Exception:
                    pass
    proc_exited = proc is None or proc.poll() is not None
    if not proc_exited:
        return False
    if os.name != "nt":
        if is_chromium_profile_locked(browser_profile):
            return False
        if known_pgid is not None and _is_pgid_alive(known_pgid):
            return False
        return True
    return True


_INLINE_DATA_IMAGE_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")


def _sanitize_event_for_history(dumped: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(dumped)
    if "qr_data_url" in cleaned:
        has_qr = bool(cleaned.pop("qr_data_url", None))
        cleaned["has_qr"] = has_qr
    if isinstance(cleaned.get("message"), str) and "data:image/" in cleaned["message"]:
        cleaned["message"] = _INLINE_DATA_IMAGE_RE.sub("[QR_IMAGE_REDACTED]", cleaned["message"])
    return cleaned


@dataclass
class LoginSession:
    session_id: str
    account_id: str
    platform: str
    display_name: str
    status: LoginSessionStatus
    message: str
    started_at: str
    updated_at: str
    expires_at: str | None
    timeout_seconds: int
    version: int = 1
    daemon_epoch: str = ""
    session_seq: int = 0
    login_mode: LoginMode = "standard"
    qr_data_url: str | None = None
    qr_updated_at: str | None = None
    error_code: str | None = None
    health_status: str = "unknown"
    can_focus: bool = False
    can_complete: bool = False
    _cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _complete_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _task: asyncio.Task[None] | None = field(default=None, repr=False)
    _lease: AccountLease | None = field(default=None, repr=False)
    _paused_job_ids: list[str] = field(default_factory=list, repr=False)
    _freeze_ts: str | None = field(default=None, repr=False)
    _initial_platform_uid: str | None = field(default=None, repr=False)
    _profile_dir: Path | None = field(default=None, repr=False)
    _keep_lease_on_exit: bool = field(default=False, repr=False)
    _events: list[dict[str, Any]] = field(default_factory=list, repr=False)

    @property
    def is_active(self) -> bool:
        return self.status in _ACTIVE_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "daemon_epoch": self.daemon_epoch,
            "session_seq": self.session_seq,
            "version": self.version,
            "account_id": self.account_id,
            "platform": self.platform,
            "display_name": self.display_name,
            "status": self.status,
            "message": self.message,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
            "timeout_seconds": self.timeout_seconds,
            "login_mode": self.login_mode,
            "qr_data_url": self.qr_data_url if self.is_active else None,
            "qr_updated_at": self.qr_updated_at if self.is_active else None,
            "error_code": self.error_code,
            "health_status": self.health_status,
            "can_focus": self.can_focus and self.is_active,
            "can_complete": self.can_complete and self.is_active,
        }


class LoginSessionManager:
    """Manage background async login sessions keyed by account_id."""

    def __init__(
        self,
        *,
        service: ControlPlaneService,
        adapter: SauAdapter,
        event_bus: EventBus,
        account_locks: AccountLockManager | None = None,
        adapter_provider: Callable[[], SauAdapter] | None = None,
    ) -> None:
        self._service = service
        self._adapter = adapter
        self._initial_adapter = adapter
        self._adapter_provider = adapter_provider
        self._event_bus = event_bus
        self._account_locks = account_locks or AccountLockManager()
        self._sessions: dict[str, LoginSession] = {}
        self._retained_leases: dict[str, tuple[int | None, Path, AccountLease]] = {}
        self._max_history = 50
        self._daemon_epoch = f"de_{uuid.uuid4().hex[:12]}"
        self._seq_counter = 0

    def _next_seq(self) -> int:
        self._seq_counter += 1
        return self._seq_counter

    def _reap_retained_lease(self, account_id: str) -> bool:
        """Release a retained lease automatically once its PGID and profile lock are both gone."""
        entry = self._retained_leases.get(account_id)
        if entry is None:
            return True
        pgid, browser_profile, lease = entry
        pgid_alive = os.name != "nt" and pgid is not None and _is_pgid_alive(pgid)
        lock_held = os.name != "nt" and is_chromium_profile_locked(browser_profile)
        if pgid_alive or lock_held:
            return False
        self._retained_leases.pop(account_id, None)
        self._account_locks.release(lease)
        return True

    def _retain_failed_cleanup_lease(
        self,
        session: LoginSession,
        proc: Any,
        browser_profile: Path,
    ) -> None:
        raw_pid = getattr(proc, "pid", None)
        pgid = raw_pid if isinstance(raw_pid, int) and raw_pid > 0 else None
        if session._lease is not None:
            self._retained_leases[session.account_id] = (pgid, browser_profile, session._lease)
            session._keep_lease_on_exit = True

    def purge_account(self, account_id: str) -> None:
        """Remove cached session state for a deleted account so recreated IDs never inherit it."""
        self._reap_retained_lease(account_id)
        session = self._sessions.pop(account_id, None)
        if session is not None:
            session.qr_data_url = None
            session._events.clear()
            if session._lease is not None and not session._keep_lease_on_exit:
                self._account_locks.release(session._lease)
                session._lease = None

    def _current_adapter(self) -> Any:
        if self._adapter is not self._initial_adapter:
            return self._adapter
        if self._adapter_provider is not None:
            return self._adapter_provider()
        return self._adapter

    def _idle_snapshot(self, account_id: str) -> dict[str, Any]:
        now_iso = _utc_now().isoformat()
        platform = ""
        display_name = ""
        health_status = "unknown"
        try:
            acc = self._service.get_account(account_id)
            platform = str(acc["platform"])
            display_name = str(acc["display_name"])
            health_status = str(acc["health_status"])
        except Exception:
            pass
        return {
            "session_id": "",
            "daemon_epoch": self._daemon_epoch,
            "session_seq": 0,
            "version": 0,
            "account_id": account_id,
            "platform": platform,
            "display_name": display_name,
            "status": "idle",
            "message": "",
            "started_at": now_iso,
            "updated_at": now_iso,
            "expires_at": None,
            "timeout_seconds": DEFAULT_LOGIN_TIMEOUT_SECONDS,
            "login_mode": _default_login_mode(platform),
            "qr_data_url": None,
            "qr_updated_at": None,
            "error_code": None,
            "health_status": health_status,
            "can_focus": False,
            "can_complete": False,
        }

    def _publish(self, session: LoginSession) -> None:
        session.version += 1
        session.updated_at = _utc_now().isoformat()
        self._event_bus.publish("login_session_updated", session.to_dict())

    def _safe_log(self, **kwargs: Any) -> None:
        try:
            self._service.append_system_log(**kwargs)
        except Exception:
            logger.exception("Failed to persist login session log")

    def _prune_inactive(self) -> None:
        if len(self._sessions) <= self._max_history:
            return
        inactive = sorted(
            (s for s in self._sessions.values() if not s.is_active),
            key=lambda s: s.updated_at,
        )
        while len(self._sessions) > self._max_history and inactive:
            victim = inactive.pop(0)
            self._sessions.pop(victim.account_id, None)

    def _launch_clean_chrome_process(self, args: list[str]) -> Any:
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        return subprocess.Popen(args, **popen_kwargs)

    def get(self, account_id: str) -> dict[str, Any]:
        self._reap_retained_lease(account_id)
        session = self._sessions.get(account_id)
        if session is None:
            return self._idle_snapshot(account_id)
        return session.to_dict()

    def list_sessions(self) -> list[dict[str, Any]]:
        for acc_id in list(self._retained_leases.keys()):
            self._reap_retained_lease(acc_id)
        ordered = sorted(
            self._sessions.values(),
            key=lambda s: (0 if s.is_active else 1, s.updated_at),
            reverse=False,
        )
        return [s.to_dict() for s in ordered]

    def focus(self, account_id: str) -> dict[str, Any]:
        account = self._service.get_account(account_id)
        platform = str(account["platform"]).strip().lower()
        profile_dir = Path(str(account["profile_dir"])).expanduser()
        browser_profile = profile_dir / "browser_profile"

        if sys.platform == "darwin":
            if platform == "bilibili":
                active = self._sessions.get(account_id)
                if active is not None and active.is_active and active.login_mode == "in_app_qr":
                    return {
                        "ok": False,
                        "focused": False,
                        "message": "当前为软件内直接扫码，无需外部登录窗口",
                    }
                focused = _activate_macos_app("Terminal")
                return {
                    "ok": focused,
                    "focused": focused,
                    "message": "已尝试将 B 站登录终端置顶" if focused else "未找到正在运行的终端窗口",
                }
            pid = read_chromium_singleton_pid(browser_profile)
            if pid is not None and _activate_macos_process_by_pid(pid):
                return {"ok": True, "focused": True, "message": "已将登录浏览器窗口唤到前台"}
            preferred = detect_preferred_browser()
            if preferred is not None:
                app_name = (preferred.name or "Google Chrome").removesuffix(" (自定义)").strip() or "Google Chrome"
                focused = _activate_macos_app(app_name)
                return {
                    "ok": focused,
                    "focused": focused,
                    "message": f"已尝试唤起 {app_name} 窗口" if focused else f"未能唤起 {app_name} 窗口",
                }
            return {"ok": False, "focused": False, "message": "未检测到可唤起的登录窗口"}

        return {
            "ok": False,
            "focused": False,
            "message": "当前系统暂不支持自动置顶，请从任务栏手动切换到登录浏览器窗口",
        }

    def start(
        self,
        account_id: str,
        *,
        timeout_seconds: int = DEFAULT_LOGIN_TIMEOUT_SECONDS,
        login_mode: Literal["auto", "terminal_fallback"] = "auto",
    ) -> dict[str, Any]:
        timeout_seconds = max(30, min(DEFAULT_LOGIN_TIMEOUT_SECONDS, int(timeout_seconds)))
        account = self._service.get_account(account_id)
        platform = str(account["platform"]).strip().lower()
        display_name = str(account["display_name"])
        profile_dir = Path(str(account["profile_dir"])).expanduser()
        browser_profile = profile_dir / "browser_profile"

        existing = self._sessions.get(account_id)
        if existing is not None and existing.is_active:
            task_alive = existing._task is None or not existing._task.done()
            if task_alive:
                try:
                    self.focus(account_id)
                except Exception:
                    pass
                return existing.to_dict()
            # Reap dead task that left session stuck in active state and leaked its lease.
            self._finalize_session(
                existing,
                cancelled=False,
                ok=False,
                message="上一轮登录任务异常中止，已自动回收锁",
                error_code="engine_bug",
                events=list(existing._events),
                exit_code=None,
                stderr_tail="",
            )

        try:
            self._service.assert_no_profile_dir_conflict(account_id, action_label="账号登录")
        except ValueError as exc:
            return self._record_failed_start(account, platform, timeout_seconds, str(exc), "platform_risk")

        preferred = detect_preferred_browser()
        if preferred is not None and platform not in {"bilibili", "x"}:
            try:
                check_chrome_profile_compatibility(preferred.executable_path, browser_profile)
            except ValueError as exc:
                return self._record_failed_start(account, platform, timeout_seconds, str(exc), "user_input")

        proxy_url = self._service.get_account_proxy_raw(account_id)
        if platform in CLEAN_NATIVE_LOGIN_PLATFORMS:
            if preferred is None:
                return self._record_failed_start(
                    account, platform, timeout_seconds, "未检测到本机 Chrome/Edge/Brave，请先安装浏览器", "user_input"
                )
            try:
                validate_clean_native_proxy(proxy_url)
            except ValueError as exc:
                return self._record_failed_start(account, platform, timeout_seconds, str(exc), "user_input")
            if os.name != "nt" and is_chromium_profile_locked(browser_profile):
                return self._record_failed_start(
                    account,
                    platform,
                    timeout_seconds,
                    "该账号的浏览器登录空间正被占用，请先关闭已打开的浏览器窗口后重试",
                    "platform_risk",
                )
            if not self._reap_retained_lease(account_id):
                return self._record_failed_start(
                    account,
                    platform,
                    timeout_seconds,
                    "上一轮原生浏览器进程组仍在后台运行，请完全关闭浏览器后再重试",
                    "platform_risk",
                )

        try:
            profile_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return self._record_failed_start(
                account,
                platform,
                timeout_seconds,
                f"无法创建账号浏览器目录：{exc}",
                "engine_bug",
            )

        session_id = f"ls_{uuid.uuid4().hex[:12]}"
        try:
            lease = self._account_locks.try_acquire(
                str(profile_dir),
                account_id=account_id,
                owner_kind="login",
                owner_id=session_id,
                label="账号登录",
            )
        except AccountBusyError as exc:
            return self._record_failed_start(account, platform, timeout_seconds, str(exc), "platform_risk")

        try:
            now = _utc_now()
            expires_at = (now + timedelta(seconds=timeout_seconds)).isoformat()
            seq = self._next_seq()
            if platform in CLEAN_NATIVE_LOGIN_PLATFORMS:
                assert preferred is not None
                session = LoginSession(
                    session_id=session_id,
                    daemon_epoch=self._daemon_epoch,
                    session_seq=seq,
                    account_id=account_id,
                    platform=platform,
                    display_name=display_name,
                    status="starting",
                    message="正在以纯净无 CDP 模式启动本机原生浏览器...",
                    started_at=now.isoformat(),
                    updated_at=now.isoformat(),
                    expires_at=expires_at,
                    timeout_seconds=timeout_seconds,
                    login_mode="clean_native",
                    health_status=str(account["health_status"]),
                    can_focus=True,
                    can_complete=False,
                    _lease=lease,
                    _initial_platform_uid=(str(account.get("platform_uid") or "").strip() or None),
                    _profile_dir=profile_dir,
                )
                self._sessions[account_id] = session
                self._prune_inactive()
                self._publish(session)
                session._task = asyncio.create_task(
                    self._run_clean_native_session(
                        session,
                        profile_dir,
                        preferred.executable_path,
                        proxy_url,
                    )
                )
                return session.to_dict()

            if platform == "bilibili":
                resolved_mode: LoginMode = (
                    "terminal_fallback" if login_mode == "terminal_fallback" else "in_app_qr"
                )
                start_message = (
                    "正在启动 B 站 biliup 终端登录..."
                    if resolved_mode == "terminal_fallback"
                    else "正在获取 B 站登录二维码..."
                )
                can_focus = resolved_mode == "terminal_fallback"
            else:
                resolved_mode = "standard"
                start_message = "正在启动独立浏览器登录窗口，请稍候..."
                can_focus = True

            session = LoginSession(
                session_id=session_id,
                daemon_epoch=self._daemon_epoch,
                session_seq=seq,
                account_id=account_id,
                platform=platform,
                display_name=display_name,
                status="starting",
                message=start_message,
                started_at=now.isoformat(),
                updated_at=now.isoformat(),
                expires_at=expires_at,
                timeout_seconds=timeout_seconds,
                login_mode=resolved_mode,
                health_status=str(account["health_status"]),
                can_focus=can_focus,
                can_complete=False,
                _lease=lease,
                _initial_platform_uid=(str(account.get("platform_uid") or "").strip() or None),
                _profile_dir=profile_dir,
            )
            self._sessions[account_id] = session
            self._prune_inactive()
            self._publish(session)

            runner_req = RunnerRequest(
                action="login_account",
                job_id=f"login_{account_id}_{session.session_id[-6:]}",
                account_id=account_id,
                platform=platform,
                profile_dir=str(profile_dir),
                chrome_executable=preferred.executable_path if preferred else None,
                proxy_url=proxy_url,
                login_mode=resolved_mode,
                timeout_seconds=timeout_seconds,
            )
            session._task = asyncio.create_task(self._run_session(session, runner_req))
            return session.to_dict()
        except Exception as exc:
            self._account_locks.release(lease)
            return self._record_failed_start(
                account,
                platform,
                timeout_seconds,
                f"启动登录会话失败：{exc}",
                "engine_bug",
            )

    async def run_sync_login(
        self,
        account_id: str,
        *,
        timeout_seconds: int = 180,
    ) -> dict[str, Any]:
        """Compatibility wrapper reusing the unified async login state machine and lock."""
        started = self.start(account_id, timeout_seconds=timeout_seconds)
        session = self._sessions.get(account_id)
        if session is not None and session._task is not None and not session._task.done():
            await asyncio.shield(session._task)
        final = self.get(account_id) if session is not None else started
        return {
            "account_id": account_id,
            "platform": final["platform"],
            "ok": final["status"] == "succeeded",
            "health_status": final["health_status"],
            "message": final["message"] or ("登录成功" if final["status"] == "succeeded" else "登录未完成"),
            "events": list(session._events) if session is not None else [],
        }

    def _record_failed_start(
        self,
        account: dict[str, Any],
        platform: str,
        timeout_seconds: int,
        message: str,
        error_code: str,
    ) -> dict[str, Any]:
        now_iso = _utc_now().isoformat()
        failed = LoginSession(
            session_id=f"ls_{uuid.uuid4().hex[:12]}",
            daemon_epoch=self._daemon_epoch,
            session_seq=self._next_seq(),
            account_id=str(account["id"]),
            platform=platform,
            display_name=str(account["display_name"]),
            status="failed",
            message=message,
            started_at=now_iso,
            updated_at=now_iso,
            expires_at=None,
            timeout_seconds=timeout_seconds,
            login_mode=_default_login_mode(platform),
            error_code=error_code,
            health_status=str(account["health_status"]),
            can_focus=False,
            can_complete=False,
        )
        self._sessions[failed.account_id] = failed
        self._publish(failed)
        return failed.to_dict()

    async def _run_clean_native_session(
        self,
        session: LoginSession,
        profile_dir: Path,
        chrome_executable: str,
        proxy_url: str | None,
    ) -> None:
        browser_profile = profile_dir / "browser_profile"
        ephemeral_cache_dir: Path | None = None
        proc: Any = None
        lock_ctx: Any = None
        events: list[dict[str, Any]] = []
        ok = False
        saw_error = False
        receipt_message = ""
        error_message = ""
        message = ""
        error_code: str | None = None
        exit_code: int | None = None
        stderr_tail = ""
        cancelled = False
        started_mono = time.monotonic()
        deadline = started_mono + float(session.timeout_seconds)

        try:
            browser_profile.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                try:
                    os.chmod(browser_profile, 0o700)
                except OSError:
                    pass
            exclude_from_macos_backup(browser_profile)
            start_url = CLEAN_LOGIN_START_URLS[session.platform]
            ephemeral_cache_dir = create_ephemeral_chrome_cache_dir()
            args = build_clean_native_chrome_args(
                chrome_executable,
                browser_profile,
                start_url,
                proxy_url=proxy_url,
            )
            if (
                ephemeral_cache_dir is not None
                and len(args) >= 2
                and not any(str(a).startswith("--disk-cache-dir=") for a in args)
            ):
                args = [*args[:-1], f"--disk-cache-dir={ephemeral_cache_dir}", args[-1]]

            try:
                lock_ctx = acquire_profile_lock(profile_dir)
                lock_ctx.__enter__()
            except ProfileLockError as exc:
                lock_ctx = None
                message = f"该账号浏览器目录正被占用，请稍后重试：{exc}"
                error_code = "platform_risk"
                return

            frozen_acc, paused_ids, freeze_ts = self._service.freeze_account_for_login(
                session.account_id,
                reason="正在进行纯净原生重新登录，待身份核验通过后恢复",
            )
            session._paused_job_ids = paused_ids
            session._freeze_ts = freeze_ts
            session.health_status = str(frozen_acc["health_status"])
            self._event_bus.publish("account_updated", frozen_acc)

            proc = self._launch_clean_chrome_process(args)
            session.status = "waiting_human"
            session.can_focus = sys.platform == "darwin"
            session.can_complete = os.name != "nt"
            if session.platform == "youtube":
                session.message = (
                    "已以纯净无 CDP 模式打开本机原生浏览器，请完成 Google 登录并进入具体 YouTube Studio 频道页面（studio.youtube.com/channel/...）；"
                    "完成后请手动关闭浏览器窗口，窗口关闭后将自动核验登录态"
                    if os.name == "nt"
                    else "已以纯净无 CDP 模式打开本机原生浏览器，请完成 Google 登录并进入具体 YouTube Studio 频道页面（studio.youtube.com/channel/...）；"
                    "完成后关闭浏览器窗口，或点击「我已完成登录，立即核验」"
                )
            else:
                session.message = (
                    "已以纯净无 CDP 模式打开本机原生浏览器，请完成账号登录；"
                    "完成后请手动关闭浏览器窗口，窗口关闭后将自动核验登录态"
                    if os.name == "nt"
                    else "已以纯净无 CDP 模式打开本机原生浏览器，请完成账号登录；"
                    "完成后关闭浏览器窗口，或点击「我已完成登录，立即核验」"
                )
            self._publish(session)

            proc_exited = False
            timed_out = False
            while time.monotonic() < deadline:
                if session._cancel_event.is_set():
                    cancelled = True
                    break
                if session._complete_event.is_set():
                    break
                if not proc_exited:
                    if proc.poll() is not None:
                        proc_exited = True
                        if os.name == "nt" or not is_chromium_profile_locked(browser_profile):
                            break
                else:
                    if os.name == "nt" or not is_chromium_profile_locked(browser_profile):
                        break
                await asyncio.sleep(0.4)
            else:
                timed_out = True

            if cancelled:
                released = await asyncio.to_thread(
                    _terminate_native_chrome,
                    proc,
                    browser_profile,
                    graceful_timeout=5.0,
                    allow_force_kill=True,
                )
                if not released:
                    cancelled = False
                    self._retain_failed_cleanup_lease(session, proc, browser_profile)
                    error_message = "已请求取消登录，但原生浏览器进程尚未完全退出，请手动关闭窗口后再操作"
                    message = error_message
                    error_code = "platform_risk"
                return

            if timed_out:
                released = await asyncio.to_thread(
                    _terminate_native_chrome,
                    proc,
                    browser_profile,
                    graceful_timeout=5.0,
                    allow_force_kill=True,
                )
                if not released:
                    self._retain_failed_cleanup_lease(session, proc, browser_profile)
                    error_message = "等待纯净原生浏览器登录超时，且浏览器进程尚未完全退出，请手动关闭后重试"
                    error_code = "platform_risk"
                else:
                    error_message = "等待纯净原生浏览器登录超时，请重试"
                    error_code = "auth_required"
                message = error_message
                return

            if session._complete_event.is_set():
                session.status = "closing"
                session.can_focus = False
                session.can_complete = False
                session.message = "正在等待原生浏览器安全退出并释放登录空间..."
                self._publish(session)
                rem_close = max(1.0, min(8.0, deadline - time.monotonic()))
                released = await asyncio.to_thread(
                    _terminate_native_chrome,
                    proc,
                    browser_profile,
                    graceful_timeout=rem_close,
                    allow_force_kill=(os.name != "nt"),
                    deadline=deadline,
                )
                if not released:
                    self._retain_failed_cleanup_lease(session, proc, browser_profile)
                    error_message = "原生浏览器窗口尚未完全退出，请手动关闭浏览器后重试核验"
                    message = error_message
                    error_code = "platform_risk"
                    return

            raw_pgid = getattr(proc, "pid", None)
            known_pgid = raw_pgid if isinstance(raw_pgid, int) and raw_pgid > 0 else None
            lock_wait = max(0.0, min(8.0, deadline - time.monotonic()))
            lock_deadline = time.monotonic() + lock_wait
            while os.name != "nt" and time.monotonic() < lock_deadline:
                if session._cancel_event.is_set():
                    cancelled = True
                    return
                if not is_chromium_profile_locked(browser_profile) and (
                    known_pgid is None or not _is_pgid_alive(known_pgid)
                ):
                    break
                await asyncio.sleep(0.2)
            if os.name != "nt" and (
                is_chromium_profile_locked(browser_profile)
                or (known_pgid is not None and _is_pgid_alive(known_pgid))
            ):
                self._retain_failed_cleanup_lease(session, proc, browser_profile)
                error_message = "原生浏览器进程组仍在后台占用登录空间，请手动完全退出浏览器后重试"
                message = error_message
                error_code = "platform_risk"
                return

            # Release OS flock before spawning verify_clean_login Runner; Daemon AccountLease stays held.
            if lock_ctx is not None:
                lock_ctx.__exit__(None, None, None)
                lock_ctx = None

            rem_verify = deadline - time.monotonic()
            if rem_verify < 5.0:
                message = "登录会话已接近总超时上限，未能完成核验，请重试"
                error_code = "network"
                return

            session.status = "verifying"
            session.can_focus = False
            session.can_complete = False
            session.message = f"正在核验 {session.platform} 纯净原生登录态并保存凭证..."
            self._publish(session)

            async def _collect_verify(evt: RunnerEvent) -> None:
                nonlocal ok, saw_error, receipt_message, error_message, message, error_code
                dumped = _sanitize_event_for_history(evt.model_dump(exclude_none=True))
                events.append(dumped)
                session._events.append(dumped)
                if evt.event == "receipt" and evt.status == "success":
                    if not saw_error:
                        ok = True
                        receipt_message = evt.message or "登录成功"
                elif evt.event == "error":
                    saw_error = True
                    ok = False
                    error_code = evt.code
                    error_message = evt.message or "核验登录态失败"

            verify_budget = max(5, min(120, int(rem_verify)))
            verify_req = RunnerRequest(
                action="verify_clean_login",
                job_id=f"verify_{session.account_id}_{session.session_id[-6:]}",
                account_id=session.account_id,
                platform=session.platform,
                profile_dir=str(profile_dir),
                chrome_executable=chrome_executable,
                headless_chrome_executable=resolve_headless_browser_executable(chrome_executable),
                proxy_url=proxy_url,
                timeout_seconds=verify_budget,
            )
            verify_task = asyncio.create_task(
                self._current_adapter().run(
                    verify_req,
                    _collect_verify,
                    cancel_event=session._cancel_event,
                )
            )
            result = await asyncio.wait_for(verify_task, timeout=max(5.0, min(135.0, rem_verify)))
            exit_code = getattr(result, "exit_code", None)
            stderr_tail = getattr(result, "stderr_tail", "") or ""
            cancelled = bool(getattr(result, "cancelled", False)) or session._cancel_event.is_set()
            if (
                cancelled
                or bool(getattr(result, "saw_error", False))
                or (exit_code is not None and exit_code != 0)
            ):
                ok = False
            message = receipt_message if ok else (error_message or (f"核验未通过（exit_code={exit_code}）" if exit_code not in (None, 0) else "核验未通过"))
        except asyncio.TimeoutError:
            session._cancel_event.set()
            ok = False
            message = "核验纯净原生登录态超时，请重试"
            error_code = "network"
        except asyncio.CancelledError:
            cancelled = True
            ok = False
            released = await asyncio.to_thread(
                _terminate_native_chrome,
                proc,
                browser_profile,
                graceful_timeout=4.0,
                allow_force_kill=True,
            )
            if not released:
                self._retain_failed_cleanup_lease(session, proc, browser_profile)
            raise
        except Exception as exc:
            ok = False
            released = await asyncio.to_thread(
                _terminate_native_chrome,
                proc,
                browser_profile,
                graceful_timeout=4.0,
                allow_force_kill=True,
            )
            if not released:
                self._retain_failed_cleanup_lease(session, proc, browser_profile)
            message = f"纯净原生登录异常：{exc}"
            error_code = "engine_bug"
        finally:
            if not session._keep_lease_on_exit:
                if ephemeral_cache_dir is not None:
                    try:
                        cleanup_ephemeral_chrome_cache_dir(ephemeral_cache_dir)
                    except Exception:
                        pass
                try:
                    prune_browser_profile_caches(browser_profile)
                except Exception:
                    pass
            if lock_ctx is not None:
                try:
                    lock_ctx.__exit__(None, None, None)
                except Exception:
                    pass
            self._finalize_session(
                session,
                cancelled=cancelled,
                ok=ok,
                message=message,
                error_code=error_code,
                events=events,
                exit_code=exit_code,
                stderr_tail=stderr_tail,
            )

    async def _run_session(self, session: LoginSession, runner_req: RunnerRequest) -> None:
        events: list[dict[str, Any]] = []
        ok = False
        saw_error = False
        receipt_message = ""
        error_message = ""
        message = ""
        error_code: str | None = None
        exit_code: int | None = None
        stderr_tail = ""
        cancelled = False
        timed_out = False

        async def _collect(evt: RunnerEvent) -> None:
            nonlocal ok, saw_error, receipt_message, error_message, message, error_code
            dumped = _sanitize_event_for_history(evt.model_dump(exclude_none=True))
            events.append(dumped)
            session._events.append(dumped)
            if session._cancel_event.is_set():
                return
            if evt.event == "waiting_human":
                session.status = "waiting_human"
                session.message = evt.message or "请在弹出的登录窗口中完成扫码确认"
                if evt.qr_data_url == "":
                    session.qr_data_url = None
                    session.qr_updated_at = _utc_now().isoformat()
                elif evt.qr_data_url:
                    session.qr_data_url = evt.qr_data_url
                    session.qr_updated_at = _utc_now().isoformat()
                self._publish(session)
            elif evt.event == "receipt" and evt.status == "success":
                if not saw_error:
                    ok = True
                    receipt_message = evt.message or "登录成功"
                    session.status = "verifying"
                    session.qr_data_url = None
                    session.message = "已检测到登录成功，正在保存并核验账号身份..."
                    self._publish(session)
            elif evt.event == "error":
                saw_error = True
                ok = False
                error_code = evt.code
                error_message = evt.message or "登录失败"

        async def _watchdog() -> None:
            nonlocal timed_out
            await asyncio.sleep(max(1.0, float(session.timeout_seconds)))
            if session.is_active and not session._cancel_event.is_set():
                timed_out = True
                session._cancel_event.set()

        watchdog_task = asyncio.create_task(_watchdog())
        try:
            frozen_acc, paused_ids, freeze_ts = self._service.freeze_account_for_login(
                session.account_id,
                reason="正在重新登录，待身份核验通过后恢复",
            )
            session._paused_job_ids = paused_ids
            session._freeze_ts = freeze_ts
            session.health_status = str(frozen_acc["health_status"])
            self._event_bus.publish("account_updated", frozen_acc)

            result = await self._current_adapter().run(
                runner_req,
                _collect,
                cancel_event=session._cancel_event,
            )
            exit_code = getattr(result, "exit_code", None)
            stderr_tail = getattr(result, "stderr_tail", "") or ""
            if timed_out:
                ok = False
                error_message = f"等待登录超时（>{session.timeout_seconds}s），已自动结束"
                error_code = "network"
            else:
                cancelled = bool(getattr(result, "cancelled", False)) or session._cancel_event.is_set()
                if (
                    cancelled
                    or bool(getattr(result, "saw_error", False))
                    or (exit_code is not None and exit_code != 0)
                ):
                    ok = False
                    if not cancelled and not error_message:
                        error_message = f"登录进程异常退出（exit_code={exit_code}），请重试"
            message = receipt_message if ok else error_message
        except asyncio.CancelledError:
            cancelled = True
            ok = False
            raise
        except Exception as exc:
            ok = False
            tb = traceback.format_exc()
            error_message = f"账号登录执行异常：{exc}"
            message = error_message
            error_code = "engine_bug"
            self._safe_log(
                level="error",
                category="account_login",
                action="login_account",
                platform=session.platform,
                account_id=session.account_id,
                error_code=error_code,
                message=message,
                detail=tb,
            )
        finally:
            watchdog_task.cancel()
            try:
                await watchdog_task
            except asyncio.CancelledError:
                pass
            self._finalize_session(
                session,
                cancelled=cancelled,
                ok=ok and not timed_out,
                message=message,
                error_code=error_code,
                events=events,
                exit_code=exit_code,
                stderr_tail=stderr_tail,
            )

    def _finalize_session(
        self,
        session: LoginSession,
        *,
        cancelled: bool,
        ok: bool,
        message: str,
        error_code: str | None,
        events: list[dict[str, Any]],
        exit_code: int | None,
        stderr_tail: str,
    ) -> None:
        session.qr_data_url = None
        session.can_focus = False
        session.can_complete = False
        try:
            if cancelled:
                if session._profile_dir is not None:
                    snap_file = session._profile_dir / ".sau_verified_identity.json"
                    if snap_file.is_file() or snap_file.is_symlink():
                        try:
                            snap_file.unlink()
                        except OSError:
                            pass
                try:
                    fresh_acc = self._service.get_account(session.account_id)
                    session.health_status = str(fresh_acc["health_status"])
                    self._event_bus.publish("account_updated", fresh_acc)
                except Exception:
                    pass
                session.status = "cancelled"
                session.error_code = None
                session.message = "已取消登录"
                self._safe_log(
                    level="info",
                    category="account_login",
                    action="login_account",
                    platform=session.platform,
                    account_id=session.account_id,
                    message="用户已取消登录",
                    detail=_format_transcript(events, exit_code=exit_code, stderr_tail=stderr_tail),
                )
                self._publish(session)
            elif ok:
                identity_res = self._service.check_identity_change_and_apply(
                    session.account_id,
                    expected_previous_uid=session._initial_platform_uid,
                )
                updated = identity_res["account"]
                self._event_bus.publish("account_updated", updated)
                if identity_res.get("identity_changed") or identity_res.get("identity_unverified"):
                    if session._profile_dir is not None:
                        snap_file = session._profile_dir / ".sau_verified_identity.json"
                        if snap_file.is_file() or snap_file.is_symlink():
                            try:
                                snap_file.unlink()
                            except OSError:
                                pass
                    session.status = "failed"
                    session.health_status = "auth_required"
                    session.error_code = "platform_risk"
                    session.message = str(identity_res.get("message") or "检测到账号身份异常，已暂停任务")
                    self._safe_log(
                        level="error",
                        category="account_login",
                        action="login_account",
                        platform=session.platform,
                        account_id=session.account_id,
                        error_code=session.error_code,
                        message=session.message,
                        detail=_format_transcript(events, exit_code=exit_code, stderr_tail=stderr_tail),
                    )
                    self._publish(session)
                else:
                    # Only auto-resume pre-existing queued jobs when a real platform UID was verified.
                    if str(updated.get("platform_uid") or "").strip():
                        resumed_jobs = self._service.unpause_jobs_after_login_verified(
                            session.account_id,
                            session._paused_job_ids,
                            expected_updated_at=session._freeze_ts,
                        )
                        for rjob in resumed_jobs:
                            self._event_bus.publish("job_updated", rjob)
                    elapsed_s: float | None = None
                    try:
                        started_dt = datetime.fromisoformat(session.started_at)
                        elapsed_s = max(0.0, (_utc_now() - started_dt).total_seconds())
                    except Exception:
                        elapsed_s = None
                    has_uid = bool(str(updated.get("platform_uid") or "").strip())
                    has_nick = bool(str(updated.get("platform_nickname") or "").strip())
                    has_avatar = bool(str(updated.get("platform_avatar_url") or "").strip())
                    dur_txt = f"{elapsed_s:.1f}s" if elapsed_s is not None else "unknown"
                    summary_line = (
                        f"[IDENTITY] uid={'yes' if has_uid else 'no'} "
                        f"nickname={'yes' if has_nick else 'no'} "
                        f"avatar={'yes' if has_avatar else 'no'} "
                        f"duration={dur_txt}"
                    )
                    transcript = _format_transcript(events, exit_code=exit_code, stderr_tail=stderr_tail)
                    transcript = f"{transcript}\n{summary_line}" if transcript else summary_line
                    session.status = "succeeded"
                    session.health_status = "ok"
                    session.error_code = None
                    session.message = message or "登录成功"
                    self._safe_log(
                        level="info",
                        category="account_login",
                        action="login_account",
                        platform=session.platform,
                        account_id=session.account_id,
                        message=session.message,
                        detail=transcript,
                    )
                    if not has_nick or not has_avatar:
                        missing = [
                            label
                            for flag, label in ((has_nick, "昵称"), (has_avatar, "头像"))
                            if not flag
                        ]
                        self._safe_log(
                            level="warning",
                            category="account_login",
                            action="login_account",
                            platform=session.platform,
                            account_id=session.account_id,
                            message=f"登录成功，但暂未解析出账号{'与'.join(missing)}（可稍后点击「在线检测登录态」重试）",
                            detail=summary_line,
                        )
                    self._publish(session)
            else:
                if session._profile_dir is not None:
                    snap_file = session._profile_dir / ".sau_verified_identity.json"
                    if snap_file.is_file() or snap_file.is_symlink():
                        try:
                            snap_file.unlink()
                        except OSError:
                            pass
                try:
                    fresh_acc = self._service.get_account(session.account_id)
                    session.health_status = str(fresh_acc["health_status"])
                    self._event_bus.publish("account_updated", fresh_acc)
                except Exception:
                    pass
                final_msg = message or (
                    stderr_tail[:300]
                    if stderr_tail
                    else (f"登录未完成（exit_code={exit_code}）" if exit_code not in (None, 0) else "登录未完成")
                )
                session.status = "failed"
                session.error_code = error_code or "auth_required"
                session.message = final_msg
                self._safe_log(
                    level="error",
                    category="account_login",
                    action="login_account",
                    platform=session.platform,
                    account_id=session.account_id,
                    error_code=session.error_code,
                    message=final_msg,
                    detail=_format_transcript(events, exit_code=exit_code, stderr_tail=stderr_tail),
                )
                self._publish(session)
        finally:
            if session._lease is not None and not session._keep_lease_on_exit:
                self._account_locks.release(session._lease)
                session._lease = None

    def complete(self, account_id: str, *, session_id: str | None = None) -> dict[str, Any]:
        session = self._sessions.get(account_id)
        if session is None:
            return self._idle_snapshot(account_id)
        if session.is_active and not session_id:
            raise ValueError("缺少 session_id，无法确认要核验的登录会话")
        if session_id and session.session_id != session_id:
            return session.to_dict()
        if session.status != "waiting_human" or session.login_mode != "clean_native":
            return session.to_dict()
        if os.name == "nt":
            session.message = "Windows 下请完成登录后手动关闭原生浏览器窗口，窗口关闭后将自动核验登录态"
            self._publish(session)
            return session.to_dict()
        session.status = "closing"
        session.can_complete = False
        session.can_focus = False
        session.message = "正在关闭原生登录窗口并核验登录态..."
        session._complete_event.set()
        self._publish(session)
        return session.to_dict()

    async def cancel(self, account_id: str, *, session_id: str | None = None) -> dict[str, Any]:
        session = self._sessions.get(account_id)
        if session is None:
            return self._idle_snapshot(account_id)
        if session.is_active and not session_id:
            raise ValueError("缺少 session_id，无法取消当前登录会话")
        if session_id and session.session_id != session_id:
            return session.to_dict()
        if not session.is_active:
            return session.to_dict()
        session.status = "cancelling"
        session.qr_data_url = None
        session.error_code = None
        session.message = (
            "正在取消 B 站扫码登录..."
            if session.login_mode == "in_app_qr"
            else "正在取消登录并关闭浏览器窗口..."
        )
        session.can_focus = False
        session.can_complete = False
        session._cancel_event.set()
        self._publish(session)
        task = session._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        return session.to_dict()

    async def stop_all(self) -> None:
        active = [s for s in self._sessions.values() if s.is_active]
        for session in active:
            session._cancel_event.set()
        tasks = [s._task for s in active if s._task is not None and not s._task.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
