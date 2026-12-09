# -*- coding: utf-8 -*-
"""ACL-3104: the builder's `/api/creatives` pairs unmarked files by size, within a time budget.

Size reading must never break or slow the creatives list: a reader that raises,
or a slow folder, leaves today's name-only labels for the files it could not read.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from acl3104_media import no_network, png  # noqa: E402,F401
from src.fb_ads_rpa import media_dims  # noqa: E402

SAME = "Story: same file, Original"


@pytest.fixture(autouse=True)
def _offline_and_fresh_cache(no_network):
    media_dims.clear_cache()
    yield
    media_dims.clear_cache()


def _files(tmp_path, monkeypatch) -> dict:
    # Imported inside the test, as in test_builder_story_label: importing the web app
    # at collection time, before conftest isolates the environment, leaks state into
    # other tests of the same worker.
    from src.web import app as webapp

    monkeypatch.setattr(webapp, "get_creatives_root", lambda: str(tmp_path))
    body = asyncio.run(webapp.api_creatives()).body
    return {f["rel_path"]: f for f in json.loads(body)["files"]}


def _pairs(tmp_path, n: int) -> None:
    for i in range(n):
        (tmp_path / f"9_xx_{7000 + i}_a.png").write_bytes(png(1080, 1080))
        (tmp_path / f"9_xx_{7000 + i}_b.png").write_bytes(png(1080, 1920))


def test_unmarked_square_gets_size_partner(tmp_path, monkeypatch):
    (tmp_path / "es").mkdir()
    (tmp_path / "es" / "4_es_2403_a.png").write_bytes(png(1080, 1080))
    (tmp_path / "es" / "4_es_2403_b.png").write_bytes(png(1080, 1920))
    files = _files(tmp_path, monkeypatch)
    a, b = files["es/4_es_2403_a.png"], files["es/4_es_2403_b.png"]
    assert a["vertical_partner"] == "es/4_es_2403_b.png"
    assert a["story_label"] == "Story: 4_es_2403_b.png"
    assert b["square_file"] == "4_es_2403_a.png"
    assert "vertical_partner" not in b


def test_size_budget_caps_the_creatives_scan(tmp_path, monkeypatch):
    _pairs(tmp_path, 20)
    real = media_dims._read_uncached

    def slow(*a, **kw):
        time.sleep(0.3)
        return real(*a, **kw)

    monkeypatch.setattr(media_dims, "_read_uncached", slow)
    started = time.monotonic()
    files = _files(tmp_path, monkeypatch)
    assert time.monotonic() - started < 3.0
    assert len(files) == 40
    labels = [f["story_label"] for f in files.values()]
    assert any(label.startswith("Story: 9_xx_") for label in labels)
    assert SAME in labels


def test_cache_fills_on_next_call(tmp_path, monkeypatch):
    _pairs(tmp_path, 20)
    real = media_dims._read_uncached

    def slow(*a, **kw):
        time.sleep(0.3)
        return real(*a, **kw)

    monkeypatch.setattr(media_dims, "_read_uncached", slow)
    _files(tmp_path, monkeypatch)
    monkeypatch.setattr(media_dims, "_read_uncached", real)
    files = _files(tmp_path, monkeypatch)
    for i in range(20):
        assert files[f"9_xx_{7000 + i}_a.png"]["story_label"] == f"Story: 9_xx_{7000 + i}_b.png"
        assert files[f"9_xx_{7000 + i}_b.png"]["square_file"] == f"9_xx_{7000 + i}_a.png"


def test_reader_exception_keeps_the_list(tmp_path, monkeypatch):
    _pairs(tmp_path, 3)
    (tmp_path / "4_es_2403_post.mp4").write_bytes(b"x")
    (tmp_path / "4_es_2403_story.mp4").write_bytes(b"x")

    def boom(*a, **kw):
        raise RuntimeError("reader broke")

    monkeypatch.setattr(media_dims, "_read_uncached", boom)
    files = _files(tmp_path, monkeypatch)
    assert len(files) == 8
    assert all("story_label" in f for f in files.values())
    assert files["9_xx_7000_a.png"]["story_label"] == SAME
    assert files["4_es_2403_post.mp4"]["story_label"] == "Story: 4_es_2403_story.mp4"


def test_read_size_exception_keeps_the_list(tmp_path, monkeypatch):
    _pairs(tmp_path, 2)

    def boom(*a, **kw):
        raise RuntimeError("read_size broke")

    monkeypatch.setattr(media_dims, "read_size_ex", boom)
    files = _files(tmp_path, monkeypatch)
    assert len(files) == 4
    assert {f["story_label"] for f in files.values()} == {SAME}


def test_unique_numbers_read_no_sizes(tmp_path, monkeypatch):
    for i in range(5):
        (tmp_path / f"9_xx_{7000 + i}.png").write_bytes(png(1080, 1080 if i % 2 else 1920))
    (tmp_path / "9_xx_7000.mp4").write_bytes(b"x")       # same number, other kind
    calls = []
    real = media_dims.read_size_ex
    monkeypatch.setattr(media_dims, "read_size_ex", lambda *a, **kw: calls.append(a) or real(*a, **kw))
    files = _files(tmp_path, monkeypatch)
    assert len(files) == 6
    assert calls == []


def test_a_partly_read_group_keeps_the_name_only_label(tmp_path, monkeypatch):
    """The budget ran out after the small story was read: no pair until the big one is read too."""
    (tmp_path / "2403.png").write_bytes(png(1080, 1080))
    (tmp_path / "2403_a.png").write_bytes(png(720, 1280))
    (tmp_path / "2403_b.png").write_bytes(png(1080, 1920))
    real = media_dims._read_uncached
    clock = {"reads": 0}

    def counted(*a, **kw):
        clock["reads"] += 1
        return real(*a, **kw)

    class TwoReads(media_dims.Budget):
        def spent(self) -> bool:
            return clock["reads"] >= 2

    monkeypatch.setattr(media_dims, "_read_uncached", counted)
    monkeypatch.setattr(media_dims, "Budget", TwoReads)
    files = _files(tmp_path, monkeypatch)
    assert files["2403.png"]["story_label"] == SAME
    assert "vertical_partner" not in files["2403.png"]
    monkeypatch.setattr(media_dims, "Budget", lambda s: TwoReads.__mro__[1](10))
    files = _files(tmp_path, monkeypatch)
    assert files["2403.png"]["vertical_partner"] == "2403_b.png"


def test_builder_and_robot_agree(tmp_path, monkeypatch):
    from src.fb_ads_rpa import creative_pairing as cp

    (tmp_path / "es").mkdir()
    blobs = {"es/4_es_2403.png": png(1080, 1080), "es/4_es_2403_v.png": png(720, 1280),
             "es/1_ar_2403.png": png(1080, 1920), "es/4_es_2403_story.png": png(1080, 1920),
             "es/4_es_2404_post.png": png(1080, 1350), "es/4_es_2404.png": png(1080, 1920),
             "es/4_es_2405.png": png(1920, 1080), "es/4_es_2405_b.png": png(1080, 1920)}
    for rel, data in blobs.items():
        (tmp_path / rel).write_bytes(data)
    files = _files(tmp_path, monkeypatch)
    for rel in blobs:
        robot = cp.plan_for_path(str(tmp_path / rel))
        f = files[rel]
        assert f["story_label"] == robot.builder_label(), rel
        assert f.get("square_file", robot.square_file) == robot.square_file, rel
        has_partner = robot.replace_vertical and robot.square_file == f["filename"]
        assert ("vertical_partner" in f) == has_partner, rel
        if has_partner:
            assert f["vertical_partner"] == "es/" + robot.vertical_file, rel
