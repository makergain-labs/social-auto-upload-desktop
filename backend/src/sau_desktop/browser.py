"""Local Chromium browser detection and isolated account profile management."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sau_desktop.config import ensure_secure_dir

ACCOUNT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

BROWSER_INSTALL_LINKS: dict[str, str] = {
    "chrome": "https://www.google.com/chrome/",
    "edge": "https://www.microsoft.com/edge",
    "brave": "https://brave.com/download/",
}

_MACOS_APP_BINARIES: dict[str, str] = {
    "Google Chrome.app": "Contents/MacOS/Google Chrome",
    "Microsoft Edge.app": "Contents/MacOS/Microsoft Edge",
    "Brave Browser.app": "Contents/MacOS/Brave Browser",
}


@dataclass(frozen=True)
class BrowserInfo:
    """Detected local Chromium-based browser executable."""

    kind: str
    name: str
    executable_path: str
    version: str | None = None


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _resolve_custom_executable(raw_path: str | Path) -> Path | None:
    candidate = Path(raw_path).expanduser()
    if _is_executable_file(candidate):
        return candidate
    if candidate.is_dir() and candidate.name in _MACOS_APP_BINARIES:
        inner = candidate / _MACOS_APP_BINARIES[candidate.name]
        if _is_executable_file(inner):
            return inner
    return None


def _probe_browser_version(executable: Path) -> str | None:
    try:
        completed = subprocess.run(
            [str(executable), "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    line = (completed.stdout or completed.stderr).strip().splitlines()
    return line[0].strip() if line else None


def _default_candidates(platform_name: str) -> list[tuple[str, str, list[Path]]]:
    home = Path.home()
    norm = platform_name.lower()

    if norm == "darwin":
        return [
            (
                "chrome",
                "Google Chrome",
                [
                    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                    home / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                ],
            ),
            (
                "edge",
                "Microsoft Edge",
                [
                    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                    home / "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                ],
            ),
            (
                "brave",
                "Brave Browser",
                [
                    Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
                    home / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                ],
            ),
        ]

    if norm == "windows":
        program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        program_files_x86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        local_app_data = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData/Local")))
        return [
            (
                "chrome",
                "Google Chrome",
                [
                    program_files / "Google/Chrome/Application/chrome.exe",
                    program_files_x86 / "Google/Chrome/Application/chrome.exe",
                    local_app_data / "Google/Chrome/Application/chrome.exe",
                ],
            ),
            (
                "edge",
                "Microsoft Edge",
                [
                    program_files / "Microsoft/Edge/Application/msedge.exe",
                    program_files_x86 / "Microsoft/Edge/Application/msedge.exe",
                    local_app_data / "Microsoft/Edge/Application/msedge.exe",
                ],
            ),
            (
                "brave",
                "Brave Browser",
                [
                    program_files / "BraveSoftware/Brave-Browser/Application/brave.exe",
                    program_files_x86 / "BraveSoftware/Brave-Browser/Application/brave.exe",
                    local_app_data / "BraveSoftware/Brave-Browser/Application/brave.exe",
                ],
            ),
        ]

    # Linux / POSIX fallback via PATH lookup.
    def _which_paths(names: tuple[str, ...]) -> list[Path]:
        found: list[Path] = []
        for name in names:
            resolved = shutil.which(name)
            if resolved:
                found.append(Path(resolved))
        return found

    return [
        ("chrome", "Google Chrome", _which_paths(("google-chrome", "google-chrome-stable"))),
        ("edge", "Microsoft Edge", _which_paths(("microsoft-edge", "microsoft-edge-stable"))),
        ("brave", "Brave Browser", _which_paths(("brave-browser", "brave"))),
    ]


def detect_browsers(
    custom_path: str | Path | None = None,
    *,
    platform_name: str | None = None,
    candidates: list[tuple[str, str, list[Path]]] | None = None,
    probe_version: bool = False,
) -> list[BrowserInfo]:
    """Detect available local Chromium browsers in strict priority order.

    Priority: custom_path (or SAU_CHROME_PATH) -> Chrome -> Edge -> Brave.
    Never downloads a browser.
    """
    results: list[BrowserInfo] = []
    seen_resolved: set[Path] = set()

    effective_custom = custom_path if custom_path is not None else os.environ.get("SAU_CHROME_PATH")
    if effective_custom:
        custom_exe = _resolve_custom_executable(effective_custom)
        if custom_exe is not None:
            resolved = custom_exe.resolve()
            seen_resolved.add(resolved)
            results.append(
                BrowserInfo(
                    kind="custom",
                    name="Custom Browser",
                    executable_path=str(custom_exe),
                    version=_probe_browser_version(custom_exe) if probe_version else None,
                )
            )

    browser_candidates = (
        candidates
        if candidates is not None
        else _default_candidates(platform_name or platform.system())
    )
    for kind, name, paths in browser_candidates:
        for candidate in paths:
            if not _is_executable_file(candidate):
                continue
            resolved = candidate.resolve()
            if resolved in seen_resolved:
                continue
            seen_resolved.add(resolved)
            results.append(
                BrowserInfo(
                    kind=kind,
                    name=name,
                    executable_path=str(candidate),
                    version=_probe_browser_version(candidate) if probe_version else None,
                )
            )

    return results


def detect_preferred_browser(
    custom_path: str | Path | None = None,
    *,
    platform_name: str | None = None,
    candidates: list[tuple[str, str, list[Path]]] | None = None,
    probe_version: bool = False,
) -> BrowserInfo | None:
    """Return the highest-priority detected browser, or None if none is installed."""
    detected = detect_browsers(
        custom_path=custom_path,
        platform_name=platform_name,
        candidates=candidates,
        probe_version=probe_version,
    )
    return detected[0] if detected else None


def validate_account_id(account_id: str) -> str:
    """Validate account_id so profile directory names can never traverse paths."""
    if not account_id or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError(
            "Invalid account_id: must start with alphanumeric and contain only "
            "alphanumeric characters, '_', or '-' (max 64 chars)"
        )
    return account_id


def ensure_account_profile_dir(profiles_root: Path, account_id: str) -> Path:
    """Create and enforce 0700 permissions on an isolated account profile directory."""
    safe_id = validate_account_id(account_id)
    root = ensure_secure_dir(Path(profiles_root), mode=0o700).resolve()
    profile_dir = ensure_secure_dir(root / safe_id, mode=0o700)
    resolved_profile = profile_dir.resolve()
    if resolved_profile.parent != root:
        raise ValueError(f"Profile directory escapes profiles root: {account_id}")
    return resolved_profile


class ProfileLockError(RuntimeError):
    """Raised when an account browser profile is already locked by another runner process."""


@contextmanager
def acquire_profile_lock(profile_dir: Path) -> Iterator[Path]:
    """Acquire an exclusive non-blocking advisory lock for an account profile (PR #294)."""
    profile = ensure_secure_dir(Path(profile_dir), mode=0o700)
    lock_path = profile / ".profile.lock"
    flags = os.O_CREAT | os.O_RDWR
    fd = os.open(lock_path, flags, 0o600)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError as exc:
                raise ProfileLockError(
                    f"Account profile is currently in use by another process: {profile}"
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError as exc:
                raise ProfileLockError(
                    f"Account profile is currently in use by another process: {profile}"
                ) from exc

        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        yield lock_path
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt

                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        os.close(fd)
