"""Safe 3-way cookie & localStorage synchronization from Electron embedded browser tabs."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sadou.service import (
    _PLATFORM_COOKIE_DOMAINS,
    _cookie_domain_matches,
    _extract_identity_from_profile,
)

_SYNC_LOCKS_GUARD = threading.Lock()
_SYNC_LOCKS: dict[str, threading.Lock] = {}


def _get_profile_sync_lock(profile_path: Path) -> threading.Lock:
    key = str(profile_path.resolve())
    with _SYNC_LOCKS_GUARD:
        lock = _SYNC_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SYNC_LOCKS[key] = lock
        return lock

UNSUPPORTED_SYNC_PLATFORMS: frozenset[str] = frozenset({"bilibili", "x"})

MAX_COOKIES_PER_SYNC = 500
MAX_COOKIE_VALUE_LEN = 4096
MAX_ORIGINS_PER_SYNC = 20
MAX_STORAGE_ENTRIES_PER_ORIGIN = 200
MAX_STORAGE_VALUE_LEN = 32 * 1024
MAX_BACKUP_COUNT = 3

STATE_SYNC_REV_FILE = ".sau_state_sync_rev"

_EXTRA_PLATFORM_DOMAINS: dict[str, tuple[str, ...]] = {
    "youtube": ("youtube.com", "google.com"),
    "douyin": ("douyin.com", "bytedance.com", "snssdk.com"),
    "toutiao": ("toutiao.com", "snssdk.com"),
}


def allowed_domains_for_platform(platform: str) -> tuple[str, ...]:
    """Return allowed cookie/origin domain suffixes for ``platform``."""
    plat = (platform or "").strip().lower()
    if plat in _EXTRA_PLATFORM_DOMAINS:
        return _EXTRA_PLATFORM_DOMAINS[plat]
    return _PLATFORM_COOKIE_DOMAINS.get(plat, ())


def canonical_cookie_key(name: str, domain: str, path: str | None = "/") -> str:
    """Return canonical key preserving host-only (no leading dot) vs domain cookie (.prefix)."""
    clean_name = str(name or "").strip()
    clean_domain = str(domain or "").strip().lower()
    clean_path = str(path or "/").strip() or "/"
    return f"{clean_name}\x00{clean_domain}\x00{clean_path}"


def _chmod_private(path: Path) -> None:
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError:
            pass


def normalize_electron_cookie(raw: Any) -> dict[str, Any] | None:
    """Convert one Electron cookie dict into a Playwright-safe storage_state cookie."""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    raw_domain = str(raw.get("domain") or "").strip().lower()
    if not name or not raw_domain:
        return None
    # Reject control characters or absurdly large values.
    if len(name) > 256 or any(ord(ch) < 32 for ch in name):
        return None
    value = str(raw.get("value") if raw.get("value") is not None else "")
    if len(value) > MAX_COOKIE_VALUE_LEN:
        return None

    clean_host = raw_domain.lstrip(".")
    if not clean_host or " " in clean_host:
        return None

    # Restore host-only vs domain cookie precisely from Electron's hostOnly flag.
    if "hostOnly" in raw:
        host_only = bool(raw.get("hostOnly"))
    else:
        host_only = not raw_domain.startswith(".")
    if name.startswith("__Host-"):
        host_only = True
    domain = clean_host if host_only else f".{clean_host}"

    path = str(raw.get("path") or "/").strip() or "/"
    if not path.startswith("/"):
        path = "/"
    if name.startswith("__Host-"):
        path = "/"

    secure = bool(raw.get("secure", False))
    if name.startswith("__Host-") or name.startswith("__Secure-"):
        secure = True

    http_only = bool(raw.get("httpOnly", False))

    # Preserve session cookies as expires=-1 (never drop cookies without expirationDate).
    raw_exp = raw.get("expirationDate")
    if raw_exp is None:
        raw_exp = raw.get("expires")
    if isinstance(raw_exp, (int, float)) and raw_exp > 0:
        expires: float | int = float(raw_exp)
    else:
        expires = -1

    raw_same_site = str(raw.get("sameSite") or "").strip().lower()
    if raw_same_site == "strict":
        same_site = "Strict"
    elif raw_same_site in {"no_restriction", "none"}:
        # Playwright rejects SameSite=None without Secure=True as a whole batch.
        same_site = "None" if secure else "Lax"
    else:
        same_site = "Lax"

    return {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path,
        "expires": expires,
        "httpOnly": http_only,
        "secure": secure,
        "sameSite": same_site,
    }


def _normalize_disk_cookie_key(raw: dict[str, Any]) -> str | None:
    name = str(raw.get("name") or "").strip()
    domain = str(raw.get("domain") or "").strip().lower()
    if not name or not domain:
        return None
    path = str(raw.get("path") or "/").strip() or "/"
    return canonical_cookie_key(name, domain, path)


def merge_cookies_three_way(
    disk_cookies: list[dict[str, Any]],
    base_injected_keys: set[str],
    incoming_cookies: list[dict[str, Any]],
    allowed_suffixes: tuple[str, ...],
    *,
    filtered_keys: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """3-way merge cookies scoped to ``allowed_suffixes``.

    - In ``base_injected_keys`` but absent in ``incoming_cookies`` (and matching domain,
      and NOT in ``filtered_keys``): delete.
    - Present in ``incoming_cookies`` (and matching domain): upsert.
    - Not in ``base_injected_keys`` and not in ``incoming_cookies``: keep disk copy untouched.
    """
    protected_filtered = filtered_keys or set()
    incoming_by_key: dict[str, dict[str, Any]] = {}
    ignored_domain = 0
    for ck in incoming_cookies:
        if not isinstance(ck, dict):
            continue
        domain = str(ck.get("domain") or "")
        if not allowed_suffixes or not _cookie_domain_matches(domain, allowed_suffixes):
            ignored_domain += 1
            continue
        key = _normalize_disk_cookie_key(ck)
        if not key:
            continue
        incoming_by_key[key] = ck

    merged: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    removed = 0
    updated = 0
    kept = 0

    for old in disk_cookies:
        if not isinstance(old, dict):
            continue
        key = _normalize_disk_cookie_key(old)
        if not key:
            continue
        old_domain = str(old.get("domain") or "")
        in_scope = bool(allowed_suffixes) and _cookie_domain_matches(old_domain, allowed_suffixes)

        if key in incoming_by_key:
            merged.append(incoming_by_key[key])
            seen_keys.add(key)
            if old.get("value") != incoming_by_key[key].get("value"):
                updated += 1
            else:
                kept += 1
            continue

        if in_scope and key in base_injected_keys and key not in protected_filtered:
            # Site actively deleted or user logged out of this injected cookie.
            removed += 1
            continue

        merged.append(old)
        seen_keys.add(key)
        kept += 1

    added = 0
    for key, ck in incoming_by_key.items():
        if key not in seen_keys:
            merged.append(ck)
            seen_keys.add(key)
            added += 1

    return merged, {
        "added": added,
        "updated": updated,
        "removed": removed,
        "kept": kept,
        "ignored_domain": ignored_domain,
    }


def merge_origins(
    disk_origins: list[dict[str, Any]],
    incoming_origins: dict[str, Any] | None,
    allowed_suffixes: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Merge domain-whitelisted localStorage origins into storage_state format."""
    by_origin: dict[str, dict[str, str]] = {}
    order: list[str] = []

    for item in disk_origins:
        if not isinstance(item, dict):
            continue
        origin = str(item.get("origin") or "").strip()
        if not origin:
            continue
        if origin not in by_origin:
            by_origin[origin] = {}
            order.append(origin)
        for entry in item.get("localStorage") or []:
            if not isinstance(entry, dict):
                continue
            k = entry.get("name")
            v = entry.get("value")
            if isinstance(k, str) and isinstance(v, str):
                by_origin[origin][k] = v

    if isinstance(incoming_origins, dict) and allowed_suffixes:
        for origin_url, entries in list(incoming_origins.items())[:MAX_ORIGINS_PER_SYNC]:
            clean_origin = str(origin_url or "").strip().rstrip("/")
            try:
                parsed = urlsplit(clean_origin)
            except ValueError:
                continue
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                continue
            if not _cookie_domain_matches(parsed.hostname, allowed_suffixes):
                continue
            if not isinstance(entries, list):
                continue
            canonical_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
            if canonical_origin not in by_origin:
                by_origin[canonical_origin] = {}
                order.append(canonical_origin)
            count = 0
            for pair in entries:
                if count >= MAX_STORAGE_ENTRIES_PER_ORIGIN:
                    break
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    continue
                k, v = pair[0], pair[1]
                if not isinstance(k, str) or not isinstance(v, str):
                    continue
                if len(k) > 512 or len(v) > MAX_STORAGE_VALUE_LEN:
                    continue
                by_origin[canonical_origin][k] = v
                count += 1

    return [
        {
            "origin": origin,
            "localStorage": [{"name": k, "value": v} for k, v in by_origin[origin].items()],
        }
        for origin in order
    ]


def _rotate_backups(state_file: Path) -> None:
    if not state_file.is_file():
        return
    try:
        for idx in range(MAX_BACKUP_COUNT, 1, -1):
            src = state_file.with_name(f"{state_file.name}.bak.{idx - 1}")
            dst = state_file.with_name(f"{state_file.name}.bak.{idx}")
            if src.is_file():
                os.replace(src, dst)
                _chmod_private(dst)
        bak1 = state_file.with_name(f"{state_file.name}.bak.1")
        bak1.write_bytes(state_file.read_bytes())
        _chmod_private(bak1)
    except OSError:
        pass


def _probe_uid_from_candidate_state(platform: str, state_payload: dict[str, Any]) -> str | None:
    """Extract UID purely from candidate storage_state in an isolated temp dir."""
    with tempfile.TemporaryDirectory(prefix="sadou_uid_probe_") as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "storage_state.json").write_text(
            json.dumps(state_payload, ensure_ascii=False),
            encoding="utf-8",
        )
        identity = _extract_identity_from_profile(platform, tmp_path)
        uid = str(identity.get("platform_uid") or "").strip()
        return uid or None


def _extract_raw_cookie_key_if_in_scope(
    raw: Any,
    allowed_suffixes: tuple[str, ...],
) -> tuple[bool, str | None]:
    if not isinstance(raw, dict):
        return False, None
    raw_domain = str(raw.get("domain") or "").strip().lower()
    if not raw_domain or not _cookie_domain_matches(raw_domain, allowed_suffixes):
        return False, None
    name = str(raw.get("name") or "").strip()
    if not name:
        return True, None
    clean_host = raw_domain.lstrip(".")
    host_only = bool(raw.get("hostOnly")) if "hostOnly" in raw else not raw_domain.startswith(".")
    if name.startswith("__Host-"):
        host_only = True
    domain = clean_host if host_only else f".{clean_host}"
    path = "/" if name.startswith("__Host-") else (str(raw.get("path") or "/").strip() or "/")
    return True, canonical_cookie_key(name, domain, path)


def sync_embedded_session(
    *,
    platform: str,
    profile_dir: Path,
    base_injected_keys: list[str] | set[str],
    raw_cookies: list[dict[str, Any]],
    raw_origins: dict[str, Any] | None = None,
    expected_platform_uid: str | None = None,
    allow_empty_wipe: bool = False,
) -> dict[str, Any]:
    """Safely 3-way merge Electron cookies/localStorage back to storage_state.json."""
    plat = (platform or "").strip().lower()
    if plat in UNSUPPORTED_SYNC_PLATFORMS:
        return {
            "ok": False,
            "supported": False,
            "rejected_reason": "unsupported_platform",
            "message": "该平台使用专用接口凭据，暂不支持从内嵌浏览器回写登录态",
        }

    allowed = allowed_domains_for_platform(plat)
    if not allowed:
        return {
            "ok": False,
            "supported": False,
            "rejected_reason": "unsupported_platform",
            "message": f"平台「{plat}」暂未配置安全域名白名单，已跳过回写",
        }

    # Filter to platform-whitelisted cookies BEFORE capping at MAX_COOKIES_PER_SYNC
    # so unrelated third-party cookies can never crowd out platform auth cookies.
    in_scope_raw: list[tuple[dict[str, Any], str | None]] = []
    ignored_third_party = 0
    for item in raw_cookies or []:
        in_scope, maybe_key = _extract_raw_cookie_key_if_in_scope(item, allowed)
        if not in_scope:
            ignored_third_party += 1
            continue
        in_scope_raw.append((item, maybe_key))

    normalized_incoming: list[dict[str, Any]] = []
    filtered_keys: set[str] = set()
    dropped_invalid = 0

    for item, maybe_key in in_scope_raw[:MAX_COOKIES_PER_SYNC]:
        norm = normalize_electron_cookie(item)
        if norm is None:
            dropped_invalid += 1
            if maybe_key:
                filtered_keys.add(maybe_key)
            continue
        normalized_incoming.append(norm)
    for _item, maybe_key in in_scope_raw[MAX_COOKIES_PER_SYNC:]:
        dropped_invalid += 1
        if maybe_key:
            filtered_keys.add(maybe_key)

    normalized_base_keys: set[str] = set()
    for raw_k in (base_injected_keys or []):
        text = str(raw_k or "")
        parts = text.split("\x00")
        if len(parts) == 3 and parts[0].strip() and parts[1].strip():
            normalized_base_keys.add(canonical_cookie_key(parts[0], parts[1], parts[2]))

    # Guard against empty cookies.get({}) wiping out an existing logged-in session.
    if not normalized_incoming and normalized_base_keys and not allow_empty_wipe:
        return {
            "ok": True,
            "supported": True,
            "skipped_empty_wipe": True,
            "stats": {
                "added": 0,
                "updated": 0,
                "removed": 0,
                "kept": len(normalized_base_keys),
                "ignored_domain": ignored_third_party,
                "dropped_invalid": dropped_invalid,
            },
            "message": "未读取到有效平台 Cookie，已保留现有登录态",
        }

    profile_path = Path(profile_dir).expanduser()
    profile_path.mkdir(parents=True, exist_ok=True)
    _chmod_private(profile_path)
    state_file = profile_path / "storage_state.json"

    with _get_profile_sync_lock(profile_path):
        disk_state: dict[str, Any] = {"cookies": [], "origins": []}
        if state_file.is_file():
            try:
                loaded = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(loaded, dict):
                    disk_state = loaded
            except (OSError, json.JSONDecodeError, ValueError):
                disk_state = {"cookies": [], "origins": []}

        disk_cookies = disk_state.get("cookies") if isinstance(disk_state.get("cookies"), list) else []
        disk_origins = disk_state.get("origins") if isinstance(disk_state.get("origins"), list) else []

        merged_cookies, stats = merge_cookies_three_way(
            disk_cookies=disk_cookies,
            base_injected_keys=normalized_base_keys,
            incoming_cookies=normalized_incoming,
            allowed_suffixes=allowed,
            filtered_keys=filtered_keys,
        )
        stats["ignored_domain"] += ignored_third_party
        merged_origins = merge_origins(
            disk_origins=disk_origins,
            incoming_origins=raw_origins,
            allowed_suffixes=allowed,
        )

        candidate_state: dict[str, Any] = {
            **{k: v for k, v in disk_state.items() if k not in {"cookies", "origins"}},
            "cookies": merged_cookies,
            "origins": merged_origins,
        }

        encoded = json.dumps(candidate_state, ensure_ascii=False, indent=2) + "\n"
        fd, staged_name = tempfile.mkstemp(
            prefix=".storage_state.staged.",
            suffix=".tmp",
            dir=str(profile_path),
        )
        staged_file = Path(staged_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(encoded)
            _chmod_private(staged_file)

            expected_uid = str(expected_platform_uid or "").strip()
            if expected_uid:
                candidate_uid = _probe_uid_from_candidate_state(plat, candidate_state)
                if candidate_uid and candidate_uid != expected_uid:
                    return {
                        "ok": False,
                        "supported": True,
                        "rejected_reason": "account_mismatch",
                        "expected_uid": expected_uid,
                        "candidate_uid": candidate_uid,
                        "message": "检测到内嵌浏览器登录了不同账号，已拒绝覆写原账号凭据",
                    }

            _rotate_backups(state_file)
            os.replace(staged_file, state_file)
            _chmod_private(state_file)
        finally:
            if staged_file.exists():
                try:
                    staged_file.unlink(missing_ok=True)
                except OSError:
                    pass

        state_sha = hashlib.sha256(state_file.read_bytes()).hexdigest()
        browser_profile = profile_path / "browser_profile"
        if browser_profile.is_dir():
            # Mark browser_profile rev as stale so next runner seed purges old SQLite cookies before re-importing.
            try:
                rev_path = browser_profile / STATE_SYNC_REV_FILE
                rev_path.write_text(f"stale:{state_sha}\n", encoding="utf-8")
                _chmod_private(rev_path)
            except OSError:
                pass
            for marker_name in (".sau_cookie_migrated.json", ".sau_chrome_cookie_sync_v2"):
                try:
                    (browser_profile / marker_name).unlink(missing_ok=True)
                except OSError:
                    pass

    synced_keys = sorted(
        {
            canonical_cookie_key(str(ck["name"]), str(ck["domain"]), str(ck.get("path") or "/"))
            for ck in merged_cookies
            if isinstance(ck, dict)
            and _cookie_domain_matches(str(ck.get("domain") or ""), allowed)
        }
    )

    return {
        "ok": True,
        "supported": True,
        "state_sha256": state_sha,
        "synced_keys": synced_keys,
        "stats": {**stats, "dropped_invalid": dropped_invalid, "total": len(merged_cookies)},
        "message": (
            f"已同步登录态（新增 {stats['added']} · 更新 {stats['updated']} · 移除 {stats['removed']}）"
        ),
    }
