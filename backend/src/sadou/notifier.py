"""Completion & human-action notifications (OS desktop alerts + multi-URL webhooks)."""

from __future__ import annotations

import html
import json
import logging
import os
import platform
import subprocess
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("sadou.notifier")

WEBHOOK_KIND_LABELS: dict[str, str] = {
    "feishu": "飞书机器人",
    "wecom": "企业微信",
    "dingtalk": "钉钉机器人",
    "discord": "Discord",
    "slack": "Slack",
    "bark": "Bark",
    "serverchan": "Server酱",
    "generic": "通用 Webhook",
}


def detect_webhook_kind(url: str) -> str:
    """Auto-detect common zero-AK/SK webhook service types from the URL."""
    raw = str(url or "").strip()
    if not raw:
        return "generic"
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
    except ValueError:
        return "generic"

    if host in {"open.feishu.cn", "open.larksuite.com"} or "feishu.cn/open-apis/bot" in f"{host}{path}" or "larksuite.com/open-apis/bot" in f"{host}{path}":
        return "feishu"
    if host == "qyapi.weixin.qq.com" and "/cgi-bin/webhook/send" in path:
        return "wecom"
    if host == "oapi.dingtalk.com" and "/robot/send" in path:
        return "dingtalk"
    if host in {"discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"} and "/api/webhooks/" in path:
        return "discord"
    if host == "hooks.slack.com" and "/services/" in path:
        return "slack"
    if host == "api.day.app" or "bark" in host or "/bark/" in path:
        return "bark"
    if host == "sctapi.ftqq.com" or host == "push.ft07.com" or host.endswith(".ftqq.com"):
        return "serverchan"
    return "generic"


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


# Written by the installer, together with the "sadou:" link that a click on the notice opens.
WINDOWS_APP_ID = "com.makergain.sadou"

# The texts arrive as environment variables, so they are never parsed as PowerShell.
_WINDOWS_TOAST_SCRIPT = """
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:SADOU_TOAST_XML)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
$toast.Tag = $env:SADOU_TOAST_TAG
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:SADOU_TOAST_APP).Show($toast)
"""


def _windows_app_registered() -> bool:
    """Windows silently drops notices from an app it does not know."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"AppUserModelId\{WINDOWS_APP_ID}"):
            return True
    except (ImportError, OSError):
        return False


def build_windows_toast_xml(title: str, message: str, *, subtitle: str = "") -> str:
    # Control characters are not allowed in XML, not even escaped.
    lines = ["".join(c for c in text if c.isprintable()).strip() for text in (title, subtitle, message)]
    texts = "".join(f"<text>{html.escape(line)}</text>" for line in lines if line)
    return (
        '<toast activationType="protocol" launch="sadou:open">'
        f'<visual><binding template="ToastGeneric">{texts}</binding></visual></toast>'
    )


def _send_windows_toast(title: str, message: str, *, subtitle: str, tag: str) -> bool:
    if not _windows_app_registered():
        return False
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    env = {
        **os.environ,
        "SADOU_TOAST_XML": build_windows_toast_xml(title, message, subtitle=subtitle),
        "SADOU_TOAST_TAG": tag[:16],
        "SADOU_TOAST_APP": WINDOWS_APP_ID,
    }
    try:
        subprocess.Popen(
            [
                os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _WINDOWS_TOAST_SCRIPT,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except OSError:
        return False


def send_desktop_notification(title: str, message: str, *, subtitle: str = "", tag: str = "sadou") -> bool:
    """Best-effort native desktop notification; never raises. On Windows a new notice replaces one with the same tag."""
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
    if platform.system() == "Windows":
        return _send_windows_toast(title, message, subtitle=subtitle, tag=tag)
    return False


def build_webhook_payload(
    webhook_kind: str,
    *,
    title: str,
    message: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kind = webhook_kind.lower()
    if kind == "feishu":
        return {
            "msg_type": "text",
            "content": {"text": f"[{title}] {message}"},
        }
    if kind == "wecom":
        return {
            "msgtype": "text",
            "text": {"content": f"[{title}] {message}"},
        }
    if kind == "dingtalk":
        return {
            "msgtype": "text",
            "text": {"content": f"[{title}] {message}"},
        }
    if kind == "discord":
        return {
            "content": f"**{title}**\n{message}",
        }
    if kind == "slack":
        return {
            "text": f"*{title}*\n{message}",
        }
    if kind == "bark":
        return {
            "title": title,
            "body": message,
        }
    if kind == "serverchan":
        return {
            "title": title,
            "desp": message,
        }
    return {
        "app": "Sadou",
        "title": title,
        "message": message,
        "extra": extra or {},
    }


def send_webhook_notification(
    webhook_url: str,
    *,
    webhook_kind: str = "auto",
    title: str,
    message: str,
    extra: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Send a JSON webhook notification to a zero-AK/SK endpoint."""
    url = webhook_url.strip()
    if not url:
        return False, "empty webhook url"
    raw_kind = (webhook_kind or "auto").strip().lower()
    kind = detect_webhook_kind(url) if raw_kind in ("", "auto", "generic") else raw_kind
    body = build_webhook_payload(kind, title=title, message=message, extra=extra)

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
        logger.warning("Webhook notification failed (%s): %s", kind, exc)
        return False, str(exc)


class Notifier:
    """Dispatches desktop and multi-URL webhook alerts (all events when enabled)."""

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
        target_webhook_id: str | None = None,
        tag: str = "sadou",
    ) -> dict[str, Any]:
        settings = self.service.get_notification_settings()

        desktop_sent = False
        if settings.get("desktop_enabled") and not target_webhook_id:
            desktop_sent = send_desktop_notification(title, message, subtitle=subtitle, tag=tag)

        webhooks: list[dict[str, Any]] = list(settings.get("webhooks") or [])
        if not webhooks and settings.get("webhook_url"):
            webhooks = [
                {
                    "id": "legacy",
                    "name": "",
                    "url": settings["webhook_url"],
                    "kind": settings.get("webhook_kind") or detect_webhook_kind(settings["webhook_url"]),
                    "enabled": True,
                }
            ]

        webhook_results: list[dict[str, Any]] = []
        any_ok = False
        for target in webhooks:
            if target_webhook_id:
                if target.get("id") != target_webhook_id:
                    continue
            elif not target.get("enabled", True):
                continue
            url = str(target.get("url") or "").strip()
            if not url:
                continue
            kind = str(target.get("kind") or "auto")
            ok, detail = send_webhook_notification(
                url,
                webhook_kind=kind,
                title=title,
                message=message,
                extra=extra,
            )
            if ok:
                any_ok = True
            webhook_results.append(
                {
                    "id": target.get("id", ""),
                    "name": target.get("name", ""),
                    "kind": detect_webhook_kind(url) if kind in ("", "auto", "generic") else kind,
                    "ok": ok,
                    "detail": detail,
                }
            )

        logger.info(
            "Notification dispatched (%s): %s - %s (desktop=%s, webhooks=%d/%d)",
            event_kind,
            title,
            message,
            desktop_sent,
            sum(1 for r in webhook_results if r["ok"]),
            len(webhook_results),
        )
        return {
            "desktop_sent": desktop_sent,
            "webhook_sent": any_ok,
            "webhook_results": webhook_results,
            "webhook_detail": webhook_results[0]["detail"] if webhook_results else "",
            "skipped": False,
        }
