"""Аккаунт, убранный кнопкой Remove, не должен быть в билдере (ACL-2495, ACL-3601)."""
from __future__ import annotations

import pytest

from src.analysis_agent import morning_service as ms
from src.web import user_accounts


@pytest.fixture(autouse=True)
def _machine(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("config.paths.get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(user_accounts, "load_key", lambda: "")
    monkeypatch.setattr("src.web.user_accounts.me", lambda: "buyer@adopy.test")   # a removal belongs to a person


def _rows(*labels):
    return [{"account_label": label, "alias": label, "country_code": "KW"} for label in labels]


def _labels(rows):
    return sorted(r["account_label"] for r in rows)


def test_removed_account_is_not_in_the_builder():
    user_accounts.remove_accounts(["FacebookMKTOBFLV97 KW"])
    out = ms._drop_removed_accounts(_rows("facebookmktobflv97  kw", "W72 KW", "Other"))
    assert _labels(out) == ["Other", "W72 KW"]


def test_an_account_added_again_is_listed_again():
    user_accounts.remove_accounts(["W72 KW"])
    user_accounts.restore(["W72 KW"])
    assert _labels(ms._drop_removed_accounts(_rows("W72 KW", "Other"))) == ["Other", "W72 KW"]


def test_accounts_never_removed_are_unchanged():
    rows = _rows("A", "B")
    assert ms._drop_removed_accounts(rows) == rows
