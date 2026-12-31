"""ACL-3559: the refresh also saves what campaigns not published from ACM consist of. All Meta answers are invented."""
from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from types import SimpleNamespace

import pytest

from src.analysis_agent import account_spend as _as
from src.analysis_agent import account_spend_api as _api
from src.analysis_agent import best_builds as bb
from src.analysis_agent import campaign_inventory as ci
from src.fb_api import account_blocks as blocks
from src.fb_api import connection
from src.fb_api.graph import GraphError, RateLimited
from src.fb_ads_rpa.profile_lease import physical_profile_key
from src.web import best_builds as web_bb
from tests.test_acl1760_api_read import ACCOUNT as WORLD_ACCOUNT, world  # noqa: F401
from src.web import build_records as br
from src.web import meta_compositions as mc
from src.web import user_accounts as ua

ACT = "act_111"
ACCOUNT = "UA-1"
ME = "buyer.one@example.com"
KEY = ME + ".1999999999." + "a" * 64
LINK = "https://landing.example/lp/secret-path?sub1=SECRETQ&fbclid=zzz"


PICTURE = b"the very picture"
MD5 = hashlib.md5(PICTURE).hexdigest()


def image_hash(k):
    return MD5 if k == 1 else f"{k:032x}"


class Meta:
    """Invented Graph answers for `n` campaigns with one ad set and two image ads each."""

    def __init__(self, n=1, video=False):
        self.n, self.video, self.calls, self.log, self.truncated = n, video, 0, [], []
        self.fail_on_call = 0
        self.stopped = None
        self.refuse = {}                # edge -> GraphError
        self.cut = set()                # campaign ids whose ad list does not fit
        self.big = {}                   # campaign id -> ads it really has; turns real paging on
        self.patch = lambda ad: ad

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
                         "image_hash": image_hash(k), "call_to_action": {"type": "SIGN_UP", "value": {"link": LINK}}}
            out.append({"id": f"3{k}{self.cid(i)}", "name": f"Ad {k}", "campaign_id": self.cid(i), "adset_id": f"2{self.cid(i)}",
                        "creative": {"id": f"4{k}{self.cid(i)}", "instagram_user_id": "777",
                                     "object_story_spec": {"page_id": "66601", "link_data": link_data}}})
        return out

    def get_all(self, path, params=None, *, max_pages=5):
        self.calls += 1
        self.log.append((path, params))
        if self.fail_on_call and self.calls == self.fail_on_call:
            raise RateLimited("limit", code=17)
        edge = path.rsplit("/", 1)[-1]
        if edge in self.refuse:
            raise self.refuse[edge]
        if path.endswith("/adimages"):
            return [{"hash": h, "name": "pic-1.jpg" if h == MD5 else "pic-2.jpg"} for h in params["hashes"]]
        if path == "/search":
            return [{"key": 23, "name": "Spanish (All)"}]
        ids = params["filtering"][0]["value"]
        rows = [int(c) - 1000 for c in ids]
        if path.endswith("/adsets"):
            return [self.adset(i) for i in rows]
        if self.cut & set(ids):
            self.truncated.append(path)
        out = [self.patch(a) for i in rows for a in self.ads(i)]
        if self.big:
            for cid, n in self.big.items():
                if cid in ids:
                    mine = [a for a in out if a["campaign_id"] == cid]
                    more = [{**mine[0], "id": f"9{k}{cid}"} for k in range(n - len(mine))]
                    at = max(out.index(a) for a in mine) + 1
                    out[at:at] = more
            pages = max(1, -(-len(out) // params["limit"]))
            self.calls += min(pages, max_pages) - 1
            if pages > max_pages:
                self.truncated.append(path)
                out = out[:params["limit"] * max_pages]
        return out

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
    monkeypatch.setattr(mc, "_hub_saved", lambda account, act, ids: (True, set()))
    monkeypatch.setattr(mc, "BETWEEN_S", 0)
    creatives = tmp_path / "creatives"
    (creatives / "Images").mkdir(parents=True)
    (creatives / "Images" / "pic-1.jpg").write_bytes(PICTURE)
    monkeypatch.setattr(web_bb, "library",
                        lambda: web_bb.Library([("Images/pic-1.jpg", "pic-1.jpg")], creatives))
    yield queue
    br.use_folder_for_tests(None)


def records(folder):
    return [json.loads(p.read_text("utf-8"))["record"] for p in sorted(folder.glob("*.json"))]


def run(meta, snap=None):
    snap = snap or meta.snapshot()
    return mc.collect(lambda: contextlib.nullcontext(meta), ACT, snap, mc.to_read(ACT, snap))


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
    monkeypatch.setattr(mc, "_hub_saved", lambda account, act, ids: (True, {"1002"}))
    todo = mc.still_wanted(ACCOUNT, ACT, meta.snapshot())
    assert todo == ["1000"]
    assert mc.to_read(ACT, meta.snapshot()) == ["1000", "1001"]     # the unsent one is asked again


def test_an_account_the_person_does_not_hold_is_not_read(local, monkeypatch):
    monkeypatch.setattr(mc, "_hub_saved", lambda account, act, ids: (False, set()))
    assert mc.still_wanted(ACCOUNT, ACT, Meta().snapshot()) == []


def test_a_limit_stops_at_once_and_the_rest_waits(local):
    meta = Meta(60)
    meta.fail_on_call = 5                     # batch 1: adsets, ads, language, images; batch 2 is refused
    with pytest.raises(RateLimited):
        run(meta)
    assert meta.calls == 5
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
    assert mc._hub_saved(ACCOUNT, ACT, ["1", "2"]) == (True, {"1"})
    assert mc._hub_saved(ACCOUNT, ACT, ["1"]) == (None, set())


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
def refresh(local, monkeypatch, tmp_path):
    meta = Meta()
    sessions = []

    @contextlib.contextmanager
    def session(account, **kw):
        sess = SimpleNamespace(client=meta, act=ACT, account=account, notes={}, keep_next=False,
                               keep_convenience=False, keep_grace_s=None, park_tab=False,
                               may_start=connection.may_start_closed_profile(), buyer=blocks.buyer_started(),
                               edit=blocks._PERSON_EDIT.get())
        sessions.append(sess)
        yield sess

    monkeypatch.setattr(_api, "_session", session)
    monkeypatch.setattr(_api, "_probe_local", lambda pid: ("port", 9222))
    monkeypatch.setattr(_api, "_telemetry", lambda *a, **k: None)
    monkeypatch.setattr(_as, "_entry_for", lambda a: SimpleNamespace(profile_id="p1", ad_account_id=ACT))
    monkeypatch.setattr(_as, "_lock_for", lambda a: threading.Lock())
    monkeypatch.setattr(_as, "_profile_key", lambda a: "p1")
    monkeypatch.setattr(blocks, "_PATH_OVERRIDE", tmp_path / "holds.json")
    monkeypatch.setattr(_api, "_cooldown_state", lambda key: (float("inf"), "checkpoint") if blocks.is_held(key) else (0.0, ""))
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
    assert sess.may_start is False and not sess.keep_next          # keep-open is on: the window stays as it is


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

    @contextlib.contextmanager
    def session(account, **kw):
        yield SimpleNamespace(client=Meta(), act=ACT, account=account, notes={}, keep_next=False, park_tab=False)

    monkeypatch.setattr(_api, "_session", session)
    monkeypatch.setattr(_api, "_telemetry", lambda *a, **k: None)
    monkeypatch.setattr(ci, "read_into", lambda snap, *a, **k: snap.__dict__.update(
        {k: v for k, v in meta.snapshot().__dict__.items() if k in ("campaigns", "adsets", "ads", "steps", "currency")}))
    monkeypatch.setattr(ci, "record_status", lambda snap: False)
    monkeypatch.setattr("src.analysis_agent.account_refresh_machine.verify_session", lambda s: None)
    monkeypatch.setattr(mc, "after_refresh", lambda account, act, snap: seen.append((account, act, snap.state)))
    ci.read_via_api(ACCOUNT, structure_only=True, trigger="retry")
    assert seen == [(ACCOUNT, ACT, "ok")]


# -- review of PR 2563 ----------------------------------------------------------

def test_a_held_profile_is_never_touched(refresh, local, monkeypatch):
    meta, sessions = refresh
    monkeypatch.setattr(blocks, "is_held", lambda key: True)            # a checkpoint met after the refresh
    with connection.user_started_action(), blocks.problem_action("retry"):
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    assert not sessions and not meta.calls


def test_the_follow_up_carries_no_persons_pass(refresh, local):
    meta, sessions = refresh
    with connection.user_started_action(), blocks.problem_action("retry"), blocks.person_edit():
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    (sess,) = sessions
    assert (sess.buyer, sess.edit, sess.may_start) == (False, False, False)


def test_a_waiting_action_stops_the_read_at_once(refresh, local, monkeypatch):
    meta, sessions = refresh
    monkeypatch.setattr(_as, "action_pending", lambda pid: True)
    with connection.user_started_action():
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    assert not meta.calls


def test_the_lock_is_free_between_batches(refresh, local, monkeypatch):
    meta, sessions = refresh
    meta.n = 60
    lock = threading.Lock()
    monkeypatch.setattr(_as, "_lock_for", lambda a: lock)
    free = []
    monkeypatch.setattr(mc.time, "sleep", lambda s: free.append(not lock.locked()))
    with connection.user_started_action():
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    assert len(sessions) == 3 and free and all(free) and not lock.locked()


def test_one_refresh_has_a_ceiling_and_reads_active_and_newest_campaigns_first(local, monkeypatch):
    meta = Meta(500)
    snap = meta.snapshot()
    snap.campaigns[400]["effective_status"] = "ACTIVE"
    snap.campaigns[7]["updated_time"] = "2026-12-27T00:00:00+00:00"
    assert mc.to_read(ACT, snap)[:2] == ["1400", "1007"]
    run(meta, snap)
    assert meta.calls <= mc.MAX_REQUESTS == 25 and len(mc.to_read(ACT, snap)) == 500 - len(records(local))
    ticks = iter(range(0, 10000, 25))
    monkeypatch.setattr(mc.time, "monotonic", lambda: next(ticks))
    before = meta.calls
    run(meta, snap)
    assert meta.calls - before <= 3


@pytest.mark.parametrize("code", [100, 200, 10])
def test_a_refused_request_ends_the_read_and_is_not_asked_again_before_an_update(local, monkeypatch, code):
    meta = Meta(500)
    meta.refuse = {"ads": GraphError("(#100) nonexisting field", code=code)}
    run(meta)
    assert meta.calls == 2 and not records(local)
    assert mc.to_read(ACT, meta.snapshot()) == []
    monkeypatch.setattr(br, "_acm_version", lambda: "next")
    assert len(mc.to_read(ACT, meta.snapshot())) == 500


def test_a_data_size_refusal_takes_a_smaller_page(local):
    meta = Meta(2)
    real = meta.get_all

    def get_all(path, params=None, *, max_pages=5):
        if path.endswith("/ads") and params["limit"] > 20:
            meta.calls += 1
            raise GraphError("Please reduce the amount of data you're asking for", code=1)
        return real(path, params, max_pages=max_pages)

    meta.get_all = get_all
    run(meta)
    assert len(records(local)) == 2


def test_a_temporary_error_ends_the_read_and_is_not_remembered(local):
    meta = Meta(60)
    meta.refuse = {"adsets": GraphError("Service temporarily unavailable", code=2)}
    run(meta)
    assert meta.calls == 1 and len(mc.to_read(ACT, meta.snapshot())) == 60


def test_a_refused_language_or_file_list_costs_only_those_names(local):
    meta = Meta(2)
    meta.refuse = {"search": GraphError("no", code=100), "adimages": GraphError("no", code=200)}
    run(meta)
    assert len(records(local)) == 2 and "ad_sets[0].language" in records(local)[0]["missing_fields"]
    before = meta.calls
    run(meta, meta.snapshot(changed=(0, 1)))
    assert meta.calls - before == 2                               # ad sets and ads only
    search = [p for path, p in meta.log if path == "/search"][0]
    assert search["q"] == "" and search["locale"] == "en_US", "names do not depend on the profile's language (ACL-3501)"


def test_a_campaign_too_large_to_read_costs_only_itself(local):
    meta = Meta(25)
    meta.cut = {"1003"}
    run(meta)
    saved = {r["campaign"]["id"]: r for r in records(local)}
    assert len(saved) == 25 and "ads.incomplete" in saved["1003"]["missing_fields"]
    assert "ads.incomplete" not in saved["1004"]["missing_fields"]
    before = meta.calls
    run(meta)
    assert meta.calls == before


@pytest.mark.parametrize("value", [[], None, "x"])
def test_an_odd_ad_costs_only_its_part(local, value):
    meta = Meta(3)

    def patch(ad):
        if ad["campaign_id"] == "1001" and ad["name"] == "Ad 1":
            ad["creative"]["object_story_spec"]["link_data"]["call_to_action"] = {"type": "SIGN_UP", "value": value}
            ad["creative"]["asset_feed_spec"] = {"images": 7, "bodies": 3}
        return ad

    meta.patch = patch
    run(meta)
    assert len(records(local)) == 3


def test_a_broken_library_does_not_end_the_read(local, monkeypatch):
    def broken():
        raise RuntimeError("drive")

    monkeypatch.setattr(web_bb, "library", broken)
    run(Meta(2))
    assert len(records(local)) == 2


def test_a_file_is_taken_only_when_its_content_is_proven(local, tmp_path):
    drive = web_bb.Library([("drive:1", "pic-1.jpg"), ("drive:2", "video.mp4")])
    assert drive.proven("pic-1.jpg", MD5) is None and drive.proven("video.mp4", "") is None
    run(Meta())
    (rec,) = records(local)
    assert rec["ad_sets"][0]["ads"][0]["file_ref"] == "Images/pic-1.jpg"
    ad = rec["ad_sets"][0]["ads"][0]
    ad["file_ref"] = ""
    launch = web_bb.from_record("Ann", rec)
    form, missing = web_bb.form_of(launch, "NVDA", drive)
    assert form["fields"]["ad_0_creative_file"] == "" and "ad_0_creative_file" in missing
    ad.update(file="video.mp4", file_md5="", kind="video")
    assert web_bb.from_record("Ann", rec).adsets[0].ads[0].file == ""      # a stranger's file name groups nothing


@pytest.mark.parametrize("change, named", [
    ({"geo_locations": {"countries": ["MX"], "location_types": ["travel_in"]}}, "targeting.geo_locations.location_types"),
    ({"brand_safety_content_filter_levels": ["FACEBOOK_STRICT"]}, "targeting.brand_safety_content_filter_levels"),
    ({"device_platforms": ["mobile", "connected_tv"]}, "targeting.device_platforms"),
    ({"age_max": 40}, "targeting.age_max"),
    ({"genders": [3]}, "targeting.genders"),
    ({"targeting_automation": {"individual_setting": {"age": 1}}}, "targeting.targeting_automation"),
])
def test_targeting_the_builder_cannot_express_is_named(local, change, named):
    meta = Meta()
    real = meta.adset
    meta.adset = lambda i: {**real(i), "targeting": {**real(i)["targeting"], **change}}
    run(meta)
    assert f"ad_sets[0].{named}" in records(local)[0]["missing_fields"]


def test_attribution_and_file_rules_are_named(local):
    meta = Meta()
    real = meta.adset
    meta.adset = lambda i: {**real(i), "attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 1}]}

    def patch(ad):
        ad["creative"]["asset_feed_spec"] = {"asset_customization_rules": [{}]}
        return ad

    meta.patch = patch
    run(meta)
    missing = records(local)[0]["missing_fields"]
    assert "ad_sets[0].attribution" in missing and "ad_sets[0].ads[0].asset_customization_rules" in missing
    assert "attribution_spec" in [p for path, p in meta.log if path.endswith("/adsets")][0]["fields"]


def test_a_newer_read_replaces_the_one_still_waiting(local):
    meta = Meta()
    run(meta)
    run(meta, meta.snapshot(changed=(0,)))
    assert len(records(local)) == 1


def test_the_window_is_left_to_the_keep_open_setting(refresh, local, monkeypatch):
    meta, sessions = refresh
    monkeypatch.setattr(_as, "_keep_profiles_open", lambda: False)
    with connection.user_started_action():
        mc.after_refresh(ACCOUNT, ACT, meta.snapshot())
    assert sessions[0].keep_next


def test_the_refresh_tab_is_used_again_instead_of_a_new_one(monkeypatch):
    closed = []
    tab = SimpleNamespace(close=lambda: closed.append(1))
    _api._park_tab("p9", ACT, tab, "graph")
    assert _api._take_parked("p9", "act_2") is None and closed == [1]      # another cabinet: not reused
    _api._park_tab("p9", ACT, tab, "graph")
    assert _api._take_parked("p9", ACT) == (tab, "graph") and _api._take_parked("p9", ACT) is None
    _api._park_tab("p9", ACT, tab, "graph")
    _api._drop_parked("p9")
    assert closed == [1, 1]


def test_a_parked_session_is_followed_in_the_same_tab(world, monkeypatch):
    opened = []
    real = _api._open_tab
    monkeypatch.setattr(_api, "_open_tab", lambda url: opened.append(url) or real(url))
    with _api._session(WORLD_ACCOUNT) as sess:
        sess.park_tab = True
    with _api._session(WORLD_ACCOUNT) as sess:
        sess.park_tab = True
        assert sess.client is not None
    assert len(opened) == 1
    _api._drop_parked(sess.profile_id)
    with _api._session(WORLD_ACCOUNT):
        pass
    assert len(opened) == 2 and not _api._PARKED


# -- second review of PR 2563 ---------------------------------------------------

def refreshes(local, meta, snap, times=5):
    """(requests, records saved so far) of each refresh in a row."""
    out = []
    for _ in range(times):
        before = meta.calls
        run(meta, snap)
        out.append((meta.calls - before, len(records(local))))
    return out


@pytest.mark.parametrize("position", [0, 24])
def test_a_big_campaign_the_refresh_list_did_not_count_does_not_block_the_others(local, position):
    meta = Meta(40)
    snap = meta.snapshot()
    snap.steps["ads"] = "truncated"
    big = mc.to_read(ACT, snap)[position]
    meta.big = {big: 400}
    got = refreshes(local, meta, snap)
    assert got[0][1] == 40 and got[0][0] <= 25, got
    assert [requests for requests, _ in got[1:]] == [0, 0, 0, 0]
    assert "ads.incomplete" in {r["campaign"]["id"]: r for r in records(local)}[big]["missing_fields"]


def test_several_big_campaigns_are_finished_over_the_next_refreshes(local):
    meta = Meta(40)
    snap = meta.snapshot()
    meta.big = {cid: 400 for cid in mc.to_read(ACT, snap)[:6]}
    snap.ads = [a for a in snap.ads]
    got = refreshes(local, meta, snap)
    saved = [n for _, n in got]
    assert all(requests <= 25 for requests, _ in got) and saved[-1] == 40, got
    assert all(b > a or requests == 0 for (_, a), (requests, b) in zip(got, got[1:])), got


def test_code_1_every_time_pauses_the_account(local, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(mc.time, "time", lambda: clock[0])
    meta = Meta(40)
    meta.refuse = {"ads": GraphError("unknown error", code=1)}
    snap = meta.snapshot()
    assert refreshes(local, meta, snap) == [(4, 0), (0, 0), (0, 0), (0, 0), (0, 0)]
    clock[0] += mc.PAUSE_S + 1
    assert refreshes(local, meta, snap) == [(4, 0), (0, 0), (0, 0), (0, 0), (0, 0)]
    clock[0] += mc.PAUSE_S + 1
    assert refreshes(local, meta, snap, 1) == [(0, 0)]          # the pause doubled
    clock[0] += mc.PAUSE_S
    meta.refuse = {}
    got = refreshes(local, meta, snap)
    assert got[0][1] == 40 and [requests for requests, _ in got[1:]] == [0, 0, 0, 0], got


def test_a_temporary_code_1_on_one_campaign_does_not_mark_it_read(local, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(mc.time, "time", lambda: clock[0])
    meta = Meta(1)
    meta.refuse = {"ads": GraphError("unknown error", code=1)}
    snap = meta.snapshot()
    assert refreshes(local, meta, snap) == [(4, 0), (0, 0), (0, 0), (0, 0), (0, 0)]
    meta.refuse = {}
    clock[0] += mc.PAUSE_S + 1
    got = refreshes(local, meta, snap)
    assert got[0][1] == 1 and [requests for requests, _ in got[1:]] == [0, 0, 0, 0], got


def test_a_campaign_that_always_answers_code_1_does_not_hold_back_the_rest(local, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(mc.time, "time", lambda: clock[0])
    meta = Meta(30)
    snap = meta.snapshot()
    bad = mc.to_read(ACT, snap)[0]
    real = meta.get_all

    def get_all(path, params=None, *, max_pages=5):
        if path.endswith("/ads") and bad in params["filtering"][0]["value"]:
            meta.calls += 1
            raise GraphError("unknown error", code=1)
        return real(path, params, max_pages=max_pages)

    meta.get_all = get_all
    got = []
    for _ in range(9):
        got += refreshes(local, meta, snap, 1)
        clock[0] += mc.MAX_PAUSE_S + 1
    assert got[-1][1] == 29 and all(requests <= 25 for requests, _ in got), got
