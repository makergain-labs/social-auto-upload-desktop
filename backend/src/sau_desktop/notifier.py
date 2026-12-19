"""Completion & human-action notifications (OS desktop alerts + optional webhook)."""

from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger("sau_desktop.notifier")


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def send_desktop_notification(title: str, message: str, *, subtitle: str = "") -> bool:
    """Best-effort native desktop notification; never raises."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("SAU_DISABLE_NOTIFICATIONS") == "1":
        return False
    if platform.system() == "Darwin":
        t = _escape_applescript(title)
        m = _escape_applescript(message)
        sub_clause = f' subtitle "{_escape_applescript(subtitle)}"' if subtitle else ""
        script = f'display notification "{m}" with title "{t}"{sub_clause}'
        try:
            subprocess.Popen(
                ["/usr/bin/osascript", "-e", script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False
    return False


def send_webhook_notification(
    webhook_url: str,
    *,
    webhook_kind: str = "generic",
    title: str,
    message: str,
    extra: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Send a JSON webhook notification (Feishu / WeCom / Telegram-compatible / generic)."""
    url = webhook_url.strip()
    if not url:
        return False, "empty webhook url"
    kind = webhook_kind.lower()
    if kind == "feishu":
        body = {
            "msg_type": "text",
            "content": {"text": f"[{title}] {message}"},
        }
    elif kind == "wecom":
        body = {
            "msgtype": "text",
            "text": {"content": f"[{title}] {message}"},
        }
    else:
        body = {
            "app": "SAU Desktop",
            "title": title,
            "message": message,
            "extra": extra or {},
        }

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return (200 <= resp.status < 300), f"HTTP {resp.status}"
    except (urllib.error.URLError, OSError) as exc:
        logger.warning("Webhook notification failed: %s", exc)
        return False, str(exc)


class Notifier:
    """Dispatches desktop and webhook alerts according to SQLite notification_settings."""

    def __init__(self, service: Any) -> None:
        self.service = service

    def notify(
        self,
        event_kind: str,
        *,
        title: str,
        message: str,
        subtitle: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        settings = self.service.get_notification_settings()
        if event_kind == "complete" and not settings["notify_on_complete"]:
            return {"desktop_sent": False, "webhook_sent": False, "skipped": True}
        if event_kind == "waiting_human" and not settings["notify_on_waiting_human"]:
            return {"desktop_sent": False, "webhook_sent": False, "skipped": True}
        if event_kind == "unknown" and not settings["notify_on_unknown"]:
            return {"desktop_sent": False, "webhook_sent": False, "skipped": True}

        desktop_sent = False
        if settings["desktop_enabled"]:
            desktop_sent = send_desktop_notification(title, message, subtitle=subtitle)

        webhook_sent = False
        webhook_detail = ""
        if settings["webhook_url"]:
            webhook_sent, webhook_detail = send_webhook_notification(
                settings["webhook_url"],
                webhook_kind=settings["webhook_kind"],
                title=title,
                message=message,
                extra=extra,
            )

        logger.info(
            "Notification dispatched (%s): %s - %s (desktop=%s, webhook=%s)",
            event_kind,
            title,
            message,
            desktop_sent,
            webhook_sent,
        )
        return {
            "desktop_sent": desktop_sent,
            "webhook_sent": webhook_sent,
            "webhook_detail": webhook_detail,
            "skipped": False,
        }
