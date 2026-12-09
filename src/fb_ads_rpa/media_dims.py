"""Pixel size of a creative file, read from its header (ACL-3104).

Feed/Stories pairing (`creative_pairing.plan`) gives a file without a
`_post`/`_square`/`_story` marker its role from its size. This module reads that
size cheaply and safely:

* images (PNG/GIF/JPEG): the first `IMAGE_HEAD_BYTES` only, parsed by
  `preflight_rules.image_size`; WebP/AVIF/BMP stay unknown;
* MP4/MOV/M4V: the top-level boxes are walked by seeking (at most
  `MAX_TOP_BOXES`), and only the `moov` box (at most `MOOV_MAX_BYTES`) is read and
  parsed by `preflight_rules.video_info`; other video kinds stay unknown;
* results are cached by (path, size, mtime); a `None` caused by a time budget is
  never cached, so a later call reads the file;
* `read_size` never raises: anything unreadable is `None` ("unknown size"), and an
  unknown size means today's name-only pairing.
"""
from __future__ import annotations

import logging
import os
import stat as stat_mod
import struct
import threading
import time
from typing import NamedTuple

IMAGE_HEAD_BYTES = 512 * 1024
MOOV_MAX_BYTES = 16 * 1024 * 1024
MAX_TOP_BOXES = 64
CACHE_MAX = 16384
_READ_CHUNK = 1024 * 1024

log = logging.getLogger(__name__)

_MOOV_EXTS = frozenset({".mp4", ".mov", ".m4v"})


class MediaSize(NamedTuple):
    width: int
    height: int
    bytes: int

    @property
    def pixels(self) -> int:
        return self.width * self.height


class Budget:
    """A wall-clock allowance shared by all reads of one call (monotonic clock)."""

    def __init__(self, seconds: float):
        self._deadline = time.monotonic() + max(0.0, float(seconds))
        self._zero = float(seconds) <= 0

    def spent(self) -> bool:
        return self._zero or time.monotonic() >= self._deadline


_CACHE: dict[tuple, MediaSize | None] = {}
_LOCK = threading.Lock()          # /api/creatives threads and RPA threads share the cache
_LOGGED: set[str] = set()


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _log_once(exc: BaseException) -> None:
    """An unexpected error (a bug, not a bad file) is logged once per type per process."""
    name = type(exc).__name__
    if name in _LOGGED:
        return
    _LOGGED.add(name)
    log.warning("ACL-3104 media size reader failed (%s: %s); sizes read as unknown", name, exc,
                exc_info=True)


def _known(w, h, size_bytes: int) -> MediaSize | None:
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return MediaSize(w, h, int(size_bytes))


def _read_image(path: str, size_bytes: int) -> MediaSize | None:
    from src.fb_api import preflight_rules

    with open(path, "rb") as fh:
        head = fh.read(IMAGE_HEAD_BYTES)
    wh = preflight_rules.image_size(head)
    return _known(*wh, size_bytes) if wh else None


def _read_moov(path: str, size_bytes: int, budget: Budget | None) -> tuple[MediaSize | None, bool]:
    from src.fb_api import preflight_rules

    with open(path, "rb") as fh:
        pos = 0
        for _ in range(MAX_TOP_BOXES):
            if budget is not None and budget.spent():
                return None, False
            if pos + 8 > size_bytes:
                return None, True
            fh.seek(pos)
            head = fh.read(16)
            if len(head) < 8:
                return None, True
            box_size, kind = struct.unpack(">I4s", head[:8])
            header = 8
            if box_size == 1:
                if len(head) < 16:
                    return None, True
                box_size = struct.unpack(">Q", head[8:16])[0]
                header = 16
            elif box_size == 0:
                box_size = size_bytes - pos          # the box runs to the end of the file
            if box_size < header or pos + box_size > size_bytes:
                return None, True
            if kind == b"moov":
                if box_size > MOOV_MAX_BYTES:
                    return None, True
                fh.seek(pos)
                parts, got = [], 0
                while got < box_size:
                    if budget is not None and budget.spent():
                        return None, False
                    chunk = fh.read(min(_READ_CHUNK, box_size - got))
                    if not chunk:
                        return None, True
                    parts.append(chunk)
                    got += len(chunk)
                data = b"".join(parts)
                info = preflight_rules.video_info(data) or {}
                return _known(info.get("width"), info.get("height"), size_bytes), True
            pos += box_size
    return None, True


def _read_uncached(path: str, size_bytes: int, budget: Budget | None) -> tuple[MediaSize | None, bool]:
    """Do the I/O. Returns (size or None, complete); complete is False when the budget cut the read.

    Tests monkeypatch this hook, never `read_size`, so the cache and budget logic still runs.
    """
    from src.fb_ads_rpa import creative_pairing

    ext = os.path.splitext(path)[1].lower()
    kind = creative_pairing.media_kind(path)
    if kind == "image":
        return _read_image(path, size_bytes), True
    if kind == "video" and ext in _MOOV_EXTS:
        return _read_moov(path, size_bytes, budget)
    return None, True


def read_size_ex(path, budget: Budget | None = None,
                 stat: os.stat_result | None = None) -> tuple[MediaSize | None, bool]:
    """`read_size` plus `complete`: False when the file was not read to the end (the budget,
    an OSError such as a locked file, or a reader bug); True for a size or a finished
    "unknown" (unsupported kind, malformed header, not a regular file).

    The builder uses `complete` so that a file it had no time to read never decides a pair.
    """
    try:
        if not path:
            return None, True
        p = os.path.abspath(os.fspath(path))
        st = stat if stat is not None else os.stat(p)
        if not stat_mod.S_ISREG(st.st_mode):
            return None, True
        key = (os.path.normcase(p), st.st_size, st.st_mtime_ns)
        with _LOCK:
            if key in _CACHE:
                return _CACHE[key], True
        if budget is not None and budget.spent():
            return None, False
        try:
            size, complete = _read_uncached(p, st.st_size, budget)
        except OSError:
            return None, False           # locked or gone: unread, not cached, the next call tries again
        except (struct.error, ValueError, IndexError, TypeError):
            size, complete = None, True  # a malformed header: cached as unknown
        if complete:
            with _LOCK:
                if len(_CACHE) >= CACHE_MAX:
                    for old in list(_CACHE)[: max(1, len(_CACHE) // 2)]:
                        _CACHE.pop(old, None)
                _CACHE[key] = size
        return size, complete
    except OSError:
        return None, False
    except Exception as exc:  # a bug must not break pairing, but it is logged; unread, not "unknown"
        _log_once(exc)
        return None, False


def read_size(path, budget: Budget | None = None, stat: os.stat_result | None = None) -> MediaSize | None:
    """(width, height, bytes) of a creative file, or None when unknown. Never raises.

    A cached result is returned even when `budget` is spent; an uncached file is
    not read once it is. `stat` (already taken by the caller) saves one `os.stat`.
    """
    return read_size_ex(path, budget, stat)[0]
