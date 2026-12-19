"""Control plane service coordinating SQLite WAL, state machine, and account profiles."""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sau_desktop import __version__
from sau_desktop.browser import ensure_account_profile_dir
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.logging_store import default_retention_days
from sau_desktop.policies import (
    get_platform_policy,
    mask_proxy_url,
    normalize_proxy_url,
    validate_publish_payload,
)
from sau_desktop.state_machine import (
    CANCELLABLE_STATUSES,
    DuplicateJobError,
    ErrorCode,
    InvalidTransitionError,
    JobStatus,
    NotFoundError,
    compute_idempotency_key,
    validate_transition,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _dedupe_ids(raw_ids: list[str] | None) -> list[str]:
    if not raw_ids:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in raw_ids:
        clean = str(item).strip()
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def _row_to_account_group(
    row: sqlite3.Row,
    *,
    accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    excluded_raw = row["excluded_platforms_json"] if "excluded_platforms_json" in row.keys() else "[]"
    members = accounts or []
    return {
        "id": row["id"],
        "name": row["name"],
        "default_tags": json.loads(row["default_tags_json"]),
        "default_ai_declaration": bool(row["default_ai_declaration"]),
        "excluded_platforms": json.loads(excluded_raw or "[]"),
        "account_ids": [m["id"] for m in members],
        "accounts": members,
        "created_at": row["created_at"],
    }


def _row_to_account(
    row: sqlite3.Row,
    *,
    groups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw_proxy = row["proxy_url"] if "proxy_url" in row.keys() else None
    notes = row["notes"] if "notes" in row.keys() else ""
    joined = groups or []
    return {
        "id": row["id"],
        "platform": row["platform"],
        "display_name": row["display_name"],
        "group_id": row["group_id"],
        "group_ids": [g["id"] for g in joined],
        "groups": joined,
        "profile_dir": row["profile_dir"],
        "health_status": row["health_status"],
        "has_proxy": bool(raw_proxy),
        "proxy_url_masked": mask_proxy_url(raw_proxy),
        "notes": notes or "",
        "last_ok_at": row["last_ok_at"],
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"],
    }


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "batch_id": row["batch_id"],
        "account_id": row["account_id"],
        "platform": row["platform"],
        "payload": json.loads(row["payload_json"]),
        "status": row["status"],
        "idempotency_key": row["idempotency_key"],
        "work_id": row["work_id"],
        "work_url": row["work_url"],
        "error_code": row["error_code"],
        "error_detail": row["error_detail"],
        "clicked_publish": bool(row["clicked_publish"]),
        "lease_until": row["lease_until"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_batch(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title_hint": row["title_hint"],
        "video_path": row["video_path"],
        "video_sha256": row["video_sha256"],
        "cover_map": json.loads(row["cover_map_json"]),
        "scheduled_at": row["scheduled_at"],
        "ai_declaration": bool(row["ai_declaration"]),
        "created_at": row["created_at"],
    }


def _row_to_log(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "job_id": row["job_id"],
        "ts": row["ts"],
        "level": row["level"],
        "message": row["message"],
    }


def _row_to_ai_provider(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "base_url": row["base_url"],
        "model": row["model"],
        "keychain_ref": row["keychain_ref"],
        "enabled": bool(row["enabled"]),
    }


class ControlPlaneService:
    """Single source of truth for accounts, batches, jobs, logs, and recovery."""

    def __init__(self, db: Database, profiles_dir: Path) -> None:
        self.db = db
        self.profiles_dir = Path(profiles_dir)

    def _append_log(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        level: str,
        message: str,
        ts: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
            (job_id, ts or _utc_now(), level, message),
        )

    def _fetch_job_row(self, conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return row

    # ------------------------------------------------------------------
    # Crash recovery
    # ------------------------------------------------------------------
    def recover_stale_jobs(self) -> dict[str, int]:
        """Recover orphaned running/waiting_human jobs on daemon startup.

        - All `running` jobs become `unknown` (never blindly queued or failed).
        - `waiting_human` jobs become `unknown` if clicked_publish=1, else `failed(auth_required)`.
        """
        now = _utc_now()
        running_to_unknown = 0
        waiting_human_to_unknown = 0
        waiting_human_to_failed = 0

        with self.db.transaction() as conn:
            running_rows = conn.execute(
                "SELECT id FROM publish_jobs WHERE status = ?",
                (JobStatus.RUNNING.value,),
            ).fetchall()
            for row in running_rows:
                job_id = row["id"]
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        lease_until = NULL,
                        error_detail = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.UNKNOWN.value,
                        "Daemon restarted while job was running; manual verification required before retrying",
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    "Recovered stale running job as unknown after daemon restart",
                    ts=now,
                )
                running_to_unknown += 1

            waiting_rows = conn.execute(
                "SELECT id, clicked_publish FROM publish_jobs WHERE status = ?",
                (JobStatus.WAITING_HUMAN.value,),
            ).fetchall()
            for row in waiting_rows:
                job_id = row["id"]
                if row["clicked_publish"]:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            lease_until = NULL,
                            error_detail = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.UNKNOWN.value,
                            "Daemon restarted while waiting for human verification after commit point; manual verification required",
                            now,
                            job_id,
                        ),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        "Recovered stale waiting_human job (post-commit) as unknown after daemon restart",
                        ts=now,
                    )
                    waiting_human_to_unknown += 1
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = ?,
                            error_detail = ?,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            ErrorCode.AUTH_REQUIRED.value,
                            "Daemon restarted while waiting for human verification",
                            now,
                            job_id,
                        ),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        "Recovered stale waiting_human job (pre-commit) as failed:auth_required after daemon restart",
                        ts=now,
                    )
                    waiting_human_to_failed += 1

        return {
            "running_to_unknown": running_to_unknown,
            "waiting_human_to_unknown": waiting_human_to_unknown,
            "waiting_human_to_failed": waiting_human_to_failed,
        }

    # ------------------------------------------------------------------
    # Account groups & accounts (many-to-many with legacy group_id sync)
    # ------------------------------------------------------------------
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
            SELECT m.group_id, a.id, a.platform, a.display_name, a.health_status
            FROM account_group_members m
            JOIN accounts a ON a.id = m.account_id
            WHERE m.group_id IN ({placeholders})
            ORDER BY a.created_at ASC, a.id ASC
            """,
            tuple(group_ids),
        ).fetchall()
        by_group: dict[str, list[dict[str, Any]]] = {}
        for mr in member_rows:
            by_group.setdefault(mr["group_id"], []).append(
                {
                    "id": mr["id"],
                    "platform": mr["platform"],
                    "display_name": mr["display_name"],
                    "health_status": mr["health_status"],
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
        return [_row_to_account(r, groups=by_account.get(r["id"], [])) for r in account_rows]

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
        profile_dir = ensure_account_profile_dir(self.profiles_dir, aid)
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
                    id, platform, display_name, group_id, profile_dir,
                    health_status, proxy_url, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'unknown', ?, ?, ?)
                """,
                (
                    aid,
                    clean_platform,
                    clean_name,
                    primary_group_id,
                    str(profile_dir),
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
            conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        return {"deleted": True, "id": account_id}

    def list_batches(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            batch_rows = conn.execute(
                "SELECT * FROM publish_batches ORDER BY created_at DESC, id DESC"
            ).fetchall()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs ORDER BY created_at ASC, id ASC"
            ).fetchall()
        jobs_by_batch: dict[str, list[dict[str, Any]]] = {}
        for jrow in job_rows:
            job = _row_to_job(jrow)
            jobs_by_batch.setdefault(job["batch_id"], []).append(job)
        results: list[dict[str, Any]] = []
        for brow in batch_rows:
            item = _row_to_batch(brow)
            item["jobs"] = jobs_by_batch.get(item["id"], [])
            results.append(item)
        return results

    def append_job_log(self, job_id: str, level: str, message: str) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            self._fetch_job_row(conn, job_id)
            cur = conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
                (job_id, now, level, message),
            )
            row = conn.execute("SELECT * FROM job_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
        assert row is not None
        return _row_to_log(row)

    def build_diagnostic_bundle(self, job_id: str) -> dict[str, Any]:
        """Export a sanitized diagnostic bundle stripping tokens, cookies, and home paths."""
        home_str = str(Path.home())

        def _redact(value: str | None) -> str | None:
            if value is None:
                return None
            out = value.replace(home_str, "<USER_HOME>")
            out = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer <REDACTED>", out, flags=re.IGNORECASE)
            out = re.sub(
                r"(token|cookie|api[_-]?key|secret|password|keychain_ref)\s*[:=]\s*['\"]?[^\s,'\";}]+",
                r"\1=<REDACTED>",
                out,
                flags=re.IGNORECASE,
            )
            return out

        job = self.get_job(job_id)
        logs = self.get_job_logs(job_id)
        return {
            "adapter_version": __version__,
            "exported_at": _utc_now(),
            "job": {
                "id": job["id"],
                "batch_id": job["batch_id"],
                "platform": job["platform"],
                "status": job["status"],
                "error_code": job["error_code"],
                "error_detail": _redact(job["error_detail"]),
                "clicked_publish": job["clicked_publish"],
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
            },
            "logs": [
                {
                    "ts": entry["ts"],
                    "level": entry["level"],
                    "message": _redact(entry["message"]) or "",
                }
                for entry in logs
            ],
        }

    # ------------------------------------------------------------------
    # Batches & jobs
    # ------------------------------------------------------------------
    def create_batch_with_jobs(
        self,
        *,
        title_hint: str = "",
        video_path: str,
        video_sha256: str,
        jobs_spec: list[dict[str, Any]],
        cover_map: dict[str, str] | None = None,
        scheduled_at: str | None = None,
        ai_declaration: bool = False,
        allow_high_risk_auto_publish: bool = False,
        initial_status: JobStatus = JobStatus.QUEUED,
    ) -> dict[str, Any]:
        if initial_status not in (JobStatus.DRAFT, JobStatus.VALIDATING, JobStatus.QUEUED):
            raise ValueError(
                f"initial_status must be draft, validating, or queued, got '{initial_status.value}'"
            )
        if not video_path.strip():
            raise ValueError("video_path must not be empty")
        if not video_sha256.strip():
            raise ValueError("video_sha256 must not be empty")
        if not jobs_spec:
            raise ValueError("jobs_spec must contain at least one job")

        batch_id = _new_id("bat")
        now = _utc_now()
        seen_keys_in_batch: set[str] = set()

        with self.db.transaction() as conn:
            prepared_jobs: list[tuple[str, str, str, str, str]] = []
            for spec in jobs_spec:
                account_id = str(spec["account_id"]).strip()
                raw_plat = spec.get("platform")
                platform = str(raw_plat).strip().lower() if raw_plat else ""
                payload = spec.get("payload") or {}
                if not isinstance(payload, dict):
                    raise ValueError("job payload must be a JSON object")

                acc_row = conn.execute(
                    "SELECT id, platform FROM accounts WHERE id = ?", (account_id,)
                ).fetchone()
                if acc_row is None:
                    raise NotFoundError(f"Account not found: {account_id}")
                if not platform:
                    platform = str(acc_row["platform"]).lower()

                policy = get_platform_policy(platform)
                is_dry_run = bool(payload.get("dry_run", False))
                is_unlocked = bool(allow_high_risk_auto_publish or payload.get("allow_high_risk_auto_publish", False))
                if not policy.auto_publish_enabled and not is_dry_run and not is_unlocked:
                    raise ValueError(
                        f"{policy.label}默认禁止自动发布以保护主号防风控；"
                        "请使用 dry_run 演练模式或显式设置 allow_high_risk_auto_publish=true"
                    )

                idem_key = compute_idempotency_key(video_sha256, account_id, platform, payload)
                if idem_key in seen_keys_in_batch:
                    raise DuplicateJobError(
                        existing_job_id="(within same batch)",
                        existing_status=initial_status.value,
                        idempotency_key=idem_key,
                    )
                existing = conn.execute(
                    """
                    SELECT id, status FROM publish_jobs
                    WHERE idempotency_key = ? AND status NOT IN ('failed', 'cancelled')
                    LIMIT 1
                    """,
                    (idem_key,),
                ).fetchone()
                if existing is not None:
                    raise DuplicateJobError(
                        existing_job_id=existing["id"],
                        existing_status=existing["status"],
                        idempotency_key=idem_key,
                    )
                seen_keys_in_batch.add(idem_key)
                job_id = _new_id("job")
                payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
                prepared_jobs.append((job_id, account_id, platform, payload_json, idem_key))

            conn.execute(
                """
                INSERT INTO publish_batches (
                    id, title_hint, video_path, video_sha256, cover_map_json,
                    scheduled_at, ai_declaration, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    title_hint,
                    video_path,
                    video_sha256,
                    json.dumps(cover_map or {}, ensure_ascii=False),
                    scheduled_at,
                    int(bool(ai_declaration)),
                    now,
                ),
            )

            for job_id, account_id, platform, payload_json, idem_key in prepared_jobs:
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, payload_json, status,
                        idempotency_key, clicked_publish, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        job_id,
                        batch_id,
                        account_id,
                        platform,
                        payload_json,
                        initial_status.value,
                        idem_key,
                        now,
                        now,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    f"Job created with status '{initial_status.value}'",
                    ts=now,
                )

            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

        assert batch_row is not None
        result = _row_to_batch(batch_row)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()
        result = _row_to_batch(batch_row)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result

    def get_job(self, job_id: str) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM publish_jobs WHERE id = ?", (job_id,))
        if row is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return _row_to_job(row)

    def list_jobs(
        self,
        *,
        batch_id: str | None = None,
        status: JobStatus | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if batch_id is not None:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        sql = "SELECT * FROM publish_jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at ASC, id ASC"
        rows = self.db.fetchall(sql, tuple(params))
        return [_row_to_job(r) for r in rows]

    def get_job_logs(self, job_id: str) -> list[dict[str, Any]]:
        self.get_job(job_id)  # Ensure job exists
        rows = self.db.fetchall(
            "SELECT * FROM job_logs WHERE job_id = ? ORDER BY id ASC", (job_id,)
        )
        return [_row_to_log(r) for r in rows]

    # ------------------------------------------------------------------
    # State machine transitions
    # ------------------------------------------------------------------
    def transition_job(
        self,
        job_id: str,
        target_status: JobStatus,
        *,
        error_code: ErrorCode | None = None,
        error_detail: str | None = None,
        work_id: str | None = None,
        work_url: str | None = None,
        lease_until: str | None = None,
        log_level: str = "info",
        log_message: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            clicked_publish = bool(row["clicked_publish"])
            validate_transition(
                current,
                target_status,
                clicked_publish=clicked_publish,
            )

            next_lease = lease_until if target_status in (JobStatus.RUNNING, JobStatus.WAITING_HUMAN) else None
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?,
                    error_code = COALESCE(?, error_code),
                    error_detail = COALESCE(?, error_detail),
                    work_id = COALESCE(?, work_id),
                    work_url = COALESCE(?, work_url),
                    lease_until = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    target_status.value,
                    error_code.value if error_code is not None else None,
                    error_detail,
                    work_id,
                    work_url,
                    next_lease,
                    now,
                    job_id,
                ),
            )
            self._append_log(
                conn,
                job_id,
                log_level,
                log_message or f"Status transitioned '{current.value}' -> '{target_status.value}'",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def mark_commit_point(
        self,
        job_id: str,
        message: str = "即将点击发布按钮",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.RUNNING:
                raise InvalidTransitionError(
                    f"Cannot mark commit_point while job status is '{row['status']}'"
                )
            conn.execute(
                "UPDATE publish_jobs SET clicked_publish = 1, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", f"commit_point: {message}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def enter_waiting_human(
        self,
        job_id: str,
        reason: str,
        message: str,
    ) -> dict[str, Any]:
        return self.transition_job(
            job_id,
            JobStatus.WAITING_HUMAN,
            log_level="warning",
            log_message=f"waiting_human ({reason}): {message}",
        )

    def resume_from_waiting_human(
        self,
        job_id: str,
        *,
        lease_until: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.WAITING_HUMAN:
                raise InvalidTransitionError(
                    f"Only waiting_human jobs can resume, got '{current.value}'"
                )
            validate_transition(current, JobStatus.RUNNING, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, lease_until, now, job_id),
            )
            self._append_log(conn, job_id, "info", "Resumed from waiting_human -> running", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def timeout_waiting_human(
        self,
        job_id: str,
        detail: str = "Human verification timed out",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.WAITING_HUMAN:
                raise InvalidTransitionError(
                    f"Only waiting_human jobs can time out, got '{current.value}'"
                )
            if row["clicked_publish"]:
                target = JobStatus.UNKNOWN
                err_code = None
                msg = f"waiting_human timed out after commit point -> unknown: {detail}"
            else:
                target = JobStatus.FAILED
                err_code = ErrorCode.AUTH_REQUIRED.value
                msg = f"waiting_human timed out -> failed:auth_required: {detail}"
            validate_transition(current, target, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_code = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (target.value, err_code, detail, now, job_id),
            )
            self._append_log(conn, job_id, "warning", msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def handle_runner_crash(
        self,
        job_id: str,
        detail: str,
        *,
        error_code: ErrorCode = ErrorCode.ENGINE_BUG,
        ambiguous: bool = False,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.RUNNING:
                raise InvalidTransitionError(
                    f"handle_runner_crash only applies to running jobs, got '{current.value}'"
                )
            if row["clicked_publish"] or ambiguous:
                target = JobStatus.UNKNOWN
                err_code_val = error_code.value if not row["clicked_publish"] else None
                msg = f"Runner crashed/disconnected -> unknown: {detail}"
            else:
                target = JobStatus.FAILED
                err_code_val = error_code.value
                msg = f"Runner crashed before commit point -> failed:{err_code_val}: {detail}"
            validate_transition(current, target, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_code = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (target.value, err_code_val, detail, now, job_id),
            )
            self._append_log(conn, job_id, "error", msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def resolve_unknown_job(
        self,
        job_id: str,
        resolution: JobStatus,
        *,
        work_id: str | None = None,
        work_url: str | None = None,
        error_code: ErrorCode | None = None,
        error_detail: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            validate_transition(
                current,
                resolution,
                manual_resolution=True,
                clicked_publish=bool(row["clicked_publish"]),
            )
            if resolution is JobStatus.FAILED:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = ?,
                        error_detail = ?,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.FAILED.value,
                        error_code.value if error_code is not None else None,
                        error_detail or note or "Manually marked failed after verification",
                        now,
                        job_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        work_id = COALESCE(?, work_id),
                        work_url = COALESCE(?, work_url),
                        error_code = NULL,
                        error_detail = NULL,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.SUCCESS.value, work_id, work_url, now, job_id),
                )
            suffix = f" ({note})" if note else ""
            self._append_log(
                conn,
                job_id,
                "info",
                f"Manually resolved unknown -> '{resolution.value}'{suffix}",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def cancel_job(self, job_id: str, reason: str = "Cancelled by user") -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current not in CANCELLABLE_STATUSES:
                raise InvalidTransitionError(
                    f"Job in status '{current.value}' cannot be cancelled"
                )
            validate_transition(
                current,
                JobStatus.CANCELLED,
                clicked_publish=bool(row["clicked_publish"]),
            )
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.CANCELLED.value, reason, now, job_id),
            )
            self._append_log(conn, job_id, "info", f"Job cancelled: {reason}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def retry_job(self, job_id: str) -> dict[str, Any]:
        """Explicitly requeue a failed job. Never retries unknown/success/other states."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            validate_transition(
                current,
                JobStatus.QUEUED,
                allow_retry=True,
                clicked_publish=bool(row["clicked_publish"]),
            )
            conflict = conn.execute(
                """
                SELECT id, status FROM publish_jobs
                WHERE idempotency_key = ?
                  AND id != ?
                  AND status NOT IN ('failed', 'cancelled')
                LIMIT 1
                """,
                (row["idempotency_key"], job_id),
            ).fetchone()
            if conflict is not None:
                raise DuplicateJobError(
                    existing_job_id=conflict["id"],
                    existing_status=conflict["status"],
                    idempotency_key=row["idempotency_key"],
                )
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?,
                    error_code = NULL,
                    error_detail = NULL,
                    clicked_publish = 0,
                    lease_until = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.QUEUED.value, now, job_id),
            )
            self._append_log(conn, job_id, "info", "Job explicitly retried: failed -> queued", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)

    def retry_failed_in_batch(self, batch_id: str) -> dict[str, Any]:
        """Retry ONLY failed jobs in a batch; explicitly skip success, unknown, and all others."""
        now = _utc_now()
        retried_job_ids: list[str] = []
        skipped: list[dict[str, str]] = []

        with self.db.transaction() as conn:
            batch_row = conn.execute(
                "SELECT id FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")

            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

            for row in job_rows:
                job_id = row["id"]
                status = JobStatus(row["status"])
                if status is not JobStatus.FAILED:
                    reason = (
                        "unknown status requires manual verification; never auto-retried"
                        if status is JobStatus.UNKNOWN
                        else f"status is '{status.value}', only 'failed' jobs are retried"
                    )
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": reason}
                    )
                    continue

                conflict = conn.execute(
                    """
                    SELECT id, status FROM publish_jobs
                    WHERE idempotency_key = ?
                      AND id != ?
                      AND status NOT IN ('failed', 'cancelled')
                    LIMIT 1
                    """,
                    (row["idempotency_key"], job_id),
                ).fetchone()
                if conflict is not None:
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": (
                                f"active duplicate job {conflict['id']} exists "
                                f"with status '{conflict['status']}'"
                            ),
                        }
                    )
                    continue

                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.QUEUED.value, now, job_id),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    "Job retried via batch retry-failed: failed -> queued",
                    ts=now,
                )
                retried_job_ids.append(job_id)

        return {"batch_id": batch_id, "retried_job_ids": retried_job_ids, "skipped": skipped}

    # ------------------------------------------------------------------
    # AI providers (stores keychain_ref only — never raw API keys)
    # ------------------------------------------------------------------
    def upsert_ai_provider(
        self,
        *,
        provider_id: str | None = None,
        name: str,
        kind: str,
        base_url: str = "",
        model: str = "",
        keychain_ref: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        pid = provider_id or _new_id("aip")
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_providers (id, name, kind, base_url, model, keychain_ref, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    kind = excluded.kind,
                    base_url = excluded.base_url,
                    model = excluded.model,
                    keychain_ref = excluded.keychain_ref,
                    enabled = excluded.enabled
                """,
                (pid, name, kind, base_url, model, keychain_ref, int(bool(enabled))),
            )
            row = conn.execute("SELECT * FROM ai_providers WHERE id = ?", (pid,)).fetchone()
        assert row is not None
        return _row_to_ai_provider(row)

    def list_ai_providers(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM ai_providers ORDER BY id ASC")
        return [_row_to_ai_provider(r) for r in rows]

    # ------------------------------------------------------------------
    # Pre-flight validation, notifications & storage diagnostics
    # ------------------------------------------------------------------
    def validate_batch_preflight(
        self,
        *,
        title: str = "",
        description: str = "",
        tags: list[str] | None = None,
        cover_map: dict[str, str] | None = None,
        scheduled_at: str | None = None,
        platform_scheduled_at: dict[str, str] | None = None,
        dry_run: bool = False,
        allow_high_risk: bool = False,
        account_ids: list[str],
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        has_errors = False
        now = datetime.now(timezone.utc)
        since_24h = (now - timedelta(hours=24)).isoformat()
        overrides = platform_scheduled_at or {}

        for aid in account_ids:
            acc = self.get_account(aid)
            platform = acc["platform"]
            effective_schedule = overrides.get(aid) or overrides.get(platform) or scheduled_at
            check = validate_publish_payload(
                platform,
                title=title,
                description=description,
                tags=tags,
                scheduled_at=effective_schedule,
                cover_map=cover_map,
                allow_high_risk=allow_high_risk,
                dry_run=dry_run,
                now=now,
            )
            policy = get_platform_policy(platform)
            recent_row = self.db.fetchone(
                """
                SELECT COUNT(*) AS cnt, MAX(updated_at) AS last_at
                FROM publish_jobs
                WHERE account_id = ? AND status = 'success' AND updated_at >= ?
                """,
                (aid, since_24h),
            )
            if recent_row and int(recent_row["cnt"]) >= policy.max_per_24h:
                check["warnings"].append(
                    f"该账号 24 小时内已成功发布 {recent_row['cnt']} 条（建议上限 {policy.max_per_24h} 条）"
                )
            if recent_row and recent_row["last_at"]:
                try:
                    last_dt = datetime.fromisoformat(str(recent_row["last_at"]).replace("Z", "+00:00"))
                    gap = (now - last_dt).total_seconds()
                    if 0 <= gap < policy.min_interval_seconds:
                        mins = max(1, int(policy.min_interval_seconds // 60))
                        check["warnings"].append(f"距上次发布不足建议间隔 {mins} 分钟，注意平台风控")
                except ValueError:
                    pass
            if check["errors"]:
                has_errors = True
            results.append(
                {
                    "account_id": aid,
                    "display_name": acc["display_name"],
                    "platform": platform,
                    "errors": check["errors"],
                    "warnings": check["warnings"],
                }
            )
        return {"ok": not has_errors, "accounts": results}

    def get_notification_settings(self) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM notification_settings WHERE id = 'default'")
        if row is None:
            return {
                "desktop_enabled": True,
                "webhook_url": "",
                "webhook_kind": "generic",
                "notify_on_complete": True,
                "notify_on_waiting_human": True,
                "notify_on_unknown": True,
                "updated_at": "",
            }
        return {
            "desktop_enabled": bool(row["desktop_enabled"]),
            "webhook_url": row["webhook_url"],
            "webhook_kind": row["webhook_kind"],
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
        notify_on_complete: bool = True,
        notify_on_waiting_human: bool = True,
        notify_on_unknown: bool = True,
    ) -> dict[str, Any]:
        clean_url = webhook_url.strip()
        if clean_url and not clean_url.startswith(("https://", "http://")):
            raise ValueError("Webhook URL must start with http:// or https://")
        now = _utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO notification_settings (
                    id, desktop_enabled, webhook_url, webhook_kind,
                    notify_on_complete, notify_on_waiting_human, notify_on_unknown, updated_at
                )
                VALUES ('default', ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    desktop_enabled = excluded.desktop_enabled,
                    webhook_url = excluded.webhook_url,
                    webhook_kind = excluded.webhook_kind,
                    notify_on_complete = excluded.notify_on_complete,
                    notify_on_waiting_human = excluded.notify_on_waiting_human,
                    notify_on_unknown = excluded.notify_on_unknown,
                    updated_at = excluded.updated_at
                """,
                (
                    int(bool(desktop_enabled)),
                    clean_url,
                    webhook_kind.strip().lower() or "generic",
                    int(bool(notify_on_complete)),
                    int(bool(notify_on_waiting_human)),
                    int(bool(notify_on_unknown)),
                    now,
                ),
            )
        return self.get_notification_settings()

    def storage_summary(self, settings: Settings, *, retention_days: int | None = None) -> dict[str, Any]:
        db_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(settings.db_path) + suffix)
            if p.is_file():
                db_bytes += p.stat().st_size

        log_files = []
        log_bytes = 0
        if settings.logs_dir.is_dir():
            for p in sorted(settings.logs_dir.iterdir()):
                if p.is_file() and p.suffix == ".log":
                    sz = p.stat().st_size
                    log_bytes += sz
                    log_files.append({"name": p.name, "size_bytes": sz})

        job_log_row = self.db.fetchone("SELECT COUNT(*) AS cnt FROM job_logs")
        job_log_count = int(job_log_row["cnt"]) if job_log_row else 0

        return {
            "home_dir": str(settings.home_dir),
            "db_path": str(settings.db_path),
            "db_size_bytes": db_bytes,
            "profiles_dir": str(settings.profiles_dir),
            "logs_dir": str(settings.logs_dir),
            "media_dir": str(settings.media_dir),
            "log_file_count": len(log_files),
            "log_files": log_files,
            "logs_size_bytes": log_bytes,
            "job_log_count": job_log_count,
            "log_retention_days": retention_days if retention_days is not None else default_retention_days(),
            "token_path": str(settings.token_path),
            "daemon_info_path": str(settings.daemon_info_path),
            "patchright_installed": importlib.util.find_spec("patchright") is not None,
            "upstream_sau_installed": importlib.util.find_spec("social_auto_upload") is not None,
        }
