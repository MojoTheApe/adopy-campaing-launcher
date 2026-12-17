"""ACL-3131: одинаковые кампании одной формы публикуются как «X» и «X copy N», а не ошибка ACL-1768.

Билдер нумерует вторую карточку сам (как ⧉ Duplicate, ACL-3085) и сохраняет номер; сервер
повторяет то же правило только для старых сохранённых черновиков, где двойники ещё без номера.
Ни Meta, ни браузер, ни сеть: Graph - `FakeMeta` в памяти, сокеты запрещены.
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import graph as g  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta  # noqa: E402


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Ни сокета, ни DNS; квитанции имён - только во временной папке."""
    def refuse(*_a, **_k):
        raise AssertionError("ACL-3131 tests must not touch the network")

    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def loopback_only(real):
        # Windows asyncio открывает пару сокетов через 127.0.0.1 (self-pipe цикла) - только она.
        def connect(self, address, *a, **k):
            host = address[0] if isinstance(address, tuple) and address else ""
            if host not in ("127.0.0.1", "::1"):
                refuse()
            return real(self, address, *a, **k)
        return connect

    monkeypatch.setattr(socket.socket, "connect", loopback_only(real_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", loopback_only(real_connect_ex))
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    # Квитанции имён - во временной папке conftest (у длинного tmp_path под -n путь квитанции
    # не влезает в MAX_PATH); реальная папка ACL сюда не попадает.
    cfg = os.environ.get("ACL_CONFIG_DIR", "")
    assert cfg and os.path.join("AppData", "Local", "ACL") not in cfg, cfg


def _form(*names: str, **over) -> dict:
    f = {"country": "Mexico", "account_label": "Acc", "tracking_link": "https://tkr.example.com/x",
         "camp_count": str(len(names))}
    for i, name in enumerate(names):
        f.update({f"camp_{i}_name": name, f"camp_{i}_ad_count": "1", f"camp_{i}_budget": "20",
                  f"camp_{i}_ad_0_creative_file": f"c{i}.png", f"camp_{i}_ad_0_copy": f"T{i}"})
    f.update(over)
    return f


def _twin_notes(draft) -> list[str]:
    """Только предупреждения ACL-3131: у черновика бывают и другие (ACL-3124 «Tracking link: …»)."""
    return [w for w in draft.warnings if "appears twice in this form" in w]


def _drafts(form: dict):
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts
    from src.web import app as web

    country, label, slots = web._parse_build_upload_form(form)
    return slots_to_campaign_drafts(slots, account_label=label, country=country)


# ───────────────────────────── правило номера ─────────────────────────────

@pytest.mark.parametrize("names, want", [
    (["X", "X"], ["X", "X copy 1"]),
    (["X", "X", "X"], ["X", "X copy 1", "X copy 2"]),
    (["X", "Y", "X", "Y"], ["X", "Y", "X copy 1", "Y copy 1"]),
    # номер ⧉ уже есть в форме - следующий свободный, как cbCopyNumber
    (["X", "X copy 1", "X"], ["X", "X copy 1", "X copy 2"]),
    # «X copy 1» дальше по форме тоже занят: второй «X» его не берёт
    (["X", "X", "X copy 1"], ["X", "X copy 2", "X copy 1"]),
    # набранное руками «X copy 2» уважается: после 2 идёт 3
    (["X", "X copy 2", "X"], ["X", "X copy 2", "X copy 3"]),
    # двойник-копия: «X copy 1» дважды -> вторая «X copy 1 copy 1» (как _resolve_name на кабинете)
    (["X copy 1", "X copy 1"], ["X copy 1", "X copy 1 copy 1"]),
    (["A", "B"], ["A", "B"]),
    (["", ""], ["", ""]),
])
def test_number_twin_names(names, want):
    from src.fb_ads_rpa.build_draft import number_twin_names

    assert number_twin_names(names) == want


def test_names_of_cards_without_ads_are_taken_too():
    # Билдер считает занятыми имена всех карточек; сервер - тоже, включая карточки без объявлений.
    from src.fb_ads_rpa.build_draft import number_twin_names

    assert number_twin_names(["X", "X"], ["X copy 1"]) == ["X", "X copy 2"]
    assert number_twin_names(["X", "X"], ["", "Y"]) == ["X", "X copy 1"]


def test_numbering_is_deterministic_by_card_order():
    from src.fb_ads_rpa.build_draft import number_twin_names

    names = ["X", "Y", "X", "X", "Y"]
    assert number_twin_names(names) == number_twin_names(list(names))
    assert number_twin_names(names) == ["X", "Y", "X copy 1", "X copy 2", "Y copy 1"]


# ───────────────────────────── разбор формы -> черновики ─────────────────────────────

def test_two_identical_campaigns_become_two_drafts_without_errors():
    drafts = _drafts(_form("MX_test", "MX_test"))
    assert [d.name for d in drafts] == ["MX_test", "MX_test copy 1"]
    assert all(d.errors == [] for d in drafts), [d.errors for d in drafts]
    assert not any("Two campaigns are named" in e for d in drafts for e in d.errors)
    # каждая кампания - своё объявление, ничего не склеено
    assert [len(d.ad_sets[0].ads) for d in drafts] == [1, 1]
    assert _twin_notes(drafts[0]) == []
    assert drafts[1].warnings.count(
        "Campaign 'MX_test' appears twice in this form; the second is published as 'MX_test copy 1'.") == 1


def test_a_numbered_twin_from_the_builder_needs_no_server_rename():
    drafts = _drafts(_form("MX_test", "MX_test copy 1"))
    assert [d.name for d in drafts] == ["MX_test", "MX_test copy 1"]
    assert all(_twin_notes(d) == [] for d in drafts)


def test_a_subset_with_only_the_numbered_twin_keeps_its_name():
    # Publish / Check plan может прислать одну карточку: номер приходит в имени, его не теряем
    [d] = _drafts(_form("MX_test copy 1"))
    assert d.name == "MX_test copy 1" and _twin_notes(d) == []


def test_form_warnings_are_deduped_into_draft_warnings():
    from src.fb_ads_rpa.build_draft import slots_to_campaign_drafts

    msg = "Campaign 'A' appears twice in this form; the second is published as 'A copy 1'."
    slot = {"name": "A copy 1", "creative_type": "Image", "creative_file": "a.png", "copy": "T",
            "targeting": "PF", "os": "All", "age": "35", "budget": "20",
            "tracking_link": "https://tkr.example.com/x", "form_warnings": [msg, msg]}
    [d] = slots_to_campaign_drafts([slot, dict(slot, creative_file="b.png", form_warnings=[msg])],
                                   account_label="Acc", country="MX")
    assert d.warnings.count(msg) == 1 and d.errors == []


def test_a_twin_with_several_ad_sets_keeps_its_sets():
    f = _form("MX_test", "MX_test", **{
        "camp_1_adset_count": "2", "camp_1_ad_count": "2",
        "camp_1_ad_0_adset": "0", "camp_1_ad_1_adset": "1",
        "camp_1_ad_1_creative_file": "d.png", "camp_1_ad_1_copy": "T9"})
    a, b = _drafts(f)
    assert (a.name, len(a.ad_sets)) == ("MX_test", 1)
    assert (b.name, len(b.ad_sets)) == ("MX_test copy 1", 2)
    assert a.errors == [] and b.errors == []


def test_other_form_errors_still_reach_the_renamed_twin():
    # ACL-3049: the ad set cap is gone, so an unknown budget type is the stand-in form error.
    a, b = _drafts(_form("MX_test", "MX_test", camp_1_budget_type="weekly"))
    assert b.name == "MX_test copy 1"
    assert any("Unknown budget type" in e for e in b.errors) and a.errors == []


# ───────────────────────────── публикация в FakeMeta ─────────────────────────────

def _creator(meta):
    client = g.GraphClient(meta, allow_writes=True, sleep=lambda s: None, min_interval_s=0.0, max_calls=400)
    facts = cr.preflight_account(client, ACT)
    return cr.CampaignCreator(client, facts, cr.TargetingResolver(client), sleep=lambda s: None), client


def _publishable(tmp_path, name: str, seed: int):
    from src.fb_ads_rpa.draft import CampaignDraft
    from tests.test_acl1768_ad_sets import _ad_set

    return CampaignDraft(name=name, country="MX", account_label="Test", link="https://tkr.example.com/l",
                         language="Spanish", page_id="111", ad_account_id=ACT,
                         ad_sets=[_ad_set(tmp_path, name, seed, 1, adset_index=0)])


def _publish_form(meta, tmp_path, form):
    out = []
    for i, d in enumerate(_drafts(form)):
        creator, _client = _creator(meta)
        out.append(creator.run(cr.plan_from_draft(_publishable(tmp_path, d.name, i))))
    return out


def _campaign_posts(meta):
    return [params["name"] for path, params in meta.posts if path.rsplit("/", 1)[1] == "campaigns"]


def test_two_identical_campaigns_publish_two_campaigns_with_two_receipts(tmp_path):
    from src.fb_api import name_receipt

    meta = FakeMeta()
    first, second = _publish_form(meta, tmp_path, _form("MX_test", "MX_test"))
    assert first.error == "" and second.error == "", (first.error, second.error)
    assert _campaign_posts(meta) == ["MX_test", "MX_test copy 1"]
    assert first.campaign_id and second.campaign_id and first.campaign_id != second.campaign_id
    assert name_receipt.path_for(ACT, "MX_test").exists()
    assert name_receipt.path_for(ACT, "MX_test copy 1").exists()
    for out in (first, second):
        assert all(p["status"] == "PAUSED" for path, p in meta.posts if path.endswith("/campaigns"))


def test_a_retry_of_the_same_form_resumes_each_twin_under_its_own_name(tmp_path):
    meta = FakeMeta()
    first = _publish_form(meta, tmp_path, _form("MX_test", "MX_test"))
    n_posts = len(meta.posts)
    again = _publish_form(meta, tmp_path, _form("MX_test", "MX_test"))
    assert len(meta.posts) == n_posts, "a retry must create nothing new"
    assert [o.campaign_id for o in again] == [o.campaign_id for o in first]
    assert [o.created for o in again] == [{}, {}]


# ───────────────────────────── маршрут ─────────────────────────────

def test_the_preview_route_gets_the_numbered_twin(monkeypatch):
    # Маршрут берёт слоты разбора формы: свой разбор имён дал бы «MX_test» дважды.
    import asyncio

    import httpx

    from src.web import app as web
    from src.web import publish_api

    seen = []
    monkeypatch.setattr(web, "use_rpa_publish", lambda: False)
    monkeypatch.setattr(publish_api, "api_enabled", lambda: False)
    monkeypatch.setattr(web, "preview_jobs", lambda slots, **_k: seen.extend(s["name"] for s in slots) or [])

    async def post():
        transport = httpx.ASGITransport(app=web.app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.post("/preview-publish", data=_form("MX_test", "MX_test"))

    res = asyncio.run(post())
    assert res.status_code == 200, res.text
    assert seen == ["MX_test", "MX_test copy 1"]
