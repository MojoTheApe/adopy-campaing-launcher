# -*- coding: utf-8 -*-
"""ACL-3104: `media_dims.read_size` reads a creative's pixel size from its header.

It reads a bounded image header, or only the `moov` box of an MP4/MOV found by
seeking; it caches by (path, size, mtime), respects a time budget and never raises.
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from acl3104_media import box, jpeg, moov, mp4, mvhd, no_network, png  # noqa: E402,F401
from src.fb_ads_rpa import media_dims  # noqa: E402


@pytest.fixture(autouse=True)
def _offline_and_fresh_cache(no_network):
    media_dims.clear_cache()
    yield
    media_dims.clear_cache()


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_png_and_jpeg_sizes(tmp_path):
    p = _write(tmp_path, "4_es_2403_b.png", png(1080, 1920))
    assert media_dims.read_size(p) == media_dims.MediaSize(1080, 1920, p.stat().st_size)
    j = _write(tmp_path, "4_es_2403_a.jpg", jpeg(1080, 1350))
    size = media_dims.read_size(j)
    assert (size.width, size.height) == (1080, 1350)
    assert size.pixels == 1080 * 1350


def test_mp4_moov_at_start_and_end(tmp_path):
    a = _write(tmp_path, "4_es_2403_a.mp4", mp4(1080, 1920))
    b = _write(tmp_path, "4_es_2403_b.mov", mp4(1080, 1920, moov_last=True, filler=2 * 1024 * 1024))
    assert media_dims.read_size(a)[:2] == (1080, 1920)
    assert media_dims.read_size(b)[:2] == (1080, 1920)
    assert media_dims.read_size(b).bytes == b.stat().st_size


def test_rotated_mp4_is_portrait(tmp_path):
    p = _write(tmp_path, "4_es_2403_r.mp4", mp4(1920, 1080, rotate=True))
    assert media_dims.read_size(p)[:2] == (1080, 1920)


def test_broken_headers_return_none(tmp_path):
    ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00")
    cases = {
        "empty.png": b"",
        "soi_only.jpg": b"\xff\xd8",
        "cut.png": png(1080, 1080)[:20],
        "size_zero.mp4": struct.pack(">I", 0) + b"mdat" + b"\x00" * 32 + moov(1080, 1920),
        "huge64.mp4": ftyp + struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 1 << 40) + b"\x00" * 16,
        "moov_too_big.mp4": ftyp + struct.pack(">I", media_dims.MOOV_MAX_BYTES + 100) + b"moov" + b"\x00" * 64,
        "box_cap.mp4": b"".join(box(b"free", b"") for _ in range(70)) + moov(1080, 1920),
        "tiny_box.mp4": struct.pack(">I", 4) + b"free" + moov(1080, 1920),
        "garbage.mov": os.urandom(4096),
        "pic.webp": b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 32,
        "clip.webm": b"\x1a\x45\xdf\xa3" + b"\x00" * 32,
        "notes.txt": b"hello",
    }
    for name, data in cases.items():
        assert media_dims.read_size(_write(tmp_path, name, data)) is None, name
    (tmp_path / "folder.mp4").mkdir()
    assert media_dims.read_size(tmp_path / "folder.mp4") is None
    assert media_dims.read_size(tmp_path / "missing.png") is None
    assert media_dims.read_size("") is None
    assert media_dims.read_size(None) is None


def test_truncated_moov_without_tkhd_is_none(tmp_path):
    p = _write(tmp_path, "4_es_2403_t.mp4", box(b"ftyp", b"isom") + box(b"moov", mvhd()))
    assert media_dims.read_size(p) is None


def test_cache_by_path_size_mtime(tmp_path, monkeypatch):
    p = _write(tmp_path, "4_es_2403_a.png", png(1080, 1080))
    first = media_dims.read_size(p)
    real = media_dims._read_uncached

    def boom(*a, **kw):
        raise RuntimeError("must come from the cache")

    monkeypatch.setattr(media_dims, "_read_uncached", boom)
    assert media_dims.read_size(p) == first
    monkeypatch.setattr(media_dims, "_read_uncached", real)
    p.write_bytes(png(1080, 1920, tail=10))          # new size → new key
    assert media_dims.read_size(p)[:2] == (1080, 1920)


def test_unparsable_file_is_cached_as_none(tmp_path, monkeypatch):
    p = _write(tmp_path, "4_es_2403_a.png", b"not an image")
    assert media_dims.read_size(p) is None
    calls = []
    monkeypatch.setattr(media_dims, "_read_uncached", lambda *a, **kw: calls.append(a) or (None, True))
    assert media_dims.read_size(p) is None
    assert calls == []


def test_spent_budget_skips_uncached_but_serves_cached(tmp_path):
    cached = _write(tmp_path, "4_es_2403_a.png", png(1080, 1080))
    fresh = _write(tmp_path, "4_es_2403_b.png", png(1080, 1920))
    known = media_dims.read_size(cached)
    spent = media_dims.Budget(0)
    assert spent.spent()
    assert media_dims.read_size(cached, spent) == known
    assert media_dims.read_size(fresh, spent) is None


def test_budget_none_is_not_cached(tmp_path):
    p = _write(tmp_path, "4_es_2403_b.png", png(1080, 1920))
    assert media_dims.read_size(p, media_dims.Budget(0)) is None
    assert media_dims.read_size(p)[:2] == (1080, 1920)


def test_budget_cut_mid_walk_is_not_cached(tmp_path, monkeypatch):
    p = _write(tmp_path, "4_es_2403_b.mp4", mp4(1080, 1920, moov_last=True))

    class FlipBudget(media_dims.Budget):
        """Fresh at the start, spent once the walk has begun."""

        def __init__(self):
            super().__init__(10)
            self.calls = 0

        def spent(self) -> bool:
            self.calls += 1
            return self.calls > 1

    assert media_dims.read_size(p, FlipBudget()) is None
    assert media_dims.read_size(p)[:2] == (1080, 1920)


def test_stat_is_reused(tmp_path, monkeypatch):
    p = _write(tmp_path, "4_es_2403_a.png", png(1080, 1080))
    st = p.stat()
    real_stat = os.stat
    seen = []

    def spy(path, *a, **kw):
        seen.append(str(path))
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(media_dims.os, "stat", spy)
    assert media_dims.read_size(p, stat=st)[:2] == (1080, 1080)
    assert seen == []


def test_cache_eviction_drops_oldest_half(tmp_path, monkeypatch):
    monkeypatch.setattr(media_dims, "CACHE_MAX", 4)
    paths = [_write(tmp_path, f"9_xx_77{i:02d}.png", png(100 + i, 100)) for i in range(6)]
    for p in paths:
        media_dims.read_size(p)
    assert len(media_dims._CACHE) <= 4


def test_moov_read_is_budgeted_in_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(media_dims, "_READ_CHUNK", 64)
    p = _write(tmp_path, "4_es_2403_b.mp4", mp4(1080, 1920))

    class CountBudget(media_dims.Budget):
        """Spent after a fixed number of checks: inside the moov read."""

        def __init__(self, checks):
            super().__init__(10)
            self.left = checks

        def spent(self) -> bool:
            self.left -= 1
            return self.left < 0

    # read_size check, ftyp box, moov box, then the first moov chunk is cut.
    assert media_dims.read_size_ex(p, CountBudget(3)) == (None, False)
    assert media_dims.read_size(p)[:2] == (1080, 1920)


def test_read_size_ex_reports_budget_cuts(tmp_path):
    p = _write(tmp_path, "4_es_2403_b.png", png(1080, 1920))
    assert media_dims.read_size_ex(p, media_dims.Budget(0)) == (None, False)
    assert media_dims.read_size_ex(tmp_path / "missing.png") == (None, False)   # an OSError: unread
    size, complete = media_dims.read_size_ex(p)
    assert complete and size[:2] == (1080, 1920)
    assert media_dims.read_size_ex(p, media_dims.Budget(0)) == (size, True)   # cached


def test_locked_file_is_not_cached(tmp_path, monkeypatch):
    p = _write(tmp_path, "4_es_2403_a.png", png(1080, 1080))
    real = media_dims._read_uncached

    def locked(*a, **kw):
        raise PermissionError("in use")

    monkeypatch.setattr(media_dims, "_read_uncached", locked)
    assert media_dims.read_size(p) is None
    monkeypatch.setattr(media_dims, "_read_uncached", real)
    assert media_dims.read_size(p)[:2] == (1080, 1080)


def test_unexpected_error_is_logged_once(tmp_path, monkeypatch, caplog):
    p = _write(tmp_path, "4_es_2403_a.png", png(1080, 1080))
    q = _write(tmp_path, "4_es_2403_b.png", png(1080, 1920))
    monkeypatch.setattr(media_dims, "_LOGGED", set())

    def bug(*a, **kw):
        raise AttributeError("preflight_rules moved")

    monkeypatch.setattr(media_dims, "_read_uncached", bug)
    with caplog.at_level("WARNING", logger=media_dims.__name__):
        assert media_dims.read_size(p) is None
        assert media_dims.read_size(q) is None
    hits = [r for r in caplog.records if "media size reader failed" in r.getMessage()]
    assert len(hits) == 1 and "AttributeError" in hits[0].getMessage()


def test_moov_over_the_cap_is_not_read(tmp_path, monkeypatch):
    """T1: a real moov larger than MOOV_MAX_BYTES is skipped (the cap check itself)."""
    p = _write(tmp_path, "4_es_2403_b.mp4", mp4(1080, 1920))
    monkeypatch.setattr(media_dims, "MOOV_MAX_BYTES", 64)
    assert media_dims.read_size_ex(p) == (None, True)
    media_dims.clear_cache()
    monkeypatch.setattr(media_dims, "MOOV_MAX_BYTES", 16 * 1024 * 1024)
    assert media_dims.read_size(p)[:2] == (1080, 1920)


def test_os_errors_and_bugs_are_unread(tmp_path, monkeypatch):
    """F2: a locked file or a reader bug is "unread" (complete=False), never a known unknown."""
    p = _write(tmp_path, "4_es_2403_a.png", png(1080, 1080))

    def locked(*a, **kw):
        raise PermissionError("in use")

    monkeypatch.setattr(media_dims, "_read_uncached", locked)
    assert media_dims.read_size_ex(p) == (None, False)
    monkeypatch.setattr(media_dims, "_LOGGED", set())

    def bug(*a, **kw):
        raise AttributeError("moved")

    monkeypatch.setattr(media_dims, "_read_uncached", bug)
    assert media_dims.read_size_ex(p) == (None, False)
