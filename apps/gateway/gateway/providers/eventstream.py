"""AWS event-stream binary framing parser (used by Bedrock ConverseStream).

Frame: total_len(4) headers_len(4) prelude_crc(4) headers payload message_crc(4), big-endian.
Both CRC32s are verified.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from typing import Any


class EventStreamError(ValueError):
    pass


@dataclass
class EventMessage:
    headers: dict[str, Any] = field(default_factory=dict)
    payload: bytes = b""


def _parse_headers(buf: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {}
    i, n = 0, len(buf)
    try:
        while i < n:
            ln = buf[i]
            i += 1
            name = buf[i:i + ln].decode("utf-8")
            i += ln
            t = buf[i]
            i += 1
            if t == 0:
                val: Any = True
            elif t == 1:
                val = False
            elif t == 2:
                val = struct.unpack_from(">b", buf, i)[0]
                i += 1
            elif t == 3:
                val = struct.unpack_from(">h", buf, i)[0]
                i += 2
            elif t == 4:
                val = struct.unpack_from(">i", buf, i)[0]
                i += 4
            elif t in (5, 8):
                val = struct.unpack_from(">q", buf, i)[0]
                i += 8
            elif t in (6, 7):
                vl = struct.unpack_from(">H", buf, i)[0]
                i += 2
                raw = buf[i:i + vl]
                i += vl
                val = raw.decode("utf-8") if t == 7 else raw
            elif t == 9:
                val = buf[i:i + 16].hex()
                i += 16
            else:
                raise EventStreamError(f"unknown header type {t}")
            out[name] = val
    except (IndexError, struct.error, UnicodeDecodeError) as exc:
        raise EventStreamError("malformed event-stream headers") from exc
    return out


class EventStreamParser:
    """Incremental parser: feed() arbitrary byte chunks, get complete messages back."""

    MAX_FRAME = 16 * 1024 * 1024

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[EventMessage]:
        self._buf.extend(data)
        out: list[EventMessage] = []
        while len(self._buf) >= 12:
            total, hlen, pcrc = struct.unpack_from(">III", self._buf, 0)
            if zlib.crc32(bytes(self._buf[:8])) & 0xFFFFFFFF != pcrc:
                raise EventStreamError("prelude CRC mismatch")
            if total < 16 + hlen or total > self.MAX_FRAME:
                raise EventStreamError("invalid frame length")
            if len(self._buf) < total:
                break
            frame = bytes(self._buf[:total])
            del self._buf[:total]
            (mcrc,) = struct.unpack_from(">I", frame, total - 4)
            if zlib.crc32(frame[:-4]) & 0xFFFFFFFF != mcrc:
                raise EventStreamError("message CRC mismatch")
            headers = _parse_headers(frame[12:12 + hlen])
            out.append(EventMessage(headers, frame[12 + hlen:total - 4]))
        return out

    def finish(self) -> None:
        if self._buf:
            raise EventStreamError("truncated event-stream frame")


def encode_message(headers: dict[str, str], payload: bytes) -> bytes:
    """Encode a frame with string headers (used by tests and mocks)."""
    hb = b""
    for k, v in headers.items():
        kb, vb = k.encode(), v.encode()
        hb += bytes([len(kb)]) + kb + b"\x07" + struct.pack(">H", len(vb)) + vb
    total = 12 + len(hb) + len(payload) + 4
    prelude = struct.pack(">II", total, len(hb))
    prelude += struct.pack(">I", zlib.crc32(prelude) & 0xFFFFFFFF)
    body = prelude + hb + payload
    return body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
