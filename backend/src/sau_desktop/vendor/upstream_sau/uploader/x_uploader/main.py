"""Pure-Python X (Twitter) API v2 publisher with OAuth 2.0 (PKCE + offline.access).

Ported from maker-gain/makergain-domain/scripts/editorial/{x-publish-lib.mjs,x-oauth2-init.mjs}.
Legacy OAuth 1.0a and v1.1 media endpoints have been removed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests

from utils.sau_events import emit_sau_event

X_TWEET_CREATE_URL = "https://api.x.com/2/tweets"
X_USERS_ME_URL = "https://api.x.com/2/users/me"
X_OAUTH2_AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
X_OAUTH2_TOKEN_URL = "https://api.x.com/2/oauth2/token"
X_MEDIA_UPLOAD_V2_URL = "https://api.x.com/2/media/upload"
X_OAUTH2_SCOPES: tuple[str, ...] = (
    "tweet.read",
    "tweet.write",
    "users.read",
    "media.write",
    "offline.access",
)
DEFAULT_X_OAUTH2_PORT = 8787

_TWEET_URL_ID_RE = re.compile(r"(?:x|twitter)\.com/[^/]+/status/(\d+)", re.IGNORECASE)
_DIGITS_RE = re.compile(r"^\d+$")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _proxies(proxy: str | None) -> dict[str, str | None]:
    clean = (proxy or "").strip()
    if not clean:
        # Disable requests env-proxy inheritance when no account proxy is configured.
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


def load_x_credentials(creds_path: str | Path) -> dict[str, Any]:
    path = Path(creds_path)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def save_x_credentials(creds_path: str | Path, creds: dict[str, Any]) -> None:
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


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def build_oauth2_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scopes: tuple[str, ...] = X_OAUTH2_SCOPES,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{X_OAUTH2_AUTHORIZE_URL}?{urlencode(params)}"


def resolve_x_auth(creds: dict[str, Any]) -> dict[str, Any]:
    oauth2_access = str(creds.get("oauth2_access_token") or "").strip()
    oauth2_refresh = str(creds.get("oauth2_refresh_token") or "").strip()
    oauth2_client_id = str(creds.get("oauth2_client_id") or "").strip()
    oauth2_client_secret = str(creds.get("oauth2_client_secret") or "").strip()
    return {
        "write_mode": "oauth2" if oauth2_access else None,
        "oauth2_access_token": oauth2_access or None,
        "oauth2_refresh_token": oauth2_refresh or None,
        "oauth2_client_id": oauth2_client_id or None,
        "oauth2_client_secret": oauth2_client_secret or None,
    }


def _bearer_header(auth: dict[str, Any]) -> str:
    tok = auth.get("oauth2_access_token")
    if not tok:
        raise RuntimeError("尚未完成 X OAuth 2.0 授权，请在「账号管理」配置 Client ID 并完成一键授权")
    return f"Bearer {tok}"


def _token_post(
    data: dict[str, str],
    *,
    client_id: str,
    client_secret: str = "",
    proxy: str | None = None,
    timeout: int = 20,
) -> tuple[requests.Response, dict[str, Any]]:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    body = dict(data)
    if client_secret:
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {basic}"
    else:
        body["client_id"] = client_id

    resp = requests.post(
        X_OAUTH2_TOKEN_URL,
        headers=headers,
        data=body,
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    parsed = resp.json() if resp.content else {}
    if client_secret and resp.status_code in (400, 401) and parsed.get("error") == "invalid_client":
        body["client_id"] = client_id
        resp = requests.post(
            X_OAUTH2_TOKEN_URL,
            headers=headers,
            data=body,
            proxies=_proxies(proxy),
            timeout=timeout,
        )
        parsed = resp.json() if resp.content else {}
    return resp, parsed


def exchange_oauth2_code(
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
        raise ValueError("Missing required OAuth 2.0 authorization_code parameters")
    resp, parsed = _token_post(
        {
            "code": code,
            "grant_type": "authorization_code",
            "client_id": cid,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        client_id=cid,
        client_secret=csec,
        proxy=proxy,
        timeout=timeout,
    )
    if not resp.ok:
        err = parsed.get("error_description") or parsed.get("error") or f"HTTP {resp.status_code}"
        raise RuntimeError(f"X OAuth 2.0 授权码换取 Token 失败：{err}")
    if not parsed.get("access_token"):
        raise RuntimeError("X OAuth 2.0 Token 响应缺少 access_token")
    return parsed


def refresh_oauth2_token(
    creds_path: str | Path,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    client_id = str(creds.get("oauth2_client_id") or "").strip()
    client_secret = str(creds.get("oauth2_client_secret") or "").strip()
    refresh_token = str(creds.get("oauth2_refresh_token") or "").strip()
    if not client_id or not refresh_token:
        raise RuntimeError("OAuth 2.0 自动续期需要同时配置 client_id 与 refresh_token")

    resp, parsed = _token_post(
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
        client_id=client_id,
        client_secret=client_secret,
        proxy=proxy,
        timeout=timeout,
    )
    if not resp.ok:
        err = parsed.get("error") or f"HTTP {resp.status_code}"
        raise RuntimeError(f"X OAuth 2.0 Token 刷新失败：{err}")

    new_access = str(parsed.get("access_token") or "").strip()
    if not new_access:
        raise RuntimeError("X OAuth 2.0 Token 刷新响应缺少 access_token")

    updated = dict(creds)
    updated["oauth2_access_token"] = new_access
    updated.pop("user_id", None)
    updated.pop("username", None)
    updated.pop("avatar_url", None)
    if parsed.get("refresh_token"):
        updated["oauth2_refresh_token"] = str(parsed["refresh_token"]).strip()
    save_x_credentials(creds_path, updated)
    return updated


def _verify_expected_x_uid(
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 20,
) -> str | None:
    expected_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
    if not expected_uid:
        return None
    auth = resolve_x_auth(creds)
    resp = requests.request(
        "GET",
        X_USERS_ME_URL,
        headers={"Authorization": _bearer_header(auth)},
        proxies=_proxies(proxy),
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"X 身份核验失败（HTTP {resp.status_code}），已阻止写入操作")
    actual_uid = str(((resp.json() or {}).get("data") or {}).get("id") or "").strip()
    if not actual_uid or actual_uid != expected_uid:
        raise RuntimeError(
            f"X 当前账号 UID（{actual_uid or '未知'}）与绑定 UID（{expected_uid}）不一致，已阻止操作"
        )
    return actual_uid


def run_oauth2_pkce_login(
    creds_path: str | Path,
    *,
    client_id: str,
    client_secret: str = "",
    port: int = DEFAULT_X_OAUTH2_PORT,
    proxy: str | None = None,
    timeout_seconds: int = 300,
    open_browser: bool = True,
    on_auth_url: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run local loopback OAuth 2.0 PKCE login and atomically persist tokens (0600)."""
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid:
        raise ValueError("请先填写 X OAuth 2.0 Client ID")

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
                result_box["error"] = f"X 授权被拒绝或失败：{err}"
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    "<h2>X OAuth 2.0 授权失败</h2><p>请返回「撒豆自动投稿」查看详情。</p>".encode("utf-8")
                )
                done_event.set()
                return
            got_state = (qs.get("state") or [None])[0]
            if got_state != state:
                result_box["error"] = "X 授权回调 state 校验失败"
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"State mismatch")
                done_event.set()
                return
            code = (qs.get("code") or [None])[0]
            if not code:
                result_box["error"] = "X 授权回调缺少 code 参数"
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
                "<h2>撒豆自动投稿 · X OAuth 2.0 授权成功！</h2><p>你可以关闭此标签页并返回桌面端。</p>".encode("utf-8")
            )
            done_event.set()

    server = HTTPServer(("127.0.0.1", port), _CallbackHandler)
    actual_port = int(server.server_address[1])
    redirect_uri = f"http://127.0.0.1:{actual_port}/callback"
    auth_url = build_oauth2_authorize_url(
        client_id=cid,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=code_challenge,
    )

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        emit_sau_event("waiting_human", kind="oauth2", message=f"请在浏览器完成 X OAuth 2.0 授权：{auth_url}")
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
                raise RuntimeError("已取消 X OAuth 2.0 授权")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise RuntimeError("等待 X OAuth 2.0 浏览器授权超时，请重试")
            done_event.wait(timeout=min(0.25, rem))
        if "error" in result_box:
            raise RuntimeError(str(result_box["error"]))
        code = str(result_box["code"])
    finally:
        server.shutdown()
        server.server_close()

    token_data = exchange_oauth2_code(
        client_id=cid,
        client_secret=csec,
        code=code,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
        proxy=proxy,
    )

    existing = load_x_credentials(creds_path)
    updated: dict[str, Any] = {
        "oauth2_client_id": cid,
        "oauth2_client_secret": csec or existing.get("oauth2_client_secret", ""),
        "oauth2_access_token": str(token_data["access_token"]).strip(),
    }
    if token_data.get("refresh_token"):
        updated["oauth2_refresh_token"] = str(token_data["refresh_token"]).strip()
    save_x_credentials(creds_path, updated)

    me = x_check_auth(creds_path, proxy=proxy)
    return {
        "ok": True,
        "user_id": me.get("user_id") or "",
        "username": me.get("username") or "",
        "has_refresh_token": bool(updated.get("oauth2_refresh_token")),
        "redirect_uri": redirect_uri,
    }


def _guess_mime(file_path: Path, fallback: str) -> str:
    guessed, _ = mimetypes.guess_type(str(file_path))
    return guessed or fallback


def _request_with_refresh(
    method: str,
    url: str,
    creds_path: str | Path | None,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    **kwargs: Any,
) -> tuple[requests.Response, dict[str, Any]]:
    auth = resolve_x_auth(creds)
    if auth["write_mode"] is None and creds_path and auth.get("oauth2_refresh_token") and auth.get("oauth2_client_id"):
        updated = refresh_oauth2_token(creds_path, creds, proxy=proxy)
        creds.clear()
        creds.update(updated)
        _verify_expected_x_uid(creds, proxy=proxy)
        auth = resolve_x_auth(creds)

    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = _bearer_header(auth)
    resp = requests.request(method, url, headers=headers, proxies=_proxies(proxy), **kwargs)

    if (
        resp.status_code == 401
        and creds_path
        and auth.get("oauth2_refresh_token")
        and auth.get("oauth2_client_id")
    ):
        updated = refresh_oauth2_token(creds_path, creds, proxy=proxy)
        creds.clear()
        creds.update(updated)
        _verify_expected_x_uid(creds, proxy=proxy)
        auth = resolve_x_auth(creds)
        headers["Authorization"] = _bearer_header(auth)
        resp = requests.request(method, url, headers=headers, proxies=_proxies(proxy), **kwargs)

    return resp, creds


def x_check_auth(creds_path: str | Path, *, proxy: str | None = None, timeout: int = 20) -> dict[str, Any]:
    creds = load_x_credentials(creds_path)
    resp, creds = _request_with_refresh(
        "GET",
        X_USERS_ME_URL,
        creds_path,
        creds,
        proxy=proxy,
        params={"user.fields": "profile_image_url,name,username"},
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"X API 认证失败（HTTP {resp.status_code}）：{resp.text[:240]}")
    payload = resp.json()
    data = payload.get("data") or {}
    user_id = str(data.get("id") or "").strip()
    username = str(data.get("username") or "").strip()
    avatar_url = str(data.get("profile_image_url") or "").strip()
    if avatar_url.startswith(("http://", "https://")) and "_normal." in avatar_url:
        avatar_url = avatar_url.replace("_normal.", "_400x400.")
    if username or user_id or avatar_url:
        if user_id:
            creds["user_id"] = user_id
        if username:
            creds["username"] = username
        if avatar_url.startswith(("http://", "https://")) and len(avatar_url) <= 2048:
            creds["avatar_url"] = avatar_url
        save_x_credentials(creds_path, creds)
    return {
        "ok": True,
        "user_id": user_id,
        "username": username,
        "avatar_url": avatar_url if avatar_url.startswith(("http://", "https://")) else "",
        "auth_mode": "oauth2",
    }


def upload_image(
    file_path: str | Path,
    creds: dict[str, Any],
    *,
    creds_path: str | Path | None = None,
    proxy: str | None = None,
    timeout: int = 60,
) -> str:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Image file not found: {path}")
    mime = _guess_mime(path, "image/png")
    raw_bytes = path.read_bytes()
    if not raw_bytes:
        raise RuntimeError(f"Image file is empty: {path}")

    resp, _ = _request_with_refresh(
        "POST",
        X_MEDIA_UPLOAD_V2_URL,
        creds_path,
        creds,
        proxy=proxy,
        data={"media_category": "tweet_image"},
        files={"media": (path.name, raw_bytes, mime)},
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"X 图片上传失败（HTTP {resp.status_code}）：{resp.text[:300]}")
    parsed = resp.json()
    media_id = (parsed.get("data") or {}).get("id") or parsed.get("id") or parsed.get("media_id_string")
    if not media_id:
        raise RuntimeError(f"X 图片上传响应缺少 media_id：{resp.text[:200]}")
    return str(media_id)


def _poll_processing_status(
    media_id: str,
    creds: dict[str, Any],
    proc: dict[str, Any] | None,
    *,
    proxy: str | None = None,
    max_polls: int = 60,
) -> None:
    auth = resolve_x_auth(creds)
    polls = 0
    while proc and proc.get("state") in ("pending", "in_progress"):
        polls += 1
        if polls > max_polls:
            raise RuntimeError("X 视频转码处理超时")
        wait_sec = max(1, min(15, int(proc.get("check_after_secs") or 3)))
        time.sleep(wait_sec)
        status_url = f"{X_MEDIA_UPLOAD_V2_URL}?command=STATUS&media_id={quote(media_id, safe='')}"
        st_resp = requests.get(
            status_url,
            headers={"Authorization": _bearer_header(auth)},
            proxies=_proxies(proxy),
            timeout=30,
        )
        if not st_resp.ok:
            raise RuntimeError(f"X 视频状态查询失败（HTTP {st_resp.status_code}）：{st_resp.text[:240]}")
        st_data = st_resp.json()
        proc = (st_data.get("data") or {}).get("processing_info") or st_data.get("processing_info")
        if not proc:
            break
    if proc and proc.get("state") not in (None, "succeeded"):
        raise RuntimeError(f"X 视频处理失败：{proc.get('state')}")


def upload_video(
    file_path: str | Path,
    creds: dict[str, Any],
    *,
    creds_path: str | Path | None = None,
    proxy: str | None = None,
    chunk_bytes: int = 4 * 1024 * 1024,
    timeout: int = 120,
) -> str:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Video file not found: {path}")
    total_bytes = path.stat().st_size
    if total_bytes <= 0:
        raise RuntimeError(f"Video file is empty: {path}")
    mime = _guess_mime(path, "video/mp4")

    init_url = f"{X_MEDIA_UPLOAD_V2_URL}/initialize"
    init_resp, creds = _request_with_refresh(
        "POST",
        init_url,
        creds_path,
        creds,
        proxy=proxy,
        headers={"Content-Type": "application/json"},
        json={
            "total_bytes": total_bytes,
            "media_type": mime,
            "media_category": "tweet_video",
        },
        timeout=30,
    )
    if not init_resp.ok:
        raise RuntimeError(f"X 视频 INIT 失败（HTTP {init_resp.status_code}）：{init_resp.text[:300]}")
    init_data = init_resp.json()
    media_id = str((init_data.get("data") or {}).get("id") or init_data.get("id") or "")
    if not media_id:
        raise RuntimeError(f"X 视频 INIT 响应缺少 media_id：{init_resp.text[:200]}")

    auth = resolve_x_auth(creds)
    append_url = f"{X_MEDIA_UPLOAD_V2_URL}/{quote(media_id, safe='')}/append"
    seg = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            ap_resp = requests.post(
                append_url,
                headers={"Authorization": _bearer_header(auth)},
                data={"segment_index": str(seg)},
                files={"media": (path.name, chunk, mime)},
                proxies=_proxies(proxy),
                timeout=timeout,
            )
            if not ap_resp.ok:
                raise RuntimeError(f"X 视频分片上传失败（seg={seg}, HTTP {ap_resp.status_code}）：{ap_resp.text[:240]}")
            seg += 1

    fin_url = f"{X_MEDIA_UPLOAD_V2_URL}/{quote(media_id, safe='')}/finalize"
    fin_resp = requests.post(
        fin_url,
        headers={"Authorization": _bearer_header(auth)},
        proxies=_proxies(proxy),
        timeout=30,
    )
    if not fin_resp.ok:
        raise RuntimeError(f"X 视频 FINALIZE 失败（HTTP {fin_resp.status_code}）：{fin_resp.text[:300]}")
    fin_data = fin_resp.json()
    proc = (fin_data.get("data") or {}).get("processing_info") or fin_data.get("processing_info")
    _poll_processing_status(media_id, creds, proc, proxy=proxy)
    return media_id


def compose_tweet_text(title: str, description: str, tags: list[str], *, max_chars: int = 280) -> str:
    clean_title = (title or "").strip()
    clean_desc = (description or "").strip()
    if clean_desc and clean_title and clean_title in clean_desc:
        body = clean_desc
    elif clean_desc and clean_title:
        body = f"{clean_title}\n\n{clean_desc}"
    else:
        body = clean_desc or clean_title

    tag_tokens = [f"#{t.strip().lstrip('#')}" for t in tags if t and t.strip().lstrip("#")]
    for tok in tag_tokens:
        if tok.lower() in body.lower():
            continue
        body = f"{body} {tok}".strip() if body else tok
    if max_chars and len(body) > max_chars:
        raise ValueError(
            f"X 帖子合成正文超过 {max_chars} 字符上限（当前 {len(body)} 字符），请精简标题、简介或标签后重试"
        )
    return body


def extract_tweet_id(post_url_or_id: str) -> str:
    raw = str(post_url_or_id or "").strip()
    if _DIGITS_RE.match(raw):
        return raw
    match = _TWEET_URL_ID_RE.search(raw)
    if match:
        return match.group(1)
    raise ValueError(f"无法从「{raw}」解析出有效的 X 帖子 ID")


def create_tweet(
    text: str,
    media_ids: list[str] | None,
    creds_path: str | Path,
    creds: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"text": text}
    if media_ids:
        payload["media"] = {"media_ids": list(media_ids)}

    # Always verify live bound identity before commit point (including non-refresh path).
    if os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip():
        id_resp, creds = _request_with_refresh(
            "GET",
            X_USERS_ME_URL,
            creds_path,
            creds,
            proxy=proxy,
            timeout=min(timeout, 20),
        )
        if not id_resp.ok:
            raise RuntimeError(f"X 身份核验失败（HTTP {id_resp.status_code}），已阻止发帖")
        expected_uid = os.environ.get("SAU_EXPECTED_PLATFORM_UID", "").strip()
        actual_uid = str(((id_resp.json() or {}).get("data") or {}).get("id") or "").strip()
        if not actual_uid or actual_uid != expected_uid:
            raise RuntimeError(
                f"X 当前账号 UID（{actual_uid or '未知'}）与绑定 UID（{expected_uid}）不一致，已阻止发帖"
            )

    emit_sau_event("commit_point", message="即将向 X API v2 提交发帖请求")
    resp, updated_creds = _request_with_refresh(
        "POST",
        X_TWEET_CREATE_URL,
        creds_path,
        creds,
        proxy=proxy,
        headers={"Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"X 发帖失败（HTTP {resp.status_code}）：{resp.text[:300]}")
    parsed = resp.json()
    tweet_id = str((parsed.get("data") or {}).get("id") or "").strip()
    if not tweet_id:
        raise RuntimeError(f"X 发帖响应缺少 tweet id：{resp.text[:200]}")
    username = str(updated_creds.get("username") or "").strip().lstrip("@")
    work_url = f"https://x.com/{username}/status/{tweet_id}" if username else f"https://x.com/i/status/{tweet_id}"
    return {"platform": "x", "status": "success", "work_id": tweet_id, "work_url": work_url}


def verify_tweet(
    post_url_or_id: str,
    creds_path: str | Path,
    *,
    proxy: str | None = None,
    result_file: Path | None = None,
) -> dict[str, Any]:
    tweet_id = extract_tweet_id(post_url_or_id)
    creds = load_x_credentials(creds_path)
    url = f"{X_TWEET_CREATE_URL}/{tweet_id}"
    resp, creds = _request_with_refresh("GET", url, creds_path, creds, proxy=proxy, timeout=20)
    if not resp.ok:
        raise RuntimeError(f"X 帖子核验失败（HTTP {resp.status_code}）：{resp.text[:240]}")
    data = resp.json().get("data") or {}
    username = str(creds.get("username") or "").strip().lstrip("@")
    work_url = f"https://x.com/{username}/status/{tweet_id}" if username else f"https://x.com/i/status/{tweet_id}"
    res = {"platform": "x", "status": "verified", "work_id": tweet_id, "work_url": work_url, "text": data.get("text", "")}
    _write_result(result_file, res)
    return res


def delete_tweet(
    post_url_or_id: str,
    creds_path: str | Path,
    *,
    proxy: str | None = None,
    result_file: Path | None = None,
) -> dict[str, Any]:
    tweet_id = extract_tweet_id(post_url_or_id)
    creds = load_x_credentials(creds_path)
    _verify_expected_x_uid(creds, proxy=proxy)
    url = f"{X_TWEET_CREATE_URL}/{tweet_id}"
    resp, _ = _request_with_refresh("DELETE", url, creds_path, creds, proxy=proxy, timeout=20)
    if not resp.ok:
        raise RuntimeError(f"X 帖子删除失败（HTTP {resp.status_code}）：{resp.text[:240]}")
    res = {"platform": "x", "status": "deleted", "work_id": tweet_id, "deleted": bool((resp.json().get("data") or {}).get("deleted", True))}
    _write_result(result_file, res)
    return res
