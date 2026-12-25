"""Archive authority survives stale clients, deletion, retries and admission races."""
import threading

import pytest

from src.web import builder_drafts as drafts, builder_lifecycle as life

KEY = "saudi-arabia|Demo"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("src.web.buyer.default_cm", lambda: "Alice")
    monkeypatch.setattr("src.web.buyer.get_selected_cm", lambda: "Alice")


def seed(buyer="Alice"):
    data = {"v": 4, "forms": {KEY: {"touched": 1, "tracking": "", "campaigns": [
        {"id": cid, "fields": {"name": cid}, "shown": {}, "ads": 1, "touched": 1}
        for cid in ("c1", "c2")]}}}
    drafts.save("keep", 1, data, buyer=buyer)
    return data


def change(state="archived", revision=0, cid="c1", buyer="Alice", busy=lambda: False):
    return life.change(buyer, [{"key": KEY, "id": cid, "revision": revision}], state, is_busy=busy)


def payload(ids=("c1",), buyer="Alice"):
    return {"builder_buyer": buyer, "camp_count": str(len(ids)),
            **{f"camp_{i}_builder_id": cid for i, cid in enumerate(ids)}}


def check(form):
    with life.admission():
        life.check_publication(form, "Demo", "Saudi Arabia")


def test_stale_old_client_can_edit_content_but_cannot_restore_archive():
    stale = seed()
    change()
    stale["forms"][KEY]["campaigns"][0].update(touched=9999999999999)
    stale["forms"][KEY]["campaigns"][0]["fields"]["name"] = "Edited elsewhere"
    accepted, doc = drafts.save("keep", 9999999999999, stale, buyer="Alice")
    assert not accepted
    assert doc["data"]["forms"][KEY]["campaigns"][0]["fields"]["name"] == "Edited elsewhere"
    assert doc["data"]["lifecycle"][KEY + "#c1"] == {"state": "archived", "revision": 1}
    with pytest.raises(life.Conflict, match="archived"):
        check(payload())
    check(payload(("c2",)))


@pytest.mark.parametrize("whole_form", [False, True])
def test_tombstone_cannot_erase_archive_publication_fence(whole_form):
    stale = seed()
    change()
    stale["removed"] = {KEY if whole_form else KEY + "#c1": 9999999999999}
    drafts.save("keep", 9999999999999, stale, buyer="Alice")
    with pytest.raises(life.Conflict):
        check(payload())
    with pytest.raises(life.Conflict, match="removed"):
        change("active", 1)


@pytest.mark.parametrize("form", [
    {"camp_count": "1"}, payload(("",)), payload(("c2", "")), payload(("c2", "c2")),
])
def test_missing_or_partial_identities_fail_closed(form):
    seed()
    change()
    with pytest.raises(life.Conflict):
        check(form)


def test_old_tab_after_selected_buyer_changes_cannot_bypass_archive(monkeypatch):
    seed()
    seed("Bob")
    change()
    monkeypatch.setattr("src.web.buyer.get_selected_cm", lambda: "Bob")
    with pytest.raises(life.Conflict):
        check({"camp_count": "1"})
    check(payload(buyer="Bob"))
    assert "lifecycle" not in drafts.load("Bob")["keep"]["data"]


def test_restore_is_explicit_versioned_and_lost_response_is_idempotent():
    seed()
    first = change()
    retry = change()
    assert retry == first
    restored = change("active", 1)
    assert restored["data"]["lifecycle"][KEY + "#c1"] == {"state": "active", "revision": 2}
    check(payload())
    with pytest.raises(life.Conflict, match="another tab"):
        change(revision=0)


def test_batch_conflict_does_not_apply_any_other_transition():
    seed()
    change()
    with pytest.raises(life.Conflict):
        life.change("Alice", [{"key": KEY, "id": "c1", "revision": 0},
                              {"key": KEY, "id": "c2", "revision": 99}], "archived", is_busy=lambda: False)
    assert KEY + "#c2" not in drafts.load("Alice")["keep"]["data"]["lifecycle"]


def test_regular_save_cannot_forge_lifecycle_even_on_first_save():
    data = seed()
    data["lifecycle"] = {KEY + "#c1": {"state": "archived", "revision": 900}}
    data["forms"][KEY]["campaigns"][0]["lifecycle"] = data["lifecycle"][KEY + "#c1"]
    drafts.save("keep", 2, data, buyer="Bob")
    stored = drafts.load("Bob")["keep"]["data"]
    assert "lifecycle" not in stored
    assert "lifecycle" not in stored["forms"][KEY]["campaigns"][0]


def test_corrupt_registry_blocks_archive_and_publication(tmp_path):
    seed()
    change()
    (tmp_path / "builder_lifecycle.json").write_text("broken", encoding="utf-8")
    with pytest.raises(life.Conflict, match="archive state"):
        check(payload())
    with pytest.raises(life.Conflict):
        change("active", 1)
    with pytest.raises(life.Conflict):
        check({"camp_count": "1"})


@pytest.mark.parametrize('value', ['true', 'NaN', 'Infinity', '-Infinity'])
def test_invalid_registry_timestamp_does_not_commit_a_save(tmp_path, value):
    data = seed()
    change()
    before = (tmp_path / 'builder_drafts.json').read_bytes()
    (tmp_path / 'builder_lifecycle.json').write_text('{"saved_at":' + value + ',"entries":{}}', encoding='utf-8')
    data['forms'][KEY]['campaigns'][0]['fields']['name'] = 'Not saved'
    with pytest.raises(life.Conflict):
        drafts.save('keep', 123, data, buyer='Alice')
    assert (tmp_path / 'builder_drafts.json').read_bytes() == before


def test_busy_is_rechecked_after_waiting_for_publication_admission():
    seed()
    started, attempted, release = threading.Event(), threading.Event(), threading.Event()
    busy = threading.Event()
    result = []

    def publish():
        with life.admission():
            check_data = payload(("c1",))
            life.check_publication(check_data, "Demo", "Saudi Arabia")
            started.set()
            assert release.wait(5)
            busy.set()  # job admitted while the archive request waited

    def archive():
        attempted.set()
        try:
            change(busy=busy.is_set)
        except life.Conflict:
            result.append("busy")

    p = threading.Thread(target=publish)
    p.start()
    assert started.wait(5)
    a = threading.Thread(target=archive)
    a.start()
    assert attempted.wait(5)
    release.set()
    p.join(5)
    a.join(5)
    assert not p.is_alive() and not a.is_alive()
    assert result == ["busy"]
    assert "lifecycle" not in drafts.load("Alice")["keep"]["data"]
