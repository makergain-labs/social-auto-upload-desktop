"""导入的登录没有账号名片：第一次检测时按页面上读到的账号补上。"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

MARKER = ".sadou_bind_on_check"


def load_binding(account_file: str | Path, load: Callable[[str | Path], dict]) -> dict | None:
    """刚导入、还没有名片时返回 None；其他情况照常读取并校验。"""
    path = Path(account_file)
    if (path.parent / MARKER).is_file() and not path.with_suffix(".identity.json").is_file():
        return None
    return load(account_file)


def save_binding(account_file: str | Path, identity: dict) -> None:
    path = Path(account_file)
    path.with_suffix(".identity.json").write_text(
        json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (path.parent / MARKER).unlink(missing_ok=True)
