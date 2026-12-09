"""ACL-3121: the owner's shape in the real builder page (offline Chromium, full PROD scripts and rulebook).

An ad with four library texts, a main and a Stories / Reels file and no headline anywhere: Check plan shows no
red line, `feed_texts` is ok, the grey "Some placements show only the first texts" note is there, and Publish all
is on. Meta and the dashboard are routes; nothing leaves the machine.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_acl1819_preflight_browser as pfb  # noqa: E402
from test_acl1819_preflight_browser import _badge, _first, _open  # noqa: E402
from test_builder_duplicate_buttons import browser  # noqa: E402,F401

NO_HEADLINE_LIBRARY = [{"ad_title": f"Text {n}", "headline": "", "body": f"Body number {n}.", "description": "",
                        "asset": "", "language": ""} for n in range(1, 5)]


@pytest.fixture
def no_headline_library(monkeypatch):
    monkeypatch.setattr(pfb, "LIBRARY", NO_HEADLINE_LIBRARY)


def _owner_shape(p, *, vertical: bool):
    p.evaluate("""(vertical) => {
      const f = document.querySelector('.cbd-host form.open-account-form');
      const set = (el, v) => { el.value = v; el.dispatchEvent(new Event('input', {bubbles: true})); };
      set(f.querySelector('input[name="tracking_link"]'), 'https://track.example.com/c?sub=1');
      const s = f.querySelector('.cb-slot:not([hidden])');
      set(s.querySelector('[name$="_budget"]'), '20');
      const field = (suffix) => s.querySelector('input[type="hidden"][name$="_ad_0' + suffix + '"]');
      set(field('_creative_file'), 'main_1x1.mp4');
      if (vertical) set(field('_creative_file_vertical'), 'story_9x16.mp4');
      ['_copy', '_copy2', '_copy3', '_copy4'].forEach((suffix, i) => set(field(suffix), 'Text ' + (i + 1)));
      window.cbAdLibraryEntry = name => {
        const n = String(name).replace('Text ', '');
        return {body: 'Body number ' + n + '.', headline: '', description: ''};
      };
    }""", vertical)
    p.evaluate("() => cbTree.refreshEditor()")


def _line(p, rule):
    return p.locator(f".cbd-pf-line[data-rule='{rule}']")


def test_four_texts_with_a_stories_file_and_no_headline_are_not_blocked(browser, no_headline_library):
    p, state = _open(browser, "api")
    try:
        _first(p)
        _owner_shape(p, vertical=True)
        text = p.locator(".cbd-pf").inner_text()
        assert not _badge(p).startswith("errors"), text
        assert p.locator(".cbd-pf-line.cbd-pf-error").count() == 0, text
        assert "cbd-pf-ok" in _line(p, "feed_texts").get_attribute("class"), text
        assert "Headline needed" not in text
        stories = _line(p, "texts_stories_first")
        assert stories.count() == 1 and "cbd-pf-ok" not in stories.get_attribute("class"), text
        assert p.locator(".cbd-publish-all").is_enabled()
        assert p.locator(".cbd-gate-reason").count() == 0
        assert not state["errors"], state["errors"]
    finally:
        state["ctx"].close()
