"""Daily rotating file logs, 7-day auto-retention, and sanitized ZIP export."""

from __future__ import annotations

import io
import json
import logging
import os
import platform as py_platform
import re
import sqlite3
import zipfile
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sadou import __version__
from sadou.config import ensure_secure_dir
from sadou.db import Database
from sadou.log_export import system_name, system_version

DEFAULT_LOG_RETENTION_DAYS = 7
MAX_EXPORT_FILE_BYTES = 4 * 1024 * 1024
MAX_EXPORT_ENGINE_FILE_BYTES = 2 * 1024 * 1024
MAX_EXPORT_FAILURE_SCREENSHOTS = 30
MAX_EXPORT_FAILURE_BYTES = 20 * 1024 * 1024

_DATE_LOG_RE = re.compile(r"^(?:daemon|daemon-cli|daemon-bootstrap|biliup-login)-(\d{4}-\d{2}-\d{2})\.log$")
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[_-]")
_ENGINE_LOG_RE = re.compile(r"\.log(?:\..+)?$")
_SECRET_KV_RE = re.compile(
    r"(access[_-]?token|refresh[_-]?token|oauth[_-]?token|oauth[_-]?signature|"
    r"cookie[_-]?info|sessdata|bili[_-]?jct|session[_-]?id|"
    r"client[_-]?secret|api[_-]?key|keychain[_-]?ref|authorization|"
    r"token|cookie|secret|password)\s*[:=]\s*['\"]?[^\s,'\";}&]+",
    flags=re.IGNORECASE,
)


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


_INLINE_DATA_IMAGE_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_LOGURU_PREFIX_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s*\|\s*"
    r"(TRACE|DEBUG|INFO|SUCCESS|WARNING|WARN|ERROR|CRITICAL)\s*"
    r"(?:\|[^:]*?)?:\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)


def strip_ansi(value: str | None) -> str:
    """Remove ANSI escape sequences (CSI, OSC, and 2-byte escapes)."""
    if not value:
        return ""
    return _ANSI_ESCAPE_RE.sub("", value)


def parse_upstream_log_line(value: str | None, *, default_level: str = "info") -> tuple[str, str]:
    """Strip ANSI codes and extract (level, body) from loguru-formatted upstream lines."""
    clean = strip_ansi(value)
    norm_default = (default_level or "info").strip().lower() or "info"
    stripped_left = clean.lstrip()
    if not stripped_left:
        return norm_default, clean
    match = _LOGURU_PREFIX_RE.match(stripped_left)
    if not match:
        return norm_default, clean
    raw_level = match.group(1).upper()
    if raw_level in {"ERROR", "CRITICAL"}:
        parsed_level = "error"
    elif raw_level in {"WARNING", "WARN"}:
        parsed_level = "warning"
    elif raw_level in {"DEBUG", "TRACE"}:
        parsed_level = "debug"
    else:
        parsed_level = "info"
    level = parsed_level if norm_default == "info" else norm_default
    body = match.group(2).strip() or clean.strip()
    return level, body


def redact_secrets(value: str | None) -> str:
    """Strip ANSI codes, Bearer tokens, proxy passwords, cookies, API keys, inline QR base64, and OAuth secrets."""
    if not value:
        return ""
    out = strip_ansi(value)
    out = _INLINE_DATA_IMAGE_RE.sub("[QR_IMAGE_REDACTED]", out)
    out = re.sub(r"Bearer\s+[A-Za-z0-9._\-+/=]+", "Bearer <REDACTED>", out, flags=re.IGNORECASE)
    out = re.sub(
        r"(https?|socks5h?)://([^:/@\s]+):([^@\s]+)@",
        r"\1://\2:***@",
        out,
        flags=re.IGNORECASE,
    )
    out = _SECRET_KV_RE.sub(r"\1=<REDACTED>", out)
    return out


def redact_text(value: str | None) -> str:
    """Strip tokens, cookies, API keys, proxy passwords, and local home paths."""
    if not value:
        return ""
    home_str = str(Path.home())
    out = value.replace(home_str, "<USER_HOME>")
    return redact_secrets(out)


def _read_text_tail(path: Path, max_bytes: int) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            truncated = False
            if size > max_bytes:
                handle.seek(size - max_bytes)
                truncated = True
            raw = handle.read()
        text = raw.decode("utf-8", errors="replace")
        if truncated:
            return f"... [truncated to last {max_bytes} bytes] ...\n" + text
        return text
    except OSError:
        return ""


class _DailySecureFileHandler(logging.Handler):
    """Writes ASCII-dated daily logs (daemon-YYYY-MM-DD.log) with 0600 permissions."""

    def __init__(self, logs_dir: Path) -> None:
        super().__init__()
        self.logs_dir = ensure_secure_dir(Path(logs_dir), mode=0o700)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = datetime.now().strftime("%Y-%m-%d")
            log_file = self.logs_dir / f"daemon-{day}.log"
            msg = redact_secrets(self.format(record))
            is_new = not log_file.exists()
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(msg + "\n")
            if is_new and os.name != "nt":
                os.chmod(log_file, 0o600)
        except Exception:
            self.handleError(record)


def setup_file_logging(logs_dir: Path) -> logging.Logger:
    """Attach daily rotating secure file logging under <home_dir>/logs/."""
    logger = logging.getLogger("sadou")
    logger.setLevel(logging.INFO)
    ensure_secure_dir(logs_dir, mode=0o700)
    resolved = str(Path(logs_dir).resolve())

    # asctime 是电脑的本地时间，后面带上时区，才能和数据库里的 UTC 时间对得上
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )

    active_handler: _DailySecureFileHandler | None = None
    for handler in list(logger.handlers):
        if isinstance(handler, _DailySecureFileHandler):
            if str(handler.logs_dir.resolve()) == resolved:
                active_handler = handler
            else:
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass

    if active_handler is None:
        active_handler = _DailySecureFileHandler(logs_dir)
        active_handler.setFormatter(formatter)
        logger.addHandler(active_handler)

    # Also capture uvicorn error logs in daemon-YYYY-MM-DD.log.
    uvicorn_err = logging.getLogger("uvicorn.error")
    has_matching = False
    for handler in list(uvicorn_err.handlers):
        if isinstance(handler, _DailySecureFileHandler):
            if str(handler.logs_dir.resolve()) == resolved:
                has_matching = True
            else:
                uvicorn_err.removeHandler(handler)
    if not has_matching:
        uvicorn_err.addHandler(active_handler)

    return logger


def _resolve_engine_logs_dir(logs_dir: Path, engine_logs_dir: Path | None) -> Path:
    if engine_logs_dir is not None:
        return Path(engine_logs_dir)
    return Path(logs_dir).parent / "engine-runtime" / "logs"


def _is_file_expired(path: Path, cutoff_date: Any, cutoff_dt: datetime) -> bool:
    match = _DATE_LOG_RE.match(path.name)
    if match:
        try:
            file_day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
            return file_day < cutoff_date
        except ValueError:
            pass
    prefix_match = _DATE_PREFIX_RE.match(path.name)
    if prefix_match:
        try:
            file_day = datetime.strptime(prefix_match.group(1), "%Y-%m-%d").date()
            return file_day < cutoff_date
        except ValueError:
            pass
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return mtime < cutoff_dt


def prune_old_logs(
    logs_dir: Path,
    db: Database,
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
    engine_logs_dir: Path | None = None,
    max_failure_bytes: int = 500 * 1024 * 1024,
) -> dict[str, int]:
    """Delete log files, failure artifacts, and SQLite log rows older than retention_days (default 7).

    Never deletes publish_jobs, publish_batches, accounts, or evidence/ records.
    """
    logs_path = Path(logs_dir)
    engine_path = _resolve_engine_logs_dir(logs_path, engine_logs_dir)
    failures_path = logs_path / "failures"

    days = retention_days if retention_days is not None else default_retention_days()
    days = max(1, min(365, int(days)))
    current = now or datetime.now(timezone.utc)
    cutoff_dt = current - timedelta(days=days)
    cutoff_date = cutoff_dt.date()
    cutoff_iso = cutoff_dt.isoformat()

    deleted_daemon_files = 0
    if logs_path.is_dir():
        for path in logs_path.iterdir():
            if not path.is_file():
                continue
            if _DATE_LOG_RE.match(path.name) or path.suffix == ".log":
                try:
                    if _is_file_expired(path, cutoff_date, cutoff_dt):
                        path.unlink(missing_ok=True)
                        deleted_daemon_files += 1
                except OSError:
                    continue

    # Clean up legacy unbounded root daemon.log once expired.
    legacy_root_log = logs_path.parent / "daemon.log"
    if legacy_root_log.is_file():
        try:
            if _is_file_expired(legacy_root_log, cutoff_date, cutoff_dt):
                legacy_root_log.unlink(missing_ok=True)
                deleted_daemon_files += 1
        except OSError:
            pass

    deleted_failure_files = 0
    if failures_path.is_dir():
        remaining_failures: list[tuple[float, int, Path]] = []
        total_failure_bytes = 0
        for path in failures_path.iterdir():
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".json", ".txt", ".log"}:
                continue
            try:
                if _is_file_expired(path, cutoff_date, cutoff_dt):
                    path.unlink(missing_ok=True)
                    deleted_failure_files += 1
                    continue
                stat = path.stat()
                total_failure_bytes += stat.st_size
                remaining_failures.append((stat.st_mtime, stat.st_size, path))
            except OSError:
                continue
        cap_bytes = max(0, int(max_failure_bytes))
        if cap_bytes > 0 and total_failure_bytes > cap_bytes:
            remaining_failures.sort(key=lambda item: item[0])
            for _mtime, size, path in remaining_failures:
                if total_failure_bytes <= cap_bytes:
                    break
                try:
                    path.unlink(missing_ok=True)
                    total_failure_bytes -= size
                    deleted_failure_files += 1
                except OSError:
                    continue

    deleted_engine_files = 0
    if engine_path.is_dir():
        for path in engine_path.iterdir():
            if not path.is_file():
                continue
            if not _ENGINE_LOG_RE.search(path.name):
                continue
            try:
                if _is_file_expired(path, cutoff_date, cutoff_dt):
                    path.unlink(missing_ok=True)
                    deleted_engine_files += 1
            except OSError:
                continue

    deleted_system_rows = 0
    with db.transaction() as conn:
        cur = conn.execute("DELETE FROM job_logs WHERE ts < ?", (cutoff_iso,))
        deleted_job_rows = int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)
        try:
            sys_cur = conn.execute("DELETE FROM system_logs WHERE ts < ?", (cutoff_iso,))
            deleted_system_rows = int(
                sys_cur.rowcount if sys_cur.rowcount is not None and sys_cur.rowcount >= 0 else 0
            )
        except sqlite3.OperationalError:
            deleted_system_rows = 0

    return {
        "deleted_log_files": deleted_daemon_files + deleted_failure_files + deleted_engine_files,
        "deleted_daemon_log_files": deleted_daemon_files,
        "deleted_engine_log_files": deleted_engine_files,
        "deleted_failure_files": deleted_failure_files,
        "deleted_job_log_rows": deleted_job_rows,
        "deleted_system_log_rows": deleted_system_rows,
        "retention_days": days,
    }


def _account_name_hider(db: Database) -> Callable[[str], str]:
    """返回一个函数，把文字里出现的账号昵称换成“[账号 编号]”。"""
    names: dict[str, str] = {}
    try:
        for row in db.fetchall("SELECT id, display_name, platform_nickname FROM accounts ORDER BY id"):
            for raw in (row["display_name"], row["platform_nickname"]):
                name = str(raw or "").strip()
                # 太短的名字会误伤正常文字
                if len(name) >= (3 if name.isascii() else 2):
                    names.setdefault(name, f"[账号 {row['id']}]")
    except sqlite3.OperationalError:
        pass
    if not names:
        return lambda text: text
    # 长的在前，避免“明明”先替换掉“明明爱做饭”的一半；英文名要求前后不是字母数字
    parts = [
        rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])" if n.isascii() else re.escape(n)
        for n in sorted(names, key=len, reverse=True)
    ]
    pattern = re.compile("|".join(parts))
    return lambda text: pattern.sub(lambda m: names[m.group(0)], text)


def export_logs_zip(
    logs_dir: Path,
    db: Database,
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
    engine_logs_dir: Path | None = None,
) -> bytes:
    """Create a sanitized ZIP archive of recent file logs, engine logs, failure snapshots, and SQLite logs."""
    logs_path = Path(logs_dir)
    engine_path = _resolve_engine_logs_dir(logs_path, engine_logs_dir)
    failures_path = logs_path / "failures"

    days = retention_days if retention_days is not None else default_retention_days()
    days = max(1, min(365, int(days)))
    current = now or datetime.now(timezone.utc)
    cutoff_dt = current - timedelta(days=days)
    cutoff_date = cutoff_dt.date()
    cutoff_iso = cutoff_dt.isoformat()

    hide_names = _account_name_hider(db)

    def clean(value: str | None) -> str:
        return hide_names(redact_text(value))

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
            "message": clean(r["message"]),
        }
        for r in rows
    ]

    sanitized_system_logs: list[dict[str, Any]] = []
    try:
        sys_rows = db.fetchall(
            """
            SELECT id, ts, level, category, action, platform, account_id, job_id, error_code, message, detail
            FROM system_logs
            WHERE ts >= ?
            ORDER BY id ASC
            """,
            (cutoff_iso,),
        )
        sanitized_system_logs = [
            {
                "id": r["id"],
                "ts": r["ts"],
                "level": r["level"],
                "category": r["category"],
                "action": r["action"],
                "platform": r["platform"],
                "account_id": r["account_id"],
                "job_id": r["job_id"],
                "error_code": r["error_code"],
                "message": clean(r["message"]),
                "detail": clean(r["detail"]),
            }
            for r in sys_rows
        ]
    except sqlite3.OperationalError:
        sanitized_system_logs = []

    recent_jobs: list[dict[str, Any]] = []
    try:
        job_rows = db.fetchall(
            """
            SELECT id, batch_id, account_id, platform, status, error_code, error_detail,
                   clicked_publish, created_at, updated_at
            FROM publish_jobs
            WHERE updated_at >= ?
            ORDER BY updated_at DESC
            LIMIT 200
            """,
            (cutoff_iso,),
        )
        recent_jobs = [
            {
                "id": r["id"],
                "batch_id": r["batch_id"],
                "account_id": r["account_id"],
                "platform": r["platform"],
                "status": r["status"],
                "error_code": r["error_code"],
                "error_detail": clean(r["error_detail"]) if r["error_detail"] else None,
                "clicked_publish": bool(r["clicked_publish"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in job_rows
        ]
    except sqlite3.OperationalError:
        recent_jobs = []

    account_health: list[dict[str, Any]] = []
    try:
        acc_rows = db.fetchall(
            """
            SELECT id, platform, health_status, last_checked_at, last_ok_at
            FROM accounts
            ORDER BY platform ASC, id ASC
            """
        )
        account_health = [
            {
                "id": r["id"],
                "platform": r["platform"],
                "health_status": r["health_status"],
                "last_checked_at": r["last_checked_at"],
                "last_ok_at": r["last_ok_at"],
            }
            for r in acc_rows
        ]
    except sqlite3.OperationalError:
        account_health = []

    buf = io.BytesIO()
    included_files: list[str] = []
    included_engine_files: list[str] = []
    included_failure_files: list[str] = []

    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        if logs_path.is_dir():
            for path in sorted(logs_path.iterdir()):
                if not path.is_file() or path.suffix != ".log":
                    continue
                try:
                    if _is_file_expired(path, cutoff_date, cutoff_dt):
                        continue
                except OSError:
                    continue
                raw = _read_text_tail(path, MAX_EXPORT_FILE_BYTES)
                zf.writestr(f"file_logs/{path.name}", clean(raw))
                included_files.append(path.name)

        if engine_path.is_dir():
            for path in sorted(engine_path.iterdir()):
                if not path.is_file() or not _ENGINE_LOG_RE.search(path.name):
                    continue
                try:
                    if _is_file_expired(path, cutoff_date, cutoff_dt):
                        continue
                except OSError:
                    continue
                raw = _read_text_tail(path, MAX_EXPORT_ENGINE_FILE_BYTES)
                zf.writestr(f"engine_logs/{path.name}", clean(raw))
                included_engine_files.append(path.name)

        if failures_path.is_dir():
            candidates: list[tuple[float, Path]] = []
            for path in failures_path.iterdir():
                if not path.is_file():
                    continue
                if path.suffix.lower() not in {".json", ".txt", ".log", ".png", ".jpg", ".jpeg"}:
                    continue
                try:
                    if _is_file_expired(path, cutoff_date, cutoff_dt):
                        continue
                    candidates.append((path.stat().st_mtime, path))
                except OSError:
                    continue
            candidates.sort(key=lambda item: item[0], reverse=True)
            _SENSITIVE_FAILURE_URL_MARKERS = (
                "/login",
                "/signin",
                "/passport",
                "/checkpoint",
                "/challenge",
                "two_step",
                "two_factor",
                "/oauth",
                "qrcode",
                "qrconnect",
                "open.weixin.qq.com",
                "/verify",
                "captcha",
            )
            _LOGIN_FAILURE_ACTIONS = {"login_account", "verify_clean_login"}
            _SENSITIVE_TEXT_RE = re.compile(
                r"扫码登录|二维码|验证码|二次验证|登录已失效|two[-_\s]?factor|checkpoint|challenge|password|"
                r"scan.{0,12}qr|one[-_\s]?time\s*(code|passcode|password)|\botp\b|verification\s*code|"
                r"security\s*code|\b2fa\b|auth\s*code",
                flags=re.IGNORECASE,
            )

            meta_cache: dict[str, tuple[str, dict[str, Any] | None]] = {}

            def _classify_stem(stem: str) -> tuple[str, dict[str, Any] | None]:
                if stem in meta_cache:
                    return meta_cache[stem]
                lower_stem = stem.lower()
                if any(m in lower_stem for m in ("_login_account", "_verify_clean_login", "qrcode")):
                    meta_cache[stem] = ("login_sensitive", None)
                    return meta_cache[stem]
                meta_path = failures_path / f"{stem}.json"
                if not meta_path.is_file():
                    meta_cache[stem] = ("missing_meta", None)
                    return meta_cache[stem]
                try:
                    obj = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    meta_cache[stem] = ("corrupt_meta", None)
                    return meta_cache[stem]
                if not isinstance(obj, dict):
                    meta_cache[stem] = ("corrupt_meta", None)
                    return meta_cache[stem]
                action = str(obj.get("action") or "").strip().lower()
                if not action:
                    meta_cache[stem] = ("incomplete_meta", obj)
                    return meta_cache[stem]
                if action in _LOGIN_FAILURE_ACTIONS:
                    meta_cache[stem] = ("login_sensitive", obj)
                    return meta_cache[stem]
                pages = obj.get("pages")
                if not isinstance(pages, list) or not pages:
                    meta_cache[stem] = ("incomplete_meta", obj)
                    return meta_cache[stem]
                for pg in pages:
                    if not isinstance(pg, dict):
                        meta_cache[stem] = ("incomplete_meta", obj)
                        return meta_cache[stem]
                    if pg.get("redacted_reason"):
                        meta_cache[stem] = ("page_sensitive", obj)
                        return meta_cache[stem]
                    pg_url = str(pg.get("url") or "").strip().lower()
                    if not pg_url:
                        meta_cache[stem] = ("incomplete_meta", obj)
                        return meta_cache[stem]
                    if any(m in pg_url for m in _SENSITIVE_FAILURE_URL_MARKERS):
                        meta_cache[stem] = ("page_sensitive", obj)
                        return meta_cache[stem]
                    combined_text = f"{pg.get('title') or ''}\n{pg.get('text_snippet') or ''}"
                    if _SENSITIVE_TEXT_RE.search(combined_text):
                        meta_cache[stem] = ("page_sensitive", obj)
                        return meta_cache[stem]
                meta_cache[stem] = ("safe", obj)
                return meta_cache[stem]

            img_count = 0
            img_bytes = 0
            for _mtime, path in candidates:
                ext = path.suffix.lower()
                stem = re.sub(r"_p\d+$", "", path.stem) if ext in {".png", ".jpg", ".jpeg"} else path.stem
                cls, meta_obj = _classify_stem(stem)
                if ext == ".json":
                    if cls in {"login_sensitive", "corrupt_meta", "incomplete_meta"}:
                        continue
                    if cls == "page_sensitive" and meta_obj is not None:
                        sanitized_meta = dict(meta_obj)
                        sanitized_pages = []
                        for pg in meta_obj.get("pages") or []:
                            if isinstance(pg, dict):
                                clean_pg = dict(pg)
                                clean_pg["text_snippet"] = ""
                                clean_pg["title"] = ""
                                clean_pg["screenshot"] = None
                                clean_pg["redacted_reason"] = clean_pg.get("redacted_reason") or "auth_page"
                                sanitized_pages.append(clean_pg)
                        sanitized_meta["pages"] = sanitized_pages
                        raw = json.dumps(sanitized_meta, ensure_ascii=False, indent=2) + "\n"
                        zf.writestr(f"failures/{path.name}", clean(raw))
                        included_failure_files.append(path.name)
                        continue
                    raw = _read_text_tail(path, MAX_EXPORT_ENGINE_FILE_BYTES)
                    zf.writestr(f"failures/{path.name}", clean(raw))
                    included_failure_files.append(path.name)
                elif ext in {".txt", ".log"}:
                    if cls != "safe":
                        continue
                    raw = _read_text_tail(path, MAX_EXPORT_ENGINE_FILE_BYTES)
                    zf.writestr(f"failures/{path.name}", clean(raw))
                    included_failure_files.append(path.name)
                else:
                    if cls != "safe" or meta_obj is None:
                        continue
                    referenced_shots = {
                        str(pg.get("screenshot"))
                        for pg in (meta_obj.get("pages") or [])
                        if isinstance(pg, dict) and pg.get("screenshot") and not pg.get("redacted_reason")
                    }
                    if path.name not in referenced_shots:
                        continue
                    if img_count >= MAX_EXPORT_FAILURE_SCREENSHOTS:
                        continue
                    try:
                        data = path.read_bytes()
                    except OSError:
                        continue
                    if img_bytes + len(data) > MAX_EXPORT_FAILURE_BYTES:
                        continue
                    zf.writestr(f"failures/{path.name}", data)
                    img_count += 1
                    img_bytes += len(data)
                    included_failure_files.append(path.name)

        zf.writestr(
            "job_logs.json",
            json.dumps(sanitized_job_logs, ensure_ascii=False, indent=2) + "\n",
        )
        zf.writestr(
            "system_logs.json",
            json.dumps(sanitized_system_logs, ensure_ascii=False, indent=2) + "\n",
        )
        zf.writestr(
            "recent_jobs.json",
            json.dumps(recent_jobs, ensure_ascii=False, indent=2) + "\n",
        )
        zf.writestr(
            "summary.json",
            json.dumps(
                {
                    "app": "撒豆自动投稿",
                    "version": __version__,
                    "exported_at": current.isoformat(),
                    "exported_at_local": current.astimezone().strftime("%Y-%m-%d %H:%M:%S %z"),
                    "system": f"{system_name()} {system_version()}",
                    "retention_days": days,
                    "environment": {
                        "os": py_platform.system(),
                        "release": py_platform.release(),
                        "machine": py_platform.machine(),
                        "python_version": py_platform.python_version(),
                    },
                    "privacy_note": "不包含账号 Cookie、登录态文件与浏览器配置目录；文字里的账号昵称已隐去，失败截图里可能看得到账号页面",
                    "account_count": len(account_health),
                    "accounts": account_health,
                    "included_log_files": included_files,
                    "included_engine_log_files": included_engine_files,
                    "included_failure_files": included_failure_files,
                    "job_log_count": len(sanitized_job_logs),
                    "system_log_count": len(sanitized_system_logs),
                    "recent_job_count": len(recent_jobs),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
    return buf.getvalue()
