from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.security import generate_token


def test_account_groups_many_to_many_api_and_uniqueness(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17866)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17866)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17866") as client:
        # Create two groups (xiaohongshu excluded by default)
        g1 = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "主号矩阵", "default_tags": ["AI"]},
        )
        assert g1.status_code == 201
        g1_id = g1.json()["id"]
        assert g1.json()["excluded_platforms"] == ["xiaohongshu"]

        g2 = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "日常同步", "default_tags": ["日志"]},
        )
        assert g2.status_code == 201
        g2_id = g2.json()["id"]

        # Create account joining both groups (with duplicate ID passed intentionally)
        a1 = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={
                "platform": "douyin",
                "display_name": "抖音主号",
                "group_ids": [g1_id, g2_id, g1_id],
            },
        )
        assert a1.status_code == 201
        a1_data = a1.json()
        a1_id = a1_data["id"]
        assert a1_data["group_id"] == g1_id
        assert a1_data["group_ids"] == [g1_id, g2_id]
        assert [g["name"] for g in a1_data["groups"]] == ["主号矩阵", "日常同步"]

        # Create second account with no group
        a2 = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "bilibili", "display_name": "B站号"},
        )
        assert a2.status_code == 201
        a2_id = a2.json()["id"]
        assert a2.json()["group_id"] is None
        assert a2.json()["group_ids"] == []

        # Duplicate POST /members returns 400
        dup = client.post(
            f"/api/v1/account-groups/{g1_id}/members",
            headers=headers,
            json={"account_id": a1_id},
        )
        assert dup.status_code == 400
        assert "已在此分组中" in dup.json()["detail"]

        # PUT /members deduplicates automatically
        rep = client.put(
            f"/api/v1/account-groups/{g1_id}/members",
            headers=headers,
            json={"account_ids": [a1_id, a2_id, a1_id, a2_id]},
        )
        assert rep.status_code == 200
        assert rep.json()["account_ids"] == [a1_id, a2_id]
        assert [m["display_name"] for m in rep.json()["accounts"]] == ["抖音主号", "B站号"]

        # Verify accounts view reflects both memberships accurately
        accounts = {acc["id"]: acc for acc in client.get("/api/v1/accounts", headers=headers).json()}
        assert accounts[a1_id]["group_ids"] == [g1_id, g2_id]
        assert accounts[a2_id]["group_ids"] == [g1_id]
        assert accounts[a2_id]["group_id"] == g1_id

        # PUT /accounts/{id}/groups syncs both sides (move a2 into g2 only)
        sw = client.put(
            f"/api/v1/accounts/{a2_id}/groups",
            headers=headers,
            json={"group_ids": [g2_id, g2_id]},
        )
        assert sw.status_code == 200
        assert sw.json()["group_ids"] == [g2_id]
        assert sw.json()["group_id"] == g2_id

        groups_map = {
            g["id"]: g for g in client.get("/api/v1/account-groups", headers=headers).json()
        }
        assert groups_map[g1_id]["account_ids"] == [a1_id]
        assert groups_map[g2_id]["account_ids"] == [a1_id, a2_id]

        # Removing a member keeps the account intact
        rem = client.delete(
            f"/api/v1/account-groups/{g1_id}/members/{a1_id}",
            headers=headers,
        )
        assert rem.status_code == 200
        assert rem.json()["account_ids"] == []
        accounts = {acc["id"]: acc for acc in client.get("/api/v1/accounts", headers=headers).json()}
        assert a1_id in accounts
        assert accounts[a1_id]["group_ids"] == [g2_id]
        assert accounts[a1_id]["group_id"] == g2_id

        # Re-add a1 to g1, then delete g1 -> a1 survives and falls back to g2 as primary
        readd = client.post(
            f"/api/v1/account-groups/{g1_id}/members",
            headers=headers,
            json={"account_id": a1_id},
        )
        assert readd.status_code == 200
        deleted = client.delete(f"/api/v1/account-groups/{g1_id}", headers=headers)
        assert deleted.status_code == 200

        accounts = {acc["id"]: acc for acc in client.get("/api/v1/accounts", headers=headers).json()}
        assert a1_id in accounts
        assert accounts[a1_id]["group_ids"] == [g2_id]
        assert accounts[a1_id]["group_id"] == g2_id

        # Creating a group with duplicate initial account_ids deduplicates
        g3 = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "精选", "account_ids": [a2_id, a2_id]},
        )
        assert g3.status_code == 201
        assert g3.json()["account_ids"] == [a2_id]


def test_legacy_group_id_backfill_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE account_groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            default_tags_json TEXT NOT NULL DEFAULT '[]',
            default_ai_declaration INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE accounts (
            id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            display_name TEXT NOT NULL,
            group_id TEXT REFERENCES account_groups(id) ON DELETE SET NULL,
            profile_dir TEXT NOT NULL,
            health_status TEXT NOT NULL DEFAULT 'unknown',
            last_ok_at TEXT,
            last_checked_at TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO account_groups VALUES ('grp_old', '旧分组', '[]', 0, '2026-01-01T00:00:00Z');
        INSERT INTO accounts VALUES ('acc_old', 'douyin', '老账号', 'grp_old', '/tmp/p', 'unknown', NULL, NULL, '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    db.init_schema()
    db.init_schema()  # idempotent second run
    rows = db.fetchall("SELECT group_id, account_id FROM account_group_members")
    assert [(r["group_id"], r["account_id"]) for r in rows] == [("grp_old", "acc_old")]
    db.close()
