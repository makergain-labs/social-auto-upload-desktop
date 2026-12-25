"""Account identity extraction and cookie-domain matching helpers."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sadou.platforms import platform_cookie_domains_map
from sadou.policies import get_platform_policy


def _cookie_domain_matches(domain: str, allowed_suffixes: tuple[str, ...]) -> bool:
    clean = (domain or "").strip().lower().lstrip(".")
    if not clean:
        return False
    return any(clean == s or clean.endswith("." + s) for s in allowed_suffixes)


_PLATFORM_COOKIE_DOMAINS: dict[str, tuple[str, ...]] = platform_cookie_domains_map()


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
