"""ACL-3234. A named secondary file disappeared after it was selected."""
from types import SimpleNamespace

import pytest

from src.fb_ads_rpa import enrich_draft as en
from src.fb_ads_rpa.preview import preview_campaign_drafts
from src.fb_api import creator as cr
from tests.test_acl1761_api_create import ACT, FakeMeta
from tests.test_acl1774_texts_vertical import _ad_with
from tests.test_acl1819_preflight import _audit, _harness
from tests.test_acl3047_pair_notes import ADVANTAGE, BOTH, FEED_ONLY, STORIES_ONLY


@pytest.mark.parametrize("placements,ignored", [
    (ADVANTAGE, True), (FEED_ONLY, True), (BOTH, False), (STORIES_ONLY, False), (None, False),
])
def test_missing_story_preview_and_plan(monkeypatch, tmp_path, placements, ignored):
    draft = _ad_with(tmp_path, vertical=None)
    st = draft.ad_sets[0]
    st.placements = placements
    ad = st.ads[0]
    ad.vertical_filename = "gone.png"
    ad.copy_name = ""
    monkeypatch.setattr(en, "load_ad_account_map", lambda p: {})
    monkeypatch.setattr(en, "resolve_account_entry",
                        lambda *a: SimpleNamespace(ad_account_id=ACT, page_id="111", profile_id="profile"))
    en.enrich_campaign_drafts([draft], account_label="Test", upload_fb_path=str(tmp_path / "none.xlsx"),
                              ad_account_map_path=str(tmp_path / "map.csv"), creatives_root=str(tmp_path))
    row, = preview_campaign_drafts([draft], graph_api=True)
    page = _harness("--drawer", {"case": row})["case"]
    assert page == {"state": "warn" if ignored else "bad", "disabled": not ignored}
    if ignored:
        out = _audit(FakeMeta(), draft)
        assert not out.error, out.error
        notes = [w for w in out.warnings if "Stories / Reels file was not found" in w]
        assert len(notes) == 1 and notes[0] in row["warnings"]
        assert not cr.plan_from_draft(draft).ad_sets[0].ads[0].vertical_path
    else:
        assert any("Stories / Reels" in e for e in row["errors"])
        with pytest.raises(cr.PlanError, match="Stories / Reels file was not found"):
            cr.plan_from_draft(draft)
