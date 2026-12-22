"""Local security middleware and daemon credential file writers."""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sau_desktop.config import write_secure_file

logger = logging.getLogger("sau_desktop.security")


def generate_token() -> str:
    """Generate a cryptographically secure 32-byte random Bearer token (hex)."""
    return secrets.token_hex(32)


def write_daemon_token(token_path: Path, token: str) -> Path:
    """Write the daemon Bearer token atomically with 0600 permissions."""
    return write_secure_file(Path(token_path), f"{token}\n", mode=0o600)


def write_daemon_info(
    info_path: Path,
    *,
    host: str,
    port: int,
    pid: int | None = None,
    version: str,
) -> Path:
    """Write daemon runtime metadata (host/port/pid/version) with 0600 permissions."""
    payload = {
        "host": host,
        "port": port,
        "pid": pid if pid is not None else os.getpid(),
        "version": version,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    return write_secure_file(
        Path(info_path),
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        mode=0o600,
    )


async def _send_json_response(
    send: Any,
    status_code: int,
    payload: dict[str, Any],
    *,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": body,
        }
    )


class LocalSecurityMiddleware:
    """Pure ASGI middleware enforcing Host, Origin, and Bearer token checks."""

    def __init__(
        self,
        app: Any,
        *,
        token: str,
        allowed_host: str,
        allowed_origins: Iterable[str],
    ) -> None:
        self.app = app
        self.token = token
        self.allowed_host = allowed_host.lower()
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }

        # 1. Host header validation (DNS rebinding protection)
        host_header = headers.get("host", "").strip().lower()
        if not host_header or host_header != self.allowed_host:
            logger.warning("Rejected request due to forbidden Host header: %r path=%s", host_header, scope.get("path", ""))
            await _send_json_response(send, 403, {"detail": "Forbidden Host"})
            return

        # 2. Origin header validation (allow absent Origin for CLI/MCP, strict allowlist otherwise)
        origin_header = headers.get("origin", "").strip()
        if origin_header and origin_header not in self.allowed_origins:
            logger.warning("Rejected request due to forbidden Origin header: %r path=%s", origin_header, scope.get("path", ""))
            await _send_json_response(send, 403, {"detail": "Forbidden Origin"})
            return

        # 3. CORS preflight for allowed Tauri origins
        method = scope.get("method", "").upper()
        if method == "OPTIONS" and origin_header:
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [
                        (b"access-control-allow-origin", origin_header.encode("latin-1")),
                        (
                            b"access-control-allow-headers",
                            b"Authorization, Content-Type, X-File-Name",
                        ),
                        (
                            b"access-control-allow-methods",
                            b"GET, POST, PUT, PATCH, DELETE, OPTIONS",
                        ),
                        (b"vary", b"Origin"),
                        (b"content-length", b"0"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        # 4. Bearer token validation (constant-time compare)
        auth_header = headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            logger.warning("Rejected request missing Bearer auth header: method=%s path=%s", method, scope.get("path", ""))
            await _send_json_response(
                send,
                401,
                {"detail": "Unauthorized"},
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return

        provided_token = auth_header[7:]
        if not provided_token or not hmac.compare_digest(provided_token, self.token):
            logger.warning("Rejected request with invalid Bearer token: method=%s path=%s", method, scope.get("path", ""))
            await _send_json_response(
                send,
                401,
                {"detail": "Unauthorized"},
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return

        # 5. Forward request; attach CORS header if an allowed Origin was supplied
        if not origin_header:
            await self.app(scope, receive, send)
            return

        origin_bytes = origin_header.encode("latin-1")

        async def send_with_cors(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                resp_headers = list(message.get("headers", []))
                resp_headers.append((b"access-control-allow-origin", origin_bytes))
                resp_headers.append((b"vary", b"Origin"))
                message = {**message, "headers": resp_headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)
