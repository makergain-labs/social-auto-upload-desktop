#!/usr/bin/env python3
"""Developer helper for inspecting and cleaning up project-scoped Chrome processes."""

from __future__ import annotations

import argparse
import os
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path

# Allow running directly with `python3 scripts/dev_chrome_helper.py`.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_SRC = _REPO_ROOT / "backend" / "src"
if _BACKEND_SRC.is_dir() and str(_BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(_BACKEND_SRC))

try:
    from sadou.browser import (
        detect_playwright_headless_shell,
        detect_preferred_browser,
        resolve_headless_browser_executable,
        windows_no_window_flags,
    )
except Exception:  # pragma: no cover - fallback when run outside backend venv
    detect_playwright_headless_shell = None  # type: ignore[assignment]
    detect_preferred_browser = None  # type: ignore[assignment]
    resolve_headless_browser_executable = None  # type: ignore[assignment]

    def windows_no_window_flags(extra: int = 0) -> int:
        if os.name == "nt":
            return extra | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return extra


def _default_profiles_dir() -> Path:
    env_home = (os.environ.get("SADOU_HOME") or "").strip() or (
        os.environ.get("SAU_DESKTOP_HOME") or ""
    ).strip()
    if env_home:
        home_dir = Path(env_home).expanduser().resolve()
    else:
        primary = Path.home() / ".sadou"
        legacy = Path.home() / ".sau-desktop"
        try:
            use_legacy = not primary.exists() and legacy.exists()
        except OSError:
            use_legacy = False
        home_dir = (legacy if use_legacy else primary).resolve()
    return (home_dir / "profiles").resolve()


def _fallback_detect_headless_shell() -> Path | None:
    if detect_playwright_headless_shell is not None:
        return detect_playwright_headless_shell()
    sys_name = platform.system().lower()
    arch_name = platform.machine().lower()
    home = Path.home()
    roots: list[Path] = []
    env_pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_pw and env_pw != "0":
        roots.append(Path(env_pw).expanduser())
    if sys_name == "darwin":
        roots.append(home / "Library/Caches/ms-playwright")
        rels = (
            ("chrome-headless-shell-mac-arm64/chrome-headless-shell", "chrome-headless-shell-mac-x64/chrome-headless-shell")
            if arch_name in {"arm64", "aarch64"}
            else ("chrome-headless-shell-mac-x64/chrome-headless-shell", "chrome-headless-shell-mac-arm64/chrome-headless-shell")
        )
    elif sys_name == "windows":
        roots.append(Path(os.environ.get("LOCALAPPDATA", str(home / "AppData/Local"))) / "ms-playwright")
        rels = ("chrome-headless-shell-win64/chrome-headless-shell.exe", "chrome-win/headless_shell.exe")
    else:
        roots.append(home / ".cache/ms-playwright")
        rels = ("chrome-headless-shell-linux64/chrome-headless-shell", "chrome-linux/headless_shell")
    for root in roots:
        if not root.is_dir():
            continue
        for entry in sorted(
            (p for p in root.iterdir() if p.is_dir() and p.name.startswith("chromium_headless_shell-")),
            key=lambda p: p.name,
            reverse=True,
        ):
            for rel in rels:
                cand = entry / rel
                if cand.is_file():
                    return cand
    return None


def _is_browser_cmdline(cmdline: str) -> bool:
    low = cmdline.lower()
    return any(
        token in low
        for token in (
            "google chrome",
            "chrome-headless-shell",
            "headless_shell",
            "chrome.exe",
            "msedge.exe",
            "brave.exe",
            "microsoft edge",
            "brave browser",
            "chromium",
        )
    )


def _list_project_chrome_processes(profiles_dir: Path) -> tuple[list[tuple[int, str]], str | None]:
    """Return ([(pid, cmdline), ...], error_message). Strictly scoped to profiles_dir."""
    profile_markers = {str(profiles_dir)}
    try:
        profile_markers.add(os.path.normcase(str(profiles_dir.resolve())))
    except OSError:
        pass
    profile_markers.add(str(profiles_dir).replace("\\", "/"))
    self_pid = os.getpid()
    matches: list[tuple[int, str]] = []

    if os.name == "nt":
        ps_cmd = [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)\t$($_.CommandLine)\" }",
        ]
        try:
            proc = subprocess.run(
                ps_cmd,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                creationflags=windows_no_window_flags(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return [], f"无法列出 Windows 进程：{exc}"
        if proc.returncode != 0:
            return [], f"PowerShell 查询进程失败（exit_code={proc.returncode}）：{proc.stderr.strip()}"
        for line in proc.stdout.splitlines():
            if "\t" not in line:
                continue
            pid_str, cmdline = line.split("\t", 1)
            try:
                pid = int(pid_str.strip())
            except ValueError:
                continue
            if pid <= 0 or pid == self_pid or not cmdline.strip():
                continue
            low_cmd = cmdline.lower().replace("\\", "/")
            if "--user-data-dir=" not in low_cmd or not _is_browser_cmdline(cmdline):
                continue
            if any(m.lower().replace("\\", "/") in low_cmd for m in profile_markers):
                matches.append((pid, cmdline.strip()))
        return matches, None

    try:
        proc = subprocess.run(
            ["ps", "-Ao", "pid=,args="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except PermissionError as exc:
        return [], f"当前沙箱/系统权限不允许执行 ps（{exc}）；请在普通终端中运行该命令。"
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"无法列出进程：{exc}"
    if proc.returncode != 0:
        return [], f"ps 执行失败（exit_code={proc.returncode}）：{proc.stderr.strip()}"
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        cmdline = parts[1]
        if pid <= 0 or pid == self_pid:
            continue
        if "--user-data-dir=" not in cmdline or not _is_browser_cmdline(cmdline):
            continue
        if any(m in cmdline for m in profile_markers):
            matches.append((pid, cmdline))
    return matches, None


def _cmd_status(_args: argparse.Namespace) -> int:
    profiles_dir = _default_profiles_dir()
    preferred = detect_preferred_browser() if detect_preferred_browser is not None else None
    shell_path = _fallback_detect_headless_shell()
    resolved_headless = (
        resolve_headless_browser_executable(preferred.executable_path if preferred else None)
        if resolve_headless_browser_executable is not None
        else (str(shell_path) if shell_path else None)
    )
    print(f"OS: {platform.system()} ({platform.machine()})")
    print(f"Profiles dir: {profiles_dir}")
    print(
        f"Default browser: {preferred.name} ({preferred.executable_path})"
        if preferred is not None
        else "Default browser: <not detected>"
    )
    print(f"SAU_HEADLESS_CHROME_PATH: {os.environ.get('SAU_HEADLESS_CHROME_PATH', '') or '<unset>'}")
    print(f"SAU_USE_HEADLESS_SHELL: {os.environ.get('SAU_USE_HEADLESS_SHELL', '') or '<unset>'}")
    print(f"SAU_MAX_CONCURRENCY: {os.environ.get('SAU_MAX_CONCURRENCY', '') or '<unset (default 2)>'}")
    print(
        f"Playwright chrome-headless-shell: {shell_path}"
        if shell_path is not None
        else "Playwright chrome-headless-shell: <not installed>"
    )
    print(f"Effective headless executable: {resolved_headless or '<default>'}")
    procs, err = _list_project_chrome_processes(profiles_dir)
    if err:
        print(f"Project Chrome processes: <unavailable: {err}>")
    elif not procs:
        print("Project Chrome processes: 0")
    else:
        print(f"Project Chrome processes: {len(procs)}")
        for pid, cmdline in procs:
            print(f"  - PID {pid}: {cmdline[:180]}")
    return 0


def _cmd_cleanup(args: argparse.Namespace) -> int:
    profiles_dir = _default_profiles_dir()
    procs, err = _list_project_chrome_processes(profiles_dir)
    if err:
        print(f"[warn] {err}")
        return 0 if args.dry_run else 1
    if not procs:
        print(f"No project-scoped Chrome processes found under {profiles_dir}")
        return 0
    print(f"Found {len(procs)} project-scoped Chrome process(es) under {profiles_dir}:")
    for pid, cmdline in procs:
        print(f"  - PID {pid}: {cmdline[:180]}")
    if args.dry_run:
        print("Dry run: no processes were terminated.")
        return 0

    if os.name == "nt":
        for pid, _ in procs:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                creationflags=windows_no_window_flags(),
            )
        print(f"Terminated {len(procs)} process tree(s).")
        return 0

    for pid, _ in procs:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    deadline = time.monotonic() + 3.0
    alive: list[int] = []
    while time.monotonic() < deadline:
        alive = []
        for pid, _ in procs:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except ProcessLookupError:
                pass
            except (PermissionError, OSError):
                pass
        if not alive:
            break
        time.sleep(0.1)
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    print(f"Terminated {len(procs)} process(es) (force-killed: {len(alive)}).")
    return 0


def _cmd_env(_args: argparse.Namespace) -> int:
    shell_path = _fallback_detect_headless_shell()
    if shell_path is None:
        print("# 1) 安装 chrome-headless-shell（首次只需执行一次）:")
        print("uv run --directory backend patchright install chromium-headless-shell")
        print()
    print("# macOS / Linux (zsh / bash):")
    print("export SAU_USE_HEADLESS_SHELL=1")
    print("export SAU_MAX_CONCURRENCY=1")
    print()
    print("# Windows (PowerShell):")
    print('$env:SAU_USE_HEADLESS_SHELL = "1"')
    print('$env:SAU_MAX_CONCURRENCY = "1"')
    print()
    print("# 可选：显式指定无头浏览器路径（优先级高于 SAU_USE_HEADLESS_SHELL）")
    if shell_path is not None:
        print(f'export SAU_HEADLESS_CHROME_PATH="{shell_path}"')
    else:
        print('# export SAU_HEADLESS_CHROME_PATH="/path/to/chrome-headless-shell"')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect and clean up project-scoped Chrome processes and dev env flags."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show browser config, headless shell status, and project Chrome processes.")
    p_clean = sub.add_parser("cleanup", help="Terminate only Chrome processes using this project's profiles dir.")
    p_clean.add_argument("--dry-run", action="store_true", help="List matching processes without terminating.")
    sub.add_parser("env", help="Print copy-pasteable shell snippets for quiet local debugging.")
    args = parser.parse_args(argv)
    if args.command == "status":
        return _cmd_status(args)
    if args.command == "cleanup":
        return _cmd_cleanup(args)
    if args.command == "env":
        return _cmd_env(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
