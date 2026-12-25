"""Configuration and secure filesystem helpers for Sadou daemon."""

from __future__ import annotations

import ctypes
import os
import plistlib
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17865
DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    "tauri://localhost",
    "https://tauri.localhost",
    "http://tauri.localhost",
    "sadou://app",
)


def _path_exists_safely(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def default_home_dir() -> Path:
    """Resolve the daemon state directory, honoring SADOU_HOME (fallback SAU_DESKTOP_HOME)."""
    env_home = (os.environ.get("SADOU_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    legacy_env = (os.environ.get("SAU_DESKTOP_HOME") or "").strip()
    if legacy_env:
        return Path(legacy_env).expanduser().resolve()
    primary = Path.home() / ".sadou"
    legacy = Path.home() / ".sau-desktop"
    if not _path_exists_safely(primary) and _path_exists_safely(legacy):
        return legacy.resolve()
    return primary.resolve()


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the local Python daemon."""

    home_dir: Path = field(default_factory=default_home_dir)
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS

    @property
    def db_path(self) -> Path:
        return self.home_dir / "state.db"

    @property
    def token_path(self) -> Path:
        return self.home_dir / "daemon.token"

    @property
    def daemon_info_path(self) -> Path:
        return self.home_dir / "daemon.json"

    @property
    def profiles_dir(self) -> Path:
        return self.home_dir / "profiles"

    @property
    def logs_dir(self) -> Path:
        return self.home_dir / "logs"

    @property
    def engine_logs_dir(self) -> Path:
        return self.home_dir / "engine-runtime" / "logs"

    @property
    def failures_dir(self) -> Path:
        return self.logs_dir / "failures"

    @property
    def media_dir(self) -> Path:
        return self.home_dir / "media"

    @property
    def updates_dir(self) -> Path:
        return self.home_dir / "updates"

    @property
    def backups_dir(self) -> Path:
        return self.home_dir / "backups"

    @property
    def evidence_dir(self) -> Path:
        return self.home_dir / "evidence"

    @property
    def selector_registry_override_path(self) -> Path:
        return self.home_dir / "selector_registry.json"

    @property
    def browser_config_path(self) -> Path:
        return self.home_dir / "browser_config.json"


def exclude_from_macos_backup(path: Path) -> None:
    """Mark a cache/log directory as excluded from macOS Time Machine backups (best-effort)."""
    if sys.platform != "darwin":
        return
    try:
        if not path.exists():
            return
        libc = ctypes.CDLL("/usr/lib/libc.dylib")
        setxattr = libc.setxattr
        setxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        setxattr.restype = ctypes.c_int
        value = plistlib.dumps("com.apple.backupd", fmt=plistlib.FMT_BINARY)
        setxattr(
            os.fsencode(str(path)),
            b"com.apple.metadata:com_apple_backup_excludeItem",
            value,
            len(value),
            0,
            0,
        )
    except Exception:
        return


def configure_utf8_stdio() -> None:
    """Force UTF-8 encoding on standard streams so Windows consoles never crash on CJK/emoji."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def ensure_secure_dir(path: Path, mode: int = 0o700) -> Path:
    """Create directory if needed and explicitly enforce POSIX permissions where supported."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path, mode)
    return path


def write_secure_file(path: Path, content: str, mode: int = 0o600) -> Path:
    """Atomically write UTF-8 text to a file with strict POSIX permissions where supported."""
    ensure_secure_dir(path.parent, mode=0o700)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(tmp_path, flags, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return path
