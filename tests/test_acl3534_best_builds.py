"""ACL-3534: лучшие билды страны - правила расчёта на строках, без сети и страницы."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.analysis_agent import best_builds as bb

TODAY = date(2026, 12, 24)                      # четверг; период 25.11-22.12
AUDIENCE = (frozenset({frozenset({"forex", "trading"})}), "35", "65", "", "ios", "", "", frozenset({"spanish"}))
_n = iter(range(1, 10**6))


def day(back: int) -> date:
    return TODAY - timedelta(days=back)


def launch(name="CL_NVD_1", account="UA-1", person="One", md5="aa", published=40, audience=AUDIENCE, asset="Nvidia", **kw):
    adsets = kw.pop("adsets", None) or [bb.AdSet(name, audience, [bb.Ad("2175 1 - T", md5=md5, label="2175 1|image")], {})]
    return bb.Launch(str(next(_n)), account, person, day(published), name, adsets, (asset,), **kw)


def row(back, name="CL_NVD_1", account="UA-1", ftds=0, leads=0, spend=0.0, asset="Nvidia", ad="2175 1 - T", **kw):
    return bb.Row(day(back), account, name, ad, asset, leads, ftds, spend, "USD", **kw)


def rank(launches, rows, **kw):
    return bb.rank(launches, rows, TODAY, country="CL", **kw)


def only(ranking) -> bb.Build:
    found = [b for a in ranking.assets for b in a["builds"] + a["early"]]
    assert len(found) == 1, found
    return found[0]


def test_launches_of_several_accounts_and_people_are_one_build():
    launches = [launch(), launch("CL_NVD_1 copy 2", "UA-2 Chile", "Two"), launch("CL_NVD_1", "UA-3", "One")]
    rows = [row(5, ftds=2, leads=10, spend=100), row(6, "CL_NVD_1 copy 2", "UA-2", ftds=3, leads=5, spend=50),
            row(7, "CL_NVD_1", "UA-3", leads=5, spend=30)]
    b = only(rank(launches, rows))
    assert (b.launches, b.people) == (3, ["One", "Two"])
    assert b.totals.as_dict() == {"ftds": 5, "leads": 20, "spend": 180, "cpa": 36.0, "cpl": 9.0, "cr": 25.0}
    assert b.shown.person == "Two"                       # состав запуска с наибольшим числом FTD
    assert b.adset_totals[0].ftds == 5 and b.ad_totals[0][0].ftds == 5


def test_equal_ftds_show_the_cheaper_launch():
    launches = [launch(), launch("B")]
    assert only(rank(launches, [row(5, ftds=2, leads=9, spend=100), row(5, "B", ftds=2, leads=9, spend=60)])).shown.name == "B"


def test_two_assets_other_files_or_other_audience_are_other_builds():
    other = (*AUDIENCE[:1], "45", *AUDIENCE[2:])
    launches = [launch(), launch("B", asset="Tesla"), launch("C", md5="bb"), launch("D", audience=other)]
    rows = [row(5, ftds=1, spend=1), row(5, "B", asset="Tesla", ftds=1, spend=1), row(5, "C", ftds=1, spend=1), row(5, "D", ftds=1, spend=1)]
    r = rank(launches, rows)
    assert {(a["label"], len(a["early"])) for a in r.assets} == {("Nvidia", 3), ("Tesla", 1)}
    assert len({b.id for a in r.assets for b in a["early"]}) == 4


def test_two_creatives_of_one_campaign_are_part_of_the_build_in_any_order():
    ads = lambda *md5: [bb.AdSet(n, AUDIENCE, [bb.Ad(f"{m} - T", md5=m, label=m) for m in md5], {}) for n in ("X",)]  # noqa: E731
    launches = [launch("X", adsets=ads("aa", "bb")), launch("X", "UA-2", adsets=ads("bb", "aa")), launch("X", "UA-3", adsets=ads("aa"))]
    rows = [row(d, "X", a, ftds=f, spend=1, ad="aa - T") for a in ("UA-1", "UA-2", "UA-3") for d, f in ((20, 0), (5, 1))]
    found = rank(launches, rows).assets[0]["early"]
    assert sorted(b.launches for b in found) == [1, 2]
    two = next(b for b in found if b.launches == 2)
    assert sorted((ad.name, t.ftds if t else None) for ad, t in zip(two.shown.adsets[0].ads, two.ad_totals[0])) == [("aa - T", 2), ("bb - T", None)]


def test_same_build_keeps_its_id_and_a_file_without_a_hash_joins_by_its_only_name():
    one = launch()
    old = launch("B", restored=True, adsets=[bb.AdSet("B", AUDIENCE, [bb.Ad("2175 1 - Other", label="2175 1|image")], {})])
    rows = [row(5, ftds=1, spend=1), row(5, "B", ftds=1, spend=1)]
    first = only(rank([one, old], rows))
    assert first.launches == 2
    assert only(rank([old, one], rows[::-1])).id == first.id
    # То же имя у двух разных файлов: чей он - не известно, билды врозь.
    third = launch("C", md5="cc")
    assert len(rank([one, old, third], [*rows, row(5, "C", ftds=1)]).assets[0]["early"]) == 3


@pytest.mark.parametrize("ftds, weeks, stable", [(3, 3, True), (2, 2, False), (3, 2, False), (4, 3, True)])
def test_stable_limits(ftds, weeks, stable):
    # 20.12 - воскресенье: 19.12 и 20.12 - разные недели.
    days = [4, 5, 12][:weeks]
    rows = [row(30, spend=10)] + [row(d, ftds=1) for d in days] + [row(4, ftds=ftds - weeks)]
    assert ("stable" in only(rank([launch()], rows)).groups) is stable


@pytest.mark.parametrize("began, ftds, new", [(14, 2, True), (15, 2, False), (14, 1, False), (3, 2, True)])
def test_new_limits(began, ftds, new):
    rows = [row(began, spend=10), row(2, ftds=ftds, leads=5)]
    assert ("new" in only(rank([launch(published=began)], rows)).groups) is new


def test_new_looks_before_the_period_and_at_launches_without_known_spend():
    old = [row(45, spend=5), row(5, spend=10, ftds=2)]
    assert only(rank([launch(published=45)], old)).groups == []
    pair = [launch(published=8), launch("B", published=30)]
    rows = [row(5, spend=10, ftds=2), row(5, "B", leads=1)]
    assert only(rank(pair, rows)).groups == []
    # Ранний запуск, чьи строки не различить, тоже не даёт назвать билд новым.
    unclear = [launch(published=8), launch("B", published=30), launch("B", published=30)]
    assert only(rank(unclear, [row(5, spend=10, ftds=2)])).groups == []


@pytest.mark.parametrize("leads, ftds, rest, high", [
    (30, 3, (1000, 70), True), (29, 3, (1000, 20), False), (30, 2, (1000, 5), False),
    # Страна: 10 из 130 = 7,69 %; граница 1,3 = ровно 10 %.
    (30, 3, (100, 7), True), (31, 3, (99, 7), False)])
def test_high_cr_limits(leads, ftds, rest, high):
    rows = [row(20, spend=10), row(5, ftds=ftds, leads=leads), row(5, "Unknown", leads=rest[0], ftds=rest[1])]
    r = rank([launch(published=20)], rows)
    assert ("high_cr" in only(r).groups) is high


def test_country_average_uses_every_row_of_the_country():
    r = rank([launch()], [row(5, ftds=1, leads=10), row(5, "Unknown", ftds=1, leads=30)])
    assert r.country_cr == 5.0
    assert rank([], []).country_cr is None


def test_last_two_days_and_days_before_the_period_are_not_counted():
    rows = [row(d, ftds=1, leads=1, spend=1) for d in (0, 1, 2, 29, 30)]
    r = rank([launch()], rows)
    assert (r.first, r.last) == (day(29), day(2))
    assert only(r).totals.as_dict()["ftds"] == 2
    assert rank([launch()], [row(1, ftds=5, spend=1)]).assets == []


def test_order_of_builds_assets_and_the_early_list():
    names = ["cheap", "two", "dear", "blank", "few", "tesla"]
    launches = [launch(n, md5=n, published=12 if n == "two" else 40, asset="Tesla" if n == "tesla" else "Nvidia") for n in names]
    weeks = (4, 5, 12)

    def stable(name, spend, asset="Nvidia"):
        return [row(d, name, ftds=1, leads=1, spend=spend, asset=asset) for d in weeks]

    rows = [*stable("cheap", 10), *stable("two", 100), *stable("dear", 50), *stable("tesla", 1, "Tesla"), row(4, "tesla", ftds=12, asset="Tesla"),
            *[row(d, "blank", ftds=1, leads=1) for d in weeks], row(4, "few", ftds=2, spend=1),
            *[row(38, n, spend=1) for n in names if n not in ("two", "blank")]]
    r = rank(launches, rows)
    assert [(a["label"], a["ftds"]) for a in r.assets] == [("Tesla", 15), ("Nvidia", 14)]     # не по алфавиту
    nvidia = r.assets[1]
    assert [b.shown.name for b in nvidia["builds"]] == ["two", "cheap", "dear", "blank"]      # без CPA - последним
    assert nvidia["builds"][0].groups == ["stable", "new"]
    assert [b.shown.name for b in nvidia["early"]] == ["few"]


def test_a_name_of_two_campaigns_and_unknown_go_to_no_build():
    rows = [row(5, ftds=4, spend=10), row(5, "Unknown", ftds=9), row(5, "", ftds=9)]
    assert rank([launch(), launch()], rows).assets == []                  # два запуска с одним именем в аккаунте
    assert rank([launch("Unknown"), launch("")], rows).assets == []
    assert only(rank([launch(), launch(account="UA-2")], rows)).launches == 1  # то же имя в другом аккаунте не мешает
    assert rank([launch(published=3)], rows).assets == []                 # строки старше публикации - чужие
    assert only(rank([launch(published=4)], rows)).totals.ftds == 4       # день запаса на пояс


def test_one_unclear_ad_set_leaves_the_whole_launch_out():
    two = [bb.AdSet(n, AUDIENCE, [bb.Ad("a", md5="aa")], {}) for n in ("S1", "S2")]
    rows = [row(5, "S1", ftds=3, spend=1), row(5, "S2", ftds=3, spend=1)]
    assert only(rank([launch("X", adsets=two)], rows)).totals.ftds == 6
    assert rank([launch("X", adsets=two), launch("Y", md5="zz", adsets=[bb.AdSet("S2", AUDIENCE, [bb.Ad("z", md5="zz")], {})])], rows).assets == []


def test_one_account_under_two_spellings():
    assert only(rank([launch(account="KLD_BFL_B98")], [row(5, account="FacebookMKTOBFLB98", ftds=1, spend=1)])).launches == 1


def test_campaign_id_in_statistics_wins_over_the_name():
    a, b = launch(), launch(md5="bb")
    rows = [row(5, ftds=3, spend=5, campaign_id=a.campaign_id), row(5, ftds=1, spend=5, campaign_id=b.campaign_id)]
    r = rank([a, b], rows)
    assert sorted(x.totals.ftds for part in ("builds", "early") for x in r.assets[0][part]) == [1, 3]


def test_an_unknown_ad_set_is_skipped_with_a_campaign_id_too():
    x = launch()
    rows = [row(5, ftds=1, leads=10, spend=5, campaign_id=x.campaign_id), row(5, "Unknown", ftds=9, campaign_id=x.campaign_id)]
    assert only(rank([x], rows)).totals.ftds == 1


def test_rows_without_an_id_join_the_rows_with_one_by_the_name_rules():
    x = launch(published=12)
    own, nameless = row(5, ftds=1, spend=5, campaign_id=x.campaign_id), row(9, ftds=5, spend=5)
    assert only(rank([x], [own, nameless])).totals.ftds == 6
    assert rank([x, launch(md5="bb")], [own, nameless]).assets == []      # чьи строки без id - не ясно
    # Строки без id раньше публикации - не его: найденным по id они не мешают.
    assert only(rank([x], [own, row(14, ftds=5, spend=5)])).totals.ftds == 1
    assert only(rank([x, launch(md5="bb")], [own])).totals.ftds == 1


def test_a_campaign_completed_later_counts_from_its_first_publication():
    rows = [row(13, leads=3, spend=20), row(5, ftds=5, leads=10, spend=100)]
    assert rank([launch(published=10)], rows).assets == []
    b = only(rank([launch(published=10, first=day(14))], rows))
    assert (b.totals.leads, b.shown.published) == (13, day(14))


def test_a_campaign_from_both_sources_is_counted_once():
    saved = launch()
    old = launch(restored=True)
    old.campaign_id = saved.campaign_id
    for order in ([saved, old], [old, saved]):
        b = only(rank(order, [row(5, ftds=1, spend=5)]))
        assert (b.launches, b.shown.restored) == (1, False)


def test_numbers_that_are_not_known_are_empty():
    b = only(rank([launch()], [row(5, ftds=2, leads=0)]))
    assert b.totals.as_dict() == {"ftds": 2, "leads": 0, "spend": None, "cpa": None, "cpl": None, "cr": None}
    # Расход был до периода - значит, в периоде он действительно ноль.
    b = only(rank([launch()], [row(35, spend=9), row(5, ftds=2, leads=4)]))
    assert (b.totals.spend, b.totals.as_dict()["cpa"]) == (0, 0)
    # У одного запуска расход неизвестен: и у билда он неизвестен.
    b = only(rank([launch(), launch("B")], [row(5, ftds=2, spend=9), row(5, "B", leads=4)]))
    assert b.totals.spend is None
    mixed = [row(5, ftds=1, spend=9), bb.Row(day(6), "UA-1", "CL_NVD_1", "", "Nvidia", spend=5, currency="EUR")]
    assert only(rank([launch()], mixed)).totals.spend is None


def test_money_in_different_currencies_is_not_added_across_launches():
    launches = [launch(), launch("B"), launch("C", md5="cc")]
    rows = [row(5, ftds=2, leads=10, spend=100), bb.Row(day(5), "UA-1", "B", "2175 1 - T", "Nvidia", 10, 2, 90000.0, "CLP"),
            row(5, "C", ftds=2, leads=9, spend=50)]
    mixed = next(b for b in rank(launches, rows).assets[0]["builds"] if b.launches == 2)
    assert mixed.totals.as_dict() == {"ftds": 4, "leads": 20, "spend": None, "cpa": None, "cpl": None, "cr": 20.0}
    assert mixed.adset_totals[0].spend is None and mixed.ad_totals[0][0].spend is None
    # Показан поздний из равных по FTD: 45000 CLP и 50 USD за депозит не сравнить.
    late = [launch(published=40), launch("B", published=20)]
    assert only(rank(late, rows[:2])).shown.name == "B"
    # Запуск без расхода в периоде валюту не меняет.
    assert only(rank(launches[:2], [rows[0], row(5, "B", leads=1, spend=7)])).totals.spend == 107


def test_asset_comes_from_statistics_then_from_the_card_or_an_only_code():
    code = lambda s: s[:3]  # noqa: E731
    rows = [row(5, "A", asset="Unknown", ftds=1), row(5, "B", asset="nvidia", ftds=1), row(5, "B", asset="Trolley", leads=9), row(5, "C", asset="Unknown", ftds=1)]
    launches = [launch("A", asset="NVI"), launch("B", asset="Other"), launch("C", asset="Tro")]
    r = rank(launches, rows, code_of=code)
    assert [(a["label"], a["ftds"]) for a in r.assets] == [("nvidia", 2), ("Trolley", 1)]


def test_equal_audiences_in_one_campaign_have_no_own_totals():
    two = [bb.AdSet(n, AUDIENCE, [bb.Ad("a - T", md5="aa")], {}) for n in ("S1", "S2")]
    b = only(rank([launch("X", adsets=two)], [row(5, "S1", ftds=1, ad="a - T"), row(5, "S2", ftds=1, ad="a - T")]))
    assert b.totals.ftds == 2 and b.adset_totals == [None, None] and b.ad_totals == [[None], [None]]


def test_target_cpa_and_highest_volume_are_different_builds():
    """ACL-3316: the strategy tells builds apart, the target amount does not; records without it group as before."""
    capped = lambda amount: {"campaign": {"bid_strategy": "COST_CAP", "target_cpa": amount}}  # noqa: E731
    auto = {"campaign": {"bid_strategy": "LOWEST_COST_WITHOUT_CAP"}}
    launches = [launch(), launch("B", data=auto), launch("C", data=capped("12")), launch("D", data=capped("30")),
                launch("E", restored=True, data={"spec": {"bid_strategy": "COST_CAP"}})]
    rows = [row(5, n, ftds=1, spend=1) for n in ("CL_NVD_1", "B", "C", "D", "E")]
    asset = rank(launches, rows).assets[0]
    found = asset["builds"] + asset["early"]
    assert sorted(b.launches for b in found) == [2, 3]
    assert next(b for b in found if b.launches == 2).id == only(rank([launch(), launch("B")], rows)).id, "old ids stay"
