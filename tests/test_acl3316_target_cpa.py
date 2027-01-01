"""Target CPA: form -> plan -> paused creation -> verified readback, no live Meta."""
import copy
import json
import shutil
import subprocess
from pathlib import Path
import pytest
from src.fb_ads_rpa.bid_strategy import parse_bid, cpa_minor, HIGHEST_VOLUME, TARGET_CPA
from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
from src.fb_api import creator as cr, write_policy as wp
from tests.test_acl1761_api_create import FakeMeta, _draft, _run, ACT
from tests.test_acl1443_lifetime_budget import _fields


@pytest.mark.parametrize("amount", [None, "", "0", "-1", "NaN", "Infinity", True, "1e9999"])
def test_invalid_target_is_refused(amount):
    with pytest.raises(ValueError, match="Target CPA"):
        parse_bid(TARGET_CPA, amount)


def test_auto_ignores_stale_amount_and_rejects_wrong_strategy():
    assert parse_bid(None, "20") == (HIGHEST_VOLUME, "")
    with pytest.raises(ValueError, match="Bid strategy"):
        parse_bid("TARGET_COST", "20")


def test_currency_precision_is_exact():
    assert cpa_minor("20.35", "USD", cr.ZERO_DECIMAL) == 2035
    assert cpa_minor("20", "JPY", cr.ZERO_DECIMAL) == 20
    for amount, currency in [("0.001", "USD"), ("1.5", "JPY"), ("20", "")]:
        with pytest.raises(ValueError):
            cpa_minor(amount, currency, cr.ZERO_DECIMAL)


def test_form_draft_preview_and_old_forms():
    from src.web.app import _parse_build_upload_form
    country, account, slots = _parse_build_upload_form(_fields(camp_0_bid_strategy=TARGET_CPA, camp_0_target_cpa="20.50"))
    [draft] = slots_to_campaign_drafts(slots, account_label=account, country=country)
    assert not draft.errors
    assert (draft.bid_strategy, draft.target_cpa) == (TARGET_CPA, "20.5")
    assert draft.to_preview_dict()["Target CPA"] == "20.5"
    old = _parse_build_upload_form(_fields())[2]
    auto = _parse_build_upload_form(_fields(camp_0_bid_strategy=HIGHEST_VOLUME, camp_0_target_cpa="20"))[2]
    assert old == auto and "target_cpa" not in auto[0]
    slots.append(dict(slots[0], target_cpa="21"))
    [bad] = slots_to_campaign_drafts(slots, account_label=account, country=country)
    assert any("different Bid strategy" in e for e in bad.errors)


def test_create_every_adset_with_target_and_verify_repeat(tmp_path):
    draft = _draft(tmp_path, ads=1)
    draft.bid_strategy, draft.target_cpa = TARGET_CPA, "20.35"
    other = copy.deepcopy(draft.ad_sets[0]); other.name = "Second set"
    draft.ad_sets.append(other)
    meta = FakeMeta()
    out, _ = _run(meta, draft)
    assert not out.error, out.error
    assert out.readback["ok"]
    campaign = next(v for v in meta.objects.values() if v["_kind"] == "campaign")
    assert campaign["bid_strategy"] == TARGET_CPA and campaign["status"] == "PAUSED"
    sets = [p for path, p in meta.posts if path.endswith("/adsets")]
    assert len(sets) == 2 and all(p["bid_amount"] == 2035 for p in sets)
    before = len(meta.posts)
    again, _ = _run(meta, draft)
    assert not again.error and again.readback["ok"]
    assert len(meta.posts) == before


def test_readback_rejects_a_different_target(tmp_path):
    draft = _draft(tmp_path, ads=1)
    draft.bid_strategy, draft.target_cpa = TARGET_CPA, "20"
    meta = FakeMeta()
    meta.mutate_on_read[("adset", "bid_amount")] = "1999"
    out, _ = _run(meta, draft)
    assert not out.readback["ok"]
    assert [(m["field"], m["expected"], m["actual"]) for m in out.mismatches] == [("bid_amount", 2000, 1999)]


def test_policy_accepts_only_valid_minor_amounts():
    for bad in [0, -1, True, 20.5, "nan"]:
        with pytest.raises(wp.WriteRefused, match="bid_amount"):
            wp.check(ACT, "POST", f"/{ACT}/adsets", {"status": "PAUSED", "bid_amount": bad})
    assert wp.check(ACT, "POST", f"/{ACT}/adsets", {"status": "PAUSED", "bid_amount": 2000}) == "adsets"


def test_invalid_plan_does_not_write(tmp_path):
    draft = _draft(tmp_path, ads=1)
    draft.bid_strategy, draft.target_cpa = TARGET_CPA, "nan"
    meta = FakeMeta()
    with pytest.raises(cr.PlanError, match="Target CPA"):
        _run(meta, draft)
    assert not meta.posts


def test_precision_is_not_rounded_by_decimal_context():
    with pytest.raises(ValueError, match="decimal"):
        cpa_minor("20.000000000000000000000000000001", "USD", cr.ZERO_DECIMAL)
    with pytest.raises(ValueError):
        parse_bid(TARGET_CPA, "1e-9999999")


def test_preview_and_rpa_refusal(tmp_path, monkeypatch):
    from src.fb_ads_rpa.preview import preview_campaign_drafts
    from src.web.app import _api_only_fields_refusal
    from src.fb_ads_rpa.rpa_publisher import RpaPublisher
    draft = _draft(tmp_path, ads=1)
    draft.bid_strategy, draft.target_cpa = TARGET_CPA, "20"
    assert preview_campaign_drafts([draft])[0]["Target CPA"] == "20 in account currency / lead"
    monkeypatch.setenv("ACL_FB_BACKEND", "rpa")
    assert _api_only_fields_refusal([{"bid_strategy": TARGET_CPA, "target_cpa": "20"}]).status_code == 409
    with pytest.raises(ValueError, match="API backend"):
        RpaPublisher.__new__(RpaPublisher).build_drafts([{"bid_strategy": TARGET_CPA}], account_label="Test", country="MX")


def test_api_preview_route_accepts_target_with_legacy_backend_unset(monkeypatch):
    from fastapi.testclient import TestClient
    from src.web.app import app
    from src.fb_ads_rpa import rpa_publisher
    from src.web import publish_api
    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    monkeypatch.delenv("FB_PUBLISH_BACKEND", raising=False)
    monkeypatch.setattr(rpa_publisher, "enrich_campaign_drafts", lambda drafts, **kw: drafts)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: slots_to_campaign_drafts(slots, **kw))
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
        response = client.post("/preview-publish", data=dict(_fields(camp_0_bid_strategy=TARGET_CPA, camp_0_target_cpa="20")))
    assert response.status_code == 200, response.text
    assert response.json()["plan"][0]["Target CPA"] == "20 in account currency / lead"


def test_published_card_and_plan_keep_the_bid_for_reuse(tmp_path):
    """ACL-3316 + ACL-3532: the saved build record must be able to fill the Builder again."""
    from types import SimpleNamespace
    from src.acl_event_log.events import spec_payload
    from src.web import build_fields as bf, build_records as br

    posted = {"camp_0_bid_strategy": TARGET_CPA, "camp_0_target_cpa": "20.5"}
    form = br.forms_from_post(posted, {"X": 0})["X"]
    out = bf.conform({"form": form})
    assert out["form"]["fields"] == {"bid_strategy": TARGET_CPA, "target_cpa": "20.5"}
    assert not out["omitted_fields"]

    draft = _draft(tmp_path, ads=1)
    draft.bid_strategy, draft.target_cpa = TARGET_CPA, "20.5"
    spec = spec_payload(cr.plan_from_draft(draft), SimpleNamespace(currency="USD"))
    assert (spec["bid_strategy"], spec["target_cpa"]) == (TARGET_CPA, "20.5")


@pytest.mark.parametrize("restored", [True, False])
def test_reuse_of_a_build_without_a_saved_card_keeps_target_cpa(restored):
    from types import SimpleNamespace
    from src.web import best_builds as best

    data = ({"spec": {"bid_strategy": TARGET_CPA, "target_cpa": "20.5", "daily_budget": 50}} if restored
            else {"campaign": {"bid_strategy": TARGET_CPA, "target_cpa": "20.5",
                               "budget": {"type": "daily", "amount": 50}}})
    adset = SimpleNamespace(data={}, ads=[], name="x")
    launch = SimpleNamespace(data=data, restored=restored, adsets=[adset], name="x")
    form, missing = best._composed(launch, "Asset")
    assert (form["fields"]["bid_strategy"], form["fields"]["target_cpa"]) == (TARGET_CPA, "20.5")
    assert "target_cpa" not in missing


@pytest.mark.parametrize("currency,amounts,expected", [
    ("USD", ["2050", "2050"], "20.5"), ("JPY", ["2050"], "2050"),
    ("USD", ["2050", "3000"], ""), ("", ["2050"], ""), ("USD", [None], ""),
])
def test_reuse_of_a_collected_campaign_reads_meta_minor_units(currency, amounts, expected):
    from types import SimpleNamespace
    from src.web import best_builds as best

    data = {"campaign": {"bid_strategy": TARGET_CPA, "target_cpa": amounts[0],
                         "budget": {"type": "daily", "amount": 50, "currency": currency}}}
    adsets = [SimpleNamespace(data={"sent": {"bid_amount": a}}, ads=[], name="x") for a in amounts]
    launch = SimpleNamespace(data=data, restored=False, collected=True, adsets=adsets, name="x")
    form, missing = best._composed(launch, "Asset")
    assert form["fields"]["target_cpa"] == expected
    assert ("target_cpa" in missing) is (expected == "")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("currency,amounts,expected", [
    ("USD", [500], "5"), ("CLP", [5000], "5000"), ("USD", [500, 700], ""),
    ("USD", [None], ""), ("USD", [0], ""), ("", [500], ""),
])
def test_collected_bid_passes_the_hub_filter_and_fills_target_cpa(tmp_path, currency, amounts, expected):
    """ACL-3691: настоящий отбор полей хаба (`pick` с `RECORD`), затем карточка билдера."""
    from src.web import best_builds as best, build_fields as bf

    record = bf.conform({
        "source": "meta", "published_at": "2026-12-01T10:00:00Z",
        "campaign": {"id": "1", "name": "x", "bid_strategy": TARGET_CPA,
                     "budget": {"type": "daily", "amount": 50, "currency": currency}},
        "ad_sets": [{"name": "x", "sent": {"bid_amount": a, "optimization_goal": "OFFSITE_CONVERSIONS"},
                     "ads": [{"name": "a"}]} for a in amounts],
    })
    hub = (Path(__file__).resolve().parents[1] / "deploy/acl-hub/src/build_history.js").as_uri()
    (tmp_path / "pick.mjs").write_text(
        f'import {{ pick, RECORD }} from "{hub}";\nimport {{ readFileSync }} from "node:fs";\n'
        'console.log(JSON.stringify(pick(JSON.parse(readFileSync(process.argv[2], "utf8")), RECORD)));', "utf-8")
    (tmp_path / "in.json").write_text(json.dumps(record), "utf-8")
    done = subprocess.run(["node", str(tmp_path / "pick.mjs"), str(tmp_path / "in.json")],
                          capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    kept = json.loads(done.stdout)
    assert [s["sent"] for s in kept["ad_sets"]] == [{"bid_amount": a} for a in amounts]
    form, missing = best._composed(best.from_record("x", kept), "Asset")
    assert form["fields"]["target_cpa"] == expected
    assert ("target_cpa" in missing) is (expected == "")
