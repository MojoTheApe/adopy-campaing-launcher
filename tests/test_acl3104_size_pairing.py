# -*- coding: utf-8 -*-
"""ACL-3104: a file without a _post/_square/_story marker gets its Feed/Stories role from its size.

Owner, 2026-12-07 (#2104): 1:1 or 4:5 → Feed, 9:16 → Stories; when several files
fit a role, the largest wins. Answers Q1a–Q4a (2026-12-09): largest = pixels, then
bytes, then today's name order; the same prefix before size; one rule for marked
files too; a marked and an unmarked file can pair.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from acl3104_media import mp4, no_network, png  # noqa: E402,F401
from src.fb_ads_rpa import creative_pairing as cp  # noqa: E402
from src.fb_ads_rpa import media_dims  # noqa: E402
from src.fb_ads_rpa.media_dims import MediaSize  # noqa: E402


@pytest.fixture(autouse=True)
def _offline_and_fresh_cache(no_network):
    media_dims.clear_cache()
    yield
    media_dims.clear_cache()


def sizes(table: dict[str, tuple]) -> "Spy":
    return Spy({n: MediaSize(*wh, *(() if len(wh) == 3 else (1000,))) for n, wh in table.items()})


class Spy:
    """A dict-backed `size_of` that records every name it was asked for."""

    def __init__(self, table: dict[str, MediaSize | None]):
        self.table = table
        self.calls: list[str] = []

    def __call__(self, name: str):
        self.calls.append(name)
        return self.table.get(name)


def _tuple(plan: cp.CropPlan) -> tuple:
    return (plan.square_file, plan.vertical_file, plan.replace_vertical, plan.rule, plan.number)


def test_square_and_vertical_without_marker_pair():
    names = ["4_es_2403_a.jpg", "4_es_2403_b.jpg"]
    size_of = sizes({"4_es_2403_a.jpg": (1080, 1080), "4_es_2403_b.jpg": (1080, 1920)})
    assert _tuple(cp.plan("4_es_2403_a.jpg", names, size_of)) == (
        "4_es_2403_a.jpg", "4_es_2403_b.jpg", True, "size_pair", "2403")
    story = cp.plan("4_es_2403_b.jpg", names, size_of)
    assert (story.square_file, story.vertical_file, story.replace_vertical) == (
        "4_es_2403_a.jpg", "4_es_2403_b.jpg", True)
    assert cp.plan("4_es_2403_a.jpg", names, size_of).builder_label() == "Story: 4_es_2403_b.jpg"


def test_four_by_five_is_feed():
    names = ["4_es_2403_a.mp4", "4_es_2403_b.mp4"]
    size_of = sizes({"4_es_2403_a.mp4": (1080, 1350), "4_es_2403_b.mp4": (1080, 1920)})
    assert _tuple(cp.plan("4_es_2403_a.mp4", names, size_of))[:4] == (
        "4_es_2403_a.mp4", "4_es_2403_b.mp4", True, "size_pair")


def test_largest_wins_among_candidates():
    feed = "4_es_2403.jpg"
    # More pixels wins over a shorter name.
    names = [feed, "4_es_2403_v1.jpg", "4_es_2403_vv2.jpg"]
    size_of = sizes({feed: (1080, 1080), "4_es_2403_v1.jpg": (720, 1280), "4_es_2403_vv2.jpg": (1080, 1920)})
    assert cp.plan(feed, names, size_of).vertical_file == "4_es_2403_vv2.jpg"
    # Equal pixels: the heavier file wins.
    size_of = sizes({feed: (1080, 1080), "4_es_2403_v1.jpg": (1080, 1920, 500),
                     "4_es_2403_vv2.jpg": (1080, 1920, 900)})
    assert cp.plan(feed, names, size_of).vertical_file == "4_es_2403_vv2.jpg"
    # Equal pixels and bytes: today's order, the shorter name.
    size_of = sizes({feed: (1080, 1080), "4_es_2403_v1.jpg": (1080, 1920), "4_es_2403_vv2.jpg": (1080, 1920)})
    assert cp.plan(feed, names, size_of).vertical_file == "4_es_2403_v1.jpg"
    # Q3a: marked candidates are ranked by size as well (today: the shorter name).
    names = ["4_es_2403_post.mp4", "4_es_2403_story.mp4", "4_es_2403_x_story.mp4"]
    size_of = sizes({"4_es_2403_story.mp4": (720, 1280), "4_es_2403_x_story.mp4": (1080, 1920)})
    assert cp.plan("4_es_2403_post.mp4", names).vertical_file == "4_es_2403_story.mp4"
    plan = cp.plan("4_es_2403_post.mp4", names, size_of)
    assert (plan.vertical_file, plan.rule) == ("4_es_2403_x_story.mp4", "pair")


def test_same_prefix_beats_larger_other_prefix():
    names = ["4_es_2403.jpg", "4_es_2403_v.jpg", "1_ar_2403.jpg"]
    size_of = sizes({"4_es_2403.jpg": (1080, 1080), "4_es_2403_v.jpg": (720, 1280), "1_ar_2403.jpg": (1080, 1920)})
    assert cp.plan("4_es_2403.jpg", names, size_of).vertical_file == "4_es_2403_v.jpg"


def test_role_from_size_tolerance_and_landscape():
    assert cp.role_from_size((1080, 1080)) == cp.POST
    assert cp.role_from_size((1080, 1349)) == cp.POST
    assert cp.role_from_size(MediaSize(1080, 1350, 1)) == cp.POST
    assert cp.role_from_size((1080, 1921)) == cp.STORY
    assert cp.role_from_size((1920, 1080)) == cp.NONE
    assert cp.role_from_size((1080, 1500)) == cp.NONE
    assert cp.role_from_size(None) == cp.NONE
    assert cp.role_from_size((0, 0)) == cp.NONE
    assert cp.role_from_size((1080, 0)) == cp.NONE


# The names of tests/test_creative_pairing.py and its folders.
TODAY_FOLDERS = [
    ["4_es_2403_post.mp4", "4_es_2403_story.mp4"],
    ["1_eslat_2243_square.mp4", "1_eslat_2243_story.mp4"],
    ["4_es_2403_post.mp4", "4_es_2404_story.mp4"],
    ["2403.mp4", "4_es_2403_story.mp4"],
    ["4_es_2403_post.mp4", "2_ar_2403_story.mp4", "4_es_2403_story.mp4", "4_es_2403_story.jpg"],
    ["4_es_2403.jpg", "4_es_2403_a.jpg", "4_es_2403_b.jpg", "4_es_2403_x_story.jpg", "CCblk.mp4"],
]


def test_unknown_size_keeps_today():
    for folder in TODAY_FOLDERS:
        for name in folder:
            assert cp.plan(name, folder, lambda n: None) == cp.plan(name, folder), (name, folder)


def test_size_without_a_role_keeps_today():
    for folder in TODAY_FOLDERS:
        landscape = Spy({n: MediaSize(1920, 1080, 10) for n in folder})
        for name in folder:
            assert cp.plan(name, folder, landscape) == cp.plan(name, folder), (name, folder)


def test_marked_pair_reads_no_size():
    names = ["4_es_2403_post.mp4", "4_es_2403_story.mp4"]
    spy = Spy({})
    assert cp.plan("4_es_2403_post.mp4", names, spy) == cp.plan("4_es_2403_post.mp4", names)
    assert cp.plan("4_es_2403_story.mp4", names, spy) == cp.plan("4_es_2403_story.mp4", names)
    assert spy.calls == []
    assert cp.plan("4_es_2403_post.mp4", names, spy).rule == "pair"


def test_no_siblings_reads_no_size():
    spy = Spy({})
    plan = cp.plan("4_es_2403.jpg", ["4_es_2403.jpg", "4_es_2404.jpg", "4_es_2403.mp4"], spy)
    assert plan.rule == "no_marker"
    assert spy.calls == []


def test_unmarked_with_unknown_size_reads_no_siblings():
    spy = Spy({"4_es_2403_b.jpg": MediaSize(1080, 1920, 1)})
    plan = cp.plan("4_es_2403_a.jpg", ["4_es_2403_a.jpg", "4_es_2403_b.jpg"], spy)
    assert plan.rule == "no_marker"
    assert spy.calls == ["4_es_2403_a.jpg"]


def test_each_name_read_once_per_plan():
    names = ["4_es_2403_a.jpg", "4_es_2403_b.jpg", "4_es_2403_c.jpg", "4_es_2403_d.jpg"]
    spy = sizes({"4_es_2403_a.jpg": (1080, 1080), "4_es_2403_b.jpg": (1080, 1920),
                 "4_es_2403_c.jpg": (720, 1280), "4_es_2403_d.jpg": (1080, 1350)})
    assert cp.plan("4_es_2403_a.jpg", names, spy).vertical_file == "4_es_2403_b.jpg"
    assert sorted(spy.calls) == sorted(set(spy.calls))


def test_mixed_marker_and_size_pair():
    names = ["4_es_2403.jpg", "4_es_2403_story.jpg"]
    size_of = sizes({"4_es_2403.jpg": (1080, 1080)})
    plan = cp.plan("4_es_2403.jpg", names, size_of)
    assert _tuple(plan) == ("4_es_2403.jpg", "4_es_2403_story.jpg", True, "size_pair", "2403")
    back = cp.plan("4_es_2403_story.jpg", names, size_of)
    assert (back.square_file, back.vertical_file, back.rule) == ("4_es_2403.jpg", "4_es_2403_story.jpg", "size_pair")
    # A marker wins over the size: a 9:16 file named _post stays Feed.
    names = ["4_es_2403_post.jpg", "4_es_2403.jpg"]
    size_of = sizes({"4_es_2403_post.jpg": (1080, 1920), "4_es_2403.jpg": (1080, 1920)})
    assert _tuple(cp.plan("4_es_2403_post.jpg", names, size_of)) == (
        "4_es_2403_post.jpg", "4_es_2403.jpg", True, "size_pair", "2403")


def test_image_never_pairs_with_video_by_size():
    names = ["4_es_2403.jpg", "4_es_2403.mp4"]
    size_of = sizes({"4_es_2403.jpg": (1080, 1080), "4_es_2403.mp4": (1080, 1920)})
    assert cp.plan("4_es_2403.jpg", names, size_of).rule == "no_marker"
    assert cp.plan("4_es_2403.mp4", names, size_of).rule == "no_marker"


def test_size_reader_exception_is_unknown():
    def boom(name):
        raise OSError("drive gone")

    names = ["4_es_2403_a.jpg", "4_es_2403_b.jpg"]
    assert cp.plan("4_es_2403_a.jpg", names, boom) == cp.plan("4_es_2403_a.jpg", names)


def test_plan_for_path_pairs_by_size(tmp_path):
    from src.fb_ads_rpa import crop_step

    (tmp_path / "9_xx_7777_a.png").write_bytes(png(1080, 1080))
    (tmp_path / "9_xx_7777_b.png").write_bytes(png(1080, 1920))
    (tmp_path / "9_xx_7777_c.png").write_bytes(b"x")
    plan = cp.plan_for_path(str(tmp_path / "9_xx_7777_a.png"))
    assert _tuple(plan) == ("9_xx_7777_a.png", "9_xx_7777_b.png", True, "size_pair", "7777")
    assert crop_step.plan_for(str(tmp_path / "9_xx_7777_a.png")) == plan
    back = cp.plan_for_path(str(tmp_path / "9_xx_7777_b.png"))
    assert (back.square_file, back.vertical_file, back.replace_vertical) == (
        "9_xx_7777_a.png", "9_xx_7777_b.png", True)
    assert cp.plan_for_path(str(tmp_path / "9_xx_7777_c.png")).rule == "no_marker"


def test_ratio_constants_match_creator():
    from src.fb_api import creator

    assert cp.FEED_RATIOS == creator.MAIN_RATIOS
    assert cp.STORY_RATIOS[0] in creator.VERTICAL_RATIOS
    assert cp.RATIO_TOLERANCE == creator.RATIO_TOLERANCE


def test_a_budget_unread_file_never_decides_a_pair():
    """A sibling the builder had no time to read must not let a smaller read one win."""
    names = ["2403.mp4", "2403_a.mp4", "2403_b.mp4"]
    size_of = Spy({"2403.mp4": MediaSize(1080, 1080, 1), "2403_a.mp4": MediaSize(720, 1280, 1),
                   "2403_b.mp4": cp.UNREAD})
    assert cp.plan("2403.mp4", names, size_of) == cp.plan("2403.mp4", names)
    # The chosen file itself unread: today's result as well.
    size_of = Spy({"2403.mp4": cp.UNREAD, "2403_a.mp4": MediaSize(720, 1280, 1)})
    assert cp.plan("2403.mp4", names, size_of) == cp.plan("2403.mp4", names)
    # A marked candidate unread for ranking (Q3a): the name-only pick, not a guess.
    names = ["4_es_2403_post.mp4", "4_es_2403_story.mp4", "4_es_2403_x_story.mp4"]
    size_of = Spy({"4_es_2403_story.mp4": cp.UNREAD, "4_es_2403_x_story.mp4": MediaSize(1080, 1920, 1)})
    assert cp.plan("4_es_2403_post.mp4", names, size_of) == cp.plan("4_es_2403_post.mp4", names)
    # A readable file without a role (landscape) does not block the pair.
    names = ["2403.mp4", "2403_a.mp4", "2403_b.mp4"]
    size_of = Spy({"2403.mp4": MediaSize(1080, 1080, 1), "2403_a.mp4": MediaSize(1080, 1920, 1),
                   "2403_b.mp4": MediaSize(1920, 1080, 1)})
    assert cp.plan("2403.mp4", names, size_of).vertical_file == "2403_a.mp4"


def test_marked_candidate_with_unknown_size_keeps_today():
    """F1 (review R1209N): a marked file whose size cannot be read keeps its marker role and
    today's order; it never ranks as 0 px and loses to a readable sibling."""
    names = ["4_es_2403_post.mp4", "4_es_2403_story.mp4", "4_es_2403_v2.mp4"]
    size_of = Spy({"4_es_2403_v2.mp4": MediaSize(720, 1280, 1)})
    plan = cp.plan("4_es_2403_post.mp4", names, size_of)
    assert (plan.vertical_file, plan.rule) == ("4_es_2403_story.mp4", "pair")
    # Two marked stories, one unreadable: today's order (the shorter name).
    names = ["4_es_2403_post.mp4", "4_es_2403_story.mp4", "4_es_2403_x_story.mp4"]
    size_of = Spy({"4_es_2403_x_story.mp4": MediaSize(1080, 1920, 1)})
    assert cp.plan("4_es_2403_post.mp4", names, size_of) == cp.plan("4_es_2403_post.mp4", names)
    # The other way round: an unreadable unmarked chosen file with a marked feed sibling.
    names = ["4_es_2403_post.jpg", "4_es_2403_story.jpg", "4_es_2403_b.jpg"]
    size_of = Spy({"4_es_2403_b.jpg": MediaSize(1080, 1920, 1)})
    back = cp.plan("4_es_2403_story.jpg", names, size_of)
    assert (back.square_file, back.rule) == ("4_es_2403_post.jpg", "pair")


def test_plan_for_path_keeps_a_broken_marked_story(tmp_path):
    """The reviewer's repro on disk: post 1:1, broken-header _story, unmarked 720x1280."""
    (tmp_path / "4_es_2403_post.mp4").write_bytes(mp4(1080, 1080))
    (tmp_path / "4_es_2403_story.mp4").write_bytes(b"broken header")
    (tmp_path / "4_es_2403_v2.mp4").write_bytes(mp4(720, 1280))
    plan = cp.plan_for_path(str(tmp_path / "4_es_2403_post.mp4"))
    assert (plan.vertical_file, plan.rule) == ("4_es_2403_story.mp4", "pair")


def test_a_failing_read_is_unread_not_unknown(tmp_path, monkeypatch):
    """F2: a locked candidate or a reader bug never lets a smaller readable file win."""
    for name, data in (("2403.mp4", mp4(1080, 1080)), ("2403_a.mp4", mp4(1080, 1920)),
                       ("2403_b.mp4", mp4(720, 1280))):
        (tmp_path / name).write_bytes(data)
    real = media_dims._read_uncached

    def locked(path, *a, **kw):
        if path.endswith("2403_a.mp4"):
            raise PermissionError("in use")
        return real(path, *a, **kw)

    monkeypatch.setattr(media_dims, "_read_uncached", locked)
    names = ["2403.mp4", "2403_a.mp4", "2403_b.mp4"]
    assert cp.plan_for_path(str(tmp_path / "2403.mp4")) == cp.plan("2403.mp4", names)
    monkeypatch.setattr(media_dims, "_read_uncached", real)
    assert cp.plan_for_path(str(tmp_path / "2403.mp4")).vertical_file == "2403_a.mp4"

    def buggy(name):
        if name == "2403_a.mp4":
            raise AttributeError("bug")
        return {"2403.mp4": MediaSize(1080, 1080, 1), "2403_b.mp4": MediaSize(720, 1280, 1)}[name]

    assert cp.plan("2403.mp4", names, buggy) == cp.plan("2403.mp4", names)


def test_equal_size_tie_is_shorter_name_then_alphabetical():
    """T2: equal pixels and bytes → today's order: length first, then the name."""
    names = ["4_es_2403.jpg", "4_es_2403_aa.jpg", "4_es_2403_z.jpg", "4_es_2403_y.jpg"]
    size_of = sizes({"4_es_2403.jpg": (1080, 1080), "4_es_2403_aa.jpg": (1080, 1920),
                     "4_es_2403_z.jpg": (1080, 1920), "4_es_2403_y.jpg": (1080, 1920)})
    assert cp.plan("4_es_2403.jpg", names, size_of).vertical_file == "4_es_2403_y.jpg"
    names = ["4_es_2403.jpg", "4_es_2403_aa.jpg", "4_es_2403_z.jpg"]
    assert cp.plan("4_es_2403.jpg", names, size_of).vertical_file == "4_es_2403_z.jpg"


def test_tolerance_boundaries():
    """T3: the behaviour at the edges of the 1.5 % tolerance, not only the constant."""
    assert cp.role_from_size((1080, 1370)) == cp.POST       # 0.788, within 1.5 % of 0.8
    assert cp.role_from_size((1080, 1375)) == cp.NONE       # 0.785
    assert cp.role_from_size((1080, 1065)) == cp.POST       # 1.014
    assert cp.role_from_size((1080, 1060)) == cp.NONE       # 1.019
    assert cp.role_from_size((1080, 1940)) == cp.STORY      # 0.5567, within 1.5 % of 0.5625
    assert cp.role_from_size((1080, 1960)) == cp.NONE       # 0.551
