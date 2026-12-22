"""Self-contained Bilibili TV QR code login helper for in-app scanning.

Preserves `biliup` for credential verification (`renew`) and video uploads while
eliminating the external terminal popup for the default Bilibili login flow.
"""

from __future__ import annotations

import base64
import hashlib
import io
import time
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlencode

import requests

TV_APPKEY = "4409e2ce8ffd12b8"
TV_APPSEC = "59b43e04ad6965f34319062b478f83dd"
TV_AUTH_CODE_URL = "https://passport.bilibili.com/x/passport-tv-login/qrcode/auth_code"
TV_POLL_URL = "https://passport.bilibili.com/x/passport-tv-login/qrcode/poll"
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

PollStatus = Literal["waiting", "scanned", "expired", "success", "error"]


@dataclass(frozen=True, slots=True)
class BilibiliQrSession:
    url: str
    auth_code: str
    qr_data_url: str


@dataclass(frozen=True, slots=True)
class BilibiliPollResult:
    status: PollStatus
    code: int | None = None
    message: str = ""
    data: dict[str, Any] | None = None
    retryable: bool = False


def sign_tv_params(params: dict[str, str | int], *, ts: int | None = None) -> dict[str, str]:
    """Sign Bilibili TV login parameters with MD5 using the public TV appkey/appsec."""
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


def render_qr_png_data_url(content: str) -> str:
    """Render QR code content as a base64 PNG data URL using segno (or qrcode fallback)."""
    text = str(content or "").strip()
    if not text:
        raise ValueError("二维码内容为空")
    data_url: str | None = None
    try:
        import segno

        data_url = segno.make(text).png_data_uri(scale=6, border=2)
    except Exception:
        import qrcode

        img = qrcode.make(text)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    if not isinstance(data_url, str) or not data_url.startswith("data:image/png;base64,"):
        raise RuntimeError("生成的二维码不是有效的 PNG data URL")
    return data_url


def create_http_session(proxy_url: str | None = None) -> requests.Session:
    """Create a requests.Session isolated from host proxy env vars."""
    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Accept": "application/json",
        }
    )
    if proxy_url and proxy_url.strip():
        clean = proxy_url.strip()
        session.proxies = {"http": clean, "https": clean}
    return session


def request_tv_qrcode(http_session: requests.Session, *, timeout: float = 15.0) -> BilibiliQrSession:
    """Request a new Bilibili TV login QR code and auth_code."""
    resp = http_session.post(
        TV_AUTH_CODE_URL,
        data=sign_tv_params({}),
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"响应 JSON 解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("接口返回格式异常")
    code = payload.get("code")
    if code != 0:
        msg = str(payload.get("message") or payload.get("msg") or "").strip()
        raise RuntimeError(f"code={code}" + (f" ({msg})" if msg else ""))
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("接口缺少 data 字段")
    qr_url = str(data.get("url") or "").strip()
    auth_code = str(data.get("auth_code") or "").strip()
    if not qr_url or not auth_code:
        raise RuntimeError("接口缺少二维码 url 或 auth_code")
    return BilibiliQrSession(
        url=qr_url,
        auth_code=auth_code,
        qr_data_url=render_qr_png_data_url(qr_url),
    )


def poll_tv_qrcode(
    http_session: requests.Session,
    auth_code: str,
    *,
    timeout: float = 15.0,
) -> BilibiliPollResult:
    """Poll Bilibili TV login QR code status once."""
    try:
        resp = http_session.post(
            TV_POLL_URL,
            data=sign_tv_params({"auth_code": auth_code}),
            timeout=timeout,
        )
    except requests.RequestException as exc:
        return BilibiliPollResult(status="error", message=str(exc), retryable=True)

    if resp.status_code >= 500:
        return BilibiliPollResult(
            status="error",
            code=resp.status_code,
            message=f"HTTP {resp.status_code}",
            retryable=True,
        )
    if not resp.ok:
        return BilibiliPollResult(
            status="error",
            code=resp.status_code,
            message=f"HTTP {resp.status_code}",
            retryable=False,
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        return BilibiliPollResult(
            status="error",
            message=f"响应 JSON 解析失败：{exc}",
            retryable=True,
        )
    if not isinstance(payload, dict):
        return BilibiliPollResult(
            status="error",
            message="接口返回格式异常",
            retryable=True,
        )

    raw_code = payload.get("code")
    code = int(raw_code) if isinstance(raw_code, (int, float)) else None
    msg = str(payload.get("message") or payload.get("msg") or "").strip()

    if code == 0:
        data = payload.get("data")
        if not isinstance(data, dict):
            return BilibiliPollResult(
                status="error",
                code=0,
                message="扫码成功但接口未返回有效凭证 data",
                retryable=False,
            )
        return BilibiliPollResult(status="success", code=0, message=msg, data=data)
    if code == 86039:
        return BilibiliPollResult(status="waiting", code=code, message=msg)
    if code == 86090:
        return BilibiliPollResult(status="scanned", code=code, message=msg)
    if code == 86038:
        return BilibiliPollResult(status="expired", code=code, message=msg)

    return BilibiliPollResult(
        status="error",
        code=code,
        message=msg,
        retryable=False,
    )


def build_biliup_cookie_payload(poll_data: dict[str, Any]) -> dict[str, Any]:
    """Convert Bilibili TV poll `data` into the JSON format expected by `biliup`."""
    if not isinstance(poll_data, dict):
        raise ValueError("扫码返回数据不是有效的对象")

    payload: dict[str, Any] = dict(poll_data)

    token_info = payload.get("token_info")
    if not isinstance(token_info, dict):
        synthesized: dict[str, Any] = {}
        for key in ("mid", "access_token", "refresh_token", "expires_in"):
            if key in poll_data and poll_data[key] is not None:
                synthesized[key] = poll_data[key]
        token_info = synthesized
        payload["token_info"] = token_info

    access_token = str(token_info.get("access_token") or "").strip()
    refresh_token = str(token_info.get("refresh_token") or "").strip()
    if not access_token or not refresh_token:
        raise ValueError("B 站登录凭证缺少 access_token 或 refresh_token")

    cookie_info = payload.get("cookie_info")
    cookies = cookie_info.get("cookies") if isinstance(cookie_info, dict) else None
    if not isinstance(cookies, list) or not cookies:
        raise ValueError("B 站登录凭证缺少有效的 cookie_info.cookies")

    payload["platform"] = "BiliTV"
    return payload
