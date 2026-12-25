"""Local Chromium browser detection and isolated account profile management."""

from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sadou.config import ensure_secure_dir

ACCOUNT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# CLI/API-only platforms that do not need a persistent Chromium user_data_dir.
NON_BROWSER_PROFILE_PLATFORMS: frozenset[str] = frozenset({"bilibili", "x"})

DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES = 20 * 1024 * 1024
EPHEMERAL_CHROME_CACHE_PREFIX = "sau_chrome_cache_"

# Strictly regenerable top-level Chromium cache/component/telemetry directories.
# NEVER include identity/DPAPI files such as Local State, Last Version, First Run, or .sau_cookie_migrated.json.
CHROME_PROFILE_TOP_CACHE_DIRS: tuple[str, ...] = (
    "GraphiteDawnCache",
    "GrShaderCache",
    "ShaderCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "component_crx_cache",
    "CertificateRevocation",
    "ActorSafetyLists",
    "Safe Browsing",
    "OptimizationHints",
    "OptimizationGuideModelsManifest",
    "OptimizationGuidePredictionModels",
    "OnDeviceHeadSuggestModel",
    "Subresource Filter",
    "SafetyTips",
    "PKIMetadata",
    "Crowd Deny",
    "MEIPreload",
    "ZxcvbnData",
    "WidevineCdm",
    "MediaFoundationWidevineCdm",
    "Crashpad",
    "BrowserMetrics",
    "SwReporter",
    "ThirdPartyModuleList64",
    "ThirdPartyModuleList32",
    "AmountExtractionHeuristicRegexes",
    "AutofillStates",
    "ClientSidePhishing",
    "FileTypePolicies",
    "FirstPartySetsPreloaded",
    "Floc",
    "HistoryClusters",
    "Hyphenation",
    "MaskedDomainList",
    "OriginTrials",
    "PnaclTranslationCache",
    "PrivacySandboxAttestationsPreloaded",
    "ProbabilisticRevealTokenRegistry",
    "RecoveryImproved",
    "SSLErrorAssistant",
    "TpcdMetadata",
    "TrustTokenKeyCommitments",
    "WasmTtsEngine",
    "segmentation_platform",
)

CHROME_PROFILE_TOP_CACHE_FILES: tuple[str, ...] = (
    "BrowserMetrics-spare.pma",
)

# Strictly regenerable directories under browser_profile/Default.
# NEVER include Cookies, Network (Windows cookies live in Default/Network/Cookies), Local Storage,
# Session Storage, IndexedDB, Preferences, Secure Preferences, Login Data, Web Data, Storage,
# Sessions, Sessions_Encrypted, Extensions, or Service Worker/Database.
CHROME_DEFAULT_CACHE_DIRS: tuple[tuple[str, ...], ...] = (
    ("Cache",),
    ("Code Cache",),
    ("GPUCache",),
    ("DawnGraphiteCache",),
    ("DawnWebGPUCache",),
    ("GrShaderCache",),
    ("ShaderCache",),
    ("Media Cache",),
    ("Application Cache",),
    ("Shared Dictionary",),
    ("blob_storage",),
    ("VideoDecodeStats",),
    ("Site Characteristics Database",),
    ("BudgetDatabase",),
    ("JumpListIconsRecentClosed",),
    ("JumpListIconsMostVisited",),
    ("Service Worker", "CacheStorage"),
    ("Service Worker", "ScriptCache"),
)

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


def windows_no_window_flags(extra: int = 0) -> int:
    """Attach CREATE_NO_WINDOW on Windows so background subprocesses never flash consoles."""
    if os.name == "nt":
        return extra | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return extra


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
    run_kwargs: dict[str, object] = {
        "check": False,
        "capture_output": True,
        "text": True,
        "timeout": 3,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = windows_no_window_flags()
    try:
        completed = subprocess.run(
            [str(executable), "--version"],
            **run_kwargs,  # type: ignore[arg-type]
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    line = (completed.stdout or completed.stderr).strip().splitlines()
    return line[0].strip() if line else None


_CHROME_MAJOR_CACHE: dict[str, str] = {}
_CHROME_MAJOR_RE = re.compile(r"(\d+)\.\d+\.\d+")


def build_desktop_chrome_user_agent(
    executable_path: str | Path | None = None,
    *,
    platform_name: str | None = None,
) -> str:
    """Return a clean desktop Chrome User-Agent without the HeadlessChrome token."""
    major = "136"
    if executable_path:
        exe_path = Path(executable_path)
        cache_key = str(exe_path.resolve()) if exe_path.exists() else str(exe_path)
        cached = _CHROME_MAJOR_CACHE.get(cache_key)
        if cached:
            major = cached
        else:
            version_text = _probe_browser_version(exe_path)
            match = _CHROME_MAJOR_RE.search(version_text or "")
            if match:
                major = match.group(1)
                _CHROME_MAJOR_CACHE[cache_key] = major

    norm_plat = (platform_name or platform.system()).lower()
    if norm_plat == "darwin":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif norm_plat == "windows":
        os_token = "Windows NT 10.0; Win64; x64"
    else:
        os_token = "X11; Linux x86_64"
    return (
        f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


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


def _revision_sort_key(dir_name: str) -> tuple[int, int, str]:
    m = re.search(r"-(\d+)$", dir_name)
    if m:
        return (1, int(m.group(1)), dir_name)
    return (0, 0, dir_name)


def detect_playwright_headless_shell(
    *,
    platform_name: str | None = None,
    arch_name: str | None = None,
    cache_roots: list[Path] | None = None,
) -> Path | None:
    """Locate an installed Playwright/Patchright chrome-headless-shell binary if present."""
    norm_plat = (platform_name or platform.system()).lower()
    norm_arch = (arch_name or platform.machine()).lower()

    if cache_roots is not None:
        roots = [Path(r).expanduser() for r in cache_roots]
    else:
        roots = []
        env_pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
        if env_pw and env_pw != "0":
            roots.append(Path(env_pw).expanduser())
        home = Path.home()
        if norm_plat == "darwin":
            roots.append(home / "Library/Caches/ms-playwright")
        elif norm_plat == "windows":
            local_app_data = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData/Local")))
            roots.append(local_app_data / "ms-playwright")
        else:
            roots.append(home / ".cache/ms-playwright")

    if norm_plat == "darwin":
        if norm_arch in {"arm64", "aarch64"}:
            rel_candidates = (
                "chrome-headless-shell-mac-arm64/chrome-headless-shell",
                "chrome-headless-shell-mac-x64/chrome-headless-shell",
                "chrome-mac/headless_shell",
            )
        else:
            rel_candidates = (
                "chrome-headless-shell-mac-x64/chrome-headless-shell",
                "chrome-headless-shell-mac-arm64/chrome-headless-shell",
                "chrome-mac/headless_shell",
            )
    elif norm_plat == "windows":
        rel_candidates = (
            "chrome-headless-shell-win64/chrome-headless-shell.exe",
            "chrome-win/headless_shell.exe",
        )
    else:
        rel_candidates = (
            "chrome-headless-shell-linux64/chrome-headless-shell",
            "chrome-linux/headless_shell",
        )

    for root in roots:
        try:
            if not root.is_dir():
                continue
            entries = [
                p for p in root.iterdir() if p.is_dir() and p.name.startswith("chromium_headless_shell-")
            ]
        except OSError:
            continue
        entries.sort(key=lambda p: _revision_sort_key(p.name), reverse=True)
        for entry in entries:
            for rel in rel_candidates:
                candidate = entry / rel
                is_usable = candidate.is_file() if norm_plat == "windows" else _is_executable_file(candidate)
                if is_usable:
                    return candidate
    return None


def resolve_headless_browser_executable(
    fallback_executable: str | None = None,
    *,
    custom_headless_path: str | Path | None = None,
    use_headless_shell: bool | None = None,
    platform_name: str | None = None,
    cache_roots: list[Path] | None = None,
) -> str | None:
    """Resolve optional executable override for headless-only runs.

    Priority: custom_headless_path (or SAU_HEADLESS_CHROME_PATH) ->
    Playwright chrome-headless-shell (enabled by SAU_USE_HEADLESS_SHELL=1, or
    automatically on macOS when installed unless SAU_USE_HEADLESS_SHELL=0, to
    avoid Dock icon bouncing) -> fallback_executable.
    """
    norm_plat = (platform_name or platform.system()).lower()
    raw_custom = (
        str(custom_headless_path)
        if custom_headless_path is not None
        else os.environ.get("SAU_HEADLESS_CHROME_PATH", "")
    ).strip()
    if raw_custom:
        resolved = _resolve_custom_executable(raw_custom)
        if resolved is not None:
            return str(resolved)
        direct = Path(raw_custom).expanduser()
        if _is_executable_file(direct):
            return str(direct)

    raw_env = os.environ.get("SAU_USE_HEADLESS_SHELL", "").strip().lower()
    if use_headless_shell is not None:
        want_shell = bool(use_headless_shell)
    elif raw_env in {"1", "true", "yes", "on"}:
        want_shell = True
    elif raw_env in {"0", "false", "no", "off"}:
        want_shell = False
    else:
        want_shell = norm_plat == "darwin"

    if want_shell:
        shell_path = detect_playwright_headless_shell(
            platform_name=platform_name,
            cache_roots=cache_roots,
        )
        if shell_path is not None:
            return str(shell_path)

    return fallback_executable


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


def read_chromium_singleton_pid(user_data_dir: Path) -> int | None:
    """Return the live PID holding Chromium's SingletonLock symlink, if any."""
    if os.name == "nt":
        return None
    lock_link = Path(user_data_dir) / "SingletonLock"
    try:
        if not lock_link.is_symlink():
            return None
        target = os.readlink(lock_link)
    except OSError:
        return None
    if "-" not in target:
        return None
    raw_pid = target.rsplit("-", 1)[-1].strip()
    if not raw_pid.isdigit():
        return None
    pid = int(raw_pid)
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
        return pid
    except (ProcessLookupError, PermissionError, OSError):
        return None


def is_chromium_profile_locked(user_data_dir: Path) -> bool:
    """Fail-closed check whether Chromium's SingletonLock is held or unreadable."""
    if os.name == "nt":
        return False
    lock_link = Path(user_data_dir) / "SingletonLock"
    try:
        exists_or_link = lock_link.is_symlink() or lock_link.exists()
    except OSError:
        return True
    if not exists_or_link:
        return False
    try:
        if not lock_link.is_symlink():
            return True
        target = os.readlink(lock_link)
    except OSError:
        return True
    if "-" not in target:
        return True
    raw_pid = target.rsplit("-", 1)[-1].strip()
    if not raw_pid.isdigit():
        return True
    pid = int(raw_pid)
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def is_browser_profile_in_use(user_data_dir: Path) -> bool:
    """Cross-platform check whether a Chromium user_data_dir is currently locked."""
    if os.name != "nt":
        return is_chromium_profile_locked(user_data_dir)
    lockfile = Path(user_data_dir) / "lockfile"
    try:
        if not lockfile.exists():
            return False
    except OSError:
        return True
    try:
        with lockfile.open("r+b"):
            return False
    except FileNotFoundError:
        return False
    except (PermissionError, OSError):
        return True


def _clear_readonly_and_retry(func: object, path: str, _exc_info: object) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    if callable(func):
        func(path)


def _rmtree_cross_platform(target: Path, *, retries: int = 3, delay: float = 0.2) -> bool:
    """Remove a directory tree cleanly on macOS and Windows (handles read-only bits and handle release lag)."""
    if target.is_symlink():
        try:
            target.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    if not target.exists():
        return True
    if not target.is_dir():
        try:
            try:
                os.chmod(target, stat.S_IWRITE)
            except OSError:
                pass
            target.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(target, onexc=_clear_readonly_and_retry)
            else:
                shutil.rmtree(target, onerror=_clear_readonly_and_retry)
            return True
        except FileNotFoundError:
            return True
        except (PermissionError, OSError):
            if attempt + 1 >= attempts:
                return False
            time.sleep(max(0.05, delay))
    return not target.exists()


def create_ephemeral_chrome_cache_dir(prefix: str = EPHEMERAL_CHROME_CACHE_PREFIX) -> Path:
    """Create a private per-session OS temp directory for Chrome disk cache."""
    cache_dir = Path(tempfile.mkdtemp(prefix=prefix))
    if os.name != "nt":
        try:
            os.chmod(cache_dir, 0o700)
        except OSError:
            pass
    return cache_dir


def cleanup_ephemeral_chrome_cache_dir(
    cache_dir: Path | str | None,
    *,
    retries: int = 3,
    delay: float = 0.25,
) -> bool:
    """Best-effort cross-platform removal of an ephemeral Chrome disk cache directory."""
    if not cache_dir:
        return True
    path = Path(cache_dir)
    if not path.exists() and not path.is_symlink():
        return True
    return _rmtree_cross_platform(path, retries=retries, delay=delay)


def _path_size_bytes(path: Path) -> int:
    """Safely sum regular file sizes under path, ignoring symlinks and OSErrors."""
    try:
        if path.is_symlink():
            return 0
        if path.is_file():
            return path.stat().st_size
        if not path.is_dir():
            return 0
    except OSError:
        return 0
    total = 0
    stack: list[Path] = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def prune_stale_ephemeral_chrome_caches(max_age_seconds: int = 6 * 3600) -> dict[str, int]:
    """Remove abandoned ephemeral Chrome cache dirs left in OS temp dir after crashes."""
    cleaned = 0
    freed_bytes = 0
    tmp_root = Path(tempfile.gettempdir())
    if not tmp_root.is_dir():
        return {"cleaned_temp_caches": 0, "freed_bytes": 0}
    cutoff = time.time() - max(0, int(max_age_seconds))
    try:
        resolved_root = tmp_root.resolve()
        children = list(tmp_root.iterdir())
    except OSError:
        return {"cleaned_temp_caches": 0, "freed_bytes": 0}
    for child in children:
        if not child.name.startswith(EPHEMERAL_CHROME_CACHE_PREFIX):
            continue
        try:
            if child.is_symlink() or not child.is_dir():
                continue
            resolved = child.resolve()
            if not resolved.is_relative_to(resolved_root):
                continue
            st = resolved.stat()
            if st.st_mtime >= cutoff:
                continue
        except OSError:
            continue
        before = _path_size_bytes(resolved)
        removed = _rmtree_cross_platform(resolved, retries=2, delay=0.1)
        after = 0 if removed else _path_size_bytes(resolved)
        if removed or after < before:
            cleaned += 1
            freed_bytes += max(0, before - after)
    return {"cleaned_temp_caches": cleaned, "freed_bytes": freed_bytes}


def build_lean_chrome_args(
    cache_dir: Path | str | None = None,
    *,
    max_cache_bytes: int = DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES,
    include_component_flags: bool = True,
) -> list[str]:
    """Build cross-platform Chromium flags that keep disk cache out of account profiles."""
    args: list[str] = []
    if cache_dir:
        resolved_cache = str(Path(cache_dir).expanduser().resolve())
        args.append(f"--disk-cache-dir={resolved_cache}")
    cap = max(1024 * 1024, int(max_cache_bytes))
    args.append(f"--disk-cache-size={cap}")
    args.append(f"--media-cache-size={cap}")
    if include_component_flags:
        args.append("--disable-component-update")
    return args


def merge_chrome_args(existing_args: list[str] | None, extra_args: list[str]) -> list[str]:
    """Append extra Chromium flags without duplicating any existing flag prefix."""
    merged = list(existing_args or [])
    present_keys = {str(a).split("=", 1)[0] for a in merged if isinstance(a, str)}
    for arg in extra_args:
        key = arg.split("=", 1)[0]
        if key not in present_keys:
            merged.append(arg)
            present_keys.add(key)
    return merged


def _iter_prunable_profile_targets(browser_profile: Path) -> list[Path]:
    """Return existing, non-symlink, strictly regenerable cache targets inside browser_profile."""
    try:
        if browser_profile.is_symlink() or not browser_profile.is_dir():
            return []
        root = browser_profile.resolve()
    except OSError:
        return []

    candidates: list[Path] = []
    for name in CHROME_PROFILE_TOP_CACHE_DIRS:
        candidates.append(root / name)
    for name in CHROME_PROFILE_TOP_CACHE_FILES:
        candidates.append(root / name)
    default_dir = root / "Default"
    try:
        if default_dir.is_dir() and not default_dir.is_symlink():
            for segments in CHROME_DEFAULT_CACHE_DIRS:
                candidates.append(default_dir.joinpath(*segments))
    except OSError:
        pass

    targets: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        try:
            if cand.is_symlink() or not cand.exists():
                continue
            resolved = cand.resolve()
            if not resolved.is_relative_to(root) or resolved == root:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            targets.append(resolved)
        except OSError:
            continue
    return targets


def estimate_browser_profile_cache_bytes(browser_profile: Path) -> int:
    """Estimate safely reclaimable cache/component bytes inside a browser_profile directory."""
    total = 0
    for target in _iter_prunable_profile_targets(browser_profile):
        total += _path_size_bytes(target)
    return total


def prune_browser_profile_caches(browser_profile: Path) -> dict[str, int]:
    """Safely remove regenerable cache/component dirs inside browser_profile without touching auth."""
    try:
        if browser_profile.is_symlink() or not browser_profile.is_dir():
            return {"deleted_entries": 0, "freed_bytes": 0, "skipped_locked": 0}
    except OSError:
        return {"deleted_entries": 0, "freed_bytes": 0, "skipped_locked": 0}

    if is_browser_profile_in_use(browser_profile):
        return {"deleted_entries": 0, "freed_bytes": 0, "skipped_locked": 1}

    deleted_entries = 0
    freed_bytes = 0
    for target in _iter_prunable_profile_targets(browser_profile):
        before = _path_size_bytes(target)
        removed = _rmtree_cross_platform(target, retries=3, delay=0.2)
        after = 0 if (removed and not target.exists()) else _path_size_bytes(target)
        if removed or after < before:
            deleted_entries += 1
            freed_bytes += max(0, before - after)
    return {"deleted_entries": deleted_entries, "freed_bytes": freed_bytes, "skipped_locked": 0}


def parse_proxy_url(proxy_url: str | None, *, allow_auth: bool = True) -> dict[str, str] | None:
    """Validate and normalize a proxy URL with proper IPv6 bracket handling."""
    from urllib.parse import urlsplit, urlunsplit

    raw = (proxy_url or "").strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if not allow_auth and (parts.username or parts.password):
        raise ValueError(
            "海外纯净原生登录（Chrome）不支持带用户名/密码的代理地址，已阻止启动以避免直连绕行；"
            "请改用本机无鉴权代理（如 http://127.0.0.1:7890）后重试"
        )
    scheme = (parts.scheme or "").lower()
    if not scheme or not parts.hostname:
        raise ValueError(f"代理地址格式无效：{raw}")
    allowed = {"http", "https", "socks4", "socks5", "socks5h"}
    if scheme not in allowed:
        raise ValueError(f"不支持的代理协议：{parts.scheme}")
    if not allow_auth and scheme == "socks5h":
        # Chrome --proxy-server=socks5:// already resolves DNS remotely over SOCKS5.
        scheme = "socks5"
    hostname = parts.hostname
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    netloc = f"{hostname}:{parts.port}" if parts.port else hostname
    cfg: dict[str, str] = {"server": urlunsplit((scheme, netloc, "", "", ""))}
    if parts.username:
        cfg["username"] = parts.username
    if parts.password:
        cfg["password"] = parts.password
    return cfg


def check_chrome_profile_compatibility(
    chrome_executable: str | Path | None,
    user_data_dir: Path,
) -> None:
    """On macOS, prevent an older Chrome from opening/corrupting a newer persistent profile."""
    if sys.platform != "darwin" or not chrome_executable:
        return
    exe = Path(chrome_executable)
    if "chrome" not in exe.name.lower():
        return
    plist_path = exe.parent.parent / "Info.plist"
    try:
        with plist_path.open("rb") as fh:
            info = plistlib.load(fh)
        installed_raw = str(info.get("CFBundleShortVersionString") or "")
        installed_major = int(installed_raw.split(".", 1)[0])
    except (OSError, plistlib.InvalidFileException, ValueError):
        return

    versions: list[str] = []
    try:
        lv = (Path(user_data_dir) / "Last Version").read_text(encoding="utf-8").strip()
        if lv:
            versions.append(lv)
    except (OSError, UnicodeError):
        pass
    try:
        prefs_path = Path(user_data_dir) / "Default" / "Preferences"
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        cbv = prefs.get("profile", {}).get("created_by_version")
        if cbv:
            versions.append(str(cbv))
    except (OSError, ValueError, AttributeError):
        pass

    majors: list[int] = []
    for ver in versions:
        m = re.match(r"^(\d+)\.", ver.strip())
        if m:
            majors.append(int(m.group(1)))
    if majors and max(majors) > installed_major:
        raise ValueError(
            f"该账号的浏览器登录空间需要 Chrome {max(majors)} 或更新版本，"
            f"当前本机为 {installed_major}，请升级 Chrome 后重试"
        )


def profile_dir_identity_key(profile_dir: str | Path) -> str:
    """Return a canonical identity key matching case-insensitive or symlinked aliases."""
    path = Path(profile_dir).expanduser()
    try:
        st = path.stat()
    except OSError:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        return "path:" + os.path.normcase(str(resolved))
    if os.name == "nt":
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        return "path:" + os.path.normcase(str(resolved))
    return f"ino:{st.st_dev}:{st.st_ino}"


def create_unique_account_profile_dir(profiles_root: Path) -> Path:
    """Atomically allocate a fresh non-reusable 0700 profile directory."""
    root = ensure_secure_dir(Path(profiles_root), mode=0o700).resolve()
    for _ in range(32):
        candidate = root / f"prof_{uuid.uuid4().hex[:16]}"
        try:
            os.mkdir(candidate, 0o700)
        except FileExistsError:
            continue
        if os.name != "nt":
            try:
                os.chmod(candidate, 0o700)
            except OSError:
                pass
        resolved = candidate.resolve()
        if resolved.parent != root:
            raise ValueError(f"Profile directory escapes profiles root: {candidate}")
        return resolved
    raise RuntimeError("Failed to allocate a unique account profile directory")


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


def should_enable_chromium_sandbox() -> bool:
    """Enable Chrome's OS sandbox on desktop (macOS/Windows) and non-root non-container Linux."""
    override = os.environ.get("SAU_CHROMIUM_SANDBOX", "").strip().lower()
    if override in {"1", "true", "yes", "on"}:
        return True
    if override in {"0", "false", "no", "off"}:
        return False
    if sys.platform == "darwin" or os.name == "nt":
        return True
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid) and geteuid() == 0:
        return False
    if Path("/.dockerenv").exists():
        return False
    return True
