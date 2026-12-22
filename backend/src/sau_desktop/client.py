"""Thin HTTP proxy client for sau-desk CLI and stdio MCP server.

Never imports or opens SQLite directly; all mutations flow through the single
local Python daemon using Bearer Token authentication.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from sau_desktop.config import default_home_dir, ensure_secure_dir


class DaemonClientError(RuntimeError):
    """Raised when communicating with the local daemon fails."""

    def __init__(self, message: str, *, status_code: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class DaemonClient:
    """HTTP client talking exclusively to the local SAU Desktop daemon."""

    def __init__(self, home_dir: Path | None = None, *, timeout: float = 30.0) -> None:
        self.home_dir = Path(home_dir).expanduser().resolve() if home_dir else default_home_dir()
        self.timeout = timeout

    @property
    def info_path(self) -> Path:
        return self.home_dir / "daemon.json"

    @property
    def token_path(self) -> Path:
        return self.home_dir / "daemon.token"

    def read_connection(self) -> tuple[str, str]:
        if not self.info_path.is_file() or not self.token_path.is_file():
            raise DaemonClientError(f"Daemon runtime files not found under {self.home_dir}")
        info = json.loads(self.info_path.read_text(encoding="utf-8"))
        token = self.token_path.read_text(encoding="utf-8").strip()
        host = info["host"]
        port = int(info["port"])
        if not token:
            raise DaemonClientError("Daemon token file is empty")
        return f"http://{host}:{port}", token

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, str | None] | None = None,
        timeout: float | None = None,
    ) -> Any:
        base_url, token = self.read_connection()
        url = base_url + path
        if query:
            filtered = {k: v for k, v in query.items() if v is not None}
            if filtered:
                url += "?" + urllib.parse.urlencode(filtered)

        data: bytes | None = None
        headers = {"Authorization": f"Bearer {token}"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8", errors="replace")
            try:
                err_payload = json.loads(raw_err)
                detail = err_payload.get("detail", raw_err)
            except ValueError:
                err_payload = raw_err
                detail = raw_err
            raise DaemonClientError(
                f"HTTP {exc.code}: {detail}",
                status_code=exc.code,
                payload=err_payload,
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise DaemonClientError(f"Daemon connection error: {exc}") from exc

    def is_healthy(self) -> bool:
        try:
            res = self._request_raw("GET", "/health", timeout=2.0)
            return isinstance(res, dict) and res.get("status") == "ok"
        except Exception:
            return False

    def ensure_running(self, *, wait_seconds: float = 12.0) -> dict[str, Any]:
        """Return /health payload, auto-launching a headless daemon if not running."""
        try:
            res = self._request_raw("GET", "/health", timeout=2.0)
            if isinstance(res, dict) and res.get("status") == "ok":
                return res
        except Exception:
            pass

        ensure_secure_dir(self.home_dir, mode=0o700)
        logs_dir = ensure_secure_dir(self.home_dir / "logs", mode=0o700)
        from datetime import datetime, timezone

        utc_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        log_path = logs_dir / f"daemon-cli-{utc_day}.log"
        log_is_new = not log_path.exists()
        log_handle = open(log_path, "ab")
        if log_is_new and os.name != "nt":
            try:
                os.chmod(log_path, 0o600)
            except OSError:
                pass
        cmd = [
            sys.executable,
            "-m",
            "sau_desktop.daemon",
            "--home",
            str(self.home_dir),
            "--port",
            "0",
        ]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_handle,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            popen_kwargs["creationflags"] = creationflags
        else:
            popen_kwargs["start_new_session"] = True

        try:
            subprocess.Popen(cmd, **popen_kwargs)
        finally:
            log_handle.close()

        deadline = time.monotonic() + wait_seconds
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                res = self._request_raw("GET", "/health", timeout=1.5)
                if isinstance(res, dict) and res.get("status") == "ok":
                    return res
            except Exception as exc:
                last_err = exc
            time.sleep(0.15)
        raise DaemonClientError(
            f"Timed out waiting for daemon startup under {self.home_dir}: {last_err}"
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, str | None] | None = None,
        auto_start: bool = True,
        timeout: float | None = None,
    ) -> Any:
        if auto_start:
            self.ensure_running()
        return self._request_raw(method, path, body=body, query=query, timeout=timeout)

    # Convenience wrappers
    def health(self, *, auto_start: bool = True) -> dict[str, Any]:
        return self.request("GET", "/health", auto_start=auto_start)

    def shutdown(self) -> dict[str, Any]:
        return self._request_raw("POST", "/api/v1/daemon/shutdown", timeout=5.0)

    def list_browsers(self) -> dict[str, Any]:
        return self.request("GET", "/api/v1/system/browsers")

    def storage_info(self) -> dict[str, Any]:
        return self.request("GET", "/api/v1/system/storage")

    def prune_logs(self, retention_days: int = 7) -> dict[str, Any]:
        return self.request("POST", "/api/v1/logs/prune", body={"retention_days": retention_days})

    def export_logs_zip(self, output_path: Path) -> dict[str, Any]:
        self.ensure_running()
        base_url, token = self.read_connection()
        req = urllib.request.Request(
            base_url + "/api/v1/logs/export",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            payload = resp.read()
        target = Path(output_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return {"exported": str(target), "size_bytes": len(payload)}

    def list_groups(self) -> list[dict[str, Any]]:
        return self.request("GET", "/api/v1/account-groups")

    def create_group(
        self,
        name: str,
        *,
        default_tags: list[str] | None = None,
        default_ai_declaration: bool = False,
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/api/v1/account-groups",
            body={
                "name": name,
                "default_tags": default_tags or [],
                "default_ai_declaration": default_ai_declaration,
            },
        )

    def list_accounts(self) -> list[dict[str, Any]]:
        return self.request("GET", "/api/v1/accounts")

    def create_account(
        self,
        platform: str,
        display_name: str,
        *,
        group_id: str | None = None,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/api/v1/accounts",
            body={
                "platform": platform,
                "display_name": display_name,
                "group_id": group_id,
                "account_id": account_id,
            },
        )

    def check_account(self, account_id: str, *, online: bool = False) -> dict[str, Any]:
        suffix = "?online=true" if online else ""
        return self.request("POST", f"/api/v1/accounts/{account_id}/check{suffix}")

    def login_account(self, account_id: str) -> dict[str, Any]:
        return self.request("POST", f"/api/v1/accounts/{account_id}/login")

    def delete_account(self, account_id: str) -> dict[str, Any]:
        return self.request("DELETE", f"/api/v1/accounts/{account_id}")

    def validate_batch(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/api/v1/batches/validate", body=body)

    def create_batch(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/api/v1/batches", body=body)

    def list_batches(self) -> list[dict[str, Any]]:
        return self.request("GET", "/api/v1/batches")

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        return self.request("GET", f"/api/v1/batches/{batch_id}")

    def retry_failed_batch(self, batch_id: str) -> dict[str, Any]:
        return self.request("POST", f"/api/v1/batches/{batch_id}/retry-failed")

    def list_jobs(
        self, *, batch_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        return self.request("GET", "/api/v1/jobs", query={"batch_id": batch_id, "status": status})

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self.request("GET", f"/api/v1/jobs/{job_id}")

    def get_job_logs(self, job_id: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/api/v1/jobs/{job_id}/logs")

    def retry_job(self, job_id: str) -> dict[str, Any]:
        return self.request("POST", f"/api/v1/jobs/{job_id}/retry")

    def cancel_job(self, job_id: str, reason: str = "Cancelled via CLI/MCP") -> dict[str, Any]:
        return self.request("POST", f"/api/v1/jobs/{job_id}/cancel", body={"reason": reason})

    def resolve_unknown_job(
        self,
        job_id: str,
        *,
        resolution: str,
        work_id: str | None = None,
        work_url: str | None = None,
        error_code: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            f"/api/v1/jobs/{job_id}/resolve-unknown",
            body={
                "resolution": resolution,
                "work_id": work_id,
                "work_url": work_url,
                "error_code": error_code,
                "note": note,
            },
        )

    def get_update_state(self) -> dict[str, Any]:
        return self.request("GET", "/api/v1/updates/state")

    def update_update_settings(
        self,
        *,
        auto_check: bool | None = None,
        auto_download_install: bool | None = None,
        channel: str | None = None,
        skipped_version: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if auto_check is not None:
            body["auto_check"] = auto_check
        if auto_download_install is not None:
            body["auto_download_install"] = auto_download_install
        if channel is not None:
            body["channel"] = channel
        if skipped_version is not None:
            body["skipped_version"] = skipped_version
        return self.request("PUT", "/api/v1/updates/settings", body=body)

    def check_updates(self, *, channel: str | None = None) -> dict[str, Any]:
        body = {"channel": channel} if channel else {}
        return self.request("POST", "/api/v1/updates/check", body=body)

    def download_update(self, *, wait: bool = True) -> dict[str, Any]:
        return self.request("POST", "/api/v1/updates/download", body={"wait": wait}, timeout=300.0)

    def install_update(self, *, defer_if_busy: bool = False) -> dict[str, Any]:
        return self.request(
            "POST",
            "/api/v1/updates/install",
            body={"defer_if_busy": defer_if_busy},
        )

    def get_platform_status(
        self, *, window: str = "24h", refresh: bool = False
    ) -> dict[str, Any]:
        return self.request(
            "GET",
            "/api/v1/platform-status",
            query={"window": window, "refresh": "true" if refresh else "false"},
        )

    def get_telemetry_state(self) -> dict[str, Any]:
        return self.request("GET", "/api/v1/telemetry/state")

    def update_telemetry_settings(
        self,
        *,
        check_platform_status: bool | None = None,
        share_anonymous_telemetry: bool | None = None,
        endpoint_url: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if check_platform_status is not None:
            body["check_platform_status"] = check_platform_status
        if share_anonymous_telemetry is not None:
            body["share_anonymous_telemetry"] = share_anonymous_telemetry
        if endpoint_url is not None:
            body["endpoint_url"] = endpoint_url
        return self.request("PUT", "/api/v1/telemetry/settings", body=body)
