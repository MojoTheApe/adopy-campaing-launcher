"""ACL-1761: поиск своего креатива без `filtering` по имени (живой 5414, job 2fb409d1).

Meta ответил на `/act_X/adcreatives?filtering=[name CONTAIN …]` ошибкой #100.
Креатив ищется постраничным списком кабинета (не больше
`CREATIVE_LOOKUP_PAGES` страниц) по точному имени и нашей метке; повторный
запуск после такого стопа берёт готовые кампанию и группу и доделывает
креативы и объявления. Поддельная Meta здесь, как живая, отказывает фильтру.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from tests.test_acl1761_api_create import FakeMeta, _draft, _run  # noqa: E402


# ── живой 5414 (job 2fb409d1): /adcreatives не принимает filtering по name ──

def test_creatives_are_never_looked_up_with_a_name_filter(tmp_path):
    meta = FakeMeta()
    out, _ = _run(meta, _draft(tmp_path, video=True, ads=3))
    assert out.error == "" and out.readback["ok"] is True
    creative_gets = [q for p, q in meta.gets if p.endswith("/adcreatives")]
    assert creative_gets and all("filtering" not in q for q in creative_gets)
    assert len(creative_gets) == 1                       # список кабинета — раз на кампанию


def test_a_rerun_right_after_an_unresolved_creative_goes_ahead(tmp_path):
    """Owner decision 17.11: no 15-minute refusal. The rerun reads back; nothing found -> the creative is written again."""
    meta = FakeMeta()
    meta.fail_next["adcreatives"] = "unsent_stuck"
    first, _ = _run(meta, _draft(tmp_path, ads=2))
    assert first.stop_kind == "unknown"
    second, client = _run(meta, _draft(tmp_path, ads=2))
    assert second.error == "" and len(second.ad_ids) == 2
    assert client.writes > 0


def test_a_creative_left_without_its_ad_is_reused_not_duplicated(tmp_path):
    meta = FakeMeta()
    meta.fail_next["ads"] = "unsent_stuck"
    first, _ = _run(meta, _draft(tmp_path, ads=1))
    assert first.stop_kind == "unknown"
    second, _ = _run(meta, _draft(tmp_path, ads=1))
    assert second.error == "" and second.readback["ok"] is True
    kinds = [o["_kind"] for o in meta.objects.values()]
    assert kinds.count("creative") == 1 and kinds.count("ad") == 1
    assert any("creative found from a previous run" in s for s in second.steps)


def test_creative_lookup_reads_at_most_the_page_cap_and_publish_goes_on(tmp_path):
    """ACL-3129 (owner 2026-12-09): a large account is read only up to the cap, and that never stops Publish."""
    meta = FakeMeta()
    for i in range(500):
        meta._new("creative", name=f"someone else's {i}")
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and out.stop_kind != "creative_unknown", out.error
    assert len([p for p, _ in meta.posts if p.endswith("/adcreatives")]) == 1
    assert len([p for p, _ in meta.gets if p.endswith("/adcreatives")]) == cr.CREATIVE_LOOKUP_PAGES


def test_same_name_with_unreadable_content_is_not_a_candidate_and_is_never_adopted(tmp_path):
    meta = FakeMeta()
    d = _draft(tmp_path, ads=1)
    plan = cr.plan_from_draft(d)
    ad = plan.ad_sets[0].ads[0]
    foreign = meta._new("creative", name=f"{ad.name} #{ad.index} [{plan.label}]",
                        object_story_spec={"page_id": "1"})
    out, _ = _run(meta, d)
    # ACL-2271: a partly returned earlier creative is skipped; the ad gets its own verified creative.
    assert out.stop_kind != "creative_unknown"
    assert foreign not in out.creative_ids
    assert len([o for o in meta.objects.values() if o["_kind"] == "creative"]) >= 2


def test_an_unknown_creative_write_re_reads_the_list_not_the_cache(tmp_path):
    meta = FakeMeta()
    meta.fail_next["adcreatives"] = "lost"               # создан, ответ потерян
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "" and out.readback["ok"] is True
    gets = [p for p, _ in meta.gets if p.endswith("/adcreatives")]
    assert len(gets) == 2                                 # до записи и после неё — заново
    assert len([o for o in meta.objects.values() if o["_kind"] == "creative"]) == 1
    assert any("reconciled" in s for s in out.steps)
