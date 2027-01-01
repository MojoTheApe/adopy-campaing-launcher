"""Remove = remove from ACL: the map row is gone and the account is in no list until it is added again."""
import csv

import pytest
from fastapi.testclient import TestClient

from src.web import user_accounts


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(user_accounts, "load_key", lambda: "")
    monkeypatch.setattr("src.web.user_accounts.me", lambda: "buyer@adopy.test")   # a removal belongs to a person
    path = tmp_path / "ad_account_map.csv"
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account_name", "ad_account_id"])
        w.writeheader()
        w.writerow({"account_name": "Acc One", "ad_account_id": "act_1234567890"})
    monkeypatch.setattr("src.web.app.get_ad_account_map_path", lambda: str(path))
    from src.web import app as web

    return TestClient(web.app, base_url="http://localhost"), path


def test_remove_drops_the_row_and_the_account(client):
    c, path = client
    r = c.post("/account-map-remove", json={"account_name": "Acc One"}).json()
    assert r["ok"] and r["removed"] == ["Acc One"]
    assert "Acc One" not in path.read_text(encoding="utf-8")
    assert user_accounts.is_removed("acc one")
    assert r["waiting"] == ["Acc One"], "not signed in: the removal waits for the Hub"


def test_an_account_with_no_map_row_is_removed_too(client):
    c, _ = client
    r = c.post("/account-map-remove", json={"account_name": "Sheet Only"}).json()
    assert r["ok"] and r["removed"] == [] and r["missing"] == ["Sheet Only"]
    assert user_accounts.is_removed("Sheet Only")


def test_saving_the_account_again_brings_it_back(client):
    c, _ = client
    c.post("/account-map-remove", json={"account_name": "Acc One"})
    assert c.post("/account-map-patch", json={"account_name": "Acc One"}).json()["ok"]
    assert not user_accounts.is_removed("Acc One")
