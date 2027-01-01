"""自动发布时不打扰用户：浏览器窗口照常打开，但收到后面，也不抢走用户正在用的窗口。

用的仍是看得见的正常 Chrome（不是 headless），所以需要用户处理验证时，
:func:`utils.manual_publish.bring_window_to_front` 能把同一个窗口放到最前面，填好的内容都在。

- macOS / Linux：最小化。macOS 上再把前台还给用户原来在用的应用。
- Windows：放到其他窗口后面。最小化之后 Chrome 处理每个鼠标动作要一秒，填写会非常慢。
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import os
import re
import subprocess
import sys
import time
from typing import Any

_shown_to_user = False
_user_app_pid: int | None = None


def is_quiet_window() -> bool:
    return (
        os.environ.get("SAU_QUIET_WINDOW", "").strip() == "1"
        and os.environ.get("SAU_HEADLESS", "").strip() == "0"
    )


def mark_shown(shown: bool) -> None:
    """窗口正交给用户处理（验证码等），这期间不要再把它收起来。"""
    global _shown_to_user
    _shown_to_user = shown


# ---- macOS ----


def _mac_front_pid() -> int | None:
    try:
        asn = subprocess.run(
            ["/usr/bin/lsappinfo", "front"], capture_output=True, text=True, timeout=3, check=False
        ).stdout.strip()
        if not asn:
            return None
        out = subprocess.run(
            ["/usr/bin/lsappinfo", "info", "-only", "pid", asn],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"=\s*(\d+)", out)
    return int(match.group(1)) if match else None


def _mac_activate(pid: int) -> bool:
    try:
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc") or "libobjc.dylib")
        ptr = ctypes.c_void_p
        objc.objc_getClass.restype = ptr
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ptr
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        find = ctypes.cast(objc.objc_msgSend, ctypes.CFUNCTYPE(ptr, ptr, ptr, ctypes.c_int))
        activate = ctypes.cast(
            objc.objc_msgSend, ctypes.CFUNCTYPE(ctypes.c_bool, ptr, ptr, ctypes.c_ulong)
        )
        app = find(
            objc.objc_getClass(b"NSRunningApplication"),
            objc.sel_registerName(b"runningApplicationWithProcessIdentifier:"),
            pid,
        )
        if not app:
            return False
        return bool(activate(app, objc.sel_registerName(b"activateWithOptions:"), 2))
    except Exception:
        return False


def _is_own_child(pid: int) -> bool:
    """这个进程是不是由本次投稿打开的（顺着父进程往上找）。"""
    try:
        out = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=3, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    parents = {int(a): int(b) for a, b in (ln.split() for ln in out.splitlines() if len(ln.split()) == 2)}
    return _descends_from(pid, os.getpid(), parents)


def _descends_from(pid: int, root: int, parents: dict[int, int]) -> bool:
    for _ in range(32):
        if pid == root:
            return True
        nxt = parents.get(pid)
        if nxt is None or nxt == pid:
            return False
        pid = nxt
    return False


# ---- Windows ----


def _win_parents() -> dict[int, int]:
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    parents: dict[int, int] = {}
    snap = kernel.CreateToolhelp32Snapshot(0x2, 0)
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snap)
    return parents


def _win_send_to_back() -> None:
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.GetForegroundWindow.restype = wintypes.HWND
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsIconic.argtypes = [wintypes.HWND]
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]

    parents = _win_parents()
    root = os.getpid()
    found: list[Any] = []

    @callback_type
    def _collect(hwnd: Any, _param: Any) -> bool:
        if user.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(64)
            user.GetClassNameW(hwnd, name, 64)
            if name.value.startswith("Chrome_WidgetWin"):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if _descends_from(int(pid.value), root, parents):
                    found.append(hwnd)
        return True

    user.EnumWindows(_collect, 0)
    if user.GetForegroundWindow() in found:
        # 全部最小化，系统会把焦点还给用户刚才的窗口；只收前面那个的话，焦点会落到自己的另一个窗口上
        for hwnd in found:
            user.ShowWindow(hwnd, 6)
        time.sleep(0.2)
    for hwnd in found:
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 4)  # 还原，但不抢焦点
        # HWND_BOTTOM；不改大小和位置，不激活
        user.SetWindowPos(hwnd, 1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)


# ---- 对外 ----


async def remember_user_app() -> None:
    """打开浏览器之前调用，记住用户正在用的应用。"""
    global _user_app_pid
    if sys.platform == "darwin" and is_quiet_window():
        _user_app_pid = await asyncio.to_thread(_mac_front_pid)


async def _minimize(page: Any) -> None:
    cdp = await page.context.new_cdp_session(page)
    try:
        info = await cdp.send("Browser.getWindowForTarget")
        if (info.get("bounds") or {}).get("windowState") != "minimized":
            await cdp.send(
                "Browser.setWindowBounds",
                {"windowId": info["windowId"], "bounds": {"windowState": "minimized"}},
            )
    finally:
        await cdp.detach()


async def tuck_away(page: Any) -> None:
    """把这次投稿的窗口收到后面。做不到也不影响投稿。"""
    if not is_quiet_window() or _shown_to_user:
        return
    try:
        if os.name == "nt":
            await asyncio.to_thread(_win_send_to_back)
            return
        await _minimize(page)
        if sys.platform == "darwin" and _user_app_pid:
            front = await asyncio.to_thread(_mac_front_pid)
            if front and front != _user_app_pid and await asyncio.to_thread(_is_own_child, front):
                await asyncio.to_thread(_mac_activate, _user_app_pid)
    except Exception:
        pass


async def keep_quiet(ctx: Any) -> None:
    """收起已经打开的窗口；之后新开的标签页或弹窗也照样收起。"""
    if not is_quiet_window():
        return
    tasks: set[asyncio.Task[None]] = set()

    def _on_page(page: Any) -> None:
        task = asyncio.ensure_future(tuck_away(page))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    try:
        ctx.on("page", _on_page)
        pages = list(ctx.pages)
    except Exception:
        return
    if pages:
        await tuck_away(pages[0])
