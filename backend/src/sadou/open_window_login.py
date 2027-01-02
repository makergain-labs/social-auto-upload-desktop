"""从已经打开的后台标签页里读出登录的是谁。

后台检测用的是看不见的浏览器，和用户眼前的窗口可能不一致。这里直接在用户的标签页里
调用平台自己的“当前用户”接口，接口认得出人，才算登录有效。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

# 这些平台的接口只在登录后才返回用户信息，而且和后台页面同源
LIVE_IDENTITY_PLATFORMS = frozenset({"baijiahao", "douyin", "tencent", "tiktok", "toutiao"})


@dataclass(frozen=True)
class WindowIdentity:
    uid: str | None
    nickname: str | None
    avatar_url: str | None


class _TabResponse:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.status = int(raw.get("status") or 0)
        self._body = str(raw.get("body") or "")

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    async def json(self) -> Any:
        return json.loads(self._body)


class _Tab:
    """让 fetch_api_identity 把请求发到用户的标签页里，而不是另开一个浏览器。"""

    def __init__(self, cdp: Any, session_id: str) -> None:
        self._cdp = cdp
        self._session_id = session_id
        self.request = self

    async def evaluate(self, function: str) -> Any:
        res = await self._cdp.send(
            "Runtime.evaluate",
            {"expression": f"({function})()", "awaitPromise": True, "returnByValue": True},
            session_id=self._session_id,
            timeout=12.0,
        )
        result = res.get("result") if isinstance(res, dict) else None
        return result.get("value") if isinstance(result, dict) else None

    async def _fetch(self, method: str, url: str, *, data: str | None, timeout: float) -> _TabResponse:
        body = f", headers: {{'Content-Type': 'application/json'}}, body: {json.dumps(data)}" if data else ""
        raw = await self.evaluate(
            f"""async () => {{
                const url = {json.dumps(url)};
                if (new URL(url).host !== location.host || /login/i.test(location.pathname)) return null;
                const r = await fetch(url, {{method: '{method}', credentials: 'include',
                    signal: AbortSignal.timeout({int(timeout)}){body}}});
                return {{status: r.status, body: await r.text()}};
            }}"""
        )
        return _TabResponse(raw if isinstance(raw, dict) else {})

    async def get(self, url: str, *, timeout: float = 5000, **_: Any) -> _TabResponse:
        return await self._fetch("GET", url, data=None, timeout=timeout)

    async def post(self, url: str, *, data: str | None = None, timeout: float = 5000, **_: Any) -> _TabResponse:
        return await self._fetch("POST", url, data=data, timeout=timeout)


async def read_window_identity(cdp: Any, session_id: str, platform: str) -> WindowIdentity | None:
    """没登录、页面没打开、平台不支持时都返回 None。"""
    if platform not in LIVE_IDENTITY_PLATFORMS:
        return None
    from sadou.adapters._engine_loader import load_engine_module

    tab = _Tab(cdp, session_id)
    identity = load_engine_module("utils.account_identity")
    uid, nickname, avatar_url = await identity.fetch_api_identity(platform, tab, page=tab)
    if not (uid or nickname):
        return None
    return WindowIdentity(uid=uid, nickname=nickname, avatar_url=avatar_url)
