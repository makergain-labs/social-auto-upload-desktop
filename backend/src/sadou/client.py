"""Thin HTTP proxy client for sadou CLI and stdio MCP server.

Never imports or opens SQLite directly; all mutations flow through the single
local Python daemon using Bearer Token authentication.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from sadou.config import default_home_dir, ensure_secure_dir


class DaemonClientError(RuntimeError):
    """Raised when communicating with the local daemon fails."""

    def __init__(self, message: str, *, status_code: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class DaemonClient:
    """HTTP client talking exclusively to the local Sadou daemon."""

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
            "sadou.daemon",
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


_COVER_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_COVER_RATIO_ALIASES: dict[str, str] = {
    "16:9": "16:9",
    "16x9": "16:9",
    "16_9": "16:9",
    "16-9": "16:9",
    "landscape_16_9": "16:9",
    "4:3": "4:3",
    "4x3": "4:3",
    "4_3": "4:3",
    "4-3": "4:3",
    "landscape_4_3": "4:3",
    "3:4": "3:4",
    "3x4": "3:4",
    "3_4": "3:4",
    "3-4": "3:4",
    "portrait_3_4": "3:4",
    "1:1": "1:1",
    "1x1": "1:1",
    "1_1": "1:1",
    "1-1": "1:1",
    "square_1_1": "1:1",
    "9:16": "9:16",
    "9x16": "9:16",
    "9_16": "9:16",
    "9-16": "9:16",
    "portrait_9_16": "9:16",
}
_COVER_RATIO_FILENAME_RE = re.compile(
    r"(?<!\d)(16[:x_-]9|4[:x_-]3|3[:x_-]4|1[:x_-]1|9[:x_-]16)(?!\d)",
    re.IGNORECASE,
)


def normalize_cover_slot_key(raw: str) -> str:
    """Normalize cover ratio aliases to canonical keys (``16:9``, ``4:3``, ``3:4``, ``1:1``, ``9:16``)."""
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return cleaned
    return _COVER_RATIO_ALIASES.get(cleaned, cleaned)


def discover_covers_from_dir(cover_dir: str | Path) -> dict[str, str]:
    """Scan ``cover_dir`` for ratio-named image files and return ``{ratio_key: abs_path}``."""
    resolved_dir = Path(cover_dir).expanduser().resolve()
    if not resolved_dir.is_dir():
        raise DaemonClientError(f"Cover directory not found: {resolved_dir}")
    discovered: dict[str, str] = {}
    for entry in sorted(resolved_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file() or entry.suffix.lower() not in _COVER_IMAGE_EXTENSIONS:
            continue
        match = _COVER_RATIO_FILENAME_RE.search(entry.stem)
        if not match:
            continue
        slot_key = normalize_cover_slot_key(match.group(1))
        if slot_key and slot_key not in discovered:
            discovered[slot_key] = str(entry.resolve())
    return discovered


def _resolve_existing_cover_file(raw_path: str, *, label: str = "Cover") -> str:
    path = Path(str(raw_path or "").strip()).expanduser().resolve()
    if not str(raw_path or "").strip() or not path.is_file():
        raise DaemonClientError(f"{label} file not found: {path}")
    return str(path)


def build_cover_map(
    *,
    cover: str | None = None,
    cover_dir: str | Path | None = None,
    cover_map: dict[str, str] | None = None,
    cover_ratios: list[str] | None = None,
) -> dict[str, str]:
    """Build a validated ``cover_map`` from directory discovery, default cover, dict, and ``KEY=PATH`` overrides."""
    resolved: dict[str, str] = {}
    if cover_dir:
        resolved.update(discover_covers_from_dir(cover_dir))
    if cover:
        resolved["default"] = _resolve_existing_cover_file(cover, label="Cover")
    if cover_map:
        for raw_key, raw_path in cover_map.items():
            slot_key = normalize_cover_slot_key(raw_key)
            if not slot_key:
                raise DaemonClientError(f"Invalid cover_map key: {raw_key!r}")
            resolved[slot_key] = _resolve_existing_cover_file(raw_path, label=f"Cover ({slot_key})")
    if cover_ratios:
        for item in cover_ratios:
            if "=" not in item:
                raise DaemonClientError(
                    f"Invalid --cover-ratio value {item!r}; expected KEY=PATH (e.g. 16:9=/path/to/cover.jpg)"
                )
            raw_key, raw_path = item.split("=", 1)
            slot_key = normalize_cover_slot_key(raw_key)
            if not slot_key:
                raise DaemonClientError(f"Invalid --cover-ratio key in {item!r}")
            resolved[slot_key] = _resolve_existing_cover_file(raw_path, label=f"Cover ({slot_key})")
    return resolved


def ensure_within_limits(client: DaemonClient, plan: dict[str, Any], *, confirmed: bool) -> None:
    """视频不符合平台限制时直接拦下；超出建议发布频率时，得到明确确认才继续提交。"""
    if plan.get("dry_run"):
        return
    result = client.validate_batch(plan)
    checks = result.get("accounts") if isinstance(result, dict) else None
    video_lines = [
        f"{c.get('display_name') or c.get('account_id')}：{'；'.join(c['video_errors'])}"
        for c in checks or []
        if isinstance(c, dict) and c.get("video_errors")
    ]
    if video_lines:
        raise DaemonClientError(
            "这个视频不符合下面这些平台的限制，任务没有提交：\n"
            + "\n".join(video_lines)
            + "\n请换一个视频，或去掉这些账号再提交。"
        )
    if confirmed:
        return
    lines = [
        f"{c.get('display_name') or c.get('account_id')}：{'；'.join(c['limit_warnings'])}"
        for c in checks or []
        if isinstance(c, dict) and c.get("limit_warnings")
    ]
    if lines:
        raise DaemonClientError(
            "这些账号超出了建议的发布频率，账号被限制的风险更高，任务没有提交：\n"
            + "\n".join(lines)
            + "\n请先问过账号的主人。确认要继续时，命令行加 --confirm-over-limit，"
            "MCP 传 confirm_over_limit: true。"
        )


def resolve_publish_targets(
    client: DaemonClient,
    *,
    account_ids: list[str] | None = None,
    group: str | None = None,
    tags: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Resolve deduplicated target account IDs and optional group default tags (never enables ai_declaration)."""
    target_ids: list[str] = []
    for aid in account_ids or []:
        clean_id = str(aid or "").strip()
        if clean_id and clean_id not in target_ids:
            target_ids.append(clean_id)
    resolved_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]

    if group:
        groups = client.list_groups()
        matched = next((g for g in groups if g["name"] == group or g["id"] == group), None)
        if matched is None:
            raise DaemonClientError(f"Group not found: {group}")
        excluded = set(matched.get("excluded_platforms") or [])
        has_member_list = "account_ids" in matched
        member_ids = set(matched.get("account_ids") or [])
        for acc in client.list_accounts():
            in_group = acc["id"] in member_ids if has_member_list else acc.get("group_id") == matched["id"]
            if in_group and acc["platform"] not in excluded and acc["id"] not in target_ids:
                target_ids.append(acc["id"])
        if not resolved_tags and matched.get("default_tags"):
            resolved_tags = list(matched["default_tags"])

    if not target_ids:
        raise DaemonClientError("Specify at least one --account/account_ids or a --group with eligible accounts")
    return target_ids, resolved_tags
