"""从日常浏览器导入登录：解析 Cookie、认出平台、写进账号目录，以及只在等待期间开放的本机接收口。

Cookie 只放在内存里，导入、取消或超时后清掉；接收口只认撒豆自己的浏览器插件。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from sadou.config import ensure_secure_dir, write_secure_file
from sadou.embedded_sync import (
    STATE_SYNC_REV_FILE,
    _get_profile_sync_lock,
    _rotate_backups,
    allowed_domains_for_platform,
    merge_origins,
    normalize_electron_cookie,
)
from sadou.platforms import list_platform_specs
from sadou.runner.profile_browser import _purge_cookie_db_files
from sadou.services.identity import _cookie_domain_matches

logger = logging.getLogger("sadou.login_import")

EXTENSION_DIR = Path(__file__).resolve().parent / "browser_extension"
# 由插件 manifest.json 里的 key 算出来，插件装在哪台电脑上都一样。
EXTENSION_ID = "nehepepcggjlobdedidbhjnobikimkcg"
RECEIVER_PORTS = (17871, 17872, 17873, 17874)
WAIT_SECONDS = 600.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_COOKIES = 3000
BIND_MARKER = ".sadou_bind_on_check"

# 这几个平台登录时另存了一份账号名片，导入后第一次检测时补上。
_BINDING_PLATFORMS = frozenset({"zhihu", "wechat", "xueqiu", "dayu"})

# 平台 -> 任意一组 Cookie 齐了就算已登录；没列出的平台只能说「可能已登录」。
_LOGIN_COOKIES: dict[str, tuple[frozenset[str], ...]] = {
    "douyin": (frozenset({"sessionid"}), frozenset({"sessionid_ss"})),
    "tencent": (frozenset({"sessionid"}),),
    "kuaishou": (frozenset({"userId"}), frozenset({"passToken"}), frozenset({"kuaishou.web.cp.api_st"})),
    "baijiahao": (frozenset({"BDUSS"}),),
    "toutiao": (frozenset({"sessionid"}),),
    "wechat": (frozenset({"slave_sid"}),),
    # 微博给没登录的访客也发 SUB，不能只看它。
    "weibo": (frozenset({"SUB", "ALF"}), frozenset({"SUB", "SSOLoginState"})),
    "zhihu": (frozenset({"z_c0"}),),
    "xueqiu": (frozenset({"xq_is_login"}),),
    "iqiyi": (frozenset({"P00001"}),),
    "tiktok": (frozenset({"sessionid"}), frozenset({"sid_tt"})),
    "instagram": (frozenset({"sessionid", "ds_user_id"}),),
    "facebook": (frozenset({"c_user", "xs"}),),
    "threads": (frozenset({"sessionid", "ds_user_id"}),),
}
# 登录 Cookie 所在的网站，避免把同一家的其他网站当成后台登录。
_LOGIN_HOSTS: dict[str, tuple[str, ...]] = {
    "tencent": ("channels.weixin.qq.com",),
    "wechat": ("mp.weixin.qq.com",),
    "threads": ("threads.net", "threads.com"),
}
# Cookie 里就写着账号 ID 的平台。其他平台的 ID 每次登录会变，不能拿来认人。
_UID_COOKIES: dict[str, str] = {"instagram": "ds_user_id", "facebook": "c_user", "threads": "ds_user_id"}

UNSUPPORTED: dict[str, str] = {
    "bilibili": "请在撒豆里扫码",
    "youtube": "Google 不允许，请在撒豆里登录",
    "x": "请在撒豆里用官方授权",
}
_HIDDEN = frozenset({"xiaohongshu"})


def importable_platforms() -> list[str]:
    return [
        spec.key
        for spec in list_platform_specs()
        if spec.key not in UNSUPPORTED and spec.key not in _HIDDEN and allowed_domains_for_platform(spec.key)
    ]


def _platform_cookies(platform: str, cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed = allowed_domains_for_platform(platform)
    return [ck for ck in cookies if _cookie_domain_matches(str(ck["domain"]), allowed)]


def detect_login(platform: str, cookies: list[dict[str, Any]]) -> str:
    """返回 yes / maybe / no。"""
    scoped = _platform_cookies(platform, cookies)
    if not scoped:
        return "no"
    if platform == "facebook-page":
        return "maybe" if detect_login("facebook", cookies) == "yes" else "no"
    groups = _LOGIN_COOKIES.get(platform)
    if groups is None:
        return "maybe"
    hosts = _LOGIN_HOSTS.get(platform)
    now = time.time()
    names = {
        ck["name"]
        for ck in scoped
        if ck["value"]
        and not 0 < float(ck["expires"]) < now
        and (hosts is None or _cookie_domain_matches(str(ck["domain"]), hosts))
    }
    return "yes" if any(group <= names for group in groups) else "no"


def cookie_uid(platform: str, cookies: list[dict[str, Any]]) -> str | None:
    name = _UID_COOKIES.get(platform)
    hosts = _LOGIN_HOSTS.get(platform) or allowed_domains_for_platform(platform)
    found = {
        str(ck["value"])
        for ck in cookies
        if name and ck["name"] == name and ck["value"] and _cookie_domain_matches(str(ck["domain"]), hosts)
    }
    return found.pop() if len(found) == 1 else None


def _from_netscape(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 7:
            continue
        domain, sub, path, secure, expires, name, value = parts
        rows.append({
            "domain": domain,
            "hostOnly": sub.strip().upper() != "TRUE",
            "path": path,
            "secure": secure.strip().upper() == "TRUE",
            "httpOnly": http_only,
            "expirationDate": float(expires) if re.fullmatch(r"\d+(\.\d+)?", expires.strip()) else None,
            "name": name,
            "value": value,
        })
    return rows


def parse_cookie_text(text: str, platform: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """认出常见的几种 Cookie 写法，返回 (cookies, origins)。"""
    clean = text.strip().lstrip("\ufeff")
    if not clean:
        raise ValueError("还没有粘贴内容")
    if clean[0] in "[{":
        try:
            data = json.loads(clean)
        except ValueError as exc:
            raise ValueError("内容不完整，请重新复制全部内容") from exc
        origins: dict[str, Any] = {}
        if isinstance(data, dict):
            for item in data.get("origins") or []:
                if isinstance(item, dict) and item.get("origin"):
                    origins[str(item["origin"])] = [
                        [e.get("name"), e.get("value")] for e in item.get("localStorage") or [] if isinstance(e, dict)
                    ]
            data = data.get("cookies")
        if not isinstance(data, list) or not data:
            raise ValueError("没有找到 Cookie，请确认复制的是 Cookie 内容")
        return data, origins
    rows = _from_netscape(clean)
    if rows:
        return rows, {}
    header = re.sub(r"^cookie:\s*", "", clean, flags=re.IGNORECASE)
    pairs = [p.strip() for p in header.replace("\n", ";").split(";") if p.strip()]
    if pairs and all(re.match(r"^[^\s=;,]+=", p) for p in pairs):
        if not platform:
            raise ValueError("这种写法看不出是哪个平台，请先选平台")
        hosts = _LOGIN_HOSTS.get(platform) or allowed_domains_for_platform(platform)
        if not hosts:
            raise ValueError("这个平台不能用 Cookie 导入")
        rows = []
        for pair in pairs:
            name, value = pair.split("=", 1)
            for host in hosts:
                rows.append({
                    "name": name.strip(), "value": value.strip(), "domain": f".{host}",
                    "path": "/", "secure": True, "httpOnly": False,
                })
        return rows, {}
    raise ValueError("认不出这种格式。支持 JSON、cookies.txt 和「名字=值; 名字=值」")


def normalize_cookies(raw: list[Any]) -> list[dict[str, Any]]:
    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in raw[:MAX_COOKIES]:
        norm = normalize_electron_cookie(item)
        if norm is not None:
            result[(norm["name"], norm["domain"], norm["path"])] = norm
    return list(result.values())


@dataclass
class _Inbox:
    browser: str
    cookies: list[dict[str, Any]]
    origins: dict[str, Any]
    platforms: dict[str, str]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


class LoginImportManager:
    """等插件送来登录信息；同一时间只有一份，超时自动清掉。"""

    def __init__(self, *, on_received: Callable[[], None] | None = None, ports: tuple[int, ...] = RECEIVER_PORTS) -> None:
        self._lock = threading.RLock()
        self._ports = ports
        self._on_received = on_received
        self._inbox: _Inbox | None = None
        self._server: ThreadingHTTPServer | None = None
        self._timer: threading.Timer | None = None
        self.port: int | None = None

    def start(self) -> None:
        with self._lock:
            self.stop()
            for port in self._ports:
                try:
                    server = _ReceiverServer(("127.0.0.1", port), self)
                except OSError:
                    continue
                self._server = server
                self.port = int(server.server_address[1])
                threading.Thread(
                    target=server.serve_forever, kwargs={"poll_interval": 0.2}, name="sadou-login-import", daemon=True
                ).start()
                self._arm_timer()
                return
            raise RuntimeError("接收登录信息的端口都被占用了，请关掉其他程序后重试，或改用粘贴 Cookie")

    def _arm_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(WAIT_SECONDS, self.stop)
        self._timer.daemon = True
        self._timer.start()

    def _close_server(self) -> None:
        server, self._server, self.port = self._server, None, None
        if server is not None:
            # shutdown 要等 serve_forever 退出；从接收线程里调用时不能原地等。
            threading.Thread(target=_shutdown_server, args=(server,), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._close_server()
            self._inbox = None

    def put(self, *, browser: str, cookies: list[Any], origins: dict[str, Any] | None) -> int:
        normalized = normalize_cookies(cookies)
        found = {p: state for p in importable_platforms() if (state := detect_login(p, normalized)) != "no"}
        if not found:
            raise ValueError("没有找到已登录的平台，请先在这个浏览器里登录要导入的平台")
        with self._lock:
            self._inbox = _Inbox(browser[:40], normalized, origins if isinstance(origins, dict) else {}, found)
            self._close_server()
            self._arm_timer()
        if self._on_received is not None:
            self._on_received()
        return sum(1 for state in found.values() if state == "yes")

    def snapshot(self, accounts: list[dict[str, Any]]) -> dict[str, Any]:
        with self._lock:
            inbox = self._inbox
            waiting = self._server is not None
        items: list[dict[str, Any]] = []
        labels = {s.key: s.display_name for s in list_platform_specs()}
        if inbox is not None:
            for platform, state in inbox.platforms.items():
                same = [a for a in accounts if a["platform"] == platform]
                uid = cookie_uid(platform, inbox.cookies)
                known = {str(a.get("platform_uid") or "") for a in same}
                match = next((a["id"] for a in same if uid and str(a.get("platform_uid") or "") == uid), None)
                items.append({
                    "platform": platform,
                    "label": labels.get(platform, platform),
                    "logged_in": state,
                    "matched_account_id": match,
                    # 平台上已有账号、又认不出是哪个时，必须由用户选，免得登录串号。
                    "needs_choice": bool(same) and match is None and not (uid and "" not in known),
                    "accounts": [{"id": a["id"], "name": a.get("display_name") or a["id"]} for a in same],
                })
            items.sort(key=lambda it: it["logged_in"] != "yes")
        return {
            "waiting": waiting,
            "inbox_id": inbox.id if inbox else None,
            "browser": inbox.browser if inbox else "",
            "items": items,
            "platforms": [{"platform": p, "label": labels[p]} for p in importable_platforms()],
            "unsupported": [
                {"platform": s.key, "label": s.display_name, "reason": UNSUPPORTED[s.key]}
                for s in list_platform_specs()
                if s.key in UNSUPPORTED
            ],
        }

    def take(self, inbox_id: str, platform: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with self._lock:
            inbox = self._inbox
            if inbox is None or inbox.id != inbox_id:
                raise ValueError("这份登录信息已过期，请重新从浏览器发送一次")
            if platform not in inbox.platforms:
                raise ValueError("这份登录信息里没有这个平台")
            self._arm_timer()
            return _platform_cookies(platform, inbox.cookies), inbox.origins


def write_login(platform: str, profile_dir: Path, cookies: list[dict[str, Any]], origins: dict[str, Any]) -> bytes | None:
    """换掉账号的登录文件，返回原来的内容（没有就是 None）。"""
    profile = Path(profile_dir).expanduser()
    state = {
        "cookies": cookies,
        "origins": merge_origins([], origins, allowed_domains_for_platform(platform)),
    }
    state_file = profile / "storage_state.json"
    with _get_profile_sync_lock(profile):
        previous = state_file.read_bytes() if state_file.is_file() else None
        _rotate_backups(state_file)
        write_secure_file(state_file, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        if platform in _BINDING_PLATFORMS and not state_file.with_suffix(".identity.json").is_file():
            write_secure_file(profile / BIND_MARKER, "1\n")
        forget_browser_login(profile)
    return previous


def restore_login(profile_dir: Path, previous: bytes) -> None:
    profile = Path(profile_dir).expanduser()
    with _get_profile_sync_lock(profile):
        write_secure_file(profile / "storage_state.json", previous.decode("utf-8"))
        forget_browser_login(profile)


def forget_browser_login(profile: Path) -> None:
    """清掉账号专用浏览器里的旧 Cookie，下次打开时按新的登录文件重新写入。"""
    for name in ("browser_profile", "browser_profile_headless"):
        browser = profile / name
        if not browser.is_dir():
            continue
        _purge_cookie_db_files(browser)
        for marker in (STATE_SYNC_REV_FILE, ".sau_cookie_migrated.json", ".sau_chrome_cookie_sync_v2"):
            try:
                (browser / marker).unlink(missing_ok=True)
            except OSError:
                pass


def install_extension_files(home_dir: Path) -> Path:
    """把插件放到固定位置。更新时原地覆盖，浏览器里已装的插件路径不变。"""
    target = ensure_secure_dir(home_dir / "browser-extension") / "撒豆登录助手"
    target.mkdir(parents=True, exist_ok=True)
    for src in EXTENSION_DIR.iterdir():
        if src.is_file():
            shutil.copyfile(src, target / src.name)
    return target


class _ReceiverServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上的地址复用会让两个程序同时占一个端口。
    allow_reuse_address = os.name != "nt"

    def __init__(self, address: tuple[str, int], manager: LoginImportManager) -> None:
        self.manager = manager
        super().__init__(address, _ReceiverHandler)


def _shutdown_server(server: ThreadingHTTPServer) -> None:
    server.shutdown()
    server.server_close()


class _ReceiverHandler(BaseHTTPRequestHandler):
    server: _ReceiverServer
    timeout = 15

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("login import receiver: " + format, *args)

    def _trusted(self) -> bool:
        port = self.server.server_address[1]
        return (
            self.headers.get("Origin") == f"chrome-extension://{EXTENSION_ID}"
            and self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}
        )

    def _reply(self, status: int, payload: dict[str, Any] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
        self.send_response(status)
        if self._trusted():
            self.send_header("Access-Control-Allow-Origin", str(self.headers["Origin"]))
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "POST")
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._reply(204 if self._trusted() else 403)

    def do_POST(self) -> None:  # noqa: N802
        if not self._trusted():
            self._reply(403, {"detail": "Forbidden"})
            return
        if self.path == "/sadou/ping":
            self._reply(200, {"app": "sadou"})
            return
        if self.path != "/sadou/login":
            self._reply(404, {"detail": "Not Found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if not 0 < length <= MAX_BODY_BYTES:
            self._reply(413, {"detail": "内容太大或为空"})
            return
        try:
            data = json.loads(self.rfile.read(length))
            cookies = data["cookies"]
            if not isinstance(cookies, list):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            self._reply(400, {"detail": "内容格式不对"})
            return
        try:
            count = self.server.manager.put(
                browser=str(data.get("browser") or "浏览器"), cookies=cookies, origins=data.get("origins")
            )
        except ValueError as exc:
            self._reply(400, {"detail": str(exc)})
            return
        self._reply(200, {"ok": True, "count": count})
