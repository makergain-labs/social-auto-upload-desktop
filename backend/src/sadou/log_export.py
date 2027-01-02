"""把日志包存到“下载”文件夹，并在访达 / 文件资源管理器里选中它。"""

from __future__ import annotations

import os
import platform as py_platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_SYSTEM_NAMES = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}


def system_name() -> str:
    raw = py_platform.system()
    return _SYSTEM_NAMES.get(raw, raw or "Unknown")


def system_version() -> str:
    """用户在系统设置里看到的版本号；macOS 的 release() 是内核版本，不是这个。"""
    if sys.platform == "darwin":
        return py_platform.mac_ver()[0] or py_platform.release()
    if sys.platform == "win32":
        return py_platform.version()
    return py_platform.release()


def logs_zip_filename(now: datetime | None = None) -> str:
    """例如 sadou-logs-macOS-2027-01-02-210130.zip，用电脑的本地时间。"""
    current = (now or datetime.now()).astimezone()
    return f"sadou-logs-{system_name()}-{current:%Y-%m-%d-%H%M%S}.zip"


def downloads_dir() -> Path:
    if sys.platform == "win32":
        # “下载”文件夹可以被用户挪到别的盘，不能直接拼 ~/Downloads
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                raw, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
            path = Path(os.path.expandvars(str(raw)))
            if path.is_dir():
                return path
        except OSError:
            pass
    return Path.home() / "Downloads"


def save_logs_zip(data: bytes, *, now: datetime | None = None, directory: Path | None = None) -> Path:
    folder = directory or downloads_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = logs_zip_filename(now)
    target = folder / name
    counter = 1
    while True:
        try:
            with target.open("xb") as handle:
                handle.write(data)
            return target
        except FileExistsError:
            target = folder / f"{name.removesuffix('.zip')} ({counter}).zip"
            counter += 1


def reveal_file(path: Path) -> bool:
    """打开所在文件夹并选中文件。打不开不算导出失败。"""
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        elif sys.platform == "win32":
            # explorer 要求 /select, 和路径连在一起，路径单独加引号
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])
        return True
    except OSError:
        return False
