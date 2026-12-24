"""ACL-1771: резолвер детального таргетинга (интересы, поведения, должности, работодатели).

Только фейки, ни одного живого вызова Meta. Проверяется:
* точное имя без учёта регистра/разделителей, но НЕ слитые символы и диакритика (C++ != C);
* запасной поиск adinterest, список поведений постранично, adworkposition/adworkemployer,
  учебные типы без обязательного близкого интереса;
* «A or B» - кандидат с разовым подтверждением, а не автоматический выбор;
* близкое совпадение никогда не берётся само;
* подтверждение -> кэш (ключ: тип + термин) -> повторное использование; перепроверка id;
* бюджет считается в ЧТЕНИЯХ (каждая страница), нехватка даёт unknown;
* правило pre-flight, блок публикации и эндпоинты (шлюз API, только показанные кандидаты).
"""
from __future__ import annotations

import asyncio
import json as _j
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import graph as g  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.fb_api import targeting_resolver as tr  # noqa: E402
from tests.test_acl1761_api_create import ACT, _draft  # noqa: E402
from tests.test_acl1775_instant_forms import FormMeta  # noqa: E402

PAGE_SIZE = 3


class FakeSearch:
    """Фейк GraphClient.get_all: `/search` по таблице; страницы по 3 строки.

    `calls` растёт на число прочитанных страниц, как у настоящего клиента.
    """

    def __init__(self, *, valid=None, interests=None, behaviors=None, typed=None, max_calls=None):
        #: норм. имя -> (каноническое имя, id) для adinterestvalid
        self.valid = {tr.norm(k): v for k, v in (valid or {}).items()}
        self.interests = interests or {}          # q -> [{id,name}]
        self.behaviors = behaviors or []          # полный список поведений
        self.typed = typed or {}                  # (type, q) -> [{id,name}]
        self.log: list[tuple[str, int, dict]] = []
        self.calls = 0
        if max_calls is not None:
            self.max_calls = max_calls

    def types(self) -> list[str]:
        return [t for t, _, _ in self.log]

    def get_all(self, path, params=None, *, max_pages=5):
        assert path == "/search"
        t = params["type"]
        if t == "adinterestvalid":
            rows = []
            for n in params.get("interest_list", []):
                hit = self.valid.get(tr.norm(n))
                rows.append({"name": hit[0], "valid": True, "id": hit[1]} if hit else {"name": n, "valid": False})
            known = {i for _, i in self.valid.values()}
            for i in params.get("interest_fbid_list", []):
                rows.append({"id": i, "valid": True, "name": f"id {i}"} if i in known else {"id": i, "valid": False})
            data = rows
        elif t == "adinterest":
            data = self.interests.get(params["q"], self.interests.get(tr.norm(params["q"]), []))
        elif t == "adTargetingCategory":
            assert params["class"] == "behaviors", "обзор классов - только поведения"
            data = self.behaviors
        else:
            data = self.typed.get((t, params["q"]), [])
        pages = max(1, min(max_pages, -(-len(data) // PAGE_SIZE)))
        self.calls += pages
        self.log.append((t, pages, dict(params)))
        return data[:max_pages * PAGE_SIZE]


def _store(tmp_path):
    return tr.ConfirmedStore(tmp_path / "confirmed.json")


def _resolver(client, tmp_path, **kw):
    return tr.TermResolver(client, _store(tmp_path), **kw)


def _one(r, term):
    r.prefetch([term])
    return r.resolve(term)


# ───────────────────────────── сравнение имён ─────────────────────────────

@pytest.mark.parametrize("a,b", [("C++", "C"), ("C#", "C"), ("C++", "C#"), (".NET", "NET"), ("AT&T", "AT T"),
                                 ("AT&T", "ATT"), ("R&B", "R B"), ("año", "ano"), ("Йога", "Иога"),
                                 ("Pokémon", "Pokemon")])
def test_norm_keeps_symbols_and_diacritics(a, b):
    assert tr.norm(a) != tr.norm(b)


@pytest.mark.parametrize("a,b", [("Forex Trading", "forex  trading"), ("Hip-Hop", "hip hop"), ("a_b", "A_B"),
                                 ("YOGA", "yoga"), ("Año", "año")])
def test_norm_ignores_case_whitespace_and_dash_underscore_slash(a, b):
    assert tr.norm(a) == tr.norm(b)


def test_a_symbol_collision_is_never_an_exact_hit(tmp_path):
    c = FakeSearch(interests={"C++": [{"id": "1", "name": "C"}, {"id": "2", "name": "C#"}]})
    res = _one(_resolver(c, tmp_path), "C++")
    assert res["state"] != "exact" and res["picks"] == []
    c2 = FakeSearch(interests={"AT&T": [{"id": "3", "name": "AT T"}]})
    assert _one(_resolver(c2, tmp_path), "AT&T")["state"] != "exact"
    c3 = FakeSearch(interests={"año": [{"id": "4", "name": "ano"}]})
    assert _one(_resolver(c3, tmp_path), "año")["state"] != "exact"
    c4 = FakeSearch(interests={"Йога": [{"id": "5", "name": "Иога"}]})
    assert _one(_resolver(c4, tmp_path), "Йога")["state"] != "exact"


# ───────────────────────────── порядок поиска ─────────────────────────────

def test_exact_hit_in_any_case_is_taken_with_one_read(tmp_path):
    c = FakeSearch(valid={"yoga": ("Yoga", "11")})
    r = _resolver(c, tmp_path)
    for spelling in ("YOGA", "yoga", "Yoga"):
        res = _one(r, spelling)
        assert res["state"] == "exact" and res["picks"][0] == {"id": "11", "type": "interests", "name": "Yoga"}
    assert c.types() == ["adinterestvalid"]


def test_search_fallback_finds_exact_name(tmp_path):
    c = FakeSearch(interests={"forex trading": [{"id": "5", "name": "Forex Trading"},
                                                {"id": "6", "name": "Forex Trading Tips"}]})
    res = _one(_resolver(c, tmp_path), "forex  trading")
    assert res["state"] == "exact" and res["picks"] == [{"id": "5", "type": "interests", "name": "Forex Trading"}]
    assert c.types() == ["adinterestvalid", "adinterest"]


def test_behaviors_paged_and_work_lookups_use_documented_search_types(tmp_path):
    behaviors = [{"id": str(i), "name": f"Filler {i}"} for i in range(1, 8)] + [{"id": "99", "name": "Frequent Travelers"}]
    c = FakeSearch(behaviors=behaviors,
                   typed={("adworkposition", "Marketing Manager"): [{"id": "71", "name": "Marketing Manager"}],
                          ("adworkemployer", "Plus500"): [{"id": "72", "name": "Plus500"}]})
    r = _resolver(c, tmp_path)
    assert _one(r, "frequent travelers")["picks"] == [{"id": "99", "type": "behaviors", "name": "Frequent Travelers"}]
    assert _one(r, "Marketing Manager")["picks"][0]["type"] == "work_positions"
    assert _one(r, "Plus500")["picks"][0]["type"] == "work_employers"
    beh = [pages for t, pages, p in c.log if t == "adTargetingCategory"]
    assert beh == [3], "список поведений читается один раз и постранично"
    assert "adTargetingCategory" not in [t for t, _, p in c.log if p.get("class") != "behaviors"]


@pytest.mark.parametrize("bucket,search_type,term", [
    ("education_schools", "adeducationschool", "Example University"),
    ("education_majors", "adeducationmajor", "Computer Science"),
])
def test_education_target_resolves_without_an_unrelated_near_interest(tmp_path, bucket, search_type, term):
    client = FakeSearch(typed={(search_type, term): [{"id": "81", "name": term}]})
    result = _one(_resolver(client, tmp_path), term)
    assert result["state"] == "exact"
    assert result["picks"] == [{"id": "81", "type": bucket, "name": term}]
    assert search_type in client.types()


def test_interests_builds_flexible_spec_with_all_buckets(tmp_path):
    c = FakeSearch(valid={"plus500": ("Plus500", "31")}, behaviors=[{"id": "9", "name": "Expats"}])
    spec = cr.TargetingResolver(c, _store(tmp_path)).interests([["Plus500", "expats"]])
    assert spec == [{"interests": [{"id": "31", "name": "Plus500"}], "behaviors": [{"id": "9", "name": "Expats"}]}]


# ───────────────────────────── «A or B» - только с подтверждением ─────────────────────────────

def _alpari():
    return FakeSearch(typed={("adworkemployer", "Alpari Group"): [{"id": "31", "name": "Alpari Group"}]},
                      valid={"plus500": ("Plus500", "32")})


def test_split_of_exact_parts_is_a_candidate_needing_one_time_confirm(tmp_path):
    r = _resolver(_alpari(), tmp_path)
    res = _one(r, "Alpari Group or Plus500")
    assert res["state"] == "pending" and res["picks"] == [], "само не берётся"
    cand = res["suggested"]
    assert cand["type"] == tr.SPLIT and cand["name"] == "Alpari Group + Plus500" and cand["id"] == "31+32"
    assert {(p["type"], p["name"]) for p in cand["picks"]} == {("work_employers", "Alpari Group"),
                                                              ("interests", "Plus500")}


def test_split_is_used_by_itself_remembered_and_reused_from_the_cache(tmp_path):
    # ACL-2925: the split no longer waits for a Confirm press; it is used, noted and remembered.
    store = _store(tmp_path)
    first = cr.TargetingResolver(_alpari(), store)
    assert first.interests([["Alpari Group or Plus500"]]) == [
        {"work_employers": [{"id": "31", "name": "Alpari Group"}], "interests": [{"id": "32", "name": "Plus500"}]}]
    assert first.targeting_notes() == ["Used 'Alpari Group + Plus500' for 'Alpari Group or Plus500'"]
    assert store.get("Alpari Group or Plus500")["type"] == tr.SPLIT
    later = FakeSearch(valid={"plus500": ("Plus500", "32")})
    spec = cr.TargetingResolver(later, store).interests([["alpari group OR plus500"]])
    assert spec == [{"work_employers": [{"id": "31", "name": "Alpari Group"}],
                     "interests": [{"id": "32", "name": "Plus500"}]}]
    assert later.types() == ["adinterestvalid"], "один пакет перепроверки, поисков нет"


def test_a_split_with_a_part_that_has_no_match_is_removed_whole(tmp_path):
    c = FakeSearch(valid={"plus500": ("Plus500", "32")})
    r = cr.TargetingResolver(c, _store(tmp_path))
    assert r.interests([["Alpari Group or Plus500"]]) == []
    assert "Removed 'Alpari Group or Plus500': Meta has no match on this account" in r.targeting_notes()


def test_a_split_whose_part_is_a_near_match_uses_the_near_match(tmp_path):
    c = FakeSearch(valid={"plus500": ("Plus500", "32")}, interests={"Alpari Group": [{"id": "5", "name": "Alpari Group Ltd"}]})
    store = _store(tmp_path)
    r = cr.TargetingResolver(c, store)
    spec = r.interests([["Alpari Group or Plus500"]])
    assert spec == [{"interests": [{"id": "5", "name": "Alpari Group Ltd"}, {"id": "32", "name": "Plus500"}]}]
    assert "Used 'Alpari Group Ltd' for 'Alpari Group'" in r.targeting_notes()
    assert store.get("Alpari Group")["id"] == "5"


# ───────────────────────────── никакой молчаливой подмены ─────────────────────────────

SUFFIXED = {"forex trader": [{"id": "6", "name": "Forex Trader Inc."}]}
NEAR = {"forex trading": [{"id": "6", "name": "Forex Trading Tips"}, {"id": "7", "name": "Forex Trader"}]}


def test_a_near_match_is_never_auto_picked(tmp_path):
    res = _one(_resolver(FakeSearch(interests=NEAR), tmp_path), "forex trading")
    assert res["state"] == "pending" and res["picks"] == []
    assert {x["name"] for x in res["candidates"]} == {"Forex Trading Tips", "Forex Trader"}


def test_a_near_match_is_used_by_itself_and_remembered_like_a_confirm(tmp_path):
    store = _store(tmp_path)
    r = cr.TargetingResolver(FakeSearch(interests=SUFFIXED), store)
    spec = r.interests([["forex trader"]])
    assert spec == [{"interests": [{"id": "6", "name": "Forex Trader Inc."}]}]
    assert r.targeting_notes() == ["Used 'Forex Trader Inc.' for 'forex trader'"]
    row = store.get("forex trader")
    assert (row["id"], row["type"], row["name"]) == ("6", "interests", "Forex Trader Inc.")
    # the same store row a Confirm press writes: a later job resolves it as confirmed
    again = tr.TermResolver(FakeSearch(valid={"x": ("Forex Trader Inc.", "6")}), store)
    again.prefetch(["forex trader"])
    assert again.resolve("forex trader")["state"] == "confirmed"


def test_nothing_close_is_removed_from_the_request_and_named(tmp_path):
    r = cr.TargetingResolver(FakeSearch(), _store(tmp_path))
    assert r.interests([["Zzzz"]]) == []
    assert r.targeting_notes() == ["Removed 'Zzzz': Meta has no match on this account",
                                   "No detailed targeting left on this ad set"]


def test_only_the_missing_term_is_dropped_from_a_group_and_other_groups_stay(tmp_path):
    c = FakeSearch(valid={"plus500": ("Plus500", "31")})
    r = cr.TargetingResolver(c, _store(tmp_path))
    spec = r.interests([["Plus500", "Zzzz"], ["Zzzz"]])
    assert spec == [{"interests": [{"id": "31", "name": "Plus500"}]}]
    assert r.targeting_notes() == ["Removed 'Zzzz': Meta has no match on this account"]


def test_a_candidate_of_another_kind_is_never_picked_automatically(tmp_path):
    # a behavior that only resembles the term: removed, never swapped in
    c = FakeSearch(behaviors=[{"id": "9", "name": "Portfolio managers"}])
    store = _store(tmp_path)
    r = cr.TargetingResolver(c, store)
    assert _one(tr.TermResolver(c, store), "Portfolio manager")["state"] == "pending", "setup: a strong near candidate"
    assert r.interests([["Portfolio manager"]]) == []
    assert r.targeting_notes()[0].startswith("Removed 'Portfolio manager': Meta has no match on this account")
    assert store.get("Portfolio manager") is None


def test_publish_targeting_has_no_flexible_spec_when_every_term_is_removed(tmp_path):
    # the publish request is built by targeting_for (Check plan and Publish share it): other settings stay
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].targeting_label = "Zzzz"
    plan = cr.plan_from_draft(d)
    meta = TargetMeta()
    client = g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0, max_calls=80)
    resolver = cr.TargetingResolver(client, _store(tmp_path))
    t = cr.targeting_for(plan, plan.ad_sets[0], resolver)
    assert "flexible_spec" not in t and t["geo_locations"]["countries"] and t["age_min"] == plan.ad_sets[0].age_min
    assert any(n.startswith("No detailed targeting left on this ad set") for n in resolver.targeting_notes())
    assert d.ad_sets[0].targeting_label == "Zzzz", "the draft keeps the term"


@pytest.mark.parametrize("exc", [OSError("disk full"), ValueError("bad row")])
def test_a_failed_remember_still_uses_the_near_match(tmp_path, exc):
    store = _store(tmp_path)

    def boom(*a, **k):
        raise exc
    store.put = boom
    r = cr.TargetingResolver(FakeSearch(interests=SUFFIXED), store)
    assert r.interests([["forex trader"]]) == [{"interests": [{"id": "6", "name": "Forex Trader Inc."}]}]
    assert r.targeting_notes() == ["Used 'Forex Trader Inc.' for 'forex trader'"]


def test_check_plan_names_the_ad_set_once_when_nothing_is_left(tmp_path):
    out, got = _audit(TargetMeta(), tmp_path, "Zzzz", _store(tmp_path))
    lines = [w for w in out.warnings if w.startswith("No detailed targeting left on this ad set")]
    assert len(lines) == 1 and "(" in lines[0], out.warnings
    assert got["interests_resolve"]["detail"].count("No detailed targeting left on this ad set") == 1


def test_the_library_term_is_not_touched_by_the_removal(tmp_path):
    groups = [["Zzzz"], ["Yyyy"]]
    r = cr.TargetingResolver(FakeSearch(), _store(tmp_path))
    r.interests(groups)
    assert groups == [["Zzzz"], ["Yyyy"]], "the caller's draft terms are not edited"
    assert r.terms.report() == [], "nothing is left to confirm for removed terms"


# ───────────────────────────── подтверждение, кэш, ключ, перепроверка ─────────────────────────────

def test_confirm_then_cache_then_reuse_with_one_revalidation_read(tmp_path):
    store = _store(tmp_path)
    store.put("forex trading", id="6", type="interests", name="Forex Trading Tips")
    c = FakeSearch(valid={"x": ("Forex Trading Tips", "6")})
    spec = cr.TargetingResolver(c, store).interests([["Forex  Trading"]])
    assert spec == [{"interests": [{"id": "6", "name": "Forex Trading Tips"}]}]
    assert c.types() == ["adinterestvalid"], "перепроверка в том же пакете, поисков нет"
    assert c.log[0][2]["interest_fbid_list"] == ["6"]
    assert c.calls == 1


def test_a_cached_id_that_meta_no_longer_returns_is_dropped_when_only_loose_matches_remain(tmp_path):
    store = _store(tmp_path)
    store.put("forex trading", id="6", type="interests", name="Forex Trading Tips")
    c = FakeSearch(interests=NEAR)          # id 6 Meta не знает (valid пуст)
    r = tr.TermResolver(c, store)
    r.prefetch(["forex trading"])
    res = r.resolve("forex trading")
    assert res["state"] == "pending" and "no longer returned" in res["reason"]
    # ACL-2925: Forex Trading Tips / Forex Trader are not equal to the term after normalisation: removed
    spec = cr.TargetingResolver(FakeSearch(interests=NEAR), store).interests([["forex trading"]])
    assert spec == []


def test_cache_key_has_the_type_so_other_type_does_not_overwrite(tmp_path):
    s = _store(tmp_path)
    s.put("Marketing", id="1", type="interests", name="Marketing")
    s.put("marketing", id="2", type="work_positions", name="Marketing")
    assert {(e["type"], e["id"]) for e in s.get_all("MARKETING")} == {("interests", "1"), ("work_positions", "2")}
    s.put("Marketing", id="3", type="interests", name="Marketing 2")        # тот же тип - заменяет
    assert {(e["type"], e["id"]) for e in s.get_all("marketing")} == {("interests", "3"), ("work_positions", "2")}
    assert len(s.entries()) == 2
    assert s.remove("marketing") is True and s.entries() == []


def test_store_rejects_bad_ids_and_types_and_clears_all(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(ValueError):
        s.put("x", id="abc", type="interests", name="X")
    with pytest.raises(ValueError):
        s.put("x", id="1", type="countries", name="X")
    with pytest.raises(ValueError):
        s.put("x", id="1+2", type="split", name="X", picks=[{"id": "q", "type": "interests"}])
    s.put("a", id="1", type="behaviors", name="A")
    s.put("b", id="2", type="work_positions", name="B")
    assert s.clear() == 2 and s.entries() == []


def test_corrupt_cache_file_is_a_read_failure_not_empty(tmp_path):
    # ACL-2243: a damaged file is an unknown state (see test_acl2243_store_read_failure.py).
    p = tmp_path / "confirmed.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(tr.ConfirmedStoreUnreadable):
        tr.ConfirmedStore(p).get("anything")


def test_default_store_lives_in_the_local_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    tr.ConfirmedStore().put("t", id="1", type="interests", name="T")
    assert (tmp_path / tr.CACHE_FILE).is_file()


# ───────────────────────────── бюджет в чтениях ─────────────────────────────

def test_reads_are_counted_per_page_not_per_get_all(tmp_path):
    rows = [{"id": str(i), "name": f"Other {i}"} for i in range(7)]       # 3 страницы по 3
    c = FakeSearch(interests={"Nothing": rows})
    r = _resolver(c, tmp_path)
    _one(r, "Nothing")
    assert r.reads == c.calls, "счётчик резолвера = настоящие чтения клиента"
    assert any(pages == 2 for t, pages, _ in c.log if t == "adinterest"), "две страницы - два чтения, не одно"
    assert r.reads > len(c.log)


def test_reads_match_a_real_client_page_by_page(tmp_path):
    class Meta:
        def __init__(self):
            self.gets = 0

        def request(self, method, path, params=None):
            self.gets += 1
            if params["type"] == "adinterest" and not params.get("after"):
                return {"status": 200, "body": {"data": [{"id": "1", "name": "Nope One"}],
                                                "paging": {"cursors": {"after": "p2"}, "next": "u"}}}
            return {"status": 200, "body": {"data": []}}

    meta = Meta()
    client = g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0, max_calls=60)
    r = _resolver(client, tmp_path)
    _one(r, "Zzz")
    assert r.reads == client.calls == meta.gets and meta.gets >= 5


def test_acl2668_a_term_with_many_rows_runs_every_search_without_a_term_cap(tmp_path):
    # ACL-2668 #36: потолка чтений на термин нет - все поиски идут до конца, результат не «unknown».
    rows = [{"id": str(i), "name": f"Other {i}"} for i in range(6)]
    c = FakeSearch(interests={"Nothing": rows}, behaviors=rows, typed={("adworkposition", "Nothing"): rows})
    r = _resolver(c, tmp_path)
    res = _one(r, "Nothing")
    assert res["state"] == "unresolved" and res["reason"] != tr.UNKNOWN_MESSAGE
    assert {"adinterest", "adTargetingCategory", "adworkposition", "adworkemployer",
            "adeducationschool", "adeducationmajor"} <= set(c.types())
    assert r.reads == c.calls


def test_unknown_blocks_with_the_press_check_plan_again_message(tmp_path, monkeypatch):
    c = FakeSearch()
    r = cr.TargetingResolver(c, _store(tmp_path))
    monkeypatch.setattr(r.terms, "_find", _unknown_find)
    with pytest.raises(cr.TargetingUnresolved) as ei:
        r.interests([["Nothing close"]])
    assert str(ei.value) == "Couldn't check all interests — press Check with Meta again"


def test_acl2668_the_resolver_does_not_stop_at_the_clients_call_ceiling(tmp_path):
    # Резолвер не сверяется с потолком клиента (прежний CLIENT_RESERVE): все термины - за один проход.
    c = FakeSearch(max_calls=5)
    r = _resolver(c, tmp_path)
    terms = [f"Nothing here {i}" for i in range(5)]
    r.prefetch(terms)
    assert [r.resolve(t)["state"] for t in terms] == ["unresolved"] * 5
    assert c.calls > 5 and c.types().count("adinterest") == 5


def _unknown_find(term):
    """Состояние «unknown» резолвер больше не отдаёт (ACL-2668 #36); его читателей проверяем подменой."""
    return {"term": term, "state": "unknown", "picks": [], "candidates": [], "reason": tr.UNKNOWN_MESSAGE}


def test_each_term_is_resolved_once_per_job(tmp_path):
    c = FakeSearch(valid={"yoga": ("Yoga", "11")})
    r = _resolver(c, tmp_path)
    for _ in range(3):
        _one(r, "yoga")
    assert c.calls == 1


def test_behaviors_list_is_shared_between_terms(tmp_path):
    c = FakeSearch(behaviors=[{"id": "9", "name": "Expats"}])
    r = _resolver(c, tmp_path)
    _one(r, "nope one")
    _one(r, "nope two")
    assert sum(1 for t, _, _ in c.log if t == "adTargetingCategory") == 1


# ───────────────────────────── pre-flight и блок публикации ─────────────────────────────

class TargetMeta(FormMeta):
    def __init__(self, *, interests=None, valid=None, typed=None, **kw):
        super().__init__(**kw)
        self.interests, self.typed = interests or {}, typed or {}
        self.valid = {tr.norm(k): v for k, v in (valid or {}).items()}

    def _get(self, path, params):
        if path == "/search":
            t = params["type"]
            if t == "adinterestvalid":
                rows = [{"name": self.valid[tr.norm(n)][0], "valid": True, "id": self.valid[tr.norm(n)][1]}
                        if tr.norm(n) in self.valid else {"name": n, "valid": False}
                        for n in params.get("interest_list", [])]
                known = {i for _, i in self.valid.values()}
                rows += [{"id": i, "valid": i in known} for i in params.get("interest_fbid_list", [])]
                return {"data": rows}
            if t == "adinterest":
                return {"data": self.interests.get(params["q"], [])}
            if t == "adTargetingCategory":
                return {"data": []}
            if t in ("adworkposition", "adworkemployer", "adeducationschool", "adeducationmajor"):
                return {"data": self.typed.get((t, params["q"]), [])}
        return super()._get(path, params)


def _audit(meta, tmp_path, label, store, max_calls=80):
    d = _draft(tmp_path, ads=1)
    d.ad_sets[0].targeting_label = label
    client = g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0, max_calls=max_calls)
    facts = cr.preflight_account(client, ACT)
    creator = cr.CampaignCreator(client, facts, cr.TargetingResolver(client, store), sleep=lambda s: None)
    out = creator.plan_only(cr.plan_from_draft(d))
    assert client.writes == 0 and meta.posts == []
    return out, {v["rule"]: v for v in out.audit}


def test_preflight_unresolved_term_is_removed_with_an_info_line_and_does_not_block(tmp_path):
    meta = TargetMeta(interests={"Qwerty": [{"id": "5", "name": "Qwertz Keyboards"}]})
    out, got = _audit(meta, tmp_path, "Qwerty", _store(tmp_path))
    assert out.error == "" and not pf.blocks(out.audit)
    v = got["interests_resolve"]
    assert v["status"] == "ok" and "Removed 'Qwerty': Meta has no match on this account" in v["detail"]
    assert any(w.startswith("Removed 'Qwerty': Meta has no match on this account") for w in out.warnings), \
        "the same line in the publish result"
    assert "No detailed targeting left on this ad set" in v["detail"]


def test_preflight_near_match_is_used_without_a_confirm_and_does_not_block(tmp_path):
    store = _store(tmp_path)
    meta = TargetMeta(interests={"forex trader": [{"id": "6", "name": "Forex Trader Inc."}]})
    out, got = _audit(meta, tmp_path, "forex trader", store)
    v = got["interests_confirmed"]
    assert v["status"] == "ok" and "action" not in v
    assert got["interests_resolve"]["status"] == "ok" and not pf.blocks(out.audit) and out.error == ""
    assert "Used 'Forex Trader Inc.' for 'forex trader'" in got["interests_resolve"]["detail"]
    assert "Used 'Forex Trader Inc.' for 'forex trader'" in out.warnings
    assert store.get("forex trader")["id"] == "6", "remembered exactly as a Confirm press does"
    assert out.targeting == [], "nothing is left waiting for a Confirm"


def test_preflight_split_is_used_and_remembered(tmp_path):
    store = _store(tmp_path)
    meta = TargetMeta(valid={"plus500": ("Plus500", "32")},
                      typed={("adworkemployer", "Alpari Group"): [{"id": "31", "name": "Alpari Group"}]})
    out, got = _audit(meta, tmp_path, "Alpari Group or Plus500", store)
    assert out.error == "" and got["interests_confirmed"]["status"] == "ok"
    assert store.get("Alpari Group or Plus500")["type"] == tr.SPLIT


def test_preflight_passes_after_confirmation(tmp_path):
    store = _store(tmp_path)
    store.put("forex trading", id="6", type="interests", name="Forex Trading Tips")
    meta = TargetMeta(valid={"x": ("Forex Trading Tips", "6")})
    out, got = _audit(meta, tmp_path, "forex trading", store)
    assert out.error == "" and got["interests_confirmed"]["status"] == "ok" and got["interests_resolve"]["status"] == "ok"
    assert out.targeting[0]["state"] == "confirmed"


def test_preflight_unknown_term_is_unknown_and_the_plan_still_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(tr.TermResolver, "_find", lambda self, term: _unknown_find(term))
    meta = TargetMeta()
    out, got = _audit(meta, tmp_path, "Nothing close", _store(tmp_path))
    assert got["interests_resolve"]["status"] == "unknown"
    assert "press Check with Meta again" in got["interests_resolve"]["detail"]
    assert out.stop_kind == "plan" and "press Check with Meta again" in out.error, "план с ошибкой: Publish не пройдёт"


def test_the_two_new_rules_are_in_the_table_and_are_server_errors():
    for rid in ("interests_resolve", "interests_confirmed"):
        assert pf.RULE_BY_ID[rid]["side"] == "server" and pf.RULE_BY_ID[rid]["severity"] == "error"


# ───────────────────────────── эндпоинты ─────────────────────────────

class _Req:
    def __init__(self, body):
        self._b = body

    async def json(self):
        return self._b


def _call(fn, body=None):
    r = asyncio.run(fn(_Req(body)) if body is not None else fn())
    return r.status_code, _j.loads(r.body)


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    tr.forget_candidates()
    from src.web import app as web
    return web


def test_endpoints_need_the_api_backend_like_publish_plan(web, monkeypatch):
    monkeypatch.setenv("ACL_FB_BACKEND", "rpa")
    for fn, body in ((web.targeting_resolver_cache, None), (web.targeting_resolver_confirm, {"term": "x"}),
                     (web.targeting_resolver_clear, {"all": True})):
        assert _call(fn, body)[0] == 409


def test_confirm_accepts_only_candidates_of_the_last_check_plan(web):
    # Кандидатов ещё не показывали.
    assert _call(web.targeting_resolver_confirm, {"term": "Forex Trading", "id": "6", "type": "interests",
                                                   "name": "Evil"})[0] == 400
    tr.register_candidates([{"term": "Forex Trading", "state": "pending",
                             "candidates": [{"id": "6", "type": "interests", "name": "Forex Trading Tips", "score": 0.9}],
                             "suggested": {"id": "6", "type": "interests", "name": "Forex Trading Tips", "score": 0.9}}])
    assert _call(web.targeting_resolver_confirm, {"term": "Forex Trading", "id": "7", "type": "interests",
                                                   "name": "x"})[0] == 400, "другой id"
    assert _call(web.targeting_resolver_confirm, {"term": "Forex Trading", "id": "6", "type": "behaviors",
                                                   "name": "x"})[0] == 400, "другой тип"
    assert _call(web.targeting_resolver_confirm, {"term": "Other", "id": "6", "type": "interests",
                                                   "name": "x"})[0] == 400, "другой термин"
    code, body = _call(web.targeting_resolver_confirm, {"term": "forex  trading", "id": "6", "type": "interests",
                                                         "name": "Spoofed name"})
    assert code == 200 and body["entry"]["name"] == "Forex Trading Tips", "имя берётся у кандидата, не из запроса"
    assert [e["id"] for e in _call(web.targeting_resolver_cache)[1]["entries"]] == ["6"]


def test_a_new_check_plan_replaces_the_candidates_of_a_term(web):
    tr.register_candidates([{"term": "T", "candidates": [{"id": "1", "type": "interests", "name": "A"}]}])
    tr.register_candidates([{"term": "T", "candidates": [{"id": "2", "type": "interests", "name": "B"}]}])
    assert _call(web.targeting_resolver_confirm, {"term": "T", "id": "1", "type": "interests"})[0] == 400
    assert _call(web.targeting_resolver_confirm, {"term": "T", "id": "2", "type": "interests"})[0] == 200


def test_split_candidate_is_confirmable_and_clear_works(web):
    cand = tr.split_candidate([{"id": "31", "type": "work_employers", "name": "Alpari Group"},
                               {"id": "32", "type": "interests", "name": "Plus500"}])
    tr.register_candidates([{"term": "Alpari Group or Plus500", "state": "pending", "candidates": [cand],
                             "suggested": cand}])
    assert _call(web.targeting_resolver_confirm, {"term": "Alpari Group or Plus500", "id": "31+32",
                                                   "type": "split"})[0] == 200
    entry = _call(web.targeting_resolver_cache)[1]["entries"][0]
    assert entry["type"] == "split" and len(entry["picks"]) == 2
    assert _call(web.targeting_resolver_clear, {})[0] == 400, "без термина и без all - отказ"
    assert _call(web.targeting_resolver_clear, {"term": "alpari group or plus500"})[1]["removed"] == 1
    assert _call(web.targeting_resolver_cache)[1]["entries"] == []


@pytest.mark.parametrize("state", ["exact", "confirmed", "unresolved", "unknown"])
def test_a_new_check_plan_without_candidates_invalidates_the_old_pick(web, state):
    tr.register_candidates([{"term": "T", "state": "pending",
                             "candidates": [{"id": "1", "type": "interests", "name": "Old"}]}])
    tr.register_candidates([{"term": "T", "state": state, "candidates": [], "picks": []}])
    code, body = _call(web.targeting_resolver_confirm, {"term": "T", "id": "1", "type": "interests"})
    assert code == 400
    assert _call(web.targeting_resolver_cache)[1]["entries"] == []


def test_check_plan_renders_candidates_and_saved_choices_without_substitution():
    from copy import deepcopy
    from html import unescape
    from tests.test_acl1761_plan_check import _PLAN_DATA, _run_plan_node

    data = deepcopy(_PLAN_DATA)
    data['results'][0]['targeting'] = [
        {'term': '<term>&"', 'state': 'pending',
         'suggested': {'id': '81', 'type': 'education_majors', 'name': '<Major>'},
         'candidates': [{'id': '81', 'type': 'education_majors', 'name': '<Major>'}]},
        {'term': 'Saved', 'state': 'confirmed',
         'picks': [{'id': '82', 'type': 'work_positions', 'name': 'Role'}]},
        {'term': 'Unknown', 'state': 'unknown', 'reason': tr.UNKNOWN_MESSAGE},
    ]
    out = _run_plan_node(data)
    html = out['html']
    assert 'Picked <strong>&lt;Major&gt;</strong>' in html
    assert 'Publish is blocked until you confirm or pick another.' in html
    assert 'data-act="confirm-target"' in html and 'data-id="81"' in html
    assert 'data-term="&lt;term&gt;&amp;&quot;"' in html
    assert '<Major>' not in html and '<term>' not in html
    assert 'Role [work_positions]' in html and 'data-act="clear-target"' in html
    assert tr.UNKNOWN_MESSAGE in unescape(html)
    assert out['fetched'] == [{'url': '/publish-plan', 'dry_run': '1', 'activate': '0'}]


def test_editing_the_term_text_drops_the_previous_pick(web):
    """A candidate shown for "Forex Trading" cannot be confirmed for an edited term text."""
    tr.register_candidates([{"term": "Forex Trading", "state": "pending",
                             "candidates": [{"id": "6", "type": "interests", "name": "Forex Trading Tips"}],
                             "suggested": {"id": "6", "type": "interests", "name": "Forex Trading Tips"}}])
    code, _ = _call(web.targeting_resolver_confirm, {"term": "Forex Trading Pro", "id": "6", "type": "interests"})
    assert code == 400, "the edited text has no shown candidate; nothing carries over"
    assert _call(web.targeting_resolver_cache)[1]["entries"] == []


def test_ambiguous_term_lists_every_near_candidate_and_picks_none(tmp_path):
    near = {"yoga": [{"id": "1", "name": "Yoga Classes"}, {"id": "2", "name": "Yoga Mats"},
                     {"id": "3", "name": "Hot Yoga"}]}
    res = _one(_resolver(FakeSearch(interests=near), tmp_path), "yoga")
    assert res["state"] in ("pending", "unresolved") and res["picks"] == []
    assert {c["name"] for c in res["candidates"]} == {"Yoga Classes", "Yoga Mats", "Hot Yoga"}
    # ACL-2925: nothing is picked among ambiguous candidates: the term is removed and nothing is remembered
    store = _store(tmp_path)
    r = cr.TargetingResolver(FakeSearch(interests=near), store)
    assert r.interests([["yoga"]]) == []
    assert r.targeting_notes()[0].startswith("Removed 'yoga': Meta has no match on this account (Meta offered:")
    assert store.entries() == []


def _settle(tmp_path, term, interests=None, **kw):
    store = _store(tmp_path)
    r = cr.TargetingResolver(FakeSearch(interests=interests or {}, **kw), store)
    return r, r.interests([[term]]), store


def test_two_equal_after_normalisation_is_ambiguous_and_nothing_is_remembered(tmp_path):
    r, spec, store = _settle(tmp_path, "Forex trading", {"Forex trading": [
        {"id": "1", "name": "Forex Trading Inc"}, {"id": "2", "name": "Forex Trading LLC"}]})
    assert spec == [] and "several possible matches" in r.targeting_notes()[0] and store.entries() == []


def test_a_shorter_subset_candidate_is_not_used(tmp_path):
    r, spec, store = _settle(tmp_path, "The Wall Street Journal", {"The Wall Street Journal": [
        {"id": "1", "name": "The Wall"}]})
    assert spec == [] and r.targeting_notes()[0].startswith("Removed 'The Wall Street Journal'")
    assert store.entries() == []
    r, spec, store = _settle(tmp_path, "Portfolio management", {"Portfolio management": [
        {"id": "2", "name": "Management"}]})
    assert spec == [] and store.entries() == []


def test_a_superset_candidate_is_not_used(tmp_path):
    r, spec, store = _settle(tmp_path, "yoga", {"yoga": [{"id": "3", "name": "Hot Yoga"}]})
    assert spec == [] and r.targeting_notes()[0].startswith("Removed 'yoga'") and store.entries() == []


def test_two_candidates_differing_only_by_a_category_tail_are_ambiguous(tmp_path):
    r, spec, store = _settle(tmp_path, "Apple", {"Apple": [{"id": "1", "name": "Apple (company)"},
                                                           {"id": "2", "name": "Apple (fruit)"}]})
    assert spec == [] and store.entries() == []
    assert r.targeting_notes()[0].startswith("Removed 'Apple': several possible matches (Apple (company)")


@pytest.mark.parametrize("term,name", [("Investing", "Investing.com"), ("Bloomberg", "Bloomberg L.P."),
                                       ("E*TRADE", "E-Trade")])
def test_clear_single_near_matches_are_still_used(tmp_path, term, name):
    r, spec, store = _settle(tmp_path, term, {term: [{"id": "7", "name": name}]})
    assert spec == [{"interests": [{"id": "7", "name": name}]}]
    assert r.targeting_notes() == [f"Used '{name}' for '{term}'"] and store.get(term)["id"] == "7"


def test_split_parts_are_remembered_only_when_the_whole_split_is_accepted(tmp_path):
    ok = {"Alpari Group": [{"id": "5", "name": "Alpari Group Ltd"}]}
    # later part fails (ambiguous): nothing remembered, no "Used" note
    c = FakeSearch(interests={**ok, "Plus 500": [{"id": "8", "name": "Plus 500a"}, {"id": "9", "name": "Plus 500b"}]})
    store = _store(tmp_path)
    r = cr.TargetingResolver(c, store)
    assert r.interests([["Alpari Group or Plus 500"]]) == []
    assert store.entries() == [] and not any(n.startswith("Used") for n in r.targeting_notes())
    assert r.targeting_notes()[0].startswith("Removed 'Alpari Group or Plus 500'")


def test_audience_languages_and_detailed_targeting_share_one_resolver(tmp_path):
    """ACL-1767 locale names and ACL-1771 terms live side by side on TargetingResolver."""

    class Both(FakeSearch):
        def get_all(self, path, params=None, *, max_pages=5):
            if params and params.get("type") == "adlocale":
                return [{"key": 23, "name": "Spanish (All)"}]
            return super().get_all(path, params, max_pages=max_pages)

    resolver = cr.TargetingResolver(Both(valid={"Forex": ("Forex", "5")}), _store(tmp_path))
    assert resolver.locale("Spanish") == 23 and resolver.locale_names == {"Spanish": "Spanish (All)"}
    spec = resolver.interests([["forex"]])
    assert spec == [{"interests": [{"id": "5", "name": "Forex"}]}]
    assert resolver.targeting_report()[0]["state"] == "exact"


# ───────────────────────────── round 2: read budget, retry, lost terms ─────────────────────────────

def _client_with_budget(inner, max_calls):
    """A FakeSearch that also carries the client's call ceiling like GraphClient."""
    inner.max_calls = max_calls
    return inner


def test_three_missing_terms_and_a_near_composite_all_resolve_within_budget(tmp_path):
    near = {"Alpari": [{"id": "1", "name": "Alpari Group"}], "Plus500": [{"id": "2", "name": "Plus 500"}]}
    c = _client_with_budget(FakeSearch(interests=near), cr_budget())
    r = _resolver(c, tmp_path)
    terms = ["Zzzz1", "Zzzz2", "Zzzz3", "Alpari or Plus500"]
    r.prefetch(terms)
    states = {t: r.resolve(t)["state"] for t in terms}
    assert "unknown" not in states.values(), states
    assert states["Zzzz1"] == states["Zzzz2"] == states["Zzzz3"] == "unresolved"
    assert states["Alpari or Plus500"] in ("pending", "unresolved")


def cr_budget():
    from src.web import publish_api
    return publish_api.PLAN_MAX_CALLS


def test_acl2668_check_plan_checks_forty_missing_terms_in_one_pass(tmp_path):
    # Прежний потолок задания (90 чтений) давал «press Check with Meta again»; теперь все 40 - за один проход.
    c = _client_with_budget(FakeSearch(), cr_budget())
    r = _resolver(c, tmp_path)
    terms = [f"Missing {i}" for i in range(40)]
    r.prefetch(terms)
    assert {r.resolve(t)["state"] for t in terms} == {"unresolved"}
    assert c.types().count("adinterest") == 40 and r.reads > 90
    assert not hasattr(tr, "JOB_READ_ABS_CAP") and not hasattr(tr, "CLIENT_RESERVE")


def test_acl2668_check_plan_client_has_no_call_ceiling():
    from src.web import publish_api
    assert publish_api.PLAN_MAX_CALLS >= 10**9
    assert publish_api.PLAN_PREFLIGHT_MAX_CALLS == publish_api.PLAN_MAX_CALLS


def test_acl2668_a_second_check_plan_reads_nothing_through_the_shared_cache(tmp_path):
    cache = tr.SearchCache()
    terms = [f"Zzzz{i}" for i in range(4)]
    first = FakeSearch()
    r1 = tr.TermResolver(first, _store(tmp_path), cache=cache, scope="act_1")
    r1.prefetch(terms)
    assert [r1.resolve(t)["state"] for t in terms] == ["unresolved"] * 4
    second = FakeSearch()
    r2 = tr.TermResolver(second, _store(tmp_path), cache=cache, scope="act_1")
    r2.prefetch(terms)
    assert [r2.resolve(t)["state"] for t in terms] == ["unresolved"] * 4
    assert first.calls > 0 and second.calls == 0 and r2.reads == 0


def test_search_cache_expires_and_is_scoped_per_account(tmp_path):
    now = [0.0]
    cache = tr.SearchCache(ttl=10, clock=lambda: now[0])
    cache.put("a", ("k",), [{"id": "1"}])
    assert cache.get("a", ("k",)) and cache.get("b", ("k",)) is None
    now[0] = 11
    assert cache.get("a", ("k",)) is None


def test_slash_is_not_a_space_so_a_b_is_not_an_exact_hit(tmp_path):
    assert tr.norm("A/B") != tr.norm("A B")
    c = FakeSearch(interests={"A/B": [{"id": "1", "name": "A B"}]})
    res = _one(_resolver(c, tmp_path), "A/B")
    assert res["state"] != "exact" and res["picks"] == []


def test_error_message_has_no_doubled_period():
    exc = cr.TargetingUnresolved([
        {"term": "x", "state": "pending", "candidates": [], "suggested": {"id": "1", "type": "interests", "name": "X1"}},
        {"term": "y", "state": "unresolved", "candidates": []}])
    assert ".." not in str(exc)


def test_concurrent_confirms_do_not_lose_entries(tmp_path):
    import threading

    store = _store(tmp_path)
    def put(i):
        store.put(f"term {i}", id=str(i + 1), type="interests", name=f"N{i}")
    ts = [threading.Thread(target=put, args=(i,)) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(store.entries()) == 12


def test_guard_reports_not_found_terms_even_when_another_term_is_unknown(tmp_path, monkeypatch):
    real = tr.TermResolver._find
    monkeypatch.setattr(tr.TermResolver, "_find",
                        lambda self, term: _unknown_find(term) if term == "Also gone" else real(self, term))
    out, got = _audit(TargetMeta(), tmp_path, "Nothing close, Also gone", _store(tmp_path))
    v = got["interests_resolve"]
    assert v["status"] == "unknown" and "press Check with Meta again" in v["detail"]
    assert out.stop_kind == "plan", "an unchecked term still blocks: a retry decides it"


def test_search_cache_prunes_expired_entries_on_store():
    now = [0.0]
    cache = tr.SearchCache(ttl=10, clock=lambda: now[0])
    for i in range(5):
        cache.put("a", (i,), [])
    now[0] = 11
    cache.put("a", ("fresh",), [])
    assert len(cache._rows) == 1


def test_a_cached_id_meta_calls_invalid_is_dropped_and_the_term_is_searched_again(tmp_path):
    store = _store(tmp_path)
    store.put("swing trading", id="61", type="interests", name="Swing trading")

    class RejectsShortId(FakeSearch):
        def get_all(self, path, params=None, *, max_pages=5):
            if "61" in (params or {}).get("interest_fbid_list", []):
                self.log.append((params["type"], 1, dict(params)))
                raise g.GraphError("(#100) Invalid id: 61", code=100)
            return super().get_all(path, params, max_pages=max_pages)

    c = RejectsShortId(valid={"swing trading": ("Swing trading", "6003012345678")})
    spec = cr.TargetingResolver(c, store).interests([["Swing trading"]])
    assert spec == [{"interests": [{"id": "6003012345678", "name": "Swing trading"}]}]
    assert store.get_all("swing trading") == [], "the rejected cache entry is gone"
    assert all("61" not in p.get("interest_fbid_list", []) for t, _, p in c.log[1:])


def test_invalid_id_that_is_not_ours_still_fails_the_check(tmp_path):
    class Boom(FakeSearch):
        def get_all(self, path, params=None, *, max_pages=5):
            raise g.GraphError("(#100) Invalid parameter", code=100)

    with pytest.raises(g.GraphError):
        _resolver(Boom(), tmp_path).prefetch(["x"])


def test_unnamed_invalid_id_never_wipes_confirmed_entries(tmp_path):
    store = _store(tmp_path)
    for i, t in enumerate(("alpha", "beta", "gamma")):
        store.put(t, id=f"600300000000{i}", type="interests", name=t)

    class Unnamed(FakeSearch):
        def get_all(self, path, params=None, *, max_pages=5):
            if (params or {}).get("interest_fbid_list"):
                raise g.GraphError("(#100) Invalid id", code=100)
            return super().get_all(path, params, max_pages=max_pages)

    with pytest.raises(g.GraphError):
        tr.TermResolver(Unnamed(), store).prefetch(["alpha", "beta", "gamma"])
    assert len(store.entries()) == 3


# ───────── категория Meta в скобках: «Swing trading» == «swing trading (investing)» ─────────

def test_a_term_matches_the_interest_that_only_adds_a_category_in_brackets(tmp_path):
    c = FakeSearch(interests={"Swing trading": [{"id": "1", "name": "swing trading (investing)"},
                                                {"id": "2", "name": "Swing Trading Academy"}]})
    res = _one(_resolver(c, tmp_path), "Swing trading")
    assert res["state"] == "exact"
    assert res["picks"] == [{"id": "1", "type": "interests", "name": "swing trading (investing)"}]


def test_two_interests_with_the_same_base_name_are_left_to_the_human(tmp_path):
    c = FakeSearch(interests={"Apple": [{"id": "1", "name": "Apple (fruit)"}, {"id": "2", "name": "Apple (company)"}]})
    res = _one(_resolver(c, tmp_path), "Apple")
    assert res["state"] != "exact" and res["picks"] == []
    assert {x["id"] for x in res["candidates"]} == {"1", "2"}


def test_the_bracketed_name_outranks_other_names_that_merely_contain_the_words():
    assert tr.score("Financial market", "Financial market (investing)") > tr.score("Financial market", "Dubai Financial Market")
    assert tr.score("Wealth management", "Wealth management (banking)") > tr.score("Wealth management",
                                                                                   "Morgan Stanley Wealth Management")


def test_a_name_that_is_only_brackets_is_not_emptied():
    assert tr.base_name("(investing)") == tr.norm("(investing)")


# ───────── поиск окна Detailed targeting (act_X/targetingsearch) ─────────

ACT_ID = "act_123"


class FakeAccountSearch(FakeSearch):
    """+ act_X/targetingsearch: строки со своим type, как отдаёт Meta."""

    def __init__(self, *, account=None, refuse=False, fail_code=None, **kw):
        super().__init__(**kw)
        self.account = account or {}          # q -> [{id,name,type}]
        self.refuse = refuse
        self.fail_code = fail_code            # иной код Graph (например 100) вместо отказа по правам

    def get_all(self, path, params=None, *, max_pages=5):
        if path == f"/{ACT_ID}/targetingsearch":
            self.log.append(("targetingsearch", max_pages, dict(params)))
            self.calls += 1
            if self.refuse:
                raise g.GraphError("(#10) Permission Denied", code=10)
            if self.fail_code is not None:
                raise g.GraphError("(#100) Invalid parameter act_999888777 access_token=EAAB-SECRET", code=self.fail_code)
            return list(self.account.get(params["q"], []))
        return super().get_all(path, params, max_pages=max_pages)


def test_an_interest_only_the_ads_manager_search_knows_is_found(tmp_path):
    c = FakeAccountSearch(
        interests={"Real estate investing": [{"id": "1", "name": "Real Estate Investment Network"}]},
        account={"Real estate investing": [{"id": "7", "name": "Real estate investing", "type": "interests"}]})
    res = _one(_resolver(c, tmp_path, act=ACT_ID), "Real estate investing")
    assert res["state"] == "exact"
    assert res["picks"] == [{"id": "7", "type": "interests", "name": "Real estate investing"}]


def test_the_ads_manager_search_is_asked_only_after_adinterest_misses(tmp_path):
    c = FakeAccountSearch(interests={"Yoga": [{"id": "1", "name": "Yoga"}]},
                          account={"Yoga": [{"id": "1", "name": "Yoga", "type": "interests"}]})
    assert _one(_resolver(c, tmp_path, act=ACT_ID), "Yoga")["state"] == "exact"
    assert "targetingsearch" not in c.types()


def test_a_refused_ads_manager_search_is_a_warning_not_an_error(tmp_path):
    c = FakeAccountSearch(refuse=True, interests={"Real estate investing": []})
    r = _resolver(c, tmp_path, act=ACT_ID)
    res = _one(r, "Real estate investing")
    assert res["state"] == "unresolved"
    assert any("ad account targeting search (targetingsearch)" in w for w in r.warnings())


def test_without_an_account_the_ads_manager_search_is_not_made(tmp_path):
    c = FakeAccountSearch(interests={"Real estate investing": []},
                          account={"Real estate investing": [{"id": "7", "name": "Real estate investing",
                                                              "type": "interests"}]})
    assert _one(_resolver(c, tmp_path), "Real estate investing")["state"] == "unresolved"
    assert "targetingsearch" not in c.types()


def test_rows_of_other_types_are_never_picked(tmp_path):
    """ACL-2499: берутся только interests и behaviors; чужой тип, пустой type и отсутствие type - нет."""
    rows = [{"id": str(i), "name": "Yoga mats", "type": t} for i, t in
            enumerate(("work_positions", "demographics", "education_schools", "", None, "Interests"), start=10)]
    rows.append({"id": "99", "name": "Yoga mats"})                       # поля type нет вовсе
    c = FakeAccountSearch(interests={"Yoga mats": []}, account={"Yoga mats": rows})
    res = _one(_resolver(c, tmp_path, act=ACT_ID), "Yoga mats")
    assert res["state"] == "unresolved" and res["picks"] == [] and res["candidates"] == []
    assert "targetingsearch" in c.types()                                  # поиск был, строки отвергнуты


def test_acl2668_many_terms_with_the_account_search_all_resolve_in_one_pass(tmp_path):
    c = FakeAccountSearch()
    r = _resolver(c, tmp_path, act=ACT_ID)
    names = [f"Topic number {i}" for i in range(30)]
    r.prefetch(names)
    out = [r.resolve(n) for n in names]
    assert {x["state"] for x in out} == {"unresolved"}
    assert not any(x["reason"] == tr.UNKNOWN_MESSAGE for x in out)
    assert c.types().count("targetingsearch") == 30


def test_eight_terms_found_nowhere_are_not_unknown_when_interest_search_reads_two_pages(tmp_path):
    names = [f"Zzq{i} Wxv{i}" for i in range(8)]
    far = [{"id": str(n), "name": f"Unrelated thing {n}"} for n in range(6)]       # 6 строк = 2 страницы
    c = FakeAccountSearch(interests={n: far for n in names})
    r = _resolver(c, tmp_path, act=ACT_ID)
    r.prefetch(names)
    out = [r.resolve(n) for n in names]
    assert [x["state"] for x in out] == ["unresolved"] * 8
    assert not any(x["reason"] == tr.UNKNOWN_MESSAGE for x in out)
    assert c.types().count("targetingsearch") == 8


def test_the_read_context_names_the_targetingsearch_operation():
    ctx = g._read_context(f"/{ACT_ID}/targetingsearch", {"q": "secret term", "limit": 50})
    assert ctx == {"method": "GET", "operation": "targetingsearch"}
    assert g._read_context("/act_1/targetingsearch/../x", None)["operation"] == "unknown"


def test_any_error_of_the_ads_manager_search_is_a_warning_and_the_interest_result_stays(tmp_path):
    c = FakeAccountSearch(fail_code=100, interests={"Real estate investing": [
        {"id": "1", "name": "Real estate investors"}, {"id": "2", "name": "Real Estate Investment Network"}]})
    r = _resolver(c, tmp_path, act=ACT_ID)
    res = _one(r, "Real estate investing")
    assert res["candidates"]       # результат поиска интересов не потерян
    warns = r.warnings()
    assert any("ad account targeting search (targetingsearch)" in w for w in warns)
    text = " ".join(warns)
    assert "act_999888777" not in text and "EAAB" not in text and "access_token" not in text
    assert "100" not in text
    before = c.types().count("targetingsearch")
    r.resolve("Another topic")
    assert c.types().count("targetingsearch") == before        # уже отказано в задании: повторов нет


def test_a_failed_ads_manager_search_for_an_unmatched_term_names_it_in_the_reason(tmp_path):
    c = FakeAccountSearch(fail_code=100, interests={"Qwertyuiop": []})
    r = _resolver(c, tmp_path, act=ACT_ID)
    res = _one(r, "Qwertyuiop")
    assert res["state"] == "unresolved"
    assert "ad account targeting search" in res["reason"] and "failed" in res["reason"]


def test_an_error_of_a_required_search_still_fails(tmp_path):
    class Broken(FakeAccountSearch):
        def get_all(self, path, params=None, *, max_pages=5):
            if path == "/search" and params.get("type") == "adinterest":
                raise g.GraphError("(#100) bad", code=100)
            return super().get_all(path, params, max_pages=max_pages)

    r = _resolver(Broken(), tmp_path, act=ACT_ID)
    with pytest.raises(g.GraphError):
        _one(r, "Anything")


# ───────────────────── ACL-2925 round 3: equal after normalisation, or removed ─────────────────────

@pytest.mark.parametrize("term,name", [
    ("Hiking", "Biking"), ("Coffee", "Toffee"), ("Ski", "Skin"), ("Cars", "Cards"), ("VR", "VRV"),
    ("C++", "C+"), ("Mac", "Macy"), ("Golf", "Golfe"), ("Dating", "Rating"),
    ("Stock market", "Stock market crash"), ("Real estate", "Real estate agent"),
    ("Stock trading", "Stock trading app"), ("Forex trading", "Forex trading scams"), ("yoga", "Hot Yoga"),
    ("The Wall Street Journal", "The Wall"), ("Portfolio management", "Management"),
    ("Financial Times", "Financial"), ("Harvard", "Harvard University"),
    # plural-only differences are removals, never picks (ACL-2925 round 4)
    ("Car", "Cares"), ("Plan", "Planes"), ("Jam", "James"), ("Merced", "Mercedes"), ("Glass", "Glas"),
    ("Paris", "Pari"), ("News", "New"), ("New", "News"), ("Cares", "Car"), ("Planes", "Plan"),
    ("James", "Jam"), ("Mercedes", "Merced"), ("Glas", "Glass"), ("Pari", "Paris"),
    ("Doctor", "Doctors"), ("Software engineer", "Software Engineers"), ("Box", "Boxes"),
    # the suffix list is applied to the candidate only
    ("The Co.", "The"), ("Acme Inc", "Acme"),
])
def test_a_similar_but_different_name_is_never_used(tmp_path, term, name):
    r, spec, store = _settle(tmp_path, term, {term: [{"id": "1", "name": name}]})
    assert spec == [] and store.entries() == []
    assert r.targeting_notes()[0].startswith(f"Removed '{term}': Meta has no match on this account")
    assert name in r.targeting_notes()[0], "the owner sees what Meta offered"


def test_bloomberg_is_still_used_when_bloomberg_terminal_is_also_offered(tmp_path):
    r, spec, store = _settle(tmp_path, "Bloomberg", {"Bloomberg": [{"id": "1", "name": "Bloomberg L.P."},
                                                                  {"id": "2", "name": "Bloomberg Terminal"}]})
    assert spec == [{"interests": [{"id": "1", "name": "Bloomberg L.P."}]}]


@pytest.mark.parametrize("term,name", [
    ("Investing", "Investing.com"), ("Bloomberg", "Bloomberg L.P."), ("E*TRADE", "E-Trade"), ("e-trade", "E*TRADE"),
    ("INVESTING", "Investing.com"), ("Acme", "Acme Inc."), ("Acme", "Acme Corporation"),
])
def test_a_name_equal_after_normalisation_is_used_and_remembered(tmp_path, term, name):
    r, spec, store = _settle(tmp_path, term, {term: [{"id": "7", "name": name}]})
    assert spec == [{"interests": [{"id": "7", "name": name}]}]
    assert r.targeting_notes() == [f"Used '{name}' for '{term}'"] and store.get(term)["id"] == "7"


def test_c_plus_plus_c_sharp_and_c_stay_distinct(tmp_path):
    for term, others in (("C++", ["C", "C+", "C#"]), ("C#", ["C", "C+", "C++"]), ("C", ["C+", "C++", "C#"])):
        for other in others:
            assert tr.match_key(term) != tr.match_key(other, candidate=True), (term, other)
    r, spec, store = _settle(tmp_path, "C++", {"C++": [{"id": "1", "name": "C"}, {"id": "2", "name": "C#"}]})
    assert spec == [] and store.entries() == []


def test_two_different_ids_equal_after_normalisation_are_ambiguous(tmp_path):
    r, spec, store = _settle(tmp_path, "Bloomberg", {"Bloomberg": [{"id": "1", "name": "Bloomberg L.P."},
                                                                  {"id": "2", "name": "Bloomberg Inc"}]})
    assert spec == [] and store.entries() == []
    note = r.targeting_notes()[0]
    assert note.startswith("Removed 'Bloomberg': several possible matches (") and "Bloomberg L.P." in note and "Bloomberg Inc" in note


def test_the_removal_note_names_at_most_three_candidates(tmp_path):
    r, spec, _ = _settle(tmp_path, "Stock", {"Stock": [{"id": str(i), "name": f"Stock thing {i}"} for i in range(1, 6)]})
    assert spec == [] and r.targeting_notes()[0].count(" [interests]") == 3
