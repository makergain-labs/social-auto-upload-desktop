"""区分“登录失效”和“网页没打开、没查清”。

各平台的检测函数只返回 True / False。查的过程中出错时也返回 False，这里多打一行，
让外层知道这次没查清，不能把账号标成需要重新登录。
"""

from __future__ import annotations

import time
from pathlib import Path

INCONCLUSIVE_MARK = "[login-check] inconclusive"
EXPIRED_MARK = "[login-check] expired"


def inconclusive(reason: object) -> None:
    lines = str(reason).splitlines()
    print(f"{INCONCLUSIVE_MARK}: {lines[0] if lines else type(reason).__name__}", flush=True)


def expired(reason: str) -> None:
    """确认失效时说明依据，日志里才分得清是登录过期还是检测看错了。不要写入 Cookie 内容。"""
    print(f"{EXPIRED_MARK}: {reason}", flush=True)


# 用户打开的后台窗口里确认过登录。后台检测用的是看不见的浏览器，平台可能不认；
# 两边说法不一样时，一天之内以用户亲眼看到的窗口为准。
WINDOW_CONFIRMED_FILE = ".sau_window_login_confirmed"
_WINDOW_CONFIRMED_SECONDS = 24 * 3600


def mark_window_confirmed(profile_dir: str | Path) -> None:
    (Path(profile_dir) / WINDOW_CONFIRMED_FILE).write_text("1\n", encoding="utf-8")


def window_confirmed_recently(profile_dir: str | Path) -> bool:
    try:
        age = time.time() - (Path(profile_dir) / WINDOW_CONFIRMED_FILE).stat().st_mtime
    except OSError:
        return False
    return age < _WINDOW_CONFIRMED_SECONDS
