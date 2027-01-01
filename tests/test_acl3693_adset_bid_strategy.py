"""ACL-3693: стратегия ставки кампании с бюджетом на ad set берётся из ad set. Meta выдуманная."""
import pytest

from src.analysis_agent import best_builds as bb
from src.web import best_builds as web_bb
from src.web import meta_compositions as mc
from tests.test_acl3559_meta_compositions import ACT, Meta, local, records, run  # noqa: F401

CAP, AUTO = "COST_CAP", "LOWEST_COST_WITHOUT_CAP"


class AdSetMeta(Meta):
    """Бюджет и стратегия на ad set; `own` - стратегия самой кампании."""

    def __init__(self, strategies=(CAP, CAP), own="", returned=None):
        super().__init__()
        self.strategies, self.own, self.returned = strategies, own, returned

    def campaign(self, i):
        out = {k: v for k, v in super().campaign(i).items() if k not in ("daily_budget", "bid_strategy")}
        return {**out, "bid_strategy": self.own} if self.own else out

    def _sets(self, i):
        first = super().adset(i)
        return [{**first, "id": f"{k}{first['id']}" if k else first["id"], "daily_budget": "1000", "bid_amount": 500,
                 **({"bid_strategy": s} if s else {})} for k, s in enumerate(self.strategies)]

    def get_all(self, path, params=None, *, max_pages=5):
        if path.endswith("/adsets"):
            self.calls += 1
            return self._sets(0)[:self.returned]
        return super().get_all(path, params, max_pages=max_pages)

    def snapshot(self, **kw):
        snap = super().snapshot(**kw)
        when = snap.adsets[0]["updated_time"]
        snap.adsets = [{"id": s["id"], "campaign_id": s["campaign_id"], "updated_time": when,
                        "bid_strategy": s.get("bid_strategy", "")} for s in self._sets(0)]
        snap.campaigns[0]["bid_strategy"] = self.own
        return snap


def composed(record):
    launch = web_bb.from_record("Ann", record)
    return (launch, *web_bb.form_of(launch, "NVDA", None))


def test_one_strategy_on_all_ad_sets_opens_with_target_cpa_and_groups_by_it(local):  # noqa: F811
    run(AdSetMeta())
    (rec,) = records(local)
    assert rec["campaign"]["bid_strategy"] == CAP and rec["campaign"]["budget"]["amount"] is None
    launch, form, missing = composed(rec)
    assert (form["fields"]["bid_strategy"], form["fields"]["target_cpa"]) == (CAP, "5")
    assert "target_cpa" not in missing
    assert bb._bidding(launch) == (CAP,)  # noqa: SLF001


@pytest.mark.parametrize("strategies,returned", [
    ((CAP, AUTO), None), ((CAP, ""), None), ((AUTO, ""), None), (("", ""), None),
    ((CAP, CAP), 1),                                        # второй ad set Meta не вернула
])
def test_mixed_missing_or_partly_read_strategies_stay_unknown_and_marked(local, strategies, returned):  # noqa: F811
    run(AdSetMeta(strategies, returned=returned))
    (rec,) = records(local)
    assert rec["campaign"]["bid_strategy"] == "" and "bid_strategy" in rec["missing_fields"]
    launch, form, missing = composed(rec)
    assert "bid_strategy" not in form["fields"] and "bid_strategy" in missing and bb._bidding(launch) == ()  # noqa: SLF001


@pytest.mark.parametrize("strategies,own", [((CAP, CAP), AUTO), ((AUTO, AUTO), "")])
def test_highest_volume_and_an_own_strategy_keep_the_signature(local, strategies, own):  # noqa: F811
    meta = AdSetMeta(strategies, own=own)
    snap = meta.snapshot()
    before = mc.signatures(snap)
    for row in (*snap.campaigns, *snap.adsets):
        row.pop("bid_strategy")
    assert mc.signatures(snap) == before
    run(meta)
    (rec,) = records(local)
    assert rec["campaign"]["bid_strategy"] == AUTO


def test_a_campaign_read_before_is_read_once_more_and_replaced(local):  # noqa: F811
    meta = AdSetMeta()
    old = meta.snapshot()
    for row in (*old.campaigns, *old.adsets):
        row.pop("bid_strategy")                             # подпись, какой она была до ACL-3693
    run(meta, old)
    (first,) = records(local)
    assert mc.to_read(ACT, meta.snapshot()) == ["1000"]
    run(meta)
    (second,) = records(local)                              # ждавшая запись той же кампании заменена
    assert second["build_id"] != first["build_id"] and second["campaign"]["id"] == first["campaign"]["id"]
    assert mc.to_read(ACT, meta.snapshot()) == []
