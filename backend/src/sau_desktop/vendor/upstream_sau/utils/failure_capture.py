"""Automatic browser failure snapshot capture (screenshot + sanitized URL/context JSON).

Enabled strictly when SAU_FAILURE_DIR is set by SAU Desktop. All internal errors
are swallowed so original automation exception flow is never altered.
"""

from __future__ import annotations

import json
import os
import re
import sys
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from utils.sau_events import emit_sau_event

_INSTALLED = False
_CAPTURED_IN_PROCESS = False
_TRACKED_PAGES: weakref.WeakSet[Any] = weakref.WeakSet()
_TRACKED_CONTEXTS: weakref.WeakSet[Any] = weakref.WeakSet()

_SENSITIVE_PARAM_RE = re.compile(
    r"(token|code|secret|password|key|signature|sig|auth|session|cookie|ticket|oauth[^=]*)=[^&]+",
    flags=re.IGNORECASE,
)

_SENSITIVE_AUTH_URL_MARKERS: tuple[str, ...] = (
    "/login",
    "/signin",
    "/passport",
    "/checkpoint",
    "/challenge",
    "two_step",
    "two_factor",
    "/oauth",
    "qrcode",
    "qrconnect",
    "open.weixin.qq.com",
    "/verify",
    "captcha",
    "/security",
)


def _is_sensitive_auth_url(raw_url: str) -> bool:
    low = (raw_url or "").lower()
    return any(m in low for m in _SENSITIVE_AUTH_URL_MARKERS)


_SENSITIVE_DOM_PROBE_JS = """() => {
    if (document.querySelector('input[type="password"]')) return true;
    const qrSel = '.qrcode, [class*="qrcode"], img[src*="qrcode"], canvas[class*="qr"]';
    for (const el of document.querySelectorAll(qrSel)) {
        const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
        if (rect && rect.width > 0 && rect.height > 0) return true;
    }
    const text = (document.body && document.body.innerText) ? document.body.innerText.slice(0, 1200) : '';
    if (/扫码登录|二维码登录|二次验证|请输入验证码|人机验证|scan.*qr/i.test(text)) return true;
    return false;
}"""


async def _is_sensitive_page(page: Any, main_url: str) -> bool:
    """Detect auth URLs, embedded qrconnect iframes, password inputs, or QR/captcha UI across all frames."""
    if _is_sensitive_auth_url(main_url):
        return True
    child_frames: list[Any] = []
    try:
        for fr in list(getattr(page, "frames", []) or []):
            try:
                if _is_sensitive_auth_url(str(getattr(fr, "url", "") or "")):
                    return True
                child_frames.append(fr)
            except Exception:
                return True
    except Exception:
        return True
    for target in [page, *child_frames]:
        try:
            has_sensitive_dom = await target.evaluate(_SENSITIVE_DOM_PROBE_JS)
            if has_sensitive_dom is True:
                return True
        except Exception:
            # Fail closed when DOM probe cannot verify a frame is non-sensitive.
            return True
    return False


def _sanitize_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    try:
        parts = urlsplit(raw_url)
        clean_query = _SENSITIVE_PARAM_RE.sub(r"\1=<REDACTED>", parts.query) if parts.query else ""
        return urlunsplit((parts.scheme, parts.netloc, parts.path, clean_query, ""))
    except Exception:
        return raw_url.split("?", 1)[0][:300]


def _sanitize_text(raw: str) -> str:
    if not raw:
        return ""
    out = re.sub(r"Bearer\s+[A-Za-z0-9._\-+/=]+", "Bearer <REDACTED>", raw, flags=re.IGNORECASE)
    out = re.sub(
        r"(token|cookie|api[_-]?key|secret|password|authorization|sessionid|sessdata)\s*[:=]\s*['\"]?[^\s,'\";}&]+",
        r"\1=<REDACTED>",
        out,
        flags=re.IGNORECASE,
    )
    return out


def _safe_slug(value: str, fallback: str = "unknown") -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (value or "").strip()).strip("_")
    return clean[:48] or fallback


def _track_context(ctx: Any) -> None:
    try:
        _TRACKED_CONTEXTS.add(ctx)
        for p in list(getattr(ctx, "pages", []) or []):
            _TRACKED_PAGES.add(p)
    except Exception:
        pass


def _track_page(page: Any) -> None:
    try:
        _TRACKED_PAGES.add(page)
    except Exception:
        pass


async def _capture_failure_snapshot(
    exc: BaseException | None,
    *,
    explicit_pages: list[Any] | None = None,
) -> None:
    global _CAPTURED_IN_PROCESS
    if _CAPTURED_IN_PROCESS:
        return
    raw_dir = os.environ.get("SAU_FAILURE_DIR", "").strip()
    if not raw_dir:
        return
    if exc is None:
        return
    if os.environ.get("SAU_LOG_ACTION", "").strip().lower() in {"login_account", "verify_clean_login"}:
        return

    pages: list[Any] = []
    seen_ids: set[int] = set()
    for candidate in list(explicit_pages or []) + list(_TRACKED_PAGES):
        try:
            if id(candidate) in seen_ids:
                continue
            if candidate.is_closed():
                continue
            seen_ids.add(id(candidate))
            pages.append(candidate)
        except Exception:
            continue
    for ctx in list(_TRACKED_CONTEXTS):
        try:
            for candidate in list(getattr(ctx, "pages", []) or []):
                if id(candidate) in seen_ids or candidate.is_closed():
                    continue
                seen_ids.add(id(candidate))
                pages.append(candidate)
        except Exception:
            continue

    if not pages:
        return

    _CAPTURED_IN_PROCESS = True
    try:
        failure_dir = Path(raw_dir).expanduser()
        failure_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(failure_dir, 0o700)
            except OSError:
                pass

        now = datetime.now(timezone.utc)
        platform = _safe_slug(os.environ.get("SAU_LOG_PLATFORM", ""), "platform")
        action = _safe_slug(os.environ.get("SAU_LOG_ACTION", ""), "action")
        job_id = _safe_slug(os.environ.get("SAU_LOG_JOB_ID", ""), "")
        account_id = _safe_slug(os.environ.get("SAU_LOG_ACCOUNT_ID", ""), "")
        stamp = now.strftime("%Y-%m-%d_%H%M%S")
        stem = f"{stamp}_{platform}_{action}" + (f"_{job_id}" if job_id else "")

        page_records: list[dict[str, Any]] = []
        saved_files: list[str] = []
        for idx, page in enumerate(pages[:2]):
            rec: dict[str, Any] = {"index": idx}
            try:
                rec["url"] = _sanitize_url(str(page.url))
            except Exception:
                rec["url"] = ""
            if await _is_sensitive_page(page, rec["url"]):
                rec["redacted_reason"] = "auth_or_sensitive_page"
                rec["screenshot"] = None
                rec["text_snippet"] = ""
                page_records.append(rec)
                continue
            try:
                rec["title"] = _sanitize_text(str(await page.title()))[:200]
            except Exception:
                rec["title"] = ""
            try:
                body_text = await page.evaluate(
                    "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 800) : '')"
                )
                rec["text_snippet"] = _sanitize_text(str(body_text or ""))[:800]
            except Exception:
                rec["text_snippet"] = ""
            try:
                png_name = f"{stem}_p{idx}.png"
                png_path = failure_dir / png_name
                await page.screenshot(path=str(png_path), full_page=False, timeout=3000)
                if os.name != "nt":
                    os.chmod(png_path, 0o600)
                rec["screenshot"] = png_name
                saved_files.append(png_name)
            except Exception:
                rec["screenshot"] = None
            page_records.append(rec)

        meta_name = f"{stem}.json"
        meta_path = failure_dir / meta_name
        meta = {
            "capture_safety_version": 2,
            "ts": now.isoformat(),
            "platform": platform,
            "action": action,
            "job_id": job_id or None,
            "account_id": account_id or None,
            "error_type": type(exc).__name__,
            "error_message": _sanitize_text(str(exc))[:1000],
            "safe_screenshots": [
                rec["screenshot"]
                for rec in page_records
                if rec.get("screenshot") and not rec.get("redacted_reason")
            ],
            "pages": page_records,
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(meta_path, 0o600)
        saved_files.append(meta_name)

        first_url = page_records[0].get("url", "") if page_records else ""
        emit_sau_event(
            "log",
            level="warning",
            message=f"已保存失败现场快照: {', '.join(saved_files)}" + (f" (url={first_url})" if first_url else ""),
        )
    except Exception:
        return


def _patch_async_api_module(module_name: str) -> None:
    try:
        mod = __import__(module_name, fromlist=["Browser", "BrowserContext", "BrowserType", "PlaywrightContextManager"])
    except Exception:
        return

    browser_cls = getattr(mod, "Browser", None)
    context_cls = getattr(mod, "BrowserContext", None)
    browser_type_cls = getattr(mod, "BrowserType", None)
    pcm_cls = getattr(mod, "PlaywrightContextManager", None)

    if browser_cls is not None and not getattr(browser_cls, "_sau_fc_patched", False):
        orig_new_context = getattr(browser_cls, "new_context", None)
        orig_browser_close = getattr(browser_cls, "close", None)
        if orig_new_context is not None:
            async def wrapped_new_context(self: Any, *args: Any, **kwargs: Any) -> Any:
                ctx = await orig_new_context(self, *args, **kwargs)
                _track_context(ctx)
                return ctx
            browser_cls.new_context = wrapped_new_context
        if orig_browser_close is not None:
            async def wrapped_browser_close(self: Any, *args: Any, **kwargs: Any) -> Any:
                exc = sys.exc_info()[1]
                if exc is not None:
                    pages: list[Any] = []
                    try:
                        for c in list(getattr(self, "contexts", []) or []):
                            pages.extend(list(getattr(c, "pages", []) or []))
                    except Exception:
                        pass
                    await _capture_failure_snapshot(exc, explicit_pages=pages)
                return await orig_browser_close(self, *args, **kwargs)
            browser_cls.close = wrapped_browser_close
        browser_cls._sau_fc_patched = True

    if browser_type_cls is not None and not getattr(browser_type_cls, "_sau_fc_patched", False):
        orig_launch_persistent = getattr(browser_type_cls, "launch_persistent_context", None)
        if orig_launch_persistent is not None:
            async def wrapped_launch_persistent(self: Any, *args: Any, **kwargs: Any) -> Any:
                ctx = await orig_launch_persistent(self, *args, **kwargs)
                _track_context(ctx)
                return ctx
            browser_type_cls.launch_persistent_context = wrapped_launch_persistent
        browser_type_cls._sau_fc_patched = True

    if context_cls is not None and not getattr(context_cls, "_sau_fc_patched", False):
        orig_new_page = getattr(context_cls, "new_page", None)
        orig_ctx_close = getattr(context_cls, "close", None)
        if orig_new_page is not None:
            async def wrapped_new_page(self: Any, *args: Any, **kwargs: Any) -> Any:
                page = await orig_new_page(self, *args, **kwargs)
                _track_page(page)
                return page
            context_cls.new_page = wrapped_new_page
        if orig_ctx_close is not None:
            async def wrapped_ctx_close(self: Any, *args: Any, **kwargs: Any) -> Any:
                exc = sys.exc_info()[1]
                if exc is not None:
                    pages = list(getattr(self, "pages", []) or [])
                    await _capture_failure_snapshot(exc, explicit_pages=pages)
                return await orig_ctx_close(self, *args, **kwargs)
            context_cls.close = wrapped_ctx_close
        context_cls._sau_fc_patched = True

    if pcm_cls is not None and not getattr(pcm_cls, "_sau_fc_patched", False):
        orig_aexit = getattr(pcm_cls, "__aexit__", None)
        if orig_aexit is not None:
            async def wrapped_aexit(self: Any, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
                if exc_val is not None:
                    await _capture_failure_snapshot(exc_val)
                return await orig_aexit(self, exc_type, exc_val, exc_tb)
            pcm_cls.__aexit__ = wrapped_aexit
        pcm_cls._sau_fc_patched = True


def install_failure_capture() -> None:
    """Install lightweight exception-time screenshot hooks when SAU_FAILURE_DIR is configured."""
    global _INSTALLED
    if _INSTALLED:
        return
    if not os.environ.get("SAU_FAILURE_DIR", "").strip():
        return
    _INSTALLED = True
    _patch_async_api_module("patchright.async_api")
    _patch_async_api_module("playwright.async_api")
