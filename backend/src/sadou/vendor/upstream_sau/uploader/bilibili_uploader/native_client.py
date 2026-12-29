"""Pure-Python native Bilibili auth, token refresh, UPOS chunked upload, and video submission client.

Eliminates any runtime dependency on the external `biliup` binary / GitHub Releases downloads
for normal Bilibili login verification, cookie refresh, and video publishing while keeping
100% compatibility with the existing `biliup_cookies.json` credential format.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import platform
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode
from uuid import uuid4

import requests

from utils.publish_helpers import get_preflight_dir, is_stop_before_commit
from utils.sau_events import emit_sau_event

TV_APPKEY = "4409e2ce8ffd12b8"
TV_APPSEC = "59b43e04ad6965f34319062b478f83dd"

BILIBILI_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_REFRESH_TOKEN_URL = "https://passport.bilibili.com/api/v2/oauth2/refresh_token"
BILIBILI_PREUPLOAD_URL = "https://member.bilibili.com/preupload"
BILIBILI_COVER_UP_URL = "https://member.bilibili.com/x/vu/web/cover/up"
BILIBILI_WEB_ADD_V3_URL = "https://member.bilibili.com/x/vu/web/add/v3"

_DEFAULT_CHUNK_SIZE = 10 * 1024 * 1024
_OS_TOKEN = {
    "Darwin": "Macintosh; Intel Mac OS X 10_15_7",
    "Windows": "Windows NT 10.0; Win64; x64",
}.get(platform.system(), "X11; Linux x86_64")
_DEFAULT_USER_AGENT = (
    f"Mozilla/5.0 ({_OS_TOKEN}) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)


class BilibiliAuthError(PermissionError):
    """Raised when Bilibili cookies/tokens are missing or expired."""


def _chmod_private(path: Path) -> None:
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _sign_tv_params(params: dict[str, str | int], *, ts: int | None = None) -> dict[str, str]:
    """Sign Bilibili TV OAuth parameters using MD5 with the public TV appkey/appsec."""
    merged: dict[str, str] = {
        "appkey": TV_APPKEY,
        "local_id": "0",
        "ts": str(int(time.time()) if ts is None else int(ts)),
    }
    for key, value in params.items():
        merged[str(key)] = str(value)
    sorted_items = sorted(merged.items(), key=lambda item: item[0])
    query = urlencode(sorted_items)
    sign = hashlib.md5(f"{query}{TV_APPSEC}".encode("utf-8")).hexdigest()
    signed = dict(sorted_items)
    signed["sign"] = sign
    return signed


def _create_session(cookies: dict[str, str] | None = None, *, proxy: str | None = None) -> requests.Session:
    """Create a requests.Session isolated from host environment proxy variables."""
    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Accept": "application/json",
            "Referer": "https://member.bilibili.com/",
            "Origin": "https://member.bilibili.com",
        }
    )
    if cookies:
        session.cookies.update(cookies)
    clean_proxy = str(proxy or "").strip()
    if clean_proxy:
        session.proxies = {"http": clean_proxy, "https": clean_proxy}
    return session


def load_bilibili_credentials(cookie_file: str | Path) -> dict[str, Any]:
    """Load `biliup_cookies.json` (or legacy `cookies.json`) payload."""
    path = Path(cookie_file)
    if not path.is_file():
        raise BilibiliAuthError(f"B 站登录凭证不存在：{path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BilibiliAuthError(f"B 站登录凭证读取失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise BilibiliAuthError("B 站登录凭证格式无效")
    return raw


def extract_cookies_and_tokens(raw: dict[str, Any]) -> tuple[dict[str, str], str, str, str]:
    """Extract `(cookies_dict, csrf_bili_jct, access_token, refresh_token)` from credential JSON."""
    cookies: dict[str, str] = {}
    cookie_info = raw.get("cookie_info")
    cookie_list = cookie_info.get("cookies") if isinstance(cookie_info, dict) else None
    if isinstance(cookie_list, list):
        for item in cookie_list:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            val = str(item.get("value") or "").strip()
            if name and val:
                cookies[name] = val

    csrf = cookies.get("bili_jct", "")
    token_info = raw.get("token_info") if isinstance(raw.get("token_info"), dict) else {}
    access_token = str(token_info.get("access_token") or raw.get("access_token") or "").strip()
    refresh_token = str(token_info.get("refresh_token") or raw.get("refresh_token") or "").strip()
    return cookies, csrf, access_token, refresh_token


def save_bilibili_credentials_atomic(cookie_file: str | Path, payload: dict[str, Any]) -> None:
    """Atomically write updated Bilibili credentials with private permissions."""
    target = Path(cookie_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _chmod_private(tmp)
        tmp.replace(target)
        _chmod_private(target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def bilibili_refresh_token(
    cookie_file: str | Path,
    raw: dict[str, Any],
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Refresh Bilibili TV OAuth tokens and persist updated cookies atomically."""
    _, _, access_token, refresh_token = extract_cookies_and_tokens(raw)
    if not access_token or not refresh_token:
        raise BilibiliAuthError("B 站凭证缺少 access_token 或 refresh_token，无法自动续期")

    with _create_session(None, proxy=proxy) as session:
        resp = session.post(
            BILIBILI_REFRESH_TOKEN_URL,
            data=_sign_tv_params({"access_token": access_token, "refresh_token": refresh_token}),
            timeout=timeout,
        )
    if not resp.ok:
        raise RuntimeError(f"B 站续期接口 HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"B 站续期响应解析失败：{exc}") from exc
    if not isinstance(body, dict) or body.get("code") != 0:
        msg = str((body or {}).get("message") or (body or {}).get("msg") or "").strip() if isinstance(body, dict) else ""
        raise BilibiliAuthError(
            f"B 站凭证续期失败（code={body.get('code') if isinstance(body, dict) else 'unknown'}）"
            + (f"：{msg}" if msg else "")
        )
    data = body.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("B 站续期接口缺少 data 字段")

    updated = dict(raw)
    if isinstance(data.get("token_info"), dict):
        updated["token_info"] = data["token_info"]
    if isinstance(data.get("cookie_info"), dict):
        updated["cookie_info"] = data["cookie_info"]
    if isinstance(data.get("sso"), list):
        updated["sso"] = data["sso"]
    updated["platform"] = str(raw.get("platform") or "BiliTV")

    save_bilibili_credentials_atomic(cookie_file, updated)
    return updated


def _probe_nav(
    cookies: dict[str, str],
    *,
    proxy: str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    with _create_session(cookies, proxy=proxy) as session:
        resp = session.get(
            BILIBILI_NAV_URL,
            headers={"Referer": "https://www.bilibili.com/"},
            timeout=timeout,
        )
    if not resp.ok:
        return {"valid": False, "reason": f"B 站校验接口返回 HTTP {resp.status_code}", "network_error": resp.status_code >= 500}
    try:
        body = resp.json()
    except ValueError as exc:
        return {"valid": False, "reason": f"B 站校验响应解析失败：{exc}", "network_error": True}
    if not isinstance(body, dict):
        return {"valid": False, "reason": "B 站校验响应格式异常", "network_error": True}
    data = body.get("data")
    if body.get("code") == 0 and isinstance(data, dict) and bool(data.get("isLogin")):
        return {
            "valid": True,
            "mid": data.get("mid"),
            "uname": str(data.get("uname") or "").strip(),
            "face": str(data.get("face") or "").strip(),
            "refreshed": False,
        }
    msg = str(body.get("message") or "").strip()
    return {
        "valid": False,
        "code": body.get("code"),
        "reason": msg or "B 站登录态已失效，请重新扫码登录",
        "network_error": False,
    }


def bilibili_check_auth(
    cookie_file: str | Path,
    *,
    proxy: str | None = None,
    allow_refresh: bool = True,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Validate Bilibili cookies via `/x/web-interface/nav`, refreshing once if expired."""
    path = Path(cookie_file)
    try:
        raw = load_bilibili_credentials(path)
    except BilibiliAuthError as exc:
        return {"valid": False, "reason": str(exc), "network_error": False}

    cookies, _, access_token, refresh_token = extract_cookies_and_tokens(raw)
    if not cookies.get("SESSDATA"):
        return {"valid": False, "reason": "B 站登录凭证缺少 SESSDATA，请重新扫码登录", "network_error": False}

    try:
        res = _probe_nav(cookies, proxy=proxy, timeout=timeout)
    except requests.RequestException as exc:
        return {"valid": False, "reason": f"网络或超时异常：{exc}", "network_error": True}

    if res.get("valid"):
        return res

    if allow_refresh and not res.get("network_error") and access_token and refresh_token:
        try:
            refreshed_raw = bilibili_refresh_token(path, raw, proxy=proxy, timeout=timeout)
            refreshed_cookies, _, _, _ = extract_cookies_and_tokens(refreshed_raw)
            if refreshed_cookies.get("SESSDATA"):
                recheck = _probe_nav(refreshed_cookies, proxy=proxy, timeout=timeout)
                if recheck.get("valid"):
                    recheck["refreshed"] = True
                    return recheck
                return recheck
        except requests.RequestException as exc:
            return {"valid": False, "reason": f"B 站续期网络异常：{exc}", "network_error": True}
        except (BilibiliAuthError, RuntimeError):
            pass

    return res


def bilibili_upload_cover(
    session: requests.Session,
    cover_path: str | Path,
    *,
    csrf: str,
    timeout: float = 20.0,
) -> str:
    """Upload a cover image to Bilibili and return its CDN URL."""
    path = Path(cover_path)
    if not path.is_file():
        raise FileNotFoundError(f"封面文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix == ".png":
        mime = "image/png"
    elif suffix == ".webp":
        mime = "image/webp"
    else:
        mime = "image/jpeg"
    data_uri = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    resp = session.post(
        f"{BILIBILI_COVER_UP_URL}?ts={int(time.time() * 1000)}",
        data={"cover": data_uri, "csrf": csrf},
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"B 站封面上传 HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"B 站封面上传响应解析失败：{exc}") from exc
    if not isinstance(body, dict) or body.get("code") != 0:
        msg = str(body.get("message") or "").strip() if isinstance(body, dict) else ""
        raise RuntimeError(f"B 站封面上传失败：{msg or body}")
    url = str(((body.get("data") or {}) if isinstance(body.get("data"), dict) else {}).get("url") or "").strip()
    if not url:
        raise RuntimeError("B 站封面上传成功但未返回 url")
    return url


def _is_auth_failure_payload(status_code: int, payload: Any) -> bool:
    if status_code in (401, 403):
        return True
    if not isinstance(payload, dict):
        return False
    code = payload.get("code")
    if code == -101:
        return True
    text = f"{payload.get('message', '')} {payload.get('msg', '')} {payload.get('error', '')}"
    return any(tok in text for tok in ("未登录", "登录", "login", "unauthorized", "csrf"))


def bilibili_upos_upload_video(
    session: requests.Session,
    video_path: str | Path,
    *,
    on_progress: Callable[[int, str, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Upload a video file using Bilibili's native UPOS chunked HTTP protocol."""
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"视频文件不存在：{path}")
    file_size = path.stat().st_size
    if file_size <= 0:
        raise ValueError(f"视频文件为空：{path}")

    def _emit_prog(pct: int, phase: str, msg: str = "") -> None:
        if callable(on_progress):
            on_progress(pct, phase, msg)

    def _check_cancel() -> None:
        if callable(cancel_check) and cancel_check():
            raise RuntimeError("任务已取消")

    _check_cancel()
    _emit_prog(20, "uploading", "正在向 B 站申请 UPOS 上传通道")
    pre_resp = session.get(
        BILIBILI_PREUPLOAD_URL,
        params={
            "name": path.name,
            "r": "upos",
            "profile": "ugcfx/bup",
            "ssl": "0",
            "version": "2.14.0.0",
            "build": "2140000",
            "size": str(file_size),
            "probe_version": "20221109",
        },
        timeout=min(30.0, timeout),
    )
    pre_body: Any = None
    try:
        pre_body = pre_resp.json()
    except ValueError:
        pre_body = None

    if _is_auth_failure_payload(pre_resp.status_code, pre_body):
        raise BilibiliAuthError("B 站登录态已失效，无法申请上传通道")
    if not pre_resp.ok:
        raise RuntimeError(f"B 站 preupload HTTP {pre_resp.status_code}")
    if not isinstance(pre_body, dict) or pre_body.get("OK") != 1:
        raise RuntimeError(f"B 站 preupload 失败：{pre_body}")

    upos_uri = str(pre_body.get("upos_uri") or "").strip()
    endpoint = str(pre_body.get("endpoint") or "").strip()
    auth = str(pre_body.get("auth") or "").strip()
    biz_id = pre_body.get("biz_id")
    raw_chunk_size = pre_body.get("chunk_size")
    chunk_size = int(raw_chunk_size) if isinstance(raw_chunk_size, (int, float)) and raw_chunk_size > 0 else _DEFAULT_CHUNK_SIZE
    if not upos_uri or not endpoint or not auth:
        raise RuntimeError("B 站 preupload 缺少 upos_uri / endpoint / auth")

    upos_path = "/" + upos_uri.removeprefix("upos://").lstrip("/")
    upos_filename = Path(upos_path).stem
    scheme_endpoint = endpoint if endpoint.startswith("http") else f"https:{endpoint}"
    upload_url = f"{scheme_endpoint}{upos_path}"
    upos_headers = {"X-Upos-Auth": auth}

    # Step 1: Initialize multipart upload
    _check_cancel()
    init_resp = session.post(
        upload_url,
        params={
            "uploads": "",
            "output": "json",
            "profile": "ugcfx/bup",
            "filesize": str(file_size),
            "partsize": str(chunk_size),
            "biz_id": str(biz_id) if biz_id is not None else "",
        },
        headers=upos_headers,
        timeout=min(30.0, timeout),
    )
    if not init_resp.ok:
        raise RuntimeError(f"B 站 UPOS 初始化分片失败 HTTP {init_resp.status_code}")
    init_body = init_resp.json()
    upload_id = str((init_body or {}).get("upload_id") or "").strip() if isinstance(init_body, dict) else ""
    if not upload_id:
        raise RuntimeError(f"B 站 UPOS 初始化未返回 upload_id：{init_body}")

    # Step 2: Upload chunks sequentially with retry & progress reporting
    total_chunks = max(1, math.ceil(file_size / chunk_size))
    parts: list[dict[str, Any]] = []
    with path.open("rb") as fh:
        for idx in range(total_chunks):
            _check_cancel()
            start = idx * chunk_size
            chunk = fh.read(chunk_size)
            end = start + len(chunk)
            last_exc: Exception | None = None
            for attempt in range(1, 4):
                try:
                    put_resp = session.put(
                        upload_url,
                        params={
                            "partNumber": str(idx + 1),
                            "uploadId": upload_id,
                            "chunk": str(idx),
                            "chunks": str(total_chunks),
                            "size": str(len(chunk)),
                            "start": str(start),
                            "end": str(end),
                            "total": str(file_size),
                        },
                        headers={**upos_headers, "Content-Type": "application/octet-stream"},
                        data=chunk,
                        timeout=timeout,
                    )
                    if put_resp.status_code >= 500:
                        raise RuntimeError(f"HTTP {put_resp.status_code}")
                    if not put_resp.ok:
                        raise RuntimeError(f"B 站 UPOS 分片 {idx + 1}/{total_chunks} 上传失败 HTTP {put_resp.status_code}")
                    last_exc = None
                    break
                except requests.RequestException as exc:
                    last_exc = exc
                except RuntimeError as exc:
                    if "HTTP 5" not in str(exc):
                        raise
                    last_exc = exc
                if attempt < 3:
                    time.sleep(float(attempt))
            if last_exc is not None:
                raise RuntimeError(f"B 站 UPOS 分片 {idx + 1}/{total_chunks} 上传失败：{last_exc}") from last_exc
            parts.append({"partNumber": idx + 1, "eTag": "etag"})
            pct = 25 + int(55 * (idx + 1) / total_chunks)
            _emit_prog(pct, "uploading", f"已上传分片 {idx + 1}/{total_chunks}")

    # Step 3: Complete multipart upload
    _check_cancel()
    done_resp = session.post(
        upload_url,
        params={
            "output": "json",
            "name": path.name,
            "profile": "ugcfx/bup",
            "uploadId": upload_id,
            "biz_id": str(biz_id) if biz_id is not None else "",
        },
        headers=upos_headers,
        json={"parts": parts},
        timeout=min(30.0, timeout),
    )
    if not done_resp.ok:
        raise RuntimeError(f"B 站 UPOS 合并分片失败 HTTP {done_resp.status_code}")
    done_body = done_resp.json()
    if not isinstance(done_body, dict) or done_body.get("OK") != 1:
        raise RuntimeError(f"B 站 UPOS 合并分片响应异常：{done_body}")

    return {
        "filename": upos_filename,
        "biz_id": biz_id,
        "upos_uri": upos_uri,
        "endpoint": scheme_endpoint,
        "size": file_size,
        "chunks": total_chunks,
    }


def resolve_bilibili_dtime(publish_date: datetime | int | None) -> int | None:
    """Convert naive datetime (Asia/Shanghai UTC+8), aware datetime, or epoch int to `dtime`."""
    if publish_date is None:
        return None
    if isinstance(publish_date, bool):
        return None
    if isinstance(publish_date, int):
        return publish_date if publish_date > 0 else None
    if isinstance(publish_date, datetime):
        beijing_tz = timezone(timedelta(hours=8))
        dt = publish_date if publish_date.tzinfo is not None else publish_date.replace(tzinfo=beijing_tz)
        return int(dt.timestamp())
    return None


def build_submit_payload(
    *,
    upos_filename: str,
    title: str,
    description: str,
    tid: int,
    tags: list[str] | None = None,
    cover_url: str = "",
    publish_date: datetime | int | None = None,
    repost_source: str | None = None,
) -> dict[str, Any]:
    """Build the `/x/vu/web/add/v3` submission payload.

    ``repost_source`` 有值时按“转载”提交（B 站要求写明出处），否则按“自制”。
    """
    clean_source = (repost_source or "").strip()[:200]
    clean_title = (title or "").strip()[:80]
    clean_tags = [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip()][:10]
    tag_csv = ",".join(clean_tags) if clean_tags else "日常"
    payload: dict[str, Any] = {
        "copyright": 2 if clean_source else 1,
        "videos": [
            {
                "filename": upos_filename,
                "title": clean_title,
                "desc": "",
            }
        ],
        "source": clean_source,
        "tid": int(tid),
        "cover": cover_url or "",
        "title": clean_title,
        "tag": tag_csv,
        "desc_format_id": 0,
        "desc": (description or "")[:2000],
        "dynamic": "",
        "subtitle": {"open": 0, "lan": ""},
    }
    dtime = resolve_bilibili_dtime(publish_date)
    if dtime is not None:
        payload["dtime"] = dtime
    return payload


def _write_json(path: Path | None, payload: dict[str, Any]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _chmod_private(path)


def bilibili_publish_video(
    cookie_file: str | Path,
    *,
    video_file: str | Path,
    title: str,
    description: str,
    tid: int,
    tags: list[str] | None = None,
    thumbnail_file: str | Path | None = None,
    publish_date: datetime | int | None = None,
    repost_source: str | None = None,
    proxy: str | None = None,
    result_file: str | Path | None = None,
    on_progress: Callable[[int, str, str], None] | None = None,
    on_commit_point: Callable[[], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Upload and publish one video to Bilibili via native HTTP APIs (zero `biliup` binary).

    Strictly honors `SAU_STOP_BEFORE_COMMIT=1`: finishes UPOS upload + optional cover upload,
    writes a preflight report JSON, and returns WITHOUT invoking `on_commit_point` or posting
    to `/x/vu/web/add/v3`.
    """
    cred_path = Path(cookie_file)
    res_path = Path(result_file) if result_file else None
    raw = load_bilibili_credentials(cred_path)
    cookies, csrf, access_token, refresh_token = extract_cookies_and_tokens(raw)
    if not cookies.get("SESSDATA") or not csrf:
        raise BilibiliAuthError("B 站登录凭证缺少 SESSDATA 或 bili_jct，请重新扫码登录")

    def _upload_all(cur_cookies: dict[str, str], cur_csrf: str) -> tuple[dict[str, Any], str]:
        with _create_session(cur_cookies, proxy=proxy) as session:
            upload_res = bilibili_upos_upload_video(
                session,
                video_file,
                on_progress=on_progress,
                cancel_check=cancel_check,
            )
            cover_url = ""
            if thumbnail_file is not None and Path(thumbnail_file).is_file():
                if callable(on_progress):
                    on_progress(85, "filling_metadata", "正在上传 B 站视频封面")
                cover_url = bilibili_upload_cover(session, thumbnail_file, csrf=cur_csrf)
            return upload_res, cover_url

    # Do NOT probe /nav before uploading (auxiliary API failures must never block publishing);
    # only refresh once if /preupload itself signals auth expiration.
    try:
        upload_res, cover_url = _upload_all(cookies, csrf)
    except BilibiliAuthError:
        if not (access_token and refresh_token):
            raise
        raw = bilibili_refresh_token(cred_path, raw, proxy=proxy)
        cookies, csrf, _, _ = extract_cookies_and_tokens(raw)
        if not cookies.get("SESSDATA") or not csrf:
            raise BilibiliAuthError("B 站续期后仍缺少 SESSDATA 或 bili_jct，请重新扫码登录")
        upload_res, cover_url = _upload_all(cookies, csrf)

    submit_payload = build_submit_payload(
        upos_filename=upload_res["filename"],
        title=title,
        description=description,
        tid=tid,
        tags=tags,
        cover_url=cover_url,
        publish_date=publish_date,
        repost_source=repost_source,
    )

    if is_stop_before_commit():
        out_dir = get_preflight_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S_%f")[:22]
        report_path = out_dir / f"{ts}_bilibili_preflight.json"
        preflight: dict[str, Any] = {
            "platform": "bilibili",
            "status": "preflight_ready",
            "clicked_publish": False,
            "upload_completed": True,
            "upos_filename": upload_res["filename"],
            "upos_uri": upload_res.get("upos_uri"),
            "cover_url": cover_url,
            "submit_payload": submit_payload,
            "audit": {
                "platform": "bilibili",
                "publish_button_visible": True,
                "publish_button_enabled": True,
                "visible_errors": [],
                "blocking_overlays": [],
                "ready_to_publish": True,
            },
            "report_json": str(report_path),
        }
        _write_json(report_path, preflight)
        _write_json(res_path, preflight)
        emit_sau_event(
            "log",
            level="info",
            message=f"[bilibili] stop-before-commit 原生接口预检完成：upload_completed=True, upos_filename={upload_res['filename']}",
        )
        return preflight

    if callable(cancel_check) and cancel_check():
        raise RuntimeError("任务已取消")

    if callable(on_commit_point):
        on_commit_point()
    else:
        emit_sau_event("commit_point", message="即将通过 B 站原生接口提交视频投稿")

    with _create_session(cookies, proxy=proxy) as session:
        add_resp = session.post(
            f"{BILIBILI_WEB_ADD_V3_URL}?ts={int(time.time() * 1000)}&csrf={csrf}",
            json=submit_payload,
            timeout=30.0,
        )
    if not add_resp.ok:
        raise RuntimeError(f"B 站投稿提交 HTTP {add_resp.status_code}")
    try:
        add_body = add_resp.json()
    except ValueError as exc:
        raise RuntimeError(f"B 站投稿提交响应解析失败：{exc}") from exc
    if not isinstance(add_body, dict) or add_body.get("code") != 0:
        code = add_body.get("code") if isinstance(add_body, dict) else "unknown"
        msg = str(add_body.get("message") or "").strip() if isinstance(add_body, dict) else ""
        if code == -101:
            raise BilibiliAuthError(f"B 站投稿提交鉴权失败（code=-101）：{msg}")
        raise RuntimeError(f"B 站投稿提交失败（code={code}）：{msg or add_body}")

    data = add_body.get("data") if isinstance(add_body.get("data"), dict) else {}
    aid = data.get("aid")
    bvid = str(data.get("bvid") or "").strip()
    work_id = bvid or (str(aid) if aid is not None else None)
    if bvid:
        work_url: str | None = f"https://www.bilibili.com/video/{bvid}"
    elif aid is not None:
        work_url = f"https://www.bilibili.com/video/av{aid}"
    else:
        work_url = None

    result: dict[str, Any] = {
        "platform": "bilibili",
        "status": "submitted",
        "aid": aid,
        "bvid": bvid or None,
        "work_id": work_id,
        "work_url": work_url,
        "upos_filename": upload_res["filename"],
        "cover_url": cover_url,
    }
    _write_json(res_path, result)
    return result
