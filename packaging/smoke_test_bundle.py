#!/usr/bin/env python3
"""End-to-end smoke test for 撒豆自动投稿 (Sadou) control plane, runner, CLI, and MCP."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _run_cli(home: Path, *args: str) -> dict | list:
    proc = subprocess.run(
        [sys.executable, "-m", "sadou.cli", "--home", str(home), "--json", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed ({args}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return json.loads(proc.stdout)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="sadou-smoke-", ignore_cleanup_errors=True) as tmp:
        home = Path(tmp) / "home"
        video = Path(tmp) / "demo.mp4"
        video.write_bytes(b"sadou-smoke-video")

        try:
            health = _run_cli(home, "health")
            assert health["status"] == "ok", health
            assert health["db_journal_mode"] == "wal", health

            if os.name != "nt":
                assert stat.S_IMODE((home / "daemon.token").stat().st_mode) == 0o600
                assert stat.S_IMODE((home / "daemon.json").stat().st_mode) == 0o600
                assert stat.S_IMODE((home / "profiles").stat().st_mode) == 0o700

            acc = _run_cli(
                home,
                "accounts",
                "create",
                "--platform",
                "douyin",
                "--name",
                "Smoke DY",
                "--account-id",
                "acc_smoke",
            )
            profile_dir = Path(acc["profile_dir"])
            assert profile_dir.is_dir()
            if os.name != "nt":
                assert stat.S_IMODE(profile_dir.stat().st_mode) == 0o700

            batch = _run_cli(
                home,
                "publish",
                "--video",
                str(video),
                "--account",
                "acc_smoke",
                "--title",
                "Smoke Dry Run",
                "--dry-run",
            )
            job_id = batch["jobs"][0]["id"]

            final_status = ""
            for _ in range(60):
                job = _run_cli(home, "jobs", "get", job_id)
                final_status = job["status"]
                if final_status == "success":
                    break
                time.sleep(0.1)
            assert final_status == "success", f"Expected success, got {final_status}"

            # Exercise stdio MCP server against the same running daemon.
            mcp_in = "\n".join(
                [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "sau_list_jobs", "arguments": {}},
                        }
                    ),
                ]
            ) + "\n"
            mcp_proc = subprocess.run(
                [sys.executable, "-m", "sadou.mcp_server", "--home", str(home)],
                input=mcp_in,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=True,
            )
            responses = [json.loads(line) for line in mcp_proc.stdout.strip().splitlines()]
            assert len(responses) == 2
            jobs_payload = json.loads(responses[1]["result"]["content"][0]["text"])
            assert any(j["id"] == job_id and j["status"] == "success" for j in jobs_payload)
            print("[OK] End-to-end smoke test passed (daemon + WAL + perms + runner + CLI + MCP)")
        finally:
            try:
                _run_cli(home, "daemon", "shutdown")
            except Exception:
                pass
            info_path = home / "daemon.json"
            for _ in range(50):
                if not info_path.exists():
                    break
                time.sleep(0.1)
            time.sleep(0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
