"""Daily rotating file logs, 7-day auto-retention, and sanitized ZIP export."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sau_desktop import __version__
from sau_desktop.config import ensure_secure_dir
from sau_desktop.db import Database

DEFAULT_LOG_RETENTION_DAYS = 7
_DATE_LOG_RE = re.compile(r"^daemon-(\d{4}-\d{2}-\d{2})\.log$")


def default_retention_days() -> int:
    raw = os.environ.get("SAU_LOG_RETENTION_DAYS", "").strip()
    if raw:
        try:
            value = int(raw)
            if 1 <= value <= 365:
                return value
        except ValueError:
            pass
    return DEFAULT_LOG_RETENTION_DAYS


def redact_text(value: str | None) -> str:
    """Strip tokens, cookies, API keys, proxy passwords, and local home paths."""
    if not value:
        return ""
    home_str = str(Path.home())
    out = value.replace(home_str, "<USER_HOME>")
    out = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer <REDACTED>", out, flags=re.IGNORECASE)
    out = re.sub(r"(https?|socks5h?)://([^:/@\s]+):([^@\s]+)@", r"\1://\2:***@", out, flags=re.IGNORECASE)
    out = re.sub(
        r"(token|cookie|api[_-]?key|secret|password|keychain_ref)\s*[:=]\s*['\"]?[^\s,'\";}]+",
        r"\1=<REDACTED>",
        out,
        flags=re.IGNORECASE,
    )
    return out


class _DailySecureFileHandler(logging.Handler):
    """Writes ASCII-dated daily logs (daemon-YYYY-MM-DD.log) with 0600 permissions."""

    def __init__(self, logs_dir: Path) -> None:
        super().__init__()
        self.logs_dir = ensure_secure_dir(Path(logs_dir), mode=0o700)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            log_file = self.logs_dir / f"daemon-{day}.log"
            msg = self.format(record)
            is_new = not log_file.exists()
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(msg + "\n")
            if is_new and os.name != "nt":
                os.chmod(log_file, 0o600)
        except Exception:
            self.handleError(record)


def setup_file_logging(logs_dir: Path) -> logging.Logger:
    """Attach daily rotating secure file logging under <home_dir>/logs/."""
    logger = logging.getLogger("sau_desktop")
    logger.setLevel(logging.INFO)
    ensure_secure_dir(logs_dir, mode=0o700)
    resolved = str(logs_dir.resolve())
    for handler in logger.handlers:
        if isinstance(handler, _DailySecureFileHandler) and str(handler.logs_dir.resolve()) == resolved:
            return logger

    handler = _DailySecureFileHandler(logs_dir)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)sZ [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    logger.addHandler(handler)
    return logger


def prune_old_logs(
    logs_dir: Path,
    db: Database,
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Delete log files and SQLite job_logs older than retention_days (default 7).

    Never deletes publish_jobs or publish_batches ledger records.
    """
    days = retention_days if retention_days is not None else default_retention_days()
    days = max(1, min(365, int(days)))
    current = now or datetime.now(timezone.utc)
    cutoff_dt = current - timedelta(days=days)
    cutoff_date = cutoff_dt.date()
    cutoff_iso = cutoff_dt.isoformat()

    deleted_files = 0
    if logs_dir.is_dir():
        for path in logs_dir.iterdir():
            if not path.is_file():
                continue
            match = _DATE_LOG_RE.match(path.name)
            if match:
                try:
                    file_day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
                except ValueError:
                    continue
                if file_day < cutoff_date:
                    path.unlink(missing_ok=True)
                    deleted_files += 1
            elif path.suffix == ".log":
                mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
                if mtime < cutoff_dt:
                    path.unlink(missing_ok=True)
                    deleted_files += 1

    with db.transaction() as conn:
        cur = conn.execute("DELETE FROM job_logs WHERE ts < ?", (cutoff_iso,))
        deleted_rows = int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)

    return {
        "deleted_log_files": deleted_files,
        "deleted_job_log_rows": deleted_rows,
        "retention_days": days,
    }


def export_logs_zip(
    logs_dir: Path,
    db: Database,
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> bytes:
    """Create a sanitized ZIP archive of recent file logs and SQLite job_logs."""
    days = retention_days if retention_days is not None else default_retention_days()
    current = now or datetime.now(timezone.utc)
    cutoff_iso = (current - timedelta(days=max(1, days))).isoformat()

    rows = db.fetchall(
        "SELECT id, job_id, ts, level, message FROM job_logs WHERE ts >= ? ORDER BY id ASC",
        (cutoff_iso,),
    )
    sanitized_job_logs = [
        {
            "id": r["id"],
            "job_id": r["job_id"],
            "ts": r["ts"],
            "level": r["level"],
            "message": redact_text(r["message"]),
        }
        for r in rows
    ]

    buf = io.BytesIO()
    included_files: list[str] = []
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        if logs_dir.is_dir():
            for path in sorted(logs_dir.iterdir()):
                if path.is_file() and path.suffix == ".log":
                    raw = path.read_text(encoding="utf-8", errors="replace")
                    zf.writestr(f"file_logs/{path.name}", redact_text(raw))
                    included_files.append(path.name)

        zf.writestr(
            "job_logs.json",
            json.dumps(sanitized_job_logs, ensure_ascii=False, indent=2) + "\n",
        )
        zf.writestr(
            "summary.json",
            json.dumps(
                {
                    "app": "SAU Desktop",
                    "version": __version__,
                    "exported_at": current.isoformat(),
                    "retention_days": days,
                    "included_log_files": included_files,
                    "job_log_count": len(sanitized_job_logs),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
    return buf.getvalue()
