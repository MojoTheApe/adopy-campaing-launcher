"""Post / Story pair of a creative: which file goes on which Crop card (ACL-1426).

Owner rules, 2026-10-01 (Issue #426):

* Creative files are named like `4_es_2403_post.mp4`, `2_ar_2221_story.mp4`,
  `1_eslat_2243_square.mp4`. The **creative number** (`2403`) identifies a pair;
  `_square` counts as `_post`.
* Files available for the number → cards of Meta's Crop step:

  =========================================  ===================  ======================
  available                                  Square card (post)   Vertical card (story)
  =========================================  ===================  ======================
  a post/square file and a story file        the post, Original   Replace → story, Original
  only a post/square file, or no marker      that file, Original  the same file, Original
  only a story file                          that file, Original  the same file, Original
  =========================================  ===================  ======================

* "Crop and expand (Meta AI)" is off on both cards, images and videos alike.

Decided here (documented in the Issue): the pair is looked up **by number only,
regardless of the prefix** (`4_es_` / `1_ar_`), among files of the same media
kind (video with video, image with image) in the same folder. When several
siblings qualify, the one with the same prefix wins, then the shortest name, then
alphabetical order — deterministic, and the Builder shows which one was taken.

Size roles (ACL-3104, owner 2026-12-07, answers Q1a-Q4a 2026-12-09, Issue #2104):

* A marker in the name always wins. A file **without** a marker gets its role from
  its pixel size: 1:1 or 4:5 → post (Feed), 9:16 → story (Stories), within a relative
  tolerance of 1.5 % (the same constants as `creator.pair_problems`). Any other
  ratio, or a size that cannot be read, gives no role: today's name-only result.
* A marked file and an unmarked file of the same number can pair.
* When several siblings fit the wanted role: the same prefix first, then the most
  pixels, then the heavier file, then today's order (shorter name, alphabetical).
  This applies to marked siblings too, but a lone candidate costs no size read.
  If a candidate's size cannot be read (only a marked file can be a candidate
  without a size), the candidates keep today's order with marked files first.
* A file a reader could not read (time budget, locked file, reader error) is
  UNREAD: that `plan` call falls back to the name-only rule.
* `plan` reads sizes only through its optional `size_of` argument, and only for
  files that share the chosen file's number and media kind. Without `size_of` it is
  exactly the name-only rule above. A pair in which at least one role came from a
  size has `rule == "size_pair"`.

Pure functions, no I/O except `plan_for_path`, which lists one folder and reads
the sizes of same-number files there (`media_dims.read_size`).
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".avi", ".webm", ".mkv", ".gif"})
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})

POST = "post"
STORY = "story"
NONE = ""

# ACL-3104: the ratios (w/h) a size gives a role for; equal to creator.MAIN_RATIOS,
# 9/16 of creator.VERTICAL_RATIOS and creator.RATIO_TOLERANCE (a test pins them).
FEED_RATIOS = (1.0, 0.8)
STORY_RATIOS = (9 / 16,)
RATIO_TOLERANCE = 0.015


class _Unread:
    """`size_of` result for a file a time budget left unread (not "unknown size")."""

    def __repr__(self) -> str:
        return "UNREAD"


# A `size_of` reader returns UNREAD for a file it had no time to read. Such a file
# must not decide a pair: `plan` then falls back to the name-only rule for that call.
UNREAD = _Unread()

_MARKERS = {"post": POST, "square": POST, "story": STORY}
_SPLIT = re.compile(r"[_\-\s.]+")
_NUMBER = re.compile(r"^\d{3,}$")


@dataclass(frozen=True)
class CreativeName:
    """What a file name says: creative number, post/story marker, prefix, kind."""

    name: str
    number: str
    marker: str
    prefix: str
    kind: str          # "video" | "image" | ""


@dataclass(frozen=True)
class CropPlan:
    """Which file goes on which card of Meta's Crop step."""

    square_file: str           # file name on the Square card (the ad's media)
    vertical_file: str         # file name on the Vertical card
    replace_vertical: bool     # Vertical gets another file through Replace
    rule: str                  # "pair" | "size_pair" | "post_only" | "no_marker" | "story_only" | "unknown"
    number: str = ""

    def builder_label(self) -> str:
        """The Builder line next to the ad."""
        if self.replace_vertical:
            return f"Story: {self.vertical_file}"
        return "Story: same file, Original"


def media_kind(name: str) -> str:
    ext = Path(name or "").suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    return ""


def parse(name: str) -> CreativeName:
    """`4_es_2403_post.mp4` → number 2403, marker post, prefix `4_es`."""
    base = Path(name or "").name
    stem = Path(base).stem
    tokens = [t for t in _SPLIT.split(stem) if t]
    marker = NONE
    if tokens and tokens[-1].lower() in _MARKERS:
        marker = _MARKERS[tokens[-1].lower()]
    number, prefix = "", ""
    for i, tok in enumerate(tokens):
        if _NUMBER.match(tok):
            number = tok          # the last 3+-digit token is the creative number
            prefix = "_".join(tokens[:i]).lower()
    return CreativeName(base, number, marker, prefix, media_kind(base))


def _rank(chosen: CreativeName, other: CreativeName) -> tuple:
    return (other.prefix != chosen.prefix, len(other.name), other.name.lower())


def _ratio_in(ratio: float, targets: tuple) -> bool:
    return any(abs(ratio - t) <= RATIO_TOLERANCE * t for t in targets)


def role_from_size(size) -> str:
    """POST for 1:1 or 4:5, STORY for 9:16, NONE otherwise (or when the size is unknown)."""
    try:
        w, h = int(size[0]), int(size[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return NONE
    if w <= 0 or h <= 0:
        return NONE
    ratio = w / h
    if _ratio_in(ratio, FEED_RATIOS):
        return POST
    if _ratio_in(ratio, STORY_RATIOS):
        return STORY
    return NONE


def _memo(size_of: Callable[[str], object]) -> Callable[[str], object]:
    """Each name is read at most once per `plan` call; a failing reader means UNREAD."""
    seen: dict[str, object] = {}

    def read(name: str):
        if name not in seen:
            try:
                seen[name] = size_of(name)
            except Exception as exc:
                _log_once(exc)
                seen[name] = UNREAD
        value = seen[name]
        if value is UNREAD:
            read.unread = True
            return None
        return value

    read.unread = False
    return read


_LOGGED: set[str] = set()


def _log_once(exc: BaseException) -> None:
    name = type(exc).__name__
    if name not in _LOGGED:
        _LOGGED.add(name)
        logging.getLogger(__name__).warning(
            "ACL-3104 size reader failed (%s: %s); pairing by name", name, exc, exc_info=True)


def _pixels_bytes(size) -> tuple[int, int]:
    try:
        w, h = int(size[0]), int(size[1])
        if w <= 0 or h <= 0:
            return 0, 0
        return w * h, int(size[2]) if len(size) > 2 else 0
    except (TypeError, ValueError, IndexError, KeyError):
        return 0, 0


def _name_only(me: CreativeName, siblings: list[CreativeName]) -> CropPlan:
    posts = sorted((s for s in siblings if s.marker == POST), key=lambda s: _rank(me, s))
    stories = sorted((s for s in siblings if s.marker == STORY), key=lambda s: _rank(me, s))
    if me.marker == POST:
        if stories:
            return CropPlan(me.name, stories[0].name, True, "pair", me.number)
        return CropPlan(me.name, me.name, False, "post_only", me.number)
    if me.marker == STORY:
        if posts:
            # The table decides by the files available for the number: a pair
            # means the post on Square and the story on Vertical.
            return CropPlan(posts[0].name, me.name, True, "pair", me.number)
        return CropPlan(me.name, me.name, False, "story_only", me.number)
    return CropPlan(me.name, me.name, False, "no_marker", me.number)


def plan(chosen_name: str, available: Iterable[str],
         size_of: Callable[[str], object] | None = None) -> CropPlan:
    """Crop plan for the Builder's file `chosen_name`, given the folder's files.

    `size_of(name)` (optional, ACL-3104) gives a file's `(width, height, bytes)` or
    None; it is called only for files of the chosen file's number and media kind.
    """
    me = parse(chosen_name)
    if not me.number:
        return CropPlan(me.name, me.name, False, "unknown")
    siblings = [parse(n) for n in available]
    siblings = [s for s in siblings
                if s.number == me.number and s.kind == me.kind and s.name != me.name]
    if size_of is None or not siblings:
        return _name_only(me, siblings)

    read = _memo(size_of)

    def role(c: CreativeName) -> str:
        return c.marker or role_from_size(read(c.name))

    my_role = role(me)
    if my_role == NONE:
        return _name_only(me, siblings)
    want = STORY if my_role == POST else POST
    cands = [s for s in siblings if role(s) == want]
    if not cands:
        return _name_only(me, siblings if read.unread else [])

    def rank(s: CreativeName) -> tuple:
        pixels, size_bytes = _pixels_bytes(read(s.name))
        return (s.prefix != me.prefix, -pixels, -size_bytes, len(s.name), s.name.lower())

    def today(s: CreativeName) -> tuple:
        # Marked files first, then today's order: a marked file whose size cannot be
        # read keeps its place instead of ranking as 0 px (review R1209N F1).
        return (s.prefix != me.prefix, not s.marker, len(s.name), s.name.lower())

    if len(cands) == 1:
        best = cands[0]
    elif any(_pixels_bytes(read(s.name))[0] == 0 for s in cands):
        best = min(cands, key=today)
    else:
        best = min(cands, key=rank)
    if read.unread:
        # A file the budget left unread could change the roles or the ranking: the
        # builder shows the name-only result until a later call has read it.
        return _name_only(me, siblings)
    rule = "pair" if me.marker and best.marker else "size_pair"
    if my_role == POST:
        return CropPlan(me.name, best.name, True, rule, me.number)
    return CropPlan(best.name, me.name, True, rule, me.number)


def plan_for_path(creative_path: str) -> CropPlan:
    """`plan` for a file on disk: siblings are the files in its own folder.

    Sizes come from the files themselves (ACL-3104), with no time budget; only
    files that share the chosen file's number and kind are read.
    """
    from src.fb_ads_rpa import media_dims

    p = Path(creative_path or "")
    try:
        names = [n for n in os.listdir(p.parent) if (p.parent / n).is_file()]
    except OSError:
        names = []
    def size_of(name: str):
        size, complete = media_dims.read_size_ex(p.parent / name)
        return size if complete else UNREAD     # a locked file or a reader bug: name-only

    return plan(p.name, names, size_of=size_of)
