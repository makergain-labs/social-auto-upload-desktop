"""Control-plane service mixin: accounts."""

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


class AccountsServiceMixin:
    """Mixin providing accounts domain operations for ControlPlaneService."""

    def resolve_account_profile_dir(self, row: sqlite3.Row | dict[str, Any]) -> Path:
        """Resolve an account profile directory portably via `profile_key` with legacy fallback."""
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        raw_dir = str(row["profile_dir"] or "").strip() if "profile_dir" in keys else ""
        raw_key = str(row["profile_key"] or "").strip() if "profile_key" in keys and row["profile_key"] else ""
        root_resolved = self.profiles_dir.resolve()

        key_candidate: Path | None = None
        if raw_key and raw_key not in {".", ".."} and _SAFE_PROFILE_KEY_RE.fullmatch(raw_key):
            cand = (root_resolved / raw_key).resolve()
            if cand.parent == root_resolved:
                key_candidate = cand

        if raw_dir:
            try:
                stored_path = Path(raw_dir).expanduser()
                if stored_path.is_dir():
                    return stored_path
            except OSError:
                pass

        if key_candidate is not None and key_candidate.is_dir():
            return key_candidate

        if raw_dir:
            leaf = _extract_safe_profile_key(raw_dir)
            if leaf:
                leaf_cand = (root_resolved / leaf).resolve()
                if leaf_cand.parent == root_resolved and leaf_cand.is_dir():
                    return leaf_cand

        if key_candidate is not None:
            return key_candidate
        return Path(raw_dir).expanduser()


    def reconcile_moved_profiles(self) -> int:
        """Update stored `profile_dir`/`profile_key` when the data directory has moved across paths or machines."""
        now = _utc_now()
        updated = 0
        root_resolved = self.profiles_dir.resolve()
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT id, profile_dir, profile_key FROM accounts").fetchall()
            for row in rows:
                old_dir = str(row["profile_dir"] or "").strip()
                old_key = str(row["profile_key"] or "").strip()
                resolved = self.resolve_account_profile_dir(row)
                try:
                    resolved_abs = resolved.resolve()
                except OSError:
                    resolved_abs = resolved
                new_key = old_key
                if not new_key:
                    if resolved_abs.parent == root_resolved and _SAFE_PROFILE_KEY_RE.fullmatch(resolved_abs.name):
                        new_key = resolved_abs.name
                    else:
                        new_key = _extract_safe_profile_key(old_dir) or ""
                old_exists = False
                if old_dir:
                    try:
                        old_exists = Path(old_dir).expanduser().is_dir()
                    except OSError:
                        old_exists = False
                new_dir = str(resolved_abs) if (not old_exists and resolved_abs.is_dir()) else old_dir
                if new_dir != old_dir or (new_key and new_key != old_key):
                    conn.execute(
                        "UPDATE accounts SET profile_dir = ?, profile_key = ? WHERE id = ?",
                        (new_dir, new_key or None, row["id"]),
                    )
                    updated += 1
            if updated > 0:
                conn.execute(
                    """
                    INSERT INTO system_logs (ts, level, category, action, message, detail)
                    VALUES (?, 'info', 'system', 'reconcile_moved_profiles', ?, ?)
                    """,
                    (
                        now,
                        f"已自动修复 {updated} 个账号的相对 Profile 目录路径",
                        json.dumps({"updated_accounts": updated, "profiles_dir": str(root_resolved)}, ensure_ascii=False),
                    ),
                )
        return updated


    def _sync_primary_group_id(self, conn: sqlite3.Connection, account_id: str) -> None:
        first_row = conn.execute(
            """
            SELECT m.group_id
            FROM account_group_members m
            JOIN account_groups g ON g.id = m.group_id
            WHERE m.account_id = ?
            ORDER BY m.created_at ASC, m.group_id ASC
            LIMIT 1
            """,
            (account_id,),
        ).fetchone()
        primary = first_row["group_id"] if first_row is not None else None
        conn.execute(
            "UPDATE accounts SET group_id = ? WHERE id = ?",
            (primary, account_id),
        )


    def _enrich_groups(
        self, conn: sqlite3.Connection, group_rows: list[sqlite3.Row]
    ) -> list[dict[str, Any]]:
        if not group_rows:
            return []
        group_ids = [r["id"] for r in group_rows]
        placeholders = ",".join("?" for _ in group_ids)
        member_rows = conn.execute(
            f"""
            SELECT m.group_id, a.id, a.platform, a.display_name, a.health_status,
                   a.platform_nickname, a.platform_avatar_url
            FROM account_group_members m
            JOIN accounts a ON a.id = m.account_id
            WHERE m.group_id IN ({placeholders})
            ORDER BY a.created_at ASC, a.id ASC
            """,
            tuple(group_ids),
        ).fetchall()
        by_group: dict[str, list[dict[str, Any]]] = {}
        for mr in member_rows:
            keys = set(mr.keys())
            nick = mr["platform_nickname"] if "platform_nickname" in keys else None
            avatar_url = mr["platform_avatar_url"] if "platform_avatar_url" in keys else None
            resolved_name = _resolve_synced_display_name(
                str(mr["platform"]),
                mr["display_name"],
                None,
                nick,
            )
            by_group.setdefault(mr["group_id"], []).append(
                {
                    "id": mr["id"],
                    "platform": mr["platform"],
                    "display_name": resolved_name,
                    "health_status": mr["health_status"],
                    "platform_nickname": nick,
                    "platform_avatar_url": avatar_url,
                }
            )
        return [_row_to_account_group(r, accounts=by_group.get(r["id"], [])) for r in group_rows]


    def _enrich_accounts(
        self, conn: sqlite3.Connection, account_rows: list[sqlite3.Row]
    ) -> list[dict[str, Any]]:
        if not account_rows:
            return []
        account_ids = [r["id"] for r in account_rows]
        placeholders = ",".join("?" for _ in account_ids)
        member_rows = conn.execute(
            f"""
            SELECT m.account_id, g.id, g.name
            FROM account_group_members m
            JOIN account_groups g ON g.id = m.group_id
            WHERE m.account_id IN ({placeholders})
            ORDER BY g.created_at ASC, g.id ASC
            """,
            tuple(account_ids),
        ).fetchall()
        by_account: dict[str, list[dict[str, Any]]] = {}
        for mr in member_rows:
            by_account.setdefault(mr["account_id"], []).append(
                {"id": mr["id"], "name": mr["name"]}
            )
        # Detect duplicate platform_uid across accounts on the same platform.
        dup_map: dict[str, list[str]] = {}
        uid_pairs = [
            (str(r["id"]), str(r["platform"]).lower(), str(r["platform_uid"] or "").strip())
            for r in account_rows
            if "platform_uid" in set(r.keys())
        ]
        active_pairs = [(aid, plat, uid) for aid, plat, uid in uid_pairs if uid]
        if active_pairs:
            all_rows = conn.execute(
                "SELECT id, platform, display_name, platform_uid FROM accounts WHERE platform_uid IS NOT NULL AND platform_uid != ''"
            ).fetchall()
            for aid, plat, uid in active_pairs:
                dups = [
                    str(other["display_name"])
                    for other in all_rows
                    if other["id"] != aid
                    and str(other["platform"]).lower() == plat
                    and str(other["platform_uid"] or "").strip() == uid
                ]
                if dups:
                    dup_map[aid] = dups
        return [
            _row_to_account(
                r,
                groups=by_account.get(r["id"], []),
                duplicate_uid_account_names=dup_map.get(r["id"], []),
                resolved_profile_dir=str(self.resolve_account_profile_dir(r)),
            )
            for r in account_rows
        ]


    def _ensure_groups_exist(self, conn: sqlite3.Connection, group_ids: list[str]) -> None:
        for gid in group_ids:
            row = conn.execute("SELECT id FROM account_groups WHERE id = ?", (gid,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {gid}")


    def _ensure_accounts_exist(self, conn: sqlite3.Connection, account_ids: list[str]) -> None:
        for aid in account_ids:
            row = conn.execute("SELECT id FROM accounts WHERE id = ?", (aid,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {aid}")


    def create_account_group(
        self,
        name: str,
        *,
        default_tags: list[str] | None = None,
        default_ai_declaration: bool = False,
        excluded_platforms: list[str] | None = None,
        account_ids: list[str] | None = None,
        group_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Account group name must not be empty")
        gid = group_id or _new_id("grp")
        now = _utc_now()
        tags_json = json.dumps(default_tags or [], ensure_ascii=False)
        effective_excluded = (
            ["xiaohongshu"] if excluded_platforms is None else excluded_platforms
        )
        excl_json = json.dumps(
            [p.strip().lower() for p in effective_excluded if p.strip()],
            ensure_ascii=False,
        )
        deduped_accounts = _dedupe_ids(account_ids)
        with self.db.transaction() as conn:
            self._ensure_accounts_exist(conn, deduped_accounts)
            conn.execute(
                """
                INSERT INTO account_groups (
                    id, name, default_tags_json, default_ai_declaration,
                    excluded_platforms_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (gid, clean_name, tags_json, int(bool(default_ai_declaration)), excl_json, now),
            )
            for aid in deduped_accounts:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (gid, aid, now),
                )
                self._sync_primary_group_id(conn, aid)
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (gid,)).fetchone()
            assert row is not None
            return self._enrich_groups(conn, [row])[0]


    def update_account_group(
        self,
        group_id: str,
        *,
        name: str | None = None,
        default_tags: list[str] | None = None,
        default_ai_declaration: bool | None = None,
        excluded_platforms: list[str] | None = None,
    ) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            next_name = name.strip() if name is not None else row["name"]
            if not next_name:
                raise ValueError("Account group name must not be empty")
            next_tags = (
                json.dumps(default_tags, ensure_ascii=False)
                if default_tags is not None
                else row["default_tags_json"]
            )
            next_ai = (
                int(bool(default_ai_declaration))
                if default_ai_declaration is not None
                else row["default_ai_declaration"]
            )
            next_excl = (
                json.dumps(
                    [p.strip().lower() for p in excluded_platforms if p.strip()],
                    ensure_ascii=False,
                )
                if excluded_platforms is not None
                else row["excluded_platforms_json"]
            )
            conn.execute(
                """
                UPDATE account_groups
                SET name = ?, default_tags_json = ?, default_ai_declaration = ?,
                    excluded_platforms_json = ?
                WHERE id = ?
                """,
                (next_name, next_tags, next_ai, next_excl, group_id),
            )
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]


    def set_group_members(self, group_id: str, account_ids: list[str]) -> dict[str, Any]:
        deduped = _dedupe_ids(account_ids)
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            self._ensure_accounts_exist(conn, deduped)
            prev_rows = conn.execute(
                "SELECT account_id FROM account_group_members WHERE group_id = ?", (group_id,)
            ).fetchall()
            affected = {r["account_id"] for r in prev_rows} | set(deduped)
            conn.execute("DELETE FROM account_group_members WHERE group_id = ?", (group_id,))
            for aid in deduped:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (group_id, aid, now),
                )
            for aid in affected:
                self._sync_primary_group_id(conn, aid)
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]


    def add_group_member(self, group_id: str, account_id: str) -> dict[str, Any]:
        aid = account_id.strip()
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (aid,)).fetchone()
            if acc is None:
                raise NotFoundError(f"Account not found: {aid}")
            existing = conn.execute(
                "SELECT 1 FROM account_group_members WHERE group_id = ? AND account_id = ?",
                (group_id, aid),
            ).fetchone()
            if existing is not None:
                raise ValueError("该账号已在此分组中")
            conn.execute(
                """
                INSERT INTO account_group_members (group_id, account_id, created_at)
                VALUES (?, ?, ?)
                """,
                (group_id, aid, now),
            )
            self._sync_primary_group_id(conn, aid)
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]


    def remove_group_member(self, group_id: str, account_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            conn.execute(
                "DELETE FROM account_group_members WHERE group_id = ? AND account_id = ?",
                (group_id, account_id),
            )
            acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if acc is not None:
                self._sync_primary_group_id(conn, account_id)
            updated = conn.execute("SELECT * FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            assert updated is not None
            return self._enrich_groups(conn, [updated])[0]


    def delete_account_group(self, group_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id FROM account_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account group not found: {group_id}")
            member_rows = conn.execute(
                "SELECT account_id FROM account_group_members WHERE group_id = ?", (group_id,)
            ).fetchall()
            affected = [r["account_id"] for r in member_rows]
            conn.execute("DELETE FROM account_groups WHERE id = ?", (group_id,))
            for aid in affected:
                self._sync_primary_group_id(conn, aid)
        return {"deleted": True, "id": group_id}


    def list_account_groups(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM account_groups ORDER BY created_at ASC, id ASC").fetchall()
            return self._enrich_groups(conn, rows)


    def create_account(
        self,
        platform: str,
        display_name: str,
        *,
        group_id: str | None = None,
        group_ids: list[str] | None = None,
        account_id: str | None = None,
        proxy_url: str | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        clean_platform = platform.strip().lower()
        clean_name = display_name.strip()
        if not clean_platform:
            raise ValueError("platform must not be empty")
        if not clean_name:
            raise ValueError("display_name must not be empty")

        clean_proxy = normalize_proxy_url(proxy_url) if proxy_url is not None else None
        aid = account_id or _new_id("acc")
        validate_account_id(aid)
        profile_dir = create_unique_account_profile_dir(self.profiles_dir)
        now = _utc_now()
        if group_ids is not None:
            effective_group_ids = _dedupe_ids(group_ids)
        elif group_id is not None:
            effective_group_ids = _dedupe_ids([group_id])
        else:
            effective_group_ids = []
        primary_group_id = effective_group_ids[0] if effective_group_ids else None

        with self.db.transaction() as conn:
            self._ensure_groups_exist(conn, effective_group_ids)
            conn.execute(
                """
                INSERT INTO accounts (
                    id, platform, display_name, group_id, profile_dir, profile_key,
                    health_status, proxy_url, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'unknown', ?, ?, ?)
                """,
                (
                    aid,
                    clean_platform,
                    clean_name,
                    primary_group_id,
                    str(profile_dir),
                    profile_dir.name,
                    clean_proxy,
                    notes.strip(),
                    now,
                ),
            )
            for gid in effective_group_ids:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (gid, aid, now),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone()
            assert row is not None
            return self._enrich_accounts(conn, [row])[0]


    def update_account(
        self,
        account_id: str,
        *,
        display_name: str | None = None,
        group_id: str | None = None,
        update_group: bool = False,
        group_ids: list[str] | None = None,
        update_groups: bool = False,
        proxy_url: str | None = None,
        update_proxy: bool = False,
        notes: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            next_name = display_name.strip() if display_name is not None else row["display_name"]
            if not next_name:
                raise ValueError("display_name must not be empty")
            next_proxy = normalize_proxy_url(proxy_url) if update_proxy else row["proxy_url"]
            next_notes = notes.strip() if notes is not None else row["notes"]

            if update_groups:
                target_group_ids = _dedupe_ids(group_ids)
                self._ensure_groups_exist(conn, target_group_ids)
                conn.execute(
                    "DELETE FROM account_group_members WHERE account_id = ?", (account_id,)
                )
                for gid in target_group_ids:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (gid, account_id, now),
                    )
                next_group = target_group_ids[0] if target_group_ids else None
            elif update_group:
                if group_id is not None:
                    self._ensure_groups_exist(conn, [group_id])
                    conn.execute(
                        "DELETE FROM account_group_members WHERE account_id = ?", (account_id,)
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (group_id, account_id, now),
                    )
                    next_group = group_id
                else:
                    conn.execute(
                        "DELETE FROM account_group_members WHERE account_id = ?", (account_id,)
                    )
                    next_group = None
            else:
                next_group = row["group_id"]

            conn.execute(
                """
                UPDATE accounts
                SET display_name = ?, group_id = ?, proxy_url = ?, notes = ?
                WHERE id = ?
                """,
                (next_name, next_group, next_proxy, next_notes, account_id),
            )
            updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated is not None
            return self._enrich_accounts(conn, [updated])[0]


    def set_account_groups(self, account_id: str, group_ids: list[str]) -> dict[str, Any]:
        return self.update_account(account_id, group_ids=group_ids, update_groups=True)


    def get_account_proxy_raw(self, account_id: str) -> str | None:
        """Internal use only: fetch unmasked proxy URL to pass to sau_runner stdin."""
        row = self.db.fetchone("SELECT proxy_url FROM accounts WHERE id = ?", (account_id,))
        if row is None:
            raise NotFoundError(f"Account not found: {account_id}")
        return row["proxy_url"]


    def list_accounts(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM accounts ORDER BY created_at ASC, id ASC").fetchall()
            return self._enrich_accounts(conn, rows)


    def get_account(self, account_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            return self._enrich_accounts(conn, [row])[0]


    def update_account_health(
        self,
        account_id: str,
        health_status: str,
        *,
        mark_ok: bool = False,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Account not found: {account_id}")
            if mark_ok:
                conn.execute(
                    """
                    UPDATE accounts
                    SET health_status = ?, last_ok_at = ?, last_checked_at = ?
                    WHERE id = ?
                    """,
                    (health_status, now, now, account_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE accounts
                    SET health_status = ?, last_checked_at = ?
                    WHERE id = ?
                    """,
                    (health_status, now, account_id),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert row is not None
            return self._enrich_accounts(conn, [row])[0]


    def get_profile_dir_conflict(
        self,
        account_id: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[str]:
        """Return display names of other accounts sharing this account's physical profile dir."""
        def _query(c: sqlite3.Connection) -> list[str]:
            row = c.execute("SELECT id, profile_dir, profile_key FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                return []
            target_key = profile_dir_identity_key(self.resolve_account_profile_dir(row))
            others = c.execute(
                "SELECT id, display_name, profile_dir, profile_key FROM accounts WHERE id != ?",
                (account_id,),
            ).fetchall()
            conflicts: list[str] = []
            for other in others:
                if profile_dir_identity_key(self.resolve_account_profile_dir(other)) == target_key:
                    conflicts.append(str(other["display_name"] or other["id"]))
            return conflicts

        if conn is not None:
            return _query(conn)
        with self.db.read() as rconn:
            return _query(rconn)


    def assert_no_profile_dir_conflict(
        self,
        account_id: str,
        *,
        conn: sqlite3.Connection | None = None,
        action_label: str = "该操作",
    ) -> None:
        conflicts = self.get_profile_dir_conflict(account_id, conn=conn)
        if conflicts:
            names = "、".join(conflicts)
            raise ValueError(
                f"检测到该账号与「{names}」共用同一本地 Profile 目录，存在串号风险，"
                f"已阻止{action_label}；请先拆分目录或重建账号后再试"
            )


    def assert_account_not_quarantined(
        self,
        account_id: str,
        *,
        conn: sqlite3.Connection | None = None,
        action_label: str = "该操作",
    ) -> None:
        def _query(c: sqlite3.Connection) -> str | None:
            row = c.execute("SELECT health_status FROM accounts WHERE id = ?", (account_id,)).fetchone()
            return str(row["health_status"]) if row is not None else None

        status = _query(conn) if conn is not None else None
        if conn is None:
            with self.db.read() as rconn:
                status = _query(rconn)
        if status == "auth_required":
            raise ValueError(
                f"账号当前处于待核验/隔离状态（auth_required），已阻止{action_label}；"
                "请先完成重新登录并通过身份核验后再试"
            )


    def freeze_account_for_login(
        self,
        account_id: str,
        *,
        reason: str = "正在重新登录，待身份核验通过后恢复",
    ) -> tuple[dict[str, Any], list[str], str]:
        """Mark account auth_required, invalidate cached identity snapshot, and pause queued/validating jobs."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            profile_dir = self.resolve_account_profile_dir(row)
            snap_file = profile_dir / ".sau_verified_identity.json"
            if snap_file.is_file() or snap_file.is_symlink():
                try:
                    snap_file.unlink()
                except OSError:
                    pass
            job_rows = conn.execute(
                """
                SELECT id FROM publish_jobs
                WHERE account_id = ? AND status IN ('queued', 'validating') AND paused = 0
                """,
                (account_id,),
            ).fetchall()
            paused_ids = [str(r["id"]) for r in job_rows]
            conn.execute(
                "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                (now, account_id),
            )
            if paused_ids:
                placeholders = ",".join("?" for _ in paused_ids)
                conn.execute(
                    f"UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id IN ({placeholders})",
                    (now, *paused_ids),
                )
                for jid in paused_ids:
                    self._append_log(conn, jid, "warning", f"任务已自动暂停：{reason}", ts=now)
            updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated is not None
            account_out = self._enrich_accounts(conn, [updated])[0]
        return account_out, paused_ids, now


    def unpause_jobs_after_login_verified(
        self,
        account_id: str,
        job_ids: list[str],
        *,
        expected_updated_at: str | None = None,
    ) -> list[dict[str, Any]]:
        """Resume only the exact jobs paused by this login session if not manually paused later."""
        if not job_ids:
            return []
        now = _utc_now()
        resumed: list[dict[str, Any]] = []
        with self.db.transaction() as conn:
            if self.get_profile_dir_conflict(account_id, conn=conn):
                return []
            placeholders = ",".join("?" for _ in job_ids)
            if expected_updated_at:
                rows = conn.execute(
                    f"""
                    SELECT * FROM publish_jobs
                    WHERE account_id = ? AND id IN ({placeholders})
                      AND status = 'queued' AND paused = 1 AND updated_at = ?
                    """,
                    (account_id, *job_ids, expected_updated_at),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT * FROM publish_jobs
                    WHERE account_id = ? AND id IN ({placeholders}) AND status = 'queued' AND paused = 1
                    """,
                    (account_id, *job_ids),
                ).fetchall()
            for r in rows:
                jid = str(r["id"])
                conn.execute(
                    "UPDATE publish_jobs SET paused = 0, updated_at = ? WHERE id = ?",
                    (now, jid),
                )
                self._append_log(conn, jid, "info", "登录身份核验通过，任务已自动恢复排期", ts=now)
                fresh = self._fetch_job_row(conn, jid)
                resumed.append(_row_to_job(fresh))
        return resumed


    def verify_account_identity(
        self,
        account_id: str,
        *,
        platform_nickname: str | None = None,
        platform_uid: str | None = None,
        platform_avatar_url: str | None = None,
        source: str | None = None,
        allow_uid_change: bool = False,
    ) -> dict[str, Any]:
        """Extract local session identity metadata and persist optional user confirmations."""
        now = _utc_now()
        mismatch_error: str | None = None
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            profile_dir = self.resolve_account_profile_dir(row)
            extracted = _extract_identity_from_profile(str(row["platform"]), profile_dir)
            keys = set(row.keys())
            existing_uid = str(row["platform_uid"]).strip() if "platform_uid" in keys and row["platform_uid"] else ""
            existing_nick = row["platform_nickname"] if "platform_nickname" in keys else None
            existing_avatar = row["platform_avatar_url"] if "platform_avatar_url" in keys else None

            extracted_uid = str(extracted.get("platform_uid") or "").strip()
            manual_rebind = platform_uid is not None
            if not manual_rebind and not allow_uid_change and existing_uid and extracted_uid and extracted_uid != existing_uid:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                mismatch_error = (
                    f"检测到账号身份变化（原 UID {existing_uid} -> 新 UID {extracted_uid}），已暂停待发任务，请人工核验确认"
                )
            else:
                clean_uid: str | None = (
                    platform_uid.strip() if manual_rebind else (extracted_uid or existing_uid or None)
                )
                clean_nick = (
                    platform_nickname.strip()
                    if platform_nickname is not None
                    else (extracted["platform_nickname"] or existing_nick)
                )
                clean_avatar = (
                    platform_avatar_url.strip()
                    if platform_avatar_url is not None
                    else (extracted["platform_avatar_url"] or existing_avatar)
                )
                if clean_uid == "":
                    clean_uid = None
                if clean_nick == "":
                    clean_nick = None
                if clean_avatar == "":
                    clean_avatar = None

                if manual_rebind and existing_uid and clean_uid != existing_uid:
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                        (now, account_id),
                    )

                resolved_source = source or (
                    "manual"
                    if (platform_nickname is not None or platform_uid is not None)
                    else ("storage_state" if any(extracted.values()) else "none")
                )
                next_display_name = _resolve_synced_display_name(
                    str(row["platform"]),
                    row["display_name"],
                    existing_nick,
                    clean_nick,
                )
                conn.execute(
                    """
                    UPDATE accounts
                    SET display_name = ?,
                        platform_uid = ?,
                        platform_nickname = ?,
                        platform_avatar_url = ?,
                        identity_verified_at = ?,
                        identity_source = ?
                    WHERE id = ?
                    """,
                    (next_display_name, clean_uid, clean_nick, clean_avatar, now, resolved_source, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]

        if mismatch_error is not None:
            # Raised OUTSIDE transaction so quarantine health_status & paused=1 commit cleanly.
            raise ValueError(mismatch_error)

        if enriched.get("duplicate_uid_account_names"):
            msg = (
                f"警告：检测到与账号「{'、'.join(enriched['duplicate_uid_account_names'])}」"
                "共享相同平台 UID，可能重复登录了同一个号。"
            )
        elif clean_nick or clean_uid:
            msg = f"已核验身份：{clean_nick or '未知昵称'}" + (f"（UID: {clean_uid}）" if clean_uid else "")
        else:
            msg = "未从本地登录态中解析到昵称或 UID，可在此手动核对并备注。"
        return {"account": enriched, "extracted": extracted, "message": msg}


    def check_identity_change_and_apply(
        self,
        account_id: str,
        *,
        expected_previous_uid: str | None = None,
        require_uid_to_release_quarantine: bool = False,
        quarantine_on_failure: bool = True,
    ) -> dict[str, Any]:
        """Atomically verify live identity against bound/expected UID and update account health.

        With ``quarantine_on_failure=False`` an identity that could not be read is only
        reported, not stored. A different identity always pauses the account.
        """
        now = _utc_now()
        exp_prev = (expected_previous_uid or "").strip()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            profile_dir = self.resolve_account_profile_dir(row)
            extracted = _extract_identity_from_profile(str(row["platform"]), profile_dir)
            keys = set(row.keys())
            existing_uid = str(row["platform_uid"]).strip() if "platform_uid" in keys and row["platform_uid"] else ""
            existing_nick = row["platform_nickname"] if "platform_nickname" in keys else None
            existing_avatar = row["platform_avatar_url"] if "platform_avatar_url" in keys else None
            extracted_uid = str(extracted.get("platform_uid") or "").strip()

            # Check whether a concurrent manual rebind changed the account UID during login.
            if exp_prev and existing_uid != exp_prev:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]
                return {
                    "ok": False,
                    "identity_changed": True,
                    "identity_unverified": False,
                    "previous_uid": exp_prev,
                    "detected_uid": existing_uid,
                    "account": enriched,
                    "message": (
                        f"登录期间账号绑定 UID 已发生变化（原 UID {exp_prev} -> 当前 {existing_uid or '空'}），"
                        "已暂停待发任务，请人工核验确认"
                    ),
                }

            ref_uid = exp_prev or existing_uid
            if ref_uid and extracted_uid and extracted_uid != ref_uid:
                conn.execute(
                    "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                    (now, account_id),
                )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]
                return {
                    "ok": False,
                    "identity_changed": True,
                    "identity_unverified": False,
                    "previous_uid": ref_uid,
                    "detected_uid": extracted_uid,
                    "account": enriched,
                    "message": (
                        f"检测到账号身份变化（原 UID {ref_uid} -> 新 UID {extracted_uid}），"
                        "已暂停待发任务，请人工核验确认"
                    ),
                }
            was_quarantined = str(row["health_status"]) == "auth_required"
            if (ref_uid or (require_uid_to_release_quarantine and was_quarantined)) and not extracted_uid:
                if quarantine_on_failure:
                    conn.execute(
                        "UPDATE accounts SET health_status = 'auth_required', last_checked_at = ? WHERE id = ?",
                        (now, account_id),
                    )
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE account_id = ? AND status IN ('queued', 'validating')",
                        (now, account_id),
                    )
                updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                assert updated_row is not None
                enriched = self._enrich_accounts(conn, [updated_row])[0]
                return {
                    "ok": False,
                    "identity_changed": False,
                    "identity_unverified": True,
                    "previous_uid": ref_uid or None,
                    "detected_uid": None,
                    "account": enriched,
                    "message": (
                        f"未能从当前登录态核验出平台身份（原绑定 UID {ref_uid}），"
                        "已暂停待发任务以防串号，请重新登录核验"
                        if ref_uid
                        else "账号处于隔离状态且未能核验出可信平台 UID，暂不能解除隔离，请重新登录核验"
                    ),
                }

            clean_uid = extracted_uid or existing_uid or None
            clean_nick = extracted.get("platform_nickname") or existing_nick
            clean_avatar = extracted.get("platform_avatar_url") or existing_avatar
            next_display_name = _resolve_synced_display_name(
                str(row["platform"]),
                row["display_name"],
                existing_nick,
                clean_nick,
            )
            resolved_source = "storage_state" if any(extracted.values()) else "none"
            conn.execute(
                """
                UPDATE accounts
                SET display_name = ?,
                    health_status = 'ok',
                    last_ok_at = ?,
                    last_checked_at = ?,
                    platform_uid = ?,
                    platform_nickname = ?,
                    platform_avatar_url = ?,
                    identity_verified_at = ?,
                    identity_source = ?
                WHERE id = ?
                """,
                (next_display_name, now, now, clean_uid, clean_nick, clean_avatar, now, resolved_source, account_id),
            )
            updated_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated_row is not None
            enriched = self._enrich_accounts(conn, [updated_row])[0]
        return {"ok": True, "identity_changed": False, "identity_unverified": False, "account": enriched}


    def sync_placeholder_display_names(self) -> int:
        """Backfill accounts with generic placeholder names using their verified platform_nickname."""
        updated = 0
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, platform, display_name, platform_nickname
                FROM accounts
                WHERE platform_nickname IS NOT NULL AND TRIM(platform_nickname) != ''
                """
            ).fetchall()
            for r in rows:
                cur_name = str(r["display_name"] or "").strip()
                next_name = _resolve_synced_display_name(
                    str(r["platform"]),
                    cur_name,
                    None,
                    r["platform_nickname"],
                )
                if next_name and next_name != cur_name:
                    conn.execute(
                        "UPDATE accounts SET display_name = ? WHERE id = ?",
                        (next_name, r["id"]),
                    )
                    updated += 1
        return updated


    def audit_profile_dir_conflicts(self) -> list[dict[str, Any]]:
        """Detect legacy accounts sharing the same physical profile directory and pause them."""
        now = _utc_now()
        conflicts: list[dict[str, Any]] = []
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT id, platform, display_name, profile_dir, profile_key FROM accounts").fetchall()
            grouped: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                key = profile_dir_identity_key(self.resolve_account_profile_dir(row))
                grouped.setdefault(key, []).append(row)
            for key, items in grouped.items():
                if len(items) < 2:
                    continue
                ids = [str(r["id"]) for r in items]
                names = [str(r["display_name"]) for r in items]
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"""
                    UPDATE accounts
                    SET health_status = 'auth_required', last_checked_at = ?
                    WHERE id IN ({placeholders})
                    """,
                    (now, *ids),
                )
                conn.execute(
                    f"""
                    UPDATE publish_jobs
                    SET paused = 1, updated_at = ?
                    WHERE account_id IN ({placeholders}) AND status IN ('queued', 'validating')
                    """,
                    (now, *ids),
                )
                msg = (
                    f"检测到多个账号共用同一本地 Profile 目录（{'、'.join(names)}），"
                    "已暂停相关自动发布任务，请重新核验或重建账号"
                )
                conn.execute(
                    """
                    INSERT INTO system_logs (
                        ts, level, category, action, platform, account_id, error_code, message, detail
                    )
                    VALUES (?, 'error', 'account_isolation', 'audit_profile_dir_conflicts', ?, ?, 'platform_risk', ?, ?)
                    """,
                    (
                        now,
                        str(items[0]["platform"]),
                        ids[0],
                        msg,
                        json.dumps({"profile_key": key, "account_ids": ids, "display_names": names}, ensure_ascii=False),
                    ),
                )
                conflicts.append({"profile_key": key, "account_ids": ids, "display_names": names})
        return conflicts


    @staticmethod
    def _clean_profile_session_artifacts(profile_dir: Path) -> tuple[list[str], list[str]]:
        """Remove credentials, QR images, temp login scripts/dirs, and browser_profile."""
        removed_files: list[str] = []
        failed_removals: list[str] = []
        if not profile_dir.is_dir():
            return removed_files, failed_removals
        for fname in (
            "storage_state.json",
            "biliup_cookies.json",
            "x_credentials.json",
            "youtube_api_credentials.json",
            "threads_api_credentials.json",
            ".sau_verified_identity.json",
            ".sau_window_login_confirmed",
            "qrcode.png",
            "storage_state_verification_qr.png",
            ".biliup_login.command",
            ".biliup_login.log",
        ):
            target = profile_dir / fname
            if target.is_file() or target.is_symlink():
                try:
                    target.unlink()
                except OSError:
                    pass
                if target.exists() or target.is_symlink():
                    failed_removals.append(fname)
                else:
                    removed_files.append(fname)
        for child in list(profile_dir.iterdir()):
            if child.name.startswith((".bili_login_", ".x_cred_cand_", ".yt_cred_cand_", ".threads_cred_cand_", "wechat_results")) and child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                if child.exists():
                    failed_removals.append(child.name)
                else:
                    removed_files.append(child.name)
            elif (
                child.name.endswith("_login_qrcode.png")
                or ("login_qrcode" in child.name and child.suffix.lower() == ".png")
                or child.name.endswith(("_verification_qr.png", ".submitted.png", ".error.png"))
                or (
                    child.name.startswith((
                        ".x_credentials.",
                        ".youtube_api_credentials.",
                        ".threads_api_credentials.",
                        ".storage_state.",
                        ".sau_verified_identity.",
                        ".biliup_cookies.",
                    ))
                    and child.name.endswith(".tmp")
                )
            ):
                try:
                    child.unlink()
                except OSError:
                    pass
                if child.exists():
                    failed_removals.append(child.name)
                else:
                    removed_files.append(child.name)
        browser_profile_dir = profile_dir / "browser_profile"
        if browser_profile_dir.is_dir():
            shutil.rmtree(browser_profile_dir, ignore_errors=True)
            if browser_profile_dir.exists():
                failed_removals.append("browser_profile")
            else:
                removed_files.append("browser_profile")
        return removed_files, failed_removals


    def clear_account_session(self, account_id: str) -> dict[str, Any]:
        """Delete local cookie/session files while preserving the account and its publish history."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            self.assert_no_profile_dir_conflict(account_id, conn=conn, action_label="清除登录态")
            profile_dir = self.resolve_account_profile_dir(row)
            removed_files, failed_removals = self._clean_profile_session_artifacts(profile_dir)
            if failed_removals:
                raise RuntimeError(
                    f"部分登录态文件清除失败（可能仍被浏览器占用）：{', '.join(failed_removals)}"
                )
            conn.execute(
                """
                UPDATE accounts
                SET health_status = 'unknown', last_ok_at = NULL, last_checked_at = ?
                WHERE id = ?
                """,
                (now, account_id),
            )
            updated = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert updated is not None
            account_out = self._enrich_accounts(conn, [updated])[0]
        return {
            "account": account_out,
            "removed_files": removed_files,
            "message": "已清除本机登录态，历史投稿记录已保留" if removed_files else "该账号当前无本机登录态文件，状态已重置为待登录",
        }


    def delete_account(self, account_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Account not found: {account_id}")
            job_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM publish_jobs WHERE account_id = ?", (account_id,)
            ).fetchone()
            if job_count_row and int(job_count_row["cnt"]) > 0:
                raise ValueError(
                    f"Account '{account_id}' has existing publish jobs and cannot be deleted"
                )
            target_dir = self.resolve_account_profile_dir(row)
            target_key = profile_dir_identity_key(target_dir)
            other_rows = conn.execute(
                "SELECT profile_dir, profile_key FROM accounts WHERE id != ?", (account_id,)
            ).fetchall()
            is_shared = any(profile_dir_identity_key(self.resolve_account_profile_dir(r)) == target_key for r in other_rows)
            if not is_shared and target_dir.is_dir():
                _removed, failed = self._clean_profile_session_artifacts(target_dir)
                if failed:
                    raise RuntimeError(
                        f"账号凭证或浏览器目录删除失败（可能仍被占用）：{', '.join(failed)}"
                    )
            conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        if not is_shared and target_dir.is_dir():
            try:
                root_resolved = self.profiles_dir.resolve()
                target_resolved = target_dir.resolve()
                if target_resolved.parent == root_resolved:
                    shutil.rmtree(target_resolved, ignore_errors=True)
                    if target_resolved.exists():
                        logging.getLogger(__name__).warning(
                            "Failed to completely remove deleted account directory: %s", target_resolved
                        )
            except OSError:
                pass
        return {"deleted": True, "id": account_id}

