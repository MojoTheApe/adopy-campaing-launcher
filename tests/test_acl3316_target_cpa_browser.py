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
