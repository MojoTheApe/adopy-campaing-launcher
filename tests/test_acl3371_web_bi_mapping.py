import json

import pytest

from src.analysis_agent import cm_map, web_bi_mapping
from src.web import buyer, buyer_feed, cache


@pytest.fixture
def shared(tmp_path, monkeypatch):
    directory = tmp_path / "shared"
    directory.mkdir()
    monkeypatch.setenv("ACL_SHARED_ENV", str(directory / ".env"))
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.com")
    return directory / web_bi_mapping.FILE_NAME


def publish(path, rows, revision="v1"):
    path.write_text(json.dumps({"schema_version": 1, "revision": revision, "mappings": rows}), encoding="utf-8")


def row(code="101", email="buyer@example.com", name="Synthetic Buyer"):
    return {"cm_id": code, "email": email, "name": name}


def test_fresh_web_users_share_one_mapping(shared, monkeypatch, tmp_path):
    publish(shared, [row(), row("102", "other@example.com", "Other Buyer")])
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "fresh-user"))
    assert buyer.get_selected_cm() == "Synthetic Buyer"
    assert cm_map.load_cm_map() == {"101": "Synthetic Buyer", "102": "Other Buyer"}
    assert buyer_feed._codes() == {"buyer@example.com": "101", "other@example.com": "102"}
    assert not (tmp_path / "fresh-user" / "bi_cm_map.json").exists()
    monkeypatch.setenv("ACL_WEB_USER", "other@example.com")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "another-user"))
    assert buyer.get_selected_cm() == "Other Buyer"
    monkeypatch.setenv("ACL_WEB_USER", "unmapped@example.com")
    assert buyer.default_cm() == ""


def test_mapping_changes_invalidate_report_cache_and_scoped_feed(shared, monkeypatch):
    monkeypatch.setattr(cache.bi_stats, "bi_enabled", lambda: True)
    monkeypatch.setattr(cache.bi_stats, "source_key", lambda: ("bi", "same"))
    publish(shared, [row()])
    key = cache._current_key()
    publish(shared, [row("102", name="Updated Buyer")])
    assert cache._current_key() != key
    assert cm_map.load_cm_map() == {"102": "Updated Buyer"}
    assert buyer_feed._codes() == {"buyer@example.com": "102"}


@pytest.mark.parametrize("rows", [[row(), row("101", "other@example.com", "Other")],
    [row(), row("102", "BUYER@example.com", "Other")],
    [row(), row("102", "other@example.com", "synthetic buyer")],
    [row("invalid")], [row(email="not-an-email")]])
def test_configured_invalid_mapping_never_falls_back(shared, rows, monkeypatch):
    monkeypatch.setenv("MY_CM_NAME", "Legacy Name")
    publish(shared, rows)
    assert cm_map.map_state() == "unusable"
    assert cm_map.load_cm_map() == {}
    assert buyer.default_cm() == ""
    with pytest.raises(ValueError):
        buyer_feed._codes()


def test_legacy_files_preserved_and_desktop_ignores_central(shared, monkeypatch, tmp_path):
    local = tmp_path / "legacy"
    local.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(local))
    target = local / "bi_cm_map.json"
    original = '{"99":"Legacy"}'
    target.write_text(original, encoding="utf-8")
    assert cm_map.load_cm_map() == {"99": "Legacy"}
    publish(shared, [row()])
    assert cm_map.load_cm_map() == {"101": "Synthetic Buyer"}
    monkeypatch.delenv("ACL_WEB_USER")
    assert cm_map.load_cm_map() == {"99": "Legacy"}
    assert target.read_text(encoding="utf-8") == original


def test_permission_filtered_feed_uses_current_authoritative_bindings(shared, monkeypatch):
    publish(shared, [row(), row("102", "other@example.com", "Other Buyer")])
    monkeypatch.setattr(buyer_feed, "_identity", lambda: ("lead@example.com", "synthetic"))
    monkeypatch.setattr(buyer_feed, "_scope", lambda key: ("team_lead", [
        {"email": "buyer@example.com", "manageable": True},
        {"email": "unmapped@example.com", "manageable": True},
        {"email": "other@example.com", "manageable": False},
    ], 200))
    calls = []
    monkeypatch.setattr(buyer_feed.bi_stats, "read_feed", lambda codes, *_: calls.append(codes) or {})
    status, body = buyer_feed.read("", "2026-12-01", "2026-12-02")
    assert status == 200 and calls == [["101"]]
    assert {item["email"]: item["mapped"] for item in body["groups"]} == {
        "buyer@example.com": True, "unmapped@example.com": False}
    assert buyer_feed.read("other@example.com", "2026-12-01", "2026-12-02")[0] == 403
    publish(shared, [row("103")], revision="v2")
    assert buyer_feed.read("", "2026-12-01", "2026-12-02")[0] == 200
    assert calls == [["101"], ["103"]]
    shared.write_text("{broken", encoding="utf-8")
    assert buyer_feed.read("", "2026-12-01", "2026-12-02")[0] == 503
    assert calls == [["101"], ["103"]]


def test_pinned_mapping_prevents_aba_cache_mismatch(shared, monkeypatch):
    monkeypatch.setattr(cache.bi_stats, "bi_enabled", lambda: True)
    monkeypatch.setattr(cache.bi_stats, "source_key", lambda: ("bi", "same"))
    publish(shared, [row()])
    key_a = cache._current_key()
    with web_bi_mapping.pinned():
        publish(shared, [row("102", name="Changed")])
        assert cache._current_key() == key_a
        assert cm_map.load_cm_map() == {"101": "Synthetic Buyer"}
        publish(shared, [row()])
    assert cache._current_key() == key_a
    assert cm_map.load_cm_map() == {"101": "Synthetic Buyer"}


def test_renamed_saved_label_uses_current_identity_without_mutation(shared, monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(workspace))
    publish(shared, [row()])
    buyer.set_selected_cm("Synthetic Buyer")
    assert buyer.get_selected_cm() == "Synthetic Buyer"
    publish(shared, [row(name="Renamed Buyer")], revision="v2")
    assert buyer.get_selected_cm() == "Renamed Buyer"
    assert (workspace / "selected_cm.txt").read_text(encoding="utf-8") == "Synthetic Buyer"


def test_actual_report_build_keeps_cache_key_and_aba_map_identical(shared, monkeypatch):
    import pandas as pd

    monkeypatch.setattr(cache.bi_stats, "bi_enabled", lambda: True)
    monkeypatch.setattr(cache.bi_stats, "source_key", lambda: ("bi", "same"))
    monkeypatch.setattr(cache.bi_stats, "known_revision", lambda: "same")
    monkeypatch.setattr(cache, "rebuild_deferred", lambda: False)
    monkeypatch.setattr(cache, "_notify_new_source", lambda key: None)
    publish(shared, [row()])
    key_a = cache._current_key()
    calls = []

    def build(**options):
        publish(shared, [row("102", name="Changed")], revision="v2")
        labels = cm_map.load_cm_map()
        calls.append(labels)
        publish(shared, [row()])
        frame = pd.DataFrame()
        frame.attrs["stats_source"] = "bi"
        return {"mapping": labels}, frame, []

    monkeypatch.setattr(cache, "load_morning_report", build)
    cache.cache_clear()
    try:
        report, _, _ = cache.get_cached_report(my_cm="Synthetic Buyer")
        assert report["mapping"] == {"101": "Synthetic Buyer"}
        assert cache.entry_source_key() == key_a
        assert cache.get_cached_report(my_cm="Synthetic Buyer")[0]["mapping"] == report["mapping"]
        assert calls == [{"101": "Synthetic Buyer"}]
    finally:
        cache.cache_clear()
