"""ACL-3517: creatives from several folders, some of them behind Google Drive shortcuts. Local files only."""
import json
import shutil
import subprocess
import sys
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

from src.campaign_bridge.validation import _creative_file_on_disk
from src.meta_campaign_agent import creative_finder as cf, creative_folders as folders
from src.web import app as web

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


def put(path: Path, mark: bytes = b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(MP4 + mark)
    return path


def share(disk, *ids):
    """What Drive for desktop shows for a shortcut: a small Windows link with the target's path."""
    for name in ids:
        path = disk / "Drive" / "ACM creatives" / f"{name}.lnk"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"L\0\0\0" + b"\1" * 80 + b"G:\\" + folders.SHORTCUTS.encode() + b"\\" + name.encode() + b"\\Name\0")  # linux-ok: bytes of a link, no path is opened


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
    share(tmp_path, "id1", "id2")
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(main))
    monkeypatch.setenv(folders.EXTRA_ENV, f'{tmp_path / "Drive" / "ACM creatives"};"{tmp_path / "Plain"}"')
    yield tmp_path
    cf.reset_creative_index()


def find(name, fresh=True):
    return cf.find_creative_file(web.get_creatives_root(), name, fresh=fresh)


def answer():
    return json.loads(web.api_creatives.__wrapped__().body)


def rows():
    return {f["rel_path"]: f for f in answer()["files"]}


def ref(rel):
    return rows()[rel]["selection"]


def test_all_folders_are_listed_under_their_names():
    assert set(rows()) == {"one.mp4", "AR/two.mp4", "Latam/CL/one.mp4", "Latam/only_shared.mp4", "Arabs/both.mp4", "Plain/both.mp4"}
    row = rows()["Latam/CL/one.mp4"]
    assert row["folder"] == "Latam/CL" and row["size_bytes"] == len(MP4) + 5 and row["type"] == "Video"
    assert "selection" not in rows()["one.mp4"], "the main folder works as before"


def test_the_reference_is_the_file_that_is_previewed_and_published():
    for rel, row in rows().items():
        if "selection" in row:
            path = find(row["selection"])
            assert path.name == row["filename"] and path.parent.name == row["folder"].rsplit("/", 1)[-1]
            assert web._resolve_creative_for_serving(row["selection"])[0] == path
            assert _creative_file_on_disk(row["selection"], web.get_creatives_root())
    assert find(ref("Latam/CL/one.mp4")).read_bytes().endswith(b"latam")
    assert find("one.mp4").read_bytes().endswith(b"main")


def test_a_name_is_never_looked_up_in_the_further_folders(disk):
    for name in ("only_shared.mp4", "both.mp4", "Latam/CL/one.mp4", "Latam/only_shared.mp4"):
        with pytest.raises(cf.CreativeNotFoundError):
            find(name)
    (disk / "Creatives" / "one.mp4").unlink()
    with pytest.raises(cf.CreativeNotFoundError):
        find("one.mp4")


def test_a_saved_reference_never_moves_to_another_file(disk):
    saved, twin = ref("Latam/CL/one.mp4"), disk / "Drive" / folders.SHORTCUTS / "id0" / "Latam" / "CL" / "one.mp4"
    put(twin, b"other")
    share(disk, "id0")
    put(disk / "Creatives" / "Latam" / "CL" / "one.mp4", b"other")
    names = {r["folder"] for r in rows().values() if r.get("selection", "").endswith("/CL/one.mp4")}
    assert names == {"Latam/CL", "Latam (2)/CL"}, "both are listed and told apart"
    assert find(saved).read_bytes().endswith(b"latam")
    shutil.rmtree(disk / "Drive" / folders.SHORTCUTS / "id1")
    with pytest.raises(cf.CreativeNotFoundError):
        find(saved)


def test_story_pairs_stay_inside_one_folder(disk):
    """Two folders named Latam and one really named "Latam (2)"."""
    shared = disk / "Drive" / folders.SHORTCUTS
    put(shared / "id5" / "Latam" / "2403_post.mp4")
    put(shared / "id6" / "Latam (2)" / "2403_story.mp4")
    share(disk, "id5", "id6")
    assert len({f.name for f in folders.folders()[0]}) == len(folders.folders()[0])
    post = next(r for r in rows().values() if r["filename"] == "2403_post.mp4")
    assert "vertical_partner" not in post


def test_a_slow_drive_gives_the_last_known_files(disk, monkeypatch):
    first, gate, real = set(rows()), threading.Event(), folders._walk
    monkeypatch.setattr(folders, "WAIT_S", 0.05)
    monkeypatch.setattr(folders, "_walk", lambda ready: gate.wait(20) and real(ready))
    put(disk / "Plain" / "late.mp4")
    try:
        assert set(rows()) == first
        monkeypatch.setattr(folders, "_last", None)
        assert set(rows()) == {"one.mp4", "AR/two.mp4"} and "still loading" in answer()["unavailable"][0]
        assert answer()["shared_loading"], "the page keeps the shared files it knows"
    finally:
        gate.set()
    monkeypatch.setattr(folders, "WAIT_S", 20)
    assert "Plain/late.mp4" in rows()


def test_a_failing_drive_leaves_the_main_folder(disk, monkeypatch):
    monkeypatch.setattr(folders, "_last", None)
    monkeypatch.setattr(folders, "_walk", lambda ready: (_ for _ in ()).throw(OSError("device")))
    got = answer()
    assert {f["rel_path"] for f in got["files"]} == {"one.mp4", "AR/two.mp4"} and got["shared_loading"]
    monkeypatch.undo()


def test_an_old_scan_does_not_replace_a_newer_one(monkeypatch):
    old, newer = Future(), ("new", Future())
    monkeypatch.setattr(folders, "_scan", newer)
    monkeypatch.setattr(folders, "_last", None)
    monkeypatch.setattr(folders, "_walk", lambda ready: ["old"])
    folders._run(("old",), [], old)
    assert folders._scan is newer and folders._last is None and old.result(0) == ["old"]


def test_an_offline_main_folder_is_named(disk, monkeypatch):
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(disk / "offline"))
    assert answer()["main_unavailable"] and answer()["unavailable"] == ["Folder not available: offline"]
    monkeypatch.delenv("FB_CREATIVES_ROOT")
    monkeypatch.setattr("config.paths.CREATIVES_ROOT_DEFAULT", str(disk / "none"))
    assert "unavailable" not in answer(), "a server without a main folder has nothing to report"


def test_the_main_folder_may_be_a_shared_one(disk, monkeypatch):
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(disk / "Drive" / folders.SHORTCUTS / "id1" / "Latam"))
    assert "unavailable" not in answer() and {"CL/one.mp4", "Arabs/both.mp4"} <= set(rows())


def test_a_renamed_shared_folder_keeps_its_references(disk):
    saved = ref("Latam/CL/one.mp4")
    holder = disk / "Drive" / folders.SHORTCUTS / "id1"
    (holder / "Latam").rename(holder / "Latam 2027")
    assert find(saved).read_bytes().endswith(b"latam")


def test_only_the_exact_file_of_the_folder(disk):
    put(disk / "Secret.mp4")
    head = ref("Plain/both.mp4").rsplit("/", 1)[0]
    for inside in ("none.mp4", "../Secret.mp4", "x/../both.mp4", "./both.mp4", "/both.mp4", "", "both.mp4:x", "C:/x.mp4", "a\\..\\both.mp4", "a\0b"):  # linux-ok: data only, every form is refused
        with pytest.raises(cf.CreativeNotFoundError):
            find(f"{head}/{inside}")
    with pytest.raises(cf.CreativeNotFoundError):
        find("shared:000000000000/both.mp4")


def test_a_new_shared_folder_needs_no_restart(disk):
    put(disk / "Drive" / folders.SHORTCUTS / "id3" / "New" / "n.mp4")
    assert "New/n.mp4" not in rows(), "only a folder with a shortcut here is used"
    share(disk, "id3")
    assert find(ref("New/n.mp4")).is_file()


def test_a_shortcut_that_does_not_open_is_named_and_others_are_ignored(disk):
    before = set(rows())
    share(disk, "gone")
    (disk / "Drive" / "ACM creatives" / "Notes.lnk").write_bytes(b"L\0\0\0 some other Windows link")
    put(disk / "Drive" / folders.SHORTCUTS / "file1" / "single.mp4")
    share(disk, "file1")
    assert answer()["unavailable"] == ["Shared folder not available: gone"] and set(rows()) == before


def test_one_drive_id_never_means_two_folders(disk):
    saved = ref("Latam/CL/one.mp4")
    put(disk / "Drive" / folders.SHORTCUTS / "id1" / "Another" / "CL" / "one.mp4", b"other")
    with pytest.raises(cf.CreativeNotFoundError):
        find(saved)
    assert answer()["unavailable"] == ["Shared folder not available: id1"]


def test_an_offline_folder_is_not_an_empty_one(disk):
    assert "shared_loading" not in answer()
    shutil.rmtree(disk / "Drive" / folders.SHORTCUTS / "id1")
    got = answer()
    assert got["shared_loading"] and "Arabs/both.mp4" in {f["rel_path"] for f in got["files"]}


def test_a_shortcut_written_in_utf16_is_followed(disk):
    link = disk / "Drive" / "ACM creatives" / "id1.lnk"
    link.write_bytes(b"L\0\0\0" + f"G:/{folders.SHORTCUTS}/id1/Латам".encode("utf-16-le"))
    assert ref("Latam/CL/one.mp4")


def test_folders_that_cannot_be_used_are_named_and_hide_nothing(disk, monkeypatch):
    monkeypatch.setenv(folders.EXTRA_ENV, f"{disk / 'Gone'};{disk / 'Plain'};{disk / 'Plain'};{disk / 'Creatives' / 'AR'};{disk}")
    assert answer()["unavailable"] == ["Folder not available: Gone", "Folder is inside another creatives folder: AR",
                                       f"Folder is inside another creatives folder: {disk.name}"]
    assert set(rows()) == {"one.mp4", "AR/two.mp4", "Plain/both.mp4"}


def test_without_a_main_folder_the_shared_ones_work(disk, monkeypatch):
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(disk / "nowhere"))
    assert find(ref("Latam/CL/one.mp4")).is_file()


def test_the_story_pair_of_a_shared_folder(disk):
    for name in ("2403_post.mp4", "2403_story.mp4"):
        put(disk / "Plain" / "S" / name)
    assert rows()["Plain/S/2403_post.mp4"]["vertical_partner"] == ref("Plain/S/2403_story.mp4")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows folder links")  # linux-ok: the one test with a Windows folder link is skipped elsewhere
def test_a_link_out_of_the_folders_is_not_offered_and_refused(disk):
    put(disk / "Secret" / "s.mp4")
    head = ref("Plain/both.mp4").rsplit("/", 1)[0]
    subprocess.run(["cmd", "/c", "mklink", "/J", str(disk / "Plain" / "Link"), str(disk / "Secret")], check=True, capture_output=True)  # linux-ok: runs only on Windows, see the skipif
    assert not any("s.mp4" in p for p in rows())
    with pytest.raises(cf.CreativeNotFoundError):
        find(f"{head}/Link/s.mp4")


def test_without_the_setting_nothing_changes(disk, monkeypatch):
    monkeypatch.delenv(folders.EXTRA_ENV)
    assert set(rows()) == {"one.mp4", "AR/two.mp4"} and set(answer()) == {"files"}
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(disk / "nowhere"))
    assert "Creatives folder not found" in answer()["error"]


def test_the_picker_keeps_the_reference_and_shows_the_name(disk):
    """The real picker script: one visible result of a repeated name still saves the exact file."""
    from playwright.sync_api import sync_playwright
    html = (Path(web.__file__).with_name("templates") / "report.html").read_text(encoding="utf-8")
    body = html[html.index("  window.cbCreativeSearch = function"):html.index("  /* ACL-1774: «Reuse creative_pairing»")]
    match = html[html.index("  function cbCreativeMatches"):html.index("  // Имя остаётся в поле; рядом")]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page()
        tab.set_content("<div class=cb-creative-sel-wrap data-ctype=Video><input id=q><input id=h type=hidden><div class=cb-sel-dropdown hidden></div></div>")
        tab.evaluate("(d) => { window.data = d; }", {**answer(), "unavailable": ["Folder not available: Gone"]})
        tab.evaluate("""(code) => { new Function(`var CREATIVES = window.data.files, _cbCreativesUnavailable = window.data.unavailable, _cbMissLatched = false,
                _cbCreativesLoaded = true, _cbSharedLoading = false;
            var aclEscHtml = (t) => String(t).replace(/</g, '&lt;'), cbSizeTag = () => '', cbUpdateName = () => {}, cbMarkMissingCreatives = () => {},
                cbDropOldMainFromVertical = () => {}, cbPrefillVertical = () => {};` + code + 'window.matches = cbCreativeMatches; window.missing = (v, loading) => { _cbSharedLoading = loading; return cbCreativeMissing(v); };')(); }""", match + body)
        tab.fill("#q", "latam/cl")
        tab.evaluate("cbCreativeSearch(document.getElementById('q'))")
        assert tab.locator(".cb-sel-opt").count() == 1 and "Gone" in tab.inner_text(".cb-sel-note")
        tab.locator(".cb-sel-opt").dispatch_event("mousedown")
        assert tab.input_value("#h") == ref("Latam/CL/one.mp4") and tab.input_value("#q") == "Latam/CL/one.mp4"
        assert tab.evaluate("data.files.filter(f => matches(f, document.getElementById('h').value)).length") == 1
        assert tab.evaluate("[missing('shared:x/y.mp4', false), missing('shared:x/y.mp4', true), missing('gone.mp4', true)]") == [True, False, True]
        browser.close()


def test_best_builds_takes_a_shared_file_only_by_its_reference(disk):
    """Best builds and Duplicate: the same name in the main folder is another file."""
    import hashlib

    from src.web import best_builds

    ref = rows()["Latam/CL/one.mp4"]["selection"]
    lib = best_builds.library()
    assert lib.find("one.mp4", "one.mp4", "") == ("one.mp4", "one.mp4")
    assert lib.find(ref, "", "") == lib.find(ref, "one.mp4", "") == (ref, "one.mp4")
    assert lib.find(ref, "one.mp4", "", hashlib.md5(MP4 + b"latam").hexdigest()) == (ref, "one.mp4")     # noqa: S324
    assert lib.find(ref, "one.mp4", "", hashlib.md5(MP4 + b"other").hexdigest()) is None                 # noqa: S324
    (disk / "Drive" / folders.SHORTCUTS / "id1" / "Latam" / "CL" / "one.mp4").unlink()
    lib = best_builds.library()
    assert lib.find(ref, "one.mp4", "") is None and lib.find(ref, "", "") is None, "never the main folder's one.mp4"
