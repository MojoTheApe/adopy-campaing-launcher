"""ACL-3559: the refresh also saves what campaigns not published from ACM consist of. All Meta answers are invented."""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from src.analysis_agent import account_spend as _as
from src.analysis_agent import account_spend_api as _api
from src.analysis_agent import best_builds as bb
from src.analysis_agent import campaign_inventory as ci
from src.fb_api import connection
from src.fb_api.graph import RateLimited
from src.web import best_builds as web_bb
from src.web import build_records as br
from src.web import meta_compositions as mc
from src.web import user_accounts as ua

ACT = "act_111"
ACCOUNT = "UA-1"
ME = "buyer.one@example.com"
KEY = ME + ".1999999999." + "a" * 64
LINK = "https://landing.example/lp/secret-path?sub1=SECRETQ&fbclid=zzz"


class Meta:
    """Invented Graph answers for `n` campaigns with one ad set and two image ads each."""

    def __init__(self, n=1, video=False):
        self.n, self.video, self.calls, self.log, self.truncated = n, video, 0, [], []
        self.fail_on_call = 0

    def cid(self, i):
        return str(1000 + i)

    def campaign(self, i):
        return {"id": self.cid(i), "name": f"MX NVDA hand {i}", "objective": "OUTCOME_LEADS", "special_ad_categories": [],
                "daily_budget": "2500", "bid_strategy": "LOWEST_COST_WITHOUT_CAP", "created_time": "2026-12-01T10:00:00+0000"}

    def adset(self, i):
        return {"id": f"2{self.cid(i)}", "name": "Set", "campaign_id": self.cid(i), "campaign": self.campaign(i),
                "optimization_goal": "OFFSITE_CONVERSIONS", "billing_event": "IMPRESSIONS", "destination_type": "WEBSITE",
                "promoted_object": {"pixel_id": "55501", "custom_event_type": "LEAD"},
                "targeting": {
                    "geo_locations": {"countries": ["MX"], "location_types": ["home", "recent"]},
                    "age_min": 25, "age_max": 65, "genders": [1], "locales": [23],
                    "publisher_platforms": ["facebook", "audience_network"], "facebook_positions": ["feed", "marketplace"],
                    "audience_network_positions": ["classic"], "device_platforms": ["mobile"], "user_os": ["iOS_ver_14.0_and_above"],
                    "flexible_spec": [{"interests": [{"id": "6003", "name": "Stocks"}]},
                                      {"income": [{"id": "7", "name": "Top 10%"}]}],
                    "custom_audiences": [{"id": "900", "name": "Lookalike 1%"}],
                }}

    def ads(self, i):
        out = []
        for k in (1, 2):
            link_data = {"message": f"Body {k} {LINK}", "name": f"Head {k}", "description": "Desc", "link": LINK,
                         "image_hash": f"{k:032x}", "call_to_action": {"type": "SIGN_UP", "value": {"link": LINK}}}
            out.append({"id": f"3{k}{self.cid(i)}", "name": f"Ad {k}", "campaign_id": self.cid(i), "adset_id": f"2{self.cid(i)}",
                        "creative": {"id": f"4{k}{self.cid(i)}", "instagram_user_id": "777",
                                     "object_story_spec": {"page_id": "66601", "link_data": link_data}}})
        return out

    def get_all(self, path, params=None, *, max_pages=5):
        self.calls += 1
        self.log.append((path, params))
        if self.fail_on_call and self.calls == self.fail_on_call:
            raise RateLimited("limit", code=17)
        if path.endswith("/adimages"):
            return [{"hash": h, "name": f"pic-{h[-1]}.jpg"} for h in params["hashes"]]
        if path == "/search":
            return [{"key": 23, "name": "Spanish (All)"}]
        ids = params["filtering"][0]["value"]
        rows = [int(c) - 1000 for c in ids]
        if path.endswith("/adsets"):
            return [self.adset(i) for i in rows]
        return [a for i in rows for a in self.ads(i)]

    def snapshot(self, updated="2026-12-02T10:00:00+00:00", changed=()):
        def row(oid, i, **extra):
            return {"id": oid, "updated_time": "2026-12-20T00:00:00+00:00" if i in changed else updated, **extra}
        snap = ci.Snapshot(account=ACCOUNT, state="ok", currency="USD",
                           steps={"campaigns": "ok", "adsets": "ok", "ads": "ok"})
        for i in range(self.n):
            snap.campaigns.append(row(self.cid(i), i))
            snap.adsets.append(row(f"2{self.cid(i)}", i, campaign_id=self.cid(i)))
            snap.ads += [row(a["id"], i, campaign_id=self.cid(i), adset_id=a["adset_id"]) for a in self.ads(i)]
        return snap


@pytest.fixture
def local(tmp_path, monkeypatch):
    queue = tmp_path / "queue"
    br.use_folder_for_tests(queue)
    br._tries.clear()
    monkeypatch.setattr(mc, "_store_path", lambda: tmp_path / "composition_read.json")
    monkeypatch.setattr(ua, "load_key", lambda: KEY)
    monkeypatch.setattr(ua, "_read_key_record", lambda: {"key": KEY})
    monkeypatch.setattr(mc, "_hub_saved", lambda account, ids: (True, set()))
    monkeypatch.setattr(web_bb, "library", lambda: web_bb.Library([("Images/pic-1.jpg", "pic-1.jpg")]))
    yield queue
    br.use_folder_for_tests(None)


def records(folder):
    return [json.loads(p.read_text("utf-8"))["record"] for p in sorted(folder.glob("*.json"))]


def run(meta, snap=None):
    snap = snap or meta.snapshot()
    mc.collect(meta, ACT, snap, mc.to_read(ACT, snap))


def test_a_hand_made_campaign_is_saved_with_what_meta_returned_and_names_the_rest(local):
    run(Meta())
    (rec,) = records(local)
    assert rec["source"] == "meta" and rec["read_at"] and rec["account_name"] == ACCOUNT and rec["ad_account_id"] == ACT
    assert rec["country"] == "MX" and rec["omitted_fields"] == []
    assert rec["campaign"]["id"] == "1000" and rec["campaign"]["objective"] == "OUTCOME_LEADS"
    assert rec["campaign"]["budget"] == {"level": "campaign", "type": "daily", "amount": 25, "currency": "USD"}
    (s,) = rec["ad_sets"]
    assert (s["age_min"], s["gender"], s["os"], s["os_min"], s["device"], s["language"]) == (25, "men", "iOS", "14.0", "mobile", "Spanish")
    assert s["interest_groups"] == [["Stocks"]] and s["destination"] == "website"
    assert s["placements"] == {"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": []}
    assert [a["primary_texts"][0].split()[:2] for a in s["ads"]] == [["Body", "1"], ["Body", "2"]]
    first, second = s["ads"]
    assert (first["headlines"], first["descriptions"], first["button"], first["kind"]) == (["Head 1"], ["Desc"], "SIGN_UP", "image")
    assert first["file"] == "pic-1.jpg" and first["file_ref"] == "Images/pic-1.jpg"
    assert second["file"] == "pic-2.jpg" and second["file_ref"] == ""
    missing = set(rec["missing_fields"])
    assert {"page", "pixel", "instagram", "ad_sets[0].custom_audiences", "ad_sets[0].targeting.flexible_spec.income",
            "ad_sets[0].placements.audience_network", "ad_sets[0].placements.facebook.marketplace",
            "ad_sets[0].ads[1].creative_file"} <= missing
    assert "ad_sets[0].ads[0].creative_file" not in missing
    text = json.dumps(rec)
    for secret in ("SECRETQ", "secret-path", "fbclid", "55501", "66601", "777", '"900"', "Lookalike"):
        assert secret not in text, secret


def test_an_unchanged_campaign_is_not_read_again_and_a_changed_one_is(local):
    meta = Meta(2)
    run(meta)
    before = meta.calls
    assert mc.to_read(ACT, meta.snapshot()) == []
    run(meta)
    assert meta.calls == before
    assert mc.to_read(ACT, meta.snapshot(changed=(1,))) == ["1001"]


def test_acm_campaigns_known_to_the_hub_and_to_this_machine_are_not_read(local, monkeypatch):
    meta = Meta(3)
    local.mkdir()
    (local / "1-x.json").write_text(json.dumps({"owner": ME, "record": {"campaign": {"id": "1001"}}}), "utf-8")
    monkeypatch.setattr(mc, "_hub_saved", lambda account, ids: (True, {"1002"}))
    todo = mc.still_wanted(ACCOUNT, ACT, meta.snapshot())
    assert todo == ["1000"]
    assert mc.to_read(ACT, meta.snapshot()) == ["1000", "1001"]     # the unsent one is asked again


def test_an_account_the_person_does_not_hold_is_not_read(local, monkeypatch):
    monkeypatch.setattr(mc, "_hub_saved", lambda account, ids: (False, set()))
    assert mc.still_wanted(ACCOUNT, ACT, Meta().snapshot()) == []


def test_a_limit_stops_at_once_and_the_rest_waits(local):
    meta = Meta(60)
    meta.fail_on_call = 5                     # batch 1: adsets, ads, language, images; batch 2 is refused
    with pytest.raises(RateLimited):
        run(meta)
    assert meta.calls == 5 and len(records(local)) == mc.BATCH
    assert len(mc.to_read(ACT, meta.snapshot())) == 60 - mc.BATCH


@pytest.mark.parametrize("n, calls", [(10, 4), (50, 7), (200, 25)])
def test_requests_stay_few(local, n, calls):
    meta = Meta(n)
    run(meta)
    assert meta.calls == calls and len(records(local)) == n


def test_the_hub_answer_and_an_old_hub(local, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(ua, "load_key", lambda: KEY)
    answers = iter([(200, {}, {"holds": True, "saved": ["1"]}), (404, {}, {"error": "not found"})])
    monkeypatch.setattr(ua, "_urllib_http", lambda *a, **k: next(answers))
    assert mc._hub_saved(ACCOUNT, ["1", "2"]) == (True, {"1"})
    assert mc._hub_saved(ACCOUNT, ["1"]) == (None, set())


def test_a_hub_without_collected_records_does_not_hold_back_publish_records(local):
    run(Meta(3))
    br._write(local / "99999999999999999-acm.json", {"owner": ME, "record": {"build_id": "acm"}})
    sent = []

    def old_hub(method, url, headers, body):
        record = json.loads(body)
        sent.append(record["build_id"])
        return (422, {}, {"error": "unknown_field"}) if record.get("source") == "meta" else (200, {}, {})

    assert br.send_pending(old_hub) is False
    assert sent[0] == "acm" and len(sent) == 2 and len(br.pending()) == 3


def test_best_builds_prefers_acm_and_the_form_names_what_is_missing(local):
    run(Meta())
    (rec,) = records(local)
    collected = web_bb.from_record("Ann", rec)
    assert collected.collected and not collected.restored
    form, missing = web_bb.form_of(collected, "NVDA", None)
    assert "ad_sets[0].custom_audiences" in missing and form["fields"]["budget"] == "25"
    acm = web_bb.from_record("Bob", {**rec, "source": None, "published_at": "2026-11-30T00:00:00Z"})
    restored = bb.Launch(campaign_id="1000", account=ACCOUNT, person="Cat", published=acm.published, name="x",
                         adsets=collected.adsets, assets=(), restored=True)
    for order in ([collected, acm], [acm, collected]):
        assert [x.person for x in bb.merge(order)] == ["Bob"]
    assert [x.person for x in bb.merge([collected, restored])] == ["Cat"]


# -- the refresh ----------------------------------------------------------------

@pytest.fixture
def refresh(local, monkeypatch):
    meta = Meta()
    sessions = []

    @contextlib.contextmanager
    def session(account, **kw):
        sess = SimpleNamespace(client=meta, act=ACT, account=account, notes={}, keep_next=False,
                               keep_convenience=False, keep_grace_s=None, may_start=connection.may_start_closed_profile())
        sessions.append(sess)
        yield sess

    monkeypatch.setattr(_api, "_session", session)
    monkeypatch.setattr(_api, "_probe_local", lambda pid: ("port", 9222))
    monkeypatch.setattr(_api, "_telemetry", lambda *a, **k: None)
    monkeypatch.setattr(_as, "_entry_for", lambda a: SimpleNamespace(profile_id="p1", ad_account_id=ACT))
    monkeypatch.setattr(_as, "_lock_for", lambda a: contextlib.nullcontext())
    monkeypatch.setattr(_as, "_keep_profiles_open", lambda: True)
    monkeypatch.setattr("src.analysis_agent.account_refresh_machine.verify_session", lambda s: None)
    monkeypatch.setattr(mc, "_spawn", lambda fn: fn())
    return meta, sessions


def test_after_a_persons_refresh_the_composition_is_read_in_the_open_profile_only(refresh, local):
    meta, sessions = refresh
    with connection.user_started_action():
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    assert len(records(local)) == 1
    (sess,) = sessions
    assert sess.may_start is False and sess.keep_next and sess.keep_convenience


def test_no_profile_is_started_and_background_refreshes_read_nothing(refresh, local, monkeypatch):
    meta, sessions = refresh
    mc.after_refresh(ACCOUNT, ACT, meta.snapshot())                       # not a person's refresh
    monkeypatch.setattr(_api, "_probe_local", lambda pid: ("none", None))
    with connection.user_started_action():
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    assert not sessions and not meta.calls


def test_a_failed_composition_read_does_not_touch_the_refresh(refresh, local):
    meta, _sessions = refresh
    meta.fail_on_call = 1
    snap = meta.snapshot()
    with connection.user_started_action():
        mc.after_refresh(ACCOUNT, ACT, snap)
    assert snap.state == "ok" and not snap.problems and not records(local)


def test_the_refresh_itself_hands_over_after_its_result(local, monkeypatch):
    meta, seen = Meta(), []

    class Client(Meta):
        stopped = None

    @contextlib.contextmanager
    def session(account, **kw):
        yield SimpleNamespace(client=Client(), act=ACT, account=account, notes={}, keep_next=False)

    monkeypatch.setattr(_api, "_session", session)
    monkeypatch.setattr(_api, "_telemetry", lambda *a, **k: None)
    monkeypatch.setattr(ci, "read_into", lambda snap, *a, **k: snap.__dict__.update(
        {k: v for k, v in meta.snapshot().__dict__.items() if k in ("campaigns", "adsets", "ads", "steps", "currency")}))
    monkeypatch.setattr(ci, "record_status", lambda snap: False)
    monkeypatch.setattr("src.analysis_agent.account_refresh_machine.verify_session", lambda s: None)
    monkeypatch.setattr(mc, "after_refresh", lambda account, act, snap: seen.append((account, act, snap.state)))
    ci.read_via_api(ACCOUNT, structure_only=True, trigger="retry")
    assert seen == [(ACCOUNT, ACT, "ok")]
