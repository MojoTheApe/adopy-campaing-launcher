"""ACL-3517: creatives from several folders, one of them Google Drive's shortcut targets. Local files only."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.campaign_bridge.validation import _creative_file_on_disk
from src.fb_ads_rpa.preview import _creative_rel_path
from src.meta_campaign_agent import creative_finder as cf, creative_folders as folders
from src.web import app as web

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


def put(path: Path, mark: bytes = b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(MP4 + mark)
    return path


@pytest.fixture(autouse=True)
def disk(tmp_path, monkeypatch):
    cf.reset_creative_index()
    main = tmp_path / "Creatives"
    put(main / "one.mp4", b"main")
    put(main / "AR" / "two.mp4")
    shared = tmp_path / "Drive" / folders.SHORTCUTS
    put(shared / "id1" / "Latam" / "CL" / "one.mp4", b"latam")
    put(shared / "id1" / "Latam" / "only_shared.mp4")
    put(shared / "id2" / "Arabs" / "both.mp4")
    put(tmp_path / "Plain" / "both.mp4")
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(main))
    monkeypatch.setenv(folders.EXTRA_ENV, f'{shared};"{tmp_path / "Plain"}"')
    yield tmp_path
    cf.reset_creative_index()


def find(name, fresh=True):
    return cf.find_creative_file(web.get_creatives_root(), name, fresh=fresh)


def listed():
    return json.loads(web.api_creatives.__wrapped__().body) if hasattr(web.api_creatives, "__wrapped__") else None


def paths():
    return {f["rel_path"] for f in listed()["files"]}


def test_all_folders_are_listed_under_their_names():
    assert paths() == {"one.mp4", "AR/two.mp4", "Latam/CL/one.mp4", "Latam/only_shared.mp4", "Arabs/both.mp4", "Plain/both.mp4"}
    row = next(f for f in listed()["files"] if f["rel_path"] == "Latam/CL/one.mp4")
    assert row["folder"] == "Latam/CL" and row["size_bytes"] == len(MP4) + 5 and row["type"] == "Video"


def test_every_listed_path_is_the_file_that_is_published_and_previewed(disk):
    for rel in paths():
        path = find(rel)
        assert path.name == rel.rsplit("/", 1)[-1] and _creative_rel_path(str(path)) == rel
        assert web._resolve_creative_for_serving(rel)[0] == path
    assert find("Latam/CL/one.mp4").read_bytes().endswith(b"latam")
    assert find("one.mp4").read_bytes().endswith(b"main"), "a plain name is the main folder's file"


def test_a_plain_name_found_only_in_further_folders():
    assert find("only_shared.mp4").parent.name == "Latam"
    with pytest.raises(cf.AmbiguousCreativeError):
        find("both.mp4")
    assert _creative_file_on_disk("only_shared.mp4", web.get_creatives_root())
    assert not _creative_file_on_disk("none.mp4", web.get_creatives_root())


def test_a_path_never_falls_back_to_a_similar_file():
    for name in ("Latam/one.mp4", "Latam/none.mp4", "Arabs/one.mp4", "Latam/../../id2/Arabs/both.mp4"):
        with pytest.raises(cf.CreativeNotFoundError):
            find(name)


def test_a_new_shared_folder_needs_no_restart(disk):
    put(disk / "Drive" / folders.SHORTCUTS / "id3" / "New" / "n.mp4")
    assert "New/n.mp4" in paths() and find("New/n.mp4").is_file()


def test_folders_with_one_name_get_different_and_stable_names(disk):
    put(disk / "Drive" / folders.SHORTCUTS / "id0" / "Latam" / "CL" / "one.mp4", b"other")
    put(disk / "Drive" / folders.SHORTCUTS / "id4" / "AR" / "two.mp4", b"shared")
    names = [n for n, _ in folders.extra_folders()]
    assert len(set(names)) == len(names) and sum(n.startswith("Latam (") for n in names) == 2
    assert {find(p).read_bytes()[-5:] for p in paths() if p.startswith("Latam (") and p.endswith("one.mp4")} == {b"latam", b"other"}
    with pytest.raises(cf.CreativeNotFoundError):
        find("Latam/CL/one.mp4")
    assert find("AR/two.mp4").parent.parent.name == "Creatives", "the main folder keeps its paths"
    before = folders.extra_folders()
    put(disk / "Drive" / folders.SHORTCUTS / "a" / "Latam" / "x.mp4")
    assert set(before) <= set(folders.extra_folders())


def test_an_unavailable_folder_does_not_hide_the_others(disk, monkeypatch):
    monkeypatch.setenv(folders.EXTRA_ENV, f"{disk / 'Gone'};{disk / 'Plain'}")
    assert listed()["unavailable"] == ["Gone"] and "Plain/both.mp4" in paths()


def test_without_a_main_folder_the_shared_ones_work(disk, monkeypatch):
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(disk / "nowhere"))
    assert "Latam/CL/one.mp4" in paths() and find("Latam/CL/one.mp4").is_file() and find("only_shared.mp4").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows folder links")
def test_a_link_out_of_the_folders_is_not_offered_and_refused(disk):
    put(disk / "Secret" / "s.mp4")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(disk / "Plain" / "Link"), str(disk / "Secret")], check=True, capture_output=True)
    assert not any("s.mp4" in p for p in paths())
    for name in ("Plain/Link/s.mp4", "s.mp4"):
        with pytest.raises(cf.CreativeNotFoundError):
            find(name)


def test_without_the_setting_nothing_changes(disk, monkeypatch):
    monkeypatch.delenv(folders.EXTRA_ENV)
    assert paths() == {"one.mp4", "AR/two.mp4"} and "unavailable" not in listed()
    with pytest.raises(cf.CreativeNotFoundError):
        find("only_shared.mp4")
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(disk / "nowhere"))
    assert "Creatives folder not found" in listed()["error"]


def test_another_root_of_the_caller_stays_alone(disk):
    with pytest.raises(cf.CreativeNotFoundError):
        cf.find_creative_file(disk / "Plain", "only_shared.mp4")
