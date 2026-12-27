"""Official YouTube Data API v3 publisher with OAuth 2.0 (PKCE + offline refresh).

Supports:
- Google Cloud Console OAuth 2.0 Desktop/Web client JSON parsing
- Local loopback PKCE authorization (http://127.0.0.1:8788/callback)
- Automatic refresh_token renewal
- Channel identity check (channels.list?part=snippet&mine=true)
- Resumable chunked video upload (8 MiB chunks)
- Native scheduled publishAt (UTC ISO-8601, forces privacyStatus="private")
- Optional custom thumbnail upload (thumbnails/set, non-fatal if phone unverified)
- --stop-before-commit zero-publish preflight verification
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from utils.sau_events import emit_sau_event

YOUTUBE_OAUTH2_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_OAUTH2_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_VIDEO_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_THUMBNAIL_SET_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
YOUTUBE_OAUTH2_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)
DEFAULT_YOUTUBE_OAUTH2_PORT = 8788
YOUTUBE_CREDS_FILENAME = "youtube_api_credentials.json"
YOUTUBE_RESUMABLE_CHUNK_BYTES = 8 * 1024 * 1024  # 8 MiB (multiple of 256 KiB)
_BEIJING_TZ = timezone(timedelta(hours=8))


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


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


def resolve_youtube_api_creds_path(account_file: str | Path) -> Path:
    override = os.environ.get("SAU_YOUTUBE_API_CREDENTIALS", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(account_file).expanduser().parent / YOUTUBE_CREDS_FILENAME


def load_youtube_credentials(creds_path: str | Path) -> dict[str, Any]:
    path = Path(creds_path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_youtube_credentials(creds_path: str | Path, creds: dict[str, Any]) -> None:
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


def has_youtube_api_credentials(creds_path: str | Path) -> bool:
    creds = load_youtube_credentials(creds_path)
    if str(creds.get("access_token") or "").strip():
        return True
    return bool(
        str(creds.get("refresh_token") or "").strip()
        and str(creds.get("client_id") or "").strip()
        and str(creds.get("client_secret") or "").strip()
    )


def parse_google_client_secret_json(raw: str | dict[str, Any]) -> dict[str, str]:
    """Extract client_id / client_secret from Google Cloud Console client_secret JSON."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("Client Secret JSON 内容为空")
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"Client Secret JSON 格式无效：{exc}") from exc
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError("不支持的 Client Secret JSON 类型")

    section: dict[str, Any] = data
    if isinstance(data.get("installed"), dict):
        section = data["installed"]
    elif isinstance(data.get("web"), dict):
        section = data["web"]

    client_id = str(section.get("client_id") or "").strip()
    client_secret = str(section.get("client_secret") or "").strip()
    if not client_id:
        raise ValueError("JSON 中缺少 client_id 字段（请粘贴 Google Cloud 下载的 OAuth 客户端凭据 JSON）")
    return {"client_id": client_id, "client_secret": client_secret}


def generate_pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def build_youtube_oauth2_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scopes: tuple[str, ...] = YOUTUBE_OAUTH2_SCOPES,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{YOUTUBE_OAUTH2_AUTHORIZE_URL}?{urlencode(params)}"


def _safe_json(resp: requests.Response) -> dict[str, Any]:
    if not resp.content:
        return {}
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _extract_google_error(resp: requests.Response, parsed: dict[str, Any] | None = None) -> str:
    data = parsed if parsed is not None else _safe_json(resp)
    err = data.get("error")
    if isinstance(err, dict):
        msg = str(err.get("message") or "").strip()
        if msg:
            return msg
    elif isinstance(err, str) and err.strip():
        desc = str(data.get("error_description") or "").strip()
        return f"{err}: {desc}" if desc else err
    if resp.text:
        return resp.text[:240]
    return f"HTTP {resp.status_code}"


def exchange_youtube_oauth2_code(
    *,
    client_id: str,
    client_secret: str = "",
    code: str,
    redirect_uri: str,
    code_verifier: str,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid or not code or not code_verifier:
        raise ValueError("缺少 YouTube OAuth 2.0 换取 Token 所需参数")
    body: dict[str, str] = {
        "code": code,
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }
    if csec:
        body["client_secret"] = csec
    resp = requests.post(
        YOUTUBE_OAUTH2_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"YouTube OAuth 2.0 授权码换取 Token 失败：{_extract_google_error(resp, parsed)}")
    if not str(parsed.get("access_token") or "").strip():
        raise RuntimeError("YouTube OAuth 2.0 Token 响应缺少 access_token")
    return parsed


def refresh_youtube_oauth2_token(
    creds_path: str | Path,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    client_id = str(creds.get("client_id") or "").strip()
    client_secret = str(creds.get("client_secret") or "").strip()
    refresh_token = str(creds.get("refresh_token") or "").strip()
    if not client_id or not refresh_token:
        raise RuntimeError("YouTube API Token 自动续期需要同时配置 client_id 和 refresh_token")
    body: dict[str, str] = {
        "client_id": client_id,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    if client_secret:
        body["client_secret"] = client_secret
    resp = requests.post(
        YOUTUBE_OAUTH2_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        if str(parsed.get("error") or "") == "invalid_grant":
            raise RuntimeError(
                "YouTube 授权已失效，请重新授权。常见原因：Google 后台还停在“测试”状态，"
                "授权 7 天就会失效，点“发布应用”后再授权就不会了（invalid_grant）"
            )
        raise RuntimeError(f"YouTube OAuth 2.0 Token 刷新失败：{_extract_google_error(resp, parsed)}")
    new_access = str(parsed.get("access_token") or "").strip()
    if not new_access:
        raise RuntimeError("YouTube OAuth 2.0 Token 刷新响应缺少 access_token")
    updated = dict(creds)
    updated["access_token"] = new_access
    if parsed.get("refresh_token"):
        updated["refresh_token"] = str(parsed["refresh_token"]).strip()
    if parsed.get("expires_in"):
        try:
            updated["expires_at"] = (
                datetime.now(timezone.utc) + timedelta(seconds=int(parsed["expires_in"]))
            ).isoformat()
        except (TypeError, ValueError):
            pass
    save_youtube_credentials(creds_path, updated)
    return updated


def _request_with_refresh(
    method: str,
    url: str,
    creds_path: str | Path,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    **kwargs: Any,
) -> tuple[requests.Response, dict[str, Any]]:
    access_token = str(creds.get("access_token") or "").strip()
    if not access_token:
        if creds.get("refresh_token") and creds.get("client_id"):
            creds = refresh_youtube_oauth2_token(creds_path, creds, proxy=proxy)
            access_token = str(creds.get("access_token") or "").strip()
        else:
            raise RuntimeError("尚未完成 YouTube Data API v3 授权，请在「账号管理」完成 OAuth 授权")

    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {access_token}"
    resp = requests.request(method, url, headers=headers, proxies=_proxies(proxy), **kwargs)
    if resp.status_code == 401 and creds.get("refresh_token") and creds.get("client_id"):
        creds = refresh_youtube_oauth2_token(creds_path, creds, proxy=proxy)
        headers["Authorization"] = f"Bearer {creds['access_token']}"
        resp = requests.request(method, url, headers=headers, proxies=_proxies(proxy), **kwargs)
    return resp, creds


def _extract_channel_identity(data: dict[str, Any]) -> dict[str, str]:
    items = data.get("items") or []
    if not items or not isinstance(items[0], dict):
        return {"channel_id": "", "channel_title": "", "avatar_url": "", "custom_url": ""}
    first = items[0]
    snippet = first.get("snippet") if isinstance(first.get("snippet"), dict) else {}
    thumbs = snippet.get("thumbnails") if isinstance(snippet.get("thumbnails"), dict) else {}
    avatar = ""
    for key in ("high", "medium", "default"):
        entry = thumbs.get(key)
        if isinstance(entry, dict) and str(entry.get("url") or "").strip():
            avatar = str(entry["url"]).strip()
            break
    return {
        "channel_id": str(first.get("id") or "").strip(),
        "channel_title": str(snippet.get("title") or "").strip(),
        "avatar_url": avatar,
        "custom_url": str(snippet.get("customUrl") or "").strip(),
    }


def youtube_api_check_auth(
    creds_path: str | Path,
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    path = Path(creds_path)
    creds = load_youtube_credentials(path)
    if not creds:
        raise RuntimeError("尚未配置 YouTube Data API v3 凭据")

    resp, updated = _request_with_refresh(
        "GET",
        YOUTUBE_CHANNELS_URL,
        path,
        creds,
        params={"part": "snippet", "mine": "true"},
        proxy=proxy,
        timeout=timeout,
    )
    parsed = _safe_json(resp)
    if not resp.ok:
        raise RuntimeError(f"YouTube API 频道校验失败：{_extract_google_error(resp, parsed)}")

    identity = _extract_channel_identity(parsed)
    if identity["channel_id"]:
        updated["channel_id"] = identity["channel_id"]
        if identity["channel_title"]:
            updated["channel_title"] = identity["channel_title"]
        if identity["avatar_url"]:
            updated["avatar_url"] = identity["avatar_url"]
        if identity["custom_url"]:
            updated["custom_url"] = identity["custom_url"]
        save_youtube_credentials(path, updated)

    return {
        "ok": True,
        "mode": "api",
        **identity,
        "has_refresh_token": bool(str(updated.get("refresh_token") or "").strip()),
    }


def run_youtube_oauth2_pkce_login(
    creds_path: str | Path,
    *,
    client_id: str,
    client_secret: str = "",
    port: int = DEFAULT_YOUTUBE_OAUTH2_PORT,
    proxy: str | None = None,
    timeout_seconds: int = 300,
    open_browser: bool = True,
    on_auth_url: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run local loopback OAuth 2.0 PKCE login and persist tokens atomically (0600)."""
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid:
        raise ValueError("请先填写 Google OAuth 2.0 Client ID")

    state = secrets.token_hex(16)
    code_verifier, code_challenge = generate_pkce_pair()
    result_box: dict[str, Any] = {}
    done_event = threading.Event()

    class _CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not Found")
                return
            qs = parse_qs(parsed.query)
            err = (qs.get("error") or [None])[0]
            if err:
                result_box["error"] = f"YouTube 授权被拒绝或失败：{err}"
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    "<h2>YouTube OAuth 2.0 授权失败</h2><p>请返回「撒豆自动投稿」查看详情。</p>".encode("utf-8")
                )
                done_event.set()
                return
            got_state = (qs.get("state") or [None])[0]
            if got_state != state:
                result_box["error"] = "YouTube 授权回调 state 校验失败"
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"State mismatch")
                done_event.set()
                return
            code = (qs.get("code") or [None])[0]
            if not code:
                result_box["error"] = "YouTube 授权回调缺少 code 参数"
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Missing code")
                done_event.set()
                return
            result_box["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                "<h2>撒豆自动投稿 · YouTube OAuth 2.0 授权成功！</h2><p>你可以关闭此标签页并返回桌面端。</p>".encode(
                    "utf-8"
                )
            )
            done_event.set()

    server = HTTPServer(("127.0.0.1", port), _CallbackHandler)
    actual_port = int(server.server_address[1])
    redirect_uri = f"http://127.0.0.1:{actual_port}/callback"
    auth_url = build_youtube_oauth2_authorize_url(
        client_id=cid,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=code_challenge,
    )

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        emit_sau_event("waiting_human", kind="oauth2", message=f"请在浏览器完成 YouTube OAuth 2.0 授权：{auth_url}")
        if on_auth_url is not None:
            on_auth_url(auth_url)
        if open_browser:
            try:
                webbrowser.open(auth_url)
            except Exception:
                pass
        deadline = time.monotonic() + max(1.0, float(timeout_seconds))
        while not done_event.is_set():
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("已取消 YouTube OAuth 2.0 授权")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise RuntimeError("等待 YouTube OAuth 2.0 浏览器授权超时，请重试")
            done_event.wait(timeout=min(0.25, rem))
        if "error" in result_box:
            raise RuntimeError(str(result_box["error"]))
        code = str(result_box["code"])
    finally:
        server.shutdown()
        server.server_close()

    token_data = exchange_youtube_oauth2_code(
        client_id=cid,
        client_secret=csec,
        code=code,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
        proxy=proxy,
    )
    existing = load_youtube_credentials(creds_path)
    updated: dict[str, Any] = {
        "client_id": cid,
        "client_secret": csec or str(existing.get("client_secret") or ""),
        "access_token": str(token_data["access_token"]).strip(),
    }
    refresh_tok = str(token_data.get("refresh_token") or existing.get("refresh_token") or "").strip()
    if refresh_tok:
        updated["refresh_token"] = refresh_tok
    if token_data.get("expires_in"):
        try:
            updated["expires_at"] = (
                datetime.now(timezone.utc) + timedelta(seconds=int(token_data["expires_in"]))
            ).isoformat()
        except (TypeError, ValueError):
            pass
    save_youtube_credentials(creds_path, updated)

    info = youtube_api_check_auth(creds_path, proxy=proxy)
    return {
        **info,
        "redirect_uri": redirect_uri,
    }


def _format_youtube_publish_at(schedule: datetime | str | int | None) -> str | None:
    if not schedule:
        return None
    if isinstance(schedule, datetime):
        dt = schedule
    elif isinstance(schedule, str):
        raw = schedule.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            dt = datetime.strptime(raw, "%Y-%m-%d %H:%M")
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_BEIJING_TZ)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _guess_mime(file_path: Path, fallback: str) -> str:
    guessed, _ = mimetypes.guess_type(str(file_path))
    return guessed or fallback


def _upload_youtube_thumbnail(
    video_id: str,
    thumbnail_path: Path,
    creds_path: Path,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 60,
) -> tuple[bool, str]:
    mime = _guess_mime(thumbnail_path, "image/jpeg")
    if mime not in {"image/jpeg", "image/png"}:
        mime = "image/jpeg"
    data = thumbnail_path.read_bytes()
    resp, _ = _request_with_refresh(
        "POST",
        YOUTUBE_THUMBNAIL_SET_URL,
        creds_path,
        creds,
        params={"videoId": video_id, "uploadType": "media"},
        headers={"Content-Type": mime},
        data=data,
        proxy=proxy,
        timeout=timeout,
    )
    if not resp.ok:
        return False, _extract_google_error(resp)
    return True, "封面已通过 YouTube API 上传"


def youtube_api_upload_video(
    creds_path: str | Path,
    *,
    video_file: str | Path,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    thumbnail_file: str | Path | None = None,
    visibility: str = "public",
    schedule: datetime | str | int | None = None,
    category_id: str = "22",
    proxy: str | None = None,
    result_file: Path | None = None,
    stop_before_commit: bool = False,
    preflight_dir: str | Path | None = None,
    chunk_bytes: int = YOUTUBE_RESUMABLE_CHUNK_BYTES,
    timeout: int = 120,
) -> dict[str, Any]:
    path = Path(creds_path)
    video_path = Path(video_file)
    if not video_path.is_file():
        raise FileNotFoundError(f"视频文件不存在：{video_path}")

    auth_info = youtube_api_check_auth(path, proxy=proxy, timeout=min(timeout, 30))
    expected_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
    if expected_uid:
        expected_cid = expected_uid.removeprefix("yt_channel:").strip()
        actual_cid = str(auth_info.get("channel_id") or "").strip()
        if not actual_cid or actual_cid != expected_cid:
            raise RuntimeError(
                f"YouTube 当前频道（{actual_cid or '未知'}）与账号绑定频道（{expected_cid}）不一致，已阻止上传"
            )

    clean_title = (title or "").strip()[:100]
    if not clean_title:
        raise ValueError("YouTube 视频标题不能为空")
    clean_tags = [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip().lstrip("#")]
    publish_at = _format_youtube_publish_at(schedule)
    privacy_status = "private" if publish_at else (visibility if visibility in {"public", "unlisted", "private"} else "public")

    body: dict[str, Any] = {
        "snippet": {
            "title": clean_title,
            "description": (description or "").strip()[:5000],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }
    if clean_tags:
        body["snippet"]["tags"] = clean_tags
    if publish_at:
        body["status"]["publishAt"] = publish_at

    total_bytes = video_path.stat().st_size
    if stop_before_commit:
        report = {
            "platform": "youtube",
            "mode": "api",
            "status": "preflight_ready",
            "clicked_publish": False,
            "channel_id": auth_info.get("channel_id", ""),
            "channel_title": auth_info.get("channel_title", ""),
            "video_file": str(video_path),
            "total_bytes": total_bytes,
            "payload": body,
        }
        if preflight_dir:
            out_dir = Path(preflight_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "youtube_api_preflight.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        emit_sau_event("progress", percent=90, phase="preflight_ready")
        return report

    creds = load_youtube_credentials(path)
    video_mime = _guess_mime(video_path, "video/mp4")
    emit_sau_event("progress", percent=10, phase="initializing_upload")

    init_resp, creds = _request_with_refresh(
        "POST",
        YOUTUBE_VIDEO_UPLOAD_URL,
        path,
        creds,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(total_bytes),
            "X-Upload-Content-Type": video_mime,
        },
        json=body,
        proxy=proxy,
        timeout=min(timeout, 60),
    )
    if not init_resp.ok:
        raise RuntimeError(f"YouTube API 初始化断点续传失败：{_extract_google_error(init_resp)}")
    upload_url = str(init_resp.headers.get("Location") or init_resp.headers.get("location") or "").strip()
    if not upload_url:
        raise RuntimeError("YouTube API 断点续传响应缺少 Location 上传地址")

    step = max(256 * 1024, int(chunk_bytes))
    offset = 0
    final_resp: requests.Response | None = None
    access_token = str(creds.get("access_token") or "").strip()

    with video_path.open("rb") as fh:
        while offset < total_bytes or total_bytes == 0:
            chunk = fh.read(step)
            if not chunk and total_bytes > 0:
                break
            end = offset + len(chunk) - 1 if chunk else 0
            is_final = (offset + len(chunk)) >= total_bytes
            if is_final:
                emit_sau_event("commit_point", message="即将提交 YouTube Data API v3 视频上传终片")
            content_range = f"bytes {offset}-{end}/{total_bytes}"
            put_resp = requests.put(
                upload_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": video_mime,
                    "Content-Range": content_range,
                },
                data=chunk,
                proxies=_proxies(proxy),
                timeout=timeout,
            )
            if put_resp.status_code == 308:
                offset += len(chunk)
                pct = min(85, 10 + int(75 * offset / max(1, total_bytes)))
                emit_sau_event("progress", percent=pct, phase="uploading")
                continue
            final_resp = put_resp
            break

    if final_resp is None or not final_resp.ok:
        detail = _extract_google_error(final_resp) if final_resp is not None else "上传未返回最终响应"
        raise RuntimeError(f"YouTube API 视频上传失败：{detail}")

    parsed = _safe_json(final_resp)
    video_id = str(parsed.get("id") or "").strip()
    if not video_id:
        raise RuntimeError(f"YouTube API 上传响应缺少 video id：{final_resp.text[:200]}")

    thumb_warning = ""
    if thumbnail_file and Path(thumbnail_file).is_file():
        ok, msg = _upload_youtube_thumbnail(
            video_id, Path(thumbnail_file), path, creds, proxy=proxy, timeout=min(timeout, 60)
        )
        if not ok:
            thumb_warning = f"封面设置跳过（可能需验证手机号或频道权限）：{msg}"

    work_url = f"https://www.youtube.com/watch?v={video_id}"
    result: dict[str, Any] = {
        "platform": "youtube",
        "mode": "api",
        "status": "success",
        "work_id": video_id,
        "work_url": work_url,
        "privacy_status": privacy_status,
    }
    if publish_at:
        result["publish_at"] = publish_at
    if thumb_warning:
        result["thumbnail_warning"] = thumb_warning
    _write_result(result_file, result)
    return result
