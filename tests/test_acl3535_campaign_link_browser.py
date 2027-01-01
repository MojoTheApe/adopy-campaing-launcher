"""ACL-3535: своя ссылка кампании (`camp_N_tracking_link`): пусто - ссылка аккаунта, как раньше."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from test_acl2456_copy_to_accounts import _open_dialog, _seed, page  # noqa: E402,F401
from src.fb_api import preflight_rules  # noqa: E402
from test_builder_archive_browser import add, archive_first, browser, profiles  # noqa: E402,F401

OWN = "https://own.example/lp?adset_id={{adset.id}}&ad_id={{ad.id}}"
SRC = """(() => Array.from(document.querySelectorAll('form.open-account-form')).find(x =>
  x.querySelector('[name="account_label"]').value === 'Src'))()"""


def _slots(form: dict):
    from src.web.app import _parse_build_upload_form

    return _parse_build_upload_form(form)[2]


def _form(**extra) -> dict:
    return {"country": "Mexico", "account_label": "Src", "tracking_link": "https://acc.example/lp", "camp_count": "2",
            "camp_0_name": "A", "camp_0_budget": "50", "camp_1_name": "B", "camp_1_budget": "50", **extra}


def test_the_server_takes_the_campaigns_link_and_the_accounts_one_without_it():
    slots = _slots(_form(camp_1_tracking_link=" " + OWN + " "))
    assert [(s["tracking_link"], s["tracking_link_provided"]) for s in slots] == [("https://acc.example/lp", True), (OWN, True)]
    bare = _form(camp_0_tracking_link=OWN)
    del bare["tracking_link"]
    assert [(s["tracking_link"], s["tracking_link_provided"]) for s in _slots(bare)] == [(OWN, True), ("", False)]


def test_the_plan_the_review_and_the_shared_event_use_the_campaigns_link():
    from src.acl_event_log import events
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts

    slots = _slots(_form(camp_0_tracking_link=OWN))
    drafts = slots_to_campaign_drafts(slots, account_label="Src", country="Mexico", activate=False)
    assert [d.link for d in drafts] == [OWN, "https://acc.example/lp"]
    assert "own.example/lp" not in repr(events.link_fingerprint(OWN)), "the shared event keeps no path of the link"


def test_a_card_without_its_own_link_has_no_such_field(page):  # noqa: F811
    _seed(page)
    got = page.evaluate(f"""() => {{ const f = {SRC}, s = f.querySelector('.cb-slot');
      return {{ keys: Array.from(new FormData(f).keys()), fields: Object.keys(cbKeep.readSlot(s).fields), value: cbCampLink.value(s) }}; }}""")
    assert not [k for k in got["keys"] if k.endswith("_tracking_link")] and "tracking_link" not in got["fields"]
    assert got["value"] == "https://src.example/lp"


def test_checks_warnings_and_highlighting_follow_the_campaigns_link(page):  # noqa: F811
    _seed(page)
    page.evaluate("r => { window.CB_PREFLIGHT_RULES = r; }", preflight_rules.load_json())
    page.evaluate(f"cbTree.open({SRC}.querySelector('.cb-slot').dataset.cbdId)")
    got = page.evaluate(f"""(own) => {{
      const f = {SRC}, s = f.querySelector('.cb-slot'), acc = f.querySelector('[name="tracking_link"]');
      const line = (r) => cbTree.auditLines(s).filter(x => x.rule === r).map(x => x.status)[0];
      acc.value = 'http://plain'; const out = {{ before: line('link_https') }};
      cbCampLink.set(s, own); s.dispatchEvent(new Event('input', {{ bubbles: true }}));
      out.after = line('link_https'); out.track = line('link_tracking'); out.warn = cbTrackingWarning(f);
      cbCampLink.set(s, 'http://bad');
      out.bad = line('link_https'); cbMarkFields(s, ['Tracking link is wrong']);
      out.own = cbCampLink.input(s).classList.contains('cb-field-error'); out.acc = acc.classList.contains('cb-field-error');
      return out; }}""", OWN)
    assert got == {"before": "error", "after": "ok", "track": "ok", "warn": None, "bad": "error", "own": True, "acc": False}


def test_duplicate_keeps_the_link_and_another_account_does_not_get_it(page):  # noqa: F811
    _seed(page)
    page.evaluate(f"cbCampLink.set({SRC}.querySelector('.cb-slot'), '{OWN}')")
    page.evaluate(f"cbDuplicateSlot({SRC}.querySelector('.cb-slot'))")
    links = "Array.from(%s.querySelectorAll('.cb-slot')).map(s => cbCampLink.own(s))"
    assert page.evaluate(links % SRC) == [OWN, OWN]
    assert page.evaluate(f"Array.from(new FormData({SRC}).keys()).filter(k => /_tracking_link$/.test(k))") == [
        "camp_0_tracking_link", "camp_1_tracking_link"]
    _open_dialog(page)
    page.locator(".cbcp-row", has_text="UsdTwo").locator("input[type=checkbox]").check()
    page.locator(".cbcp-btns button", has_text="Copy").click()
    other = SRC.replace("'Src'", "'UsdTwo'")
    assert page.evaluate(links % other) == [""]
    assert page.evaluate(f"cbCampLink.value({other}.querySelector('.cb-slot'))") == "https://usdtwo.example/lp"


def test_a_created_link_goes_to_the_campaign_field_the_person_is_in(page):  # noqa: F811
    _seed(page)
    page.evaluate(f"cbCampLink.set({SRC}.querySelector('.cb-slot'), '{OWN}')")
    page.evaluate(f"cbTree.open({SRC}.querySelector('.cb-slot').dataset.cbdId)")
    is_own = f"cbCampLink.markedIn({SRC}) === cbCampLink.input({SRC}.querySelector('.cb-slot'))"
    assert page.evaluate(f"cbCampLink.markedIn({SRC})") is None
    page.locator(".cb-camp-link:visible").focus()
    assert page.evaluate(is_own)
    page.evaluate(f"{SRC}.querySelector('[name=\"tracking_link\"]').dispatchEvent(new FocusEvent('focusin', {{bubbles: true}}))")
    assert page.evaluate(f"cbCampLink.markedIn({SRC})") is None


def test_the_link_lives_in_the_draft_through_reload_archive_and_restore(profiles):  # noqa: F811
    from src.web import builder_drafts as bd

    prof = profiles()
    p = prof.open()
    add(p, count=2)
    own = "Array.from(document.querySelectorAll('.cb-slot')).map(s => cbCampLink.own(s))"
    p.evaluate(f"cbCampLink.set(document.querySelector('.cb-slot'), '{OWN}'); cbKeep.save(); cbSrv.commit('keep')")
    p.wait_for_timeout(400)
    saved = [c["fields"].get("tracking_link") for f in bd.load()["keep"]["data"]["forms"].values() for c in f["campaigns"]]
    assert saved == [OWN, None], "only the campaign with its own link stores one"
    p.reload()
    p.evaluate("window.ACL_BUILDER_BUYER={name:'Alice'}; cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 2")
    assert p.evaluate(own) == [OWN, ""]
    archive_first(p)
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 1")
    p.reload()
    p.evaluate("window.ACL_BUILDER_BUYER={name:'Alice'}; cbDrawer.open()")
    p.locator(".cbd-archive summary").click()
    p.locator('[data-act="archive-restore"]').click()
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 2")
    assert sorted(p.evaluate(own)) == ["", OWN]
    # очищенное поле снова отдаёт ссылку аккаунта и в черновик не пишется
    p.evaluate("""() => { const s = Array.from(document.querySelectorAll('.cb-slot')).find(x => cbCampLink.own(x));
      cbCampLink.input(s).value = ''; window.__f = cbKeep.readSlot(s).fields; }""")
    assert p.evaluate("'tracking_link' in window.__f") is False
