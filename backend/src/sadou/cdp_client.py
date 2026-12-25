"""Minimal pure-stdlib async Chrome DevTools Protocol (CDP) WebSocket client."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import struct
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("sadou.cdp_client")

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_OP_CONT = 0x0
_OP_TEXT = 0x1
_OP_BINARY = 0x2
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA


def _encode_ws_frame(opcode: int, payload: bytes, *, mask_key: bytes | None = None) -> bytes:
    """Encode one RFC 6455 client-to-server WebSocket frame."""
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    length = len(payload)
    mask_bit = 0x80
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    key = mask_key if (mask_key is not None and len(mask_key) == 4) else os.urandom(4)
    header.extend(key)
    masked = bytes(b ^ key[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


class CDPClient:
    """Lightweight asyncio WebSocket client for local loopback CDP endpoints."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._event_callbacks: list[Callable[[str, dict[str, Any], str | None], Any]] = []
        self._disconnect_callbacks: list[Callable[[], Any]] = []
        self._connected = True
        self._closed = False
        self._disconnect_fired = False
        self._reader_task: asyncio.Task[None] | None = None

    @property
    def connected(self) -> bool:
        return self._connected and not self._closed

    def on_event(self, callback: Callable[[str, dict[str, Any], str | None], Any]) -> None:
        self._event_callbacks.append(callback)

    def on_disconnect(self, callback: Callable[[], Any]) -> None:
        self._disconnect_callbacks.append(callback)

    @classmethod
    async def connect(cls, ws_url: str, *, timeout: float = 10.0) -> CDPClient:
        parsed = urlsplit(ws_url)
        if parsed.scheme.lower() != "ws":
            raise ValueError(f"仅支持 ws:// 本地 CDP 地址，当前为：{ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, limit=16 * 1024 * 1024),
            timeout=timeout,
        )
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        # Intentionally omit Origin header so Chrome accepts local loopback CDP connections.
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        writer.write(request.encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
        header_text = raw_headers.decode("latin-1", errors="replace")
        lines = header_text.split("\r\n")
        if not lines or " 101" not in lines[0]:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            raise RuntimeError(f"CDP WebSocket 握手失败：{lines[0] if lines else 'empty response'}")
        accept_ok = False
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "sec-websocket-accept":
                    accept_ok = v.strip() == expected_accept
                    break
        if not accept_ok:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            raise RuntimeError("CDP WebSocket 握手校验失败（Sec-WebSocket-Accept 不匹配）")

        client = cls(reader, writer)
        client._reader_task = asyncio.create_task(client._read_loop())
        return client

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        if not self.connected:
            raise RuntimeError("CDP 连接已断开")
        frame = _encode_ws_frame(opcode, payload)
        async with self._write_lock:
            self._writer.write(frame)
            await self._writer.drain()

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("CDP 连接已断开")
        self._next_id += 1
        cmd_id = self._next_id
        payload: dict[str, Any] = {"id": cmd_id, "method": method}
        if params:
            payload["params"] = params
        if session_id:
            payload["sessionId"] = session_id

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[cmd_id] = fut
        try:
            await self._send_frame(_OP_TEXT, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending.pop(cmd_id, None)
            raise

    async def _read_frame(self) -> tuple[bool, int, bytes]:
        b0, b1 = await self._reader.readexactly(2)
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", await self._reader.readexactly(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", await self._reader.readexactly(8))
        mask_key = await self._reader.readexactly(4) if masked else None
        data = await self._reader.readexactly(length) if length > 0 else b""
        if mask_key is not None:
            data = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
        return fin, opcode, data

    def _fire_disconnect(self) -> None:
        self._connected = False
        err = RuntimeError("CDP 连接已断开")
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()
        if not self._disconnect_fired:
            self._disconnect_fired = True
            for cb in list(self._disconnect_callbacks):
                try:
                    cb()
                except Exception:
                    logger.debug("CDP disconnect callback error", exc_info=True)

    def _handle_message(self, raw_text: str) -> None:
        try:
            msg = json.loads(raw_text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if "id" in msg:
            cmd_id = msg.get("id")
            fut = self._pending.pop(cmd_id, None) if isinstance(cmd_id, int) else None
            if fut is not None and not fut.done():
                if "error" in msg and isinstance(msg["error"], dict):
                    err = msg["error"]
                    fut.set_exception(
                        RuntimeError(f"CDP error {err.get('code')}: {err.get('message')}")
                    )
                else:
                    res = msg.get("result")
                    fut.set_result(res if isinstance(res, dict) else {})
            return
        method = msg.get("method")
        if isinstance(method, str):
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            session_id = msg.get("sessionId") if isinstance(msg.get("sessionId"), str) else None
            for cb in list(self._event_callbacks):
                try:
                    cb(method, params, session_id)
                except Exception:
                    logger.debug("CDP event callback error for %s", method, exc_info=True)

    async def _read_loop(self) -> None:
        frag_opcode: int | None = None
        frag_chunks: list[bytes] = []
        try:
            while self.connected:
                fin, opcode, data = await self._read_frame()
                if opcode == _OP_PING:
                    try:
                        await self._send_frame(_OP_PONG, data)
                    except Exception:
                        break
                    continue
                if opcode == _OP_PONG:
                    continue
                if opcode == _OP_CLOSE:
                    break
                if opcode == _OP_CONT:
                    if frag_opcode is None:
                        continue
                    frag_chunks.append(data)
                    if fin:
                        full = b"".join(frag_chunks)
                        op = frag_opcode
                        frag_opcode = None
                        frag_chunks = []
                        if op == _OP_TEXT:
                            self._handle_message(full.decode("utf-8", errors="replace"))
                    continue
                if not fin:
                    frag_opcode = opcode
                    frag_chunks = [data]
                    continue
                if opcode == _OP_TEXT:
                    self._handle_message(data.decode("utf-8", errors="replace"))
                elif opcode == _OP_BINARY:
                    continue
        except asyncio.CancelledError:
            return
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        except Exception:
            logger.debug("CDP read loop terminated unexpectedly", exc_info=True)
        finally:
            self._fire_disconnect()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._connected = False
        try:
            frame = _encode_ws_frame(_OP_CLOSE, struct.pack("!H", 1000))
            async with self._write_lock:
                self._writer.write(frame)
                await asyncio.wait_for(self._writer.drain(), timeout=1.0)
        except Exception:
            pass
        if self._reader_task is not None and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
        try:
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), timeout=1.0)
        except Exception:
            pass
        self._fire_disconnect()
