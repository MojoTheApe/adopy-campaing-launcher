# -*- coding: utf-8 -*-
"""Synthetic media headers for the ACL-3104 tests (no real creatives).

PNG/JPEG carry only the header the size reader needs; MP4/MOV are a box tree
`ftyp` + `moov(trak(tkhd))` + `mdat` built byte by byte.
"""
from __future__ import annotations

import socket
import struct

import pytest


def png(width: int, height: int, tail: int = 0) -> bytes:
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"
            + b"\x00" * tail)


def jpeg(width: int, height: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def tkhd(width: int, height: int, rotate: bool = False) -> bytes:
    head = b"\x00\x00\x00\x07" + b"\x00" * 20 + b"\x00" * 8 + b"\x00" * 8   # v0: 40 bytes up to the matrix
    a, b = (0, 0x10000) if rotate else (0x10000, 0)
    matrix = struct.pack(">iiiiiiiii", a, b, 0, -b if rotate else 0, a, 0, 0, 0, 0x40000000)
    return box(b"tkhd", head + matrix + struct.pack(">II", width << 16, height << 16))


def mvhd(seconds: int = 10) -> bytes:
    return box(b"mvhd", b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, seconds * 1000)
               + b"\x00" * 80)


def moov(width: int, height: int, rotate: bool = False) -> bytes:
    return box(b"moov", mvhd() + box(b"trak", tkhd(width, height, rotate)))


def mp4(width: int, height: int, *, moov_last: bool = False, filler: int = 64,
        rotate: bool = False) -> bytes:
    ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    mdat = box(b"mdat", b"\x00" * filler)
    m = moov(width, height, rotate)
    return ftyp + (mdat + m if moov_last else m + mdat)


@pytest.fixture
def no_network(monkeypatch):
    """No DNS and no connection outside loopback (Windows asyncio uses a loopback socketpair)."""
    real_connect = socket.socket.connect

    def refuse_dns(*a, **kw):
        raise AssertionError("ACL-3104 tests must not resolve names")

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"ACL-3104 tests must not connect to {host}")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", refuse_dns)
    monkeypatch.setattr(socket, "gethostbyname", refuse_dns)
    monkeypatch.setattr(socket.socket, "connect", connect)
