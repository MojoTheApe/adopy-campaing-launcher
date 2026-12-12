"""ACL-3164 (T2): the DEV Campaign Manager list of LP duplication has no names in the repo.

The optional machine file wins; else the list is derived from the BI manager map ("First Last" ->
"first.last"); else it is empty ("not set up"). PROD (ACL-3189) is untouched. Generic names only.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from config import paths
from src.web import limited_qa
from tests.conftest import GENERIC_CM_NAMES, write_cm_map
from tests.test_limited_qa import enable

NOT_SET_UP = "This Campaign Manager is not set up for LP duplication yet."
NO_LIST = "LP duplication has no Campaign Manager list on this computer"


def _dev_file(value=None, raw: bytes | None = None) -> Path:
    path = Path(paths.get_limited_qa_dev_requesters_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw if raw is not None else json.dumps(value).encode("utf-8"))
    return path


def _submission(requester: str) -> dict:
    return {"source_urls": ["https://source.example/landing"], "target_domain": "domain.example",
            "country": "Mexico", "facebook_account": None, "requester_id": requester}


def test_the_code_table_is_gone():
    assert not hasattr(limited_qa, "REQUESTER_IDS")


def test_dev_file_path_is_in_the_machine_config_folder():
    path = Path(paths.get_limited_qa_dev_requesters_path())
    assert path.parent == Path(paths.get_local_config_dir())
    assert path.name == "limited_qa_dev_requesters.json"


def test_dev_list_is_derived_from_the_map(generic_cm_map):
    table = limited_qa.dev_requesters()
    assert table == {name: ".".join(name.split()).lower() for name in GENERIC_CM_NAMES.values()}
    assert table["Alex Alpha"] == "alex.alpha"
    row = limited_qa.normalize_submission(_submission("Alex Alpha"), known_requesters=["Alex Alpha"])
    assert row["requester_id"] == "alex.alpha"


def test_names_that_are_not_two_plain_words_are_skipped_and_counted(caplog):
    write_cm_map({"1005": "Alex Alpha", "1107": "Blake", "1108": "Casey Van Charlie", "1109": "Drew D3lta",
                  "1003": "Émery Echo", "4006": "Finley-Foxtrot"})
    with caplog.at_level(logging.INFO, logger=limited_qa.__name__):
        assert limited_qa.dev_requesters() == {"Alex Alpha": "alex.alpha"}
    assert "5 BI map names are not in the DEV list" in caplog.text
    for skipped in ("Blake", "Casey", "Drew", "Emery", "Émery", "Finley"):
        assert skipped not in caplog.text


def test_no_map_and_no_file_is_an_empty_list_and_dev_stays_on(monkeypatch):
    enable(monkeypatch)
    assert limited_qa.dev_requesters() == {}
    assert limited_qa.load_config().environment == "dev"
    assert limited_qa.availability()["enabled"] is True
    # review F1: the message names the missing list of this computer, not the chosen CM
    with pytest.raises(limited_qa.LimitedQaValidationError, match=NO_LIST):
        limited_qa.normalize_submission(_submission("Alex Alpha"), known_requesters=["Alex Alpha"])


def test_a_valid_dev_file_wins_over_the_map(generic_cm_map):
    _dev_file({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "kim.lima.dev"}]})
    assert limited_qa.dev_requesters() == {"Kim Lima": "kim.lima.dev"}
    row = limited_qa.normalize_submission(_submission("Kim Lima"), known_requesters=["Kim Lima"])
    assert row["requester_id"] == "kim.lima.dev"
    with pytest.raises(limited_qa.LimitedQaValidationError, match=NOT_SET_UP):
        limited_qa.normalize_submission(_submission("Alex Alpha"), known_requesters=["Alex Alpha"])


@pytest.mark.parametrize("raw, problem", [
    (b"{not json", "it is not JSON"),
    (json.dumps({"version": 2, "requesters": []}).encode(), "its version is not 1"),
    (json.dumps({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "a"},
                                              {"name": "kim lima", "requester_id": "b"}]}).encode(),
     "repeats a name"),
    (b" " * (64 * 1024 + 1), "larger than 64 KiB"),
], ids=["json", "version", "duplicate", "size"])
def test_an_invalid_dev_file_turns_dev_off_and_never_logs_a_value(monkeypatch, caplog, generic_cm_map, raw, problem):
    enable(monkeypatch)
    path = _dev_file(raw=raw)
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        with pytest.raises(limited_qa.LimitedQaConfigError, match="DEV Campaign Manager list is invalid"):
            limited_qa.dev_requesters()
        with pytest.raises(limited_qa.LimitedQaConfigError, match="DEV Campaign Manager list is invalid"):
            limited_qa.load_config()
    state = limited_qa.availability()
    assert state["enabled"] is False and "DEV Campaign Manager list is invalid" in state["reason"]
    assert problem in caplog.text and str(path) in caplog.text
    assert "Kim Lima" not in caplog.text and "kim lima" not in caplog.text and "Alex" not in caplog.text


def test_retry_keeps_a_stored_id_of_the_current_list_and_refuses_an_unknown_one(generic_cm_map):
    """Q3: a Retry (``known=None``) of an old DEV request resends an id of today's list unchanged; an id
    that is no longer in the list (a person without a BI code) is "not set up"."""
    row = limited_qa.normalize_submission(_submission("alex.alpha"), known_requesters=None)
    assert row["requester_id"] == "alex.alpha"
    with pytest.raises(limited_qa.LimitedQaValidationError, match=NOT_SET_UP):
        limited_qa.normalize_submission(_submission("lee.mike"), known_requesters=None)


def test_requester_name_resolves_through_the_derived_list(generic_cm_map):
    assert limited_qa.requester_name("blake.bravo", "dev") == "Blake Bravo"
    assert limited_qa.requester_name("nobody.here", "dev") is None


def test_dev_and_prod_lists_never_read_each_other(monkeypatch, generic_cm_map):
    _dev_file({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "kim.lima.dev"}]})
    monkeypatch.setattr(limited_qa, "_prod_requesters_cache", None)
    with pytest.raises(limited_qa.LimitedQaConfigError, match="PROD Campaign Manager list"):
        limited_qa.prod_requesters()  # no PROD file: the DEV file is not used
    prod = Path(paths.get_limited_qa_prod_requesters_path())
    prod.write_text(json.dumps({"version": 1, "requesters": [{"name": "Pat Papa", "requester_id": "PP-1"}]}),
                    encoding="utf-8")
    assert limited_qa.prod_requesters() == {"Pat Papa": "PP-1"}
    assert limited_qa.dev_requesters() == {"Kim Lima": "kim.lima.dev"}
    Path(paths.get_limited_qa_dev_requesters_path()).unlink()
    assert "Pat Papa" not in limited_qa.dev_requesters()


def test_a_map_loader_that_raises_gives_an_empty_dev_list(monkeypatch, generic_cm_map):
    from src.analysis_agent import cm_map

    monkeypatch.setattr(cm_map, "load_cm_map", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert limited_qa.dev_requesters() == {}


def test_buyer_names_come_from_the_map_once_per_call(monkeypatch, generic_cm_map):
    from src.analysis_agent import cm_map

    calls = []
    real = cm_map.load_cm_map
    monkeypatch.setattr(cm_map, "load_cm_map", lambda *a, **k: calls.append(1) or real(*a, **k))
    rows = [{"request_id": f"r{i}", "keitaro": {"requester_id": code}} for i, code in enumerate(("1005", "1107"))]
    out = limited_qa.with_buyers(rows)
    assert [(r["buyer_code"], r["buyer_name"]) for r in out] == [("1005", "Alex Alpha"), ("1107", "Blake Bravo")]
    assert len(calls) == 1


def test_buyer_names_are_empty_without_a_map():
    out = limited_qa.with_buyers([{"request_id": "r1", "keitaro": {"requester_id": "1005"}}])
    assert (out[0]["buyer_code"], out[0]["buyer_name"]) == ("1005", "")


def test_dev_file_changes_are_picked_up_without_a_restart(monkeypatch, caplog, generic_cm_map):
    """valid -> changed -> invalid -> deleted: each state is read once; invalid logs once; deleted = the map."""
    enable(monkeypatch)
    path = _dev_file({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "kim.lima.dev"}]})
    assert limited_qa.dev_requesters() == {"Kim Lima": "kim.lima.dev"}
    import os
    path.write_text(json.dumps({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "kim.lima.de2"}]}),
                    encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert limited_qa.dev_requesters() == {"Kim Lima": "kim.lima.de2"}
    path.write_bytes(b"{broken")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        for _ in range(3):
            assert limited_qa.availability()["enabled"] is False
    assert caplog.text.count("DEV Campaign Manager list") == 1
    path.unlink()
    assert limited_qa.dev_requesters()["Alex Alpha"] == "alex.alpha"
    assert limited_qa.availability()["enabled"] is True


def test_a_broken_map_loader_is_logged_once_per_kind(monkeypatch, caplog, generic_cm_map):
    from src.analysis_agent import cm_map

    monkeypatch.setattr(cm_map, "load_cm_map", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        for _ in range(3):
            assert limited_qa.dev_requesters() == {}
    assert caplog.text.count("could not be read for the DEV list (RuntimeError)") == 1


def test_a_fixed_dev_file_turns_dev_back_on_without_a_restart(monkeypatch, generic_cm_map):
    import os
    enable(monkeypatch)
    path = _dev_file(raw=b"{broken")
    with pytest.raises(limited_qa.LimitedQaConfigError):
        limited_qa.load_config()
    st = path.stat()
    _dev_file({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "kim.lima.dev"}]})
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    assert limited_qa.load_config().environment == "dev"
    assert limited_qa.availability()["enabled"] is True


def test_an_invalid_dev_file_never_turns_prod_off(monkeypatch):
    from tests.test_limited_qa_prod_3189 import enable_prod, write_mapping

    enable_prod(monkeypatch)
    monkeypatch.setattr(limited_qa, "_prod_requesters_cache", None)
    write_mapping()
    _dev_file(raw=b"{not json")
    assert limited_qa.load_config().environment == "prod"
    assert limited_qa.availability()["enabled"] is True


def test_an_unreadable_dev_file_turns_dev_off_not_missing(monkeypatch, caplog, generic_cm_map):
    target = Path(paths.get_limited_qa_dev_requesters_path())
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if Path(self) == target:
            raise PermissionError(13, "denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        with pytest.raises(limited_qa.LimitedQaConfigError, match="DEV Campaign Manager list is invalid"):
            limited_qa.dev_requesters()
    assert "cannot be read (PermissionError)" in caplog.text


def test_the_returned_list_is_a_copy(generic_cm_map):
    _dev_file({"version": 1, "requesters": [{"name": "Kim Lima", "requester_id": "kim.lima.dev"}]})
    table = limited_qa.dev_requesters()
    table["X Y"] = "x.y"
    assert "X Y" not in limited_qa.dev_requesters()
