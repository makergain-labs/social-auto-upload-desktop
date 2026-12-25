"""Control-plane service mixin: drafts_templates."""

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


class DraftsTemplatesServiceMixin:
    """Mixin providing drafts_templates domain operations for ControlPlaneService."""

    def list_templates(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM publish_templates ORDER BY updated_at DESC, name ASC")
        return [_row_to_template(r) for r in rows]


    def create_template(
        self,
        *,
        name: str,
        content_type: str = "video",
        group_ids: list[str] | None = None,
        account_ids: list[str] | None = None,
        category: str = "",
        tags: list[str] | None = None,
        description_suffix: str = "",
        originality: str = "",
        creation_statement: str = "",
        default_publish_mode: str = "immediate",
        default_schedule_time: str = "18:00",
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("模板名称不能为空")
        tid = _new_id("tpl")
        now = _utc_now()
        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO publish_templates (
                        id, name, content_type, group_ids_json, account_ids_json,
                        category, tags_json, description_suffix, originality,
                        creation_statement, default_publish_mode, default_schedule_time,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        clean_name,
                        (content_type or "video").strip(),
                        json.dumps(_dedupe_ids(group_ids), ensure_ascii=False),
                        json.dumps(_dedupe_ids(account_ids), ensure_ascii=False),
                        category.strip(),
                        json.dumps([t.strip() for t in (tags or []) if t.strip()], ensure_ascii=False),
                        description_suffix.strip(),
                        originality.strip(),
                        creation_statement.strip(),
                        (default_publish_mode or "immediate").strip(),
                        (default_schedule_time or "18:00").strip(),
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM publish_templates WHERE id = ?", (tid,)).fetchone()
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"已存在同名模板：{clean_name}") from exc
        assert row is not None
        return _row_to_template(row)


    def update_template(self, template_id: str, **fields: Any) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM publish_templates WHERE id = ?", (template_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Template not found: {template_id}")
            next_name = (
                str(fields["name"]).strip()
                if fields.get("name") is not None
                else row["name"]
            )
            if not next_name:
                raise ValueError("模板名称不能为空")
            try:
                conn.execute(
                    """
                    UPDATE publish_templates
                    SET name = ?,
                        content_type = ?,
                        group_ids_json = ?,
                        account_ids_json = ?,
                        category = ?,
                        tags_json = ?,
                        description_suffix = ?,
                        originality = ?,
                        creation_statement = ?,
                        default_publish_mode = ?,
                        default_schedule_time = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        next_name,
                        str(fields["content_type"]).strip()
                        if fields.get("content_type") is not None
                        else row["content_type"],
                        json.dumps(_dedupe_ids(fields["group_ids"]), ensure_ascii=False)
                        if fields.get("group_ids") is not None
                        else row["group_ids_json"],
                        json.dumps(_dedupe_ids(fields["account_ids"]), ensure_ascii=False)
                        if fields.get("account_ids") is not None
                        else row["account_ids_json"],
                        str(fields["category"]).strip()
                        if fields.get("category") is not None
                        else row["category"],
                        json.dumps(
                            [str(t).strip() for t in fields["tags"] if str(t).strip()],
                            ensure_ascii=False,
                        )
                        if fields.get("tags") is not None
                        else row["tags_json"],
                        str(fields["description_suffix"]).strip()
                        if fields.get("description_suffix") is not None
                        else row["description_suffix"],
                        str(fields["originality"]).strip()
                        if fields.get("originality") is not None
                        else row["originality"],
                        str(fields["creation_statement"]).strip()
                        if fields.get("creation_statement") is not None
                        else row["creation_statement"],
                        str(fields["default_publish_mode"]).strip()
                        if fields.get("default_publish_mode") is not None
                        else row["default_publish_mode"],
                        str(fields["default_schedule_time"]).strip()
                        if fields.get("default_schedule_time") is not None
                        else row["default_schedule_time"],
                        now,
                        template_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"已存在同名模板：{next_name}") from exc
            updated = conn.execute(
                "SELECT * FROM publish_templates WHERE id = ?", (template_id,)
            ).fetchone()
        assert updated is not None
        return _row_to_template(updated)


    def delete_template(self, template_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM publish_templates WHERE id = ?", (template_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Template not found: {template_id}")
            conn.execute("DELETE FROM publish_templates WHERE id = ?", (template_id,))
        return {"deleted": True, "id": template_id}


    def list_drafts(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT * FROM local_drafts ORDER BY is_autosave DESC, updated_at DESC"
        )
        return [_row_to_local_draft(r) for r in rows]


    def _snapshot_draft_version(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        reason: str = "save",
        max_versions: int = 20,
    ) -> None:
        conn.execute(
            """
            INSERT INTO local_draft_versions (id, draft_id, title, content_type, data_json, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _new_id("dfv"),
                row["id"],
                row["title"] or "",
                row["content_type"] or "video",
                row["data_json"] or "{}",
                reason,
                _utc_now(),
            ),
        )
        old_rows = conn.execute(
            """
            SELECT id FROM local_draft_versions
            WHERE draft_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT -1 OFFSET ?
            """,
            (row["id"], max_versions),
        ).fetchall()
        for old in old_rows:
            conn.execute("DELETE FROM local_draft_versions WHERE id = ?", (old["id"],))


    def save_draft(
        self,
        *,
        draft_id: str | None = None,
        title: str = "",
        content_type: str = "video",
        data: dict[str, Any],
        is_autosave: bool = False,
        promote_autosave: bool = False,
    ) -> dict[str, Any]:
        did = draft_id.strip() if draft_id and draft_id.strip() else (
            "autosave_current" if is_autosave else _new_id("dft")
        )
        now = _utc_now()
        payload_json = json.dumps(_stamp_json_v(data), ensure_ascii=False)
        clean_title = (title or "").strip()[:160]
        clean_ct = (content_type or "video").strip()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM local_drafts WHERE id = ?", (did,)
            ).fetchone()
            if (
                existing is not None
                and not is_autosave
                and not bool(existing["is_autosave"])
                and (
                    (existing["title"] or "") != clean_title
                    or (existing["data_json"] or "{}") != payload_json
                    or (existing["content_type"] or "video") != clean_ct
                )
            ):
                self._snapshot_draft_version(conn, existing, reason="save")
            created_at = existing["created_at"] if existing is not None else now
            conn.execute(
                """
                INSERT INTO local_drafts (id, title, content_type, data_json, is_autosave, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    content_type = excluded.content_type,
                    data_json = excluded.data_json,
                    is_autosave = excluded.is_autosave,
                    updated_at = excluded.updated_at
                """,
                (did, clean_title, clean_ct, payload_json, int(bool(is_autosave)), created_at, now),
            )
            if not is_autosave and promote_autosave and did != "autosave_current":
                conn.execute("DELETE FROM local_drafts WHERE id = 'autosave_current'")
            row = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (did,)).fetchone()
        assert row is not None
        return _row_to_local_draft(row)


    def list_draft_versions(self, draft_id: str) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            exists = conn.execute("SELECT id FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if exists is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            rows = conn.execute(
                """
                SELECT * FROM local_draft_versions
                WHERE draft_id = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (draft_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                data = json.loads(r["data_json"] or "{}")
                if not isinstance(data, dict):
                    data = {}
            except ValueError:
                data = {}
            ct = str(r["content_type"] or "video")
            account_count = len(data.get("selectedIds") or []) if isinstance(data.get("selectedIds"), list) else 0
            media_count = (
                len(data.get("noteImages") or [])
                if ct == "image_note" and isinstance(data.get("noteImages"), list)
                else (1 if data.get("videoPath") else 0)
            )
            body_text = (
                str(data.get("articleBody") or "")
                if ct == "article"
                else str(data.get("description") or "")
            )
            out.append(
                {
                    "id": r["id"],
                    "draft_id": r["draft_id"],
                    "title": r["title"] or "",
                    "content_type": ct,
                    "data": data,
                    "reason": r["reason"] or "save",
                    "summary": {
                        "account_count": account_count,
                        "media_count": media_count,
                        "char_count": len(body_text),
                    },
                    "created_at": r["created_at"],
                }
            )
        return out


    def restore_draft_version(self, draft_id: str, version_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            current = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if current is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            ver = conn.execute(
                "SELECT * FROM local_draft_versions WHERE id = ? AND draft_id = ?",
                (version_id, draft_id),
            ).fetchone()
            if ver is None:
                raise NotFoundError(f"Draft version not found: {version_id}")
            self._snapshot_draft_version(conn, current, reason="before_restore")
            now = _utc_now()
            conn.execute(
                """
                UPDATE local_drafts
                SET title = ?, content_type = ?, data_json = ?, is_autosave = 0, updated_at = ?
                WHERE id = ?
                """,
                (ver["title"], ver["content_type"], ver["data_json"], now, draft_id),
            )
            updated = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
        assert updated is not None
        return _row_to_local_draft(updated)


    def duplicate_draft(self, draft_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            new_id = _new_id("dft")
            now = _utc_now()
            base_title = (row["title"] or "未命名草稿").strip()
            copy_title = f"{base_title}（副本）"[:160]
            conn.execute(
                """
                INSERT INTO local_drafts (id, title, content_type, data_json, is_autosave, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (new_id, copy_title, row["content_type"], row["data_json"], now, now),
            )
            created = conn.execute("SELECT * FROM local_drafts WHERE id = ?", (new_id,)).fetchone()
        assert created is not None
        return _row_to_local_draft(created)


    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id FROM local_drafts WHERE id = ?", (draft_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Draft not found: {draft_id}")
            conn.execute("DELETE FROM local_drafts WHERE id = ?", (draft_id,))
        return {"deleted": True, "id": draft_id}


    @staticmethod
    def _validate_kv_key(key: str) -> str:
        clean = str(key or "").strip()
        if not _APP_KV_KEY_RE.fullmatch(clean):
            raise ValueError(f"Invalid kv key: {key!r}")
        return clean


    def get_kv(self, key: str) -> dict[str, Any] | None:
        clean_key = self._validate_kv_key(key)
        row = self.db.fetchone(
            "SELECT key, value_json, schema_version, updated_at FROM app_kv WHERE key = ?",
            (clean_key,),
        )
        if row is None:
            return None
        try:
            value = json.loads(row["value_json"] or "null")
        except ValueError:
            value = None
        return {
            "key": row["key"],
            "value": value,
            "schema_version": int(row["schema_version"] or 1),
            "updated_at": row["updated_at"],
        }


    def set_kv(self, key: str, value: Any, *, schema_version: int = 1) -> dict[str, Any]:
        clean_key = self._validate_kv_key(key)
        encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > _APP_KV_MAX_BYTES:
            raise ValueError(f"kv value exceeds maximum size ({_APP_KV_MAX_BYTES} bytes)")
        ver = max(1, int(schema_version or 1))
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_kv (key, value_json, schema_version, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    schema_version = excluded.schema_version,
                    updated_at = excluded.updated_at
                """,
                (clean_key, encoded, ver, now),
            )
        return {
            "key": clean_key,
            "value": value,
            "schema_version": ver,
            "updated_at": now,
        }


    def delete_kv(self, key: str) -> dict[str, Any]:
        clean_key = self._validate_kv_key(key)
        with self.db.transaction() as conn:
            cur = conn.execute("DELETE FROM app_kv WHERE key = ?", (clean_key,))
            deleted = bool(cur.rowcount and cur.rowcount > 0)
        return {"deleted": deleted, "key": clean_key}

