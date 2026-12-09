"""ACL-3080 × ACL-3085 (R10): ⧉ Duplicate in the builder rail copies the Type texts of every ad.

The real builder drawer in offline Chromium (the ACL-3085 page fixture): a campaign with a typed Ad 1 (two texts,
two headlines, a description, an own Text name) and a typed Ad 2 (one text; headlines come from Ad 1, ACL-2406).
The copy must send the same Type fields, and keep Ad 2's own headline fields hidden and unsent.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3085_rail_duplicate_browser import FORM_JS, _dup_in_rail, _seed, browser, page  # noqa: E402,F401

TYPE_JS = """([c, a, fields, name]) => {
  const slot = (""" + FORM_JS + """)('Demo').querySelectorAll('.cb-slot')[c];
  const row = slot.querySelectorAll('.cb-ad-row')[a];
  row.querySelector('.cb-text-mode [data-mode="typed"]').click();
  Object.entries(fields).forEach(([suffix, value]) => {
    const el = row.querySelector('[name$="_' + suffix + '"]');
    el.value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
  if (name) {
    const n = row.querySelector('.cb-typed-name');
    n.value = name;
    cbTypedNameEdited(n);
  }
  cbSyncTypedRows(row, true);
}"""

ENTRIES_JS = """(c) => {
  const f = (""" + FORM_JS + """)('Demo');
  const slot = f.querySelectorAll('.cb-slot')[c];
  const out = {};
  slot.querySelectorAll('.cb-ad-row').forEach((row, a) => {
    const vals = {};
    row.querySelectorAll('input[name], textarea[name]').forEach(el => {
      const m = el.name.match(/_ad_\\d+_(text_mode|t(?:body|head|desc)\\d|tname)$/);
      if (m && !el.disabled && el.value) vals[m[1]] = el.value;
    });
    out[a] = { mode: row.dataset.textMode, shared: !!row.dataset.typedShared, fields: vals };
  });
  return out;
}"""


def test_rail_duplicate_copies_typed_texts(page):
    page.evaluate("window.ACL_FB_BACKEND = 'api'")
    _seed(page, count=1, ads=2)
    page.evaluate(TYPE_JS, [0, 0, {"tbody1": "Body one", "tbody2": "Body two", "thead1": "Head one",
                                   "thead2": "Head two", "tdesc1": "Desc one"}, "Own name"])
    page.evaluate(TYPE_JS, [0, 1, {"tbody1": "Ad two body"}, ""])
    page.evaluate("cbTree.paint()")
    original = page.evaluate(ENTRIES_JS, 0)
    assert original["0"]["fields"] == {"text_mode": "typed", "tbody1": "Body one", "tbody2": "Body two",
                                     "thead1": "Head one", "thead2": "Head two", "tdesc1": "Desc one",
                                     "tname": "Own name"}, original
    assert original["1"]["shared"] and original["1"]["fields"]["tbody1"] == "Ad two body"
    _dup_in_rail(page, 0)
    copy = page.evaluate(ENTRIES_JS, 1)
    assert copy == original, (copy, original)
    assert copy["1"]["mode"] == "typed" and copy["1"]["shared"]
    assert not [k for k in copy["1"]["fields"] if k.startswith(("thead", "tdesc"))], "Ad 2 sends no own headlines"
