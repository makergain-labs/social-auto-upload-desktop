"""FastAPI router: 导入登录与账号搬家。"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from sadou.account_move import MAX_FILE_BYTES, export_accounts, import_accounts
from sadou.login_import import (
    LoginImportManager,
    cookie_uid,
    importable_platforms,
    install_extension_files,
    parse_cookie_text,
    restore_login,
    write_login,
)
from sadou.platforms import list_platform_specs
from sadou.routers.accounts import check_account
from sadou.routers.deps import _get_service, _safe_append_system_log
from sadou.sau_runner import is_account_mismatch_error

router = APIRouter()


class LoginImportChoice(BaseModel):
    id: str
    name: str


class LoginImportItem(BaseModel):
    platform: str
    label: str
    logged_in: Literal["yes", "maybe"]
    matched_account_id: str | None = None
    needs_choice: bool
    accounts: list[LoginImportChoice]


class LoginImportUnsupported(BaseModel):
    platform: str
    label: str
    reason: str


class LoginImportPlatform(BaseModel):
    platform: str
    label: str


class LoginImportState(BaseModel):
    waiting: bool
    inbox_id: str | None = None
    browser: str
    items: list[LoginImportItem]
    unsupported: list[LoginImportUnsupported]
    platforms: list[LoginImportPlatform]


class LoginImportPasteRequest(BaseModel):
    text: str = Field(max_length=4 * 1024 * 1024)
    platform: str | None = None


class LoginImportApplyRequest(BaseModel):
    inbox_id: str
    platform: str
    # 空表示新增账号
    account_id: str | None = None


class LoginImportApplyResponse(BaseModel):
    account_id: str
    platform: str
    display_name: str
    ok: bool
    message: str


class AccountMoveExportRequest(BaseModel):
    password: str
    directory: str


class AccountMoveExportResponse(BaseModel):
    path: str
    filename: str
    count: int


class AccountMoveImportRequest(BaseModel):
    password: str
    path: str


class AccountMoveItem(BaseModel):
    account_id: str
    platform: str
    display_name: str
    # kept：没动；check：接着在线检测；login：要重新登录
    state: Literal["kept", "check", "login"]
    message: str


class AccountMoveImportResponse(BaseModel):
    accounts: list[AccountMoveItem]


def _manager(request: Request) -> LoginImportManager:
    return request.app.state.login_import


def _state(request: Request) -> LoginImportState:
    return LoginImportState(**_manager(request).snapshot(_get_service(request).list_accounts()))


@router.post("/api/v1/login-import/start", response_model=LoginImportState)
def start_login_import(request: Request) -> LoginImportState:
    try:
        _manager(request).start()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _state(request)


@router.get("/api/v1/login-import", response_model=LoginImportState)
def get_login_import(request: Request) -> LoginImportState:
    return _state(request)


@router.delete("/api/v1/login-import")
def stop_login_import(request: Request) -> dict[str, bool]:
    _manager(request).stop()
    return {"ok": True}


@router.post("/api/v1/login-import/paste", response_model=LoginImportState)
def paste_login_import(request: Request, body: LoginImportPasteRequest) -> LoginImportState:
    try:
        cookies, origins = parse_cookie_text(body.text, body.platform)
        _manager(request).put(browser="", cookies=cookies, origins=origins)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _state(request)


@router.post("/api/v1/login-import/extension")
def open_extension_folder(request: Request) -> dict[str, Any]:
    folder = install_extension_files(request.app.state.settings.home_dir)
    # 打开上一层，方便把整个插件文件夹拖进浏览器
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(folder)])
    elif sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{folder}"')
    else:
        subprocess.Popen(["xdg-open", str(folder.parent)])
    return {"ok": True, "path": str(folder)}


@router.post("/api/v1/login-import/apply", response_model=LoginImportApplyResponse)
async def apply_login_import(request: Request, body: LoginImportApplyRequest) -> LoginImportApplyResponse:
    svc = _get_service(request)
    platform = body.platform.strip().lower()
    if platform not in importable_platforms():
        raise HTTPException(status_code=400, detail="这个平台不能用 Cookie 导入")
    try:
        cookies, origins = _manager(request).take(body.inbox_id, platform)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    created = not body.account_id
    if body.account_id:
        account = svc.get_account(body.account_id)
        if account["platform"] != platform:
            raise HTTPException(status_code=400, detail="账号和平台对不上")
        uid, bound = cookie_uid(platform, cookies), str(account.get("platform_uid") or "")
        if uid and bound and uid != bound:
            raise HTTPException(
                status_code=409,
                detail=f"浏览器里登录的不是「{account['display_name']}」，没有改动。可以改为新增账号",
            )
    else:
        label = next(s.display_name for s in list_platform_specs() if s.key == platform)
        account = svc.create_account(platform, f"{label}账号")
    account_id = account["id"]

    svc.assert_no_profile_dir_conflict(account_id, action_label="导入登录")
    lease = request.app.state.account_locks.try_acquire(
        account["profile_dir"],
        account_id=account_id,
        owner_kind="login_import",
        owner_id=f"imp_{uuid.uuid4().hex[:8]}",
        label="导入登录",
    )
    try:
        previous = await asyncio.to_thread(write_login, platform, Path(account["profile_dir"]), cookies, origins)
    finally:
        request.app.state.account_locks.release(lease)

    result = await check_account(request, account_id, online=True)
    ok, message = result.ok, result.message
    account = svc.get_account(account_id)

    if created and ok and account.get("platform_uid"):
        twin = next(
            (
                a for a in svc.list_accounts()
                if a["id"] != account_id and a["platform"] == platform and a.get("platform_uid") == account["platform_uid"]
            ),
            None,
        )
        if twin is not None:
            svc.delete_account(account_id)
            request.app.state.event_bus.publish("account_deleted", {"id": account_id, "deleted": True})
            raise HTTPException(
                status_code=409,
                detail=f"这个登录就是已有的「{twin['display_name']}」，没有重复新增。请选择更新它",
            )
    if not ok and previous is not None and (is_account_mismatch_error(message) or "身份变化" in message or "不一致" in message):
        # 浏览器里是另一个账号：把原来的登录放回去，不让两个账号串在一起
        await asyncio.to_thread(restore_login, Path(account["profile_dir"]), previous)
        await check_account(request, account_id, online=True)
        account = svc.get_account(account_id)
        message = f"浏览器里登录的不是「{account['display_name']}」，已放回原来的登录"

    _safe_append_system_log(
        request,
        level="info" if ok else "warning",
        category="account",
        action="login_import",
        platform=platform,
        account_id=account_id,
        message=f"导入登录：{message}",
    )
    return LoginImportApplyResponse(
        account_id=account_id, platform=platform, display_name=account["display_name"], ok=ok, message=message
    )


@router.post("/api/v1/account-move/export", response_model=AccountMoveExportResponse)
def export_account_move(request: Request, body: AccountMoveExportRequest) -> AccountMoveExportResponse:
    try:
        result = export_accounts(_get_service(request), body.password, Path(body.directory).expanduser())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"文件保存失败，请换个位置：{exc.strerror or exc}") from exc
    return AccountMoveExportResponse(**result)


@router.post("/api/v1/account-move/import", response_model=AccountMoveImportResponse)
def import_account_move(request: Request, body: AccountMoveImportRequest) -> AccountMoveImportResponse:
    path = Path(body.path).expanduser()
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("找不到搬家文件，或文件太大")
        result = import_accounts(_get_service(request), path.read_bytes(), body.password)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"文件读不出来：{exc.strerror or exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.app.state.event_bus.publish("account_updated", {})
    return AccountMoveImportResponse(**result)
