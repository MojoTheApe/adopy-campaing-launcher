"""ACL-3521: a person's own Google Drive on the site. No network: Google is replaced here."""
import hashlib
import json
import logging
import os
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from config import paths, token_vault
from src.campaign_bridge.validation import _creative_file_on_disk
from src.meta_campaign_agent import creative_finder as cf, my_drive
from src.meta_campaign_agent.drive_media import FOLDER_MIME, MediaChanged, MediaUnavailable, ProviderMissing
from src.web import app as web, drive_builder, web_child

USER = "buyer@example.com"
ORIGIN = "https://site.example"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class Http:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


class Drive(my_drive._Provider):
    """Files as Google returns them; `rows` is what this person can open."""

    def __init__(self):
        self.drive_id, self.rows, self.bytes, self.queries = None, {}, {}, []

    def folder(self, key, name, parent=None, **more):
        self.rows[key] = {"id": key, "name": name, "mimeType": FOLDER_MIME, "version": "1",
                          "modifiedTime": "2999-01-01T00:00:00Z", **({"parents": [parent]} if parent else {}), **more}

    def file(self, key, name, parent=None, data=MP4, **more):
        self.bytes[key] = data
        self.rows[key] = {"id": key, "name": name, "mimeType": "video/mp4", "version": "1", "size": str(len(data)),
                          "sha256Checksum": hashlib.sha256(data).hexdigest(), "modifiedTime": "2999-01-01T00:00:00Z",
                          **({"parents": [parent]} if parent else {}), **more}

    def search(self, query, fields=""):
        self.queries.append(query)
        if query.startswith("sharedWithMe"):
            return [r for r in self.rows.values() if r.get("shared")]
        return [r for r in self.rows.values() if any(f"'{p}' in parents" in query for p in r.get("parents", []))]

    def get(self, file_id):
        if file_id not in self.rows:
            raise ProviderMissing
        return self._entry(self.rows[file_id])

    def children(self, folder_id, page):
        return [self._entry(r) for r in self.rows.values() if folder_id in r.get("parents", [])], None

    def download(self, file_id, sink):
        sink.write(self.bytes[file_id])


@pytest.fixture
def site(tmp_path, monkeypatch):
    shared, mine = tmp_path / "shared", tmp_path / "user"
    shared.mkdir(), mine.mkdir(), (tmp_path / "none").mkdir()
    (shared / my_drive.CLIENT_FILE).write_text(json.dumps({"web": {
        "client_id": "cid", "client_secret": "sec", "redirect_uris": [ORIGIN + my_drive.CALLBACK]}}))
    monkeypatch.setenv("ACL_WEB_USER", USER)
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared / ".env"))
    monkeypatch.setenv(my_drive.ORIGIN_ENV, ORIGIN)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(mine))
    monkeypatch.setenv("FB_CREATIVES_ROOT", str(tmp_path / "none"))        # an empty main folder
    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(mine))
    monkeypatch.setattr(token_vault, "protect_bytes", lambda b: b"locked" + b[::-1])
    monkeypatch.setattr(token_vault, "unprotect_bytes", lambda b: b.removeprefix(b"locked")[::-1])
    monkeypatch.setattr(drive_builder, "authorize", lambda: USER)
    monkeypatch.setattr(my_drive, "_revoke", lambda token: revoked.append(token) or True)
    revoked = []
    my_drive._forget_listing(), my_drive._pending.clear()
    yield {"dir": mine, "shared": shared, "revoked": revoked}
    my_drive._forget_listing(), my_drive._pending.clear()


@pytest.fixture
def drive(site, monkeypatch):
    save()
    drive = Drive()
    monkeypatch.setattr(my_drive, "library", lambda: my_drive.MyDrive(drive, site["dir"] / my_drive.CACHE_DIR))
    return drive


def save(user=USER):
    data = json.dumps({"user": user, "refresh_token": "refresh"}).encode()
    (my_drive._folder() / my_drive.TOKEN_FILE).write_bytes(token_vault.protect_bytes(data))


def google(monkeypatch, *, email=USER, scope=my_drive.SCOPES[-1], status=200):
    sent = {}

    def post(url, data=None, timeout=None):
        sent.update(data)
        return Http(status, {"refresh_token": "refresh", "id_token": "id", "scope": scope})

    monkeypatch.setattr(my_drive.requests, "post", post)
    monkeypatch.setattr(my_drive, "_email_of", lambda token, client: email)
    return sent


def start():
    return {k: v[0] for k, v in parse_qs(urlsplit(my_drive.sign_in_url()).query).items()}


def answer():
    return json.loads(web.api_creatives.__wrapped__().body)


def rows():
    return {row["rel_path"]: row for row in answer()["files"]}


# ── connection ───────────────────────────────────────────────────────────────

def test_a_person_connects_their_own_drive(site, monkeypatch):
    assert answer()["my_drive"] == "connect"
    sent, asked = google(monkeypatch), start()
    assert asked["redirect_uri"] == ORIGIN + "/drive/callback" and asked["access_type"] == "offline"
    assert "drive.readonly" in asked["scope"] and "auth/drive " not in asked["scope"] + " "
    page = web.my_drive_callback.__wrapped__(state=asked["state"], code="code")
    assert page.status_code == 200 and b"is connected" in page.body
    challenge = my_drive.base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest())
    assert asked["code_challenge"] == challenge.decode().rstrip("=")
    assert my_drive.state() == "on"
    assert b"refresh" not in (site["dir"] / my_drive.TOKEN_FILE).read_bytes()


@pytest.mark.parametrize("change, text", [
    ({"email": "other@example.com"}, "your own work account"),
    ({"scope": "openid email"}, "tick the box"),
    ({"status": 400}, "did not confirm"),
])
def test_a_wrong_sign_in_saves_nothing(site, monkeypatch, change, text):
    google(monkeypatch, **change)
    page = web.my_drive_callback.__wrapped__(state=start()["state"], code="code")
    assert page.status_code == 400 and text in page.body.decode()
    assert my_drive.state() == "connect"
    assert site["revoked"] == []        # Google would end every access that person gave to this project


def test_a_sign_in_works_once_and_only_from_this_workspace(site, monkeypatch):
    google(monkeypatch)
    with pytest.raises(my_drive.SignInError, match="expired"):
        my_drive.finish_sign_in("somebody-elses", "code")
    key = start()["state"]
    my_drive.finish_sign_in(key, "code")
    with pytest.raises(my_drive.SignInError, match="expired"):
        my_drive.finish_sign_in(key, "code")
    old = start()["state"]
    now = time.monotonic()
    monkeypatch.setattr(my_drive.time, "monotonic", lambda: now + my_drive.SIGN_IN_S + 5)
    with pytest.raises(my_drive.SignInError, match="expired"):
        my_drive.finish_sign_in(old, "code")


def test_the_page_escapes_what_it_shows(site):
    page = web.my_drive_callback.__wrapped__(state="<script>", code="", error="<script>")
    assert b"<script>" not in page.body


def test_access_saved_for_another_person_is_not_used(site):
    save("other@example.com")
    assert my_drive.state() == "connect"
    with pytest.raises(my_drive.NotConnected):
        my_drive.library()


def test_disconnect_removes_everything(drive, site):
    drive.file("f1", "one.mp4", shared=True)
    path = cf.find_creative_file("", rows()["one.mp4"]["selection"], fresh=True)
    assert path.exists()
    os.utime(path.parent, (1, 1))
    assert json.loads(web.api_my_drive_disconnect.__wrapped__().body) == {"ok": True, "revoked": True}
    assert site["revoked"] == ["refresh"] and not path.exists()
    assert not (site["dir"] / my_drive.TOKEN_FILE).exists() and answer()["my_drive"] == "connect"


@pytest.mark.parametrize("broken", ["no file", "other site", "desktop", "damaged"])
def test_without_the_setup_nothing_changes(site, monkeypatch, broken):
    client = site["shared"] / my_drive.CLIENT_FILE
    if broken == "no file":
        client.unlink()
    elif broken == "damaged":
        client.write_text("{")
    elif broken == "other site":
        monkeypatch.setenv(my_drive.ORIGIN_ENV, "https://another.example")
    else:
        monkeypatch.delenv("ACL_WEB_USER")
    assert my_drive.state() == "off" and "my_drive" not in answer()
    assert web.api_my_drive_connect.__wrapped__().status_code == 409


def test_the_gateway_names_the_site(tmp_path):
    from src.web_gateway import children
    from src.web_gateway.config import GatewayConfig

    cfg = GatewayConfig(public_host="site.example", web_root=tmp_path, team_domain="t", aud="a",
                        allowed_email_domains=("example.com",))
    env = children.child_env(cfg, email=USER, config_dir=tmp_path, secret="s", slot_url="u", slot_token="t", base={})
    assert env[my_drive.ORIGIN_ENV] == ORIGIN


# ── files ────────────────────────────────────────────────────────────────────

def test_shared_folders_and_their_subfolders_are_listed(drive):
    drive.folder("a", "Brazil", shared=True)
    drive.folder("b", "Videos", "a")
    drive.file("f1", "one.mp4", "b")
    drive.file("f2", "alone.mp4", shared=True)
    drive.file("f3", "mine.mp4", "my-own-folder")
    drive.folder("old", "Old", shared=True, modifiedTime="2001-01-01T00:00:00Z")
    drive.file("f4", "new.mp4", "old")
    drive.file("f5", "old.mp4", shared=True, modifiedTime="2001-01-01T00:00:00Z")
    found = rows()
    assert set(found) == {"Brazil/Videos/one.mp4", "alone.mp4", "Old/new.mp4"}
    assert found["Brazil/Videos/one.mp4"]["selection"].startswith("gdrive:f1.")


def test_too_many_folders_leave_out_the_oldest(drive, monkeypatch):
    monkeypatch.setattr(my_drive, "MAX_FOLDERS", 4)
    for number in range(4):
        drive.folder(f"o{number}", f"Old {number}", shared=True, modifiedTime="2001-01-01T00:00:00Z")
    drive.folder("n", "New", shared=True)
    drive.folder("t", "Task", "n")
    drive.file("f1", "one.mp4", "t")
    assert set(rows()) == {"New/Task/one.mp4"} and "Some are missing" in answer()["unavailable"][0]


def test_a_folder_shared_twice_is_listed_once(drive):
    drive.folder("a", "Brazil", shared=True)
    drive.folder("b", "Videos", "a", shared=True)
    drive.file("f1", "one.mp4", "b", shared=True)
    assert set(rows()) == {"Brazil/Videos/one.mp4"}


def test_folders_with_one_name_stay_apart(drive):
    for key in ("a", "b"):
        drive.folder(key, "Videos", shared=True)
        drive.file("f" + key, "one.mp4", key, data=MP4 + key.encode())
    assert set(rows()) == {"Videos/one.mp4", "Videos (2)/one.mp4"}


def test_folders_inside_each_other_end(drive):
    drive.folder("a", "A", "b", shared=True)
    drive.folder("b", "B", "a", shared=True)
    drive.file("f1", "one.mp4", "b")
    assert len(rows()) == 1


def test_the_same_file_is_previewed_checked_and_published(drive):
    drive.file("f1", "one.mp4", shared=True)
    chosen = rows()["one.mp4"]["selection"]
    assert _creative_file_on_disk(chosen, "")
    preview, published = (cf.find_creative_file("", chosen, fresh=fresh) for fresh in (False, True))
    assert preview == published and published.read_bytes() == MP4 and published.name == "one.mp4"


@pytest.mark.parametrize("change", ["replaced", "renamed", "removed", "trashed"])
def test_a_changed_file_is_not_published(drive, change):
    drive.file("f1", "one.mp4", shared=True)
    chosen = rows()["one.mp4"]["selection"]
    cf.find_creative_file("", chosen, fresh=False)
    if change == "replaced":
        drive.file("f1", "one.mp4", shared=True, data=MP4 + b"new")
    elif change == "renamed":
        drive.rows["f1"]["name"] = "two.mp4"
    elif change == "trashed":
        drive.rows["f1"]["trashed"] = True
    else:
        del drive.rows["f1"]
    with pytest.raises(cf.CreativeNotFoundError):
        cf.find_creative_file("", chosen, fresh=True)
    assert not _creative_file_on_disk(chosen, "")


def test_a_damaged_download_is_refused(drive):
    drive.file("f1", "one.mp4", shared=True)
    chosen = rows()["one.mp4"]["selection"]
    drive.bytes["f1"] = MP4 + b"cut"
    with pytest.raises(cf.CreativeNotFoundError):
        cf.find_creative_file("", chosen, fresh=True)


@pytest.mark.parametrize("bad", ["gdrive:f1/one.mp4", "gdrive:../../x.0123456789abcdef/one.mp4",
                                 "gdrive:f1.0123456789abcdef/../one.mp4", "gdrive:"])
def test_a_made_up_reference_opens_nothing(drive, bad):
    with pytest.raises(cf.CreativeNotFoundError):
        cf.find_creative_file("", bad, fresh=True)


def test_the_story_file_goes_with_the_post(drive):
    drive.folder("a", "Brazil", shared=True)
    drive.file("f1", "campaign_123_post.mp4", "a", videoMediaMetadata={"width": 1080, "height": 1080})
    drive.file("f2", "campaign_123_story.mp4", "a", data=MP4 + b"s", videoMediaMetadata={"width": 1080, "height": 1920})
    path = cf.find_creative_file("", rows()["Brazil/campaign_123_post.mp4"]["selection"], fresh=True)
    assert {p.name for p in path.parent.iterdir()} == {"campaign_123_post.mp4", "campaign_123_story.mp4"}


def test_a_replaced_or_removed_story_does_not_stay_with_the_post(drive):
    drive.folder("a", "Brazil", shared=True)
    drive.file("f1", "campaign_123_post.mp4", "a")
    drive.file("f2", "campaign_123_story.mp4", "a", data=MP4 + b"old")
    post = rows()["Brazil/campaign_123_post.mp4"]["selection"]
    story = lambda: cf.find_creative_file("", post, fresh=True).with_name("campaign_123_story.mp4")  # noqa: E731
    assert story().read_bytes() == MP4 + b"old" == story().read_bytes()
    drive.file("f2", "campaign_123_story.mp4", "a", data=MP4 + b"new")
    assert story().read_bytes() == MP4 + b"new"
    del drive.rows["f2"]
    assert not story().exists()


def test_a_comment_on_the_file_does_not_stop_publishing(drive, monkeypatch):
    drive.file("f1", "one.mp4", shared=True)
    chosen = rows()["one.mp4"]["selection"]
    download = drive.download

    def commented(file_id, sink):
        download(file_id, sink)
        drive.rows["f1"]["version"] = "2"

    monkeypatch.setattr(drive, "download", commented)
    assert cf.find_creative_file("", chosen, fresh=True).read_bytes() == MP4


def test_a_file_whose_folder_cannot_be_listed_is_published(drive, monkeypatch):
    drive.file("f1", "one.mp4", "hidden", shared=True)
    monkeypatch.setattr(drive, "children", lambda folder, page: ([], None))
    assert cf.find_creative_file("", rows()["one.mp4"]["selection"], fresh=True).exists()


def test_disconnect_does_not_break_a_running_publish(drive, site):
    drive.file("f1", "one.mp4", shared=True)
    path = cf.find_creative_file("", rows()["one.mp4"]["selection"], fresh=True)
    my_drive.disconnect()
    assert path.exists()
    os.utime(path.parent, (1, 1))
    answer()
    assert not path.exists()


def test_disconnect_says_when_the_access_was_not_revoked(site):
    (site["dir"] / my_drive.TOKEN_FILE).write_bytes(b"damaged")
    assert my_drive.disconnect() is False and my_drive.disconnect() is True


def test_the_sign_in_code_is_not_logged(caplog):
    web_child.hide_sign_in_code()
    with caplog.at_level(logging.INFO):
        logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "ip", "GET", "/drive/callback?state=s&code=secret", "1.1", 200)
        logging.getLogger("httpx").info("HTTP Request: %s %s", "GET", "http://127.0.0.1:1/drive/callback?code=secret")
        logging.getLogger("httpx").info("HTTP Request: %s %s", "GET", "http://127.0.0.1:1/api?a=1")
    assert "secret" not in caplog.text and "/drive/callback" in caplog.text and "/api?a=1" in caplog.text


def test_a_slow_drive_keeps_the_page_working(drive, monkeypatch):
    hold = threading.Event()
    search = drive.search
    monkeypatch.setattr(drive, "search", lambda *a, **k: (hold.wait(5), search(*a, **k))[1])
    monkeypatch.setattr(my_drive, "LIST_WAIT_S", 0.05)
    drive.file("f1", "one.mp4", shared=True)
    first = answer()
    assert first["shared_loading"] and "still loading" in first["unavailable"][0] and not first["files"]
    hold.set()
    monkeypatch.setattr(my_drive, "LIST_WAIT_S", 5)
    assert set(rows()) == {"one.mp4"}


def test_a_failing_drive_is_named(drive, monkeypatch):
    monkeypatch.setattr(drive, "search", lambda *a, **k: (_ for _ in ()).throw(MediaUnavailable("x")))
    got = answer()
    assert "does not answer" in got["unavailable"][0] and got["shared_loading"]


def test_a_known_list_stays_while_drive_fails_and_says_so(drive, monkeypatch):
    drive.file("f1", "one.mp4", shared=True)
    assert set(rows()) == {"one.mp4"}
    monkeypatch.setattr(my_drive, "FRESH_S", 0)
    monkeypatch.setattr(drive, "search", lambda *a, **k: (_ for _ in ()).throw(MediaUnavailable("x")))
    got = answer()
    assert [f["filename"] for f in got["files"]] == ["one.mp4"] and "does not answer" in got["unavailable"][0]


def test_a_list_of_the_previous_account_is_dropped(drive, monkeypatch):
    hold = threading.Event()
    search = drive.search
    monkeypatch.setattr(drive, "search", lambda *a, **k: (hold.wait(5), search(*a, **k))[1])
    monkeypatch.setattr(my_drive, "LIST_WAIT_S", 0.05)
    drive.file("f1", "one.mp4", shared=True)
    my_drive.listing()
    running = my_drive._scan
    my_drive._forget_listing()
    hold.set()
    running.result(5)
    assert my_drive._last is None


def test_an_unknown_file_is_a_clear_refusal(drive):
    with pytest.raises(MediaChanged, match="not shared with your Google account"):
        my_drive.exists("gdrive:nope.0123456789abcdef/one.mp4")


def test_it_is_open_to_every_role():
    for path in ("/api/my-drive/connect", "/api/my-drive/disconnect"):
        assert web_child.web_refusal(path, "POST", "buyer") is None


def test_best_builds_takes_an_own_drive_file_only_by_its_reference(drive, tmp_path):
    """Best builds and Duplicate: a main folder file with the same name is another file, and nobody else has this one."""
    from src.web import best_builds

    (tmp_path / "none" / "one.mp4").write_bytes(MP4 + b"main")
    drive.file("f1", "one.mp4", shared=True)
    chosen = next(row["selection"] for row in answer()["files"] if row.get("selection"))
    assert best_builds.library().find(chosen, "one.mp4", "") == (chosen, "one.mp4")
    del drive.rows["f1"]
    lib = best_builds.library()
    assert lib.find(chosen, "one.mp4", "") is None and lib.find(chosen, "", "", "0" * 32) is None
    assert lib.find("one.mp4", "one.mp4", "") == ("one.mp4", "one.mp4")


def test_a_slow_drive_does_not_hold_best_builds(drive, monkeypatch):
    """Google is waited for once per page; what it did not answer about is not called missing."""
    import threading
    import time

    from src.meta_campaign_agent.drive_media import MediaUnavailable
    from src.web import best_builds

    asked, gate = [], threading.Event()
    monkeypatch.setattr(best_builds, "DRIVE_WAIT_S", 0.2)
    monkeypatch.setattr(my_drive, "exists", lambda ref: asked.append(ref) or gate.wait(20))
    refs = [f"gdrive:f{i}.0123456789abcdef/{i}.mp4" for i in range(20)]
    lib, began = best_builds.library(), time.monotonic()
    assert [lib.find(ref, "", "") for ref in refs] == [(ref, f"{i}.mp4") for i, ref in enumerate(refs)]
    assert time.monotonic() - began < 5 and asked == refs[:1]
    gate.set()

    def refuse(error):
        def exists(_ref):
            raise error
        return exists

    monkeypatch.setattr(my_drive, "exists", refuse(MediaUnavailable("down")))
    assert best_builds.library().find(refs[0], "", "") == (refs[0], "0.mp4")
    monkeypatch.setattr(my_drive, "exists", refuse(my_drive.NotConnected("no")))
    lib = best_builds.library()
    assert lib.find(refs[0], "", "") is None
    monkeypatch.setattr(my_drive, "exists", lambda _ref: True)
    assert lib.for_request().find(refs[0], "", "") == (refs[0], "0.mp4"), "a new page asks again"
