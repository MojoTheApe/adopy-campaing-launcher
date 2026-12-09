"""ACL-2231: persistent missing metadata must not duplicate a confirmed creative."""
import copy
import json
from pathlib import Path

import pytest

from src.fb_api import creator as cr
from src.fb_api import creative_recovery as recovery
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft, _run


class UntaggedMeta(FakeMeta):
    def __init__(self, **kw):
        super().__init__(drop_labels=("creative",), **kw)

    def _store(self, kind, params):
        oid = super()._store(kind, params)
        if kind == "creative":
            self.objects[oid]["account_id"] = ACT.removeprefix("act_")
        return oid


def creatives(meta):
    return [o for o in meta.objects.values() if o["_kind"] == "creative"]


def test_missing_tag_finishes_with_positive_content_and_retry_never_creates_again(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    first, _ = _run(meta, draft)
    assert not first.error and first.readback["ok"], first.error or first.mismatches
    assert len(creatives(meta)) == 1 and len(first.ad_ids) == 1
    assert first.creative_ids == [creatives(meta)[0]["id"]]
    posts = copy.deepcopy(meta.posts)
    second, _ = _run(meta, draft)
    assert not second.error and second.readback["ok"], second.error or second.mismatches
    assert meta.posts == posts


def test_unlabelled_orphan_is_reused_after_restart_from_verified_receipt(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    second, _ = _run(meta, draft)
    assert not second.error and second.readback["ok"], second.error or second.mismatches
    assert len(creatives(meta)) == 1 and len(second.ad_ids) == 1


def test_legacy_orphan_with_old_tag_is_matched_by_ad_identity_and_full_content(tmp_path, monkeypatch):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    creative = creatives(meta)[0]
    creative["name"] = creative["name"].replace(cr.plan_from_draft(draft).label, "acl-aaaaaaaaaaaa") + " 2026-10-26-" + "a"*32
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "fresh-machine"))
    second, _ = _run(meta, draft)
    assert not second.error and second.readback["ok"], second.error or second.mismatches
    assert len(creatives(meta)) == 1


@pytest.mark.parametrize("field,value", [("account_id", "999"), ("object_story_spec.page_id", "999"),
                                       ("object_story_spec.link_data.message", "wrong")])
def test_created_id_with_wrong_content_never_reaches_an_ad(tmp_path, field, value):
    meta = UntaggedMeta()
    meta.mutate_on_read[("creative", field)] = value
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error and not out.ad_ids
    assert len(creatives(meta)) == 1
    assert out.creative_ids == [creatives(meta)[0]["id"]]


def test_unknown_creative_send_is_read_back_then_written_after_restart(tmp_path):
    meta = UntaggedMeta()
    meta.fail_next["adcreatives"] = "unsent_stuck"
    draft = _draft(tmp_path, ads=1)
    one, _ = _run(meta, draft, reconcile_wait_s=0)
    assert one.error
    before = len([p for p, _ in meta.posts if p.endswith("/adcreatives")])
    two, _ = _run(meta, draft, reconcile_wait_s=0)
    assert not two.error and len(two.ad_ids) == 1      # owner decision 17.11: nothing found -> written again
    assert len([p for p, _ in meta.posts if p.endswith("/adcreatives")]) == before + 1


def test_receipt_failure_before_dispatch_prevents_creative_post(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("storage unavailable")
    monkeypatch.setattr(recovery, "_atomic_write", fail)
    meta = UntaggedMeta()
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error and not any(p.endswith("/adcreatives") for p, _ in meta.posts)


def test_corrupt_receipt_stops_instead_of_becoming_absent(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    _run(meta, draft, reconcile_wait_s=0)
    for path in (Path(recovery.get_local_config_dir()) / "creative_receipts").glob("*.json"):
        path.write_text("{broken", encoding="utf-8")
    posts = list(meta.posts)
    out, _ = _run(meta, draft)
    assert out.error and meta.posts == posts


def test_incomplete_creative_lookup_goes_ahead_with_a_new_creative(tmp_path):
    """ACL-3129 (owner 2026-12-09): an incomplete listing is not a stop; the creative is written once."""
    meta = UntaggedMeta()
    original = meta._get
    def get(path, params):
        row = original(path, params)
        if path.endswith("/adcreatives"):
            row["paging"] = {"next": "https://example.invalid/more"}
        return row
    meta._get = get
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert not out.error and out.stop_kind != "creative_unknown", out.error
    assert len([p for p, _ in meta.posts if p.endswith("/adcreatives")]) == 1


def test_recovery_identity_does_not_share_two_different_ad_indices():
    assert recovery.same_ad("Ad #1 [acl-aaaaaaaaaaaa] 2026-10-27-" + "b"*32, "Ad #1")
    assert not recovery.same_ad("Ad #2 [acl-aaaaaaaaaaaa]", "Ad #1")


@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": {}}, {"data": [None]},
                                  {"data": [{"id": "123"}]}, {"data": [], "paging": []}])
def test_unreadable_lookup_goes_ahead_with_a_new_creative(tmp_path, body):
    meta = UntaggedMeta()
    original = meta._get
    meta._get = lambda path, params: copy.deepcopy(body) if path.endswith("/adcreatives") else original(path, params)
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    # ACL-3129 (owner 2026-12-09): nothing readable was found, so one new creative is written.
    assert not out.error and out.stop_kind != "creative_unknown", out.error
    assert len([p for p, _ in meta.posts if p.endswith("/adcreatives")]) == 1


@pytest.mark.parametrize("field,value", [("account_id", "999"), ("object_story_spec.page_id", "999"),
                                       ("object_story_spec.link_data.message", "wrong"), ("id", "999")])
def test_retained_tag_never_overrides_receipt_content_verification(tmp_path, field, value):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    obj = creatives(meta)[0]
    obj["adlabels"] = [{"name": cr.plan_from_draft(draft).label}]
    meta.mutate_on_read[("creative", field)] = value
    posts = copy.deepcopy(meta.posts)
    second, _ = _run(meta, draft)
    assert second.stop_kind == "creative_unverified" and not second.ad_ids
    assert meta.posts == posts


def test_missing_tag_many_ads_finish_inside_real_create_budget(tmp_path):
    from tests.test_acl1768_ad_sets import _draft as sets_draft, _publisher_for
    draft = sets_draft(tmp_path, sets=10, ads=3)
    meta = UntaggedMeta()
    pub = _publisher_for(meta)
    result = pub.publish_draft(draft)
    assert result["success"], result["error"]
    assert pub._client.max_calls is None and pub._client.stopped is None   # ACL-2668: без потолка
    assert len(creatives(meta)) == 30


@pytest.mark.parametrize("paging", [{"next": []}, {"next": False}, {"next": 1}])
def test_malformed_next_goes_ahead_with_a_new_creative(tmp_path, paging):
    meta = UntaggedMeta()
    original = meta._get
    meta._get = lambda path, params: {"data": [], "paging": paging} if path.endswith("/adcreatives") else original(path, params)
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    # ACL-3129: malformed paging only ends the listing; it is not a stop.
    assert not out.error and out.stop_kind != "creative_unknown", out.error
    assert len([p for p, _ in meta.posts if p.endswith("/adcreatives")]) == 1


def test_same_ad_with_unreadable_content_is_skipped_and_the_repeat_goes_on(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    ad = cr.plan_from_draft(draft).ad_sets[0].ads[0]
    original = meta._get
    meta._get = lambda path, params: {"data": [{"id": "987", "name": f"{ad.name} #{ad.index} [acl-aaaaaaaaaaaa]"}]} if path.endswith("/adcreatives") else original(path, params)
    out, _ = _run(meta, draft)
    # An earlier creative Meta returns only partly (and cannot be read by id either) is not a candidate.
    assert out.stop_kind != "creative_unknown" and not out.error, out.error
    assert any(p.endswith("/adcreatives") for p, _ in meta.posts)


def test_partly_listed_creative_that_really_matches_is_reused_not_duplicated(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    made = creatives(meta)[0]
    for path in (Path(recovery.get_local_config_dir()) / "creative_receipts").glob("*.json"):
        path.unlink()                                       # nothing remembers it: found by listing only
    original = meta._get

    def get(path, params):
        if path.endswith("/adcreatives"):                    # the listing returns the creative only partly
            return {"data": [{"id": made["id"], "name": made["name"]}]}
        return original(path, params)                        # reading it by id returns everything
    meta._get = get
    posts_before = len(meta.posts)
    second, _ = _run(meta, draft)
    assert not second.error, second.error
    assert len(creatives(meta)) == 1 and second.creative_ids == [made["id"]]
    assert not any(p.endswith("/adcreatives") for p, _ in meta.posts[posts_before:])


def test_anonymized_live_shape_retains_old_metadata_but_requires_same_content():
    fixture = json.loads((Path(__file__).parent / "fixtures/ads_manager/acl2231_retained_creative_label.json").read_text())
    act, expected, actual = fixture["act"], fixture["expected"], fixture["actual"]
    assert recovery.same_ad(actual["name"], "Sample #1")
    assert recovery.complete(expected, actual) and recovery.matches(act, expected, actual)
    actual["object_story_spec"]["link_data"]["call_to_action"]["value"]["lead_gen_form_id"] = "999"
    assert not recovery.matches(act, expected, actual)


def test_explicit_other_campaign_tag_is_not_recovered_as_our_orphan(tmp_path):
    meta = FakeMeta()
    draft = _draft(tmp_path, ads=1)
    first, _ = _run(meta, draft)
    assert not first.error
    # A material-identical creative positively owned by a different campaign
    # remains that campaign's object, even when the ad identity is identical.
    old = creatives(meta)[0]
    old["adlabels"] = [{"name": "acl-aaaaaaaaaaaa"}]
    campaign = meta.objects[first.campaign_id]
    campaign["daily_budget"] = "999"
    second, _ = _run(meta, draft)
    assert not second.error and second.readback["ok"]
    assert len(creatives(meta)) == 2
    assert old["id"] not in second.creative_ids


def test_known_receipt_does_not_override_explicit_other_campaign_ownership(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    creatives(meta)[0]["adlabels"] = [{"name": "acl-aaaaaaaaaaaa"}]
    posts = list(meta.posts)
    second, _ = _run(meta, draft)
    assert second.error and not second.ad_ids
    assert meta.posts == posts


class ExistingIdenticalMeta(FakeMeta):
    """ACL-2249: Meta answers the creative write with an existing creative that keeps an earlier run's tag."""

    def _store(self, kind, params):
        oid = super()._store(kind, params)
        if kind == "creative":
            self.objects[oid]["adlabels"] = [{"name": "acl-eb7048ed0b98"}]
        return oid


def test_rewrite_returning_identical_creative_with_earlier_tag_is_accepted_with_warning(tmp_path):
    meta = ExistingIdenticalMeta()
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert not out.error and out.readback["ok"], out.error or out.mismatches
    assert len(out.ad_ids) == 1 and out.creative_ids == [creatives(meta)[0]["id"]]
    assert any("existing identical creative (tag of an earlier run)" in w for w in out.warnings)
    # the shared creative keeps its own tag: the current one is never written onto it
    assert creatives(meta)[0]["adlabels"] == [{"name": "acl-eb7048ed0b98"}]
    assert not [p for p in meta.posts if "adlabels" in p[0]]


@pytest.mark.parametrize("field,value", [("account_id", "999"), ("object_story_spec.page_id", "999"),
                                       ("object_story_spec.link_data.message", "wrong")])
def test_rewrite_returning_old_tag_creative_with_other_account_or_content_stops(tmp_path, field, value):
    meta = ExistingIdenticalMeta()
    meta.mutate_on_read[("creative", field)] = value
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error and not out.ad_ids
    assert not any("existing identical creative" in w for w in out.warnings)


def test_old_tag_creative_with_different_content_is_never_adopted_by_name_or_tag(tmp_path):
    meta = FakeMeta()
    draft = _draft(tmp_path, ads=1)
    first, _ = _run(meta, draft)
    assert not first.error
    old = creatives(meta)[0]
    old["adlabels"] = [{"name": "acl-eb7048ed0b98"}]
    old["object_story_spec"]["link_data"]["message"] = "other text"
    campaign = meta.objects[first.campaign_id]
    campaign["daily_budget"] = "999"
    second, _ = _run(meta, draft)
    assert not second.error
    assert old["id"] not in second.creative_ids


def test_accepted_identical_creative_is_reported_as_reused_not_created(tmp_path):
    meta = ExistingIdenticalMeta()
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert not out.error
    cid = creatives(meta)[0]["id"]
    assert cid not in out.created.get("creatives", []) and cid in out.reused["creatives"]


def test_resume_after_accepting_identical_creative_and_ad_failure_continues(tmp_path):
    meta = ExistingIdenticalMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    assert any("existing identical creative" in w for w in first.warnings)
    second, _ = _run(meta, draft)
    assert not second.error and second.readback["ok"], second.error or second.mismatches
    assert len(creatives(meta)) == 1 and len(second.ad_ids) == 1
    assert any("existing identical creative" in w for w in second.warnings)


def test_resume_of_accepted_identical_creative_stops_when_content_changed_since(tmp_path):
    meta = ExistingIdenticalMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error
    creatives(meta)[0]["object_story_spec"]["link_data"]["message"] = "changed"
    second, _ = _run(meta, draft)
    assert second.error and not second.ad_ids


def test_receipt_of_same_ad_with_other_content_is_stale_not_an_error(tmp_path):
    path = tmp_path / "r.json"
    first = recovery.Receipt(path, ACT, "ad", "digest-1")
    first.save("123")
    again = recovery.Receipt(path, ACT, "ad", "digest-2")
    assert again.data is None and again.object_id == ""
    with pytest.raises(ValueError):
        recovery.Receipt(path, "act_999", "ad", "digest-1")


def test_video_pairs_only_when_video_ids_are_the_only_difference():
    params = {"object_story_spec": {"page_id": "1"},
              "asset_feed_spec": {"videos": [{"video_id": "10"}], "bodies": [{"text": "a"}]}}
    row = {"id": "5", "account_id": ACT.removeprefix("act_"), "object_story_spec": {"page_id": "1"},
           "asset_feed_spec": {"videos": [{"video_id": "20"}], "bodies": [{"text": "a"}]}}
    assert recovery.video_pairs(ACT, params, row) == [("10", "20")]
    row["asset_feed_spec"]["bodies"] = [{"text": "other"}]
    assert recovery.video_pairs(ACT, params, row) is None


class _Videos:
    def __init__(self, lengths):
        self.lengths = lengths

    #: Fields that exist on the AdVideo node; Graph answers (#100) for anything else (e.g. account_id).
    ALLOWED = {"id", "length", "title", "description", "created_time", "updated_time"}

    def get(self, path, params=None):
        asked = set(((params or {}).get("fields") or "").split(","))
        if not asked <= self.ALLOWED:
            raise AssertionError(f"(#100) Tried accessing nonexisting field {sorted(asked - self.ALLOWED)}")
        v = self.lengths[path.strip("/")]
        if isinstance(v, Exception):
            raise v
        return {"length": v, "account_id": ACT.removeprefix("act_")} if not isinstance(v, dict) else v


def _pair_case():
    params = {"object_story_spec": {"page_id": "1"},
              "asset_feed_spec": {"videos": [{"video_id": "10"}], "bodies": [{"text": "a"}]}}
    row = {"id": "5", "account_id": ACT.removeprefix("act_"), "object_story_spec": {"page_id": "1"},
           "asset_feed_spec": {"videos": [{"video_id": "20"}], "bodies": [{"text": "a"}]}}
    return params, row


def _same_videos(lengths, params, row):
    me = type("Me", (), {"client": _Videos(lengths)})()
    return cr.CampaignCreator._same_videos(me, type("P", (), {"act": ACT})(), params, row)


def test_video_pair_with_equal_length_is_accepted():
    params, row = _pair_case()
    assert _same_videos({"10": 12.5, "20": 12.5}, params, row) is True


def test_video_pair_with_other_length_is_refused():
    params, row = _pair_case()
    assert _same_videos({"10": 12.5, "20": 30.0}, params, row) is False


def test_video_pair_is_refused_when_other_content_differs():
    params, row = _pair_case()
    row["asset_feed_spec"]["bodies"] = [{"text": "other"}]
    assert _same_videos({"10": 12.5, "20": 12.5}, params, row) is False


def test_unreadable_video_is_accepted_but_other_changes_are_not():
    params, row = _pair_case()
    assert _same_videos({"10": 12.5, "20": RuntimeError("boom")}, params, row) is True
    assert _same_videos({"10": 12.5, "20": None}, params, row) is True
    row["asset_feed_spec"]["videos"].append({"video_id": "21"})
    assert _same_videos({"10": 12.5, "20": 12.5, "21": 1}, params, row) is False


def test_several_identical_creatives_use_the_oldest(tmp_path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    old = creatives(meta)[0]
    twin = copy.deepcopy(old)
    twin["id"] = str(int(old["id"]) + 1000)
    meta.objects[twin["id"]] = twin
    for path in (Path(recovery.get_local_config_dir()) / "creative_receipts").glob("*.json"):
        path.unlink()
    second, _ = _run(meta, draft)
    assert not second.error, second.error
    assert second.creative_ids == [old["id"]] and len(creatives(meta)) == 2


def test_unknown_send_receipt_never_blocks_a_rerun_by_age(tmp_path):
    """Owner decision 17.11 ("убирай 15 минут"): a fresh receipt does not refuse; the rerun reads back, then writes."""
    meta = UntaggedMeta()
    meta.fail_next["adcreatives"] = "unsent_stuck"
    draft = _draft(tmp_path, ads=1)
    one, _ = _run(meta, draft, reconcile_wait_s=0)
    assert one.error
    two, _ = _run(meta, draft, reconcile_wait_s=0)
    assert not two.error and len(two.ad_ids) == 1          # right away, no waiting


def test_video_reads_only_use_fields_that_exist_on_the_video_node():
    params, row = _pair_case()
    seen = []
    class Spy(_Videos):
        def get(self, path, params=None):
            seen.append(params["fields"])
            return super().get(path, params)
    me = type("Me", (), {"client": Spy({"10": 12.5, "20": 12.5})})()
    assert cr.CampaignCreator._same_videos(me, type("P", (), {"act": ACT})(), params, row) is True
    assert seen == ["length", "length"]


def _feed_creatives(monkeypatch, meta, lengths):
    """Creatives carry their video in asset_feed_spec (the shape the repeat check compares); videos answer `length`."""
    original = cr.CampaignCreator.creative_params

    def with_feed(self, *a, **k):
        params = original(self, *a, **k)
        params["asset_feed_spec"] = {"videos": [{"video_id": "10"}]}
        return params
    monkeypatch.setattr(cr.CampaignCreator, "creative_params", with_feed)
    # The write policy only allows the shapes ACL itself sends; this test needs the feed shape in the fake account.
    monkeypatch.setattr("tests.test_acl1761_api_create.wp.check", lambda *a, **k: None)
    base = meta._get

    def get(path, params):
        if params.get("fields") == "length" and path.strip("/") in lengths:
            return {"id": path.strip("/"), "length": lengths[path.strip("/")]}
        return base(path, params)
    meta._get = get


def _earlier_upload(monkeypatch, tmp_path, lengths):
    meta = UntaggedMeta()
    _feed_creatives(monkeypatch, meta, lengths)
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"      # the creative is confirmed (receipt saved), the ad is not
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    creatives(meta)[0]["asset_feed_spec"]["videos"][0]["video_id"] = "20"   # an earlier upload of the same file
    second, _ = _run(meta, draft)
    return meta, second


def test_confirmed_receipt_creative_with_earlier_video_upload_is_accepted(tmp_path, monkeypatch):
    meta, second = _earlier_upload(monkeypatch, tmp_path, {"10": 12.5, "20": 12.5})
    assert not second.error, second.error
    assert len(creatives(meta)) == 1 and len(second.ad_ids) == 1       # nothing new was written
    assert any("earlier upload of the same video" in w for w in second.warnings)


def test_confirmed_receipt_creative_with_unreadable_video_length_is_accepted(tmp_path, monkeypatch):
    meta, second = _earlier_upload(monkeypatch, tmp_path, {})
    assert not second.error, second.error
    assert len(creatives(meta)) == 1


def test_confirmed_receipt_creative_with_other_video_length_is_not_reused_a_new_one_is_written(tmp_path, monkeypatch):
    # ACL-2284: another video is another file - stale, not an error; the old creative is never reused.
    meta, second = _earlier_upload(monkeypatch, tmp_path, {"10": 12.5, "20": 30.0})
    assert not second.error, second.error
    assert len(creatives(meta)) == 2 and len(second.ad_ids) == 1
    assert cr.STALE_WARNING in second.warnings


@pytest.mark.parametrize("field,value,path", [
    ("object_story_spec.link_data.message", "wrong text", "object_story_spec.link_data.message"),
    ("object_story_spec.link_data.call_to_action.type", "SIGN_UP", "object_story_spec.link_data.call_to_action.type"),
    ("object_story_spec.link_data.link", "https://other.invalid/x", "object_story_spec.link_data.link")])
def test_unconfirmed_creative_stop_names_the_first_differing_field(tmp_path, field, value, path):
    meta = UntaggedMeta()
    draft = _draft(tmp_path, ads=1)
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, draft, reconcile_wait_s=0)
    assert first.error and len(creatives(meta)) == 1
    creatives(meta)[0]["adlabels"] = [{"name": cr.plan_from_draft(draft).label}]
    meta.mutate_on_read[("creative", field)] = value
    second, _ = _run(meta, draft)
    assert second.stop_kind == "creative_unverified"
    assert f"First difference: {path}: expected " in second.error and repr(value) in second.error


def test_first_diff_names_the_video_id_when_lengths_differ(tmp_path, monkeypatch):
    # ACL-2284: the difference is media only, so the run no longer stops; the helper still names the field.
    params = {"asset_feed_spec": {"videos": [{"video_id": "10"}]}}
    row = {"id": "5", "account_id": "9", "asset_feed_spec": {"videos": [{"video_id": "20"}]}}
    assert "asset_feed_spec.videos[0].video_id: expected '10' got '20'" in recovery.first_diff("act_9", params, row)


def test_first_diff_only_explains_and_values_are_trimmed():
    params = {"object_story_spec": {"page_id": "1", "link_data": {"message": "x" * 200}}}
    row = {"id": "5", "account_id": "9", "object_story_spec": {"page_id": "1", "link_data": {"message": "y"}}}
    assert recovery.matches("act_9", params, row) is False
    text = recovery.first_diff("act_9", params, row)
    assert text.startswith("object_story_spec.link_data.message: expected '") and len(text) < 160
    assert recovery.first_diff("act_9", params, row) == text


# ---- ACL-2290: readback accepts what publish accepted --------------------------------------------------------

def _content_ok(lengths, params, row):
    me = type("Me", (), {"client": _Videos(lengths)})()
    me._same_videos = lambda plan, p, r: cr.CampaignCreator._same_videos(me, plan, p, r)
    return cr.CampaignCreator._creative_content_ok(me, type("P", (), {"act": ACT})(), params, row)


def _labelled(video_id, label):
    return {"video_id": video_id, "adlabels": [{"name": label}]}


def test_readback_accepts_same_length_video_pair():
    params, row = _pair_case()
    assert _content_ok({"10": 12.5, "20": 12.5}, params, row) is True
    assert _content_ok({"10": 12.5, "20": None}, params, row) is True


def test_readback_refuses_video_pair_of_other_length_or_other_text():
    params, row = _pair_case()
    assert _content_ok({"10": 12.5, "20": 30.0}, params, row) is False
    row["asset_feed_spec"]["bodies"] = [{"text": "other"}]
    assert _content_ok({"10": 12.5, "20": 12.5}, params, row) is False


def test_readback_accepts_same_labelled_files_in_another_order():
    params, row = _pair_case()
    params["asset_feed_spec"]["videos"] = [_labelled("10", "a"), _labelled("11", "b")]
    row["asset_feed_spec"]["videos"] = [_labelled("11", "b"), _labelled("10", "a")]
    assert _content_ok({}, params, row) is True


def test_readback_refuses_other_media_cta_and_link():
    params, row = _pair_case()
    params["asset_feed_spec"]["videos"] = [_labelled("10", "a"), _labelled("11", "b")]
    row["asset_feed_spec"]["videos"] = [_labelled("11", "b"), _labelled("12", "a")]
    assert _content_ok({"10": 1, "12": 99}, params, row) is False
    params, row = _pair_case()
    params["asset_feed_spec"]["call_to_action_types"] = ["SIGN_UP"]
    row["asset_feed_spec"]["call_to_action_types"] = ["LEARN_MORE"]
    assert _content_ok({"10": 12.5, "20": 12.5}, params, row) is False
    params, row = _pair_case()
    params["asset_feed_spec"]["link_urls"] = [{"website_url": "https://a.example"}]
    row["asset_feed_spec"]["link_urls"] = [{"website_url": "https://b.example"}]
    assert _content_ok({"10": 12.5, "20": 12.5}, params, row) is False
    assert _content_ok({}, params, {}) is False


def test_feed_checks_treat_whitespace_only_texts_as_empty():
    from types import SimpleNamespace as NS

    def run(ad_desc, got_desc):
        seen = []
        ad = NS(bodies=["b"], titles=["t"], descriptions=ad_desc, cta="LEARN_MORE", kind="image",
                vertical_path="", path="x.jpg", placements=[])
        plan = NS(link="https://a.example", tag="t")
        creative = {"asset_feed_spec": {"bodies": [{"text": "b"}], "titles": [{"text": "t"}],
                                        "descriptions": [{"text": d} for d in got_desc],
                                        "call_to_action_types": ["LEARN_MORE"],
                                        "link_urls": [{"website_url": "https://a.example"}],
                                        "images": [{"hash": "h"}]}}
        me = type("Me", (), {})()
        cr.CampaignCreator._feed_checks(me, lambda o, f, e, a: seen.append((f, e, a)), "ad", plan, ad,
                                        creative, {}, {}, {})
        got = [x for x in seen if x[0] == "descriptions"][0]
        return cr._same(got[1], got[2])

    assert run([], [" "]) is True
    assert run([" "], []) is True
    assert run([], ["x"]) is False
    assert run(["x"], []) is False
