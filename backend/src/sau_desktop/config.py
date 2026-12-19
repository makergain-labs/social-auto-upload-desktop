"""Configuration and secure filesystem helpers for SAU Desktop daemon."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17865
DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    "tauri://localhost",
    "https://tauri.localhost",
    "http://tauri.localhost",
)


def default_home_dir() -> Path:
    """Resolve the daemon state directory, honoring SAU_DESKTOP_HOME."""
    env_home = os.environ.get("SAU_DESKTOP_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".sau-desktop").resolve()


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
    def media_dir(self) -> Path:
        return self.home_dir / "media"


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
