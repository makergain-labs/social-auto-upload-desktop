"""Control plane service coordinating SQLite WAL, state machine, and account profiles."""

from __future__ import annotations

import calendar
import hashlib
import importlib.util
import json
import logging
import os
import platform as py_platform
import re
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sadou import __version__
from sadou.browser import (
    ProfileLockError,
    acquire_profile_lock,
    create_unique_account_profile_dir,
    ensure_account_profile_dir,
    estimate_browser_profile_cache_bytes,
    profile_dir_identity_key,
    prune_browser_profile_caches,
    prune_stale_ephemeral_chrome_caches,
    validate_account_id,
)
from sadou.ai_optimizer import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    mask_api_key,
    normalize_chat_completions_url,
    optimize_platform_rules,
    optimize_publish_with_ai,
    test_openai_compatible_provider,
)
from sadou.config import Settings, write_secure_file
from sadou.db import Database, _SAFE_PROFILE_KEY_RE, _extract_safe_profile_key
from sadou.logging_store import (
    default_retention_days,
    parse_upstream_log_line,
    redact_secrets,
    redact_text,
    strip_ansi,
)

JSON_SCHEMA_VERSION = 1
logger = logging.getLogger("sadou.service")
_APP_KV_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_APP_KV_MAX_BYTES = 2 * 1024 * 1024


def _stamp_json_v(data: dict[str, Any] | None) -> dict[str, Any]:
    """Attach a forward-compatible schema version marker `_v` without mutating caller dicts."""
    base = dict(data or {})
    raw_v = base.get("_v")
    if isinstance(raw_v, int) and not isinstance(raw_v, bool) and raw_v >= 1:
        return base
    base["_v"] = JSON_SCHEMA_VERSION
    return base
from sadou.policies import (
    BEIJING,
    CONTENT_TYPE_LABELS,
    get_platform_policy,
    mask_proxy_url,
    normalize_proxy_url,
    resolve_cover_bundle_for_platform,
    resolve_cover_for_platform,
    resolve_schedule_strategy,
    resolve_tags_for_platform,
    validate_publish_payload,
)
from sadou.state_machine import (
    CANCELLABLE_STATUSES,
    DuplicateJobError,
    ErrorCode,
    InvalidTransitionError,
    JobStatus,
    NotFoundError,
    compute_idempotency_key,
    validate_transition,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _dedupe_ids(raw_ids: list[str] | None) -> list[str]:
    if not raw_ids:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in raw_ids:
        clean = str(item).strip()
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def _row_to_account_group(
    row: sqlite3.Row,
    *,
    accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    excluded_raw = row["excluded_platforms_json"] if "excluded_platforms_json" in row.keys() else "[]"
    members = accounts or []
    return {
        "id": row["id"],
        "name": row["name"],
        "default_tags": json.loads(row["default_tags_json"]),
        "default_ai_declaration": bool(row["default_ai_declaration"]),
        "excluded_platforms": json.loads(excluded_raw or "[]"),
        "account_ids": [m["id"] for m in members],
        "accounts": members,
        "created_at": row["created_at"],
    }


def _cookie_domain_matches(domain: str, allowed_suffixes: tuple[str, ...]) -> bool:
    clean = (domain or "").strip().lower().lstrip(".")
    if not clean:
        return False
    return any(clean == s or clean.endswith("." + s) for s in allowed_suffixes)


_PLATFORM_COOKIE_DOMAINS: dict[str, tuple[str, ...]] = {
    "douyin": ("douyin.com",),
    "tiktok": ("tiktok.com",),
    "tencent": ("weixin.qq.com", "qq.com"),
    "kuaishou": ("kuaishou.com",),
    "xiaohongshu": ("xiaohongshu.com",),
    "weibo": ("weibo.com", "weibo.cn"),
    "zhihu": ("zhihu.com",),
    "toutiao": ("toutiao.com",),
    "baijiahao": ("baidu.com",),
    "dayu": ("dayu.com", "uc.cn"),
    "wechat": ("weixin.qq.com",),
    "alipay": ("alipay.com",),
    "hupu": ("hupu.com",),
    "xueqiu": ("xueqiu.com",),
    "iqiyi": ("iqiyi.com",),
    "xiaoyuzhou": ("xiaoyuzhoufm.com",),
    "instagram": ("instagram.com",),
    "facebook": ("facebook.com",),
    "facebook-page": ("facebook.com",),
    "threads": ("threads.net", "threads.com", "instagram.com"),
}


def _extract_identity_from_profile(platform: str, profile_dir: Path) -> dict[str, str | None]:
    """Best-effort local-only identity extraction scoped strictly to platform and live state hash."""
    plat = (platform or "").strip().lower()
    uid: str | None = None
    nickname: str | None = None
    avatar_url: str | None = None
    uid_keys = ("dedeuserid", "uid", "userid", "user_id", "uin", "id_str", "sec_uid", "finderusername")
    nick_keys = ("nickname", "nick_name", "screen_name", "username", "user_name", "uname", "channelname", "display_name")
    avatar_keys = ("avatar", "avatarurl", "avatar_url", "headimgurl", "face", "photo_url", "profile_image_url")

    state_file = profile_dir / "storage_state.json"
    if plat == "bilibili":
        cred_file = profile_dir / "biliup_cookies.json"
    elif plat == "x":
        cred_file = profile_dir / "x_credentials.json"
    else:
        cred_file = state_file
    state_sha: str | None = None
    if cred_file.is_file():
        try:
            state_sha = hashlib.sha256(cred_file.read_bytes()).hexdigest()
        except OSError:
            state_sha = None

    # 0. Authoritative verified identity snapshot written by verify_clean_login.
    snap_uid: str | None = None
    snap_nick: str | None = None
    snap_avatar: str | None = None
    verified_file = profile_dir / ".sau_verified_identity.json"
    if verified_file.is_file():
        try:
            vraw = json.loads(verified_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(vraw, dict) and str(vraw.get("platform") or "").strip().lower() == plat:
                bound_sha = str(vraw.get("storage_state_sha256") or "").strip()
                # Reject unbound legacy snapshots and snapshots whose live storage_state hash changed.
                if bound_sha and state_sha and bound_sha == state_sha:
                    vuid = str(vraw.get("platform_uid") or "").strip()
                    vnick = str(vraw.get("platform_nickname") or "").strip()
                    vava = str(vraw.get("platform_avatar_url") or "").strip()
                    if vuid:
                        snap_uid = vuid
                    if vnick:
                        snap_nick = vnick
                    if vava:
                        snap_avatar = vava
        except Exception:
            pass

    if plat in {"youtube", "facebook-page"}:
        # Prefer official YouTube Data API v3 cached channel identity when configured.
        if plat == "youtube":
            yt_file = profile_dir / "youtube_api_credentials.json"
            if yt_file.is_file():
                try:
                    raw = json.loads(yt_file.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(raw, dict):
                        cid = str(raw.get("channel_id") or "").strip()
                        ctitle = str(raw.get("channel_title") or "").strip()
                        cava = str(raw.get("avatar_url") or "").strip()
                        if cid:
                            return {
                                "platform_uid": f"yt_channel:{cid}",
                                "platform_nickname": ctitle or None,
                                "platform_avatar_url": (
                                    cava if cava.startswith(("http://", "https://")) and len(cava) <= 2048 else None
                                ),
                            }
                except Exception:
                    pass
        # Never fall back to generic Google/Meta cookies for channel/page publishing targets.
        return {
            "platform_uid": snap_uid,
            "platform_nickname": snap_nick,
            "platform_avatar_url": snap_avatar,
        }

    def _walk(obj: Any, depth: int = 0) -> None:
        nonlocal uid, nickname, avatar_url
        if depth > 4:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                if isinstance(v, (str, int)) and not isinstance(v, bool):
                    sv = str(v).strip()
                    if not sv or len(sv) > 256:
                        continue
                    if uid is None and kl in uid_keys and kl != "id":
                        uid = sv
                    elif nickname is None and kl in nick_keys and not sv.startswith("http"):
                        nickname = sv
                    elif avatar_url is None and kl in avatar_keys and sv.startswith(("http://", "https://")):
                        avatar_url = sv
                elif isinstance(v, (dict, list)):
                    _walk(v, depth + 1)
                elif isinstance(v, str) and v.startswith(("{", "[")) and len(v) < 65536:
                    try:
                        parsed = json.loads(v)
                    except ValueError:
                        continue
                    _walk(parsed, depth + 1)
        elif isinstance(obj, list):
            for item in obj[:25]:
                _walk(item, depth + 1)

    # 1. biliup_cookies.json
    if plat == "bilibili":
        bili_file = profile_dir / "biliup_cookies.json"
        if bili_file.is_file():
            try:
                raw = json.loads(bili_file.read_text(encoding="utf-8", errors="replace"))
                cookies_info = raw.get("cookie_info", {}).get("cookies", []) if isinstance(raw, dict) else []
                for ck in cookies_info:
                    if isinstance(ck, dict) and str(ck.get("name", "")).lower() == "dedeuserid":
                        val = str(ck.get("value") or "").strip()
                        if val:
                            uid = val
                _walk(raw)
            except Exception:
                pass
        return {
            "platform_uid": uid or snap_uid,
            "platform_nickname": snap_nick or nickname,
            "platform_avatar_url": snap_avatar or avatar_url,
        }

    # 2. x_credentials.json
    if plat == "x":
        x_file = profile_dir / "x_credentials.json"
        if x_file.is_file():
            try:
                raw = json.loads(x_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, dict):
                    if uid is None and str(raw.get("user_id") or "").strip():
                        uid = str(raw["user_id"]).strip()
                    if nickname is None and str(raw.get("username") or "").strip():
                        uname = str(raw["username"]).strip().lstrip("@")
                        nickname = f"@{uname}"
                    if avatar_url is None:
                        raw_ava = str(raw.get("avatar_url") or raw.get("profile_image_url") or "").strip()
                        if raw_ava.startswith(("http://", "https://")) and len(raw_ava) <= 2048:
                            avatar_url = raw_ava
            except Exception:
                pass
        return {
            "platform_uid": uid or snap_uid,
            "platform_nickname": snap_nick or nickname,
            "platform_avatar_url": snap_avatar or avatar_url,
        }

    # 2b. threads_api_credentials.json (official Threads API identity takes priority when present)
    if plat == "threads":
        th_file = profile_dir / "threads_api_credentials.json"
        if th_file.is_file():
            try:
                raw = json.loads(th_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, dict):
                    th_uid = str(raw.get("user_id") or "").strip()
                    th_uname = str(raw.get("username") or "").strip().lstrip("@")
                    th_name = str(raw.get("name") or "").strip()
                    th_ava = str(raw.get("avatar_url") or "").strip()
                    if th_uid or th_uname:
                        return {
                            "platform_uid": th_uid or (f"threads:{th_uname.lower()}" if th_uname else None),
                            "platform_nickname": (f"@{th_uname}" if th_uname else (th_name or None)),
                            "platform_avatar_url": (
                                th_ava if th_ava.startswith(("http://", "https://")) and len(th_ava) <= 2048 else None
                            ),
                        }
            except Exception:
                pass

    # 3. storage_state.json (live cookies strictly domain-scoped per platform)
    allowed_domains = _PLATFORM_COOKIE_DOMAINS.get(plat)
    preferred_uid: str | None = None
    fallback_uid: str | None = None
    threads_ids: set[str] = set()
    ig_ids: set[str] = set()
    threads_conflict = False
    if state_file.is_file():
        try:
            raw = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, dict):
                for ck in raw.get("cookies") or []:
                    if not isinstance(ck, dict):
                        continue
                    name = str(ck.get("name") or "").strip().lower()
                    val = str(ck.get("value") or "").strip()
                    domain = str(ck.get("domain") or "")
                    if not val:
                        continue
                    if allowed_domains is not None and not _cookie_domain_matches(domain, allowed_domains):
                        continue
                    if plat == "instagram":
                        if name == "ds_user_id":
                            preferred_uid = preferred_uid or val
                        continue
                    if plat == "facebook":
                        if name == "c_user":
                            preferred_uid = preferred_uid or val
                        continue
                    if plat == "threads":
                        if name == "ds_user_id":
                            if _cookie_domain_matches(domain, ("threads.net", "threads.com")):
                                threads_ids.add(val)
                            elif _cookie_domain_matches(domain, ("instagram.com",)):
                                ig_ids.add(val)
                        continue
                    if plat in {"douyin", "tiktok"} and name == "uid_tt":
                        preferred_uid = preferred_uid or val
                    elif fallback_uid is None and name in ("dedeuserid", "uid", "uid_tt", "userid", "user_id"):
                        fallback_uid = val
                    elif nickname is None and name in ("nickname", "uname", "screen_name"):
                        nickname = val
                if plat == "threads":
                    if len(threads_ids) > 1 or (threads_ids and ig_ids and threads_ids != ig_ids):
                        threads_conflict = True
                        uid = None
                    elif len(threads_ids) == 1:
                        uid = next(iter(threads_ids))
                    else:
                        uid = None
                else:
                    uid = preferred_uid or fallback_uid
                if plat not in {"instagram", "facebook", "threads"} and allowed_domains is not None:
                    for origin in raw.get("origins") or []:
                        if not isinstance(origin, dict):
                            continue
                        origin_url = str(origin.get("origin") or "")
                        try:
                            origin_host = (urlsplit(origin_url).hostname or "").lower()
                        except ValueError:
                            origin_host = ""
                        if origin_host and not _cookie_domain_matches(origin_host, allowed_domains):
                            continue
                        for entry in origin.get("localStorage") or []:
                            if not isinstance(entry, dict):
                                continue
                            val = entry.get("value")
                            key = str(entry.get("name") or "").lower()
                            if isinstance(val, str):
                                if val.startswith(("{", "[")) and len(val) < 131072:
                                    try:
                                        _walk(json.loads(val))
                                    except ValueError:
                                        pass
                                elif uid is None and key in uid_keys and val.strip():
                                    uid = val.strip()[:128]
                                elif nickname is None and key in nick_keys and val.strip() and not val.startswith("http"):
                                    nickname = val.strip()[:128]
        except Exception:
            pass

    # For Threads, reject conflicting cross-domain cookies instead of falling back to cached snapshot.
    if plat == "threads" and threads_conflict:
        return {"platform_uid": None, "platform_nickname": None, "platform_avatar_url": None}

    final_uid = uid or snap_uid
    final_nick = snap_nick or nickname
    final_avatar = snap_avatar or avatar_url

    return {
        "platform_uid": final_uid,
        "platform_nickname": final_nick,
        "platform_avatar_url": final_avatar,
    }


def _is_placeholder_display_name(platform: str, display_name: str | None) -> bool:
    """Return True when display_name is empty or a generic '<platform>账号' placeholder."""
    raw = re.sub(r"\s+", " ", str(display_name or "")).strip()
    if not raw:
        return True
    plat_key = str(platform or "").strip().lower()
    plat_label = str(get_platform_policy(plat_key).label or "").strip().lower()
    prefixes: set[str] = set()
    for base in (plat_key, plat_label):
        if base:
            prefixes.add(base)
            compact = re.sub(r"\s+", "", base)
            if compact:
                prefixes.add(compact)
    for prefix in prefixes:
        pattern = rf"^{re.escape(prefix)}(?:\s*账号|\s+account)(?:\s*#?\d+)?$"
        if re.match(pattern, raw, flags=re.IGNORECASE):
            return True
    return False


def _resolve_synced_display_name(
    platform: str,
    current_name: str | None,
    existing_nick: str | None,
    next_nick: str | None,
) -> str:
    """Promote verified platform nickname to display_name when current name is a placeholder or tracks the old nickname."""
    cur = str(current_name or "").strip()
    clean_next = str(next_nick or "").strip()
    clean_prev = str(existing_nick or "").strip()
    if (
        clean_next
        and not _is_placeholder_display_name(platform, clean_next)
        and (_is_placeholder_display_name(platform, cur) or (clean_prev and cur == clean_prev))
    ):
        return clean_next
    return cur


def _inspect_account_auth_modes(platform: str, profile_dir_str: str) -> tuple[bool, bool, str | None]:
    plat = (platform or "").strip().lower()
    pdir = Path(profile_dir_str).expanduser()
    api_ok = False
    browser_ok = False
    if plat == "youtube":
        yt_file = pdir / "youtube_api_credentials.json"
        if yt_file.is_file():
            try:
                raw = json.loads(yt_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    api_ok = bool(
                        str(raw.get("access_token") or "").strip()
                        or (
                            str(raw.get("refresh_token") or "").strip()
                            and str(raw.get("client_id") or "").strip()
                            and str(raw.get("client_secret") or "").strip()
                        )
                    )
            except (OSError, ValueError):
                api_ok = False
        browser_ok = (pdir / "storage_state.json").is_file()
    elif plat == "threads":
        th_file = pdir / "threads_api_credentials.json"
        if th_file.is_file():
            try:
                raw = json.loads(th_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    api_ok = bool(str(raw.get("access_token") or "").strip())
            except (OSError, ValueError):
                api_ok = False
        browser_ok = (pdir / "storage_state.json").is_file()
    elif plat == "x":
        x_file = pdir / "x_credentials.json"
        if x_file.is_file():
            try:
                raw = json.loads(x_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    api_ok = bool(
                        str(raw.get("oauth2_access_token") or "").strip()
                        or (
                            str(raw.get("oauth2_refresh_token") or "").strip()
                            and str(raw.get("oauth2_client_id") or "").strip()
                        )
                    )
            except (OSError, ValueError):
                api_ok = False
        browser_ok = False
    elif plat == "bilibili":
        browser_ok = (pdir / "biliup_cookies.json").is_file()
    else:
        browser_ok = (pdir / "storage_state.json").is_file()

    if api_ok and browser_ok:
        mode: str | None = "both"
    elif api_ok:
        mode = "api"
    elif browser_ok:
        mode = "browser"
    else:
        mode = None
    return api_ok, browser_ok, mode


def _row_to_account(
    row: sqlite3.Row,
    *,
    groups: list[dict[str, Any]] | None = None,
    duplicate_uid_account_names: list[str] | None = None,
    resolved_profile_dir: str | None = None,
) -> dict[str, Any]:
    keys = set(row.keys())
    raw_proxy = row["proxy_url"] if "proxy_url" in keys else None
    notes = row["notes"] if "notes" in keys else ""
    raw_key = row["profile_key"] if "profile_key" in keys else None
    joined = groups or []
    eff_profile_dir = resolved_profile_dir or row["profile_dir"]
    api_configured, browser_configured, auth_mode = _inspect_account_auth_modes(
        row["platform"], eff_profile_dir
    )
    return {
        "id": row["id"],
        "platform": row["platform"],
        "display_name": row["display_name"],
        "group_id": row["group_id"],
        "group_ids": [g["id"] for g in joined],
        "groups": joined,
        "profile_dir": eff_profile_dir,
        "profile_key": raw_key or _extract_safe_profile_key(row["profile_dir"]),
        "health_status": row["health_status"],
        "has_proxy": bool(raw_proxy),
        "proxy_url_masked": mask_proxy_url(raw_proxy),
        "notes": notes or "",
        "last_ok_at": row["last_ok_at"],
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"],
        "platform_uid": row["platform_uid"] if "platform_uid" in keys else None,
        "platform_nickname": row["platform_nickname"] if "platform_nickname" in keys else None,
        "platform_avatar_url": row["platform_avatar_url"] if "platform_avatar_url" in keys else None,
        "identity_verified_at": row["identity_verified_at"] if "identity_verified_at" in keys else None,
        "identity_source": row["identity_source"] if "identity_source" in keys else None,
        "duplicate_uid_account_names": list(duplicate_uid_account_names or []),
        "api_configured": api_configured,
        "browser_configured": browser_configured,
        "auth_mode": auth_mode,
    }


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    payload = json.loads(row["payload_json"])
    return {
        "id": row["id"],
        "batch_id": row["batch_id"],
        "account_id": row["account_id"],
        "platform": row["platform"],
        "payload": payload,
        "status": row["status"],
        "paused": bool(row["paused"]) if "paused" in keys else False,
        "attention_dismissed": bool(payload.get("attention_dismissed", False)),
        "attention_dismissed_at": payload.get("attention_dismissed_at"),
        "idempotency_key": row["idempotency_key"],
        "work_id": row["work_id"],
        "work_url": row["work_url"],
        "error_code": row["error_code"],
        "error_detail": row["error_detail"],
        "clicked_publish": bool(row["clicked_publish"]),
        "lease_until": row["lease_until"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_batch(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    media_raw = row["media_paths_json"] if "media_paths_json" in keys else "[]"
    groups_raw = row["group_ids_json"] if "group_ids_json" in keys else "[]"
    snapshot_raw = row["composer_snapshot_json"] if "composer_snapshot_json" in keys else "{}"
    try:
        snapshot = json.loads(snapshot_raw or "{}")
        if not isinstance(snapshot, dict):
            snapshot = {}
    except ValueError:
        snapshot = {}
    return {
        "id": row["id"],
        "title_hint": row["title_hint"],
        "content_type": row["content_type"] if "content_type" in keys else "video",
        "video_path": row["video_path"],
        "video_sha256": row["video_sha256"],
        "media_paths": json.loads(media_raw or "[]"),
        "content_body": row["content_body"] if "content_body" in keys else "",
        "article_theme": row["article_theme"] if "article_theme" in keys else "modern",
        "group_ids": json.loads(groups_raw or "[]"),
        "cover_map": json.loads(row["cover_map_json"]),
        "scheduled_at": row["scheduled_at"],
        "ai_declaration": bool(row["ai_declaration"]),
        "composer_snapshot": snapshot,
        "created_at": row["created_at"],
    }


VALID_PUBLISH_MODES: frozenset[str] = frozenset({"automatic", "scheduled", "manual"})


def _parse_and_validate_schedule(
    raw: str | None,
    *,
    require_future: bool = True,
    now: datetime | None = None,
) -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("定时发布必须填写有效的 ISO-8601 计划时间")
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("定时发布时间格式无效，请使用 ISO-8601 格式（含时区）") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    if require_future:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        if dt_utc <= current.astimezone(timezone.utc):
            raise ValueError("定时发布时间必须晚于当前时间")
    return dt_utc


def _row_to_log(row: sqlite3.Row) -> dict[str, Any]:
    level, message = parse_upstream_log_line(
        str(row["message"] or ""),
        default_level=str(row["level"] or "info"),
    )
    return {
        "id": row["id"],
        "job_id": row["job_id"],
        "ts": row["ts"],
        "level": level,
        "message": message,
    }


def _row_to_system_log(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "ts": row["ts"],
        "level": row["level"],
        "category": row["category"],
        "action": row["action"],
        "platform": row["platform"],
        "account_id": row["account_id"],
        "job_id": row["job_id"],
        "error_code": row["error_code"],
        "message": strip_ansi(row["message"]),
        "detail": strip_ansi(row["detail"]),
    }


def _is_job_dry_run(job: dict[str, Any]) -> bool:
    payload = job.get("payload") or {}
    if bool(payload.get("dry_run", False)):
        return True
    work_id = str(job.get("work_id") or "")
    if work_id.startswith("dryrun_"):
        return True
    work_url = str(job.get("work_url") or "")
    if "dry-run.sadou.local" in work_url or "dry-run.sau-desktop.local" in work_url:
        return True
    return False


_ACTIVE_BATCH_STATUSES = frozenset({"draft", "validating", "queued", "running", "waiting_human"})


def _is_job_unconfirmed(job: dict[str, Any]) -> bool:
    return (
        job.get("status") == JobStatus.SUCCESS.value
        and str((job.get("payload") or {}).get("verification_status") or "").strip().lower() == "unconfirmed"
    )


def _is_job_attention_dismissed(job: dict[str, Any]) -> bool:
    return bool(job.get("attention_dismissed") or (job.get("payload") or {}).get("attention_dismissed", False))


def _is_job_dismissible_attention(job: dict[str, Any]) -> bool:
    return (
        (not _is_job_dry_run(job))
        and (not _is_job_attention_dismissed(job))
        and (
            job.get("status") in (JobStatus.FAILED.value, JobStatus.UNKNOWN.value)
            or _is_job_unconfirmed(job)
        )
    )


def _is_job_attention(job: dict[str, Any]) -> bool:
    return (
        (not _is_job_dry_run(job))
        and (not _is_job_attention_dismissed(job))
        and (
            job.get("status") in (JobStatus.FAILED.value, JobStatus.WAITING_HUMAN.value, JobStatus.UNKNOWN.value)
            or _is_job_unconfirmed(job)
        )
    )


def _clear_attention_dismissed(payload: dict[str, Any]) -> bool:
    changed = False
    for key in ("attention_dismissed", "attention_dismissed_at", "attention_dismissed_reason"):
        if payload.pop(key, None) is not None:
            changed = True
    return changed


def _parse_iso_utc_safe(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = str(raw).strip().replace("Z", "+00:00")
    if not normalized:
        return None
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def find_missing_batch_media(
    batch: dict[str, Any],
    job_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Return deduplicated local media file paths referenced by a batch/job that no longer exist."""
    candidates: list[str] = []
    ct = str(batch.get("content_type") or "video").strip().lower()
    if ct in {"video", "audio"}:
        vp = str(batch.get("video_path") or "").strip()
        if vp:
            candidates.append(vp)
    elif ct == "image_note":
        raw_mp = batch.get("media_paths")
        if isinstance(raw_mp, list):
            for mp in raw_mp:
                if isinstance(mp, str) and mp.strip():
                    candidates.append(mp.strip())

    cover_map = batch.get("cover_map")
    if isinstance(cover_map, dict):
        for v in cover_map.values():
            if isinstance(v, str) and v.strip():
                candidates.append(v.strip())
            elif isinstance(v, dict):
                for sub in v.values():
                    if isinstance(sub, str) and sub.strip():
                        candidates.append(sub.strip())

    payload = job_payload or {}
    cov = payload.get("cover_path")
    if isinstance(cov, str) and cov.strip():
        candidates.append(cov.strip())
    raw_assets = payload.get("article_assets")
    if isinstance(raw_assets, list):
        for asset in raw_assets:
            if isinstance(asset, str) and asset.strip():
                candidates.append(asset.strip())
            elif isinstance(asset, dict):
                ap = asset.get("path")
                if isinstance(ap, str) and ap.strip():
                    candidates.append(ap.strip())

    missing: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        if raw in seen:
            continue
        seen.add(raw)
        try:
            if not Path(raw).expanduser().is_file():
                missing.append(raw)
        except OSError:
            missing.append(raw)
    return missing


def _is_draft_payload(payload: dict[str, Any]) -> bool:
    """Return True if a job payload represents a platform draft upload (save_draft or manual mode)."""
    if bool(payload.get("save_draft", False)):
        return True
    return str(payload.get("publish_mode") or "").strip().lower() == "manual"


def resolve_job_scheduled_at(
    payload: dict[str, Any],
    batch_scheduled_at: str | None = None,
) -> str | None:
    """Resolve effective scheduled_at, honoring explicit per-job schedule clearing."""
    if payload.get("schedule_cleared"):
        return None
    per_job = payload.get("scheduled_at")
    if per_job is not None and str(per_job).strip():
        return str(per_job).strip()
    if batch_scheduled_at is not None and str(batch_scheduled_at).strip():
        return str(batch_scheduled_at).strip()
    return None


def effective_publish_mode(payload: dict[str, Any], batch_scheduled_at: str | None = None) -> str:
    """Infer effective publish_mode consistently across create, scheduler, analytics, and calendar."""
    raw_mode = payload.get("publish_mode")
    if raw_mode is not None and str(raw_mode).strip():
        return str(raw_mode).strip().lower()
    due_raw = resolve_job_scheduled_at(payload, batch_scheduled_at)
    return "scheduled" if due_raw is not None else "automatic"


_effective_publish_mode = effective_publish_mode


def _canonical_utc_iso(raw: str, *, truncate_minute: bool = False) -> str:
    """Normalize ISO-8601 timestamps to a canonical UTC string so +08:00 and Z match."""
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        if truncate_minute:
            dt = dt.replace(second=0, microsecond=0)
        return dt.isoformat()
    except ValueError:
        return text


_INTERNAL_IDEMPOTENCY_KEYS = frozenset(
    {
        "_v",
        "attention_dismissed",
        "attention_dismissed_at",
        "attention_dismissed_reason",
        "draft_publishing_in_progress",
        "draft_publish_attempt_id",
        "draft_publish_committed",
        "draft_publish_uncertain",
        "draft_published",
        "draft_published_at",
        "origin_save_draft",
        "published_at",
        "schedule_cleared",
    }
)
_OPTIONAL_EMPTY_STR_KEYS = frozenset(
    {
        "cover_path",
        "category",
        "originality",
        "creation_statement",
        "repost_source",
        "channel_name",
        "short_title",
        "description",
        "article_author",
        "cover_index",
    }
)
_DEFAULT_FALSE_KEYS = frozenset(
    {
        "dry_run",
        "save_draft",
        "paid_promotion",
        "ai_declaration",
        "allow_high_risk_auto_publish",
    }
)


def _canonical_idempotency_payload(
    payload: dict[str, Any],
    *,
    platform: str,
    batch_scheduled_at: str | None = None,
) -> dict[str, Any]:
    """Normalize equivalent optional/default fields so old/new composer & batch keys match."""
    canonical: dict[str, Any] = {}
    for key, val in payload.items():
        if key in _INTERNAL_IDEMPOTENCY_KEYS or val is None:
            continue
        if key in _OPTIONAL_EMPTY_STR_KEYS and isinstance(val, str) and not val.strip():
            continue
        if key in ("tags", "article_assets") and isinstance(val, list) and len(val) == 0:
            continue
        if key == "content_type" and isinstance(val, str) and val.strip().lower() == "video":
            continue
        if key in _DEFAULT_FALSE_KEYS and val is False:
            continue
        canonical[key] = val

    eff_mode = _effective_publish_mode(payload, batch_scheduled_at)
    eff_sched = resolve_job_scheduled_at(payload, batch_scheduled_at)
    if _is_draft_payload(payload):
        # Unify manual-mode drafts and automatic+save_draft=true drafts under one identity.
        canonical["publish_mode"] = "manual"
        canonical["save_draft"] = True
        canonical.pop("scheduled_at", None)
        canonical.pop("schedule_strategy", None)
    elif eff_mode == "scheduled":
        canonical["publish_mode"] = "scheduled"
        if eff_sched is not None:
            # Truncate to minute precision because upstream native scheduling accepts HH:MM only.
            canonical["scheduled_at"] = _canonical_utc_iso(eff_sched, truncate_minute=True)
        # Keep execution strategy out of publication identity so local vs platform cannot duplicate.
        canonical.pop("schedule_strategy", None)
    else:
        canonical["publish_mode"] = "automatic"
        canonical.pop("scheduled_at", None)
        canonical.pop("schedule_strategy", None)
    return canonical


def _public_idempotency_payload_from_draft(
    payload: dict[str, Any],
    *,
    platform: str,
) -> dict[str, Any]:
    """Build the equivalent public immediate-publish canonical payload for a draft job."""
    pub_payload = {k: v for k, v in payload.items() if k not in _INTERNAL_IDEMPOTENCY_KEYS}
    pub_payload.pop("save_draft", None)
    pub_payload["publish_mode"] = "automatic"
    return _canonical_idempotency_payload(pub_payload, platform=platform, batch_scheduled_at=None)


def _find_duplicate_active_job(
    conn: sqlite3.Connection,
    *,
    video_sha256: str,
    account_id: str,
    platform: str,
    canonical_key: str,
    extra_keys: tuple[str, ...] = (),
    exclude_job_id: str | None = None,
) -> sqlite3.Row | None:
    """Detect active duplicate jobs across both indexed keys and canonicalized legacy payloads."""
    lookup_keys = tuple(dict.fromkeys((canonical_key, *extra_keys)))
    placeholders = ", ".join("?" for _ in lookup_keys)
    params: list[Any] = [*lookup_keys]
    sql = f"""
        SELECT id, status FROM publish_jobs
        WHERE idempotency_key IN ({placeholders})
          AND status NOT IN ('failed', 'cancelled')
    """
    if exclude_job_id is not None:
        sql += " AND id != ?"
        params.append(exclude_job_id)
    sql += " LIMIT 1"
    direct = conn.execute(sql, tuple(params)).fetchone()
    if direct is not None:
        return direct

    peer_sql = """
        SELECT j.id, j.status, j.payload_json, b.scheduled_at AS batch_scheduled_at
        FROM publish_jobs j
        JOIN publish_batches b ON b.id = j.batch_id
        WHERE j.account_id = ?
          AND j.platform = ?
          AND b.video_sha256 = ?
          AND j.status NOT IN ('failed', 'cancelled')
    """
    peer_params: list[Any] = [account_id, platform, video_sha256]
    if exclude_job_id is not None:
        peer_sql += " AND j.id != ?"
        peer_params.append(exclude_job_id)
    for peer in conn.execute(peer_sql, tuple(peer_params)).fetchall():
        try:
            peer_payload = json.loads(peer["payload_json"] or "{}")
            if not isinstance(peer_payload, dict):
                continue
        except ValueError:
            continue
        peer_canon = _canonical_idempotency_payload(
            peer_payload,
            platform=platform,
            batch_scheduled_at=peer["batch_scheduled_at"],
        )
        peer_key = compute_idempotency_key(video_sha256, account_id, platform, peer_canon)
        if peer_key == canonical_key:
            return peer
        if (
            peer_payload.get("draft_publishing_in_progress")
            or peer_payload.get("draft_publish_uncertain")
            or peer_payload.get("draft_publish_committed")
            or peer_payload.get("draft_published")
        ):
            peer_pub_canon = _public_idempotency_payload_from_draft(peer_payload, platform=platform)
            peer_pub_key = compute_idempotency_key(video_sha256, account_id, platform, peer_pub_canon)
            if peer_pub_key == canonical_key:
                return peer
    return None


def _row_to_template(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "content_type": row["content_type"],
        "group_ids": json.loads(row["group_ids_json"] or "[]"),
        "account_ids": json.loads(row["account_ids_json"] or "[]"),
        "category": row["category"] or "",
        "tags": json.loads(row["tags_json"] or "[]"),
        "description_suffix": row["description_suffix"] or "",
        "originality": row["originality"] or "",
        "creation_statement": row["creation_statement"] or "",
        "default_publish_mode": row["default_publish_mode"] or "immediate",
        "default_schedule_time": row["default_schedule_time"] or "18:00",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_local_draft(row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(row["data_json"] or "{}")
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "content_type": row["content_type"] or "video",
        "data": data,
        "is_autosave": bool(row["is_autosave"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_ai_provider(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "base_url": row["base_url"],
        "model": row["model"],
        "keychain_ref": row["keychain_ref"],
        "enabled": bool(row["enabled"]),
    }


class ControlPlaneService:
    """Single source of truth for accounts, batches, jobs, logs, and recovery."""

    def __init__(self, db: Database, profiles_dir: Path) -> None:
        self.db = db
        self.profiles_dir = Path(profiles_dir)

    def resolve_account_profile_dir(self, row: sqlite3.Row | dict[str, Any]) -> Path:
        """Resolve an account profile directory portably via `profile_key` with legacy fallback."""
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        raw_dir = str(row["profile_dir"] or "").strip() if "profile_dir" in keys else ""
        raw_key = str(row["profile_key"] or "").strip() if "profile_key" in keys and row["profile_key"] else ""
        root_resolved = self.profiles_dir.resolve()

        key_candidate: Path | None = None
        if raw_key and raw_key not in {".", ".."} and _SAFE_PROFILE_KEY_RE.fullmatch(raw_key):
            cand = (root_resolved / raw_key).resolve()
            if cand.parent == root_resolved:
                key_candidate = cand

        if raw_dir:
            try:
                stored_path = Path(raw_dir).expanduser()
                if stored_path.is_dir():
                    return stored_path
            except OSError:
                pass

        if key_candidate is not None and key_candidate.is_dir():
            return key_candidate

        if raw_dir:
            leaf = _extract_safe_profile_key(raw_dir)
            if leaf:
                leaf_cand = (root_resolved / leaf).resolve()
                if leaf_cand.parent == root_resolved and leaf_cand.is_dir():
                    return leaf_cand

        if key_candidate is not None:
            return key_candidate
        return Path(raw_dir).expanduser()

    def reconcile_moved_profiles(self) -> int:
        """Update stored `profile_dir`/`profile_key` when the data directory has moved across paths or machines."""
        now = _utc_now()
        updated = 0
        root_resolved = self.profiles_dir.resolve()
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT id, profile_dir, profile_key FROM accounts").fetchall()
            for row in rows:
                old_dir = str(row["profile_dir"] or "").strip()
                old_key = str(row["profile_key"] or "").strip()
                resolved = self.resolve_account_profile_dir(row)
                try:
                    resolved_abs = resolved.resolve()
                except OSError:
                    resolved_abs = resolved
                new_key = old_key
                if not new_key:
                    if resolved_abs.parent == root_resolved and _SAFE_PROFILE_KEY_RE.fullmatch(resolved_abs.name):
                        new_key = resolved_abs.name
                    else:
                        new_key = _extract_safe_profile_key(old_dir) or ""
                old_exists = False
                if old_dir:
                    try:
                        old_exists = Path(old_dir).expanduser().is_dir()
                    except OSError:
                        old_exists = False
                new_dir = str(resolved_abs) if (not old_exists and resolved_abs.is_dir()) else old_dir
                if new_dir != old_dir or (new_key and new_key != old_key):
                    conn.execute(
                        "UPDATE accounts SET profile_dir = ?, profile_key = ? WHERE id = ?",
                        (new_dir, new_key or None, row["id"]),
                    )
                    updated += 1
            if updated > 0:
                conn.execute(
                    """
                    INSERT INTO system_logs (ts, level, category, action, message, detail)
                    VALUES (?, 'info', 'system', 'reconcile_moved_profiles', ?, ?)
                    """,
                    (
                        now,
                        f"已自动修复 {updated} 个账号的相对 Profile 目录路径",
                        json.dumps({"updated_accounts": updated, "profiles_dir": str(root_resolved)}, ensure_ascii=False),
                    ),
                )
        return updated

    def _append_log(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        level: str,
        message: str,
        ts: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
            (job_id, ts or _utc_now(), level, strip_ansi(message)),
        )

    def _fetch_job_row(self, conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return row

    # ------------------------------------------------------------------
    # Crash recovery
    # ------------------------------------------------------------------
    def recover_stale_jobs(self) -> dict[str, int]:
        """Recover orphaned running/waiting_human jobs on daemon startup.

        - All `running` jobs become `unknown` (never blindly queued or failed).
        - `waiting_human` jobs become `unknown` if clicked_publish=1, else `failed(auth_required)`.
        """
        now = _utc_now()
        running_to_unknown = 0
        waiting_human_to_unknown = 0
        waiting_human_to_failed = 0

        with self.db.transaction() as conn:
            running_rows = conn.execute(
                "SELECT id FROM publish_jobs WHERE status = ?",
                (JobStatus.RUNNING.value,),
            ).fetchall()
            for row in running_rows:
                job_id = row["id"]
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        lease_until = NULL,
                        error_detail = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.UNKNOWN.value,
                        "Daemon restarted while job was running; manual verification required before retrying",
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    "Recovered stale running job as unknown after daemon restart",
                    ts=now,
                )
                running_to_unknown += 1

            waiting_rows = conn.execute(
                "SELECT id, clicked_publish FROM publish_jobs WHERE status = ?",
                (JobStatus.WAITING_HUMAN.value,),
            ).fetchall()
            for row in waiting_rows:
                job_id = row["id"]
                if row["clicked_publish"]:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            lease_until = NULL,
                            error_detail = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.UNKNOWN.value,
                            "Daemon restarted while waiting for human verification after commit point; manual verification required",
                            now,
                            job_id,
                        ),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        "Recovered stale waiting_human job (post-commit) as unknown after daemon restart",
                        ts=now,
                    )
                    waiting_human_to_unknown += 1
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = ?,
                            error_detail = ?,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            ErrorCode.AUTH_REQUIRED.value,
                            "Daemon restarted while waiting for human verification",
                            now,
                            job_id,
                        ),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        "Recovered stale waiting_human job (pre-commit) as failed:auth_required after daemon restart",
                        ts=now,
                    )
                    waiting_human_to_failed += 1

            # Recover interrupted platform-draft publish attempts conservatively as unknown,
            # because the daemon may have crashed after handoff before persisting the commit event.
            stale_draft_rows = conn.execute(
                "SELECT id, status, clicked_publish, payload_json FROM publish_jobs WHERE payload_json LIKE '%draft_publishing_in_progress%'"
            ).fetchall()
            for row in stale_draft_rows:
                job_id = row["id"]
                payload = json.loads(row["payload_json"] or "{}")
                if not payload.pop("draft_publishing_in_progress", None):
                    continue
                payload.pop("draft_publish_committed", None)
                payload.pop("draft_publish_attempt_id", None)
                payload["draft_publish_uncertain"] = True
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        payload_json = ?,
                        error_detail = COALESCE(error_detail, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.UNKNOWN.value,
                        json.dumps(payload, sort_keys=True, ensure_ascii=False),
                        "Daemon restarted while publishing platform draft; manual verification required",
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    "Recovered interrupted platform draft publish as unknown after daemon restart",
                    ts=now,
                )

        return {
            "running_to_unknown": running_to_unknown,
            "waiting_human_to_unknown": waiting_human_to_unknown,
            "waiting_human_to_failed": waiting_human_to_failed,
        }

    # ------------------------------------------------------------------
    # Account groups & accounts (many-to-many with legacy group_id sync)
    # ------------------------------------------------------------------
    def _sync_primary_group_id(self, conn: sqlite3.Connection, account_id: str) -> None:
        first_row = conn.execute(
            """
            SELECT m.group_id
            FROM account_group_members m
            JOIN account_groups g ON g.id = m.group_id
            WHERE m.account_id = ?
            ORDER BY m.created_at ASC, m.group_id ASC
            LIMIT 1
            """,
            (account_id,),
        ).fetchone()
        primary = first_row["group_id"] if first_row is not None else None
        conn.execute(
            "UPDATE accounts SET group_id = ? WHERE id = ?",
            (primary, account_id),
        )

    def _enrich_groups(
        self, conn: sqlite3.Connection, group_rows: list[sqlite3.Row]
    ) -> list[dict[str, Any]]:
        if not group_rows:
            return []
        group_ids = [r["id"] for r in group_rows]
        placeholders = ",".join("?" for _ in group_ids)
        member_rows = conn.execute(
            f"""
            SELECT m.group_id, a.id, a.platform, a.display_name, a.health_status,
                   a.platform_nickname, a.platform_avatar_url
            FROM account_group_members m
            JOIN accounts a ON a.id = m.account_id
            WHERE m.group_id IN ({placeholders})
            ORDER BY a.created_at ASC, a.id ASC
            """,
            tuple(group_ids),
        ).fetchall()
        by_group: dict[str, list[dict[str, Any]]] = {}
        for mr in member_rows:
            keys = set(mr.keys())
            nick = mr["platform_nickname"] if "platform_nickname" in keys else None
            avatar_url = mr["platform_avatar_url"] if "platform_avatar_url" in keys else None
            resolved_name = _resolve_synced_display_name(
                str(mr["platform"]),
                mr["display_name"],
                None,
                nick,
            )
            by_group.setdefault(mr["group_id"], []).append(
                {
                    "id": mr["id"],
                    "platform": mr["platform"],
                    "display_name": resolved_name,
                    "health_status": mr["health_status"],
                    "platform_nickname": nick,
                    "platform_avatar_url": avatar_url,
                }
            )
        return [_row_to_account_group(r, accounts=by_group.get(r["id"], [])) for r in group_rows]

    def _enrich_accounts(
        self, conn: sqlite3.Connection, account_rows: list[sqlite3.Row]
    ) -> list[dict[str, Any]]:
        if not account_rows:
            return []
        account_ids = [r["id"] for r in account_rows]
        placeholders = ",".join("?" for _ in account_ids)
        member_rows = conn.execute(
            f"""
            SELECT m.account_id, g.id, g.name
            FROM account_group_members m
            JOIN account_groups g ON g.id = m.group_id
            WHERE m.account_id IN ({placeholders})
            ORDER BY g.created_at ASC, g.id ASC
            """,
            tuple(account_ids),
        ).fetchall()
        by_account: dict[str, list[dict[str, Any]]] = {}
        for mr in member_rows:
            by_account.setdefault(mr["account_id"], []).append(
                {"id": mr["id"], "name": mr["name"]}
            )
        # Detect duplicate platform_uid across accounts on the same platform.
        dup_map: dict[str, list[str]] = {}
        uid_pairs = [
            (str(r["id"]), str(r["platform"]).lower(), str(r["platform_uid"] or "").strip())
            for r in account_rows
            if "platform_uid" in set(r.keys())
        ]
        active_pairs = [(aid, plat, uid) for aid, plat, uid in uid_pairs if uid]
        if active_pairs:
            all_rows = conn.execute(
                "SELECT id, platform, display_name, platform_uid FROM accounts WHERE platform_uid IS NOT NULL AND platform_uid != ''"
            ).fetchall()
            for aid, plat, uid in active_pairs:
                dups = [
                    str(other["display_name"])
                    for other in all_rows
                    if other["id"] != aid
                    and str(other["platform"]).lower() == plat
                    and str(other["platform_uid"] or "").strip() == uid
                ]
                if dups:
                    dup_map[aid] = dups
        return [
            _row_to_account(
                r,
                groups=by_account.get(r["id"], []),
                duplicate_uid_account_names=dup_map.get(r["id"], []),
                resolved_profile_dir=str(self.resolve_account_profile_dir(r)),
            )
            for r in account_rows
        ]

    def _ensure_groups_exist(self, conn: sqlite3.Connection, group_ids: list[str]) -> None:
        for gid in group_ids:
            row = conn.execute("SELECT id FROM account_groups WHERE id = ?", (gid,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {gid}")

    def _ensure_accounts_exist(self, conn: sqlite3.Connection, account_ids: list[str]) -> None:
        for aid in account_ids:
            row = conn.execute("SELECT id FROM accounts WHERE id = ?", (aid,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {aid}")

    def create_account_group(
        self,
        name: str,
        *,
        default_tags: list[str] | None = None,
        default_ai_declaration: bool = False,
        excluded_platforms: list[str] | None = None,
        account_ids: list[str] | None = None,
        group_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Account group name must not be empty")
        gid = group_id or _new_id("grp")
        now = _utc_now()
        tags_json = json.dumps(default_tags or [], ensure_ascii=False)
        effective_excluded = (
            ["xiaohongshu"] if excluded_platforms is None else excluded_platforms
        )
        excl_json = json.dumps(
            [p.strip().lower() for p in effective_excluded if p.strip()],
            ensure_ascii=False,
        )
        deduped_accounts = _dedupe_ids(account_ids)
        with self.db.transaction() as conn:
            self._ensure_accounts_exist(conn, deduped_accounts)
            conn.execute(
                """
                INSERT INTO account_groups (
                    id, name, default_tags_json, default_ai_declaration,
                    excluded_platforms_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (gid, clean_name, tags_json, int(bool(default_ai_declaration)), excl_json, now),
            )
            for aid in deduped_accounts:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (gid, aid, now),
                )
                self._sync_primary_group_id(conn, aid)
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (gid,)).fetchone()
            assert row is not None
            return self._enrich_groups(conn, [row])[0]

    def update_account_group(
        self,
        group_id: str,
        *,
        name: str | None = None,
        default_tags: list[str] | None = None,
        default_ai_declaration: bool | None = None,
        excluded_platforms: list[str] | None = None,
    ) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            next_name = name.strip() if name is not None else row["name"]
            if not next_name:
                raise ValueError("Account group name must not be empty")
            next_tags = (
                json.dumps(default_tags, ensure_ascii=False)
                if default_tags is not None
                else row["default_tags_json"]
            )
            next_ai = (
                int(bool(default_ai_declaration))
                if default_ai_declaration is not None
                else row["default_ai_declaration"]
            )
            next_excl = (
                json.dumps(
                    [p.strip().lower() for p in excluded_platforms if p.strip()],
                    ensure_ascii=False,
                )
                if excluded_platforms is not None
                else row["excluded_platforms_json"]
            )
            conn.execute(
                """
                UPDATE account_groups
                SET name = ?, default_tags_json = ?, default_ai_declaration = ?,
                    excluded_platforms_json = ?
                WHERE id = ?
                """,
                (next_name, next_tags, next_ai, next_excl, group_id),
            )
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]

    def set_group_members(self, group_id: str, account_ids: list[str]) -> dict[str, Any]:
        deduped = _dedupe_ids(account_ids)
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            self._ensure_accounts_exist(conn, deduped)
            prev_rows = conn.execute(
                "SELECT account_id FROM account_group_members WHERE group_id = ?", (group_id,)
            ).fetchall()
            affected = {r["account_id"] for r in prev_rows} | set(deduped)
            conn.execute("DELETE FROM account_group_members WHERE group_id = ?", (group_id,))
            for aid in deduped:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (group_id, aid, now),
                )
            for aid in affected:
                self._sync_primary_group_id(conn, aid)
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]

    def add_group_member(self, group_id: str, account_id: str) -> dict[str, Any]:
        aid = account_id.strip()
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (aid,)).fetchone()
            if acc is None:
                raise NotFoundError(f"Account not found: {aid}")
            existing = conn.execute(
                "SELECT 1 FROM account_group_members WHERE group_id = ? AND account_id = ?",
                (group_id, aid),
            ).fetchone()
            if existing is not None:
                raise ValueError("该账号已在此分组中")
            conn.execute(
                """
                INSERT INTO account_group_members (group_id, account_id, created_at)
                VALUES (?, ?, ?)
                """,
                (group_id, aid, now),
            )
            self._sync_primary_group_id(conn, aid)
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]

    def remove_group_member(self, group_id: str, account_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            conn.execute(
                "DELETE FROM account_group_members WHERE group_id = ? AND account_id = ?",
                (group_id, account_id),
            )
            acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if acc is not None:
                self._sync_primary_group_id(conn, account_id)
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]

    def delete_account_group(self, group_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            member_rows = conn.execute(
                "SELECT account_id FROM account_group_members WHERE group_id = ?", (group_id,)
            ).fetchall()
            affected = [r["account_id"] for r in member_rows]
            conn.execute("DELETE FROM account_groups WHERE id = ?", (group_id,))
            for aid in affected:
                self._sync_primary_group_id(conn, aid)
        return {"deleted": True, "id": group_id}

    def list_account_groups(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM account_groups ORDER BY created_at ASC, id ASC").fetchall()
            return self._enrich_groups(conn, rows)

    def create_account(
        self,
        platform: str,
        display_name: str,
        *,
        group_id: str | None = None,
        group_ids: list[str] | None = None,
        account_id: str | None = None,
        proxy_url: str | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        clean_platform = platform.strip().lower()
        clean_name = display_name.strip()
        if not clean_platform:
            raise ValueError("platform must not be empty")
        if not clean_name:
            raise ValueError("display_name must not be empty")

        clean_proxy = normalize_proxy_url(proxy_url) if proxy_url is not None else None
        aid = account_id or _new_id("acc")
        validate_account_id(aid)
        profile_dir = create_unique_account_profile_dir(self.profiles_dir)
        now = _utc_now()
        if group_ids is not None:
            effective_group_ids = _dedupe_ids(group_ids)
        elif group_id is not None:
            effective_group_ids = _dedupe_ids([group_id])
        else:
            effective_group_ids = []
        primary_group_id = effective_group_ids[0] if effective_group_ids else None

        with self.db.transaction() as conn:
            self._ensure_groups_exist(conn, effective_group_ids)
            conn.execute(
                """
                INSERT INTO accounts (
                    id, platform, display_name, group_id, profile_dir, profile_key,
                    health_status, proxy_url, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'unknown', ?, ?, ?)
                """,
                (
                    aid,
                    clean_platform,
                    clean_name,
                    primary_group_id,
                    str(profile_dir),
                    profile_dir.name,
                    clean_proxy,
                    notes.strip(),
                    now,
                ),
            )
            for gid in effective_group_ids:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (gid, aid, now),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone()
            assert row is not None
            return self._enrich_accounts(conn, [row])[0]

    def update_account(
        self,
        account_id: str,
        *,
        display_name: str | None = None,
        group_id: str | None = None,
        update_group: bool = False,
        group_ids: list[str] | None = None,
        update_groups: bool = False,
        proxy_url: str | None = None,
        update_proxy: bool = False,
        notes: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            next_name = display_name.strip() if display_name is not None else row["display_name"]
            if not next_name:
                raise ValueError("display_name must not be empty")
            next_proxy = normalize_proxy_url(proxy_url) if update_proxy else row["proxy_url"]
            next_notes = notes.strip() if notes is not None else row["notes"]

            if update_groups:
                target_group_ids = _dedupe_ids(group_ids)
                self._ensure_groups_exist(conn, target_group_ids)
                conn.execute(
                    "DELETE FROM account_group_members WHERE account_id = ?", (account_id,)
                )
                for gid in target_group_ids:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (gid, account_id, now),
                    )
                next_group = target_group_ids[0] if target_group_ids else None
            elif update_group:
                if group_id is not None:
                    self._ensure_groups_exist(conn, [group_id])
                    conn.execute(
                        "DELETE FROM account_group_members WHERE account_id = ?", (account_id,)
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (group_id, account_id, now),
                    )
                    next_group = group_id
                else:
                    conn.execute(
                        "DELETE FROM account_group_members WHERE account_id = ?", (account_id,)
                    )
                    next_group = None
            else:
                next_group = row["group_id"]

            conn.execute(
                """
                UPDATE accounts
                SET display_name = ?, group_id = ?, proxy_url = ?, notes = ?
                WHERE id = ?
                """,
                (next_name, next_group, next_proxy, next_notes, account_id),
            )
            updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated is not None
            return self._enrich_accounts(conn, [updated])[0]

    def set_account_groups(self, account_id: str, group_ids: list[str]) -> dict[str, Any]:
        return self.update_account(account_id, group_ids=group_ids, update_groups=True)

    def get_account_proxy_raw(self, account_id: str) -> str | None:
        """Internal use only: fetch unmasked proxy URL to pass to sau_runner stdin."""
        row = self.db.fetchone("SELECT proxy_url FROM accounts WHERE id = ?", (account_id,))
        if row is None:
            raise NotFoundError(f"Account not found: {account_id}")
        return row["proxy_url"]

    def list_accounts(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM accounts ORDER BY created_at ASC, id ASC").fetchall()
            return self._enrich_accounts(conn, rows)

    def get_account(self, account_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            return self._enrich_accounts(conn, [row])[0]

    def update_account_health(
        self,
        account_id: str,
        health_status: str,
        *,
        mark_ok: bool = False,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Account not found: {account_id}")
            if mark_ok:
                conn.execute(
                    """
                    UPDATE accounts
                    SET health_status = ?, last_ok_at = ?, last_checked_at = ?
                    WHERE id = ?
                    """,
                    (health_status, now, now, account_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE accounts
                    SET health_status = ?, last_checked_at = ?
                    WHERE id = ?
                    """,
                    (health_status, now, account_id),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert row is not None
            return self._enrich_accounts(conn, [row])[0]

    def get_profile_dir_conflict(
        self,
        account_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[str]:
        """Return display names of other accounts sharing this account's physical profile dir."""
        def _query(c: sqlite3.Connection) -> list[str]:
            row = c.execute("SELECT id, profile_dir, profile_key FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                return []
            target_key = profile_dir_identity_key(self.resolve_account_profile_dir(row))
            others = c.execute(
                "SELECT id, display_name, profile_dir, profile_key FROM accounts WHERE id != ?",
                (account_id,),
            ).fetchall()
            conflicts: list[str] = []
            for other in others:
                if profile_dir_identity_key(self.resolve_account_profile_dir(other)) == target_key:
                    conflicts.append(str(other["display_name"] or other["id"]))
            return conflicts

        if conn is not None:
            return _query(conn)
        with self.db.read() as rconn:
            return _query(rconn)

    def assert_no_profile_dir_conflict(
        self,
        account_id: str,
        *,
        conn: sqlite3.Connection | None = None,
        action_label: str = "该操作",
    ) -> None:
        conflicts = self.get_profile_dir_conflict(account_id, conn=conn)
        if conflicts:
            names = "、".join(conflicts)
            raise ValueError(
                f"检测到该账号与「{names}」共用同一本地 Profile 目录，存在串号风险，"
                f"已阻止{action_label}；请先拆分目录或重建账号后再试"
            )

    def assert_account_not_quarantined(
        self,
        account_id: str,
        *,
        conn: sqlite3.Connection | None = None,
        action_label: str = "该操作",
    ) -> None:
        def _query(c: sqlite3.Connection) -> str | None:
            row = c.execute("SELECT health_status FROM accounts WHERE id = ?", (account_id,)).fetchone()
            return str(row["health_status"]) if row is not None else None

        status = _query(conn) if conn is not None else None
        if conn is None:
            with self.db.read() as rconn:
                status = _query(rconn)
        if status == "auth_required":
            raise ValueError(
                f"账号当前处于待核验/隔离状态（auth_required），已阻止{action_label}；"
                "请先完成重新登录并通过身份核验后再试"
            )

    def freeze_account_for_login(
        self,
        account_id: str,
        *,
        reason: str = "正在重新登录，待身份核验通过后恢复",
    ) -> tuple[dict[str, Any], list[str], str]:
        """Mark account auth_required, invalidate cached identity snapshot, and pause queued/validating jobs."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            profile_dir = self.resolve_account_profile_dir(row)
            snap_file = profile_dir / ".sau_verified_identity.json"
            if snap_file.is_file() or snap_file.is_symlink():
                try:
                    snap_file.unlink()
                except OSError:
                    pass
            job_rows = conn.execute(
                """
                SELECT id FROM publish_jobs
                WHERE account_id = ? AND status IN ('queued', 'validating') AND paused = 0
                """,
                (account_id,),
            ).fetchall()
            paused_ids = [str(r["id"]) for r in job_rows]
            conn.execute(
                "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                (now, account_id),
            )
            if paused_ids:
                placeholders = ",".join("?" for _ in paused_ids)
                conn.execute(
                    f"UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id IN ({placeholders})",
                    (now, *paused_ids),
                )
                for jid in paused_ids:
                    self._append_log(conn, jid, "warning", f"任务已自动暂停：{reason}", ts=now)
            updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated is not None
            account_out = self._enrich_accounts(conn, [updated])[0]
        return account_out, paused_ids, now

    def unpause_jobs_after_login_verified(
        self,
        account_id: str,
        job_ids: list[str],
        *,
        expected_updated_at: str | None = None,
    ) -> list[dict[str, Any]]:
        """Resume only the exact jobs paused by this login session if not manually paused later."""
        if not job_ids:
            return []
        now = _utc_now()
        resumed: list[dict[str, Any]] = []
        with self.db.transaction() as conn:
            if self.get_profile_dir_conflict(account_id, conn=conn):
                return []
            placeholders = ",".join("?" for _ in job_ids)
            if expected_updated_at:
                rows = conn.execute(
                    f"""
                    SELECT * FROM publish_jobs
                    WHERE account_id = ? AND id IN ({placeholders})
                      AND status = 'queued' AND paused = 1 AND updated_at = ?
                    """,
                    (account_id, *job_ids, expected_updated_at),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT * FROM publish_jobs
                    WHERE account_id = ? AND id IN ({placeholders}) AND status = 'queued' AND paused = 1
                    """,
                    (account_id, *job_ids),
                ).fetchall()
            for r in rows:
                jid = str(r["id"])
                conn.execute(
                    "UPDATE publish_jobs SET paused = 0, updated_at = ? WHERE id = ?",
                    (now, jid),
                )
                self._append_log(conn, jid, "info", "登录身份核验通过，任务已自动恢复排期", ts=now)
                fresh = self._fetch_job_row(conn, jid)
                resumed.append(_row_to_job(fresh))
        return resumed

    def verify_account_identity(
        self,
        account_id: str,
        *,
        platform_nickname: str | None = None,
        platform_uid: str | None = None,
        platform_avatar_url: str | None = None,
        source: str | None = None,
        allow_uid_change: bool = False,
    ) -> dict[str, Any]:
        """Extract local session identity metadata and persist optional user confirmations."""
        now = _utc_now()
        mismatch_error: str | None = None
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            profile_dir = self.resolve_account_profile_dir(row)
            extracted = _extract_identity_from_profile(str(row["platform"]), profile_dir)
            keys = set(row.keys())
            existing_uid = str(row["platform_uid"]).strip() if "platform_uid" in keys and row["platform_uid"] else ""
            existing_nick = row["platform_nickname"] if "platform_nickname" in keys else None
            existing_avatar = row["platform_avatar_url"] if "platform_avatar_url" in keys else None

            extracted_uid = str(extracted.get("platform_uid") or "").strip()
            manual_rebind = platform_uid is not None
            if not manual_rebind and not allow_uid_change and existing_uid and extracted_uid and extracted_uid != existing_uid:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                mismatch_error = (
                    f"检测到账号身份变化（原 UID {existing_uid} -> 新 UID {extracted_uid}），已暂停待发任务，请人工核验确认"
                )
            else:
                clean_uid: str | None = (
                    platform_uid.strip() if manual_rebind else (extracted_uid or existing_uid or None)
                )
                clean_nick = (
                    platform_nickname.strip()
                    if platform_nickname is not None
                    else (extracted["platform_nickname"] or existing_nick)
                )
                clean_avatar = (
                    platform_avatar_url.strip()
                    if platform_avatar_url is not None
                    else (extracted["platform_avatar_url"] or existing_avatar)
                )
                if clean_uid == "":
                    clean_uid = None
                if clean_nick == "":
                    clean_nick = None
                if clean_avatar == "":
                    clean_avatar = None

                if manual_rebind and existing_uid and clean_uid != existing_uid:
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                        (now, account_id),
                    )

                resolved_source = source or (
                    "manual"
                    if (platform_nickname is not None or platform_uid is not None)
                    else ("storage_state" if any(extracted.values()) else "none")
                )
                next_display_name = _resolve_synced_display_name(
                    str(row["platform"]),
                    row["display_name"],
                    existing_nick,
                    clean_nick,
                )
                conn.execute(
                    """
                    UPDATE accounts
                    SET display_name = ?,
                        platform_uid = ?,
                        platform_nickname = ?,
                        platform_avatar_url = ?,
                        identity_verified_at = ?,
                        identity_source = ?
                    WHERE id = ?
                    """,
                    (next_display_name, clean_uid, clean_nick, clean_avatar, now, resolved_source, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]

        if mismatch_error is not None:
            # Raised OUTSIDE transaction so quarantine health_status & paused=1 commit cleanly.
            raise ValueError(mismatch_error)

        if enriched.get("duplicate_uid_account_names"):
            msg = (
                f"警告：检测到与账号「{'、'.join(enriched['duplicate_uid_account_names'])}」"
                "共享相同平台 UID，可能重复登录了同一个号。"
            )
        elif clean_nick or clean_uid:
            msg = f"已核验身份：{clean_nick or '未知昵称'}" + (f"（UID: {clean_uid}）" if clean_uid else "")
        else:
            msg = "未从本地登录态中解析到昵称或 UID，可在此手动核对并备注。"
        return {"account": enriched, "extracted": extracted, "message": msg}

    def check_identity_change_and_apply(
        self,
        account_id: str,
        *,
        expected_previous_uid: str | None = None,
        require_uid_to_release_quarantine: bool = False,
    ) -> dict[str, Any]:
        """Atomically verify live identity against bound/expected UID and update account health."""
        now = _utc_now()
        exp_prev = (expected_previous_uid or "").strip()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            profile_dir = self.resolve_account_profile_dir(row)
            extracted = _extract_identity_from_profile(str(row["platform"]), profile_dir)
            keys = set(row.keys())
            existing_uid = str(row["platform_uid"]).strip() if "platform_uid" in keys and row["platform_uid"] else ""
            existing_nick = row["platform_nickname"] if "platform_nickname" in keys else None
            existing_avatar = row["platform_avatar_url"] if "platform_avatar_url" in keys else None
            extracted_uid = str(extracted.get("platform_uid") or "").strip()

            # Check whether a concurrent manual rebind changed the account UID during login.
            if exp_prev and existing_uid != exp_prev:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]
                return {
                    "ok": False,
                    "identity_changed": True,
                    "identity_unverified": False,
                    "previous_uid": exp_prev,
                    "detected_uid": existing_uid,
                    "account": enriched,
                    "message": (
                        f"登录期间账号绑定 UID 已发生变化（原 UID {exp_prev} -> 当前 {existing_uid or '空'}），"
                        "已暂停待发任务，请人工核验确认"
                    ),
                }

            ref_uid = exp_prev or existing_uid
            if ref_uid and extracted_uid and extracted_uid != ref_uid:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]
                return {
                    "ok": False,
                    "identity_changed": True,
                    "identity_unverified": False,
                    "previous_uid": ref_uid,
                    "detected_uid": extracted_uid,
                    "account": enriched,
                    "message": (
                        f"检测到账号身份变化（原 UID {ref_uid} -> 新 UID {extracted_uid}），"
                        "已暂停待发任务，请人工核验确认"
                    ),
                }
            was_quarantined = str(row["health_status"]) == "auth_required"
            if (ref_uid or (require_uid_to_release_quarantine and was_quarantined)) and not extracted_uid:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]
                return {
                    "ok": False,
                    "identity_changed": False,
                    "identity_unverified": True,
                    "previous_uid": ref_uid or None,
                    "detected_uid": None,
                    "account": enriched,
                    "message": (
                        f"未能从当前登录态核验出平台身份（原绑定 UID {ref_uid}），"
                        "已暂停待发任务以防串号，请重新登录核验"
                        if ref_uid
                        else "账号处于隔离状态且未能核验出可信平台 UID，暂不能解除隔离，请重新登录核验"
                    ),
                }

            clean_uid = extracted_uid or existing_uid or None
            clean_nick = extracted.get("platform_nickname") or existing_nick
            clean_avatar = extracted.get("platform_avatar_url") or existing_avatar
            next_display_name = _resolve_synced_display_name(
                str(row["platform"]),
                row["display_name"],
                existing_nick,
                clean_nick,
            )
            resolved_source = "storage_state" if any(extracted.values()) else "none"
            conn.execute(
                """
                UPDATE accounts
                SET display_name = ?,
                    health_status = 'ok',
                    last_ok_at = ?,
                    last_checked_at = ?,
                    platform_uid = ?,
                    platform_nickname = ?,
                    platform_avatar_url = ?,
                    identity_verified_at = ?,
                    identity_source = ?
                WHERE id = ?
                """,
                (next_display_name, now, now, clean_uid, clean_nick, clean_avatar, now, resolved_source, account_id),
            )
            updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated_row is not None
            enriched = self._enrich_accounts(conn, [updated_row])[0]
        return {"ok": True, "identity_changed": False, "identity_unverified": False, "account": enriched}

    def sync_placeholder_display_names(self) -> int:
        """Backfill accounts with generic placeholder names using their verified platform_nickname."""
        updated = 0
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, platform, display_name, platform_nickname
                FROM accounts
                WHERE platform_nickname IS NOT NULL AND TRIM(platform_nickname) != ''
                """
            ).fetchall()
            for r in rows:
                cur_name = str(r["display_name"] or "").strip()
                next_name = _resolve_synced_display_name(
                    str(r["platform"]),
                    cur_name,
                    None,
                    r["platform_nickname"],
                )
                if next_name and next_name != cur_name:
                    conn.execute(
                        "UPDATE accounts SET display_name = ? WHERE id = ?",
                        (next_name, r["id"]),
                    )
                    updated += 1
        return updated

    def audit_profile_dir_conflicts(self) -> list[dict[str, Any]]:
        """Detect legacy accounts sharing the same physical profile directory and pause them."""
        now = _utc_now()
        conflicts: list[dict[str, Any]] = []
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT id, platform, display_name, profile_dir, profile_key FROM accounts").fetchall()
            grouped: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                key = profile_dir_identity_key(self.resolve_account_profile_dir(row))
                grouped.setdefault(key, []).append(row)
            for key, items in grouped.items():
                if len(items) < 2:
                    continue
                ids = [str(r["id"]) for r in items]
                names = [str(r["display_name"]) for r in items]
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"""
                    UPDATE accounts
                    SET health_status = 'auth_required', last_checked_at = ?
                    WHERE id IN ({placeholders})
                    """,
                    (now, *ids),
                )
                conn.execute(
                    f"""
                    UPDATE publish_jobs
                    SET paused = 1, updated_at = ?
                    WHERE account_id IN ({placeholders}) AND status IN ('queued', 'validating')
                    """,
                    (now, *ids),
                )
                msg = (
                    f"检测到多个账号共用同一本地 Profile 目录（{'、'.join(names)}），"
                    "已暂停相关自动发布任务，请重新核验或重建账号"
                )
                conn.execute(
                    """
                    INSERT INTO system_logs (
                        ts, level, category, action, platform, account_id, error_code, message, detail
                    )
                    VALUES (?, 'error', 'account_isolation', 'audit_profile_dir_conflicts', ?, ?, 'platform_risk', ?, ?)
                    """,
                    (
                        now,
                        str(items[0]["platform"]),
                        ids[0],
                        msg,
                        json.dumps({"profile_key": key, "account_ids": ids, "display_names": names}, ensure_ascii=False),
                    ),
                )
                conflicts.append({"profile_key": key, "account_ids": ids, "display_names": names})
        return conflicts

    @staticmethod
    def _mask_secret(value: str | None) -> str | None:
        clean = str(value or "").strip()
        if not clean:
            return None
        if len(clean) <= 8:
            return "****"
        return f"{clean[:4]}****{clean[-4:]}"

    def _x_profile_path(self, account_id: str) -> tuple[dict[str, Any], Path]:
        account = self.get_account(account_id)
        if str(account.get("platform") or "").strip().lower() != "x":
            raise ValueError("仅 X / Twitter 账号支持配置 X API 密钥")
        profile_dir = Path(str(account["profile_dir"])).expanduser()
        return account, profile_dir / "x_credentials.json"

    def get_x_credentials_status(self, account_id: str) -> dict[str, Any]:
        account, creds_path = self._x_profile_path(account_id)
        data: dict[str, Any] = {}
        if creds_path.is_file():
            try:
                loaded = json.loads(creds_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        has_o2_access = bool(str(data.get("oauth2_access_token") or "").strip())
        has_o2_refresh = bool(str(data.get("oauth2_refresh_token") or "").strip())
        client_id = str(data.get("oauth2_client_id") or "").strip()
        has_client_secret = bool(str(data.get("oauth2_client_secret") or "").strip())
        configured = bool(has_o2_access or (has_o2_refresh and client_id))
        return {
            "account_id": account_id,
            "configured": configured,
            "has_oauth2_access_token": has_o2_access,
            "has_oauth2_refresh_token": has_o2_refresh,
            "oauth2_client_id_masked": self._mask_secret(client_id),
            "has_oauth2_client_secret": has_client_secret,
            "callback_uri": "http://127.0.0.1:8787/callback",
            "username": str(data.get("username") or "").strip() or None,
            "user_id": str(data.get("user_id") or "").strip() or None,
            "updated_at": str(data.get("updated_at") or "").strip() or None,
            "health_status": account.get("health_status"),
        }

    def get_x_oauth2_client_raw(self, account_id: str) -> tuple[Path, str, str]:
        """Internal helper returning (creds_path, client_id, client_secret) for PKCE authorize."""
        _account, creds_path = self._x_profile_path(account_id)
        data: dict[str, Any] = {}
        if creds_path.is_file():
            try:
                loaded = json.loads(creds_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        return (
            creds_path,
            str(data.get("oauth2_client_id") or "").strip(),
            str(data.get("oauth2_client_secret") or "").strip(),
        )

    def save_x_credentials(
        self,
        account_id: str,
        payload: dict[str, Any],
        *,
        target_path: Path | None = None,
        reset_identity_on_token_change: bool = True,
    ) -> dict[str, Any]:
        _account, default_creds_path = self._x_profile_path(account_id)
        creds_path = target_path if target_path is not None else default_creds_path
        creds_path.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, Any] = {}
        seed_path = default_creds_path if (target_path is not None and not target_path.is_file()) else creds_path
        if seed_path.is_file():
            try:
                loaded = json.loads(seed_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}

        # Drop any legacy OAuth 1.0a keys on update
        for legacy_key in ("api_key", "api_secret", "access_token", "access_token_secret"):
            existing.pop(legacy_key, None)

        prev_access = str(existing.get("oauth2_access_token") or "").strip()
        prev_refresh = str(existing.get("oauth2_refresh_token") or "").strip()
        new_access_raw = payload.get("oauth2_access_token")
        new_access = str(new_access_raw).strip() if new_access_raw is not None else ""
        new_refresh_raw = payload.get("oauth2_refresh_token")
        new_refresh = str(new_refresh_raw).strip() if new_refresh_raw is not None else ""
        access_changed = bool(new_access and new_access != prev_access)
        refresh_changed = bool(new_refresh and new_refresh != prev_refresh)
        if reset_identity_on_token_change and (access_changed or refresh_changed):
            # Treat access token, refresh token, and cached identity as one atomic credential bundle.
            existing.pop("user_id", None)
            existing.pop("username", None)
            existing.pop("avatar_url", None)
            existing.pop("profile_image_url", None)
            if access_changed and not new_refresh:
                existing.pop("oauth2_refresh_token", None)
            if refresh_changed and not new_access:
                # Force candidate verification to exchange the replacement refresh token instead of verifying old access token.
                existing.pop("oauth2_access_token", None)

        secret_fields = (
            "oauth2_client_id",
            "oauth2_client_secret",
            "oauth2_access_token",
            "oauth2_refresh_token",
        )
        for key in secret_fields:
            if key in payload and payload[key] is not None:
                val = str(payload[key]).strip()
                if val:
                    existing[key] = val

        existing["updated_at"] = _utc_now()
        tmp_path = creds_path.with_name(f".x_credentials.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            if os.name != "nt":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            tmp_path.replace(creds_path)
            if os.name != "nt":
                try:
                    os.chmod(creds_path, 0o600)
                except OSError:
                    pass
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return self.get_x_credentials_status(account_id)

    def delete_x_credentials(self, account_id: str) -> dict[str, Any]:
        _account, creds_path = self._x_profile_path(account_id)
        if creds_path.is_file():
            creds_path.unlink()
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE accounts SET health_status = 'unknown', last_ok_at = NULL, last_checked_at = ? WHERE id = ?",
                (now, account_id),
            )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert row is not None
            updated = self._enrich_accounts(conn, [row])[0]
        return {"account": updated, "status": self.get_x_credentials_status(account_id)}

    @staticmethod
    def _atomic_write_json(target_path: Path, data: dict[str, Any], prefix: str) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{prefix}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            if os.name != "nt":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            tmp_path.replace(target_path)
            if os.name != "nt":
                try:
                    os.chmod(target_path, 0o600)
                except OSError:
                    pass
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _youtube_profile_path(self, account_id: str) -> tuple[dict[str, Any], Path]:
        account = self.get_account(account_id)
        if str(account.get("platform") or "").strip().lower() != "youtube":
            raise ValueError("仅 YouTube 账号支持配置 YouTube Data API v3 凭据")
        profile_dir = Path(str(account["profile_dir"])).expanduser()
        return account, profile_dir / "youtube_api_credentials.json"

    def get_youtube_credentials_status(self, account_id: str) -> dict[str, Any]:
        account, creds_path = self._youtube_profile_path(account_id)
        browser_configured = (creds_path.parent / "storage_state.json").is_file()
        data: dict[str, Any] = {}
        if creds_path.is_file():
            try:
                loaded = json.loads(creds_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        client_id = str(data.get("client_id") or "").strip()
        has_client_secret = bool(str(data.get("client_secret") or "").strip())
        has_access = bool(str(data.get("access_token") or "").strip())
        has_refresh = bool(str(data.get("refresh_token") or "").strip())
        configured = bool(has_access or (has_refresh and client_id and has_client_secret))
        return {
            "account_id": account_id,
            "configured": configured,
            "browser_configured": browser_configured,
            "has_access_token": has_access,
            "has_refresh_token": has_refresh,
            "client_id_masked": self._mask_secret(client_id),
            "has_client_secret": has_client_secret,
            "callback_uri": "http://127.0.0.1:8788/callback",
            "channel_id": str(data.get("channel_id") or "").strip() or None,
            "channel_title": str(data.get("channel_title") or "").strip() or None,
            "custom_url": str(data.get("custom_url") or "").strip() or None,
            "avatar_url": str(data.get("avatar_url") or "").strip() or None,
            "updated_at": str(data.get("updated_at") or "").strip() or None,
            "health_status": account.get("health_status"),
        }

    def get_youtube_oauth2_client_raw(self, account_id: str) -> tuple[Path, str, str]:
        _account, creds_path = self._youtube_profile_path(account_id)
        data: dict[str, Any] = {}
        if creds_path.is_file():
            try:
                loaded = json.loads(creds_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        return (
            creds_path,
            str(data.get("client_id") or "").strip(),
            str(data.get("client_secret") or "").strip(),
        )

    def save_youtube_credentials(
        self,
        account_id: str,
        payload: dict[str, Any],
        *,
        target_path: Path | None = None,
        reset_identity_on_token_change: bool = True,
    ) -> dict[str, Any]:
        _account, default_creds_path = self._youtube_profile_path(account_id)
        creds_path = target_path if target_path is not None else default_creds_path
        existing: dict[str, Any] = {}
        seed_path = default_creds_path if (target_path is not None and not target_path.is_file()) else creds_path
        if seed_path.is_file():
            try:
                loaded = json.loads(seed_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}

        merged = dict(payload)
        raw_json = str(merged.get("client_secret_json") or "").strip()
        if raw_json:
            from sadou.upstream_bridge import VENDORED_SAU_DIR

            if str(VENDORED_SAU_DIR) not in sys.path:
                sys.path.insert(0, str(VENDORED_SAU_DIR))
            from uploader.youtube_uploader.api import parse_google_client_secret_json

            parsed = parse_google_client_secret_json(raw_json)
            if not str(merged.get("client_id") or "").strip():
                merged["client_id"] = parsed["client_id"]
            if not str(merged.get("client_secret") or "").strip() and parsed.get("client_secret"):
                merged["client_secret"] = parsed["client_secret"]

        prev_access = str(existing.get("access_token") or "").strip()
        prev_refresh = str(existing.get("refresh_token") or "").strip()
        new_access = str(merged.get("access_token") or "").strip()
        new_refresh = str(merged.get("refresh_token") or "").strip()
        if reset_identity_on_token_change and (
            (new_access and new_access != prev_access) or (new_refresh and new_refresh != prev_refresh)
        ):
            for k in ("channel_id", "channel_title", "custom_url", "avatar_url"):
                existing.pop(k, None)

        for key in ("client_id", "client_secret", "access_token", "refresh_token"):
            if key in merged and merged[key] is not None:
                val = str(merged[key]).strip()
                if val:
                    existing[key] = val

        existing["updated_at"] = _utc_now()
        self._atomic_write_json(creds_path, existing, "youtube_api_credentials")
        return self.get_youtube_credentials_status(account_id)

    def delete_youtube_credentials(self, account_id: str) -> dict[str, Any]:
        _account, creds_path = self._youtube_profile_path(account_id)
        if creds_path.is_file():
            creds_path.unlink()
        browser_exists = (creds_path.parent / "storage_state.json").is_file()
        now = _utc_now()
        new_health = "ok" if browser_exists else "unknown"
        with self.db.transaction() as conn:
            if browser_exists:
                conn.execute(
                    "UPDATE accounts SET health_status = ?, last_checked_at = ? WHERE id = ?",
                    (new_health, now, account_id),
                )
            else:
                conn.execute(
                    "UPDATE accounts SET health_status = 'unknown', last_ok_at = NULL, last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert row is not None
            updated = self._enrich_accounts(conn, [row])[0]
        return {"account": updated, "status": self.get_youtube_credentials_status(account_id)}

    def _threads_profile_path(self, account_id: str) -> tuple[dict[str, Any], Path]:
        account = self.get_account(account_id)
        if str(account.get("platform") or "").strip().lower() != "threads":
            raise ValueError("仅 Threads 账号支持配置 Threads 官方 API 凭据")
        profile_dir = Path(str(account["profile_dir"])).expanduser()
        return account, profile_dir / "threads_api_credentials.json"

    def get_threads_credentials_status(self, account_id: str) -> dict[str, Any]:
        account, creds_path = self._threads_profile_path(account_id)
        browser_configured = (creds_path.parent / "storage_state.json").is_file()
        data: dict[str, Any] = {}
        if creds_path.is_file():
            try:
                loaded = json.loads(creds_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        app_id = str(data.get("app_id") or "").strip()
        has_app_secret = bool(str(data.get("app_secret") or "").strip())
        has_access = bool(str(data.get("access_token") or "").strip())
        return {
            "account_id": account_id,
            "configured": has_access,
            "browser_configured": browser_configured,
            "has_access_token": has_access,
            "app_id_masked": self._mask_secret(app_id),
            "has_app_secret": has_app_secret,
            "media_base_url": str(data.get("media_base_url") or "").strip() or None,
            "user_id": str(data.get("user_id") or "").strip() or None,
            "username": str(data.get("username") or "").strip() or None,
            "name": str(data.get("name") or "").strip() or None,
            "avatar_url": str(data.get("avatar_url") or "").strip() or None,
            "expires_at": str(data.get("expires_at") or "").strip() or None,
            "updated_at": str(data.get("updated_at") or "").strip() or None,
            "health_status": account.get("health_status"),
        }

    def get_threads_app_raw(self, account_id: str) -> tuple[Path, str, str]:
        _account, creds_path = self._threads_profile_path(account_id)
        data: dict[str, Any] = {}
        if creds_path.is_file():
            try:
                loaded = json.loads(creds_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        return (
            creds_path,
            str(data.get("app_id") or "").strip(),
            str(data.get("app_secret") or "").strip(),
        )

    def save_threads_credentials(
        self,
        account_id: str,
        payload: dict[str, Any],
        *,
        target_path: Path | None = None,
        reset_identity_on_token_change: bool = True,
    ) -> dict[str, Any]:
        _account, default_creds_path = self._threads_profile_path(account_id)
        creds_path = target_path if target_path is not None else default_creds_path
        existing: dict[str, Any] = {}
        seed_path = default_creds_path if (target_path is not None and not target_path.is_file()) else creds_path
        if seed_path.is_file():
            try:
                loaded = json.loads(seed_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}

        prev_access = str(existing.get("access_token") or "").strip()
        new_access = str(payload.get("access_token") or "").strip()
        if reset_identity_on_token_change and new_access and new_access != prev_access:
            for k in ("user_id", "username", "name", "avatar_url", "expires_at"):
                existing.pop(k, None)

        for key in ("app_id", "app_secret", "access_token"):
            if key in payload and payload[key] is not None:
                val = str(payload[key]).strip()
                if val:
                    existing[key] = val

        if payload.get("clear_media_base_url"):
            existing.pop("media_base_url", None)
        elif "media_base_url" in payload and payload["media_base_url"] is not None:
            raw_base = str(payload["media_base_url"]).strip().rstrip("/")
            if raw_base:
                if not raw_base.startswith(("http://", "https://")):
                    raise ValueError("media_base_url 必须以 http:// 或 https:// 开头")
                existing["media_base_url"] = raw_base

        existing["updated_at"] = _utc_now()
        self._atomic_write_json(creds_path, existing, "threads_api_credentials")
        return self.get_threads_credentials_status(account_id)

    def delete_threads_credentials(self, account_id: str) -> dict[str, Any]:
        _account, creds_path = self._threads_profile_path(account_id)
        if creds_path.is_file():
            creds_path.unlink()
        browser_exists = (creds_path.parent / "storage_state.json").is_file()
        now = _utc_now()
        new_health = "ok" if browser_exists else "unknown"
        with self.db.transaction() as conn:
            if browser_exists:
                conn.execute(
                    "UPDATE accounts SET health_status = ?, last_checked_at = ? WHERE id = ?",
                    (new_health, now, account_id),
                )
            else:
                conn.execute(
                    "UPDATE accounts SET health_status = 'unknown', last_ok_at = NULL, last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert row is not None
            updated = self._enrich_accounts(conn, [row])[0]
        return {"account": updated, "status": self.get_threads_credentials_status(account_id)}

    @staticmethod
    def _clean_profile_session_artifacts(profile_dir: Path) -> tuple[list[str], list[str]]:
        """Remove credentials, QR images, temp login scripts/dirs, and browser_profile."""
        removed_files: list[str] = []
        failed_removals: list[str] = []
        if not profile_dir.is_dir():
            return removed_files, failed_removals
        for fname in (
            "storage_state.json",
            "biliup_cookies.json",
            "x_credentials.json",
            "youtube_api_credentials.json",
            "threads_api_credentials.json",
            ".sau_verified_identity.json",
            "qrcode.png",
            "storage_state_verification_qr.png",
            ".biliup_login.command",
            ".biliup_login.log",
        ):
            target = profile_dir / fname
            if target.is_file() or target.is_symlink():
                try:
                    target.unlink()
                except OSError:
                    pass
                if target.exists() or target.is_symlink():
                    failed_removals.append(fname)
                else:
                    removed_files.append(fname)
        for child in list(profile_dir.iterdir()):
            if child.name.startswith((".bili_login_", ".x_cred_cand_", ".yt_cred_cand_", ".threads_cred_cand_", "wechat_results")) and child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                if child.exists():
                    failed_removals.append(child.name)
                else:
                    removed_files.append(child.name)
            elif (
                child.name.endswith("_login_qrcode.png")
                or ("login_qrcode" in child.name and child.suffix.lower() == ".png")
                or child.name.endswith(("_verification_qr.png", ".submitted.png", ".error.png"))
                or (
                    child.name.startswith((
                        ".x_credentials.",
                        ".youtube_api_credentials.",
                        ".threads_api_credentials.",
                        ".storage_state.",
                        ".sau_verified_identity.",
                        ".biliup_cookies.",
                    ))
                    and child.name.endswith(".tmp")
                )
            ):
                try:
                    child.unlink()
                except OSError:
                    pass
                if child.exists():
                    failed_removals.append(child.name)
                else:
                    removed_files.append(child.name)
        browser_profile_dir = profile_dir / "browser_profile"
        if browser_profile_dir.is_dir():
            shutil.rmtree(browser_profile_dir, ignore_errors=True)
            if browser_profile_dir.exists():
                failed_removals.append("browser_profile")
            else:
                removed_files.append("browser_profile")
        return removed_files, failed_removals

    def clear_account_session(self, account_id: str) -> dict[str, Any]:
        """Delete local cookie/session files while preserving the account and its publish history."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            self.assert_no_profile_dir_conflict(account_id, conn=conn, action_label="清除登录态")
            profile_dir = self.resolve_account_profile_dir(row)
            removed_files, failed_removals = self._clean_profile_session_artifacts(profile_dir)
            if failed_removals:
                raise RuntimeError(
                    f"部分登录态文件清除失败（可能仍被浏览器占用）：{', '.join(failed_removals)}"
                )
            conn.execute(
                """
                UPDATE accounts
                SET health_status = 'unknown', last_ok_at = NULL, last_checked_at = ?
                WHERE id = ?
                """,
                (now, account_id),
            )
            updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated is not None
            account_out = self._enrich_accounts(conn, [updated])[0]
        return {
            "account": account_out,
            "removed_files": removed_files,
            "message": "已清除本机登录态，历史投稿记录已保留" if removed_files else "该账号当前无本机登录态文件，状态已重置为待登录",
        }

    def delete_account(self, account_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            job_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM publish_jobs WHERE account_id = ?", (account_id,)
            ).fetchone()
            if job_count_row and int(job_count_row["cnt"]) > 0:
                raise ValueError(
                    f"Account '{account_id}' has existing publish jobs and cannot be deleted"
                )
            target_dir = self.resolve_account_profile_dir(row)
            target_key = profile_dir_identity_key(target_dir)
            other_rows = conn.execute(
                "SELECT profile_dir, profile_key FROM accounts WHERE id != ?", (account_id,)
            ).fetchall()
            is_shared = any(profile_dir_identity_key(self.resolve_account_profile_dir(r)) == target_key for r in other_rows)
            if not is_shared and target_dir.is_dir():
                _removed, failed = self._clean_profile_session_artifacts(target_dir)
                if failed:
                    raise RuntimeError(
                        f"账号凭证或浏览器目录删除失败（可能仍被占用）：{', '.join(failed)}"
                    )
            conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        if not is_shared and target_dir.is_dir():
            try:
                root_resolved = self.profiles_dir.resolve()
                target_resolved = target_dir.resolve()
                if target_resolved.parent == root_resolved:
                    shutil.rmtree(target_resolved, ignore_errors=True)
                    if target_resolved.exists():
                        logging.getLogger(__name__).warning(
                            "Failed to completely remove deleted account directory: %s", target_resolved
                        )
            except OSError:
                pass
        return {"deleted": True, "id": account_id}

    def list_batches(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            batch_rows = conn.execute(
                "SELECT * FROM publish_batches ORDER BY created_at DESC, id DESC"
            ).fetchall()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs ORDER BY created_at ASC, id ASC"
            ).fetchall()
        jobs_by_batch: dict[str, list[dict[str, Any]]] = {}
        for jrow in job_rows:
            job = _row_to_job(jrow)
            jobs_by_batch.setdefault(job["batch_id"], []).append(job)
        results: list[dict[str, Any]] = []
        for brow in batch_rows:
            item = _row_to_batch(brow)
            item["jobs"] = jobs_by_batch.get(item["id"], [])
            results.append(item)
        return results

    def append_job_log(self, job_id: str, level: str, message: str) -> dict[str, Any]:
        now = _utc_now()
        safe_msg = redact_secrets(message)
        with self.db.transaction() as conn:
            self._fetch_job_row(conn, job_id)
            cur = conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
                (job_id, now, level, safe_msg),
            )
            row = conn.execute("SELECT * FROM job_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
        assert row is not None
        return _row_to_log(row)

    def append_system_log(
        self,
        *,
        level: str = "info",
        category: str = "system",
        message: str = "",
        action: str = "",
        platform: str | None = None,
        account_id: str | None = None,
        job_id: str | None = None,
        error_code: str | None = None,
        detail: str = "",
        ts: str | None = None,
    ) -> dict[str, Any]:
        now = ts or _utc_now()
        norm_level = str(level or "info").strip().lower()
        if norm_level not in {"debug", "info", "warning", "error"}:
            norm_level = "info"
        clean_cat = str(category or "system").strip()[:64] or "system"
        clean_action = str(action or "").strip()[:120]
        clean_msg = redact_secrets(str(message or ""))[:2000]
        clean_detail = redact_secrets(str(detail or ""))[:32000]

        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO system_logs (
                    ts, level, category, action, platform, account_id,
                    job_id, error_code, message, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    norm_level,
                    clean_cat,
                    clean_action,
                    platform,
                    account_id,
                    job_id,
                    error_code,
                    clean_msg,
                    clean_detail,
                ),
            )
            row = conn.execute("SELECT * FROM system_logs WHERE id = ?", (cur.lastrowid,)).fetchone()

        # Mirror concise structured line into rotating daemon-YYYY-MM-DD.log.
        cat_logger = logging.getLogger(f"sadou.{clean_cat}")
        ctx_parts = [f"action={clean_action}" if clean_action else ""]
        if platform:
            ctx_parts.append(f"platform={platform}")
        if account_id:
            ctx_parts.append(f"account={account_id}")
        if job_id:
            ctx_parts.append(f"job={job_id}")
        if error_code:
            ctx_parts.append(f"code={error_code}")
        ctx_str = " ".join(p for p in ctx_parts if p)
        log_line = f"[{ctx_str}] {clean_msg}" if ctx_str else clean_msg
        if norm_level == "error":
            cat_logger.error("%s", log_line)
        elif norm_level == "warning":
            cat_logger.warning("%s", log_line)
        else:
            cat_logger.info("%s", log_line)

        assert row is not None
        return _row_to_system_log(row)

    def list_system_logs(
        self,
        *,
        category: str | None = None,
        account_id: str | None = None,
        platform: str | None = None,
        job_id: str | None = None,
        level: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clamped = max(1, min(1000, int(limit)))
        clauses: list[str] = []
        params: list[Any] = []
        if category and category.strip() and category.strip().lower() != "all":
            clauses.append("category = ?")
            params.append(category.strip())
        if account_id and account_id.strip():
            clauses.append("account_id = ?")
            params.append(account_id.strip())
        if platform and platform.strip():
            clauses.append("platform = ?")
            params.append(platform.strip().lower())
        if job_id and job_id.strip():
            clauses.append("job_id = ?")
            params.append(job_id.strip())
        if level and level.strip() and level.strip().lower() != "all":
            clauses.append("level = ?")
            params.append(level.strip().lower())
        if q and q.strip():
            like = f"%{q.strip()}%"
            clauses.append(
                "(message LIKE ? OR detail LIKE ? OR action LIKE ? OR COALESCE(error_code, '') LIKE ? OR COALESCE(platform, '') LIKE ? OR COALESCE(account_id, '') LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM system_logs {where} ORDER BY id DESC LIMIT ?"
        params.append(clamped)
        rows = self.db.fetchall(sql, tuple(params))
        return [_row_to_system_log(r) for r in rows]

    def build_diagnostic_bundle(self, job_id: str) -> dict[str, Any]:
        """Export a sanitized diagnostic bundle stripping tokens, cookies, and home paths."""
        job = self.get_job(job_id)
        logs = self.get_job_logs(job_id)
        sys_rows = self.db.fetchall(
            """
            SELECT * FROM system_logs
            WHERE job_id = ? OR (account_id = ? AND account_id IS NOT NULL)
            ORDER BY id DESC
            LIMIT 50
            """,
            (job_id, job["account_id"]),
        )
        return {
            "adapter_version": __version__,
            "exported_at": _utc_now(),
            "environment": {
                "os": py_platform.system(),
                "release": py_platform.release(),
                "machine": py_platform.machine(),
                "python_version": py_platform.python_version(),
            },
            "job": {
                "id": job["id"],
                "batch_id": job["batch_id"],
                "platform": job["platform"],
                "status": job["status"],
                "error_code": job["error_code"],
                "error_detail": redact_text(job["error_detail"]) if job["error_detail"] is not None else None,
                "clicked_publish": job["clicked_publish"],
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
            },
            "logs": [
                {
                    "ts": entry["ts"],
                    "level": entry["level"],
                    "message": redact_text(entry["message"]),
                }
                for entry in logs
            ],
            "system_logs": [
                {
                    "ts": r["ts"],
                    "level": r["level"],
                    "category": r["category"],
                    "action": r["action"],
                    "error_code": r["error_code"],
                    "message": redact_text(r["message"]),
                    "detail": redact_text(r["detail"]),
                }
                for r in sys_rows
            ],
        }

    # ------------------------------------------------------------------
    # Batches & jobs
    # ------------------------------------------------------------------
    def create_batch_with_jobs(
        self,
        *,
        title_hint: str = "",
        content_type: str = "video",
        video_path: str = "",
        video_sha256: str = "",
        media_paths: list[str] | None = None,
        content_body: str = "",
        article_theme: str = "modern",
        group_ids: list[str] | None = None,
        jobs_spec: list[dict[str, Any]],
        cover_map: dict[str, str] | None = None,
        scheduled_at: str | None = None,
        ai_declaration: bool = False,
        allow_high_risk_auto_publish: bool = False,
        tag_overflow_policy: str = "strict",
        composer_snapshot: dict[str, Any] | None = None,
        allow_past_schedule: bool = False,
        initial_status: JobStatus = JobStatus.QUEUED,
    ) -> dict[str, Any]:
        if initial_status not in (JobStatus.DRAFT, JobStatus.VALIDATING, JobStatus.QUEUED):
            raise ValueError(
                f"initial_status must be draft, validating, or queued, got '{initial_status.value}'"
            )
        clean_ct = (content_type or "video").strip().lower()
        if clean_ct not in CONTENT_TYPE_LABELS:
            raise ValueError(f"Unsupported content_type: {clean_ct}")
        clean_media = [str(m).strip() for m in (media_paths or []) if str(m).strip()]
        clean_body = str(content_body or "")
        clean_theme = (article_theme or "modern").strip() or "modern"
        clean_group_ids = _dedupe_ids(group_ids)

        effective_path = video_path.strip()
        effective_sha = video_sha256.strip()
        if clean_ct == "video":
            if not effective_path:
                raise ValueError("video_path must not be empty")
            if not effective_sha:
                raise ValueError("video_sha256 must not be empty")
        elif clean_ct == "audio":
            if not effective_path:
                raise ValueError("音频投稿必须提供音频文件路径")
            if not effective_sha:
                p_audio = Path(effective_path).expanduser()
                if p_audio.is_file():
                    effective_sha = hashlib.sha256(p_audio.read_bytes()).hexdigest()
                else:
                    canonical = json.dumps(
                        {
                            "content_type": "audio",
                            "audio_path": effective_path,
                            "title": title_hint.strip(),
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                    effective_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        elif clean_ct == "image_note":
            if not clean_media:
                raise ValueError("图文投稿至少需要添加 1 张图片")
            if not effective_path:
                effective_path = clean_media[0]
            if not effective_sha:
                canonical = json.dumps(
                    {
                        "content_type": "image_note",
                        "media_paths": clean_media,
                        "title": title_hint.strip(),
                        "body": clean_body.strip(),
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                )
                effective_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        else:  # article
            if not clean_body.strip() and not effective_path:
                raise ValueError("文章正文不能为空")
            if not effective_sha:
                canonical = json.dumps(
                    {
                        "content_type": "article",
                        "title": title_hint.strip(),
                        "body": clean_body.strip(),
                        "theme": clean_theme,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                )
                effective_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        if not jobs_spec:
            raise ValueError("jobs_spec must contain at least one job")

        batch_id = _new_id("bat")
        now = _utc_now()
        seen_keys_in_batch: set[str] = set()

        with self.db.transaction() as conn:
            prepared_jobs: list[tuple[str, str, str, str, str]] = []
            for spec in jobs_spec:
                account_id = str(spec["account_id"]).strip()
                raw_plat = spec.get("platform")
                platform = str(raw_plat).strip().lower() if raw_plat else ""
                if not isinstance(spec.get("payload") or {}, dict):
                    raise ValueError("job payload must be a JSON object")
                raw_payload = dict(spec.get("payload") or {})
                payload = dict(raw_payload)

                if "tags" in payload and payload["tags"] is not None:
                    if not isinstance(payload["tags"], list) or any(
                        not isinstance(t, str) for t in payload["tags"]
                    ):
                        raise ValueError("payload.tags 必须为字符串列表")
                if "scheduled_at" in payload and payload["scheduled_at"] is not None and not isinstance(
                    payload["scheduled_at"], str
                ):
                    raise ValueError("payload.scheduled_at 必须为 ISO-8601 字符串")
                for _str_field in ("title", "description"):
                    if _str_field in payload and payload[_str_field] is not None and not isinstance(
                        payload[_str_field], str
                    ):
                        raise ValueError(f"payload.{_str_field} 必须为字符串")

                acc_row = conn.execute(
                    "SELECT id, platform FROM accounts WHERE id = ?", (account_id,)
                ).fetchone()
                if acc_row is None:
                    raise NotFoundError(f"Account not found: {account_id}")
                acc_platform = str(acc_row["platform"]).lower()
                if platform and platform != acc_platform:
                    raise ValueError(
                        f"任务平台「{platform}」与账号所属平台「{acc_platform}」不一致，已阻止创建"
                    )
                platform = acc_platform

                eff_tag_overflow = str(
                    payload.get("tag_overflow_policy") or tag_overflow_policy or "strict"
                ).strip().lower()
                if eff_tag_overflow == "auto_fit" and isinstance(payload.get("tags"), list):
                    tag_res = resolve_tags_for_platform(
                        platform,
                        payload["tags"],
                        policy="auto_fit",
                        content_type=clean_ct,
                    )
                    if tag_res["changed"]:
                        payload["original_tags"] = list(payload["tags"])
                        payload["tags_skipped"] = tag_res["skipped"]
                    payload["tags"] = tag_res["applied"]
                    payload["tag_overflow_policy"] = "auto_fit"

                policy = get_platform_policy(platform)
                if clean_ct not in policy.supported_content_types:
                    ct_label = CONTENT_TYPE_LABELS[clean_ct]
                    raise ValueError(f"{policy.label}暂不支持「{ct_label}」投稿")

                eff_sched = payload.get("scheduled_at") or scheduled_at
                has_eff_sched = eff_sched is not None and bool(str(eff_sched).strip())
                raw_mode = payload.get("publish_mode")
                has_explicit_mode = raw_mode is not None and bool(str(raw_mode).strip())
                if not has_explicit_mode:
                    eff_mode = "scheduled" if has_eff_sched else "automatic"
                else:
                    eff_mode = str(raw_mode).strip().lower()
                if eff_mode not in VALID_PUBLISH_MODES:
                    raise ValueError(
                        f"无效的发布模式「{eff_mode}」，仅支持 automatic / scheduled / manual"
                    )
                if has_explicit_mode and eff_mode == "automatic" and has_eff_sched:
                    raise ValueError(
                        "publish_mode='automatic' 不能同时设置定时时间 scheduled_at，请改用 publish_mode='scheduled' 或清空 scheduled_at"
                    )
                # Preserve legacy idempotency keys when callers omit publish_mode,
                # and drop whitespace-only values so dispatch/claim never diverge.
                if has_explicit_mode:
                    payload["publish_mode"] = eff_mode
                else:
                    payload.pop("publish_mode", None)
                if eff_mode == "manual":
                    payload["save_draft"] = True
                raw_assets = payload.get("article_assets")
                if raw_assets is not None:
                    if not isinstance(raw_assets, list) or any(
                        not (isinstance(a, str) or (isinstance(a, dict) and isinstance(a.get("path"), str)))
                        for a in raw_assets
                    ):
                        raise ValueError("article_assets 参数格式无效，必须为文件路径列表")
                    normalized_assets: list[str] = []
                    for a in raw_assets:
                        raw_p = a if isinstance(a, str) else a.get("path", "")
                        clean_p = str(raw_p).strip()
                        if clean_p:
                            normalized_assets.append(clean_p)
                    payload["article_assets"] = normalized_assets
                if clean_ct == "image_note" and platform == "x" and len(clean_media) > 4:
                    raise ValueError(f"X / Twitter 图文最多支持 4 张图片（当前 {len(clean_media)} 张）")
                if eff_mode == "scheduled":
                    _parse_and_validate_schedule(
                        eff_sched,
                        require_future=not allow_past_schedule,
                    )
                    payload["scheduled_at"] = str(eff_sched).strip()
                    payload["schedule_strategy"] = resolve_schedule_strategy(
                        platform, payload.get("schedule_strategy"), content_type=clean_ct
                    )

                is_dry_run = bool(payload.get("dry_run", False))
                wants_draft = bool(payload.get("save_draft", False)) or eff_mode == "manual"
                if wants_draft and not is_dry_run and not policy.supports_draft_for(clean_ct):
                    ct_label = CONTENT_TYPE_LABELS[clean_ct]
                    raise ValueError(
                        f"{policy.label} 暂不支持将「{ct_label}」保存至平台草稿箱，已阻止入队以防误公开发布"
                    )
                if not is_dry_run:
                    if initial_status is not JobStatus.DRAFT:
                        self.assert_no_profile_dir_conflict(account_id, conn=conn, action_label="创建发布任务")
                        self.assert_account_not_quarantined(account_id, conn=conn, action_label="创建发布任务")
                    req_channel = str(payload.get("channel_name") or "").strip()
                    if req_channel and not policy.supports_channel_name:
                        raise ValueError(
                            f"{policy.label} 暂不支持通过参数指定品牌频道/主页「{req_channel}」，已阻止提交"
                        )
                    if bool(payload.get("paid_promotion", False)) and not policy.supports_paid_promotion:
                        raise ValueError(
                            f"{policy.label} 暂不支持自动开启「付费推广声明」，已阻止提交"
                        )
                    eff_ai = bool(payload.get("ai_declaration", ai_declaration))
                    if (
                        eff_ai
                        and not policy.supports_ai_declaration_for(clean_ct)
                        and not bool(payload.get("allow_unsupported_ai_declaration", False))
                    ):
                        raise ValueError(
                            f"{policy.label} 暂不支持自动传递「AI 生成内容声明」，为避免漏标已阻止提交；请取消该项或在平台后台手动声明"
                        )
                is_unlocked = bool(allow_high_risk_auto_publish or payload.get("allow_high_risk_auto_publish", False))
                if not policy.auto_publish_enabled and not is_dry_run and not is_unlocked:
                    raise ValueError(
                        f"{policy.label}默认禁止自动发布以保护主号防风控；"
                        "请使用 dry_run 演练模式或显式设置 allow_high_risk_auto_publish=true"
                    )

                canonical_payload = _canonical_idempotency_payload(
                    payload,
                    platform=platform,
                    batch_scheduled_at=scheduled_at,
                )
                idem_key = compute_idempotency_key(effective_sha, account_id, platform, canonical_payload)
                legacy_idem_key = compute_idempotency_key(effective_sha, account_id, platform, raw_payload)
                if idem_key in seen_keys_in_batch or legacy_idem_key in seen_keys_in_batch:
                    raise DuplicateJobError(
                        existing_job_id="(within same batch)",
                        existing_status=initial_status.value,
                        idempotency_key=idem_key,
                    )
                existing = _find_duplicate_active_job(
                    conn,
                    video_sha256=effective_sha,
                    account_id=account_id,
                    platform=platform,
                    canonical_key=idem_key,
                    extra_keys=(legacy_idem_key,),
                )
                if existing is not None:
                    raise DuplicateJobError(
                        existing_job_id=existing["id"],
                        existing_status=existing["status"],
                        idempotency_key=idem_key,
                    )
                seen_keys_in_batch.add(idem_key)
                seen_keys_in_batch.add(legacy_idem_key)
                job_id = _new_id("job")
                payload_json = json.dumps(_stamp_json_v(payload), sort_keys=True, ensure_ascii=False)
                prepared_jobs.append((job_id, account_id, platform, payload_json, idem_key))

            conn.execute(
                """
                INSERT INTO publish_batches (
                    id, title_hint, content_type, video_path, video_sha256,
                    media_paths_json, content_body, article_theme, group_ids_json,
                    cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    title_hint,
                    clean_ct,
                    effective_path,
                    effective_sha,
                    json.dumps(clean_media, ensure_ascii=False),
                    clean_body,
                    clean_theme,
                    json.dumps(clean_group_ids, ensure_ascii=False),
                    json.dumps(cover_map or {}, ensure_ascii=False),
                    scheduled_at,
                    int(bool(ai_declaration)),
                    json.dumps(_stamp_json_v(composer_snapshot), ensure_ascii=False),
                    now,
                ),
            )

            for job_id, account_id, platform, payload_json, idem_key in prepared_jobs:
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, payload_json, status,
                        idempotency_key, clicked_publish, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        job_id,
                        batch_id,
                        account_id,
                        platform,
                        payload_json,
                        initial_status.value,
                        idem_key,
                        now,
                        now,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    f"Job created with status '{initial_status.value}'",
                    ts=now,
                )

            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

        assert batch_row is not None
        result = _row_to_batch(batch_row)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()
        result = _row_to_batch(batch_row)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result

    def get_job(self, job_id: str) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM publish_jobs WHERE id = ?", (job_id,))
        if row is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return _row_to_job(row)

    def list_jobs(
        self,
        *,
        batch_id: str | None = None,
        status: JobStatus | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if batch_id is not None:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        sql = "SELECT * FROM publish_jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at ASC, id ASC"
        rows = self.db.fetchall(sql, tuple(params))
        return [_row_to_job(r) for r in rows]

    def get_job_logs(self, job_id: str) -> list[dict[str, Any]]:
        self.get_job(job_id)  # Ensure job exists
        rows = self.db.fetchall(
            "SELECT * FROM job_logs WHERE job_id = ? ORDER BY id ASC", (job_id,)
        )
        return [_row_to_log(r) for r in rows]

    # ------------------------------------------------------------------
    # State machine transitions
    # ------------------------------------------------------------------
    def transition_job(
        self,
        job_id: str,
        target_status: JobStatus,
        *,
        error_code: ErrorCode | None = None,
        error_detail: str | None = None,
        work_id: str | None = None,
        work_url: str | None = None,
        lease_until: str | None = None,
        log_level: str = "info",
        log_message: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            clicked_publish = bool(row["clicked_publish"])
            validate_transition(
                current,
                target_status,
                clicked_publish=clicked_publish,
            )

            next_lease = lease_until if target_status in (JobStatus.RUNNING, JobStatus.WAITING_HUMAN) else None
            if target_status is JobStatus.SUCCESS:
                batch_sched_row = conn.execute(
                    "SELECT scheduled_at FROM publish_batches WHERE id = ?",
                    (row["batch_id"],),
                ).fetchone()
                batch_sched = batch_sched_row["scheduled_at"] if batch_sched_row else None
                jp = json.loads(row["payload_json"] or "{}")
                if not _is_draft_payload(jp) and effective_publish_mode(jp, batch_sched) != "scheduled":
                    jp["published_at"] = now
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            payload_json = ?,
                            error_code = COALESCE(?, error_code),
                            error_detail = COALESCE(?, error_detail),
                            work_id = COALESCE(?, work_id),
                            work_url = COALESCE(?, work_url),
                            lease_until = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            target_status.value,
                            json.dumps(jp, sort_keys=True, ensure_ascii=False),
                            error_code.value if error_code is not None else None,
                            error_detail,
                            work_id,
                            work_url,
                            next_lease,
                            now,
                            job_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = COALESCE(?, error_code),
                            error_detail = COALESCE(?, error_detail),
                            work_id = COALESCE(?, work_id),
                            work_url = COALESCE(?, work_url),
                            lease_until = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            target_status.value,
                            error_code.value if error_code is not None else None,
                            error_detail,
                            work_id,
                            work_url,
                            next_lease,
                            now,
                            job_id,
                        ),
                    )
            else:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = COALESCE(?, error_code),
                        error_detail = COALESCE(?, error_detail),
                        work_id = COALESCE(?, work_id),
                        work_url = COALESCE(?, work_url),
                        lease_until = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        target_status.value,
                        error_code.value if error_code is not None else None,
                        error_detail,
                        work_id,
                        work_url,
                        next_lease,
                        now,
                        job_id,
                    ),
                )
            self._append_log(
                conn,
                job_id,
                log_level,
                log_message or f"Status transitioned '{current.value}' -> '{target_status.value}'",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def mark_commit_point(
        self,
        job_id: str,
        message: str = "即将点击发布按钮",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.RUNNING:
                raise InvalidTransitionError(
                    f"Cannot mark commit_point while job status is '{row['status']}'"
                )
            conn.execute(
                "UPDATE publish_jobs SET clicked_publish = 1, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", f"commit_point: {message}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def enter_waiting_human(
        self,
        job_id: str,
        reason: str,
        message: str,
    ) -> dict[str, Any]:
        return self.transition_job(
            job_id,
            JobStatus.WAITING_HUMAN,
            log_level="warning",
            log_message=f"waiting_human ({reason}): {message}",
        )

    def resume_from_waiting_human(
        self,
        job_id: str,
        *,
        lease_until: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.WAITING_HUMAN:
                raise InvalidTransitionError(
                    f"Only waiting_human jobs can resume, got '{current.value}'"
                )
            validate_transition(current, JobStatus.RUNNING, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, lease_until, now, job_id),
            )
            self._append_log(conn, job_id, "info", "Resumed from waiting_human -> running", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def timeout_waiting_human(
        self,
        job_id: str,
        detail: str = "Human verification timed out",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.WAITING_HUMAN:
                raise InvalidTransitionError(
                    f"Only waiting_human jobs can time out, got '{current.value}'"
                )
            if row["clicked_publish"]:
                target = JobStatus.UNKNOWN
                err_code = None
                msg = f"waiting_human timed out after commit point -> unknown: {detail}"
            else:
                target = JobStatus.FAILED
                err_code = ErrorCode.AUTH_REQUIRED.value
                msg = f"waiting_human timed out -> failed:auth_required: {detail}"
            validate_transition(current, target, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_code = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (target.value, err_code, detail, now, job_id),
            )
            self._append_log(conn, job_id, "warning", msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def handle_runner_crash(
        self,
        job_id: str,
        detail: str,
        *,
        error_code: ErrorCode = ErrorCode.ENGINE_BUG,
        ambiguous: bool = False,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.RUNNING:
                raise InvalidTransitionError(
                    f"handle_runner_crash only applies to running jobs, got '{current.value}'"
                )
            if row["clicked_publish"] or ambiguous:
                target = JobStatus.UNKNOWN
                err_code_val = error_code.value if not row["clicked_publish"] else None
                msg = f"Runner crashed/disconnected -> unknown: {detail}"
            else:
                target = JobStatus.FAILED
                err_code_val = error_code.value
                msg = f"Runner crashed before commit point -> failed:{err_code_val}: {detail}"
            validate_transition(current, target, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_code = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (target.value, err_code_val, detail, now, job_id),
            )
            self._append_log(conn, job_id, "error", msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def resolve_unknown_job(
        self,
        job_id: str,
        resolution: JobStatus,
        *,
        work_id: str | None = None,
        work_url: str | None = None,
        error_code: ErrorCode | None = None,
        error_detail: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            existing_payload = json.loads(row["payload_json"] or "{}")
            if existing_payload.get("draft_publishing_in_progress"):
                raise InvalidTransitionError(
                    "平台草稿发布仍在进行中，请等待本次执行结束后再人工核对"
                )
            validate_transition(
                current,
                resolution,
                manual_resolution=True,
                clicked_publish=bool(row["clicked_publish"]),
            )
            if resolution is JobStatus.FAILED:
                payload = dict(existing_payload)
                payload_changed = _clear_attention_dismissed(payload)
                for _k in (
                    "draft_publish_uncertain",
                    "draft_publishing_in_progress",
                    "draft_publish_committed",
                    "draft_publish_attempt_id",
                ):
                    if payload.pop(_k, None) is not None:
                        payload_changed = True
                if payload_changed:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            payload_json = ?,
                            error_code = ?,
                            error_detail = ?,
                            clicked_publish = 0,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            json.dumps(payload, sort_keys=True, ensure_ascii=False),
                            error_code.value if error_code is not None else None,
                            error_detail or note or "Manually marked failed after verification",
                            now,
                            job_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = ?,
                            error_detail = ?,
                            clicked_publish = 0,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            error_code.value if error_code is not None else None,
                            error_detail or note or "Manually marked failed after verification",
                            now,
                            job_id,
                        ),
                    )
            else:
                payload = dict(existing_payload)
                dismiss_cleared = _clear_attention_dismissed(payload)
                is_draft_uncertain = bool(
                    payload.get("draft_publish_uncertain")
                    or payload.get("draft_publish_committed")
                    or payload.get("draft_publishing_in_progress")
                )
                if is_draft_uncertain:
                    payload.pop("draft_publish_uncertain", None)
                    payload.pop("draft_publishing_in_progress", None)
                    payload.pop("draft_publish_committed", None)
                    payload.pop("draft_publish_attempt_id", None)
                    payload["origin_save_draft"] = True
                    payload["save_draft"] = False
                    payload["draft_published"] = True
                    payload["draft_published_at"] = now
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            payload_json = ?,
                            work_id = COALESCE(?, work_id),
                            work_url = COALESCE(?, work_url),
                            error_code = NULL,
                            error_detail = NULL,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.SUCCESS.value,
                            json.dumps(payload, sort_keys=True, ensure_ascii=False),
                            work_id,
                            work_url,
                            now,
                            job_id,
                        ),
                    )
                else:
                    batch_sched_row = conn.execute(
                        "SELECT scheduled_at FROM publish_batches WHERE id = ?",
                        (row["batch_id"],),
                    ).fetchone()
                    batch_sched = batch_sched_row["scheduled_at"] if batch_sched_row else None
                    if not _is_draft_payload(payload) and effective_publish_mode(payload, batch_sched) != "scheduled":
                        payload["published_at"] = now
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status = ?,
                                payload_json = ?,
                                work_id = COALESCE(?, work_id),
                                work_url = COALESCE(?, work_url),
                                error_code = NULL,
                                error_detail = NULL,
                                lease_until = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                JobStatus.SUCCESS.value,
                                json.dumps(payload, sort_keys=True, ensure_ascii=False),
                                work_id,
                                work_url,
                                now,
                                job_id,
                            ),
                        )
                    elif dismiss_cleared:
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status = ?,
                                payload_json = ?,
                                work_id = COALESCE(?, work_id),
                                work_url = COALESCE(?, work_url),
                                error_code = NULL,
                                error_detail = NULL,
                                lease_until = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                JobStatus.SUCCESS.value,
                                json.dumps(payload, sort_keys=True, ensure_ascii=False),
                                work_id,
                                work_url,
                                now,
                                job_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status = ?,
                                work_id = COALESCE(?, work_id),
                                work_url = COALESCE(?, work_url),
                                error_code = NULL,
                                error_detail = NULL,
                                lease_until = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (JobStatus.SUCCESS.value, work_id, work_url, now, job_id),
                        )
            suffix = f" ({note})" if note else ""
            self._append_log(
                conn,
                job_id,
                "info",
                f"Manually resolved unknown -> '{resolution.value}'{suffix}",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def cancel_job(self, job_id: str, reason: str = "Cancelled by user") -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current not in CANCELLABLE_STATUSES:
                raise InvalidTransitionError(
                    f"Job in status '{current.value}' cannot be cancelled"
                )
            validate_transition(
                current,
                JobStatus.CANCELLED,
                clicked_publish=bool(row["clicked_publish"]),
            )
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.CANCELLED.value, reason, now, job_id),
            )
            self._append_log(conn, job_id, "info", f"Job cancelled: {reason}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def dismiss_job_attention(self, job_id: str, *, reason: str = "") -> dict[str, Any]:
        """Dismiss attention reminder for an unresolved failed, unknown, or unconfirmed job."""
        now = _utc_now()
        clean_reason = reason.strip()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            job = _row_to_job(row)
            is_eligible = (
                (not _is_job_dry_run(job))
                and (
                    job["status"] in (JobStatus.FAILED.value, JobStatus.UNKNOWN.value)
                    or _is_job_unconfirmed(job)
                )
            )
            if not is_eligible:
                raise InvalidTransitionError("仅正式投稿的失败、待核对或未确认任务支持忽略提醒")
            payload = dict(job.get("payload") or {})
            if bool(payload.get("attention_dismissed", False)):
                if clean_reason and payload.get("attention_dismissed_reason") != clean_reason:
                    payload["attention_dismissed_reason"] = clean_reason
                    conn.execute(
                        "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                    )
                    updated = self._fetch_job_row(conn, job_id)
                    return _row_to_job(updated)
                return job
            payload["attention_dismissed"] = True
            payload["attention_dismissed_at"] = now
            if clean_reason:
                payload["attention_dismissed_reason"] = clean_reason
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
            )
            log_msg = (
                f"已忽略该任务异常提醒（{clean_reason}）"
                if clean_reason
                else "已忽略该任务异常提醒"
            )
            self._append_log(conn, job_id, "info", log_msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def restore_job_attention(self, job_id: str) -> dict[str, Any]:
        """Restore attention reminder for a previously dismissed job."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if _clear_attention_dismissed(payload):
                conn.execute(
                    "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                )
                self._append_log(conn, job_id, "info", "已恢复该任务异常提醒", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def bulk_dismiss_job_attention(
        self,
        *,
        job_ids: list[str] | None = None,
        batch_ids: list[str] | None = None,
        all_attention: bool = False,
        reason: str = "",
    ) -> dict[str, Any]:
        """Bulk-dismiss attention reminders while preserving records and skipping waiting_human."""
        clean_job_ids = [str(j).strip() for j in (job_ids or []) if str(j).strip()]
        clean_batch_ids = [str(b).strip() for b in (batch_ids or []) if str(b).strip()]
        if not all_attention and not clean_job_ids and not clean_batch_ids:
            raise ValueError("必须指定 all_attention、job_ids 或 batch_ids")

        now = _utc_now()
        clean_reason = reason.strip()
        dismissed_job_ids: list[str] = []
        skipped_waiting_human = 0
        skipped_other = 0

        with self.db.transaction() as conn:
            rows_by_id: dict[str, sqlite3.Row] = {}
            if all_attention:
                for r in conn.execute("SELECT * FROM publish_jobs").fetchall():
                    rows_by_id[str(r["id"])] = r
            if clean_job_ids:
                placeholders = ", ".join("?" for _ in clean_job_ids)
                for r in conn.execute(
                    f"SELECT * FROM publish_jobs WHERE id IN ({placeholders})",
                    tuple(clean_job_ids),
                ).fetchall():
                    rows_by_id[str(r["id"])] = r
            if clean_batch_ids:
                placeholders = ", ".join("?" for _ in clean_batch_ids)
                for r in conn.execute(
                    f"SELECT * FROM publish_jobs WHERE batch_id IN ({placeholders})",
                    tuple(clean_batch_ids),
                ).fetchall():
                    rows_by_id[str(r["id"])] = r

            for r in rows_by_id.values():
                job = _row_to_job(r)
                if _is_job_dry_run(job):
                    skipped_other += 1
                    continue
                if job["status"] == JobStatus.WAITING_HUMAN.value:
                    skipped_waiting_human += 1
                    continue
                if not _is_job_dismissible_attention(job):
                    skipped_other += 1
                    continue
                payload = dict(job.get("payload") or {})
                payload["attention_dismissed"] = True
                payload["attention_dismissed_at"] = now
                if clean_reason:
                    payload["attention_dismissed_reason"] = clean_reason
                conn.execute(
                    "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job["id"]),
                )
                log_msg = (
                    f"已批量忽略该任务异常提醒（{clean_reason}）"
                    if clean_reason
                    else "已批量忽略该任务异常提醒"
                )
                self._append_log(conn, job["id"], "info", log_msg, ts=now)
                dismissed_job_ids.append(job["id"])

        return {
            "dismissed_job_ids": dismissed_job_ids,
            "skipped_waiting_human": skipped_waiting_human,
            "skipped_other": skipped_other,
        }

    def pause_job(self, job_id: str, reason: str = "用户暂停排期") -> dict[str, Any]:
        """Pause a queued job so the scheduler skips it until resumed or rescheduled."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.QUEUED:
                raise InvalidTransitionError(
                    f"仅排队中（queued）的任务可暂停（当前状态：{current.value}）"
                )
            conn.execute(
                "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", f"任务已暂停：{reason}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def resume_job(self, job_id: str) -> dict[str, Any]:
        """Resume a paused queued job after validating its schedule is still in the future."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.QUEUED:
                raise InvalidTransitionError(
                    f"仅排队中（queued）的已暂停任务可恢复（当前状态：{current.value}）"
                )
            self.assert_no_profile_dir_conflict(str(row["account_id"]), conn=conn, action_label="恢复任务")
            payload = json.loads(row["payload_json"] or "{}")
            if not bool(payload.get("dry_run", False)):
                self.assert_account_not_quarantined(str(row["account_id"]), conn=conn, action_label="恢复任务")
                acc_plat_row = conn.execute(
                    "SELECT platform FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_plat_row is None or str(acc_plat_row["platform"]).lower() != str(row["platform"]).lower():
                    raise ValueError("任务平台与账号所属平台不一致，已阻止恢复任务")
            batch_row = conn.execute(
                "SELECT scheduled_at FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            batch_sched = batch_row["scheduled_at"] if batch_row else None
            eff_sched = resolve_job_scheduled_at(payload, batch_sched)
            eff_mode = _effective_publish_mode(payload, batch_sched)
            if eff_mode == "scheduled":
                try:
                    _parse_and_validate_schedule(eff_sched, require_future=True)
                except ValueError as exc:
                    raise ValueError(
                        "原定定时时间已过或无效，请先点击「改期」设置新时间后再继续"
                    ) from exc
            conn.execute(
                "UPDATE publish_jobs SET paused = 0, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", "任务已恢复排期", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def claim_queued_job(
        self,
        job_id: str,
        *,
        lease_until: str,
        expected_scheduled_at: str | None,
        expected_publish_mode: str,
        log_message: str,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Atomically verify paused/schedule snapshot and claim a queued job as running.

        Returns (running_job, fresh_batch) on success, or None if the job was paused,
        cancelled, already claimed, or rescheduled since the scheduler snapshot.
        """
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.QUEUED:
                return None
            if "paused" in row.keys() and bool(row["paused"]):
                return None
            conflicts = self.get_profile_dir_conflict(str(row["account_id"]), conn=conn)
            if conflicts:
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                    (now, job_id),
                )
                self._append_log(
                    conn,
                    job_id,
                    "error",
                    f"检测到与「{'、'.join(conflicts)}」共用 Profile 目录，已自动暂停并阻止执行",
                    ts=now,
                )
                return None
            payload = json.loads(row["payload_json"] or "{}")
            if not bool(payload.get("dry_run", False)):
                acc_q = conn.execute(
                    "SELECT platform, health_status FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_q is None or str(acc_q["health_status"]) == "auth_required":
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                        (now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "error",
                        "账号处于待核验/隔离状态（auth_required），已自动暂停并阻止发布",
                        ts=now,
                    )
                    return None
                if str(acc_q["platform"]).lower() != str(row["platform"]).lower():
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                        (now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "error",
                        f"任务平台（{row['platform']}）与账号平台（{acc_q['platform']}）不一致，已自动暂停并阻止发布",
                        ts=now,
                    )
                    return None
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            if batch_row is None:
                return None
            cur_sched = resolve_job_scheduled_at(payload, batch_row["scheduled_at"])
            cur_mode = _effective_publish_mode(payload, batch_row["scheduled_at"])
            if cur_mode != expected_publish_mode:
                return None
            if (cur_sched or None) != (expected_scheduled_at or None):
                return None
            validate_transition(
                JobStatus.QUEUED,
                JobStatus.RUNNING,
                clicked_publish=bool(row["clicked_publish"]),
            )
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, lease_until, now, job_id),
            )
            self._append_log(conn, job_id, "info", log_message, ts=now)
            updated_row = self._fetch_job_row(conn, job_id)
            job_out = _row_to_job(updated_row)
            batch_out = _row_to_batch(batch_row)
        return job_out, batch_out

    def fail_queued_job_if_matches(
        self,
        job_id: str,
        *,
        expected_scheduled_at: str | None,
        expected_publish_mode: str,
        detail: str,
    ) -> dict[str, Any] | None:
        """Atomically transition a queued job to failed only if its pause/schedule snapshot still matches."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.QUEUED:
                return None
            if "paused" in row.keys() and bool(row["paused"]):
                return None
            batch_row = conn.execute(
                "SELECT scheduled_at FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            batch_sched = batch_row["scheduled_at"] if batch_row else None
            payload = json.loads(row["payload_json"] or "{}")
            cur_sched = resolve_job_scheduled_at(payload, batch_sched)
            cur_mode = _effective_publish_mode(payload, batch_sched)
            if cur_mode != expected_publish_mode:
                return None
            if (cur_sched or None) != (expected_scheduled_at or None):
                return None
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?,
                    error_code = ?,
                    error_detail = ?,
                    lease_until = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.FAILED.value, ErrorCode.USER_INPUT.value, detail, now, job_id),
            )
            self._append_log(conn, job_id, "warning", detail, ts=now)
            updated_row = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated_row)

    def claim_draft_publish(self, job_id: str) -> dict[str, Any]:
        """Atomically persist an in-progress claim and attempt ID before publishing a platform draft."""
        now = _utc_now()
        attempt_id = _new_id("dpa")
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            job = _row_to_job(row)
            payload = dict(job.get("payload") or {})
            if not _is_job_dry_run(job):
                if payload.get("draft_published"):
                    raise InvalidTransitionError("该平台草稿已正式发布，请勿重复操作")
                if payload.get("draft_publish_uncertain") or job["status"] == JobStatus.UNKNOWN.value:
                    raise InvalidTransitionError("该草稿发布结果待核对（unknown），请先到平台核验后再决定后续操作")
                if payload.get("draft_publishing_in_progress"):
                    raise InvalidTransitionError("该平台草稿正在发布中，请勿重复提交")
                if not _is_draft_payload(payload):
                    raise InvalidTransitionError("该任务不是待发布的平台草稿")
                if job["status"] != JobStatus.SUCCESS.value:
                    raise InvalidTransitionError("仅已成功存入平台草稿箱的任务允许正式发布，请先核对或重新存稿")
                batch_row = conn.execute(
                    "SELECT video_sha256 FROM publish_batches WHERE id = ?",
                    (row["batch_id"],),
                ).fetchone()
                if batch_row is not None:
                    pub_canon = _public_idempotency_payload_from_draft(
                        payload, platform=str(row["platform"])
                    )
                    pub_key = compute_idempotency_key(
                        str(batch_row["video_sha256"]),
                        str(row["account_id"]),
                        str(row["platform"]),
                        pub_canon,
                    )
                    conflict = _find_duplicate_active_job(
                        conn,
                        video_sha256=str(batch_row["video_sha256"]),
                        account_id=str(row["account_id"]),
                        platform=str(row["platform"]),
                        canonical_key=pub_key,
                        exclude_job_id=job_id,
                    )
                    if conflict is not None:
                        raise DuplicateJobError(
                            existing_job_id=conflict["id"],
                            existing_status=conflict["status"],
                            idempotency_key=pub_key,
                        )
            payload["draft_publishing_in_progress"] = True
            payload["draft_publish_attempt_id"] = attempt_id
            payload.pop("draft_publish_committed", None)
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
            )
            self._append_log(conn, job_id, "info", "开始正式发布平台草稿（已锁定防止重复操作）", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def mark_draft_publish_commit_point(
        self,
        job_id: str,
        message: str = "即将点击发布草稿",
        *,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist post-commit uncertainty immediately so crashes cannot allow duplicate draft publish."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if not payload.get("draft_publishing_in_progress"):
                return _row_to_job(row)
            if attempt_id is not None and payload.get("draft_publish_attempt_id") != attempt_id:
                return _row_to_job(row)
            payload["draft_publish_committed"] = True
            payload["draft_publish_uncertain"] = True
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    status = ?,
                    clicked_publish = 1,
                    error_detail = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    JobStatus.UNKNOWN.value,
                    message,
                    now,
                    job_id,
                ),
            )
            self._append_log(conn, job_id, "info", f"draft_commit_point: {message}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    @staticmethod
    def _validate_retry_schedule(
        platform: str,
        payload: dict[str, Any],
        batch_scheduled_at: str | None,
    ) -> str | None:
        if bool(payload.get("dry_run", False)):
            return None
        eff_mode = effective_publish_mode(payload, batch_scheduled_at)
        if eff_mode != "scheduled":
            return None
        eff_sched = resolve_job_scheduled_at(payload, batch_scheduled_at)
        check = validate_publish_payload(
            platform,
            content_type=str(payload.get("content_type") or "video"),
            title=str(payload.get("title") or "retry"),
            publish_mode="scheduled",
            schedule_strategy=payload.get("schedule_strategy"),
            scheduled_at=eff_sched,
        )
        for err in check.get("errors") or []:
            if "定时发布" in str(err):
                return str(err)
        return None

    def retry_job(self, job_id: str, *, switch_to_immediate: bool = False) -> dict[str, Any]:
        """Explicitly requeue a failed job. Never retries unknown/success/other states."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if payload.get("draft_publishing_in_progress"):
                raise InvalidTransitionError("平台草稿正在发布中，无法重试")
            if payload.get("draft_published"):
                raise InvalidTransitionError("该平台草稿已正式发布，请勿重试以免重复投稿")
            current = JobStatus(row["status"])
            validate_transition(
                current,
                JobStatus.QUEUED,
                allow_retry=True,
                clicked_publish=bool(row["clicked_publish"]),
            )
            self.assert_no_profile_dir_conflict(str(row["account_id"]), conn=conn, action_label="重试任务")
            if not bool(payload.get("dry_run", False)):
                self.assert_account_not_quarantined(str(row["account_id"]), conn=conn, action_label="重试任务")
                acc_plat_row = conn.execute(
                    "SELECT platform FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_plat_row is None or str(acc_plat_row["platform"]).lower() != str(row["platform"]).lower():
                    raise ValueError("任务平台与账号所属平台不一致，已阻止重试任务")
            batch_row = conn.execute(
                "SELECT video_sha256, scheduled_at FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            assert batch_row is not None
            eff_batch_sched = batch_row["scheduled_at"]
            payload_updated = _clear_attention_dismissed(payload)
            if switch_to_immediate:
                payload["publish_mode"] = "automatic"
                payload["scheduled_at"] = None
                payload["schedule_cleared"] = True
                payload.pop("schedule_strategy", None)
                eff_batch_sched = None
                payload_updated = True
            else:
                sched_err = self._validate_retry_schedule(str(row["platform"]), payload, eff_batch_sched)
                if sched_err:
                    raise ValueError(f"{sched_err}；请点击「改为立即发布并重投」或重新设置定时时间")
            canon_retry_payload = _canonical_idempotency_payload(
                payload,
                platform=str(row["platform"]),
                batch_scheduled_at=eff_batch_sched,
            )
            canon_retry_key = compute_idempotency_key(
                str(batch_row["video_sha256"]),
                str(row["account_id"]),
                str(row["platform"]),
                canon_retry_payload,
            )
            conflict = _find_duplicate_active_job(
                conn,
                video_sha256=str(batch_row["video_sha256"]),
                account_id=str(row["account_id"]),
                platform=str(row["platform"]),
                canonical_key=canon_retry_key,
                extra_keys=(str(row["idempotency_key"]),),
                exclude_job_id=job_id,
            )
            if conflict is not None:
                raise DuplicateJobError(
                    existing_job_id=conflict["id"],
                    existing_status=conflict["status"],
                    idempotency_key=canon_retry_key,
                )
            if payload_updated:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        payload_json = ?,
                        idempotency_key = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.QUEUED.value,
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        canon_retry_key,
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    "Job switched to immediate publish and retried: failed -> queued",
                    ts=now,
                )
            else:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.QUEUED.value, now, job_id),
                )
                self._append_log(conn, job_id, "info", "Job explicitly retried: failed -> queued", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def retry_failed_in_batch(self, batch_id: str) -> dict[str, Any]:
        """Retry ONLY failed jobs in a batch; explicitly skip success, unknown, and all others."""
        now = _utc_now()
        retried_job_ids: list[str] = []
        skipped: list[dict[str, str]] = []

        with self.db.transaction() as conn:
            batch_row = conn.execute(
                "SELECT id, video_sha256, scheduled_at FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")

            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

            for row in job_rows:
                job_id = row["id"]
                status = JobStatus(row["status"])
                payload = json.loads(row["payload_json"] or "{}")
                if payload.get("draft_publishing_in_progress"):
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": "平台草稿正在发布中，无法重试"}
                    )
                    continue
                if payload.get("draft_published"):
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": "该平台草稿已正式发布，请勿重试以免重复投稿"}
                    )
                    continue
                if status is JobStatus.FAILED and payload.get("attention_dismissed"):
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": "该失败任务已忽略，如需补投请单条点击「重新投稿」",
                        }
                    )
                    continue
                if status is not JobStatus.FAILED:
                    reason = (
                        "unknown status requires manual verification; never auto-retried"
                        if status is JobStatus.UNKNOWN
                        else f"status is '{status.value}', only 'failed' jobs are retried"
                    )
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": reason}
                    )
                    continue

                sched_err = self._validate_retry_schedule(
                    str(row["platform"]),
                    payload,
                    batch_row["scheduled_at"],
                )
                if sched_err:
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": f"{sched_err}，请改为立即发布或重新设置时间",
                        }
                    )
                    continue

                canon_retry_payload = _canonical_idempotency_payload(
                    payload,
                    platform=str(row["platform"]),
                    batch_scheduled_at=batch_row["scheduled_at"],
                )
                canon_retry_key = compute_idempotency_key(
                    str(batch_row["video_sha256"]),
                    str(row["account_id"]),
                    str(row["platform"]),
                    canon_retry_payload,
                )
                conflict = _find_duplicate_active_job(
                    conn,
                    video_sha256=str(batch_row["video_sha256"]),
                    account_id=str(row["account_id"]),
                    platform=str(row["platform"]),
                    canonical_key=canon_retry_key,
                    extra_keys=(str(row["idempotency_key"]),),
                    exclude_job_id=job_id,
                )
                if conflict is not None:
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": (
                                f"active duplicate job {conflict['id']} exists "
                                f"with status '{conflict['status']}'"
                            ),
                        }
                    )
                    continue

                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.QUEUED.value, now, job_id),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    "Job retried via batch retry-failed: failed -> queued",
                    ts=now,
                )
                retried_job_ids.append(job_id)

        return {"batch_id": batch_id, "retried_job_ids": retried_job_ids, "skipped": skipped}

    # ------------------------------------------------------------------
    # AI providers (stores API keys in 0600 ai_secrets.json, never in SQLite/API responses)
    # ------------------------------------------------------------------
    def _ai_secrets_path(self) -> Path:
        return Path(self.db.db_path).parent / "ai_secrets.json"

    def _load_ai_secrets(self) -> dict[str, str]:
        p = self._ai_secrets_path()
        if not p.is_file():
            return {}
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}
        except Exception:
            pass
        return {}

    def _save_ai_secrets(self, secrets_map: dict[str, str]) -> None:
        write_secure_file(
            self._ai_secrets_path(),
            json.dumps(secrets_map, indent=2, ensure_ascii=False) + "\n",
            mode=0o600,
        )

    def _enrich_ai_provider(
        self, row_dict: dict[str, Any], secrets_map: dict[str, str] | None = None
    ) -> dict[str, Any]:
        smap = secrets_map if secrets_map is not None else self._load_ai_secrets()
        raw_key = smap.get(row_dict["id"], "")
        return {
            **row_dict,
            "has_api_key": bool(raw_key),
            "api_key_masked": mask_api_key(raw_key) if raw_key else None,
        }

    def upsert_ai_provider(
        self,
        *,
        provider_id: str | None = None,
        name: str,
        kind: str,
        base_url: str = "",
        model: str = "",
        keychain_ref: str = "",
        api_key: str | None = None,
        clear_api_key: bool = False,
        enabled: bool = True,
    ) -> dict[str, Any]:
        pid = provider_id or _new_id("aip")
        clean_base_url = str(base_url or "").strip()
        if clean_base_url:
            # Validate scheme/host early while preserving user-provided base_url
            normalize_chat_completions_url(clean_base_url)
        clean_model = str(model or "").strip()

        existing = self.db.fetchone("SELECT * FROM ai_providers WHERE id = ?", (pid,))
        secrets_map = self._load_ai_secrets()
        effective_ref = keychain_ref
        if clear_api_key:
            secrets_map.pop(pid, None)
            self._save_ai_secrets(secrets_map)
            effective_ref = ""
        elif api_key is not None and str(api_key).strip():
            secrets_map[pid] = str(api_key).strip()
            self._save_ai_secrets(secrets_map)
            effective_ref = f"local_secret:{pid}"
        elif existing is not None and not keychain_ref:
            effective_ref = str(existing["keychain_ref"] or "")

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_providers (id, name, kind, base_url, model, keychain_ref, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    kind = excluded.kind,
                    base_url = excluded.base_url,
                    model = excluded.model,
                    keychain_ref = excluded.keychain_ref,
                    enabled = excluded.enabled
                """,
                (pid, name, kind, clean_base_url, clean_model, effective_ref, int(bool(enabled))),
            )
            row = conn.execute("SELECT * FROM ai_providers WHERE id = ?", (pid,)).fetchone()
        assert row is not None
        return self._enrich_ai_provider(_row_to_ai_provider(row), secrets_map)

    def delete_ai_provider(self, provider_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM ai_providers WHERE id = ?", (provider_id,))
        secrets_map = self._load_ai_secrets()
        if provider_id in secrets_map:
            secrets_map.pop(provider_id, None)
            self._save_ai_secrets(secrets_map)

    def list_ai_providers(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM ai_providers ORDER BY id ASC")
        secrets_map = self._load_ai_secrets()
        return [self._enrich_ai_provider(_row_to_ai_provider(r), secrets_map) for r in rows]

    def test_ai_provider(
        self,
        *,
        provider_id: str | None = None,
        base_url: str = "",
        model: str = "",
        api_key: str | None = None,
    ) -> dict[str, Any]:
        secrets_map = self._load_ai_secrets()
        resolved_base = str(base_url or "").strip()
        resolved_model = str(model or "").strip()
        resolved_key = str(api_key or "").strip()
        if provider_id:
            row = self.db.fetchone("SELECT * FROM ai_providers WHERE id = ?", (provider_id,))
            if row is not None:
                if not resolved_base:
                    resolved_base = str(row["base_url"] or "")
                if not resolved_model:
                    resolved_model = str(row["model"] or "")
                if not resolved_key:
                    resolved_key = secrets_map.get(provider_id, "")
        return test_openai_compatible_provider(
            base_url=resolved_base or DEFAULT_DEEPSEEK_BASE_URL,
            api_key=resolved_key,
            model=resolved_model or DEFAULT_DEEPSEEK_MODEL,
        )

    def optimize_publish_content(
        self,
        *,
        content_type: str = "video",
        scope: str = "all",
        mode: str = "auto",
        polish_common: bool = True,
        provider_id: str | None = None,
        title: str = "",
        short_title: str = "",
        description: str = "",
        tags: list[str] | None = None,
        category: str = "",
        platforms: list[str] | None = None,
    ) -> dict[str, Any]:
        uniq_platforms: list[str] = []
        seen_p: set[str] = set()
        for p in platforms or []:
            pk = str(p or "").strip().lower()
            if pk and pk not in seen_p:
                seen_p.add(pk)
                uniq_platforms.append(pk)

        def _run_rule_fallback(reason: str | None = None) -> dict[str, Any]:
            by_plat: dict[str, dict[str, Any]] = {}
            for pk in uniq_platforms:
                by_plat[pk] = optimize_platform_rules(
                    pk,
                    content_type=content_type,
                    title=title,
                    short_title=short_title,
                    description=description,
                    tags=tags,
                    category=category,
                )
            return {
                "used_engine": "rule",
                "provider_name": None,
                "model": None,
                "fallback_reason": reason,
                "common": None,
                "by_platform": by_plat,
            }

        if mode == "rule":
            return _run_rule_fallback()

        secrets_map = self._load_ai_secrets()
        rows = self.db.fetchall("SELECT * FROM ai_providers ORDER BY id ASC")
        chosen: sqlite3.Row | None = None
        if provider_id:
            for r in rows:
                if r["id"] == provider_id and bool(r["enabled"]) and secrets_map.get(r["id"]):
                    chosen = r
                    break
        if chosen is None:
            for r in rows:
                if bool(r["enabled"]) and secrets_map.get(r["id"]):
                    chosen = r
                    break

        if chosen is None:
            if mode == "ai":
                raise ValueError("请先在「AI 模型配置」中填写并启用 API Key（默认支持 DeepSeek）")
            return _run_rule_fallback("尚未配置 AI API Key，已使用本地规则引擎智能精简")

        try:
            ai_res = optimize_publish_with_ai(
                base_url=str(chosen["base_url"] or DEFAULT_DEEPSEEK_BASE_URL),
                api_key=secrets_map[chosen["id"]],
                model=str(chosen["model"] or DEFAULT_DEEPSEEK_MODEL),
                content_type=content_type,
                title=title,
                short_title=short_title,
                description=description,
                tags=tags,
                category=category,
                platforms=uniq_platforms,
                polish_common=(polish_common and scope == "all"),
            )
            return {
                "used_engine": "ai",
                "provider_name": str(chosen["name"] or ""),
                "model": ai_res["model"],
                "fallback_reason": None,
                "common": ai_res["common"],
                "by_platform": ai_res["by_platform"],
            }
        except Exception as exc:
            safe_err = redact_secrets(str(exc))[:180]
            logger.warning("AI publish optimization failed, falling back to rules: %s", safe_err)
            if mode == "ai":
                raise ValueError(f"AI 优化失败：{safe_err}") from exc
            return _run_rule_fallback(f"AI 调用失败（{safe_err}），已自动切换本地规则精简")

    # ------------------------------------------------------------------
    # Pre-flight validation, notifications & storage diagnostics
    # ------------------------------------------------------------------
    def validate_batch_preflight(
        self,
        *,
        content_type: str = "video",
        video_path: str = "",
        media_paths: list[str] | None = None,
        content_body: str = "",
        title: str = "",
        short_title: str | None = None,
        description: str = "",
        tags: list[str] | None = None,
        tag_overflow_policy: str = "strict",
        cover_map: dict[str, str] | None = None,
        publish_mode: str | None = None,
        save_draft: bool = False,
        ai_declaration: bool = False,
        channel_name: str | None = None,
        paid_promotion: bool = False,
        schedule_strategy: str | None = None,
        scheduled_at: str | None = None,
        platform_scheduled_at: dict[str, str] | None = None,
        per_account_overrides: dict[str, dict[str, Any]] | None = None,
        dry_run: bool = False,
        allow_high_risk: bool = False,
        check_file_exists: bool = True,
        account_ids: list[str],
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        has_errors = False
        now = datetime.now(timezone.utc)
        since_24h = (now - timedelta(hours=24)).isoformat()
        overrides = platform_scheduled_at or {}
        acct_overrides = per_account_overrides or {}

        has_any_sched_hint = bool(
            (scheduled_at and str(scheduled_at).strip())
            or any(str(v).strip() for v in overrides.values())
            or any(str((ov or {}).get("scheduled_at") or "").strip() for ov in acct_overrides.values())
        )
        if publish_mode is None or not str(publish_mode).strip():
            resolved_mode = "scheduled" if has_any_sched_hint else "automatic"
        else:
            resolved_mode = str(publish_mode).strip().lower()
            if resolved_mode == "automatic" and has_any_sched_hint:
                raise ValueError(
                    "publish_mode='automatic' 不能同时设置定时时间 scheduled_at，请改用定时发布模式或清空时间"
                )
        if resolved_mode not in VALID_PUBLISH_MODES:
            raise ValueError(
                f"无效的发布模式「{resolved_mode}」，仅支持 automatic / scheduled / manual"
            )

        for aid in account_ids:
            acc = self.get_account(aid)
            platform = acc["platform"]
            ov = acct_overrides.get(aid) or {}

            eff_title = str(ov.get("title")) if ov.get("title") is not None and str(ov.get("title")).strip() else title
            eff_short_title = (
                str(ov.get("short_title"))
                if ov.get("short_title") is not None and str(ov.get("short_title")).strip()
                else short_title
            )
            eff_desc = (
                str(ov.get("description"))
                if ov.get("description") is not None and str(ov.get("description")).strip()
                else description
            )
            eff_tags = list(ov["tags"]) if isinstance(ov.get("tags"), list) and len(ov["tags"]) > 0 else list(tags or [])
            explicit_cover = str(ov.get("cover_path") or "").strip() or None
            eff_save_draft = bool(ov.get("save_draft", save_draft)) or resolved_mode == "manual"
            eff_ai_decl = bool(ov.get("ai_declaration", ai_declaration))
            eff_channel = (
                str(ov.get("channel_name")).strip()
                if ov.get("channel_name") is not None and str(ov.get("channel_name")).strip()
                else (str(channel_name).strip() if channel_name and str(channel_name).strip() else None)
            )
            eff_paid = bool(ov.get("paid_promotion", paid_promotion))

            eff_schedule = (
                ov.get("scheduled_at")
                or overrides.get(aid)
                or overrides.get(platform)
                or scheduled_at
            )
            if resolved_mode != "scheduled":
                eff_schedule = None
            eff_strategy = (
                resolve_schedule_strategy(platform, schedule_strategy, content_type=content_type)
                if eff_schedule
                else None
            )

            eff_tag_policy = (
                "auto_fit"
                if str(tag_overflow_policy or "").strip().lower() == "auto_fit"
                else "strict"
            )
            tag_res = resolve_tags_for_platform(
                platform,
                eff_tags,
                policy=eff_tag_policy,
                content_type=content_type,
            )
            resolved_eff_tags = tag_res["applied"] if eff_tag_policy == "auto_fit" else eff_tags
            skipped_tags = tag_res["skipped"] if eff_tag_policy == "auto_fit" else []

            check = validate_publish_payload(
                platform,
                content_type=content_type,
                video_path=video_path,
                media_paths=media_paths,
                content_body=content_body,
                title=eff_title,
                short_title=eff_short_title,
                description=eff_desc,
                tags=eff_tags,
                tag_overflow_policy=eff_tag_policy,
                publish_mode=resolved_mode,
                save_draft=eff_save_draft,
                ai_declaration=eff_ai_decl,
                channel_name=eff_channel,
                paid_promotion=eff_paid,
                scheduled_at=eff_schedule,
                schedule_strategy=eff_strategy,
                cover_map=cover_map,
                explicit_cover_path=explicit_cover,
                allow_high_risk=allow_high_risk,
                dry_run=dry_run,
                check_file_exists=check_file_exists,
                now=now,
            )

            needs_login = acc["health_status"] != "ok"
            if not dry_run and needs_login:
                check["errors"].append("账号尚未登录或登录态未核验，请先扫码登录或检查登录状态")
            elif dry_run and needs_login:
                check["warnings"].append("该账号尚未登录，模拟投稿可继续，正式发布前需先扫码登录")

            policy = get_platform_policy(platform)
            recent_rows = self.db.fetchall(
                """
                SELECT j.id, j.platform, j.work_id, j.work_url, j.payload_json, j.updated_at,
                       b.scheduled_at AS batch_scheduled_at
                FROM publish_jobs j
                JOIN publish_batches b ON b.id = j.batch_id
                WHERE j.account_id = ? AND j.status = 'success'
                ORDER BY j.updated_at DESC
                LIMIT 100
                """,
                (aid,),
            )
            real_recent_dts: list[datetime] = []
            for r in recent_rows:
                rp = json.loads(r["payload_json"] or "{}")
                if _is_job_dry_run(
                    {"work_id": r["work_id"], "work_url": r["work_url"], "payload": rp}
                ):
                    continue
                if _is_draft_payload(rp) and not bool(rp.get("draft_published", False)):
                    continue
                r_mode = effective_publish_mode(rp, r["batch_scheduled_at"])
                r_sched_raw = resolve_job_scheduled_at(rp, r["batch_scheduled_at"])
                r_strat = resolve_schedule_strategy(
                    str(r["platform"]),
                    rp.get("schedule_strategy"),
                    content_type=str(rp.get("content_type") or "video"),
                )
                pub_raw: str | None = None
                if rp.get("draft_published_at"):
                    pub_raw = str(rp["draft_published_at"])
                elif r_mode == "scheduled" and r_sched_raw:
                    try:
                        due_dt = datetime.fromisoformat(r_sched_raw.replace("Z", "+00:00"))
                        if due_dt.tzinfo is None:
                            due_dt = due_dt.replace(tzinfo=timezone.utc)
                        if r_strat == "platform" and due_dt > now:
                            continue
                        pub_raw = due_dt.astimezone(timezone.utc).isoformat()
                    except ValueError:
                        pub_raw = str(rp.get("published_at") or r["updated_at"])
                else:
                    pub_raw = str(rp.get("published_at") or r["updated_at"])
                if not pub_raw:
                    continue
                try:
                    pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                    pub_dt = pub_dt.astimezone(timezone.utc)
                except ValueError:
                    continue
                if now - timedelta(hours=24) <= pub_dt <= now:
                    real_recent_dts.append(pub_dt)
            real_recent_dts.sort(reverse=True)
            if len(real_recent_dts) >= policy.max_per_24h:
                check["warnings"].append(
                    f"该账号 24 小时内已成功发布 {len(real_recent_dts)} 条（建议上限 {policy.max_per_24h} 条）"
                )
            if real_recent_dts:
                gap = (now - real_recent_dts[0]).total_seconds()
                if 0 <= gap < policy.min_interval_seconds:
                    mins = max(1, int(policy.min_interval_seconds // 60))
                    check["warnings"].append(f"距上次发布不足建议间隔 {mins} 分钟，注意平台风控")

            if content_type == "image_note":
                first_img = next((str(m).strip() for m in (media_paths or []) if str(m).strip()), None)
                resolved_cover = {
                    "path": first_img,
                    "slot": "first_image",
                    "slot_label": "首图封面",
                    "source": "first_image" if first_img else "none",
                    "fallback": False,
                    "fallback_reason": None,
                    "ready": bool(first_img),
                    "effective_files": (
                        [{"slot": "first_image", "slot_label": "首图封面", "path": first_img, "fallback": False}]
                        if first_img
                        else []
                    ),
                }
            else:
                bundle = resolve_cover_bundle_for_platform(
                    platform,
                    cover_map,
                    explicit_cover_path=explicit_cover,
                )
                resolved_cover = {
                    "path": bundle["path"],
                    "slot": bundle["slot"],
                    "slot_label": bundle["slot_label"],
                    "source": bundle["source"],
                    "fallback": bundle["fallback"],
                    "fallback_reason": bundle["fallback_reason"],
                    "ready": bundle["ready"],
                    "effective_files": bundle["effective_files"],
                }

            supports_ai_decl = policy.supports_ai_declaration_for(content_type)
            ai_decl_status = "off" if not eff_ai_decl else ("auto" if supports_ai_decl else "unsupported")

            if check["errors"]:
                has_errors = True
            results.append(
                {
                    "account_id": aid,
                    "display_name": acc["display_name"],
                    "platform": platform,
                    "health_status": acc["health_status"],
                    "needs_login": needs_login,
                    "effective_title": eff_title,
                    "effective_description": eff_desc,
                    "effective_tags": resolved_eff_tags,
                    "skipped_tags": skipped_tags,
                    "effective_save_draft": eff_save_draft,
                    "ai_declaration_requested": eff_ai_decl,
                    "ai_declaration_status": ai_decl_status,
                    "effective_channel_name": eff_channel,
                    "effective_paid_promotion": eff_paid,
                    "supports_draft": policy.supports_draft_for(content_type),
                    "supports_ai_declaration": supports_ai_decl,
                    "resolved_cover": resolved_cover,
                    "schedule_strategy": eff_strategy,
                    "effective_scheduled_at": eff_schedule,
                    "errors": check["errors"],
                    "warnings": check["warnings"],
                }
            )
        return {"ok": not has_errors, "accounts": results}

    def analytics_overview(
        self,
        *,
        days: int | None = None,
        trend_range: str | None = None,
        month: str | None = None,
        group_id: str | None = None,
        content_type: str | None = None,
        include_dry_run: bool = False,
    ) -> dict[str, Any]:
        """Compute Beijing-time KPIs, trend series, and monthly calendar by group.

        By default, dry-run simulation records are excluded from real KPIs, trends,
        and calendar stats so simulations never masquerade as published works.
        """
        now_bj = datetime.now(BEIJING)
        today_date = now_bj.date()

        target_year = now_bj.year
        target_month = now_bj.month
        if month:
            m = re.fullmatch(r"(\d{4})-(\d{2})", month.strip())
            if m:
                y_val, mo_val = int(m.group(1)), int(m.group(2))
                if 2000 <= y_val <= 2100 and 1 <= mo_val <= 12:
                    target_year, target_month = y_val, mo_val
        month_str = f"{target_year:04d}-{target_month:02d}"
        month_days_count = calendar.monthrange(target_year, target_month)[1]

        filter_gid = group_id.strip() if group_id and group_id.strip() not in ("", "all") else None
        filter_ct = (
            content_type.strip().lower()
            if content_type and content_type.strip().lower() not in ("", "all")
            else None
        )

        with self.db.read() as conn:
            group_rows = conn.execute(
                "SELECT id, name FROM account_groups ORDER BY created_at ASC, id ASC"
            ).fetchall()
            member_rows = conn.execute(
                "SELECT group_id, account_id FROM account_group_members"
            ).fetchall()
            batch_rows = conn.execute(
                "SELECT * FROM publish_batches ORDER BY created_at DESC, id DESC"
            ).fetchall()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs ORDER BY created_at ASC, id ASC"
            ).fetchall()

        group_name_map: dict[str, str] = {r["id"]: r["name"] for r in group_rows}
        groups_list = [{"id": r["id"], "name": r["name"]} for r in group_rows]

        acc_to_groups: dict[str, list[str]] = {}
        for mr in member_rows:
            if mr["group_id"] in group_name_map:
                acc_to_groups.setdefault(mr["account_id"], []).append(mr["group_id"])

        jobs_by_batch: dict[str, list[dict[str, Any]]] = {}
        for jr in job_rows:
            j = _row_to_job(jr)
            jobs_by_batch.setdefault(j["batch_id"], []).append(j)

        def _bj_date_str(iso_raw: str | None) -> str:
            if not iso_raw:
                return today_date.isoformat()
            try:
                dt = datetime.fromisoformat(str(iso_raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(BEIJING).date().isoformat()
            except ValueError:
                return today_date.isoformat()

        enriched_batches: list[dict[str, Any]] = []
        dry_run_works = 0
        dry_run_jobs = 0
        for br in batch_rows:
            b = _row_to_batch(br)
            b_jobs = jobs_by_batch.get(b["id"], [])
            explicit_gids = [g for g in (b.get("group_ids") or []) if g in group_name_map]
            if explicit_gids:
                resolved_gids = _dedupe_ids(explicit_gids)
            else:
                derived: list[str] = []
                for j in b_jobs:
                    for gid in acc_to_groups.get(j["account_id"], []):
                        if gid not in derived:
                            derived.append(gid)
                resolved_gids = derived
            effective_ct = b.get("content_type") or "video"
            if filter_ct and effective_ct != filter_ct:
                continue
            if filter_gid and filter_gid not in resolved_gids:
                continue

            all_dry = bool(b_jobs) and all(_is_job_dry_run(j) for j in b_jobs)
            if not include_dry_run:
                dry_only_in_batch = [j for j in b_jobs if _is_job_dry_run(j)]
                if all_dry:
                    dry_run_works += 1
                    dry_run_jobs += len(dry_only_in_batch)
                    continue
                if dry_only_in_batch:
                    dry_run_jobs += len(dry_only_in_batch)
                    b_jobs = [j for j in b_jobs if not _is_job_dry_run(j)]

            date_key = _bj_date_str(b.get("scheduled_at") or b.get("created_at"))
            enriched_batches.append(
                {
                    "batch": b,
                    "jobs": b_jobs,
                    "group_ids": resolved_gids,
                    "group_names": [group_name_map[g] for g in resolved_gids if g in group_name_map],
                    "content_type": effective_ct,
                    "date": date_key,
                }
            )

        # KPI aggregation
        now_utc = datetime.now(timezone.utc)

        def _parse_dt(raw: str | None) -> datetime | None:
            if not raw:
                return None
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            except ValueError:
                return None

        def _is_platform_draft_only(j: dict[str, Any]) -> bool:
            jp = j.get("payload") or {}
            return _is_draft_payload(jp) and not bool(jp.get("draft_published", False))

        def _is_scheduled_pending(j: dict[str, Any], b: dict[str, Any]) -> bool:
            jp = j.get("payload") or {}
            pm = _effective_publish_mode(jp, b.get("scheduled_at"))
            if j["status"] == "queued" and pm == "scheduled":
                return True
            if j["status"] == "success" and pm == "scheduled":
                strat = resolve_schedule_strategy(
                    j["platform"],
                    jp.get("schedule_strategy"),
                    content_type=str(b.get("content_type") or jp.get("content_type") or "video"),
                )
                due_dt = _parse_dt(resolve_job_scheduled_at(jp, b.get("scheduled_at")))
                if strat == "platform" and due_dt is not None and due_dt > now_utc:
                    return True
            return False

        def _is_confirmed_published(j: dict[str, Any], b: dict[str, Any]) -> bool:
            return (
                j["status"] == "success"
                and not _is_platform_draft_only(j)
                and not _is_scheduled_pending(j, b)
            )

        total_works = len(enriched_batches)
        total_jobs = sum(len(x["jobs"]) for x in enriched_batches)
        month_works = sum(1 for x in enriched_batches if x["date"].startswith(month_str))
        month_jobs = sum(len(x["jobs"]) for x in enriched_batches if x["date"].startswith(month_str))

        last_7_dates = {(today_date - timedelta(days=i)).isoformat() for i in range(7)}
        prev_7_dates = {(today_date - timedelta(days=i)).isoformat() for i in range(7, 14)}
        last_7d_works = sum(1 for x in enriched_batches if x["date"] in last_7_dates)
        last_7d_jobs = sum(len(x["jobs"]) for x in enriched_batches if x["date"] in last_7_dates)
        prev_7d_works = sum(1 for x in enriched_batches if x["date"] in prev_7_dates)
        prev_7d_jobs = sum(len(x["jobs"]) for x in enriched_batches if x["date"] in prev_7_dates)

        # Split exact metrics: confirmed published vs scheduled vs platform draft vs cancelled/failed
        published_works = 0
        published_jobs = 0
        month_published_works = 0
        month_published_jobs = 0
        last_7d_published_works = 0
        last_7d_published_jobs = 0
        prev_7d_published_works = 0
        prev_7d_published_jobs = 0
        scheduled_jobs = 0
        platform_draft_jobs = 0
        cancelled_jobs = 0
        failed_jobs = 0
        paused_jobs = 0

        def _job_effective_date(j: dict[str, Any], b: dict[str, Any]) -> str:
            jp = j.get("payload") or {}
            if jp.get("draft_published_at"):
                return _bj_date_str(str(jp["draft_published_at"]))
            if effective_publish_mode(jp, b.get("scheduled_at")) == "scheduled":
                resolved_sched = resolve_job_scheduled_at(jp, b.get("scheduled_at"))
                if resolved_sched:
                    return _bj_date_str(resolved_sched)
            if jp.get("published_at"):
                return _bj_date_str(str(jp["published_at"]))
            return _bj_date_str(b.get("created_at"))

        for x in enriched_batches:
            b = x["batch"]
            b_jobs = x["jobs"]
            pub_jobs_in_batch = [j for j in b_jobs if _is_confirmed_published(j, b)]
            if pub_jobs_in_batch:
                published_works += 1
                published_jobs += len(pub_jobs_in_batch)
                in_month = False
                in_last_7 = False
                in_prev_7 = False
                for pj in pub_jobs_in_batch:
                    eff_d = _job_effective_date(pj, b)
                    if eff_d.startswith(month_str):
                        month_published_jobs += 1
                        in_month = True
                    if eff_d in last_7_dates:
                        last_7d_published_jobs += 1
                        in_last_7 = True
                    if eff_d in prev_7_dates:
                        prev_7d_published_jobs += 1
                        in_prev_7 = True
                if in_month:
                    month_published_works += 1
                if in_last_7:
                    last_7d_published_works += 1
                if in_prev_7:
                    prev_7d_published_works += 1
            for j in b_jobs:
                if _is_scheduled_pending(j, b):
                    scheduled_jobs += 1
                if j["status"] == "success" and _is_platform_draft_only(j):
                    platform_draft_jobs += 1
                if j["status"] == "cancelled":
                    cancelled_jobs += 1
                if j["status"] == "failed":
                    failed_jobs += 1
                if j["status"] == "queued" and j.get("paused"):
                    paused_jobs += 1

        all_jobs_flat = [j for x in enriched_batches for j in x["jobs"]]
        # Success rate counts ONLY real public publish terminal outcomes
        # (excludes cancelled, platform-draft-only, and future native scheduled receipts).
        public_terminal_jobs = [
            j
            for x in enriched_batches
            for j in x["jobs"]
            if j["status"] in ("success", "failed", "unknown")
            and not _is_platform_draft_only(j)
            and not _is_scheduled_pending(j, x["batch"])
        ]
        success_jobs_total = sum(1 for j in public_terminal_jobs if j["status"] == "success")
        unknown_jobs_total = sum(1 for j in public_terminal_jobs if j["status"] == "unknown")
        terminal_jobs_total = len(public_terminal_jobs)
        success_rate = (
            round(success_jobs_total * 100.0 / terminal_jobs_total, 1)
            if terminal_jobs_total > 0
            else 0.0
        )
        attention_jobs = sum(1 for j in all_jobs_flat if _is_job_attention(j))
        active_jobs = sum(1 for j in all_jobs_flat if j["status"] in ("queued", "running"))

        # Trend series (supports legacy ?days=N and new ?range=7d|30d|90d|365d|all)
        effective_range = trend_range.strip().lower() if trend_range else None
        trend_granularity = "day"
        trend_list: list[dict[str, Any]] = []

        def _empty_bucket(key: str, label: str, range_label: str) -> dict[str, Any]:
            return {
                "date": key,
                "label": label,
                "range_label": range_label,
                "total_works": 0,
                "total_jobs": 0,
                "success_works": 0,
                "success_jobs": 0,
                "by_group": {g["id"]: {"works": 0, "jobs": 0} for g in groups_list},
                "_seen_works": set(),
                "_work_job_counts": {},
                "_seen_group_works": {g["id"]: set() for g in groups_list},
            }

        def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
            work_counts: dict[str, list[int]] = bucket.pop("_work_job_counts", {})
            bucket["success_works"] = sum(
                1 for tot, ok in work_counts.values() if tot > 0 and ok == tot
            )
            bucket.pop("_seen_works", None)
            bucket.pop("_seen_group_works", None)
            return bucket

        def _add_job_to_bucket(bucket: dict[str, Any], entry: dict[str, Any], job: dict[str, Any]) -> None:
            b = entry["batch"]
            bid = b["id"]
            if bid not in bucket["_seen_works"]:
                bucket["_seen_works"].add(bid)
                bucket["total_works"] += 1
            bucket["total_jobs"] += 1
            counts = bucket["_work_job_counts"].setdefault(bid, [0, 0])
            counts[0] += 1
            if _is_confirmed_published(job, b):
                bucket["success_jobs"] += 1
                counts[1] += 1
            for gid in entry["group_ids"]:
                if gid in bucket["by_group"]:
                    if bid not in bucket["_seen_group_works"][gid]:
                        bucket["_seen_group_works"][gid].add(bid)
                        bucket["by_group"][gid]["works"] += 1
                    bucket["by_group"][gid]["jobs"] += 1

        def _iter_entry_jobs_with_date() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
            items: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
            for entry in enriched_batches:
                b = entry["batch"]
                for j in entry["jobs"]:
                    items.append((_job_effective_date(j, b), entry, j))
            return items

        effective_job_items = _iter_entry_jobs_with_date()

        def _build_daily_series(num_days: int) -> list[dict[str, Any]]:
            buckets_map: dict[str, dict[str, Any]] = {}
            keys_order: list[str] = []
            for offset in range(num_days - 1, -1, -1):
                d = today_date - timedelta(days=offset)
                dk = d.isoformat()
                keys_order.append(dk)
                buckets_map[dk] = _empty_bucket(dk, f"{d.month}/{d.day}", dk)
            for j_date, entry, job in effective_job_items:
                bucket = buckets_map.get(j_date)
                if bucket is not None:
                    _add_job_to_bucket(bucket, entry, job)
            return [_finalize_bucket(buckets_map[dk]) for dk in keys_order]

        def _build_weekly_series(num_weeks: int) -> list[dict[str, Any]]:
            windows: list[tuple[Any, Any, dict[str, Any]]] = []
            for w in range(num_weeks - 1, -1, -1):
                end_d = today_date - timedelta(days=w * 7)
                start_d = end_d - timedelta(days=6)
                bucket = _empty_bucket(
                    end_d.isoformat(),
                    f"{end_d.month}/{end_d.day}",
                    f"{start_d.isoformat()} ~ {end_d.isoformat()}",
                )
                windows.append((start_d, end_d, bucket))
            for j_date, entry, job in effective_job_items:
                try:
                    ed = datetime.strptime(j_date, "%Y-%m-%d").date()
                except ValueError:
                    continue
                for start_d, end_d, bucket in windows:
                    if start_d <= ed <= end_d:
                        _add_job_to_bucket(bucket, entry, job)
                        break
            return [_finalize_bucket(b) for _, _, b in windows]

        def _build_monthly_series(start_ym: tuple[int, int], end_ym: tuple[int, int]) -> list[dict[str, Any]]:
            buckets_map: dict[str, dict[str, Any]] = {}
            keys_order: list[str] = []
            cy, cm = start_ym
            ey, em = end_ym
            while (cy, cm) <= (ey, em):
                mk = f"{cy:04d}-{cm:02d}"
                keys_order.append(mk)
                lbl = f"{cy % 100}/{cm}" if start_ym[0] != end_ym[0] else f"{cm}月"
                buckets_map[mk] = _empty_bucket(mk, lbl, f"{cy} 年 {cm} 月")
                if cm == 12:
                    cy, cm = cy + 1, 1
                else:
                    cm += 1
            for j_date, entry, job in effective_job_items:
                mk = j_date[:7]
                bucket = buckets_map.get(mk)
                if bucket is not None:
                    _add_job_to_bucket(bucket, entry, job)
            return [_finalize_bucket(buckets_map[mk]) for mk in keys_order]

        if effective_range == "7d":
            trend_granularity = "day"
            trend_list = _build_daily_series(7)
        elif effective_range == "30d":
            trend_granularity = "day"
            trend_list = _build_daily_series(30)
        elif effective_range == "90d":
            trend_granularity = "week"
            trend_list = _build_weekly_series(13)
        elif effective_range == "365d":
            trend_granularity = "month"
            m_idx = today_date.year * 12 + (today_date.month - 1) - 11
            start_ym = (m_idx // 12, m_idx % 12 + 1)
            trend_list = _build_monthly_series(start_ym, (today_date.year, today_date.month))
        elif effective_range == "all":
            parsed_dates = []
            for j_date, _entry, _job in effective_job_items:
                try:
                    parsed_dates.append(datetime.strptime(j_date, "%Y-%m-%d").date())
                except ValueError:
                    pass
            earliest = min(parsed_dates) if parsed_dates else today_date
            span_days = max(0, (today_date - earliest).days)
            if span_days <= 30:
                trend_granularity = "day"
                trend_list = _build_daily_series(max(7, span_days + 1))
            elif span_days <= 120:
                trend_granularity = "week"
                trend_list = _build_weekly_series(max(4, (span_days + 6) // 7))
            else:
                trend_granularity = "month"
                trend_list = _build_monthly_series(
                    (earliest.year, earliest.month),
                    (today_date.year, today_date.month),
                )
        else:
            window = max(7, min(365, int(days if days is not None else 14)))
            trend_granularity = "day"
            trend_list = _build_daily_series(window)

        # Monthly calendar
        cal_days_map: dict[str, dict[str, Any]] = {}
        for day_num in range(1, month_days_count + 1):
            dk = f"{target_year:04d}-{target_month:02d}-{day_num:02d}"
            cal_days_map[dk] = {
                "date": dk,
                "day": day_num,
                "total_works": 0,
                "total_jobs": 0,
                "_group_agg": {},
                "by_content_type": {"video": 0, "image_note": 0, "article": 0, "audio": 0},
                "items": [],
            }

        for entry in enriched_batches:
            b = entry["batch"]
            all_b_jobs = entry["jobs"]
            # Group jobs by their effective Beijing date so cross-day per-account schedules appear accurately.
            jobs_by_date: dict[str, list[dict[str, Any]]] = {}
            for j in all_b_jobs:
                j_date = _job_effective_date(j, b)
                jobs_by_date.setdefault(j_date, []).append(j)
            if not jobs_by_date:
                jobs_by_date[entry["date"]] = []

            for job_date, b_jobs in jobs_by_date.items():
                cell = cal_days_map.get(job_date)
                if cell is None:
                    continue
                j_count = len(b_jobs)
                ok_cnt = sum(1 for j in b_jobs if j["status"] == "success")
                fail_cnt = sum(1 for j in b_jobs if j["status"] == "failed")
                att_cnt = sum(1 for j in b_jobs if _is_job_attention(j))

                cell["total_works"] += 1
                cell["total_jobs"] += j_count
                ct = entry["content_type"]
                cell["by_content_type"][ct] = cell["by_content_type"].get(ct, 0) + 1

                agg: dict[str, dict[str, Any]] = cell["_group_agg"]
                gids = entry["group_ids"]
                if gids:
                    for gid in gids:
                        if gid not in agg:
                            agg[gid] = {
                                "group_id": gid,
                                "group_name": group_name_map.get(gid, gid),
                                "works": 0,
                                "jobs": 0,
                            }
                        agg[gid]["works"] += 1
                        agg[gid]["jobs"] += j_count
                else:
                    ug_key = "__ungrouped__"
                    if ug_key not in agg:
                        agg[ug_key] = {
                            "group_id": ug_key,
                            "group_name": "未分组",
                            "works": 0,
                            "jobs": 0,
                        }
                    agg[ug_key]["works"] += 1
                    agg[ug_key]["jobs"] += j_count

                cell["items"].append(
                    {
                        "batch_id": b["id"],
                        "title_hint": b.get("title_hint") or "未命名稿件",
                        "content_type": ct,
                        "created_at": b.get("created_at"),
                        "group_ids": gids,
                        "group_names": entry["group_names"],
                        "total_jobs": j_count,
                        "success_jobs": ok_cnt,
                        "failed_jobs": fail_cnt,
                        "attention_jobs": att_cnt,
                        "jobs": [
                            {
                                "id": j["id"],
                                "account_id": j["account_id"],
                                "platform": j["platform"],
                                "status": j["status"],
                                "error_detail": j.get("error_detail"),
                                "work_url": j.get("work_url"),
                                "is_dry_run": _is_job_dry_run(j),
                                "paused": bool(j.get("paused", False)),
                                "attention_dismissed": _is_job_attention_dismissed(j),
                                "scheduled_at": resolve_job_scheduled_at(
                                    j.get("payload") or {},
                                    b.get("scheduled_at"),
                                ),
                                "schedule_strategy": (j.get("payload") or {}).get("schedule_strategy"),
                                "save_draft": bool((j.get("payload") or {}).get("save_draft", False)),
                                "draft_published": bool((j.get("payload") or {}).get("draft_published", False)),
                                "publish_mode": _effective_publish_mode(
                                    j.get("payload") or {},
                                    b.get("scheduled_at"),
                                ),
                            }
                            for j in b_jobs
                        ],
                    }
                )

        cal_days_out: list[dict[str, Any]] = []
        for day_num in range(1, month_days_count + 1):
            dk = f"{target_year:04d}-{target_month:02d}-{day_num:02d}"
            raw_cell = cal_days_map[dk]
            by_group_list = list(raw_cell.pop("_group_agg").values())
            by_group_list.sort(key=lambda item: (-item["works"], item["group_name"]))
            raw_cell["by_group"] = by_group_list
            raw_cell["attention_jobs"] = sum(
                int(it.get("attention_jobs") or 0) for it in raw_cell["items"]
            )
            cal_days_out.append(raw_cell)

        return {
            "groups": groups_list,
            "today": today_date.isoformat(),
            "kpi": {
                "month_works": month_works,
                "month_jobs": month_jobs,
                "last_7d_works": last_7d_works,
                "last_7d_jobs": last_7d_jobs,
                "prev_7d_works": prev_7d_works,
                "prev_7d_jobs": prev_7d_jobs,
                "success_rate": success_rate,
                "has_terminal_jobs": terminal_jobs_total > 0,
                "terminal_jobs_total": terminal_jobs_total,
                "success_jobs_total": success_jobs_total,
                "unknown_jobs": unknown_jobs_total,
                "attention_jobs": attention_jobs,
                "active_jobs": active_jobs,
                "total_works": total_works,
                "total_jobs": total_jobs,
                "published_works": published_works,
                "published_jobs": published_jobs,
                "month_published_works": month_published_works,
                "month_published_jobs": month_published_jobs,
                "last_7d_published_works": last_7d_published_works,
                "last_7d_published_jobs": last_7d_published_jobs,
                "prev_7d_published_works": prev_7d_published_works,
                "prev_7d_published_jobs": prev_7d_published_jobs,
                "scheduled_jobs": scheduled_jobs,
                "platform_draft_jobs": platform_draft_jobs,
                "cancelled_jobs": cancelled_jobs,
                "failed_jobs": failed_jobs,
                "paused_jobs": paused_jobs,
                "dry_run_works": dry_run_works,
                "dry_run_jobs": dry_run_jobs,
            },
            "trend_range": effective_range or f"{len(trend_list)}d",
            "trend_granularity": trend_granularity,
            "trend": trend_list,
            "calendar": {
                "month": month_str,
                "year": target_year,
                "month_num": target_month,
                "days": cal_days_out,
            },
        }

    def get_notification_settings(self) -> dict[str, Any]:
        from sadou.notifier import detect_webhook_kind

        row = self.db.fetchone("SELECT * FROM notification_settings WHERE id = 'default'")
        if row is None:
            return {
                "desktop_enabled": True,
                "webhook_url": "",
                "webhook_kind": "generic",
                "webhooks": [],
                "notify_on_complete": True,
                "notify_on_waiting_human": True,
                "notify_on_unknown": True,
                "updated_at": "",
            }
        raw_webhooks = row["webhooks_json"] if "webhooks_json" in row.keys() else "[]"
        try:
            webhooks = json.loads(raw_webhooks or "[]")
            if not isinstance(webhooks, list):
                webhooks = []
        except ValueError:
            webhooks = []
        legacy_url = row["webhook_url"] or ""
        if not webhooks and legacy_url:
            webhooks = [
                {
                    "id": "wh_legacy",
                    "name": "",
                    "url": legacy_url,
                    "kind": detect_webhook_kind(legacy_url),
                    "enabled": True,
                }
            ]
        return {
            "desktop_enabled": bool(row["desktop_enabled"]),
            "webhook_url": legacy_url,
            "webhook_kind": row["webhook_kind"],
            "webhooks": webhooks,
            "notify_on_complete": bool(row["notify_on_complete"]),
            "notify_on_waiting_human": bool(row["notify_on_waiting_human"]),
            "notify_on_unknown": bool(row["notify_on_unknown"]),
            "updated_at": row["updated_at"],
        }

    def update_notification_settings(
        self,
        *,
        desktop_enabled: bool = True,
        webhook_url: str = "",
        webhook_kind: str = "generic",
        webhooks: list[dict[str, Any]] | None = None,
        notify_on_complete: bool = True,
        notify_on_waiting_human: bool = True,
        notify_on_unknown: bool = True,
    ) -> dict[str, Any]:
        from sadou.notifier import detect_webhook_kind

        normalized_webhooks: list[dict[str, Any]] = []
        if webhooks is not None:
            for item in webhooks:
                u = str(item.get("url") or "").strip()
                if not u:
                    continue
                if not u.startswith(("https://", "http://")):
                    raise ValueError(f"通知地址必须以 http:// 或 https:// 开头：{u}")
                wid = str(item.get("id") or "").strip() or f"wh_{uuid.uuid4().hex[:8]}"
                raw_kind = str(item.get("kind") or "auto").strip().lower()
                resolved_kind = detect_webhook_kind(u) if raw_kind in ("", "auto", "generic") else raw_kind
                normalized_webhooks.append(
                    {
                        "id": wid,
                        "name": str(item.get("name") or "").strip(),
                        "url": u,
                        "kind": resolved_kind,
                        "enabled": bool(item.get("enabled", True)),
                    }
                )
            first_enabled = next((w for w in normalized_webhooks if w["enabled"]), None)
            clean_url = first_enabled["url"] if first_enabled else ""
            clean_kind = first_enabled["kind"] if first_enabled else "generic"
        else:
            clean_url = webhook_url.strip()
            if clean_url and not clean_url.startswith(("https://", "http://")):
                raise ValueError("Webhook URL must start with http:// or https://")
            clean_kind = (
                detect_webhook_kind(clean_url)
                if clean_url and webhook_kind.strip().lower() in ("", "auto", "generic")
                else (webhook_kind.strip().lower() or "generic")
            )
            if clean_url:
                normalized_webhooks.append(
                    {
                        "id": "wh_legacy",
                        "name": "",
                        "url": clean_url,
                        "kind": clean_kind,
                        "enabled": True,
                    }
                )

        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO notification_settings (
                    id, desktop_enabled, webhook_url, webhook_kind, webhooks_json,
                    notify_on_complete, notify_on_waiting_human, notify_on_unknown, updated_at
                )
                VALUES ('default', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    desktop_enabled = excluded.desktop_enabled,
                    webhook_url = excluded.webhook_url,
                    webhook_kind = excluded.webhook_kind,
                    webhooks_json = excluded.webhooks_json,
                    notify_on_complete = excluded.notify_on_complete,
                    notify_on_waiting_human = excluded.notify_on_waiting_human,
                    notify_on_unknown = excluded.notify_on_unknown,
                    updated_at = excluded.updated_at
                """,
                (
                    int(bool(desktop_enabled)),
                    clean_url,
                    clean_kind,
                    json.dumps(normalized_webhooks, ensure_ascii=False),
                    1,
                    1,
                    1,
                    now,
                ),
            )
        return self.get_notification_settings()

    def get_update_settings(self, *, default_channel: str = "stable") -> dict[str, Any]:
        safe_default = default_channel if default_channel in ("stable", "beta") else "stable"
        row = self.db.fetchone("SELECT * FROM update_settings WHERE id = 'default'")
        if row is None:
            return {
                "auto_check": True,
                "auto_download_install": False,
                "channel": safe_default,
                "skipped_version": "",
                "last_checked_at": None,
                "updated_at": "",
            }
        return {
            "auto_check": bool(row["auto_check"]),
            "auto_download_install": bool(row["auto_download_install"]),
            "channel": str(row["channel"]),
            "skipped_version": str(row["skipped_version"] or ""),
            "last_checked_at": row["last_checked_at"],
            "updated_at": str(row["updated_at"] or ""),
        }

    def update_update_settings(
        self,
        *,
        auto_check: bool | None = None,
        auto_download_install: bool | None = None,
        channel: str | None = None,
        skipped_version: str | None = None,
        last_checked_at: str | None = None,
    ) -> dict[str, Any]:
        current = self.get_update_settings()
        next_auto_check = current["auto_check"] if auto_check is None else bool(auto_check)
        next_auto_dl = (
            current["auto_download_install"]
            if auto_download_install is None
            else bool(auto_download_install)
        )
        next_channel = current["channel"] if channel is None else str(channel).strip().lower()
        if next_channel not in ("stable", "beta"):
            raise ValueError(f"Unsupported update channel: {next_channel!r} (expected 'stable' or 'beta')")
        next_skipped = (
            current["skipped_version"]
            if skipped_version is None
            else str(skipped_version).strip()
        )
        next_last_checked = current["last_checked_at"] if last_checked_at is None else last_checked_at
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO update_settings (
                    id, auto_check, auto_download_install, channel,
                    skipped_version, last_checked_at, updated_at
                )
                VALUES ('default', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    auto_check = excluded.auto_check,
                    auto_download_install = excluded.auto_download_install,
                    channel = excluded.channel,
                    skipped_version = excluded.skipped_version,
                    last_checked_at = excluded.last_checked_at,
                    updated_at = excluded.updated_at
                """,
                (
                    int(next_auto_check),
                    int(next_auto_dl),
                    next_channel,
                    next_skipped,
                    next_last_checked,
                    now,
                ),
            )
        return self.get_update_settings()

    def get_telemetry_settings(self) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM telemetry_settings WHERE id = 'default'")
        if row is None:
            return {
                "check_platform_status": True,
                "share_anonymous_telemetry": False,
                "endpoint_url": "",
                "last_status_fetched_at": None,
                "last_report_sent_at": None,
                "sent_publish_count": 0,
                "sent_crash_count": 0,
                "updated_at": "",
            }
        return {
            "check_platform_status": bool(row["check_platform_status"]),
            "share_anonymous_telemetry": bool(row["share_anonymous_telemetry"]),
            "endpoint_url": str(row["endpoint_url"] or ""),
            "last_status_fetched_at": row["last_status_fetched_at"],
            "last_report_sent_at": row["last_report_sent_at"],
            "sent_publish_count": int(row["sent_publish_count"] or 0),
            "sent_crash_count": int(row["sent_crash_count"] or 0),
            "updated_at": str(row["updated_at"] or ""),
        }

    def update_telemetry_settings(
        self,
        *,
        check_platform_status: bool | None = None,
        share_anonymous_telemetry: bool | None = None,
        endpoint_url: str | None = None,
        last_status_fetched_at: str | None = None,
    ) -> dict[str, Any]:
        current = self.get_telemetry_settings()
        next_check = (
            current["check_platform_status"]
            if check_platform_status is None
            else bool(check_platform_status)
        )
        next_share = (
            current["share_anonymous_telemetry"]
            if share_anonymous_telemetry is None
            else bool(share_anonymous_telemetry)
        )
        if endpoint_url is None:
            next_endpoint = current["endpoint_url"]
        else:
            raw_ep = str(endpoint_url).strip().rstrip("/")
            if raw_ep and not (
                raw_ep.startswith("https://")
                or raw_ep.startswith("http://127.0.0.1")
                or raw_ep.startswith("http://localhost")
            ):
                raise ValueError("遥测服务地址必须以 https:// 开头（本地调试支持 http://127.0.0.1 / http://localhost）")
            next_endpoint = raw_ep
        next_fetched = (
            current["last_status_fetched_at"]
            if last_status_fetched_at is None
            else last_status_fetched_at
        )
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_settings (
                    id, check_platform_status, share_anonymous_telemetry, endpoint_url,
                    last_status_fetched_at, last_report_sent_at,
                    sent_publish_count, sent_crash_count, updated_at
                )
                VALUES ('default', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    check_platform_status = excluded.check_platform_status,
                    share_anonymous_telemetry = excluded.share_anonymous_telemetry,
                    endpoint_url = excluded.endpoint_url,
                    last_status_fetched_at = excluded.last_status_fetched_at,
                    updated_at = excluded.updated_at
                """,
                (
                    int(next_check),
                    int(next_share),
                    next_endpoint,
                    next_fetched,
                    current["last_report_sent_at"],
                    current["sent_publish_count"],
                    current["sent_crash_count"],
                    now,
                ),
            )
        return self.get_telemetry_settings()

    def record_telemetry_event_sent(self, kind: str) -> dict[str, Any]:
        if kind not in ("publish", "crash"):
            raise ValueError(f"Unsupported telemetry event kind: {kind!r}")
        current = self.get_telemetry_settings()
        pub_cnt = current["sent_publish_count"] + (1 if kind == "publish" else 0)
        crash_cnt = current["sent_crash_count"] + (1 if kind == "crash" else 0)
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_settings (
                    id, check_platform_status, share_anonymous_telemetry, endpoint_url,
                    last_status_fetched_at, last_report_sent_at,
                    sent_publish_count, sent_crash_count, updated_at
                )
                VALUES ('default', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_report_sent_at = excluded.last_report_sent_at,
                    sent_publish_count = excluded.sent_publish_count,
                    sent_crash_count = excluded.sent_crash_count,
                    updated_at = excluded.updated_at
                """,
                (
                    int(current["check_platform_status"]),
                    int(current["share_anonymous_telemetry"]),
                    current["endpoint_url"],
                    current["last_status_fetched_at"],
                    now,
                    pub_cnt,
                    crash_cnt,
                    now,
                ),
            )
        return self.get_telemetry_settings()

    def list_active_blocking_job_ids(self) -> list[str]:
        rows = self.db.fetchall(
            """
            SELECT id FROM publish_jobs
            WHERE status IN ('running', 'waiting_human')
            ORDER BY created_at ASC
            """
        )
        return [str(r["id"]) for r in rows]

    def apply_verify_result(
        self,
        job_id: str,
        *,
        ok: bool,
        work_url: str | None = None,
        message: str = "",
    ) -> dict[str, Any]:
        job = self.get_job(job_id)
        now = _utc_now()
        msg = (message or "").strip()
        if re.search(r"审核|review|转码|processing|pending", msg, re.IGNORECASE):
            ver_status = "under_review"
        elif re.search(r"定时|排期|scheduled", msg, re.IGNORECASE):
            ver_status = "scheduled"
        elif ok:
            ver_status = "confirmed"
        else:
            ver_status = "unconfirmed"

        if ok and job["status"] == JobStatus.UNKNOWN.value:
            resolved = self.resolve_unknown_job(
                job_id,
                JobStatus.SUCCESS,
                work_url=work_url or job.get("work_url"),
                note=msg or "线上核验确认已发布成功",
            )
            with self.db.transaction() as conn:
                row = self._fetch_job_row(conn, job_id)
                payload = json.loads(row["payload_json"] or "{}")
                payload["verification_status"] = ver_status
                payload["verified_at"] = now
                payload["verify_message"] = msg or "线上核验确认已发布成功"
                _clear_attention_dismissed(payload)
                conn.execute(
                    "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                )
            return self.get_job(resolved["id"])

        level = "info" if ok else "warning"
        self.append_job_log(job_id, level, f"线上核验（{ver_status}）：{msg or ('通过' if ok else '未确认')}")
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            payload["verification_status"] = ver_status
            payload["verified_at"] = now
            payload["verify_message"] = msg or ("线上核验通过" if ok else "线上核验未确认")
            _clear_attention_dismissed(payload)
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    work_url = COALESCE(?, work_url),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    work_url if (work_url and not job.get("work_url")) else None,
                    now,
                    job_id,
                ),
            )
        return self.get_job(job_id)

    def list_job_evidence(self, job_id: str, settings: Settings) -> list[dict[str, Any]]:
        """List evidence screenshots/records attached to a publish job."""
        job = self.get_job(job_id)
        payload = job.get("payload") or {}
        items: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for entry in payload.get("evidence_files") or []:
            if not isinstance(entry, dict):
                continue
            p = str(entry.get("path") or "").strip()
            if not p or p in seen_paths:
                continue
            seen_paths.add(p)
            items.append(
                {
                    "path": p,
                    "label": str(entry.get("label") or Path(p).name),
                    "uploaded_at": str(entry.get("uploaded_at") or ""),
                    "exists": Path(p).is_file(),
                }
            )
        ev_dir = settings.home_dir / "evidence" / job_id
        if ev_dir.is_dir():
            for child in sorted(ev_dir.iterdir()):
                if child.is_file() and child.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    cp = str(child.resolve())
                    if cp not in seen_paths:
                        seen_paths.add(cp)
                        items.append(
                            {
                                "path": cp,
                                "label": child.name,
                                "uploaded_at": datetime.fromtimestamp(
                                    child.stat().st_mtime, tz=timezone.utc
                                ).isoformat(),
                                "exists": True,
                            }
                        )
        return items

    def attach_job_evidence(
        self,
        job_id: str,
        *,
        verification_status: str | None = None,
        note: str = "",
        evidence_path: str | None = None,
        evidence_label: str = "",
    ) -> dict[str, Any]:
        """Persist manual verification status and/or screenshot evidence on a publish job."""
        allowed_statuses = {"confirmed", "under_review", "scheduled", "unconfirmed"}
        if verification_status is not None and verification_status not in allowed_statuses:
            raise ValueError(f"无效的核验状态: {verification_status}")
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if verification_status is not None:
                payload["verification_status"] = verification_status
                payload["verified_at"] = now
                _clear_attention_dismissed(payload)
            if note.strip():
                payload["verify_message"] = note.strip()
            elif verification_status is not None and not payload.get("verify_message"):
                payload["verify_message"] = f"手动更新核验状态：{verification_status}"
            if evidence_path and evidence_path.strip():
                ev_list = list(payload.get("evidence_files") or [])
                ev_list.append(
                    {
                        "path": evidence_path.strip(),
                        "label": evidence_label.strip() or Path(evidence_path.strip()).name,
                        "uploaded_at": now,
                    }
                )
                payload["evidence_files"] = ev_list[-20:]
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
            )
            log_parts = []
            if verification_status:
                log_parts.append(f"状态→{verification_status}")
            if evidence_path:
                log_parts.append(f"上传回执截图 {Path(evidence_path).name}")
            if note.strip():
                log_parts.append(note.strip())
            self._append_log(
                conn,
                job_id,
                "info",
                "回执与证据更新：" + ("；".join(log_parts) if log_parts else "已记录"),
                ts=now,
            )
        return self.get_job(job_id)

    def apply_publish_draft_result(
        self,
        job_id: str,
        *,
        ok: bool,
        work_url: str | None = None,
        message: str = "",
        saw_commit_point: bool = False,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Update platform draft job state only after a confirmed publish receipt."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if attempt_id is not None and payload.get("draft_publish_attempt_id") != attempt_id:
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    f"忽略过期的草稿发布回执（attempt_id={attempt_id}）：{message or '未匹配当前尝试'}",
                    ts=now,
                )
                return _row_to_job(row)
            current = JobStatus(row["status"])
            if ok:
                payload.pop("draft_publishing_in_progress", None)
                payload.pop("draft_publish_attempt_id", None)
                payload.pop("draft_publish_committed", None)
                if current in (JobStatus.SUCCESS, JobStatus.UNKNOWN):
                    payload["origin_save_draft"] = True
                    payload["save_draft"] = False
                    payload["draft_published"] = True
                    payload["draft_published_at"] = now
                    payload.pop("draft_publish_uncertain", None)
                    new_payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
                    next_status = JobStatus.SUCCESS.value
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET payload_json = ?,
                            status = ?,
                            work_url = COALESCE(?, work_url),
                            error_code = CASE WHEN ? = 'unknown' THEN NULL ELSE error_code END,
                            error_detail = CASE WHEN ? = 'unknown' THEN NULL ELSE error_detail END,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (new_payload_json, next_status, work_url, current.value, current.value, now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "info",
                        f"平台草稿已正式发布：{message or '完成'}",
                        ts=now,
                    )
                else:
                    conn.execute(
                        "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        f"收到平台草稿成功回执，但任务当前状态为 {current.value}，未自动覆盖状态：{message or '请人工核对'}",
                        ts=now,
                    )
            elif saw_commit_point or payload.get("draft_publish_committed"):
                payload.pop("draft_publishing_in_progress", None)
                payload.pop("draft_publish_attempt_id", None)
                payload.pop("draft_publish_committed", None)
                payload["draft_publish_uncertain"] = True
                new_payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
                err_msg = (
                    f"平台草稿发布已过提交点但未收到成功回执，已转为待核对状态：{message or '连接中断'}"
                )
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET payload_json = ?,
                        status = ?,
                        clicked_publish = 1,
                        error_detail = ?,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (new_payload_json, JobStatus.UNKNOWN.value, err_msg, now, job_id),
                )
                self._append_log(conn, job_id, "warning", err_msg, ts=now)
            else:
                changed = False
                for _k in ("draft_publishing_in_progress", "draft_publish_attempt_id", "draft_publish_committed"):
                    if payload.pop(_k, None) is not None:
                        changed = True
                if changed:
                    conn.execute(
                        "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                    )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    f"平台草稿发布未确认完成，请先核对线上状态：{message or '未完成'}",
                    ts=now,
                )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def record_work_deleted(self, job_id: str, *, message: str, permanent: bool = False) -> dict[str, Any]:
        mode = "彻底永久删除" if permanent else "移至回收站"
        self.append_job_log(job_id, "warning", f"线上作品操作（{mode}）：{message}")
        return self.get_job(job_id)

    def _collect_referenced_media_paths(self, settings: Settings) -> set[Path]:
        """Collect resolved paths under media_dir referenced by drafts, active/retryable, or recent batches."""
        media_root = settings.media_dir.resolve()
        referenced: set[Path] = set()
        recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

        def _maybe_add(raw: Any) -> None:
            if not isinstance(raw, str):
                return
            text = raw.strip()
            if not text:
                return
            try:
                p = Path(text).expanduser().resolve()
                if p.is_relative_to(media_root):
                    referenced.add(p)
            except (OSError, ValueError):
                return

        def _walk_json(obj: Any) -> None:
            if isinstance(obj, str):
                if str(media_root) in obj or obj.startswith(("/", "\\")) or ":" in obj[:3]:
                    _maybe_add(obj)
            elif isinstance(obj, list):
                for item in obj:
                    _walk_json(item)
            elif isinstance(obj, dict):
                for val in obj.values():
                    _walk_json(val)

        with self.db.read() as conn:
            for drow in conn.execute("SELECT data_json FROM local_drafts").fetchall():
                try:
                    _walk_json(json.loads(drow["data_json"] or "{}"))
                except ValueError:
                    pass
            for vrow in conn.execute("SELECT data_json FROM local_draft_versions").fetchall():
                try:
                    _walk_json(json.loads(vrow["data_json"] or "{}"))
                except ValueError:
                    pass
            for kvrow in conn.execute(
                "SELECT value_json FROM app_kv WHERE key = 'batch_publish_autosave'"
            ).fetchall():
                try:
                    _walk_json(json.loads(kvrow["value_json"] or "{}"))
                except ValueError:
                    pass
            batch_rows = conn.execute(
                """
                SELECT b.id, b.video_path, b.media_paths_json, b.cover_map_json,
                       b.composer_snapshot_json, b.created_at
                FROM publish_batches b
                WHERE b.created_at >= ?
                   OR EXISTS (
                       SELECT 1 FROM publish_jobs j
                       WHERE j.batch_id = b.id
                         AND j.status IN ('draft', 'validating', 'queued', 'running', 'waiting_human', 'failed', 'unknown')
                   )
                """,
                (recent_cutoff,),
            ).fetchall()
            for brow in batch_rows:
                _maybe_add(brow["video_path"])
                for col in ("media_paths_json", "cover_map_json", "composer_snapshot_json"):
                    try:
                        _walk_json(json.loads(brow[col] or "{}"))
                    except ValueError:
                        pass
            for jrow in conn.execute(
                """
                SELECT payload_json FROM publish_jobs
                WHERE status IN ('draft', 'validating', 'queued', 'running', 'waiting_human', 'failed', 'unknown')
                   OR created_at >= ?
                """,
                (recent_cutoff,),
            ).fetchall():
                try:
                    _walk_json(json.loads(jrow["payload_json"] or "{}"))
                except ValueError:
                    pass
        return referenced

    def _dir_size_bytes(self, root: Path) -> int:
        if not root.is_dir():
            return 0
        total = 0
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def _prune_all_unlocked_profile_caches(self, settings: Settings) -> dict[str, int]:
        """Prune regenerable caches inside unlocked browser_profile dirs and stale temp caches."""
        cleaned_profiles = 0
        freed_profile_bytes = 0
        skipped_locked = 0
        profiles_dir = settings.profiles_dir
        try:
            profiles_root = profiles_dir.resolve()
        except OSError:
            profiles_root = profiles_dir
        if profiles_dir.is_dir():
            for child in sorted(profiles_dir.iterdir()):
                try:
                    if child.is_symlink() or not child.is_dir():
                        continue
                    resolved = child.resolve()
                    if not resolved.is_relative_to(profiles_root):
                        continue
                except OSError:
                    continue
                bp = resolved / "browser_profile"
                if not bp.is_dir() or bp.is_symlink():
                    continue
                try:
                    with acquire_profile_lock(resolved):
                        res = prune_browser_profile_caches(bp)
                except ProfileLockError:
                    skipped_locked += 1
                    continue
                except OSError:
                    skipped_locked += 1
                    continue
                if res["skipped_locked"]:
                    skipped_locked += res["skipped_locked"]
                    continue
                if res["deleted_entries"] > 0:
                    cleaned_profiles += 1
                    freed_profile_bytes += res["freed_bytes"]
        temp_res = prune_stale_ephemeral_chrome_caches()
        return {
            "cleaned_profile_caches": cleaned_profiles,
            "freed_profile_cache_bytes": freed_profile_bytes,
            "skipped_locked_profiles": skipped_locked,
            "cleaned_temp_caches": temp_res["cleaned_temp_caches"],
            "freed_temp_cache_bytes": temp_res["freed_bytes"],
        }

    def _estimate_all_profile_cache_bytes(self, settings: Settings) -> int:
        profiles_dir = settings.profiles_dir
        if not profiles_dir.is_dir():
            return 0
        try:
            profiles_root = profiles_dir.resolve()
        except OSError:
            return 0
        total = 0
        for child in profiles_dir.iterdir():
            try:
                if child.is_symlink() or not child.is_dir():
                    continue
                resolved = child.resolve()
                if not resolved.is_relative_to(profiles_root):
                    continue
                bp = resolved / "browser_profile"
                if bp.is_dir() and not bp.is_symlink():
                    total += estimate_browser_profile_cache_bytes(bp)
            except OSError:
                continue
        return total

    def clean_orphan_media(self, settings: Settings) -> dict[str, Any]:
        """Safely delete unreferenced copies inside media_dir, cached thumbnails, and browser caches."""
        media_dir = settings.media_dir.resolve()
        referenced = self._collect_referenced_media_paths(settings)
        deleted_files = 0
        deleted_thumbs = 0
        freed_bytes = 0

        if media_dir.is_dir():
            for p in sorted(media_dir.iterdir()):
                if p.name == ".thumbs" or not p.is_file() or p.name.startswith(".intake."):
                    continue
                resolved = p.resolve()
                if not resolved.is_relative_to(media_dir):
                    continue
                if resolved in referenced:
                    continue
                try:
                    sz = resolved.stat().st_size
                    resolved.unlink()
                    deleted_files += 1
                    freed_bytes += sz
                except OSError:
                    pass

            thumbs_dir = media_dir / ".thumbs"
            if thumbs_dir.is_dir():
                for tp in sorted(thumbs_dir.iterdir()):
                    if not tp.is_file():
                        continue
                    resolved = tp.resolve()
                    if not resolved.is_relative_to(thumbs_dir.resolve()):
                        continue
                    try:
                        sz = resolved.stat().st_size
                        resolved.unlink()
                        deleted_thumbs += 1
                        freed_bytes += sz
                    except OSError:
                        pass

        prof_res = self._prune_all_unlocked_profile_caches(settings)
        freed_bytes += prof_res["freed_profile_cache_bytes"] + prof_res["freed_temp_cache_bytes"]

        return {
            "deleted_files": deleted_files,
            "deleted_thumbs": deleted_thumbs,
            "cleaned_profile_caches": prof_res["cleaned_profile_caches"],
            "freed_profile_cache_bytes": prof_res["freed_profile_cache_bytes"],
            "skipped_locked_profiles": prof_res["skipped_locked_profiles"],
            "freed_bytes": freed_bytes,
        }

    def _collect_active_thumb_keys(self) -> set[str]:
        """Compute thumbnail cache keys for unfinished jobs and drafts so active previews stay intact."""
        active_paths: set[Path] = set()

        def _add_path(raw: Any) -> None:
            if not isinstance(raw, str):
                return
            s = raw.strip()
            if not s:
                return
            try:
                resolved = Path(s).expanduser().resolve()
                if resolved.is_file():
                    active_paths.add(resolved)
            except OSError:
                pass

        with self.db.transaction() as conn:
            for drow in conn.execute("SELECT data_json FROM local_drafts").fetchall():
                try:
                    data = json.loads(drow["data_json"] or "{}")
                except ValueError:
                    continue
                if isinstance(data, dict):
                    _add_path(data.get("videoPath"))
                    _add_path(data.get("video_path"))
            for brow in conn.execute(
                """
                SELECT DISTINCT b.video_path
                FROM publish_batches b
                JOIN publish_jobs j ON j.batch_id = b.id
                WHERE j.status IN ('draft', 'validating', 'queued', 'running', 'waiting_human')
                """
            ).fetchall():
                _add_path(brow["video_path"])

        keys: set[str] = set()
        for target in active_paths:
            try:
                stat = target.stat()
            except OSError:
                continue
            for at in ("0.50", "0.00", "1.00"):
                for width in (320, 480, 640):
                    raw_key = f"{target}:{stat.st_size}:{stat.st_mtime_ns}:{at}:{width}".encode("utf-8")
                    keys.add(hashlib.sha256(raw_key).hexdigest()[:16])
        return keys

    def prune_expired_cache(
        self,
        settings: Settings,
        *,
        retention_days: int = 7,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Auto-prune completed-post thumbnails older than retention_days and legacy orphan media."""
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        else:
            current = current.astimezone(timezone.utc)
        cutoff_ts = (current - timedelta(days=max(1, int(retention_days)))).timestamp()

        media_dir = settings.media_dir.resolve()
        deleted_thumbs = 0
        deleted_media_files = 0
        freed_bytes = 0

        if media_dir.is_dir():
            thumbs_dir = media_dir / ".thumbs"
            if thumbs_dir.is_dir():
                active_keys = self._collect_active_thumb_keys()
                thumbs_root = thumbs_dir.resolve()
                for tp in sorted(thumbs_dir.iterdir()):
                    if not tp.is_file():
                        continue
                    resolved = tp.resolve()
                    if not resolved.is_relative_to(thumbs_root):
                        continue
                    if tp.stem in active_keys:
                        continue
                    try:
                        st = resolved.stat()
                    except OSError:
                        continue
                    if st.st_mtime >= cutoff_ts:
                        continue
                    try:
                        resolved.unlink()
                        deleted_thumbs += 1
                        freed_bytes += st.st_size
                    except OSError:
                        pass

            referenced = self._collect_referenced_media_paths(settings)
            for p in sorted(media_dir.iterdir()):
                if p.name == ".thumbs" or not p.is_file() or p.name.startswith(".intake."):
                    continue
                resolved = p.resolve()
                if not resolved.is_relative_to(media_dir):
                    continue
                if resolved in referenced:
                    continue
                try:
                    sz = resolved.stat().st_size
                    resolved.unlink()
                    deleted_media_files += 1
                    freed_bytes += sz
                except OSError:
                    pass

        prof_res = self._prune_all_unlocked_profile_caches(settings)
        freed_bytes += prof_res["freed_profile_cache_bytes"] + prof_res["freed_temp_cache_bytes"]

        return {
            "deleted_thumbs": deleted_thumbs,
            "deleted_media_files": deleted_media_files,
            "cleaned_profile_caches": prof_res["cleaned_profile_caches"],
            "freed_profile_cache_bytes": prof_res["freed_profile_cache_bytes"],
            "cleaned_temp_caches": prof_res["cleaned_temp_caches"],
            "freed_bytes": freed_bytes,
        }

    def _remove_failure_artifacts(self, failures_dir: Path | None, job_ids: list[str]) -> int:
        if failures_dir is None or not job_ids or not failures_dir.is_dir():
            return 0
        removed = 0
        root = failures_dir.resolve()
        for fp in list(failures_dir.iterdir()):
            if not fp.is_file():
                continue
            name = fp.name
            if not any(jid in name for jid in job_ids):
                continue
            try:
                resolved = fp.resolve()
                if resolved.is_relative_to(root):
                    resolved.unlink()
                    removed += 1
            except OSError:
                pass
        return removed

    def delete_batch(self, batch_id: str, *, failures_dir: Path | None = None) -> dict[str, Any]:
        """Delete a single finished publish batch and cascade its jobs & job logs."""
        now = _utc_now()
        with self.db.transaction() as conn:
            brow = conn.execute(
                "SELECT id, title_hint FROM publish_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if brow is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            jrows = conn.execute(
                "SELECT id, status FROM publish_jobs WHERE batch_id = ?",
                (batch_id,),
            ).fetchall()
            if any(str(r["status"]) in _ACTIVE_BATCH_STATUSES for r in jrows):
                raise InvalidTransitionError("该批次仍有等待中或执行中的任务，请先取消或等待完成后再删除")
            job_ids = [str(r["id"]) for r in jrows]
            conn.execute("DELETE FROM publish_batches WHERE id = ?", (batch_id,))
            conn.execute(
                """
                INSERT INTO system_logs (ts, level, category, action, platform, account_id, job_id, error_code, message, detail)
                VALUES (?, 'info', 'job_action', 'delete_batch', NULL, NULL, NULL, NULL, ?, ?)
                """,
                (
                    now,
                    f"已删除投稿记录批次 {brow['title_hint'] or batch_id}",
                    json.dumps({"batch_id": batch_id, "deleted_jobs": len(job_ids)}, ensure_ascii=False),
                ),
            )
        removed_artifacts = self._remove_failure_artifacts(failures_dir, job_ids)
        return {
            "deleted_batch_id": batch_id,
            "deleted_jobs": len(job_ids),
            "removed_artifacts": removed_artifacts,
        }

    def cleanup_batches(
        self,
        *,
        scope: str = "finished",
        older_than_days: int | None = None,
        include_unknown: bool = False,
        failures_dir: Path | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Bulk-delete finished publish batches according to scope while protecting active jobs."""
        clean_scope = (scope or "finished").strip().lower()
        if clean_scope not in {"dry_run", "older_than_days", "finished"}:
            raise ValueError(f"Unsupported cleanup scope: {clean_scope}")

        days = 7 if older_than_days is None else int(older_than_days)
        if days < 0:
            raise ValueError("older_than_days must be >= 0")

        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        else:
            current = current.astimezone(timezone.utc)
        cutoff = current - timedelta(days=days)

        now_iso = _utc_now()
        deleted_batch_ids: list[str] = []
        deleted_job_ids: list[str] = []
        with self.db.transaction() as conn:
            batch_rows = conn.execute("SELECT id, created_at FROM publish_batches").fetchall()
            skipped_active = 0
            skipped_unknown = 0
            for brow in batch_rows:
                bid = str(brow["id"])
                job_rows = conn.execute(
                    "SELECT id, status, payload_json, updated_at, work_id FROM publish_jobs WHERE batch_id = ?",
                    (bid,),
                ).fetchall()
                if any(str(jr["status"] or "") in _ACTIVE_BATCH_STATUSES for jr in job_rows):
                    skipped_active += 1
                    continue
                if any(str(jr["status"] or "") == "unknown" for jr in job_rows) and not include_unknown:
                    skipped_unknown += 1
                    continue

                if clean_scope == "dry_run":
                    if not job_rows:
                        continue
                    all_dry = True
                    for jr in job_rows:
                        try:
                            jpayload = json.loads(jr["payload_json"] or "{}")
                        except ValueError:
                            jpayload = {}
                        if not (bool(jpayload.get("dry_run")) or str(jr["work_id"] or "").startswith("dryrun_")):
                            all_dry = False
                            break
                    if not all_dry:
                        continue
                elif clean_scope == "older_than_days":
                    batch_ts = _parse_iso_utc_safe(brow["created_at"])
                    job_ts_list = [_parse_iso_utc_safe(jr["updated_at"]) for jr in job_rows]
                    latest_ts = max([t for t in [batch_ts, *job_ts_list] if t is not None], default=None)
                    if latest_ts is None or latest_ts > cutoff:
                        continue

                deleted_batch_ids.append(bid)
                deleted_job_ids.extend(str(jr["id"]) for jr in job_rows)

            if deleted_batch_ids:
                placeholders = ",".join("?" for _ in deleted_batch_ids)
                conn.execute(
                    f"DELETE FROM publish_batches WHERE id IN ({placeholders})",
                    deleted_batch_ids,
                )
                conn.execute(
                    """
                    INSERT INTO system_logs (ts, level, category, action, platform, account_id, job_id, error_code, message, detail)
                    VALUES (?, 'info', 'job_action', 'cleanup_batches', NULL, NULL, NULL, NULL, ?, ?)
                    """,
                    (
                        now_iso,
                        f"已批量清理 {len(deleted_batch_ids)} 条投稿记录（范围：{clean_scope}）",
                        json.dumps(
                            {
                                "scope": clean_scope,
                                "older_than_days": days if clean_scope == "older_than_days" else None,
                                "include_unknown": include_unknown,
                                "deleted_batches": len(deleted_batch_ids),
                                "deleted_jobs": len(deleted_job_ids),
                                "skipped_active": skipped_active,
                                "skipped_unknown": skipped_unknown,
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
        removed_artifacts = self._remove_failure_artifacts(failures_dir, deleted_job_ids)
        return {
            "deleted_batches": len(deleted_batch_ids),
            "deleted_jobs": len(deleted_job_ids),
            "skipped_active": skipped_active,
            "skipped_unknown": skipped_unknown,
            "removed_artifacts": removed_artifacts,
        }

    def mark_draft_published_manual(
        self,
        job_id: str,
        *,
        work_url: str | None = None,
        work_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Record that a user manually published a saved platform draft in the creator backend."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            is_draft = bool(
                payload.get("save_draft")
                or payload.get("origin_save_draft")
                or str(payload.get("publish_mode") or "").lower() == "manual"
            )
            if not is_draft:
                raise InvalidTransitionError("该任务不是平台草稿任务，无法标记草稿已发布")
            if payload.get("draft_published"):
                raise InvalidTransitionError("该平台草稿已标记为正式发布")
            payload["origin_save_draft"] = True
            payload["save_draft"] = False
            payload["draft_published"] = True
            payload["draft_published_at"] = now
            payload.pop("draft_publish_uncertain", None)
            payload.pop("draft_publishing_in_progress", None)
            payload.pop("draft_publish_attempt_id", None)
            payload.pop("draft_publish_committed", None)
            clean_url = work_url.strip() if work_url and work_url.strip() else None
            clean_wid = work_id.strip() if work_id and work_id.strip() else None
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    status = ?,
                    work_url = COALESCE(?, work_url),
                    work_id = COALESCE(?, work_id),
                    error_code = NULL,
                    error_detail = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    JobStatus.SUCCESS.value,
                    clean_url,
                    clean_wid,
                    now,
                    job_id,
                ),
            )
            detail = note.strip() or "用户已在平台后台手动正式发布该草稿"
            if clean_url:
                detail = f"{detail}（链接：{clean_url}）"
            self._append_log(conn, job_id, "info", detail, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def storage_summary(self, settings: Settings, *, retention_days: int | None = None) -> dict[str, Any]:
        import os
        import sys

        from sadou.upstream_bridge import (
            check_engine_dependencies,
            is_vendored_engine_available,
            resolve_upstream_sau_executable,
        )

        upstream_cmd = resolve_upstream_sau_executable()
        engine_deps = check_engine_dependencies()
        py_exe = Path(sys.executable).resolve()
        bin_dir = Path(sys.executable).parent
        cli_names = ("sadou.exe", "sau-desk.exe") if os.name == "nt" else ("sadou", "sau-desk")
        mcp_names = ("sadou-mcp.exe", "sau-mcp.exe") if os.name == "nt" else ("sadou-mcp", "sau-mcp")
        bundled_cli = next(
            (str((bin_dir / name).resolve()) for name in cli_names if (bin_dir / name).is_file()),
            None,
        )
        bundled_mcp = next(
            (str((bin_dir / name).resolve()) for name in mcp_names if (bin_dir / name).is_file()),
            None,
        )
        # Prefer `python -m sadou.mcp_server` on POSIX because pip-generated console scripts
        # hardcode the build-machine interpreter path in their shebang and break after relocation.
        use_bundled_mcp_wrapper = bool(bundled_mcp and os.name == "nt")
        mcp_config = (
            {"command": bundled_mcp, "args": []}
            if use_bundled_mcp_wrapper and bundled_mcp
            else {"command": str(py_exe), "args": ["-m", "sadou.mcp_server"]}
        )
        db_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(settings.db_path) + suffix)
            if p.is_file():
                db_bytes += p.stat().st_size

        log_files = []
        log_bytes = 0
        if settings.logs_dir.is_dir():
            for p in sorted(settings.logs_dir.iterdir()):
                if p.is_file() and p.suffix == ".log":
                    sz = p.stat().st_size
                    log_bytes += sz
                    log_files.append({"name": p.name, "size_bytes": sz})

        engine_log_file_count = 0
        if settings.engine_logs_dir.is_dir():
            for p in sorted(settings.engine_logs_dir.iterdir()):
                if p.is_file() and ".log" in p.name:
                    sz = p.stat().st_size
                    log_bytes += sz
                    engine_log_file_count += 1
                    log_files.append({"name": f"engine/{p.name}", "size_bytes": sz})

        failure_artifact_count = 0
        if settings.failures_dir.is_dir():
            for p in sorted(settings.failures_dir.iterdir()):
                if p.is_file():
                    try:
                        log_bytes += p.stat().st_size
                        failure_artifact_count += 1
                    except OSError:
                        continue

        job_log_row = self.db.fetchone("SELECT COUNT(*) AS cnt FROM job_logs")
        job_log_count = int(job_log_row["cnt"]) if job_log_row else 0
        sys_log_row = self.db.fetchone("SELECT COUNT(*) AS cnt FROM system_logs")
        system_log_count = int(sys_log_row["cnt"]) if sys_log_row else 0

        media_dir = settings.media_dir.resolve()
        thumbs_dir = media_dir / ".thumbs"
        thumbs_bytes = self._dir_size_bytes(thumbs_dir)
        profiles_bytes = self._dir_size_bytes(settings.profiles_dir)
        profiles_cache_bytes = self._estimate_all_profile_cache_bytes(settings)
        profiles_core_bytes = max(0, profiles_bytes - profiles_cache_bytes)
        updates_bytes = self._dir_size_bytes(settings.updates_dir)
        evidence_bytes = self._dir_size_bytes(settings.evidence_dir)
        engine_runtime_bytes = self._dir_size_bytes(settings.home_dir / "engine-runtime")
        backups_bytes = self._dir_size_bytes(settings.backups_dir)
        referenced = self._collect_referenced_media_paths(settings)
        media_bytes = 0
        orphan_count = 0
        orphan_bytes = 0
        if media_dir.is_dir():
            for p in media_dir.iterdir():
                if p.name == ".thumbs" or not p.is_file() or p.name.startswith(".intake."):
                    continue
                try:
                    sz = p.stat().st_size
                except OSError:
                    continue
                media_bytes += sz
                if p.resolve() not in referenced:
                    orphan_count += 1
                    orphan_bytes += sz

        return {
            "home_dir": str(settings.home_dir),
            "db_path": str(settings.db_path),
            "db_schema_version": self.db.schema_version(),
            "db_size_bytes": db_bytes,
            "media_size_bytes": media_bytes,
            "thumbs_size_bytes": thumbs_bytes,
            "profiles_size_bytes": profiles_bytes,
            "profiles_cache_bytes": profiles_cache_bytes,
            "profiles_core_bytes": profiles_core_bytes,
            "updates_size_bytes": updates_bytes,
            "evidence_size_bytes": evidence_bytes,
            "engine_runtime_size_bytes": engine_runtime_bytes,
            "backups_size_bytes": backups_bytes,
            "orphan_media_count": orphan_count,
            "orphan_media_bytes": orphan_bytes,
            "profiles_dir": str(settings.profiles_dir),
            "logs_dir": str(settings.logs_dir),
            "media_dir": str(settings.media_dir),
            "log_file_count": len(log_files),
            "engine_log_file_count": engine_log_file_count,
            "failure_artifact_count": failure_artifact_count,
            "log_files": log_files,
            "logs_size_bytes": log_bytes,
            "job_log_count": job_log_count,
            "system_log_count": system_log_count,
            "log_retention_days": retention_days if retention_days is not None else default_retention_days(),
            "token_path": str(settings.token_path),
            "daemon_info_path": str(settings.daemon_info_path),
            "patchright_installed": importlib.util.find_spec("patchright") is not None,
            "upstream_sau_installed": upstream_cmd is not None,
            "upstream_sau_bin": " ".join(upstream_cmd) if upstream_cmd else None,
            "engine_vendored": is_vendored_engine_available(),
            "engine_deps_ok": engine_deps["ok"],
            "engine_missing_deps": engine_deps["missing"],
            "python_executable": str(py_exe),
            "bundled_cli_path": bundled_cli,
            "bundled_mcp_path": bundled_mcp,
            "mcp_config": mcp_config,
        }

    # ------------------------------------------------------------------
    # Reschedule & Media Relink
    # ------------------------------------------------------------------
    def reschedule_job(
        self,
        job_id: str,
        *,
        scheduled_at: str | None,
        publish_mode: str = "scheduled",
    ) -> dict[str, Any]:
        clean_mode = str(publish_mode or "").strip().lower()
        if clean_mode not in VALID_PUBLISH_MODES:
            raise ValueError(
                f"无效的发布模式「{clean_mode}」，仅支持 automatic / scheduled / manual"
            )
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current not in (JobStatus.QUEUED, JobStatus.FAILED):
                raise InvalidTransitionError(
                    f"仅排队中或失败的任务可修改时间（当前状态：{current.value}）"
                )
            self.assert_no_profile_dir_conflict(str(row["account_id"]), conn=conn, action_label="修改任务排期")
            _rs_payload = json.loads(row["payload_json"] or "{}")
            if not bool(_rs_payload.get("dry_run", False)):
                self.assert_account_not_quarantined(str(row["account_id"]), conn=conn, action_label="修改任务排期")
                acc_plat_row = conn.execute(
                    "SELECT platform FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_plat_row is None or str(acc_plat_row["platform"]).lower() != str(row["platform"]).lower():
                    raise ValueError("任务平台与账号所属平台不一致，已阻止修改排期")
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            assert batch_row is not None
            payload = json.loads(row["payload_json"] or "{}")
            if _is_draft_payload(payload) and not payload.get("draft_published"):
                raise InvalidTransitionError(
                    "平台草稿任务不能通过改期直接转为公开发布，请先在草稿箱核对发布或新建投稿"
                )
            payload["publish_mode"] = clean_mode
            if clean_mode == "scheduled":
                _parse_and_validate_schedule(scheduled_at, require_future=True)
                clean_sched = str(scheduled_at).strip()
                strategy = resolve_schedule_strategy(
                    str(row["platform"]),
                    payload.get("schedule_strategy"),
                    content_type=str(batch_row["content_type"] or "video"),
                )
                # Enforce native platform scheduling policy (lead time, max window, minute step).
                policy_check = validate_publish_payload(
                    str(row["platform"]),
                    content_type=str(batch_row["content_type"] or "video"),
                    video_path=str(batch_row["video_path"] or ""),
                    media_paths=json.loads(batch_row["media_paths_json"] or "[]"),
                    content_body=str(batch_row["content_body"] or ""),
                    title=str(payload.get("title") or batch_row["title_hint"] or ""),
                    description=str(payload.get("description") or ""),
                    tags=list(payload.get("tags") or []),
                    publish_mode="scheduled",
                    scheduled_at=clean_sched,
                    schedule_strategy=strategy,
                    dry_run=True,
                    check_file_exists=False,
                )
                sched_errors = [
                    e for e in policy_check["errors"] if ("定时" in e or "分钟" in e or "未来" in e or "提前" in e)
                ]
                if sched_errors:
                    raise ValueError(sched_errors[0])
                payload["scheduled_at"] = clean_sched
                payload["schedule_strategy"] = strategy
                payload.pop("schedule_cleared", None)
            else:
                payload["scheduled_at"] = None
                payload["schedule_cleared"] = True
                payload.pop("schedule_strategy", None)

            canonical_payload = _canonical_idempotency_payload(
                payload,
                platform=str(row["platform"]),
                batch_scheduled_at=batch_row["scheduled_at"],
            )
            new_idem_key = compute_idempotency_key(
                str(batch_row["video_sha256"]),
                str(row["account_id"]),
                str(row["platform"]),
                canonical_payload,
            )
            conflict = _find_duplicate_active_job(
                conn,
                video_sha256=str(batch_row["video_sha256"]),
                account_id=str(row["account_id"]),
                platform=str(row["platform"]),
                canonical_key=new_idem_key,
                exclude_job_id=job_id,
            )
            if conflict is not None:
                raise DuplicateJobError(
                    existing_job_id=conflict["id"],
                    existing_status=conflict["status"],
                    idempotency_key=new_idem_key,
                )

            new_payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            next_status = JobStatus.QUEUED.value if current is JobStatus.FAILED else current.value
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    idempotency_key = ?,
                    status = ?,
                    paused = 0,
                    error_code = CASE WHEN ? = 'failed' THEN NULL ELSE error_code END,
                    error_detail = CASE WHEN ? = 'failed' THEN NULL ELSE error_detail END,
                    clicked_publish = 0,
                    lease_until = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_payload_json, new_idem_key, next_status, current.value, current.value, now, job_id),
            )
            self._append_log(
                conn,
                job_id,
                "info",
                f"已调整发布时间：{scheduled_at or '立即发布'}（模式：{clean_mode}）",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def relink_batch_media(
        self,
        batch_id: str,
        *,
        video_path: str,
        video_sha256: str = "",
        target_job_id: str | None = None,
    ) -> dict[str, Any]:
        clean_path = str(video_path or "").strip()
        if not clean_path:
            raise ValueError("文件路径不能为空")
        clean_sha = str(video_sha256 or "").strip()

        def _is_job_relinkable(row: sqlite3.Row) -> bool:
            st = str(row["status"])
            jp = json.loads(row["payload_json"] or "{}")
            if st not in ("failed", "cancelled", "queued"):
                return False
            if bool(row["clicked_publish"]) or bool(jp.get("draft_publishing_in_progress")):
                return False
            return True

        def _ensure_job_relinkable(row: sqlite3.Row) -> None:
            st = str(row["status"])
            jp = json.loads(row["payload_json"] or "{}")
            if st not in ("failed", "cancelled", "queued"):
                raise InvalidTransitionError(
                    f"不能更换已完成、待核对或执行中任务的素材（任务 {row['id']} 状态：{st}）"
                )
            if bool(row["clicked_publish"]) or bool(jp.get("draft_publishing_in_progress")):
                raise InvalidTransitionError(
                    f"任务 {row['id']} 已进入发布提交阶段，禁止更换素材文件"
                )

        # Fail fast via read-only checks before hashing large files outside the writer transaction.
        pre_batch = self.db.fetchone(
            "SELECT id FROM publish_batches WHERE id = ?", (batch_id,)
        )
        if pre_batch is None:
            raise NotFoundError(f"Batch not found: {batch_id}")
        pre_jobs = self.db.fetchall(
            "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
            (batch_id,),
        )
        if target_job_id:
            pre_target = next((r for r in pre_jobs if r["id"] == target_job_id), None)
            if pre_target is None:
                raise NotFoundError(f"Job not found in batch: {target_job_id}")
            _ensure_job_relinkable(pre_target)
        else:
            for r in pre_jobs:
                _ensure_job_relinkable(r)

        target_file = Path(clean_path).expanduser()
        if not target_file.is_file():
            raise ValueError("指定的替换视频文件不存在或无法读取")
        hasher = hashlib.sha256()
        with target_file.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
        actual_sha = hasher.hexdigest()
        if clean_sha and clean_sha != actual_sha:
            raise ValueError("提供的文件校验值与磁盘文件实际内容不一致，请重新选择文件")
        next_sha = actual_sha

        now = _utc_now()
        with self.db.transaction() as conn:
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            orig_sha = str(batch_row["video_sha256"])
            orig_path = str(batch_row["video_path"])
            all_jobs = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

            def _load_snapshot_dict() -> dict[str, Any]:
                try:
                    parsed = json.loads(batch_row["composer_snapshot_json"] or "{}")
                    return parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    return {}

            target_row: sqlite3.Row | None = None
            other_jobs: list[sqlite3.Row] = []
            if target_job_id:
                target_row = next((r for r in all_jobs if r["id"] == target_job_id), None)
                if target_row is None:
                    raise NotFoundError(f"Job not found in batch: {target_job_id}")
                _ensure_job_relinkable(target_row)
                other_jobs = [r for r in all_jobs if r["id"] != target_job_id]
            else:
                for r in all_jobs:
                    _ensure_job_relinkable(r)

            has_protected_sibling = any(not _is_job_relinkable(r) for r in other_jobs)
            should_split_target = bool(
                target_row is not None
                and other_jobs
                and (next_sha != orig_sha or clean_path != orig_path or has_protected_sibling)
            )

            # Isolate replacement when changing media hash or when sibling jobs are protected.
            if should_split_target and target_row is not None:
                target_payload = json.loads(target_row["payload_json"] or "{}")
                target_acc_id = str(target_row["account_id"])
                canonical_target = _canonical_idempotency_payload(
                    target_payload,
                    platform=str(target_row["platform"]),
                    batch_scheduled_at=batch_row["scheduled_at"],
                )
                new_idem = compute_idempotency_key(
                    next_sha,
                    target_acc_id,
                    str(target_row["platform"]),
                    canonical_target,
                )
                conflict = _find_duplicate_active_job(
                    conn,
                    video_sha256=next_sha,
                    account_id=target_acc_id,
                    platform=str(target_row["platform"]),
                    canonical_key=new_idem,
                    exclude_job_id=target_job_id,
                )
                if conflict is not None:
                    raise DuplicateJobError(
                        existing_job_id=conflict["id"],
                        existing_status=conflict["status"],
                        idempotency_key=new_idem,
                    )
                orig_snap = _load_snapshot_dict()
                new_snap: dict[str, Any] = {}
                if orig_snap:
                    new_snap = dict(orig_snap)
                    new_snap["videoPath"] = clean_path
                    new_snap["videoSha"] = next_sha
                    new_snap["videoFilename"] = Path(clean_path).name
                    new_snap["selectedIds"] = [target_acc_id]
                    new_snap["selectedGroupIds"] = []
                    orig_ovs = orig_snap.get("accountOverrides")
                    if isinstance(orig_ovs, dict):
                        new_snap["accountOverrides"] = (
                            {target_acc_id: orig_ovs[target_acc_id]}
                            if target_acc_id in orig_ovs
                            else {}
                        )
                    trimmed_snap = dict(orig_snap)
                    if isinstance(orig_snap.get("selectedIds"), list):
                        trimmed_snap["selectedIds"] = [
                            aid for aid in orig_snap["selectedIds"] if aid != target_acc_id
                        ]
                    if isinstance(orig_snap.get("accountOverrides"), dict):
                        trimmed_snap["accountOverrides"] = {
                            k: v
                            for k, v in orig_snap["accountOverrides"].items()
                            if k != target_acc_id
                        }
                    conn.execute(
                        "UPDATE publish_batches SET composer_snapshot_json = ? WHERE id = ?",
                        (json.dumps(trimmed_snap, ensure_ascii=False), batch_id),
                    )
                new_batch_id = _new_id("bat")
                conn.execute(
                    """
                    INSERT INTO publish_batches (
                        id, title_hint, content_type, video_path, video_sha256,
                        media_paths_json, content_body, article_theme, group_ids_json,
                        cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_batch_id,
                        batch_row["title_hint"],
                        batch_row["content_type"],
                        clean_path,
                        next_sha,
                        batch_row["media_paths_json"],
                        batch_row["content_body"],
                        batch_row["article_theme"],
                        batch_row["group_ids_json"],
                        batch_row["cover_map_json"],
                        batch_row["scheduled_at"],
                        batch_row["ai_declaration"],
                        json.dumps(new_snap, ensure_ascii=False),
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE publish_jobs SET batch_id = ?, idempotency_key = ?, updated_at = ? WHERE id = ?",
                    (new_batch_id, new_idem, now, target_job_id),
                )
                self._append_log(
                    conn,
                    target_job_id,
                    "info",
                    f"已独立关联新素材文件（未影响原批次其他账号）：{clean_path}",
                    ts=now,
                )
                new_batch_row = conn.execute(
                    "SELECT * FROM publish_batches WHERE id = ?", (new_batch_id,)
                ).fetchone()
                new_job_rows = conn.execute(
                    "SELECT * FROM publish_jobs WHERE batch_id = ?", (new_batch_id,)
                ).fetchall()
                assert new_batch_row is not None
                result = _row_to_batch(new_batch_row)
                result["jobs"] = [_row_to_job(r) for r in new_job_rows]
                return result

            if next_sha != orig_sha:
                if not target_job_id and len(all_jobs) > 1:
                    raise ValueError(
                        "该批次包含多个账号任务，无法整批替换为不同视频文件；请指定 target_job_id 或单独新建投稿"
                    )
                for r in all_jobs:
                    _ensure_job_relinkable(r)
                for r in all_jobs:
                    j_payload = json.loads(r["payload_json"] or "{}")
                    canonical_j = _canonical_idempotency_payload(
                        j_payload,
                        platform=str(r["platform"]),
                        batch_scheduled_at=batch_row["scheduled_at"],
                    )
                    new_idem = compute_idempotency_key(
                        next_sha, str(r["account_id"]), str(r["platform"]), canonical_j
                    )
                    conflict = _find_duplicate_active_job(
                        conn,
                        video_sha256=next_sha,
                        account_id=str(r["account_id"]),
                        platform=str(r["platform"]),
                        canonical_key=new_idem,
                        exclude_job_id=str(r["id"]),
                    )
                    if conflict is not None:
                        raise DuplicateJobError(
                            existing_job_id=conflict["id"],
                            existing_status=conflict["status"],
                            idempotency_key=new_idem,
                        )
                    conn.execute(
                        "UPDATE publish_jobs SET idempotency_key = ?, updated_at = ? WHERE id = ?",
                        (new_idem, now, r["id"]),
                    )

            updated_snap = _load_snapshot_dict()
            if updated_snap:
                updated_snap["videoPath"] = clean_path
                updated_snap["videoSha"] = next_sha
                updated_snap["videoFilename"] = Path(clean_path).name
                conn.execute(
                    "UPDATE publish_batches SET video_path = ?, video_sha256 = ?, composer_snapshot_json = ? WHERE id = ?",
                    (clean_path, next_sha, json.dumps(updated_snap, ensure_ascii=False), batch_id),
                )
            else:
                conn.execute(
                    "UPDATE publish_batches SET video_path = ?, video_sha256 = ? WHERE id = ?",
                    (clean_path, next_sha, batch_id),
                )
            failed_rows = conn.execute(
                "SELECT id FROM publish_jobs WHERE batch_id = ? AND status = 'failed'",
                (batch_id,),
            ).fetchall()
            for r in failed_rows:
                self._append_log(conn, r["id"], "info", f"已重新关联素材文件：{clean_path}", ts=now)
            updated_batch = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()
        assert updated_batch is not None
        result = _row_to_batch(updated_batch)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result

    # ------------------------------------------------------------------
    # Publish templates CRUD
    # ------------------------------------------------------------------
    def list_templates(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM publish_templates ORDER BY updated_at DESC, name ASC")
        return [_row_to_template(r) for r in rows]

    def create_template(
        self,
        *,
        name: str,
        content_type: str = "video",
        group_ids: list[str] | None = None,
        account_ids: list[str] | None = None,
        category: str = "",
        tags: list[str] | None = None,
        description_suffix: str = "",
        originality: str = "",
        creation_statement: str = "",
        default_publish_mode: str = "immediate",
        default_schedule_time: str = "18:00",
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("模板名称不能为空")
        tid = _new_id("tpl")
        now = _utc_now()
        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO publish_templates (
                        id, name, content_type, group_ids_json, account_ids_json,
                        category, tags_json, description_suffix, originality,
                        creation_statement, default_publish_mode, default_schedule_time,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        clean_name,
                        (content_type or "video").strip(),
                        json.dumps(_dedupe_ids(group_ids), ensure_ascii=False),
                        json.dumps(_dedupe_ids(account_ids), ensure_ascii=False),
                        category.strip(),
                        json.dumps([t.strip() for t in (tags or []) if t.strip()], ensure_ascii=False),
                        description_suffix.strip(),
                        originality.strip(),
                        creation_statement.strip(),
                        (default_publish_mode or "immediate").strip(),
                        (default_schedule_time or "18:00").strip(),
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM publish_templates WHERE id = ?", (tid,)).fetchone()
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"已存在同名模板：{clean_name}") from exc
        assert row is not None
        return _row_to_template(row)

    def update_template(self, template_id: str, **fields: Any) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM publish_templates WHERE id = ?", (template_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Template not found: {template_id}")
            next_name = (
                str(fields["name"]).strip()
                if fields.get("name") is not None
                else row["name"]
            )
            if not next_name:
                raise ValueError("模板名称不能为空")
            try:
                conn.execute(
                    """
                    UPDATE publish_templates
                    SET name = ?,
                        content_type = ?,
                        group_ids_json = ?,
                        account_ids_json = ?,
                        category = ?,
                        tags_json = ?,
                        description_suffix = ?,
                        originality = ?,
                        creation_statement = ?,
                        default_publish_mode = ?,
                        default_schedule_time = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        next_name,
                        str(fields["content_type"]).strip()
                        if fields.get("content_type") is not None
                        else row["content_type"],
                        json.dumps(_dedupe_ids(fields["group_ids"]), ensure_ascii=False)
                        if fields.get("group_ids") is not None
                        else row["group_ids_json"],
                        json.dumps(_dedupe_ids(fields["account_ids"]), ensure_ascii=False)
                        if fields.get("account_ids") is not None
                        else row["account_ids_json"],
                        str(fields["category"]).strip()
                        if fields.get("category") is not None
                        else row["category"],
                        json.dumps(
                            [str(t).strip() for t in fields["tags"] if str(t).strip()],
                            ensure_ascii=False,
                        )
                        if fields.get("tags") is not None
                        else row["tags_json"],
                        str(fields["description_suffix"]).strip()
                        if fields.get("description_suffix") is not None
                        else row["description_suffix"],
                        str(fields["originality"]).strip()
                        if fields.get("originality") is not None
                        else row["originality"],
                        str(fields["creation_statement"]).strip()
                        if fields.get("creation_statement") is not None
                        else row["creation_statement"],
                        str(fields["default_publish_mode"]).strip()
                        if fields.get("default_publish_mode") is not None
                        else row["default_publish_mode"],
                        str(fields["default_schedule_time"]).strip()
                        if fields.get("default_schedule_time") is not None
                        else row["default_schedule_time"],
                        now,
                        template_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"已存在同名模板：{next_name}") from exc
            updated = conn.execute(
                "SELECT * FROM publish_templates WHERE id = ?", (template_id,)
            ).fetchone()
        assert updated is not None
        return _row_to_template(updated)

    def delete_template(self, template_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM publish_templates WHERE id = ?", (template_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Template not found: {template_id}")
            conn.execute("DELETE FROM publish_templates WHERE id = ?", (template_id,))
        return {"deleted": True, "id": template_id}

    # ------------------------------------------------------------------
    # Local drafts CRUD
    # ------------------------------------------------------------------
    def list_drafts(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT * FROM local_drafts ORDER BY is_autosave DESC, updated_at DESC"
        )
        return [_row_to_local_draft(r) for r in rows]

    def _snapshot_draft_version(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        reason: str = "save",
        max_versions: int = 20,
    ) -> None:
        conn.execute(
            """
            INSERT INTO local_draft_versions (id, draft_id, title, content_type, data_json, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _new_id("dfv"),
                row["id"],
                row["title"] or "",
                row["content_type"] or "video",
                row["data_json"] or "{}",
                reason,
                _utc_now(),
            ),
        )
        old_rows = conn.execute(
            """
            SELECT id FROM local_draft_versions
            WHERE draft_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT -1 OFFSET ?
            """,
            (row["id"], max_versions),
        ).fetchall()
        for old in old_rows:
            conn.execute("DELETE FROM local_draft_versions WHERE id = ?", (old["id"],))

    def save_draft(
        self,
        *,
        draft_id: str | None = None,
        title: str = "",
        content_type: str = "video",
        data: dict[str, Any],
        is_autosave: bool = False,
        promote_autosave: bool = False,
    ) -> dict[str, Any]:
        did = draft_id.strip() if draft_id and draft_id.strip() else (
            "autosave_current" if is_autosave else _new_id("dft")
        )
        now = _utc_now()
        payload_json = json.dumps(_stamp_json_v(data), ensure_ascii=False)
        clean_title = (title or "").strip()[:160]
        clean_ct = (content_type or "video").strip()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM local_drafts WHERE id = ?", (did,)
            ).fetchone()
            if (
                existing is not None
                and not is_autosave
                and not bool(existing["is_autosave"])
                and (
                    (existing["title"] or "") != clean_title
                    or (existing["data_json"] or "{}") != payload_json
                    or (existing["content_type"] or "video") != clean_ct
                )
            ):
                self._snapshot_draft_version(conn, existing, reason="save")
            created_at = existing["created_at"] if existing is not None else now
            conn.execute(
                """
                INSERT INTO local_drafts (id, title, content_type, data_json, is_autosave, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    content_type = excluded.content_type,
                    data_json = excluded.data_json,
                    is_autosave = excluded.is_autosave,
                    updated_at = excluded.updated_at
                """,
                (did, clean_title, clean_ct, payload_json, int(bool(is_autosave)), created_at, now),
            )
            if not is_autosave and promote_autosave and did != "autosave_current":
                conn.execute("DELETE FROM local_drafts WHERE id = 'autosave_current'")
            row = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (did,)).fetchone()
        assert row is not None
        return _row_to_local_draft(row)

    def list_draft_versions(self, draft_id: str) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            exists = conn.execute("SELECT id FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if exists is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            rows = conn.execute(
                """
                SELECT * FROM local_draft_versions
                WHERE draft_id = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (draft_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                data = json.loads(r["data_json"] or "{}")
                if not isinstance(data, dict):
                    data = {}
            except ValueError:
                data = {}
            ct = str(r["content_type"] or "video")
            account_count = len(data.get("selectedIds") or []) if isinstance(data.get("selectedIds"), list) else 0
            media_count = (
                len(data.get("noteImages") or [])
                if ct == "image_note" and isinstance(data.get("noteImages"), list)
                else (1 if data.get("videoPath") else 0)
            )
            body_text = (
                str(data.get("articleBody") or "")
                if ct == "article"
                else str(data.get("description") or "")
            )
            out.append(
                {
                    "id": r["id"],
                    "draft_id": r["draft_id"],
                    "title": r["title"] or "",
                    "content_type": ct,
                    "data": data,
                    "reason": r["reason"] or "save",
                    "summary": {
                        "account_count": account_count,
                        "media_count": media_count,
                        "char_count": len(body_text),
                    },
                    "created_at": r["created_at"],
                }
            )
        return out

    def restore_draft_version(self, draft_id: str, version_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            current = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if current is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            ver = conn.execute(
                "SELECT * FROM local_draft_versions WHERE id = ? AND draft_id = ?",
                (version_id, draft_id),
            ).fetchone()
            if ver is None:
                raise NotFoundError(f"Draft version not found: {version_id}")
            self._snapshot_draft_version(conn, current, reason="before_restore")
            now = _utc_now()
            conn.execute(
                """
                UPDATE local_drafts
                SET title = ?, content_type = ?, data_json = ?, is_autosave = 0, updated_at = ?
                WHERE id = ?
                """,
                (ver["title"], ver["content_type"], ver["data_json"], now, draft_id),
            )
            updated = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
        assert updated is not None
        return _row_to_local_draft(updated)

    def duplicate_draft(self, draft_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            new_id = _new_id("dft")
            now = _utc_now()
            base_title = (row["title"] or "未命名草稿").strip()
            copy_title = f"{base_title}（副本）"[:160]
            conn.execute(
                """
                INSERT INTO local_drafts (id, title, content_type, data_json, is_autosave, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (new_id, copy_title, row["content_type"], row["data_json"], now, now),
            )
            created = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (new_id,)).fetchone()
        assert created is not None
        return _row_to_local_draft(created)

    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            conn.execute("DELETE FROM local_drafts WHERE id = ?", (draft_id,))
        return {"deleted": True, "id": draft_id}

    # ------------------------------------------------------------------
    # Persistent key-value store (migrates durable frontend state out of WebView localStorage)
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_kv_key(key: str) -> str:
        clean = str(key or "").strip()
        if not _APP_KV_KEY_RE.fullmatch(clean):
            raise ValueError(f"Invalid kv key: {key!r}")
        return clean

    def get_kv(self, key: str) -> dict[str, Any] | None:
        clean_key = self._validate_kv_key(key)
        row = self.db.fetchone(
            "SELECT key, value_json, schema_version, updated_at FROM app_kv WHERE key = ?",
            (clean_key,),
        )
        if row is None:
            return None
        try:
            value = json.loads(row["value_json"] or "null")
        except ValueError:
            value = None
        return {
            "key": row["key"],
            "value": value,
            "schema_version": int(row["schema_version"] or 1),
            "updated_at": row["updated_at"],
        }

    def set_kv(self, key: str, value: Any, *, schema_version: int = 1) -> dict[str, Any]:
        clean_key = self._validate_kv_key(key)
        encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > _APP_KV_MAX_BYTES:
            raise ValueError(f"kv value exceeds maximum size ({_APP_KV_MAX_BYTES} bytes)")
        ver = max(1, int(schema_version or 1))
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_kv (key, value_json, schema_version, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    schema_version = excluded.schema_version,
                    updated_at = excluded.updated_at
                """,
                (clean_key, encoded, ver, now),
            )
        return {
            "key": clean_key,
            "value": value,
            "schema_version": ver,
            "updated_at": now,
        }

    def delete_kv(self, key: str) -> dict[str, Any]:
        clean_key = self._validate_kv_key(key)
        with self.db.transaction() as conn:
            cur = conn.execute("DELETE FROM app_kv WHERE key = ?", (clean_key,))
            deleted = bool(cur.rowcount and cur.rowcount > 0)
        return {"deleted": deleted, "key": clean_key}
