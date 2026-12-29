"""Transparent opt-in telemetry and CodexBar-style 21-platform live status manager.

Design principles (inspired by Go Telemetry, Syncthing, Home Assistant, and CodexBar):
1. Decoupled dual switches:
   - ``check_platform_status``: ON by default (read-only fetch of public aggregated JSON; zero uploads).
   - ``share_anonymous_telemetry``: OFF by default (strict opt-in; nothing leaves the machine unless enabled).
2. Strict field whitelist & client + server double redaction:
   - Never collects cookies, tokens, account names/UIDs, post titles/bodies, media filenames, IPs, or device IDs.
3. Zero impact on publishing:
   - Background short-timeout calls fail silently and never block scheduling or job execution.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import platform as py_platform
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sadou import __version__
from sadou.logging_store import redact_text
from sadou.risk_signals import clean_risk_signal

if TYPE_CHECKING:
    from sadou.events import EventBus
    from sadou.service import ControlPlaneService

logger = logging.getLogger("sadou.telemetry")

DEFAULT_TELEMETRY_ENDPOINT = "https://sadou-status.makergain.com"
GITHUB_REPO = "makergain-labs/social-auto-upload-desktop"
WORKER_SOURCE_URL = f"https://github.com/{GITHUB_REPO}/tree/main/telemetry-worker"

INITIAL_POLL_DELAY_SECONDS = 10.0
STATUS_CACHE_TTL_SECONDS = 300.0
STATUS_POLL_INTERVAL_SECONDS = 900.0
CRASH_DEDUP_WINDOW_SECONDS = 600.0
RATE_WINDOW_SECONDS = 3600.0
MAX_PUBLISH_REPORTS_PER_HOUR = 60
MAX_CRASH_REPORTS_PER_HOUR = 15
HTTP_GET_TIMEOUT_SECONDS = 5.0
HTTP_POST_TIMEOUT_SECONDS = 3.0

_VALID_WINDOWS = ("24h", "7d", "30d")
_VALID_CONTENT_TYPES = {"video", "image_note", "article", "audio"}
_VALID_OUTCOMES = {"success", "failed", "unknown"}
_VALID_ERROR_CODES = {"user_input", "auth_required", "platform_risk", "engine_bug", "network"}
_VALID_CRASH_SOURCES = {"daemon", "runner", "frontend", "scheduler"}

_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\\s'\"]+\\)*[^\\\s'\"]+")
_UNIX_ANY_PATH_RE = re.compile(r"(?:<USER_HOME>|/(?:Users|home|private|var|tmp|opt|Volumes|Library|Applications|mnt|media|root))(?:/[^\s'\",;:)]*)+")
_MEDIA_FILENAME_RE = re.compile(
    r"[^\s/\\'\",;:()]+\.(?:mp4|mov|mkv|avi|webm|flv|m4v|jpg|jpeg|png|webp|gif|md|html|htm|txt|pdf|json|sqlite|db)\b",
    flags=re.IGNORECASE,
)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#]+)\?[^\s#]*")
_ACCOUNT_ID_RE = re.compile(
    r"\b(?:yt_channel|fbpage|fb_uid|x_uid|ig_uid|tt_uid|acc|uid|user_id|owner_id|account_id|page_id)[:=\s#_-]+[A-Za-z0-9_-]{3,}",
    flags=re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"(?<![\w.])@[A-Za-z0-9_.-]{2,}")
_LONG_NUMERIC_ID_RE = re.compile(r"\b\d{6,}\b")


def _effective_app_version() -> str:
    try:
        from sadou.updater import load_build_info

        ver = (load_build_info().version or "").strip()
        if ver:
            return ver
    except Exception:
        pass
    return __version__


def detect_os_arch() -> str:
    machine = (py_platform.machine() or "").lower()
    if sys.platform == "darwin":
        if machine in ("arm64", "aarch64"):
            return "macos-arm64"
        if machine in ("x86_64", "amd64", "i386"):
            return "macos-x86_64"
        return "unknown"
    if sys.platform.startswith("win"):
        if machine in ("amd64", "x86_64", "x64"):
            return "windows-x64"
        return "unknown"
    if sys.platform.startswith("linux"):
        if machine in ("x86_64", "amd64"):
            return "linux-x64"
        return "unknown"
    return "unknown"


def sanitize_crash_summary(text: str | None, max_len: int = 240) -> str:
    """Strip secrets, URL query strings, full filesystem paths, and media filenames before upload."""
    if not text:
        return ""
    out = redact_text(str(text))
    out = _URL_QUERY_RE.sub(r"\1?<REDACTED>", out)
    out = _WIN_USER_PATH_RE.sub("<USER_HOME>", out)
    out = _UNIX_ANY_PATH_RE.sub("<USER_HOME>", out)
    out = _MEDIA_FILENAME_RE.sub("<FILE>", out)
    out = _ACCOUNT_ID_RE.sub("<ACCOUNT_ID>", out)
    out = _HANDLE_RE.sub("<HANDLE>", out)
    out = _LONG_NUMERIC_ID_RE.sub("<ID>", out)
    out = re.sub(r"\s+", " ", out).strip()
    if len(out) > max_len:
        out = out[:max_len]
    return out


def compute_crash_fingerprint(source: str, platform: str, error_code: str, summary: str) -> str:
    raw = f"{source}|{platform}|{error_code}|{summary}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def build_publish_telemetry_payload(
    *,
    platform: str,
    content_type: str,
    outcome: str,
    error_code: str | None = None,
    stage: str = "receipt",
    duration_ms: int = 0,
    app_version: str = __version__,
    os_arch: str | None = None,
    publish_mode: str | None = None,
    risk_signal: str | None = None,
) -> dict[str, Any]:
    """Build a strict-whitelist anonymous publish outcome payload."""
    clean_ct = content_type if content_type in _VALID_CONTENT_TYPES else "video"
    clean_outcome = outcome if outcome in _VALID_OUTCOMES else "unknown"
    clean_err = error_code if error_code in _VALID_ERROR_CODES else None
    clean_dur = max(0, min(3_600_000, int(duration_ms or 0)))
    return {
        "schema_version": 1,
        "app_version": str(app_version).lstrip("vV")[:32] or "unknown",
        "os_arch": os_arch or detect_os_arch(),
        "platform": str(platform).strip().lower(),
        "content_type": clean_ct,
        "outcome": clean_outcome,
        "error_code": clean_err,
        "stage": str(stage or "receipt").strip()[:32],
        "duration_ms": clean_dur,
        "publish_mode": publish_mode if publish_mode in ("manual", "auto") else None,
        "risk_signal": clean_risk_signal(risk_signal),
    }


def build_risk_telemetry_payload(
    *,
    platform: str,
    content_type: str,
    publish_mode: str,
    risk_signal: str,
    app_version: str = __version__,
    os_arch: str | None = None,
) -> dict[str, Any] | None:
    """只含平台、内容类型、发布方式和固定名单里的信号；信号不在名单里就不生成。"""
    signal = clean_risk_signal(risk_signal)
    if signal is None:
        return None
    return {
        "schema_version": 1,
        "app_version": str(app_version).lstrip("vV")[:32] or "unknown",
        "os_arch": os_arch or detect_os_arch(),
        "platform": str(platform).strip().lower(),
        "content_type": content_type if content_type in _VALID_CONTENT_TYPES else "video",
        "publish_mode": publish_mode if publish_mode in ("manual", "auto") else "manual",
        "risk_signal": signal,
    }


def build_crash_telemetry_payload(
    *,
    source: str,
    summary: str,
    platform: str | None = None,
    error_code: str | None = None,
    app_version: str = __version__,
    os_arch: str | None = None,
) -> dict[str, Any]:
    """Build a strict-whitelist, client-redacted anonymous crash summary payload."""
    clean_source = source.strip().lower() if source and source.strip().lower() in _VALID_CRASH_SOURCES else "daemon"
    clean_platform = (platform or "").strip().lower()
    clean_err = error_code.strip().lower() if error_code and error_code.strip().lower() in _VALID_ERROR_CODES else ""
    clean_summary = sanitize_crash_summary(summary, max_len=240)
    fingerprint = compute_crash_fingerprint(clean_source, clean_platform, clean_err, clean_summary)
    return {
        "schema_version": 1,
        "app_version": str(app_version).lstrip("vV")[:32] or "unknown",
        "os_arch": os_arch or detect_os_arch(),
        "source": clean_source,
        "platform": clean_platform,
        "error_code": clean_err,
        "summary": clean_summary,
        "fingerprint": fingerprint,
    }


def build_github_issue_url(
    *,
    platform: str | None = None,
    error_code: str | None = None,
    title: str | None = None,
    app_version: str = __version__,
    repo: str = GITHUB_REPO,
) -> str:
    """Build a pre-filled GitHub Issue URL (zero tokens required)."""
    plat = (platform or "unknown").strip()
    err = (error_code or "unknown").strip()
    issue_title = title or f"[反馈] {plat} 投稿异常 ({err}) · v{app_version}"
    body = (
        f"## 环境信息\n"
        f"- 应用版本：v{app_version}\n"
        f"- 系统架构：{detect_os_arch()}\n"
        f"- 平台：{plat}\n"
        f"- 错误分类：{err}\n\n"
        f"## 复现步骤\n1. \n\n"
        f"## 脱敏诊断包\n请将「设置 → 运行日志 → 导出脱敏日志包」或任务「脱敏诊断包」拖拽至此处。\n"
    )
    query = urllib.parse.urlencode({"title": issue_title, "body": body})
    return f"https://github.com/{repo}/issues/new?{query}"


def _default_http_get(url: str, timeout: float = HTTP_GET_TIMEOUT_SECONDS) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"SadouDesktop/{__version__}",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def _default_http_post(
    url: str, payload: dict[str, Any], timeout: float = HTTP_POST_TIMEOUT_SECONDS
) -> bool:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": f"SadouDesktop/{__version__}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return 200 <= resp.status < 300


class TelemetryManager:
    """Manages opt-in anonymous reporting and read-only 21-platform live status polling."""

    def __init__(
        self,
        *,
        service: ControlPlaneService,
        event_bus: EventBus,
        http_get: Callable[[str, float], dict[str, Any]] | None = None,
        http_post: Callable[[str, dict[str, Any], float], bool] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.service = service
        self.event_bus = event_bus
        self._http_get = http_get or _default_http_get
        self._http_post = http_post or _default_http_post
        self._clock = clock or time.monotonic

        self._status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._crash_dedup: dict[tuple[str, str], float] = {}
        self._publish_timestamps: deque[float] = deque()
        self._crash_timestamps: deque[float] = deque()
        self._last_error: str | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._pending_tasks: set[asyncio.Task[Any]] = set()
        self._stop = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    def effective_endpoint(self) -> str:
        env_ep = os.environ.get("SAU_TELEMETRY_ENDPOINT", "").strip().rstrip("/")
        if env_ep:
            return env_ep
        settings = self.service.get_telemetry_settings()
        custom = str(settings.get("endpoint_url") or "").strip().rstrip("/")
        return custom or DEFAULT_TELEMETRY_ENDPOINT

    def start(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._stop.clear()
        self._poll_task = asyncio.create_task(self._poll_loop(), name="sau-telemetry-status-poll")

    async def stop(self) -> None:
        self._stop.set()
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        if self._pending_tasks:
            await asyncio.gather(*list(self._pending_tasks), return_exceptions=True)

    def _schedule_coro_on_loop(self, loop: asyncio.AbstractEventLoop, coro: Any) -> None:
        task = loop.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    def _track_task(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
            self._loop = loop
            self._schedule_coro_on_loop(loop, coro)
            return
        except RuntimeError:
            pass
        loop = self._loop
        if loop is not None and not loop.is_closed() and loop.is_running():
            loop.call_soon_threadsafe(self._schedule_coro_on_loop, loop, coro)
            return
        try:
            coro.close()
        except Exception:
            pass

    async def _poll_loop(self) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=INITIAL_POLL_DELAY_SECONDS)
            return
        except asyncio.TimeoutError:
            pass
        while not self._stop.is_set():
            try:
                settings = self.service.get_telemetry_settings()
                if settings.get("check_platform_status"):
                    await self.get_platform_status(window="24h", force_refresh=True)
            except Exception:
                logger.debug("Background platform status poll failed", exc_info=True)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=STATUS_POLL_INTERVAL_SECONDS)
                return
            except asyncio.TimeoutError:
                pass

    def get_state(self) -> dict[str, Any]:
        settings = self.service.get_telemetry_settings()
        endpoint = self.effective_endpoint()
        eff_ver = _effective_app_version()
        return {
            "app_version": eff_ver,
            "settings": settings,
            "effective_endpoint": endpoint,
            "status_page_url": endpoint,
            "github_worker_source_url": WORKER_SOURCE_URL,
            "github_repo": GITHUB_REPO,
            "rate_limits": {
                "publish_per_hour": MAX_PUBLISH_REPORTS_PER_HOUR,
                "crash_per_hour": MAX_CRASH_REPORTS_PER_HOUR,
            },
            "preview": {
                "publish_event": build_publish_telemetry_payload(
                    platform="douyin",
                    content_type="video",
                    outcome="success",
                    error_code=None,
                    stage="receipt",
                    duration_ms=18400,
                    app_version=eff_ver,
                ),
                "crash_event": build_crash_telemetry_payload(
                    source="runner",
                    platform="bilibili",
                    error_code="engine_bug",
                    summary="Selector timeout waiting for publish button at <PATH>",
                    app_version=eff_ver,
                ),
            },
            "last_error": self._last_error,
        }

    async def get_platform_status(
        self, *, window: str = "24h", force_refresh: bool = False
    ) -> dict[str, Any]:
        clean_window = window if window in _VALID_WINDOWS else "24h"
        settings = self.service.get_telemetry_settings()
        endpoint = self.effective_endpoint()

        if not settings.get("check_platform_status") and not force_refresh:
            return {
                "enabled": False,
                "offline": False,
                "cached": False,
                "window": clean_window,
                "selected_version": "all",
                "available_versions": [],
                "latest_release": None,
                "client_version": __version__,
                "fetched_at": None,
                "status_page_url": endpoint,
                "summary": {
                    "operational": 0,
                    "degraded": 0,
                    "outage": 0,
                    "no_data": 0,
                    "high_risk": 0,
                    "total_samples": 0,
                    "effective_samples": 0,
                    "total_success": 0,
                    "total_crashes_7d": 0,
                },
                "platforms": {},
                "versions": [],
                "recent_crashes": [],
                "error": None,
            }

        now_mono = self._clock()
        cached = self._status_cache.get(clean_window)
        if not force_refresh and cached is not None:
            cached_at, cached_payload = cached
            if (now_mono - cached_at) < STATUS_CACHE_TTL_SECONDS:
                return {**cached_payload, "cached": True}

        url = f"{endpoint}/api/v1/status?window={urllib.parse.quote(clean_window)}"
        try:
            data = await asyncio.to_thread(self._http_get, url, HTTP_GET_TIMEOUT_SECONDS)
            if not isinstance(data, dict) or "platforms" not in data:
                raise ValueError("Invalid platform status response")
            fetched_at = datetime.now(timezone.utc).isoformat()
            payload = {
                "enabled": bool(settings.get("check_platform_status")),
                "offline": False,
                "cached": False,
                "window": clean_window,
                "selected_version": str(data.get("selected_version") or "all"),
                "available_versions": list(data.get("available_versions") or []),
                "latest_release": data.get("latest_release"),
                "client_version": _effective_app_version(),
                "fetched_at": fetched_at,
                "status_page_url": endpoint,
                "summary": data.get("summary") or {},
                "platforms": data.get("platforms") or {},
                "versions": data.get("versions") or [],
                "recent_crashes": data.get("recent_crashes") or [],
                "privacy": data.get("privacy") or {},
                "error": None,
            }
            self._status_cache[clean_window] = (now_mono, payload)
            self._last_error = None
            self.service.update_telemetry_settings(last_status_fetched_at=fetched_at)
            self.event_bus.publish("platform_status_updated", payload)
            return payload
        except Exception as exc:
            err_msg = str(exc)[:200]
            self._last_error = err_msg
            if cached is not None:
                return {**cached[1], "cached": True, "offline": True, "error": err_msg}
            return {
                "enabled": bool(settings.get("check_platform_status")),
                "offline": True,
                "cached": False,
                "window": clean_window,
                "selected_version": "all",
                "available_versions": [],
                "latest_release": None,
                "client_version": __version__,
                "fetched_at": None,
                "status_page_url": endpoint,
                "summary": {
                    "operational": 0,
                    "degraded": 0,
                    "outage": 0,
                    "no_data": 0,
                    "high_risk": 0,
                    "total_samples": 0,
                    "effective_samples": 0,
                    "total_success": 0,
                    "total_crashes_7d": 0,
                },
                "platforms": {},
                "versions": [],
                "recent_crashes": [],
                "error": err_msg,
            }

    def trigger_background_refresh(self, window: str = "24h") -> None:
        self._track_task(self.get_platform_status(window=window, force_refresh=True))

    async def _send_publish_event(self, payload: dict[str, Any]) -> bool:
        url = f"{self.effective_endpoint()}/api/v1/events/publish"
        try:
            ok = await asyncio.to_thread(self._http_post, url, payload, HTTP_POST_TIMEOUT_SECONDS)
            if ok:
                self.service.record_telemetry_event_sent("publish")
            return bool(ok)
        except Exception:
            logger.debug("Optional anonymous publish telemetry failed silently", exc_info=True)
            return False

    async def _send_risk_event(self, payload: dict[str, Any]) -> bool:
        # 状态服务还没更新到支持这个地址时会返回 404，这里安静地放弃
        url = f"{self.effective_endpoint()}/api/v1/events/risk"
        try:
            return bool(await asyncio.to_thread(self._http_post, url, payload, HTTP_POST_TIMEOUT_SECONDS))
        except Exception as exc:
            self._last_error = str(exc)[:200]
            return False

    async def _send_crash_event(self, payload: dict[str, Any]) -> bool:
        url = f"{self.effective_endpoint()}/api/v1/events/crash"
        try:
            ok = await asyncio.to_thread(self._http_post, url, payload, HTTP_POST_TIMEOUT_SECONDS)
            if ok:
                self.service.record_telemetry_event_sent("crash")
            return bool(ok)
        except Exception:
            logger.debug("Optional anonymous crash telemetry failed silently", exc_info=True)
            return False

    def _consume_budget(self, bucket: deque[float], limit: int) -> bool:
        now_mono = self._clock()
        cutoff = now_mono - RATE_WINDOW_SECONDS
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now_mono)
        return True

    def report_publish_outcome(
        self,
        *,
        platform: str,
        content_type: str,
        outcome: str,
        error_code: str | None = None,
        stage: str = "receipt",
        duration_ms: int = 0,
        dry_run: bool = False,
        publish_mode: str | None = None,
        risk_signal: str | None = None,
        once: bool = False,
    ) -> dict[str, Any] | None:
        """Schedule an anonymous publish outcome upload ONLY when user explicitly opted in.

        ``once`` 表示用户刚刚亲手选了“只报这一次”，不改变设置里的开关。
        """
        if dry_run or outcome not in _VALID_OUTCOMES:
            return None
        settings = self.service.get_telemetry_settings()
        if not once and not settings.get("share_anonymous_telemetry"):
            return None
        if not self._consume_budget(self._publish_timestamps, MAX_PUBLISH_REPORTS_PER_HOUR):
            logger.debug("Client hourly publish telemetry budget exhausted; skipping upload")
            return None
        payload = build_publish_telemetry_payload(
            platform=platform,
            content_type=content_type,
            outcome=outcome,
            error_code=error_code,
            stage=stage,
            duration_ms=duration_ms,
            app_version=_effective_app_version(),
            publish_mode=publish_mode,
            risk_signal=risk_signal,
        )
        self._track_task(self._send_publish_event(payload))
        return payload

    def report_risk_signal(
        self,
        *,
        platform: str,
        content_type: str,
        publish_mode: str,
        risk_signal: str,
        once: bool = False,
    ) -> dict[str, Any] | None:
        """上报用户在发布之后发现的情况（没有播放量、被删除等）。只发固定名单里的选项。"""
        settings = self.service.get_telemetry_settings()
        if not once and not settings.get("share_anonymous_telemetry"):
            return None
        payload = build_risk_telemetry_payload(
            platform=platform,
            content_type=content_type,
            publish_mode=publish_mode,
            risk_signal=risk_signal,
            app_version=_effective_app_version(),
        )
        if payload is None:
            return None
        if not self._consume_budget(self._publish_timestamps, MAX_PUBLISH_REPORTS_PER_HOUR):
            return None
        self._track_task(self._send_risk_event(payload))
        return payload

    def report_crash(
        self,
        *,
        source: str,
        summary: str,
        platform: str | None = None,
        error_code: str | None = None,
        once: bool = False,
    ) -> dict[str, Any] | None:
        """Schedule a redacted, deduplicated crash upload ONLY when user explicitly opted in."""
        settings = self.service.get_telemetry_settings()
        if not once and not settings.get("share_anonymous_telemetry"):
            return None
        payload = build_crash_telemetry_payload(
            source=source,
            summary=summary,
            platform=platform,
            error_code=error_code,
            app_version=_effective_app_version(),
        )
        if not payload["summary"]:
            return None
        now_mono = self._clock()
        dedup_key = (payload["source"], payload["fingerprint"])
        last_sent = self._crash_dedup.get(dedup_key)
        if last_sent is not None and (now_mono - last_sent) < CRASH_DEDUP_WINDOW_SECONDS:
            return None
        if not self._consume_budget(self._crash_timestamps, MAX_CRASH_REPORTS_PER_HOUR):
            logger.debug("Client hourly crash telemetry budget exhausted; skipping upload")
            return None
        self._crash_dedup[dedup_key] = now_mono
        self._track_task(self._send_crash_event(payload))
        return payload
