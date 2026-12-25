"""ACL-3532: сохранённая карточка наполняет пустую карточку билдера целиком (настоящая страница, без сети)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_drawer_review_browser import browser, ui, add  # noqa: E402,F401

from src.web import build_fields as bf, build_records as br  # noqa: E402

FILL = """() => {
  window.ACL_FB_BACKEND = 'api';
  const slot = document.querySelector('.cb-slot'); cbEditors.select(slot); cbAddAdset(slot);
  const put = (suffix, value) => { const el = slot.querySelector('[name$="_' + suffix + '"]'); el.value = value; };
  put('budget_type', 'lifetime'); put('schedule', '[{"days":[1,2],"start_minute":540,"end_minute":1020}]');
  put('schedule_hand', '1'); slot.querySelector('.cb-sched-on').checked = true; put('end_time', '2027-01-20T10:00');
  put('budget', '150'); put('asset', 'NVDA');
  put('ad_0_text_mode', 'typed'); put('ad_0_tbody1', 'Typed body'); put('ad_0_thead1', 'Typed headline');
  put('ad_0_tdesc1', 'Typed description'); put('ad_0_tname', 'Own ad name');
  slot.querySelector('.cb-name-override').value = 'Own name';
  slot.querySelectorAll('.cb-targeting-hint').forEach((h, i) => h.textContent = 'Hint ' + i);
  const wrap = slot.querySelector('.cb-targeting-search').closest('.cb-sel-wrap');
  wrap.querySelector('[name]').value = 'Forex, Trading'; wrap.querySelector('.cb-sel-text').value = 'T1';
  cbApplyTextMode(slot.querySelector('.cb-ad-row')); cbLifetime.sync(slot); cbUpdateName(slot);
}"""
POST = """() => {
  const form = document.querySelector('.cb-slot').closest('form');
  return Array.from(cbFormDataSkipping(form, {}, new FormData(form)).body.entries()).filter(e => typeof e[1] === 'string');
}"""


def test_saved_card_refills_an_empty_one(ui):  # noqa: F811
    page, _ = ui
    add(page, count=2)
    page.evaluate(FILL)
    _refilled(page)


def test_saved_target_cpa_card_refills_an_empty_one(ui):  # noqa: F811
    page, _ = ui
    add(page, count=2)
    page.evaluate(FILL)
    page.evaluate("""() => { const slot = document.querySelector('.cb-slot');
      slot.querySelector('[name$="_bid_strategy"]').value = 'COST_CAP'; cbBidStrategy.sync(slot);
      slot.querySelector('[name$="_target_cpa"]').value = '20.5'; }""")
    after = _refilled(page)
    assert (after["fields"]["bid_strategy"], after["fields"]["target_cpa"]) == ("COST_CAP", "20.5")


def _refilled(page):
    before = page.evaluate("() => cbKeep.readSlot(document.querySelectorAll('.cb-slot')[0])")
    posted = dict(page.evaluate(POST))
    record = bf.conform({"form": br.forms_from_post(posted, {"C": 0})["C"]})
    assert record["omitted_fields"] == [] == record["altered_fields"]     # всё, что шлёт карточка, в списке полей
    card = record["form"]
    after = page.evaluate("""(card) => { const slot = document.querySelectorAll('.cb-slot')[1];
      cbKeep.writeSlot(slot, card); return cbKeep.readSlot(slot); }""", card)
    assert before["fields"]["ad_0_tbody1"] == "Typed body" and before["fields"]["adset_count"] == "2"
    # Поле файла карточка всегда подписывает самим выбранным файлом (writeSlot), стенд `add` его не подписал.
    before["shown"]["ad_0_creative_file"] = before["fields"]["ad_0_creative_file"]
    assert after["shown"] == before["shown"] and after["hints"] == before["hints"] and after["ads"] == before["ads"]
    lost = {k: (v, after["fields"].get(k)) for k, v in before["fields"].items() if after["fields"].get(k) != v}
    assert not lost, lost
    return after
