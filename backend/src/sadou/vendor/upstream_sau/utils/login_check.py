"""区分“登录失效”和“网页没打开、没查清”。

各平台的检测函数只返回 True / False。查的过程中出错时也返回 False，这里多打一行，
让外层知道这次没查清，不能把账号标成需要重新登录。
"""

from __future__ import annotations

INCONCLUSIVE_MARK = "[login-check] inconclusive"


def inconclusive(reason: object) -> None:
    lines = str(reason).splitlines()
    print(f"{INCONCLUSIVE_MARK}: {lines[0] if lines else type(reason).__name__}", flush=True)
