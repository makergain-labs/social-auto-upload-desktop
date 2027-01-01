from __future__ import annotations

import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from conf import LOCAL_CHROME_HEADLESS, LOCAL_CHROME_PATH
from utils import check_watch, quiet_window

_OVERRIDE_INSTALLED = False
AUTHENTICATED_STABLE_CHECKS = 3
_ACTIVE_PERSISTENT_LOCK = threading.Lock()
_ACTIVE_PERSISTENT_DIRS: set[str] = set()
_CHROME_MAJOR_CACHE: dict[str, str] = {}
_CHROME_MAJOR_RE = re.compile(r"(\d+)\.\d+\.\d+")


def _build_desktop_chrome_user_agent(executable_path: str | None = None) -> str:
    """Return a clean desktop Chrome User-Agent without the HeadlessChrome token."""
    major = "136"
    if executable_path:
        exe = Path(executable_path)
        cache_key = str(exe.resolve()) if exe.exists() else str(exe)
        cached = _CHROME_MAJOR_CACHE.get(cache_key)
        if cached:
            major = cached
        elif exe.is_file():
            run_kwargs: dict[str, Any] = {
                "check": False,
                "capture_output": True,
                "text": True,
                "timeout": 3,
            }
            if os.name == "nt":
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                completed = subprocess.run([str(exe), "--version"], **run_kwargs)
                if completed.returncode == 0:
                    match = _CHROME_MAJOR_RE.search(completed.stdout or completed.stderr or "")
                    if match:
                        major = match.group(1)
                        _CHROME_MAJOR_CACHE[cache_key] = major
            except (OSError, subprocess.TimeoutExpired):
                pass
    norm_plat = platform.system().lower()
    if norm_plat == "darwin":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif norm_plat == "windows":
        os_token = "Windows NT 10.0; Win64; x64"
    else:
        os_token = "X11; Linux x86_64"
    return (
        f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


def resolve_local_chrome_executable() -> str:
    """Return configured local Chrome/Edge/Brave executable path if it exists."""
    exe = os.environ.get("SAU_CHROME_EXECUTABLE", "").strip() or (LOCAL_CHROME_PATH or "").strip()
    if exe and Path(exe).is_file():
        return exe
    return ""


def resolve_local_headless_chrome_executable() -> str:
    """Return optional headless-only executable override (e.g. chrome-headless-shell)."""
    exe = (
        os.environ.get("SAU_HEADLESS_CHROME_EXECUTABLE", "").strip()
        or os.environ.get("SAU_HEADLESS_CHROME_PATH", "").strip()
    )
    if exe and Path(exe).is_file():
        return exe
    return ""


def resolve_browser_user_data_dir() -> str:
    """Return configured per-account persistent Chrome user_data_dir if enabled."""
    disabled = os.environ.get("SAU_DISABLE_PERSISTENT_PROFILE", "").strip().lower()
    if disabled in {"1", "true", "yes"}:
        return ""
    return os.environ.get("SAU_BROWSER_USER_DATA_DIR", "").strip()


_UNIFIED_FULL_CHROME_PLATFORMS = frozenset({"tencent"})
_SESSION_COOKIE_PROMOTE_TTL_SECONDS = 24 * 3600


def _has_device_bound_sessions(user_data_dir: str | Path | None) -> bool:
    """Return True if a Chrome user_data_dir contains a DBSC database (e.g. Google/YouTube)."""
    if not user_data_dir:
        return False
    try:
        return (Path(user_data_dir).expanduser() / "Default" / "Device Bound Sessions").is_file()
    except OSError:
        return False


def _shared_chrome_updated_login(user_data_dir: str | Path, migration_marker: Path) -> bool:
    """“进后台”用的共用 Chrome 更新过登录态，而这个浏览器空间还没换上。

    共用 Chrome 只给没有绑定设备的账号用，所以这时可以放心用新的登录态覆盖旧的。
    """
    try:
        synced = (Path(user_data_dir).parent / ".sau_hub_cookies_synced").stat().st_mtime
    except OSError:
        return False
    try:
        return synced >= migration_marker.stat().st_mtime
    except OSError:
        return True


def _requires_unified_full_chrome(base_profile: str | Path | None) -> bool:
    """Return True when a profile/platform must stay on full Chrome + primary browser_profile."""
    if _has_device_bound_sessions(base_profile):
        return True
    return os.environ.get("SAU_LOG_PLATFORM", "").strip().lower() in _UNIFIED_FULL_CHROME_PLATFORMS


def _cookie_identity_key(ck: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(ck.get("name") or "").strip(),
        str(ck.get("domain") or "").strip().lower(),
        str(ck.get("path") or "/").strip() or "/",
    )


def _is_session_cookie(ck: dict[str, Any]) -> bool:
    exp = ck.get("expires")
    return not isinstance(exp, (int, float)) or exp <= 0


def _normalize_seed_cookies(
    cookies: list[dict[str, Any]],
    *,
    now: float | None = None,
    session_ttl_seconds: int = _SESSION_COOKIE_PROMOTE_TTL_SECONDS,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop expired persistent cookies and promote session cookies so Chromium persists them."""
    now_ts = time.time() if now is None else float(now)
    normalized: list[dict[str, Any]] = []
    promoted_session_cookies: list[dict[str, Any]] = []
    for ck in cookies:
        item = dict(ck)
        exp = item.get("expires")
        if isinstance(exp, (int, float)) and 0 < exp < now_ts:
            continue
        if _is_session_cookie(ck):
            item["expires"] = now_ts + session_ttl_seconds
            promoted_session_cookies.append(item)
        normalized.append(item)
    return normalized, promoted_session_cookies


def resolve_login_wait_budget(
    default_poll: float = 2.0,
    default_max_checks: int = 100,
) -> tuple[float, int]:
    """Expand login polling checks when SAU_LOGIN_TIMEOUT_SECONDS requests a longer window."""
    poll = max(float(default_poll), 0.5)
    raw = os.environ.get("SAU_LOGIN_TIMEOUT_SECONDS", "").strip()
    if raw:
        try:
            timeout_sec = float(raw)
            if timeout_sec > 0:
                return default_poll, max(int(default_max_checks), int(timeout_sec / poll))
        except ValueError:
            pass
    return default_poll, int(default_max_checks)


def _parse_proxy_from_env() -> dict[str, str] | None:
    raw = os.environ.get("SAU_PROXY_URL", "").strip()
    if not raw:
        return None
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(raw)
    scheme = (parts.scheme or "").lower()
    if not scheme or not parts.hostname:
        return {"server": raw}
    hostname = parts.hostname
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    netloc = f"{hostname}:{parts.port}" if parts.port else hostname
    cfg: dict[str, str] = {"server": urlunsplit((scheme, netloc, "", "", ""))}
    if parts.username:
        cfg["username"] = parts.username
    if parts.password:
        cfg["password"] = parts.password
    return cfg


_UNSAFE_CHROMIUM_ARGS = frozenset(
    {"--no-sandbox", "--disable-setuid-sandbox", "--disable-web-security"}
)


def should_enable_chromium_sandbox() -> bool:
    """Enable Chrome's OS sandbox on desktop (macOS/Windows) and non-root non-container Linux."""
    override = os.environ.get("SAU_CHROMIUM_SANDBOX", "").strip().lower()
    if override in {"1", "true", "yes", "on"}:
        return True
    if override in {"0", "false", "no", "off"}:
        return False
    if sys.platform == "darwin" or os.name == "nt":
        return True
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid) and geteuid() == 0:
        return False
    if Path("/.dockerenv").exists():
        return False
    return True


def _apply_chromium_launch_override(browser_type: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    if getattr(browser_type, "name", "chromium") != "chromium":
        return kwargs
    updated = dict(kwargs)
    changed = False
    is_headless = bool(updated.get("headless", True))
    base_profile = resolve_browser_user_data_dir()
    unified_full_chrome = _requires_unified_full_chrome(base_profile)
    headless_exe = (
        resolve_local_headless_chrome_executable()
        if (is_headless and not unified_full_chrome)
        else ""
    )
    if headless_exe:
        if updated.get("executable_path") != headless_exe:
            updated["executable_path"] = headless_exe
            changed = True
        if "channel" in updated:
            updated.pop("channel", None)
            changed = True
    else:
        exe = resolve_local_chrome_executable()
        if exe:
            if not updated.get("executable_path"):
                updated["executable_path"] = exe
                changed = True
            if updated.get("executable_path") and "channel" in updated:
                updated.pop("channel", None)
                changed = True
        elif unified_full_chrome and not updated.get("executable_path") and not updated.get("channel"):
            updated["channel"] = "chrome"
            changed = True
    if not updated.get("proxy"):
        proxy_cfg = _parse_proxy_from_env()
        if proxy_cfg:
            updated["proxy"] = proxy_cfg
            changed = True

    enable_sandbox = should_enable_chromium_sandbox()
    if enable_sandbox and updated.get("chromium_sandbox") is not True:
        updated["chromium_sandbox"] = True
        changed = True

    raw_args = updated.get("args")
    if isinstance(raw_args, (list, tuple)):
        blocked = (
            _UNSAFE_CHROMIUM_ARGS
            if enable_sandbox
            else frozenset({"--disable-web-security"})
        )
        filtered = [arg for arg in raw_args if str(arg).strip().lower() not in blocked]
        if len(filtered) != len(raw_args):
            updated["args"] = filtered
            changed = True

    return updated if changed else kwargs


def _resolve_effective_user_data_dir(override_kwargs: dict[str, Any]) -> str:
    """Keep chrome-headless-shell on a sibling profile dir so Google Chrome's v11 Cookies DB is never overwritten with v10."""
    base = resolve_browser_user_data_dir()
    if not base:
        return ""
    if _requires_unified_full_chrome(base):
        return base
    if bool(override_kwargs.get("headless", True)):
        headless_exe = resolve_local_headless_chrome_executable()
        full_exe = resolve_local_chrome_executable()
        if (
            headless_exe
            and override_kwargs.get("executable_path") == headless_exe
            and headless_exe != full_exe
        ):
            return f"{base}_headless"
    return base


def _reserve_persistent_dir(user_data_dir: str) -> str | None:
    norm = str(Path(user_data_dir).expanduser().resolve())
    with _ACTIVE_PERSISTENT_LOCK:
        if norm in _ACTIVE_PERSISTENT_DIRS:
            return None
        _ACTIVE_PERSISTENT_DIRS.add(norm)
    return norm


def _release_persistent_dir(norm_dir: str | None) -> None:
    if not norm_dir:
        return
    with _ACTIVE_PERSISTENT_LOCK:
        _ACTIVE_PERSISTENT_DIRS.discard(norm_dir)


def _load_seed_cookies(seed_state: Any) -> list[dict[str, Any]] | None:
    """Return cookie list, [] when genuinely empty, or None when missing/unreadable/corrupt."""
    if seed_state is None:
        return []
    try:
        if isinstance(seed_state, (str, Path)):
            path = Path(seed_state).expanduser()
            if not path.is_file():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        elif isinstance(seed_state, dict):
            data = seed_state
        else:
            return None
        if not isinstance(data, dict):
            return None
        cookies = data.get("cookies")
        if cookies is None:
            return []
        if isinstance(cookies, list):
            return [c for c in cookies if isinstance(c, dict) and c.get("name")]
        return None
    except Exception:
        return None


def _seed_has_overlapping_cookies(seed_cookies: list[dict[str, Any]], existing_cookies: list[dict[str, Any]]) -> bool:
    seed_domains = {
        str(c.get("domain") or "").strip().lower().lstrip(".")
        for c in seed_cookies
        if c.get("domain")
    }
    if not seed_domains:
        return bool(existing_cookies)
    for ec in existing_cookies:
        ed = str(ec.get("domain") or "").strip().lower().lstrip(".")
        if not ed:
            continue
        if any(ed == sd or ed.endswith("." + sd) or sd.endswith("." + ed) for sd in seed_domains):
            return True
    return False


def _is_profile_busy_error(exc: Exception) -> bool:
    detail = str(exc).lower()
    return any(
        marker in detail
        for marker in (
            "processsingleton",
            "profile appears to be in use",
            "user data directory is already in use",
            "opening in existing browser session",
        )
    )


_DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES = 20 * 1024 * 1024
_EPHEMERAL_CHROME_CACHE_PREFIX = "sau_chrome_cache_"


def _clear_readonly_and_retry(func: Any, path: str, _exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    if callable(func):
        func(path)


def _cleanup_ephemeral_cache_dir(cache_dir: str | None, *, retries: int = 3, delay: float = 0.25) -> None:
    if not cache_dir:
        return
    target = Path(cache_dir)
    if not target.exists() and not target.is_symlink():
        return
    if target.is_symlink():
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return
    for attempt in range(max(1, retries)):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(target, onexc=_clear_readonly_and_retry)
            else:
                shutil.rmtree(target, onerror=_clear_readonly_and_retry)
            return
        except FileNotFoundError:
            return
        except (PermissionError, OSError):
            if attempt + 1 >= retries:
                return
            time.sleep(delay)


def _resolve_or_create_cache_dir() -> tuple[str, bool]:
    """Return (cache_dir_path, owned_by_proxy)."""
    env_dir = os.environ.get("SAU_BROWSER_CACHE_DIR", "").strip()
    if env_dir:
        path = Path(env_dir).expanduser().resolve()
        try:
            path.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(path, 0o700)
        except OSError:
            pass
        return str(path), False
    tmp_dir = tempfile.mkdtemp(prefix=_EPHEMERAL_CHROME_CACHE_PREFIX)
    if os.name != "nt":
        try:
            os.chmod(tmp_dir, 0o700)
        except OSError:
            pass
    return tmp_dir, True


def _merge_lean_chrome_args(args: Any, cache_dir: str | None) -> list[str]:
    merged = [str(a) for a in args] if isinstance(args, (list, tuple)) else []
    present = {a.split("=", 1)[0] for a in merged}
    extras: list[str] = []
    if cache_dir:
        extras.append(f"--disk-cache-dir={cache_dir}")
    extras.extend(
        [
            f"--disk-cache-size={_DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES}",
            f"--media-cache-size={_DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES}",
            "--disable-component-update",
        ]
    )
    for flag in extras:
        key = flag.split("=", 1)[0]
        if key not in present:
            merged.append(flag)
            present.add(key)
    return merged


def _use_real_window_size(kwargs: dict[str, Any]) -> None:
    """窗口看得见的投稿用真实窗口大小，否则用户看到的页面会被固定尺寸裁掉，点不到发布按钮。"""
    if kwargs.get("headless", True):
        return
    if not os.environ.get("SAU_LOG_ACTION", "").startswith("publish_"):
        return
    kwargs.pop("viewport", None)
    kwargs.pop("screen", None)
    kwargs["no_viewport"] = True


def _merge_persistent_kwargs(
    launch_kwargs: dict[str, Any],
    ctx_kwargs: dict[str, Any],
    *,
    cache_dir: str | None = None,
) -> tuple[dict[str, Any], Any]:
    merged = dict(launch_kwargs)
    ctx_copy = dict(ctx_kwargs)
    seed_state = ctx_copy.pop("storage_state", None)
    merged.update(ctx_copy)
    merged.setdefault("locale", "zh-CN")
    _use_real_window_size(merged)
    if merged.get("headless", True) and not merged.get("user_agent"):
        merged["user_agent"] = _build_desktop_chrome_user_agent(merged.get("executable_path"))
    merged["args"] = _merge_lean_chrome_args(merged.get("args"), cache_dir)
    if merged.get("executable_path"):
        merged.pop("channel", None)
    return merged, seed_state


class _PersistentContextProxy:
    """Thin proxy around a persistent BrowserContext matching Browser.new_context() semantics."""

    def __init__(self, ctx: Any, norm_dir: str, *, owned_cache_dir: str | None = None) -> None:
        self._ctx = ctx
        self._norm_dir = norm_dir
        self._owned_cache_dir = owned_cache_dir
        self._reused_initial_page = False
        self._closed = False
        self._check_watch: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)

    async def new_page(self) -> Any:
        if not self._reused_initial_page:
            pages = list(getattr(self._ctx, "pages", []) or [])
            if pages:
                first = pages[0]
                try:
                    url = str(getattr(first, "url", "") or "")
                    if not first.is_closed() and url in ("", "about:blank", "chrome://newtab/"):
                        self._reused_initial_page = True
                        return first
                except Exception:
                    pass
        self._reused_initial_page = True
        return await self._ctx.new_page()

    async def close(self, *args: Any, **kwargs: Any) -> Any:
        if self._closed:
            return None
        self._closed = True
        if self._check_watch is not None:
            self._check_watch.cancel()
        try:
            return await self._ctx.close(*args, **kwargs)
        finally:
            if self._owned_cache_dir:
                _cleanup_ephemeral_cache_dir(self._owned_cache_dir)
            _release_persistent_dir(self._norm_dir)


class _EphemeralContextProxy:
    """Wrapper for secondary/anonymous contexts that closes only its own ephemeral browser."""

    def __init__(self, browser: Any, ctx: Any) -> None:
        self._browser = browser
        self._ctx = ctx
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)

    async def close(self, *args: Any, **kwargs: Any) -> Any:
        if self._closed:
            return None
        self._closed = True
        try:
            return await self._ctx.close(*args, **kwargs)
        finally:
            try:
                await self._browser.close()
            except Exception:
                pass


class _PersistentBrowserProxy:
    """Browser-like facade backed by launch_persistent_context for the primary context.

    Subsequent new_context() calls launch isolated ephemeral browsers so anonymous
    checks (e.g., Dayu public verification) never inherit the account's cookies or
    close the primary persistent context.
    """

    _MIGRATION_MARKER = ".sau_cookie_migrated.json"

    def __init__(
        self,
        *,
        browser_type: Any,
        orig_launch: Any,
        orig_launch_persistent: Any,
        norm_dir: str,
        launch_kwargs: dict[str, Any],
    ) -> None:
        self._browser_type = browser_type
        self._orig_launch = orig_launch
        self._orig_launch_persistent = orig_launch_persistent
        self._norm_dir = norm_dir
        self._launch_kwargs = dict(launch_kwargs)
        self._ctx_proxy: _PersistentContextProxy | None = None
        self._primary_opened = False
        self._secondary_contexts: list[_EphemeralContextProxy] = []
        self._closed = False

    @property
    def contexts(self) -> list[Any]:
        active: list[Any] = []
        if self._ctx_proxy is not None and not self._ctx_proxy._closed:
            active.append(self._ctx_proxy)
        active.extend(c for c in self._secondary_contexts if not c._closed)
        return active

    @property
    def version(self) -> str:
        return "persistent-chromium"

    def is_connected(self) -> bool:
        return not self._closed

    async def _maybe_migrate_seed_cookies(self, ctx: Any, seed_state: Any) -> None:
        marker_path = Path(self._norm_dir) / self._MIGRATION_MARKER
        if seed_state is None:
            return
        seed_mtime: float | None = None
        if isinstance(seed_state, (str, Path)):
            try:
                sp = Path(seed_state).expanduser()
                if sp.is_file():
                    seed_mtime = sp.stat().st_mtime
            except OSError:
                seed_mtime = None
        seed_newer_than_marker = False
        marker_fresh = False
        if marker_path.exists():
            try:
                existing_marker = json.loads(marker_path.read_text(encoding="utf-8"))
                marker_fresh_flag = True
                if seed_mtime is not None:
                    try:
                        marker_mtime = marker_path.stat().st_mtime
                        marker_fresh_flag = marker_mtime >= seed_mtime
                        if seed_mtime > marker_mtime:
                            seed_newer_than_marker = True
                    except OSError:
                        marker_fresh_flag = True
                if (
                    marker_fresh_flag
                    and isinstance(existing_marker, dict)
                    and existing_marker.get("status")
                    in {
                        "migrated",
                        "skipped_empty",
                        "skipped_existing_cookies",
                    }
                ):
                    marker_fresh = True
            except (OSError, ValueError):
                # Recover from corrupt marker by retrying migration.
                pass
        raw_seed_cookies = _load_seed_cookies(seed_state)
        if raw_seed_cookies is None:
            # Do not persist a permanent skip marker when seed state could not be read.
            return
        seed_cookies, promoted_session_cookies = _normalize_seed_cookies(raw_seed_cookies)
        is_dbsc = _has_device_bound_sessions(self._norm_dir) and not _shared_chrome_updated_login(
            self._norm_dir, marker_path
        )
        if marker_fresh:
            if is_dbsc or not promoted_session_cookies:
                return
            try:
                existing = await ctx.cookies()
                existing_keys = {_cookie_identity_key(c) for c in existing if isinstance(c, dict)}
                missing_session = [
                    ck for ck in promoted_session_cookies
                    if _cookie_identity_key(ck) not in existing_keys
                ]
                if missing_session:
                    await ctx.add_cookies(missing_session)
            except Exception as exc:
                sys.stderr.write(f"[browser_hook] Session cookie restore failed for {self._norm_dir}: {exc}\n")
                sys.stderr.flush()
            return
        status = "skipped_empty"
        error_text = ""
        if seed_cookies:
            try:
                existing = await ctx.cookies()
                has_overlap = _seed_has_overlapping_cookies(seed_cookies, existing)
                if has_overlap and is_dbsc:
                    # Preserve live DBSC cookies rotated by Chrome instead of overwriting with stale snapshots.
                    status = "skipped_existing_cookies"
                elif seed_newer_than_marker or not has_overlap:
                    await ctx.add_cookies(seed_cookies)
                    status = "migrated"
                else:
                    existing_keys = {_cookie_identity_key(c) for c in existing if isinstance(c, dict)}
                    missing_session = [
                        ck for ck in promoted_session_cookies
                        if _cookie_identity_key(ck) not in existing_keys
                    ]
                    if missing_session:
                        await ctx.add_cookies(missing_session)
                        status = "migrated"
                    else:
                        status = "skipped_existing_cookies"
            except Exception as exc:
                status = "failed"
                error_text = str(exc)
                sys.stderr.write(f"[browser_hook] Cookie migration failed for {self._norm_dir}: {exc}\n")
                sys.stderr.flush()
        if status == "failed":
            # Do not persist a permanent skip marker on transient migration failure.
            return
        try:
            payload: dict[str, Any] = {"status": status, "count": len(seed_cookies)}
            if error_text:
                payload["error"] = error_text
            marker_path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
            if os.name != "nt":
                os.chmod(marker_path, 0o600)
        except OSError:
            pass

    async def new_context(self, **ctx_kwargs: Any) -> Any:
        if self._primary_opened:
            ephemeral_browser = await self._orig_launch(self._browser_type, **self._launch_kwargs)
            try:
                sec_ctx = await ephemeral_browser.new_context(**ctx_kwargs)
            except Exception:
                try:
                    await ephemeral_browser.close()
                except Exception:
                    pass
                raise
            await quiet_window.keep_quiet(sec_ctx)
            sec_proxy = _EphemeralContextProxy(ephemeral_browser, sec_ctx)
            self._secondary_contexts.append(sec_proxy)
            return sec_proxy

        self._primary_opened = True
        cache_dir, owns_cache = _resolve_or_create_cache_dir()
        merged, seed_state = _merge_persistent_kwargs(self._launch_kwargs, ctx_kwargs, cache_dir=cache_dir)
        Path(self._norm_dir).mkdir(parents=True, exist_ok=True)
        await quiet_window.remember_user_app()
        try:
            ctx = await self._orig_launch_persistent(
                self._browser_type, self._norm_dir, **merged
            )
        except Exception as exc:
            if owns_cache:
                _cleanup_ephemeral_cache_dir(cache_dir)
            _release_persistent_dir(self._norm_dir)
            if _is_profile_busy_error(exc):
                raise RuntimeError(
                    "该账号的浏览器登录空间正被占用，请先关闭已打开的浏览器窗口后重试"
                ) from exc
            raise
        try:
            from utils.failure_capture import _track_context

            _track_context(ctx)
        except Exception:
            pass
        await quiet_window.keep_quiet(ctx)
        await self._maybe_migrate_seed_cookies(ctx, seed_state)
        self._ctx_proxy = _PersistentContextProxy(
            ctx,
            self._norm_dir,
            owned_cache_dir=(cache_dir if owns_cache else None),
        )
        self._ctx_proxy._check_watch = check_watch.start(ctx)
        return self._ctx_proxy

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            for sec in list(self._secondary_contexts):
                if not sec._closed:
                    try:
                        await sec.close()
                    except Exception:
                        pass
            if self._ctx_proxy is not None and not self._ctx_proxy._closed:
                await self._ctx_proxy.close()
        finally:
            _release_persistent_dir(self._norm_dir)


class _SyncPersistentContextProxy:
    def __init__(self, ctx: Any, norm_dir: str, *, owned_cache_dir: str | None = None) -> None:
        self._ctx = ctx
        self._norm_dir = norm_dir
        self._owned_cache_dir = owned_cache_dir
        self._reused_initial_page = False
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)

    def new_page(self) -> Any:
        if not self._reused_initial_page:
            pages = list(getattr(self._ctx, "pages", []) or [])
            if pages:
                first = pages[0]
                try:
                    url = str(getattr(first, "url", "") or "")
                    if not first.is_closed() and url in ("", "about:blank", "chrome://newtab/"):
                        self._reused_initial_page = True
                        return first
                except Exception:
                    pass
        self._reused_initial_page = True
        return self._ctx.new_page()

    def close(self, *args: Any, **kwargs: Any) -> Any:
        if self._closed:
            return None
        self._closed = True
        try:
            return self._ctx.close(*args, **kwargs)
        finally:
            if self._owned_cache_dir:
                _cleanup_ephemeral_cache_dir(self._owned_cache_dir)
            _release_persistent_dir(self._norm_dir)


class _SyncEphemeralContextProxy:
    def __init__(self, browser: Any, ctx: Any) -> None:
        self._browser = browser
        self._ctx = ctx
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)

    def close(self, *args: Any, **kwargs: Any) -> Any:
        if self._closed:
            return None
        self._closed = True
        try:
            return self._ctx.close(*args, **kwargs)
        finally:
            try:
                self._browser.close()
            except Exception:
                pass


class _SyncPersistentBrowserProxy:
    _MIGRATION_MARKER = ".sau_cookie_migrated.json"

    def __init__(
        self,
        *,
        browser_type: Any,
        orig_launch: Any,
        orig_launch_persistent: Any,
        norm_dir: str,
        launch_kwargs: dict[str, Any],
    ) -> None:
        self._browser_type = browser_type
        self._orig_launch = orig_launch
        self._orig_launch_persistent = orig_launch_persistent
        self._norm_dir = norm_dir
        self._launch_kwargs = dict(launch_kwargs)
        self._ctx_proxy: _SyncPersistentContextProxy | None = None
        self._primary_opened = False
        self._secondary_contexts: list[_SyncEphemeralContextProxy] = []
        self._closed = False

    @property
    def contexts(self) -> list[Any]:
        active: list[Any] = []
        if self._ctx_proxy is not None and not self._ctx_proxy._closed:
            active.append(self._ctx_proxy)
        active.extend(c for c in self._secondary_contexts if not c._closed)
        return active

    def is_connected(self) -> bool:
        return not self._closed

    def _maybe_migrate_seed_cookies(self, ctx: Any, seed_state: Any) -> None:
        marker_path = Path(self._norm_dir) / self._MIGRATION_MARKER
        if seed_state is None:
            return
        seed_mtime: float | None = None
        if isinstance(seed_state, (str, Path)):
            try:
                sp = Path(seed_state).expanduser()
                if sp.is_file():
                    seed_mtime = sp.stat().st_mtime
            except OSError:
                seed_mtime = None
        seed_newer_than_marker = False
        marker_fresh = False
        if marker_path.exists():
            try:
                existing_marker = json.loads(marker_path.read_text(encoding="utf-8"))
                marker_fresh_flag = True
                if seed_mtime is not None:
                    try:
                        marker_mtime = marker_path.stat().st_mtime
                        marker_fresh_flag = marker_mtime >= seed_mtime
                        if seed_mtime > marker_mtime:
                            seed_newer_than_marker = True
                    except OSError:
                        marker_fresh_flag = True
                if (
                    marker_fresh_flag
                    and isinstance(existing_marker, dict)
                    and existing_marker.get("status")
                    in {
                        "migrated",
                        "skipped_empty",
                        "skipped_existing_cookies",
                    }
                ):
                    marker_fresh = True
            except (OSError, ValueError):
                pass
        raw_seed_cookies = _load_seed_cookies(seed_state)
        if raw_seed_cookies is None:
            # Do not persist a permanent skip marker when seed state could not be read.
            return
        seed_cookies, promoted_session_cookies = _normalize_seed_cookies(raw_seed_cookies)
        is_dbsc = _has_device_bound_sessions(self._norm_dir) and not _shared_chrome_updated_login(
            self._norm_dir, marker_path
        )
        if marker_fresh:
            if is_dbsc or not promoted_session_cookies:
                return
            try:
                existing = ctx.cookies()
                existing_keys = {_cookie_identity_key(c) for c in existing if isinstance(c, dict)}
                missing_session = [
                    ck for ck in promoted_session_cookies
                    if _cookie_identity_key(ck) not in existing_keys
                ]
                if missing_session:
                    ctx.add_cookies(missing_session)
            except Exception as exc:
                sys.stderr.write(f"[browser_hook] Session cookie restore failed for {self._norm_dir}: {exc}\n")
                sys.stderr.flush()
            return
        status = "skipped_empty"
        error_text = ""
        if seed_cookies:
            try:
                existing = ctx.cookies()
                has_overlap = _seed_has_overlapping_cookies(seed_cookies, existing)
                if has_overlap and is_dbsc:
                    status = "skipped_existing_cookies"
                elif seed_newer_than_marker or not has_overlap:
                    ctx.add_cookies(seed_cookies)
                    status = "migrated"
                else:
                    existing_keys = {_cookie_identity_key(c) for c in existing if isinstance(c, dict)}
                    missing_session = [
                        ck for ck in promoted_session_cookies
                        if _cookie_identity_key(ck) not in existing_keys
                    ]
                    if missing_session:
                        ctx.add_cookies(missing_session)
                        status = "migrated"
                    else:
                        status = "skipped_existing_cookies"
            except Exception as exc:
                status = "failed"
                error_text = str(exc)
                sys.stderr.write(f"[browser_hook] Cookie migration failed for {self._norm_dir}: {exc}\n")
                sys.stderr.flush()
        if status == "failed":
            # Do not persist a permanent skip marker on transient migration failure.
            return
        try:
            payload: dict[str, Any] = {"status": status, "count": len(seed_cookies)}
            if error_text:
                payload["error"] = error_text
            marker_path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
            if os.name != "nt":
                os.chmod(marker_path, 0o600)
        except OSError:
            pass

    def new_context(self, **ctx_kwargs: Any) -> Any:
        if self._primary_opened:
            ephemeral_browser = self._orig_launch(self._browser_type, **self._launch_kwargs)
            try:
                sec_ctx = ephemeral_browser.new_context(**ctx_kwargs)
            except Exception:
                try:
                    ephemeral_browser.close()
                except Exception:
                    pass
                raise
            sec_proxy = _SyncEphemeralContextProxy(ephemeral_browser, sec_ctx)
            self._secondary_contexts.append(sec_proxy)
            return sec_proxy

        self._primary_opened = True
        cache_dir, owns_cache = _resolve_or_create_cache_dir()
        merged, seed_state = _merge_persistent_kwargs(self._launch_kwargs, ctx_kwargs, cache_dir=cache_dir)
        Path(self._norm_dir).mkdir(parents=True, exist_ok=True)
        try:
            ctx = self._orig_launch_persistent(
                self._browser_type, self._norm_dir, **merged
            )
        except Exception as exc:
            if owns_cache:
                _cleanup_ephemeral_cache_dir(cache_dir)
            _release_persistent_dir(self._norm_dir)
            if _is_profile_busy_error(exc):
                raise RuntimeError(
                    "该账号的浏览器登录空间正被占用，请先关闭已打开的浏览器窗口后重试"
                ) from exc
            raise
        self._maybe_migrate_seed_cookies(ctx, seed_state)
        self._ctx_proxy = _SyncPersistentContextProxy(
            ctx,
            self._norm_dir,
            owned_cache_dir=(cache_dir if owns_cache else None),
        )
        return self._ctx_proxy

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            for sec in list(self._secondary_contexts):
                if not sec._closed:
                    try:
                        sec.close()
                    except Exception:
                        pass
            if self._ctx_proxy is not None and not self._ctx_proxy._closed:
                self._ctx_proxy.close()
        finally:
            _release_persistent_dir(self._norm_dir)


def _patch_browser_type_module(module_name: str, *, is_async: bool) -> None:
    try:
        mod = __import__(module_name, fromlist=["BrowserType"])
    except Exception:
        return

    browser_type_cls = getattr(mod, "BrowserType", None)
    if browser_type_cls is None or getattr(browser_type_cls, "_sau_exe_override_patched", False):
        return

    orig_launch = getattr(browser_type_cls, "launch", None)
    orig_launch_persistent = getattr(browser_type_cls, "launch_persistent_context", None)

    if is_async:
        if orig_launch is not None:
            async def wrapped_launch(self: Any, *args: Any, **kwargs: Any) -> Any:
                override_kwargs = _apply_chromium_launch_override(self, kwargs)
                user_data_dir = _resolve_effective_user_data_dir(override_kwargs)
                if (
                    getattr(self, "name", "chromium") == "chromium"
                    and user_data_dir
                    and orig_launch_persistent is not None
                    and not args
                ):
                    norm_dir = _reserve_persistent_dir(user_data_dir)
                    if norm_dir is not None:
                        return _PersistentBrowserProxy(
                            browser_type=self,
                            orig_launch=orig_launch,
                            orig_launch_persistent=orig_launch_persistent,
                            norm_dir=norm_dir,
                            launch_kwargs=override_kwargs,
                        )
                return await orig_launch(self, *args, **override_kwargs)

            browser_type_cls.launch = wrapped_launch
        if orig_launch_persistent is not None:
            async def wrapped_launch_persistent(self: Any, *args: Any, **kwargs: Any) -> Any:
                override_kwargs = dict(_apply_chromium_launch_override(self, kwargs))
                if getattr(self, "name", "chromium") == "chromium":
                    env_cache = os.environ.get("SAU_BROWSER_CACHE_DIR", "").strip()
                    override_kwargs["args"] = _merge_lean_chrome_args(
                        override_kwargs.get("args"),
                        env_cache or None,
                    )
                    if override_kwargs.get("headless", True) and not override_kwargs.get("user_agent"):
                        override_kwargs["user_agent"] = _build_desktop_chrome_user_agent(
                            override_kwargs.get("executable_path")
                        )
                return await orig_launch_persistent(self, *args, **override_kwargs)

            browser_type_cls.launch_persistent_context = wrapped_launch_persistent
    else:
        if orig_launch is not None:
            def wrapped_launch_sync(self: Any, *args: Any, **kwargs: Any) -> Any:
                override_kwargs = _apply_chromium_launch_override(self, kwargs)
                user_data_dir = _resolve_effective_user_data_dir(override_kwargs)
                if (
                    getattr(self, "name", "chromium") == "chromium"
                    and user_data_dir
                    and orig_launch_persistent is not None
                    and not args
                ):
                    norm_dir = _reserve_persistent_dir(user_data_dir)
                    if norm_dir is not None:
                        return _SyncPersistentBrowserProxy(
                            browser_type=self,
                            orig_launch=orig_launch,
                            orig_launch_persistent=orig_launch_persistent,
                            norm_dir=norm_dir,
                            launch_kwargs=override_kwargs,
                        )
                return orig_launch(self, *args, **override_kwargs)

            browser_type_cls.launch = wrapped_launch_sync
        if orig_launch_persistent is not None:
            def wrapped_launch_persistent_sync(self: Any, *args: Any, **kwargs: Any) -> Any:
                override_kwargs = dict(_apply_chromium_launch_override(self, kwargs))
                if getattr(self, "name", "chromium") == "chromium":
                    env_cache = os.environ.get("SAU_BROWSER_CACHE_DIR", "").strip()
                    override_kwargs["args"] = _merge_lean_chrome_args(
                        override_kwargs.get("args"),
                        env_cache or None,
                    )
                    if override_kwargs.get("headless", True) and not override_kwargs.get("user_agent"):
                        override_kwargs["user_agent"] = _build_desktop_chrome_user_agent(
                            override_kwargs.get("executable_path")
                        )
                return orig_launch_persistent(self, *args, **override_kwargs)

            browser_type_cls.launch_persistent_context = wrapped_launch_persistent_sync

    browser_type_cls._sau_exe_override_patched = True


def install_browser_executable_override() -> None:
    """Patch Playwright/Patchright Chromium launch calls for local Chrome & persistent profiles."""
    global _OVERRIDE_INSTALLED
    if _OVERRIDE_INSTALLED:
        return
    _OVERRIDE_INSTALLED = True
    _patch_browser_type_module("patchright.async_api", is_async=True)
    _patch_browser_type_module("patchright.sync_api", is_async=False)
    _patch_browser_type_module("playwright.async_api", is_async=True)
    _patch_browser_type_module("playwright.sync_api", is_async=False)
    from utils.human_input import install_human_input

    install_human_input()


def get_browser_options():
    options = {
        'headless': LOCAL_CHROME_HEADLESS,
        'args': [
            '--disable-blink-features=AutomationControlled',
            '--lang=zh-CN',
            '--disable-infobars',
            '--start-maximized',
        ]
    }
    exe = resolve_local_chrome_executable()
    if exe:
        options['executable_path'] = exe
    elif LOCAL_CHROME_PATH:
        options['executable_path'] = LOCAL_CHROME_PATH
    return options
