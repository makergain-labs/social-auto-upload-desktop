"""Official Meta Threads API publisher.

Supports:
- Direct long-lived User Token paste (e.g. from Meta App User Token Generator)
- OAuth code exchange + automatic upgrade to 60-day long-lived token
- Long-lived token refresh (th_refresh_token)
- Profile verification (/v1.0/me)
- Two-step container publishing: TEXT / IMAGE / VIDEO / CAROUSEL
- Container status polling & permalink receipt fetch
- --stop-before-commit zero-publish preflight verification

Note: Meta's Threads API requires public HTTPS URLs (`image_url` / `video_url`) for
media uploads; local binary files cannot be POSTed directly. Configure `media_base_url`
(e.g. an R2/CDN/OSS public prefix) or `SAU_THREADS_MEDIA_URL` to use API media upload,
otherwise `auto` mode falls back to the saved Playwright browser session if present.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import requests

from utils.sau_events import emit_sau_event

THREADS_GRAPH_BASE = "https://graph.threads.net"
THREADS_API_BASE = f"{THREADS_GRAPH_BASE}/v1.0"
THREADS_OAUTH_AUTHORIZE_URL = "https://threads.net/oauth/authorize"
THREADS_OAUTH_TOKEN_URL = f"{THREADS_GRAPH_BASE}/oauth/access_token"
THREADS_LONG_LIVED_TOKEN_URL = f"{THREADS_GRAPH_BASE}/access_token"
THREADS_REFRESH_TOKEN_URL = f"{THREADS_GRAPH_BASE}/refresh_access_token"
THREADS_CREDS_FILENAME = "threads_api_credentials.json"
THREADS_DEFAULT_SCOPES: tuple[str, ...] = (
    "threads_basic",
    "threads_content_publish",
)
_TEXT_LIMIT = 500


def _proxies(proxy: str | None) -> dict[str, str | None]:
    clean = (proxy or "").strip()
    if not clean:
        return {"http": None, "https": None}
    return {"http": clean, "https": clean}


def _chmod_private(path: Path) -> None:
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _write_result(result_file: Path | None, payload: dict[str, Any]) -> None:
    if result_file is None:
        return
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _safe_json(resp: requests.Response) -> dict[str, Any]:
    if not resp.content:
        return {}
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _extract_meta_error(resp: requests.Response, parsed: dict[str, Any] | None = None) -> str:
    data = parsed if parsed is not None else _safe_json(resp)
    err = data.get("error")
    if isinstance(err, dict):
        msg = str(err.get("message") or "").strip()
        code = err.get("code")
        if msg:
            return f"{msg} (code={code})" if code is not None else msg
    elif isinstance(err, str) and err.strip():
        return err.strip()
    if resp.text:
        return resp.text[:240]
    return f"HTTP {resp.status_code}"


def resolve_threads_api_creds_path(account_file: str | Path) -> Path:
    override = os.environ.get("SAU_THREADS_API_CREDENTIALS", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(account_file).expanduser().parent / THREADS_CREDS_FILENAME


def load_threads_credentials(creds_path: str | Path) -> dict[str, Any]:
    path = Path(creds_path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_threads_credentials(creds_path: str | Path, creds: dict[str, Any]) -> None:
    path = Path(creds_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(creds)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = path.with_name(f".{path.stem}.{secrets.token_hex(6)}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _chmod_private(tmp)
        tmp.replace(path)
        _chmod_private(path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def has_threads_api_credentials(creds_path: str | Path) -> bool:
    creds = load_threads_credentials(creds_path)
    return bool(str(creds.get("access_token") or "").strip())


def build_threads_oauth_authorize_url(
    *,
    app_id: str,
    redirect_uri: str,
    state: str = "",
    scopes: tuple[str, ...] = THREADS_DEFAULT_SCOPES,
) -> str:
    params = {
        "client_id": app_id.strip(),
        "redirect_uri": redirect_uri.strip(),
        "scope": ",".join(scopes),
        "response_type": "code",
    }
    if state:
        params["state"] = state
    return f"{THREADS_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"


def exchange_threads_oauth_code(
    *,
    app_id: str,
    app_secret: str,
    code: str,
    redirect_uri: str,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    clean_code = code.strip().rstrip("#_")
    if not app_id.strip() or not app_secret.strip() or not clean_code or not redirect_uri.strip():
        raise ValueError("交换 Threads OAuth Token 需要 app_id、app_secret、code 与 redirect_uri")
    resp = requests.post(
        THREADS_OAUTH_TOKEN_URL,
        data={
            "client_id": app_id.strip(),
            "client_secret": app_secret.strip(),
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri.strip(),
            "code": clean_code,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"Threads 授权码换取短期 Token 失败：{_extract_meta_error(resp, parsed)}")
    token = str(parsed.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Threads 短期 Token 响应缺少 access_token")
    return parsed


def exchange_threads_long_lived_token(
    *,
    app_secret: str,
    short_lived_token: str,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    resp = requests.get(
        THREADS_LONG_LIVED_TOKEN_URL,
        params={
            "grant_type": "th_exchange_token",
            "client_secret": app_secret.strip(),
            "access_token": short_lived_token.strip(),
        },
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"Threads 换取 60 天长期 Token 失败：{_extract_meta_error(resp, parsed)}")
    token = str(parsed.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Threads 长期 Token 响应缺少 access_token")
    return parsed


def refresh_threads_long_lived_token(
    creds_path: str | Path,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    token = str(creds.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Threads 缺少可刷新的 access_token")
    resp = requests.get(
        THREADS_REFRESH_TOKEN_URL,
        params={
            "grant_type": "th_refresh_token",
            "access_token": token,
        },
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"Threads 长期 Token 刷新失败：{_extract_meta_error(resp, parsed)}")
    new_token = str(parsed.get("access_token") or "").strip()
    if not new_token:
        raise RuntimeError("Threads 刷新响应缺少 access_token")
    updated = dict(creds)
    updated["access_token"] = new_token
    if parsed.get("expires_in"):
        try:
            updated["expires_at"] = (
                datetime.now(timezone.utc) + timedelta(seconds=int(parsed["expires_in"]))
            ).isoformat()
        except (TypeError, ValueError):
            pass
    save_threads_credentials(creds_path, updated)
    return updated


def _compose_threads_text(title: str, description: str, tags: list[str] | None) -> str:
    parts: list[str] = []
    clean_title = (title or "").strip()
    clean_desc = (description or "").strip()
    if clean_title:
        parts.append(clean_title)
    if clean_desc and clean_desc != clean_title:
        parts.append(clean_desc)
    body = "\n".join(parts).strip()
    tag_tokens = [f"#{str(t).strip().lstrip('#')}" for t in (tags or []) if str(t).strip().lstrip("#")]
    if tag_tokens:
        low = body.lower()
        missing = [tok for tok in tag_tokens if tok.lower() not in low]
        if missing:
            body = (body + "\n" + " ".join(missing)).strip() if body else " ".join(missing)
    return body[:_TEXT_LIMIT]


def resolve_public_media_url(local_path: str | Path | None, creds: dict[str, Any]) -> str | None:
    """Resolve a public HTTPS URL for Threads API media upload, or None if unavailable."""
    env_url = os.environ.get("SAU_THREADS_MEDIA_URL", "").strip()
    if env_url.startswith(("http://", "https://")):
        return env_url
    if local_path is None:
        return None
    raw = str(local_path).strip()
    if raw.startswith(("http://", "https://")):
        return raw
    base_url = str(creds.get("media_base_url") or "").strip().rstrip("/")
    if not base_url or not base_url.startswith(("http://", "https://")):
        return None
    filename = Path(raw).name
    if not filename:
        return None
    return f"{base_url}/{quote(filename)}"


def threads_api_check_auth(
    creds_path: str | Path,
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    path = Path(creds_path)
    creds = load_threads_credentials(path)
    token = str(creds.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("尚未配置 Threads 官方 API Access Token")

    resp = requests.get(
        f"{THREADS_API_BASE}/me",
        params={
            "fields": "id,username,name,threads_profile_picture_url",
            "access_token": token,
        },
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"Threads API 身份校验失败：{_extract_meta_error(resp, parsed)}")

    user_id = str(parsed.get("id") or "").strip()
    username = str(parsed.get("username") or "").strip().lstrip("@")
    name = str(parsed.get("name") or "").strip()
    avatar_url = str(parsed.get("threads_profile_picture_url") or "").strip()

    if user_id:
        updated = dict(creds)
        updated["user_id"] = user_id
        if username:
            updated["username"] = username
        if name:
            updated["name"] = name
        if avatar_url:
            updated["avatar_url"] = avatar_url
        save_threads_credentials(path, updated)

    return {
        "ok": True,
        "mode": "api",
        "user_id": user_id,
        "username": username,
        "name": name,
        "avatar_url": avatar_url,
    }


def _create_container(
    user_id: str,
    access_token: str,
    payload: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 30,
) -> str:
    body = dict(payload)
    body["access_token"] = access_token
    resp = requests.post(
        f"{THREADS_API_BASE}/{quote(user_id, safe='')}/threads",
        data=body,
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"Threads 创建媒体容器失败：{_extract_meta_error(resp, parsed)}")
    container_id = str(parsed.get("id") or "").strip()
    if not container_id:
        raise RuntimeError(f"Threads 容器响应缺少 id：{resp.text[:200]}")
    return container_id


def _poll_container_ready(
    container_id: str,
    access_token: str,
    *,
    proxy: str | None = None,
    max_polls: int = 60,
    poll_interval: float = 3.0,
    timeout: int = 20,
) -> None:
    for _ in range(max_polls):
        resp = requests.get(
            f"{THREADS_API_BASE}/{quote(container_id, safe='')}",
            params={
                "fields": "status,error_message",
                "access_token": access_token,
            },
            proxies=_proxies(proxy),
            timeout=timeout,
        )
        parsed = _safe_json(resp)
        if not resp.ok:
            raise RuntimeError(f"Threads 容器状态查询失败：{_extract_meta_error(resp, parsed)}")
        status = str(parsed.get("status") or "").strip().upper()
        if status in {"FINISHED", "PUBLISHED"} or not status:
            return
        if status in {"ERROR", "EXPIRED"}:
            err_msg = str(parsed.get("error_message") or status)
            raise RuntimeError(f"Threads 媒体容器处理失败：{err_msg}")
        time.sleep(poll_interval)
    raise RuntimeError("Threads 媒体容器处理超时")


def _fetch_permalink(
    post_id: str,
    access_token: str,
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> str:
    try:
        resp = requests.get(
            f"{THREADS_API_BASE}/{quote(post_id, safe='')}",
            params={"fields": "id,permalink", "access_token": access_token},
            proxies=_proxies(proxy),
            timeout=timeout,
        )
        if resp.ok:
            return str(_safe_json(resp).get("permalink") or "").strip()
    except Exception:
        pass
    return ""


def threads_api_publish(
    creds_path: str | Path,
    *,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    video_url: str | None = None,
    image_urls: list[str] | None = None,
    proxy: str | None = None,
    result_file: Path | None = None,
    stop_before_commit: bool = False,
    preflight_dir: str | Path | None = None,
    poll_interval: float = 3.0,
    timeout: int = 30,
) -> dict[str, Any]:
    path = Path(creds_path)
    creds = load_threads_credentials(path)
    token = str(creds.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("尚未配置 Threads 官方 API Access Token")

    me = threads_api_check_auth(path, proxy=proxy, timeout=min(timeout, 20))
    user_id = str(me.get("user_id") or "").strip()
    if not user_id:
        raise RuntimeError("无法获取 Threads user_id")

    expected_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
    if expected_uid:
        if expected_uid.startswith("threads:"):
            exp_handle = expected_uid.removeprefix("threads:").strip().lstrip("@").lower()
            actual_handle = str(me.get("username") or "").strip().lstrip("@").lower()
            if not actual_handle or actual_handle != exp_handle:
                raise RuntimeError(
                    f"Threads 当前账号（@{actual_handle or '未知'}）与绑定账号（@{exp_handle}）不一致，已阻止发布"
                )
        elif user_id != expected_uid:
            raise RuntimeError(
                f"Threads 当前账号 UID（{user_id}）与绑定 UID（{expected_uid}）不一致，已阻止发布"
            )

    text = _compose_threads_text(title, description, tags)
    clean_images = [u.strip() for u in (image_urls or []) if u and u.strip()]
    clean_video = (video_url or "").strip()

    if clean_video:
        media_type = "VIDEO"
    elif len(clean_images) > 1:
        media_type = "CAROUSEL"
    elif len(clean_images) == 1:
        media_type = "IMAGE"
    else:
        media_type = "TEXT"

    if stop_before_commit:
        report = {
            "platform": "threads",
            "mode": "api",
            "status": "preflight_ready",
            "clicked_publish": False,
            "user_id": user_id,
            "username": me.get("username", ""),
            "media_type": media_type,
            "text": text,
            "video_url": clean_video or None,
            "image_urls": clean_images,
        }
        if preflight_dir:
            out_dir = Path(preflight_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "threads_api_preflight.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        emit_sau_event("progress", percent=90, phase="preflight_ready")
        return report

    emit_sau_event("progress", percent=20, phase="uploading")
    if media_type == "VIDEO":
        creation_id = _create_container(
            user_id,
            token,
            {"media_type": "VIDEO", "video_url": clean_video, "text": text},
            proxy=proxy,
            timeout=timeout,
        )
        _poll_container_ready(creation_id, token, proxy=proxy, poll_interval=poll_interval)
    elif media_type == "CAROUSEL":
        child_ids: list[str] = []
        for img_url in clean_images[:20]:
            cid = _create_container(
                user_id,
                token,
                {"media_type": "IMAGE", "image_url": img_url, "is_carousel_item": "true"},
                proxy=proxy,
                timeout=timeout,
            )
            child_ids.append(cid)
        creation_id = _create_container(
            user_id,
            token,
            {"media_type": "CAROUSEL", "children": ",".join(child_ids), "text": text},
            proxy=proxy,
            timeout=timeout,
        )
        _poll_container_ready(creation_id, token, proxy=proxy, poll_interval=poll_interval)
    elif media_type == "IMAGE":
        creation_id = _create_container(
            user_id,
            token,
            {"media_type": "IMAGE", "image_url": clean_images[0], "text": text},
            proxy=proxy,
            timeout=timeout,
        )
        _poll_container_ready(creation_id, token, proxy=proxy, poll_interval=poll_interval)
    else:
        creation_id = _create_container(
            user_id,
            token,
            {"media_type": "TEXT", "text": text},
            proxy=proxy,
            timeout=timeout,
        )

    emit_sau_event("commit_point", message="即将调用 Threads API threads_publish 发布帖子")
    pub_resp = requests.post(
        f"{THREADS_API_BASE}/{quote(user_id, safe='')}/threads_publish",
        data={"creation_id": creation_id, "access_token": token},
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    pub_parsed = _safe_json(pub_resp)
    if not pub_resp.ok:
        raise RuntimeError(f"Threads 发布失败：{_extract_meta_error(pub_resp, pub_parsed)}")
    post_id = str(pub_parsed.get("id") or "").strip()
    if not post_id:
        raise RuntimeError(f"Threads 发布响应缺少 post id：{pub_resp.text[:200]}")

    permalink = _fetch_permalink(post_id, token, proxy=proxy, timeout=min(timeout, 20))
    username = str(me.get("username") or "").strip().lstrip("@")
    work_url = permalink or (f"https://www.threads.com/@{username}/post/{post_id}" if username else f"https://www.threads.com/post/{post_id}")

    result = {
        "platform": "threads",
        "mode": "api",
        "status": "success",
        "work_id": post_id,
        "work_url": work_url,
        "media_type": media_type,
    }
    _write_result(result_file, result)
    return result
