"""ACL-3062 x ACL-3248: a joined account (one map row under its KLD_ name) still sends its snapshot under the
name the hub knows (its rule twin). Fake hub, invented names."""
from __future__ import annotations

import logging

from tests.test_account_snapshot import D0, Hub, acc, book, item, local, rows_of, send, synced  # noqa: F401

MAP, HUB = "KLD_BFM_901", "FacebookMKTOBFM901"


def test_rule_twin_is_sent_under_the_hubs_name(local):
    synced(local, [HUB])
    hub = Hub([acc(HUB)])
    df = book((D0, "Peru", MAP, 7.0, 2, 1))
    out = send(local, hub, [item(MAP)], df=df)
    assert out["status"] == "sent"
    today = [r for r in rows_of(hub) if r["day"] == D0]
    assert [r["account_name"] for r in today] == [HUB]
    assert today[0]["spend"] == 7.0, "numbers are still read under the map row's own name"


def test_account_without_twin_is_unchanged(local):
    synced(local, ["KLD_BFM_905", "Plain 1"])
    hub = Hub([acc("KLD_BFM_905"), acc("Plain 1")])
    send(local, hub, [item("KLD_BFM_905"), item("Plain 1"), item("KLD_BFM_906")], df=book())
    assert {r["account_name"] for r in rows_of(hub)} == {"KLD_BFM_905", "Plain 1"}


def test_ambiguous_twin_is_not_sent_and_logged(local, caplog):
    synced(local, ["FacebookMKTOBFM901 EC", "FacebookMKTOBFM901 SV"])
    hub = Hub([acc("FacebookMKTOBFM901 EC"), acc("FacebookMKTOBFM901 SV")])
    with caplog.at_level(logging.WARNING):
        out = send(local, hub, [item(MAP)], df=book())
    assert out["status"] == "unchanged" and hub.posts == []
    assert "more than one" in caplog.text and MAP in caplog.text


def test_a_shared_first_word_without_a_rule_is_not_a_twin(local):
    synced(local, ["Plain1"])
    hub = Hub([acc("Plain1")])
    out = send(local, hub, [item("Plain1 EC")], df=book())   # "Plain1 EC" has the hub name as its first word
    assert out["status"] == "unchanged" and hub.posts == []
