"""ACL-3181: the publish review says what changed since the last review and why a campaign is "copy N"."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.web import publish_api as pa  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft  # noqa: E402
from tests.test_acl2105_profile_pages import _client  # noqa: E402

TPL = ROOT / "src" / "web" / "templates" / "report.html"

HARNESS = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[2], 'utf8');
const s = html.indexOf('/* ACL-3181 begin */'), e = html.indexOf('/* ACL-3181 end */');
assert.ok(s > 0 && e > s);
const box = {};
vm.runInNewContext(html.slice(s, e) + '\nthis.api = { rvDiff, rvNameReason, rvDupVerdict };', box);
const { rvDiff, rvNameReason, rvDupVerdict } = box.api;
function digest(camps, rest) {
  const flat = {};
  camps.forEach((c) => { flat[c.name] = JSON.stringify(Object.entries(c)); });
  return { rest: JSON.stringify(rest || []), order: camps.map((c) => c.name), camps: flat };
}
const one = { name: 'One', builder_id: '1', budget: '20', ad_count: '2' };
const two = { name: 'Two', builder_id: '2', budget: '5' };
assert.equal(rvDiff(digest([one, two]), digest([one, two])).length, 0, 'no change');
assert.deepEqual([...rvDiff(digest([one]), digest([{ ...one, budget: '30', ad_count: '3' }]))],
  ['One — Budget: 20 → 30; Ads: 2 → 3']);
assert.deepEqual([...rvDiff(digest([one]), digest([{ ...one, name: 'New' }]))], ['One — Name: One → New']);
assert.deepEqual([...rvDiff(digest([one, two]), digest([one]))], ['Two — removed']);
assert.deepEqual([...rvDiff(digest([one]), digest([one, two]))], ['Two — added']);
assert.deepEqual([...rvDiff(digest([one], [['tracking_link', 'a']]), digest([one], [['tracking_link', 'b']]))],
  ['All campaigns of the account — Link: a → b']);

const acl = { name: 'One', created: '2026-12-01T10:00:00+0000', status: 'PAUSED', acl: true };
assert.ok(rvNameReason(acl).includes('(created 2026-12-01, status PAUSED)'));
assert.ok(rvNameReason(acl).includes('earlier attempt from ACL'));
assert.ok(rvNameReason({ ...acl, acl: false }).includes('not created by ACL'));
assert.equal(rvNameReason({}), '');
assert.ok(rvDupVerdict([{ checked: true, reason: acl }]).bad);
assert.ok(rvDupVerdict([{ checked: true, reason: { ...acl, acl: false } }]).text.includes('separate'));
assert.ok(rvDupVerdict([{ checked: true, reason: {} }]).text.includes('no duplicates'));
assert.ok(rvDupVerdict([{ checked: false }]).text.includes('cannot be ruled out'));
"""


def test_diff_and_reason_texts_in_node(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("no node")
    harness = tmp_path / "h.cjs"
    harness.write_text(HARNESS, encoding="utf-8")
    done = subprocess.run([node, str(harness), str(TPL)], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr


def _check(meta, tmp_path):
    client = _client(meta)
    creator = cr.CampaignCreator(client, cr.preflight_account(client, ACT), cr.TargetingResolver(client),
                                 sleep=lambda s: None)
    return pa.dry_run_result(creator.plan_only(cr.plan_from_draft(_draft(tmp_path, ads=1))))


@pytest.mark.parametrize("labels,acl", [([{"name": "acl-old"}], True), ([], False)])
def test_check_plan_says_which_campaign_holds_the_name(tmp_path, monkeypatch, labels, acl):
    name = _draft(tmp_path, ads=1).name
    row = {"id": "900", "name": name, "status": "PAUSED", "effective_status": "PAUSED",
           "created_time": "2026-12-01T10:00:00+0000", "adlabels": labels}
    monkeypatch.setattr(cr.CampaignCreator, "_family_rows", lambda self, plan: [row])
    monkeypatch.setattr(cr.CampaignCreator, "_resume_state", lambda self, *a: ([None], False, ["differs"]))
    got = _check(FakeMeta(), tmp_path)
    assert got["published_as"] == f"{name} copy 1"
    assert got["name_reason"] == {"name": name, "created": "2026-12-01T10:00:00+0000", "status": "PAUSED",
                                  "acl": acl}


def test_a_free_name_has_no_reason(tmp_path):
    assert _check(FakeMeta(), tmp_path)["name_reason"] == {}
