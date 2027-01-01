"""账号搬家：把账号、分组和登录文件打成一个加密文件，在另一台电脑上恢复。"""

from __future__ import annotations

import io
import json
import logging
import os
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from sadou import __version__
from sadou.config import ensure_secure_dir
from sadou.login_import import forget_browser_login
from sadou.platforms import list_platform_specs
from sadou.service import ControlPlaneService

logger = logging.getLogger("sadou.account_move")

MAGIC = b"SADOUMOVE1\n"
SUFFIX = ".sadou"
MAX_FILE_BYTES = 200 * 1024 * 1024
MIN_PASSWORD = 8
_SALT = 16
_NONCE = 12

# 只搬登录凭证。browser_profile 由系统加密，搬到别的电脑也打不开，而且很大。
LOGIN_FILES = (
    "storage_state.json",
    "storage_state.identity.json",
    ".sau_verified_identity.json",
    "biliup_cookies.json",
    "cookies.json",
    "x_credentials.json",
    "youtube_api_credentials.json",
    "threads_api_credentials.json",
)


def _movable_files(platform: str) -> tuple[str, ...]:
    # Google 把网页登录绑在原来的电脑上，只有官方授权能搬。
    return ("youtube_api_credentials.json",) if platform == "youtube" else LOGIN_FILES


class MoveFileError(ValueError):
    """搬家文件打不开。"""


def _key(password: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode("utf-8"))


def _encrypt(data: bytes, password: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt, nonce = os.urandom(_SALT), os.urandom(_NONCE)
    return MAGIC + salt + nonce + AESGCM(_key(password, salt)).encrypt(nonce, data, MAGIC)


def _decrypt(blob: bytes, password: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob.startswith(MAGIC):
        raise MoveFileError("这不是撒豆的搬家文件")
    body = blob[len(MAGIC):]
    salt, nonce, data = body[:_SALT], body[_SALT:_SALT + _NONCE], body[_SALT + _NONCE:]
    try:
        return AESGCM(_key(password, salt)).decrypt(nonce, data, MAGIC)
    except (InvalidTag, ValueError) as exc:
        raise MoveFileError("密码不对，或文件已损坏") from exc


def export_accounts(service: ControlPlaneService, password: str, directory: Path) -> dict[str, Any]:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"密码至少要 {MIN_PASSWORD} 位")
    if not directory.is_dir():
        raise ValueError("保存位置不存在，请重新选择")
    accounts = service.list_accounts()
    if not accounts:
        raise ValueError("还没有账号可以导出")
    buffer = io.BytesIO()
    entries: list[dict[str, Any]] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for index, acc in enumerate(accounts):
            profile = Path(acc["profile_dir"]).expanduser()
            for name in _movable_files(acc["platform"]):
                src = profile / name
                if src.is_file():
                    zf.writestr(f"{index}/{name}", src.read_bytes())
            entries.append({
                "id": acc["id"],
                "platform": acc["platform"],
                "display_name": acc["display_name"],
                "platform_uid": acc.get("platform_uid"),
                "notes": acc.get("notes") or "",
                "proxy_url": service.get_account_proxy_raw(acc["id"]),
            })
        groups = [
            {
                "name": g["name"],
                "default_tags": g.get("default_tags") or [],
                "default_ai_declaration": bool(g.get("default_ai_declaration")),
                "excluded_platforms": g.get("excluded_platforms") or [],
                "account_ids": [m["id"] for m in g.get("accounts") or []],
            }
            for g in service.list_account_groups()
        ]
        manifest = {"format": 1, "app_version": __version__, "accounts": entries, "groups": groups}
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    blob = _encrypt(buffer.getvalue(), password)
    stem = f"撒豆搬家-{datetime.now():%Y%m%d}"
    dest = directory / f"{stem}{SUFFIX}"
    number = 2
    while dest.exists():
        dest = directory / f"{stem}-{number}{SUFFIX}"
        number += 1
    with open(dest, "xb") as fh:
        fh.write(blob)
    if os.name != "nt":
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
    return {"path": str(dest), "filename": dest.name, "count": len(accounts)}


def _write_file(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_package(blob: bytes, password: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    try:
        with zipfile.ZipFile(io.BytesIO(_decrypt(blob, password))) as zf:
            if sum(info.file_size for info in zf.infolist()) > MAX_FILE_BYTES:
                raise MoveFileError("搬家文件太大")
            files = {name: zf.read(name) for name in zf.namelist()}
        manifest = json.loads(files["manifest.json"])
        if manifest["format"] != 1:
            raise MoveFileError("这个搬家文件来自更新的版本，请先更新这台电脑上的撒豆")
        return manifest, files
    except MoveFileError:
        raise
    except (zipfile.BadZipFile, KeyError, TypeError, ValueError) as exc:
        raise MoveFileError("搬家文件已损坏") from exc


def import_accounts(service: ControlPlaneService, blob: bytes, password: str) -> dict[str, Any]:
    """恢复账号和分组。这台电脑上登录正常的同一账号不会被覆盖。"""
    manifest, files = _read_package(blob, password)
    known_platforms = {spec.key for spec in list_platform_specs()}
    current = service.list_accounts()
    id_map: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    for index, entry in enumerate(manifest["accounts"]):
        platform = str(entry["platform"])
        if platform not in known_platforms:
            continue
        old_id, uid = str(entry["id"]), entry.get("platform_uid")
        account = next(
            (
                a for a in current
                if a["platform"] == platform
                and (a["id"] == old_id or (uid and a.get("platform_uid") == uid))
            ),
            None,
        )
        result = {"platform": platform, "display_name": entry["display_name"], "message": ""}
        if account is not None and account["health_status"] == "ok":
            id_map[old_id] = account["id"]
            results.append({
                **result, "account_id": account["id"], "display_name": account["display_name"],
                "state": "kept", "message": "这台电脑上已登录，没有改动",
            })
            continue
        if account is None:
            taken = any(a["id"] == old_id for a in current)
            account = service.create_account(
                platform,
                str(entry["display_name"]),
                account_id=None if taken else old_id,
                proxy_url=entry.get("proxy_url") or None,
                notes=str(entry.get("notes") or ""),
            )
        id_map[old_id] = account["id"]
        profile = ensure_secure_dir(Path(account["profile_dir"]).expanduser())
        names = [n for n in _movable_files(platform) if f"{index}/{n}" in files]
        for name in names:
            _write_file(profile / name, files[f"{index}/{name}"])
        forget_browser_login(profile)
        if names:
            results.append({**result, "account_id": account["id"], "state": "check"})
        else:
            service.update_account_health(account["id"], "auth_required", mark_ok=False)
            results.append({
                **result, "account_id": account["id"], "state": "login",
                "message": "Google 要求在新电脑登录" if platform == "youtube" else "还没有登录",
            })
    by_name = {g["name"]: g for g in service.list_account_groups()}
    for group in manifest.get("groups") or []:
        members = [id_map[i] for i in group.get("account_ids") or [] if i in id_map]
        existing = by_name.get(group["name"])
        if existing is None:
            service.create_account_group(
                group["name"],
                default_tags=group.get("default_tags") or [],
                default_ai_declaration=bool(group.get("default_ai_declaration")),
                excluded_platforms=group.get("excluded_platforms") or [],
                account_ids=members,
            )
        else:
            present = {m["id"] for m in existing.get("accounts") or []}
            for account_id in [m for m in members if m not in present]:
                service.add_group_member(existing["id"], account_id)
    return {"accounts": results}
