"""Minimal stdlib RFC6455 async WebSocket client for loopback CDP."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import struct
from urllib.parse import urlparse

__all__ = ["CdpWebSocket", "WebSocketError"]

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_OP_CONT = 0x0
_OP_TEXT = 0x1
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA
_MAX_FRAME_BYTES = 32 * 1024 * 1024


class WebSocketError(OSError):
    """Protocol or transport error on the CDP WebSocket."""


def _mask_payload(data: bytes, mask: bytes) -> bytes:
    return bytes(b ^ mask[i & 3] for i, b in enumerate(data))


def _encode_frame(opcode: int, payload: bytes) -> bytes:
    length = len(payload)
    header = bytearray([0x80 | opcode])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    mask = os.urandom(4)
    header.extend(mask)
    return bytes(header) + _mask_payload(payload, mask)


def _expected_accept(key: str) -> str:
    digest = hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class CdpWebSocket:
    """Async text WebSocket client over ``asyncio.open_connection``."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self._closed = False

    @classmethod
    async def connect(cls, url: str, *, timeout_s: float = 5.0) -> CdpWebSocket:
        parsed = urlparse(url)
        if parsed.scheme != "ws" or not parsed.hostname:
            raise WebSocketError(f"unsupported WebSocket URL: {url}")
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(parsed.hostname, port, limit=_MAX_FRAME_BYTES),
            timeout=timeout_s,
        )
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = f"{parsed.hostname}:{port}"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        try:
            writer.write(request.encode("ascii"))
            await asyncio.wait_for(writer.drain(), timeout=timeout_s)
            raw_headers = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=timeout_s
            )
        except Exception as exc:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            raise WebSocketError(f"websocket handshake failed: {exc}") from exc

        lines = raw_headers.decode("latin-1", "replace").split("\r\n")
        if not lines or " 101 " not in lines[0]:
            writer.close()
            raise WebSocketError(f"websocket rejected: {lines[0] if lines else 'empty'}")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        accept = headers.get("sec-websocket-accept")
        if accept is not None and accept != _expected_accept(key):
            writer.close()
            raise WebSocketError("websocket accept mismatch")
        return cls(reader, writer)

    @property
    def closed(self) -> bool:
        return self._closed

    async def send_text(self, text: str) -> None:
        if self._closed:
            raise WebSocketError("websocket is closed")
        frame = _encode_frame(_OP_TEXT, text.encode("utf-8"))
        async with self._write_lock:
            self._writer.write(frame)
            await self._writer.drain()

    async def _send_control(self, opcode: int, payload: bytes = b"") -> None:
        if self._closed:
            return
        frame = _encode_frame(opcode, payload[:125])
        with contextlib.suppress(OSError):
            async with self._write_lock:
                self._writer.write(frame)
                await self._writer.drain()

    async def _read_frame(self) -> tuple[bool, int, bytes]:
        head = await self._reader.readexactly(2)
        fin = bool(head[0] & 0x80)
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        length = head[1] & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", await self._reader.readexactly(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", await self._reader.readexactly(8))
        if length > _MAX_FRAME_BYTES:
            raise WebSocketError(f"frame too large: {length}")
        mask = await self._reader.readexactly(4) if masked else b""
        payload = await self._reader.readexactly(length) if length else b""
        if masked:
            payload = _mask_payload(payload, mask)
        return fin, opcode, payload

    async def recv_text(self) -> str | None:
        """Read the next text message, returning ``None`` on clean EOF/close."""
        chunks: list[bytes] = []
        in_fragment = False
        while not self._closed:
            try:
                fin, opcode, payload = await self._read_frame()
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self._closed = True
                return None
            if opcode == _OP_PING:
                await self._send_control(_OP_PONG, payload)
                continue
            if opcode == _OP_PONG:
                continue
            if opcode == _OP_CLOSE:
                await self._send_control(_OP_CLOSE)
                await self.close()
                return None
            if opcode == _OP_TEXT:
                chunks = [payload]
                in_fragment = not fin
                if fin:
                    return payload.decode("utf-8", "replace")
            elif opcode == _OP_CONT and in_fragment:
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8", "replace")
        return None

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), timeout=0.5)
