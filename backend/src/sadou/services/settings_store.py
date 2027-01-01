"""Control-plane service mixin: settings_store."""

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
from sadou.ai_optimizer import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    mask_api_key,
    normalize_chat_completions_url,
    optimize_platform_rules,
    optimize_publish_with_ai,
    test_openai_compatible_provider,
)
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
from sadou.config import Settings, write_secure_file
from sadou.db import Database, _SAFE_PROFILE_KEY_RE, _extract_safe_profile_key
from sadou.logging_store import (
    default_retention_days,
    parse_upstream_log_line,
    redact_secrets,
    redact_text,
    strip_ansi,
)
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
from sadou.services.common import (
    JSON_SCHEMA_VERSION,
    VALID_PUBLISH_MODES,
    _ACTIVE_BATCH_STATUSES,
    _APP_KV_KEY_RE,
    _APP_KV_MAX_BYTES,
    _DEFAULT_FALSE_KEYS,
    _INTERNAL_IDEMPOTENCY_KEYS,
    _OPTIONAL_EMPTY_STR_KEYS,
    _canonical_idempotency_payload,
    _canonical_utc_iso,
    _clear_attention_dismissed,
    _dedupe_ids,
    _effective_publish_mode,
    _find_duplicate_active_job,
    _is_draft_payload,
    _is_job_attention,
    _is_job_attention_dismissed,
    _is_job_dismissible_attention,
    _is_job_dry_run,
    _is_job_unconfirmed,
    _new_id,
    _parse_and_validate_schedule,
    _parse_iso_utc_safe,
    _public_idempotency_payload_from_draft,
    _row_to_account,
    _row_to_account_group,
    _row_to_ai_provider,
    _row_to_batch,
    _row_to_job,
    _row_to_local_draft,
    _row_to_log,
    _row_to_system_log,
    _row_to_template,
    _stamp_json_v,
    _utc_now,
    effective_publish_mode,
    find_missing_batch_media,
    logger,
    resolve_job_scheduled_at,
)
from sadou.services.identity import (
    _PLATFORM_COOKIE_DOMAINS,
    _cookie_domain_matches,
    _extract_identity_from_profile,
    _inspect_account_auth_modes,
    _is_placeholder_display_name,
    _resolve_synced_display_name,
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


_UPDATE_CHANNEL_CHOSEN_KEY = "updates.channel_chosen"
SHOW_PUBLISH_WINDOW_KEY = "publish.show_window"


class SettingsServiceMixin:
    """Mixin providing settings_store domain operations for ControlPlaneService."""

    def get_show_publish_window(self) -> bool:
        """自动发布时要不要把窗口显示在前面。默认不显示，软件、命令行和 AI 助手投稿都一样。"""
        item = self.get_kv(SHOW_PUBLISH_WINDOW_KEY)
        return bool(item and item["value"] is True)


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


    # Follows the installed build (set by UpdateManager): preview builds get preview updates.
    default_update_channel = "stable"

    def get_update_settings(self) -> dict[str, Any]:
        safe_default = self.default_update_channel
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
            # Older versions stored "stable" on every check, so "stable" only counts
            # as the user's own choice when it was marked as one.
            "channel": (
                "stable"
                if self.get_kv(_UPDATE_CHANNEL_CHOSEN_KEY) and row["channel"] == "stable"
                else "beta"
                if row["channel"] == "beta"
                else safe_default
            ),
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
        if channel is None:
            row = self.db.fetchone("SELECT channel FROM update_settings WHERE id = 'default'")
            next_channel = str(row["channel"]) if row else "stable"
        else:
            next_channel = str(channel).strip().lower()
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
        if channel is not None:
            self.set_kv(_UPDATE_CHANNEL_CHOSEN_KEY, True)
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

