"""ACL-3532: полный состав каждой опубликованной кампании сохраняется на хабе, публикация от этого не зависит."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from src.fb_api import creator as cr
from src.fb_ads_rpa import job_cancel
from src.web import account_landings, build_fields as bf, build_records as br, user_accounts as ua
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft, _publisher

ROOT = Path(__file__).resolve().parents[1]
ME, OTHER = "buyer.one@example.com", "buyer.two@example.com"
KEY = ME + ".1999999999." + "a" * 64
OTHER_KEY = OTHER + ".1999999999." + "b" * 64
LINK = "https://track.example/click/abc123?sub1=secretsub&fbclid=zzz999"
EXAMPLES = json.loads((ROOT / "deploy/acl-hub/test/build-examples.json").read_text("utf-8"))


@pytest.fixture
def queue(tmp_path, monkeypatch):
    folder = tmp_path / "queue"
    br.use_folder_for_tests(folder)
    monkeypatch.setattr(ua, "load_key", lambda: KEY)
    monkeypatch.setattr(ua, "_read_key_record", lambda: {"key": KEY})
    monkeypatch.setattr(account_landings, "get_landings", lambda _a: [
        {"id": 7, "title": "Variant B", "url": "https://land.example/lp/9?x=1", "domain": "land.example", "percent": 100}])
    yield folder
    br.use_folder_for_tests(None)


class Hub:
    """Хаб в памяти: первая запись с этим id остаётся, человек - из ключа."""

    def __init__(self, status=200, body=None):
        self.status, self.body, self.rows, self.calls = status, body, {}, 0

    def __call__(self, method, url, headers, body):
        self.calls += 1
        assert (method, url.rsplit("/v1/", 1)[1]) == ("POST", "builds")
        if self.status == 0:
            raise OSError("no network")
        if self.status == 200:
            record = json.loads(body)
            self.rows.setdefault(record["build_id"], (headers["Authorization"].split()[1].rsplit(".", 2)[0], record))
        return self.status, {}, self.body


def records(folder):
    return [json.loads(p.read_text("utf-8"))["record"] for p in sorted(folder.glob("*.json"))]


def _two_sets(tmp_path):
    from src.fb_ads_rpa.draft import AdSetDraft

    draft = _draft(tmp_path, ads=3)
    draft.link = LINK
    first = draft.ad_sets[0]
    draft.ad_sets.append(AdSetDraft(name="Second", targeting_label="Forex", os="iOS", age_min=30, age_max=60,
                                    daily_budget=20.0, ads=[first.ads.pop()], adset_index=1))
    return draft


def test_record_has_ids_names_texts_and_ties_every_ad_to_its_ad_set(queue, tmp_path):
    meta = FakeMeta()
    pub = _publisher(meta)
    pub.assets = {"MX Leads 1": "NVDA"}
    res = pub.publish_draft(_two_sets(tmp_path))
    assert not res["error"], res["error"]
    (rec,) = records(queue)
    objects = {k: [o for o in meta.objects.values() if o["_kind"] == k] for k in ("campaign", "adset", "ad", "creative")}
    assert rec["campaign"]["id"] == objects["campaign"][0]["id"]
    assert [s["id"] for s in rec["ad_sets"]] == [o["id"] for o in objects["adset"]]
    for ad_set in rec["ad_sets"]:
        in_meta = [o for o in objects["ad"] if o["adset_id"] == ad_set["id"]]
        assert [a["id"] for a in ad_set["ads"]] == [o["id"] for o in in_meta]
        assert [a["creative_id"] for a in ad_set["ads"]] == [o["creative"]["creative_id"] for o in in_meta]
    assert [len(s["ads"]) for s in rec["ad_sets"]] == [2, 1]
    assert (rec["account_name"], rec["ad_account_id"], rec["country"], rec["asset"], rec["partial"]) == (
        "Test", ACT, "MX", "NVDA", False)
    assert rec["schema_version"] == 1 and rec["app"] == "desktop" and rec["published_at"].endswith("Z")
    assert rec["campaign"]["objective"] == objects["campaign"][0]["objective"]
    assert rec["campaign"]["special_ad_categories"] == []
    assert rec["campaign"]["bid_strategy"] == objects["campaign"][0]["bid_strategy"]
    assert rec["campaign"]["budget"] == {"level": "campaign", "type": "daily", "amount": 40.0, "currency": "USD"} or \
        rec["campaign"]["budget"]["amount"] > 0
    first = rec["ad_sets"][0]
    assert first["targeting"] == objects["adset"][0]["targeting"]
    assert first["sent"]["optimization_goal"] == objects["adset"][0]["optimization_goal"]
    assert first["page_id"] == "111" and first["pixel_id"] == "222"
    ad = first["ads"][0]
    assert ad["file"] == "1000_img.png" and len(ad["file_md5"]) == 32 and ad["kind"] == "image"
    assert (ad["primary_texts"], ad["headlines"], ad["descriptions"], ad["button"]) == (
        ["Body 0"], ["Head 0"], ["Desc"], "LEARN_MORE")
    assert ad["text_refs"] == ["Text0"]
    assert rec["landing"] == {"domain": "track.example",
                              "variants": [{"variant": "Variant B", "domain": "land.example", "percent": 100}]}


def test_final_copy_name_is_recorded_not_the_builder_name(queue, tmp_path):
    meta = FakeMeta()
    for _ in range(2):
        pub = _publisher(meta)
        assert not pub.publish_draft(_draft(tmp_path, ads=1))["error"]
        pub.finish_name_records()
    first, second = records(queue)
    assert first["campaign"]["name"] == "MX Leads 1"
    names = [o["name"] for o in meta.objects.values() if o["_kind"] in ("campaign", "adset")]
    assert second["campaign"]["name"] == names[2] and second["campaign"]["name"].endswith(" copy 1")
    assert second["ad_sets"][0]["name"] == names[3]
    assert (second["campaign"]["builder_name"], second["campaign"]["base_name"]) == ("MX Leads 1", "MX Leads 1")
    assert first["build_id"] != second["build_id"]


@pytest.mark.parametrize("name,base", [
    ("MX_NVDA_All_Image_T1_35_25.12", "MX_NVDA_All_Image_T1_35"), ("MX 25.12.2026 Gold copy 3", "MX Gold"),
    ("25.12", "25.12"), ("Lot 1.5 copy 2", "Lot 1.5")])
def test_base_name_drops_the_date_and_the_copy_number(name, base):
    assert br.base_name(name) == base


def test_partial_publish_keeps_what_exists_and_completing_it_makes_one_final_record(queue, tmp_path):
    meta = FakeMeta()
    draft = _two_sets(tmp_path)
    seen = []
    write = meta.write

    def stop_at_second_ad(path, *a, **k):
        if path.endswith("/ads"):
            seen.append(path)
            if len(seen) == 2:
                return {"status": 400, "body": {"error": {"code": 100, "type": "OAuthException", "message": "(#100) bad"}}}
        return write(path, *a, **k)

    meta.write = stop_at_second_ad
    res = _publisher(meta).publish_draft(draft)
    assert res["error"]
    (rec,) = records(queue)
    assert rec["partial"] is True and rec["planned"] == {"ad_sets": 2, "ads": 3}
    assert [len(s["ads"]) for s in rec["ad_sets"]] == [1]
    meta.write = write
    assert not _publisher(meta).publish_draft(draft)["error"]
    partial, full = records(queue)
    assert partial == rec and full["partial"] is False
    assert full["campaign"]["id"] == rec["campaign"]["id"] and full["build_id"] != rec["build_id"]
    old = full["ad_sets"][0]["ads"][0]
    assert old["reused"] and old["creative_id"] == rec["ad_sets"][0]["ads"][0]["creative_id"]
    assert old["file_md5"] == rec["ad_sets"][0]["ads"][0]["file_md5"]


def test_a_stopped_job_still_records_the_campaign_already_in_meta(queue, tmp_path, monkeypatch):
    def cancelled(*_a, **_k):
        raise job_cancel.JobCancelled("stop")

    monkeypatch.setattr(cr.CampaignCreator, "_image_hash", cancelled)
    with pytest.raises(job_cancel.JobCancelled):
        _publisher(FakeMeta()).publish_draft(_draft(tmp_path, ads=1))
    (rec,) = records(queue)
    assert rec["partial"] is True and rec["campaign"]["id"] and rec["ad_sets"][0]["ads"] == []


def test_dry_run_and_a_refused_campaign_save_nothing(queue, tmp_path):
    _publisher(FakeMeta(), dry_run=True).publish_draft(_draft(tmp_path, ads=1))
    meta = FakeMeta()
    meta.write = lambda *a, **k: {"status": 400, "body": {"error": {"code": 100, "message": "(#100) no"}}}
    assert _publisher(meta).publish_draft(_draft(tmp_path, ads=1))["error"]
    assert records(queue) == []


@pytest.mark.parametrize("status", [0, 401, 403, 404, 429, 500, 503])
def test_hub_down_or_old_keeps_the_record_until_it_answers(queue, tmp_path, status):
    res = _publisher(FakeMeta()).publish_draft(_draft(tmp_path, ads=1))
    assert res["publishable"] and not res["error"]
    assert br.send_pending(Hub(status, {"error": "not found"})) is False
    assert len(records(queue)) == 1
    hub = Hub()                                   # следующий запуск: очередь на диске, памяти нет
    assert br.send_pending(hub) is True
    assert records(queue) == [] and [who for who, _ in hub.rows.values()] == [ME]
    assert br.send_pending(hub) is True and hub.calls == 1


def test_a_failure_to_save_never_changes_the_publish_result(queue, tmp_path, monkeypatch):
    def publish(name):
        draft = _draft(tmp_path, ads=1)
        draft.name = name
        return _publisher(FakeMeta()).publish_draft(draft)

    plain = publish("Plain")
    for target in ("build", "_write", "_owner"):
        with monkeypatch.context() as m:
            def boom(*_a, **_k):
                raise RuntimeError("disk is full")

            m.setattr(br, target, boom)
            res = publish("Broken " + target)
        assert {k: res[k] for k in ("success", "publishable", "error", "created", "warnings")} == \
            {k: plain[k] for k in ("success", "publishable", "error", "created", "warnings")}


def test_resend_after_a_lost_answer_is_the_same_build(queue, tmp_path):
    _publisher(FakeMeta()).publish_draft(_draft(tmp_path, ads=1))
    hub = Hub()

    def lost(*a):
        hub(*a)
        raise OSError("answer lost")

    assert br.send_pending(lost) is False
    assert br.send_pending(hub) is True
    assert hub.calls == 2 and len(hub.rows) == 1


def test_a_refused_record_is_set_aside_and_does_not_block_the_next(queue, tmp_path):
    meta = FakeMeta()
    _publisher(meta).publish_draft(_draft(tmp_path, ads=1))
    assert br.send_pending(Hub(422, {"error": "unsupported_schema"})) is False     # хаб старше клиента
    assert len(records(queue)) == 1
    assert br.send_pending(Hub(400, {"error": "not_clean", "field": "form"})) is True
    assert records(queue) == [] and len(list((queue / "refused").glob("*.json"))) == 1


def test_oversized_record_loses_the_form_first(queue, tmp_path, monkeypatch):
    pub = _publisher(FakeMeta())
    pub.builder_forms = {"MX Leads 1": {"fields": {"note": "я" * br.MAX_BYTES}}}
    assert pub.publish_draft(_draft(tmp_path, ads=1))["publishable"]
    (rec,) = records(queue)
    assert rec["form"] is None and rec["ad_sets"][0]["ads"]
    monkeypatch.setattr(br, "MAX_BYTES", 100)
    assert _publisher(FakeMeta()).publish_draft(_draft(tmp_path, ads=1))["publishable"]
    assert len(records(queue)) == 1


def _save(path, n, owner=ME, **fields):
    build_id = f"00000000-0000-5000-8000-{n:012d}"
    br._write(path / f"2026122500000{n}-{build_id}.json", {"owner": owner, "record": {"build_id": build_id, **fields}})


@pytest.mark.parametrize("status", [403, 422, 500, 503])
def test_a_record_the_hub_keeps_failing_on_does_not_hold_the_others(queue, status):
    for n in range(1, 5):
        _save(queue, n)
    hub = Hub()

    def http(method, url, headers, body):
        if b"000000000001" in body:
            return status, {}, {"error": "unknown_field"}
        return hub(method, url, headers, body)

    assert br.send_pending(http) is False
    assert len(hub.rows) == 3 and len(records(queue)) == 1
    assert br.send_pending(hub) is True and records(queue) == []


def test_a_hub_that_fails_on_everything_is_not_sent_the_whole_queue(queue):
    for n in range(1, 9):
        _save(queue, n)
    hub = Hub(503)
    assert br.send_pending(hub) is False and hub.calls == br._MAX_FAILURES
    assert len(records(queue)) == 8


def test_a_refused_record_is_kept_whole_and_tried_once_by_every_next_version(queue, monkeypatch):
    _save(queue, 1, campaign={"name": "a https://x.com/lp?a=1"}, novel="n")
    monkeypatch.setattr(br, "_acm_version", lambda: "1.0")
    br.send_pending(Hub(400))
    (path,) = (queue / "refused").glob("*.json")
    assert json.loads(path.read_text("utf-8"))["record"]["campaign"]["name"] == "a https://x.com/lp?a=1"
    br.requeue_refused()
    assert records(queue) == []                    # та же версия второй раз не пробует
    monkeypatch.setattr(br, "_acm_version", lambda: "1.1")
    br.requeue_refused()
    (rec,) = records(queue)                        # по правилам новой версии
    assert rec["campaign"]["name"] == "a https://x.com" and rec["altered_fields"] == ["campaign.name"]
    assert rec["omitted_fields"] == ["novel"]
    br.send_pending(Hub(400))
    br.requeue_refused()
    assert records(queue) == [] and len(list((queue / "refused").glob("*.json"))) == 1


def test_a_damaged_file_does_not_hold_the_others(queue):
    _save(queue, 1)
    (queue / "0.json").write_text("{", encoding="utf-8")
    hub = Hub()
    assert br.send_pending(hub) is True and len(hub.rows) == 1 and (queue / "refused" / "0.json").exists()


@pytest.mark.parametrize("piece", ["a", "a.", "a:", "a@", "/a", "?a=", "C:/", "https:/", "a.b/", "a.b/?", "%25", "//a", "=?", "я.",
                                   "https://a@", "www.a.com:1/ ", "a.example/x "])
def test_cleaning_a_long_text_does_not_hold_the_publish_thread(piece):
    began = time.monotonic()
    bf.conform({"campaign": {"name": (piece * 200_000)[:200_000]}, "ad_sets": [{"ads": [{"file": piece * 50_000}]}]})
    assert time.monotonic() - began < 5


# -- человек ------------------------------------------------------------------

def test_the_record_does_not_name_the_person_and_another_login_does_not_send_it(queue, tmp_path, monkeypatch):
    _publisher(FakeMeta()).publish_draft(_draft(tmp_path, ads=1))
    assert ME not in json.dumps(records(queue))
    monkeypatch.setattr(ua, "load_key", lambda: OTHER_KEY)
    monkeypatch.setattr(ua, "_uses_other_desktop_workspace", lambda _k: False)
    hub = Hub()
    assert br.send_pending(hub) is False and hub.calls == 0 and len(records(queue)) == 1


def test_a_record_made_before_sign_in_goes_with_the_first_person(queue, tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(ua, "load_key", lambda: "")
        m.setattr(ua, "_read_key_record", dict)
        _publisher(FakeMeta()).publish_draft(_draft(tmp_path, ads=1))
        assert br.send_pending(Hub()) is False
    assert br.send_pending(Hub(503)) is False
    monkeypatch.setattr(ua, "load_key", lambda: OTHER_KEY)
    monkeypatch.setattr(ua, "_uses_other_desktop_workspace", lambda _k: False)
    hub = Hub()
    br.send_pending(hub)
    assert hub.calls == 0                          # запись уже за первым вошедшим


def test_two_web_people_are_not_mixed(tmp_path, monkeypatch):
    """Каждый ребёнок веб-режима держит очередь в своей папке и шлёт своим ключом."""
    from config import paths
    from src.web import operational_auth, web_child

    draft_dir = tmp_path / "media"
    draft_dir.mkdir()
    hub = Hub()
    monkeypatch.setattr(br, "_enabled", lambda: True)
    monkeypatch.setattr(web_child, "is_web_child", lambda: True)
    monkeypatch.setattr(operational_auth, "revalidate_job", lambda *_a, **_k: None)
    monkeypatch.setattr(operational_auth, "verify_draft", lambda _d: None)
    people = {ME: KEY, OTHER: OTHER_KEY}
    for email, key in people.items():
        monkeypatch.setattr(paths, "get_local_config_dir", lambda e=email: str(tmp_path / e.split("@")[0]))
        monkeypatch.setattr(web_child, "web_user", lambda e=email: e)
        monkeypatch.setattr(ua, "load_key", lambda k=key: k)
        _publisher(FakeMeta()).publish_draft(_draft(draft_dir, ads=1))
        assert len(br.pending()) == 1
    for email, key in people.items():
        monkeypatch.setattr(paths, "get_local_config_dir", lambda e=email: str(tmp_path / e.split("@")[0]))
        monkeypatch.setattr(ua, "load_key", lambda k=key: k)
        hub.rows.clear()
        assert br.send_pending(hub) is True
        assert [(who, r["app"]) for who, r in hub.rows.values()] == [(email, "web")]


def test_a_record_goes_with_its_own_persons_key_on_a_pc_of_somebody_else(queue, monkeypatch):
    """Рабочее место хозяина, а вошёл и публиковал другой: своё уходит его ключом, чужое и ничьё - нет."""
    monkeypatch.setattr(ua, "load_key", lambda: OTHER_KEY)
    monkeypatch.setattr(ua, "_read_key_record", lambda: {"key": OTHER_KEY, "workspace_email": ME})
    assert br._owner() == {"owner": OTHER}
    for n, owner in enumerate((OTHER, ME, ""), 1):
        _save(queue, n, owner=owner)
    hub = Hub()
    assert br.send_pending(hub) is False
    assert [(who, rec["build_id"][-1]) for who, rec in hub.rows.values()] == [(OTHER, "1")]
    assert len(records(queue)) == 2


def test_a_publish_between_google_sign_in_and_the_key_waits_for_that_sign_in(queue, monkeypatch):
    """Google уже другого человека, а ключа ещё нет: запись не достаётся ни прежнему, ни следующему."""
    state = {"key": "", "record": {"key": KEY, "google_binding": "first"}}
    monkeypatch.setattr(ua, "load_key", lambda: state["key"])
    monkeypatch.setattr(ua, "_read_key_record", lambda: state["record"])
    monkeypatch.setattr(ua, "_google_binding", lambda: "second")
    br._write(queue / "1.json", {**br._owner(), "record": {"build_id": "1"}})
    hub = Hub()
    state["key"] = KEY
    assert br.send_pending(hub) is False and hub.calls == 0
    state.update(key=OTHER_KEY, record={"key": OTHER_KEY, "google_binding": "second", "workspace_email": ME})
    assert br.send_pending(hub) is True and [who for who, _ in hub.rows.values()] == [OTHER]


def test_the_sender_wakes_up_when_somebody_signs_in(tmp_path, monkeypatch):
    key_file = tmp_path / "key.json"
    monkeypatch.setattr(ua, "_local", lambda _n: key_file)
    monkeypatch.setattr(br, "_KEY_POLL_S", 0.01)
    assert br._wait(0.05) is False
    threading.Timer(0.1, lambda: key_file.write_text("{}", encoding="utf-8")).start()
    began = time.monotonic()
    assert br._wait(30) is True and time.monotonic() - began < 10


# -- состав записи ------------------------------------------------------------

@pytest.mark.parametrize("case", EXAMPLES["links"], ids=lambda c: ascii(c["in"])[:40])
def test_a_link_loses_its_path_and_the_field_is_named(case):
    out = bf.conform({"ad_sets": [{"ads": [{"headlines": ["ok", case["in"]]}]}]})
    assert out["ad_sets"][0]["ads"][0]["headlines"] == ["ok", case["out"]]
    assert out["altered_fields"] == ["ad_sets[0].ads[0].headlines[1]"]
    assert bf.cut_links(case["out"]) == case["out"]


@pytest.mark.parametrize("text", EXAMPLES["same"], ids=lambda t: ascii(t)[:40])
def test_any_other_text_is_kept_exactly_and_not_marked(text):
    out = bf.conform({"campaign": {"name": text}, "form": {"fields": {"ad_0_tbody1": text}}}, frozenset({"land.example"}))
    assert (out["campaign"]["name"], out["form"]["fields"]["ad_0_tbody1"]) == (text, text)
    assert out["altered_fields"] == [] == out["omitted_fields"]


def test_the_campaigns_own_site_is_a_link_whatever_its_ending():
    assert bf.cut_links("go land.gold/lp", frozenset({"land.gold"})) == "go land.gold"
    assert bf.cut_links("go land.gold/lp") == "go land.gold/lp"


def test_file_paths_become_names_and_landings_become_sites():
    for case in EXAMPLES["files"]:
        assert bf.clean_file(case["in"]) == case["out"]
    for case in EXAMPLES["domains"]:
        assert bf.clean_domain(case["in"]) == case["out"]


def test_card_fields_outside_the_list_are_left_out_and_named():
    known, unknown = EXAMPLES["form_fields"]["known"], EXAMPLES["form_fields"]["unknown"]
    out = bf.conform({"form": {"fields": dict.fromkeys(known + unknown, "v")}, "proxy": "10.0.0.1:80", "campaign": {"token": "t"}})
    assert out["form"]["fields"] == dict.fromkeys(known, "v")
    assert sorted(out["omitted_fields"]) == sorted(["proxy", "campaign.token", *(f"form.fields.{f}" for f in unknown)])
    assert "proxy" not in out and out["campaign"] == {}


def test_every_field_the_builder_posts_is_in_the_list():
    """Поле карточки, забытое в списке, молча обеднило бы запись."""
    import re

    html = (ROOT / "src/web/templates/report.html").read_text("utf-8")
    posted = {re.sub(r"' \+ \w+ \+ '", "0", n) for n in re.findall(r"""name="camp_' \+ \w+ \+ '_([^"]+)\"""", html)}
    posted = {n for n in posted if re.fullmatch(r"[a-z]\w+", n)}
    assert len(posted) > 8
    skipped = {n for n in posted if not re.fullmatch(bf.FIELDS["form"]["fields"]["$keys"], n)}
    assert skipped <= {"builder_id", "builder_card", "tracking_link"}, skipped


def test_a_target_cpa_record_keeps_the_strategy_and_the_chosen_amount(queue, tmp_path):
    draft = _two_sets(tmp_path)
    draft.bid_strategy, draft.target_cpa = "COST_CAP", "20.35"
    assert not _publisher(FakeMeta()).publish_draft(draft)["error"]
    (rec,) = records(queue)
    # В Meta сумма уходит в наборах и в младших единицах, в записи - как выбрана, рядом с валютой бюджета.
    assert (rec["campaign"]["bid_strategy"], rec["campaign"]["target_cpa"]) == ("COST_CAP", "20.35")
    assert rec["campaign"]["budget"]["currency"] and [s["sent"]["bid_amount"] for s in rec["ad_sets"]] == [2035, 2035]


@pytest.mark.parametrize("posted, kept", [
    ({"bid_strategy": "LOWEST_COST_WITHOUT_CAP"}, {}), ({"bid_strategy": "COST_CAP", "target_cpa": "20"}, {"bid_strategy": "COST_CAP", "target_cpa": "20"}),
    ({"bid_strategy": ""}, {"bid_strategy": ""}), ({}, {})])
def test_the_card_keeps_every_strategy_but_the_default(posted, kept):
    form = br.forms_from_post({f"camp_0_{k}": v for k, v in {"budget": "50", **posted}.items()}, {"C": 0})["C"]
    assert {k: v for k, v in form["fields"].items() if k in ("bid_strategy", "target_cpa")} == kept and form["fields"]["budget"] == "50"


def test_a_published_record_holds_nothing_private_and_nothing_is_changed_silently(queue, tmp_path):
    draft = _two_sets(tmp_path)
    draft.ad_sets[0].ads[0].ad_body = "Write to help@broker.com or " + LINK
    pub = _publisher(FakeMeta())
    pub.builder_forms = {"MX Leads 1": {"fields": {"proxy_user": "bob", "targeting": "Day trading, Swing trading",
                                                   "ad_0_creative_file": "/home/me/pictures/1.png"}, "hints": ["see " + LINK]}}
    assert pub.publish_draft(draft)["publishable"]
    (rec,) = records(queue)
    text = json.dumps(rec, ensure_ascii=False)
    assert [w for w in ("secretsub", "zzz999", "abc123", "bob", "pictures", tmp_path.name, "/lp/9") if w in text] == []
    assert rec["ad_sets"][0]["ads"][0]["primary_texts"] == ["Write to help@broker.com or https://track.example"]
    assert rec["form"]["fields"] == {"targeting": "Day trading, Swing trading", "ad_0_creative_file": "1.png"}
    assert set(rec["altered_fields"]) == {"ad_sets[0].ads[0].primary_texts[0]", "form.fields.ad_0_creative_file", "form.hints[0]"}
    assert rec["omitted_fields"] == ["form.fields.proxy_user"]     # всё, что собрала публикация, в списке есть


def test_a_broken_character_does_not_lose_the_record(queue, tmp_path):
    pub = _publisher(FakeMeta())
    pub.builder_forms = {"MX Leads 1": {"fields": {"ad_0_tbody1": "Win \ud83d now"}}}
    pub.publish_draft(_draft(tmp_path, ads=1))
    (rec,) = records(queue)
    assert rec["form"]["fields"]["ad_0_tbody1"] == "Win \ufffd now"
    assert rec["altered_fields"] == ["form.fields.ad_0_tbody1"]


# -- клиент и хаб вместе ------------------------------------------------------

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _node(tmp_path, code):
    script = tmp_path / "check.mjs"
    script.write_text(code, encoding="utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
def test_the_hub_has_the_same_rules(tmp_path):
    hub = _node(tmp_path, f"""
import {{ PATTERNS, FIELDS }} from "{(ROOT / "deploy/acl-hub/src/build_fields.js").as_uri()}";
console.log(JSON.stringify({{ PATTERNS, FIELDS }}));
""")
    assert hub["PATTERNS"] == {name: getattr(bf, name) for name in hub["PATTERNS"]}
    assert {"LINK", "SITE", "TAIL", "ZONES"} <= set(hub["PATTERNS"])
    assert hub["FIELDS"] == bf.FIELDS


@needs_node
def test_the_real_hub_stores_what_the_client_sends_letter_for_letter(queue, tmp_path):
    """Обе стороны вместе: настоящий обработчик хаба на записях этой программы."""
    texts = ["¿Quieres operar con oro? ¡Únete ya! 50/50 – año: 10@noche", "تداول الذهب 24/7، ابدأ الآن! ذهب/فضة", "今すぐ始めよう！金/銀のシグナル。無料：100%",
             "Торгуй золотом/серебром: 10@ночь, пиши help@broker.com", "Win 😀👨‍👩‍👧\nSilver/gold signals"]
    dirty = [c["in"] for c in EXAMPLES["links"]]
    draft = _two_sets(tmp_path)
    draft.ad_sets[0].ads[0].ad_body = " ".join(dirty)
    pub = _publisher(FakeMeta())
    pub.builder_forms = {"MX Leads 1": {"fields": {f"ad_{i}_tbody1": v for i, v in enumerate(texts + dirty)}, "hints": texts}}
    pub.publish_draft(draft)
    (rec,) = records(queue)
    body = tmp_path / "record.json"
    body.write_bytes(br._bytes(rec))
    hub = (ROOT / "deploy" / "acl-hub").as_uri()
    status, answer, back = _node(tmp_path, f"""
import {{ readFileSync }} from "node:fs";
import {{ FakeD1 }} from "{hub}/test/fake-d1.js";
import {{ makeUserKey }} from "{hub}/src/users.js";
import worker from "{hub}/src/index.js";
const env = {{ DB: new FakeD1().applyMigrations(new URL("{hub}/migrations/")), USER_KEY_SECRET: "s".repeat(32) }};
await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES ('{ME}', 'buyer', 'x')").run();
const {{ key }} = await makeUserKey(env, "{ME}", Math.floor(Date.now() / 1000));
const headers = {{ Authorization: `Bearer ${{key}}` }};
const sent = await worker.fetch(new Request("https://hub/v1/builds", {{ method: "POST", headers,
  body: readFileSync({json.dumps(str(body))}) }}), env);
const answer = await sent.json();
const got = await worker.fetch(new Request("https://hub/v1/builds/{rec['build_id']}", {{ headers }}), env);
console.log(JSON.stringify([sent.status, answer, await got.json()]));
""")
    assert (status, answer) == (200, {"ok": True, "stored": True})
    assert back["build"] == rec
    assert back["build"]["form"]["hints"] == texts
    assert [back["build"]["form"]["fields"][f"ad_{i}_tbody1"] for i in range(len(texts))] == texts


# -- карточка билдера ---------------------------------------------------------

def test_posted_cards_go_to_the_final_campaign_names():
    from src.web import app as web

    form = {"country": "Mexico", "account_label": "Test", "camp_count": "2", "tracking_link": LINK, "builder_buyer": "Me"}
    for i in range(2):
        form.update({f"camp_{i}_name": "Twin", f"camp_{i}_asset": "NVDA", f"camp_{i}_budget": str(20 + i),
                     f"camp_{i}_targeting": "T1", f"camp_{i}_ad_count": "1", f"camp_{i}_ad_0_creative_file": "1.png",
                     f"camp_{i}_ad_0_copy": "Text1", f"camp_{i}_builder_id": f"id{i}"})
    form["camp_1_builder_card"] = json.dumps({"shown": {"targeting": "T1 code"}, "hints": ["h"], "name_override": "Twin"})
    names = [s["name"] for s in web._parse_build_upload_form(form)[2]]
    cards = web._builder_forms(form)
    assert list(cards) == names and len(set(names)) == 2
    assert [c["fields"]["budget"] for c in cards.values()] == ["20", "21"]
    second = cards[names[1]]
    assert second["shown"] == {"targeting": "T1 code"} and second["hint"] == "h" and second["ads"] == 1
    assert second["fields"]["name_override"] == "Twin" and second["fields"]["ad_0_copy"] == "Text1"
    assert not {"builder_id", "builder_card"} & set(second["fields"]) and LINK not in json.dumps(cards)


def test_the_card_reaches_the_publisher_through_the_job(monkeypatch):
    from src.web import publish_jobs as pj

    seen = {}
    monkeypatch.setattr(pj, "require_graph_creation", lambda: None)
    monkeypatch.setattr(pj, "_refuse_held_account", lambda _a: None)
    monkeypatch.setattr(pj, "create_job", lambda *a, **k: "j3532")
    monkeypatch.setattr(pj, "use_rpa_publish", lambda: True)
    monkeypatch.setattr(pj, "_run_job", lambda *a, **k: seen.update(k))
    pj.start_job("Test", "MX", [{"name": "C"}], frozen_drafts=[], builder_forms={"C": {"fields": {}}})
    for t in __import__("threading").enumerate():
        if t.name.startswith("publish-j3532"):
            t.join(5)
    pj._job_ended.pop("j3532", None)
    assert seen["builder_forms"] == {"C": {"fields": {}}}
