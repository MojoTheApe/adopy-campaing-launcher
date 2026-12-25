"""Approved Bid strategy placement and form behavior in the real offline builder."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import _open_first, _slot, browser, page


def test_target_toggle_serialization_and_duplicate(page):
    _open_first(page)
    slot = _slot(page)
    choice = slot.locator('[name$="_bid_strategy"]')
    amount = slot.locator('[name$="_target_cpa"]')
    assert choice.is_visible() and choice.input_value() == "LOWEST_COST_WITHOUT_CAP"
    assert not amount.is_visible() and amount.is_disabled()
    choice.select_option("COST_CAP")
    assert amount.is_visible() and amount.is_enabled()
    assert amount.evaluate("e => e.required && !e.checkValidity()")
    amount.fill("20.35")
    assert amount.evaluate("e => e.checkValidity()")
    slot.evaluate("s => { const a = s.closest('form').querySelector('[name=account_label]').value; window.CB_ACCOUNT_FACTS = {[a]: {currency: 'EUR'}}; cbBidStrategy.sync(s); }")
    assert "EUR / lead" in slot.locator('[data-cpa-currency]').inner_text()
    slot.evaluate("s => { const saved = cbKeep.readSlot(s); s.querySelector('[name$=\"_target_cpa\"]').value = '99'; cbKeep.writeSlot(s, saved); }")
    assert amount.input_value() == "20.35" and amount.is_visible()
    before = slot.locator('[name$="_budget"]').bounding_box()
    after = choice.bounding_box()
    assert before["y"] < after["y"]
    slot.locator('.cb-lvl-campaign .cb-dup-slot-btn').click()
    copy = _slot(page)
    assert copy.locator('[name$="_bid_strategy"]').input_value() == "COST_CAP"
    assert copy.locator('[name$="_target_cpa"]').input_value() == "20.35"
    assert copy.locator('[name$="_target_cpa"]').is_visible()
    copy.locator('[name$="_bid_strategy"]').select_option("LOWEST_COST_WITHOUT_CAP")
    assert copy.locator('[name$="_target_cpa"]').is_disabled()
    assert copy.locator('[name$="_target_cpa"]').input_value() == ""
    assert copy.evaluate("s => !Array.from(new FormData(s.closest('form')).keys()).some(k => k === 'camp_' + s.dataset.idx + '_target_cpa')")


def test_invalid_target_is_an_audit_blocker_and_old_drafts_stay_old(page):
    _open_first(page)
    page.evaluate("window.ACL_FB_BACKEND = 'api'")
    slot = _slot(page)
    assert slot.evaluate("s => !('bid_strategy' in cbKeep.readSlot(s).fields)")
    slot.locator('[name$="_bid_strategy"]').select_option("COST_CAP")
    assert slot.evaluate("s => cbTree.auditLines(s).some(x => x.rule === 'target_cpa' && x.status === 'error')")
    slot.locator('[name$="_target_cpa"]').fill("20")
    assert slot.evaluate("s => !cbTree.auditLines(s).some(x => x.rule === 'target_cpa')")
    slot.evaluate("s => { const old = cbKeep.readSlot(s); delete old.fields.bid_strategy; delete old.fields.target_cpa; cbKeep.writeSlot(s, old); }")
    assert slot.locator('[name$="_bid_strategy"]').input_value() == "LOWEST_COST_WITHOUT_CAP"
    assert not slot.locator('[name$="_target_cpa"]').is_visible()


def test_copy_to_another_currency_empties_the_target_and_keeps_it_in_the_same_one(browser):
    import test_acl2456_copy_to_accounts as copying

    fixture = copying.page.__wrapped__(browser)
    p = next(fixture)
    try:
        copying._seed(p)
        p.evaluate("""() => { const f = Array.from(document.querySelectorAll('form.open-account-form'))
          .find(x => x.querySelector('[name="account_label"]').value === 'Src'), s = f.querySelector('.cb-slot');
          s.querySelector('[name$="_bid_strategy"]').value = 'COST_CAP'; cbBidStrategy.sync(s);
          s.querySelector('[name$="_target_cpa"]').value = '20'; cbBidStrategy.sync(s); }""")
        copying._open_dialog(p)
        for name in ("UsdTwo", "Eur"):
            p.locator(".cbcp-row", has_text=name).locator("input[type=checkbox]").check()
        p.locator(".cbcp-row", has_text="Eur").locator("input.cb-input").fill("45")
        p.locator(".cbcp-btns button", has_text="Copy").click()
        got = p.evaluate("""() => Object.fromEntries(Array.from(document.querySelectorAll('form.open-account-form')).map(f => {
          const s = f.querySelector('.cb-slot'), v = n => s.querySelector('[name$="_' + n + '"]').value;
          return [f.querySelector('[name="account_label"]').value, [v('budget'), v('bid_strategy'), v('target_cpa'),
            cbBidStrategy.lines(s, true).map(x => x.label)]]; }))""")
        assert got["Src"] == ["50", "COST_CAP", "20", []]
        assert got["UsdTwo"] == ["50", "COST_CAP", "20", []]
        assert got["Eur"] == ["45", "COST_CAP", "", ["Enter a positive Target CPA"]]
        assert "enter the Target CPA in EUR" in p.locator(".cbm-toast").inner_text()
    finally:
        fixture.close()


def test_a_target_cpa_error_does_not_mark_the_targeting_search():
    import re

    page = (Path(__file__).resolve().parents[1] / "src/web/templates/report.html").read_text(encoding="utf-8")
    rule = re.search(r"\[/(.+?)/i, '\.cb-targeting-search'", page).group(1)
    assert not re.search(rule, "Enter a positive Target CPA", re.I)
    assert re.search(rule, "Detailed targeting is missing", re.I) and re.search(rule, "Choose a target", re.I)
