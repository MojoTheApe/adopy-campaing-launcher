"""ACL-2978: чтение проверяет прокси только в слоте самого аккаунта.

Подставные токены и ответы MLX: ни Multilogin, ни Meta.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.analysis_agent import account_spend
from src.fb_ads_rpa import browser
from src.fb_ads_rpa import profile_proxy_gate as gate

PID = "550e8400-e29b-41d4-a716-446655440000"


@pytest.fixture
def asked(monkeypatch):
    gate._ok_cache.clear()
    gate._unknown_cache.clear()
    monkeypatch.delenv("FB_RPA_PROXY_GATE", raising=False)
    monkeypatch.setattr(gate, "_token_for", lambda inst: f"tok-{inst}")
    calls = []

    def fetch(pid, tok):
        calls.append(tok)
        return gate.ProxyConfig(known=False, reason="x")

    monkeypatch.setattr(gate, "fetch_proxy_config", fetch)
    yield calls
    gate._ok_cache.clear()
    gate._unknown_cache.clear()


def _provider(monkeypatch):
    p = browser.MultiloginDirectCDPProvider()
    monkeypatch.setattr(p, "_try_attach_existing", lambda *a, **k: None)
    return p


def test_slot_b_account_asks_one_slot_not_two(monkeypatch, asked):
    _provider(monkeypatch).attach_existing_only(PID, "C:/x", multilogin_instance="B")
    assert asked == ["tok-B"]


def test_slot_a_account_asks_only_a(monkeypatch, asked):
    _provider(monkeypatch).attach_existing_only(PID, "C:/x", multilogin_instance="A")
    assert asked == ["tok-A"]


@pytest.mark.parametrize("slot", ["", "  ", "C", "zz", None])
def test_unknown_slot_still_asks_both(monkeypatch, asked, slot):
    _provider(monkeypatch).attach_existing_only(PID, "C:/x", multilogin_instance=slot)
    assert asked == ["tok-A", "tok-B"]


def test_default_without_the_argument_still_asks_both(monkeypatch, asked):
    _provider(monkeypatch).attach_existing_only(PID, "C:/x")
    assert asked == ["tok-A", "tok-B"]


# --- the dashboard side: the slot of the account entry reaches the provider ---------------

class _Direct:
    def __init__(self):
        self.kw = None

    def attach_existing_only(self, profile_id, user_data_dir, **kw):
        self.kw = kw
        return None


@pytest.mark.parametrize("slot,expected", [("B", "B"), ("b ", "B"), ("A", "A")])
def test_attach_existing_forwards_a_known_slot(slot, expected):
    d = _Direct()
    account_spend._attach_existing(d, PID, "C:/x", new_page=True, instance=slot)
    assert d.kw == {"new_page": True, "multilogin_instance": expected}


@pytest.mark.parametrize("slot", ["", None, "C", "  "])
def test_attach_existing_does_not_forward_an_unknown_slot(slot):
    d = _Direct()
    account_spend._attach_existing(d, PID, "C:/x", new_page=True, instance=slot)
    assert d.kw == {"new_page": True}


def test_attach_open_uses_the_slot_of_the_entry(monkeypatch):
    d = _Direct()
    monkeypatch.setattr(account_spend, "_mlx_profile_dir", lambda pid, folder: "C:/x")
    monkeypatch.setattr(account_spend, "_dir_spellings", lambda udd: ["C:/x"])
    entry = SimpleNamespace(profile_id=PID, folder_id="f", multilogin_instance="B")
    account_spend._attach_open(lambda: d, entry, PID)
    assert d.kw["multilogin_instance"] == "B"


def test_attach_open_for_an_entry_without_a_slot_asks_both(monkeypatch):
    d = _Direct()
    monkeypatch.setattr(account_spend, "_mlx_profile_dir", lambda pid, folder: "C:/x")
    monkeypatch.setattr(account_spend, "_dir_spellings", lambda udd: ["C:/x"])
    entry = SimpleNamespace(profile_id=PID, folder_id="f")   # no multilogin_instance at all
    account_spend._attach_open(lambda: d, entry, PID)
    assert "multilogin_instance" not in d.kw
