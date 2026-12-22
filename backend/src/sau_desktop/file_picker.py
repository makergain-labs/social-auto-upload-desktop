"""Native OS file/folder picker returning original local paths (zero-copy)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from sau_desktop.browser import windows_no_window_flags


def _normalize_extensions(extensions: list[str] | None) -> list[str]:
    if not extensions:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in extensions:
        ext = str(raw or "").strip().lower().lstrip(".")
        if ext and ext.isalnum() and ext not in seen:
            seen.add(ext)
            out.append(ext)
    return out


def _collect_dir_files(root: Path, extensions: list[str]) -> list[str]:
    ext_set = {f".{e}" for e in extensions}
    collected: list[str] = []
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            p = Path(current) / fname
            if ext_set and p.suffix.lower() not in ext_set:
                continue
            if p.is_file():
                collected.append(str(p.resolve()))
    return collected


def _pick_macos(
    *,
    multiple: bool,
    directory: bool,
    title: str,
    extensions: list[str],
) -> dict[str, Any]:
    if directory:
        script = (
            "on run argv\n"
            "  set promptText to item 1 of argv\n"
            "  set chosenFolder to choose folder with prompt promptText\n"
            "  return POSIX path of chosenFolder\n"
            "end run"
        )
        args = ["osascript", "-e", script, title]
    else:
        script = (
            "on run argv\n"
            "  set promptText to item 1 of argv\n"
            "  set multiFlag to (item 2 of argv) is \"1\"\n"
            "  set extList to {}\n"
            "  if (count of argv) > 2 then\n"
            "    set extList to items 3 thru (count of argv) of argv\n"
            "  end if\n"
            "  if (count of extList) > 0 then\n"
            "    if multiFlag then\n"
            "      set chosen to choose file with prompt promptText of type extList with multiple selections allowed\n"
            "    else\n"
            "      set chosen to choose file with prompt promptText of type extList\n"
            "    end if\n"
            "  else\n"
            "    if multiFlag then\n"
            "      set chosen to choose file with prompt promptText with multiple selections allowed\n"
            "    else\n"
            "      set chosen to choose file with prompt promptText\n"
            "    end if\n"
            "  end if\n"
            "  if class of chosen is list then\n"
            "    set outLines to \"\"\n"
            "    repeat with f in chosen\n"
            "      set outLines to outLines & (POSIX path of f) & linefeed\n"
            "    end repeat\n"
            "    return outLines\n"
            "  else\n"
            "    return POSIX path of chosen\n"
            "  end if\n"
            "end run"
        )
        args = ["osascript", "-e", script, title, "1" if multiple else "0", *extensions]

    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {"supported": False, "cancelled": False, "paths": [], "root_dir": None}

    if proc.returncode != 0:
        err = (proc.stderr or "") + (proc.stdout or "")
        if "-128" in err or "User canceled" in err or "用户已取消" in err:
            return {"supported": True, "cancelled": True, "paths": [], "root_dir": None}
        return {"supported": False, "cancelled": False, "paths": [], "root_dir": None}

    if directory:
        raw_dir = (proc.stdout or "").strip()
        if not raw_dir:
            return {"supported": True, "cancelled": True, "paths": [], "root_dir": None}
        root = Path(raw_dir).expanduser().resolve()
        if not root.is_dir():
            return {"supported": True, "cancelled": True, "paths": [], "root_dir": None}
        files = _collect_dir_files(root, extensions)
        return {
            "supported": True,
            "cancelled": False,
            "paths": files,
            "root_dir": str(root),
        }

    paths = [
        str(Path(line.strip()).expanduser().resolve())
        for line in (proc.stdout or "").splitlines()
        if line.strip()
    ]
    return {"supported": True, "cancelled": False, "paths": paths, "root_dir": None}


def _pick_windows(
    *,
    multiple: bool,
    directory: bool,
    title: str,
    extensions: list[str],
) -> dict[str, Any]:
    if directory:
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$dlg.Description = $env:SAU_PICKER_TITLE; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
            "  Write-Output $dlg.SelectedPath "
            "}"
        )
    else:
        if extensions:
            patterns = ";".join(f"*.{ext}" for ext in extensions)
            filt = f"Selected files ({patterns})|{patterns}|All files (*.*)|*.*"
        else:
            filt = "All files (*.*)|*.*"
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.OpenFileDialog; "
            "$dlg.Title = $env:SAU_PICKER_TITLE; "
            f"$dlg.Multiselect = {'$true' if multiple else '$false'}; "
            "$dlg.Filter = $env:SAU_PICKER_FILTER; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
            "  ConvertTo-Json -InputObject @($dlg.FileNames) -Compress "
            "}"
        )
    env = os.environ.copy()
    env["SAU_PICKER_TITLE"] = title
    if not directory:
        env["SAU_PICKER_FILTER"] = filt  # type: ignore[possibly-undefined]
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 300,
        "env": env,
        "check": False,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = windows_no_window_flags()
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-STA", "-Command", ps_script],
            **run_kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return {"supported": False, "cancelled": False, "paths": [], "root_dir": None}

    if proc.returncode != 0:
        return {"supported": False, "cancelled": False, "paths": [], "root_dir": None}

    raw = (proc.stdout or "").strip()
    if not raw:
        return {"supported": True, "cancelled": True, "paths": [], "root_dir": None}

    if directory:
        root = Path(raw).expanduser().resolve()
        if not root.is_dir():
            return {"supported": True, "cancelled": True, "paths": [], "root_dir": None}
        return {
            "supported": True,
            "cancelled": False,
            "paths": _collect_dir_files(root, extensions),
            "root_dir": str(root),
        }

    try:
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
    except ValueError:
        items = [line.strip() for line in raw.splitlines() if line.strip()]
    paths = [str(Path(str(p)).expanduser().resolve()) for p in items if str(p).strip()]
    return {"supported": True, "cancelled": False, "paths": paths, "root_dir": None}


def pick_local_files(
    *,
    multiple: bool = True,
    directory: bool = False,
    title: str = "选择本地文件",
    extensions: list[str] | None = None,
) -> dict[str, Any]:
    """Open a native OS file or folder chooser and return original local paths.

    Returns `{supported, cancelled, paths, root_dir}`.
    """
    if os.environ.get("SAU_DISABLE_NATIVE_PICKER") == "1":
        return {"supported": False, "cancelled": False, "paths": [], "root_dir": None}

    norm_exts = _normalize_extensions(extensions)
    clean_title = (title or "选择本地文件").strip()[:120]

    if sys.platform == "darwin":
        return _pick_macos(
            multiple=multiple,
            directory=directory,
            title=clean_title,
            extensions=norm_exts,
        )
    if os.name == "nt":
        return _pick_windows(
            multiple=multiple,
            directory=directory,
            title=clean_title,
            extensions=norm_exts,
        )
    return {"supported": False, "cancelled": False, "paths": [], "root_dir": None}
