"""ACL-3581: the Available and Accounts hidden lists are not wiped by a read error or a corrupt file."""
from __future__ import annotations

import asyncio
import builtins
import json
from pathlib import Path

import pytest

from src.web import account_links as links
from src.web import hidden_accounts as ha
from src.web.app import api_available_accounts_hidden


@pytest.fixture(autouse=True)
def _local_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _copies(path: Path) -> list[bytes]:
    return [p.read_bytes() for p in path.parent.glob(path.name + ".bad-*")]


@pytest.mark.parametrize("hidden", [True, False])
def test_available_read_error_keeps_the_file_and_says_so(monkeypatch, hidden):
    links.hide_accounts(["Old"])
    path = links.hidden_path()
    before = path.read_bytes()
    real = Path.open

    def flaky(self, mode="r", *a, **k):
        if self == path and "w" not in mode:
            raise PermissionError(13, "in use", str(self))
        return real(self, mode, *a, **k)

    monkeypatch.setattr(Path, "open", flaky)

    response = asyncio.run(api_available_accounts_hidden(_Req(
        {"accounts": ["New" if hidden else "Old"], "hidden": hidden})))

    assert response.status_code == 500
    assert json.loads(response.body)["error"] == "Could not save this machine's hidden accounts. Try again."
    monkeypatch.undo()
    assert path.read_bytes() == before


@pytest.mark.parametrize("broken", [b"\xff\xfe not utf-8", b"something,else\nx,y\n"])
def test_corrupt_available_file_is_copied_before_the_write(broken):
    path = links.hidden_path()
    path.write_bytes(broken)

    assert links.hidden_accounts() == [] and _copies(path) == [], "reading alone writes nothing"
    assert links.hide_accounts(["New"]) == ["New"]

    assert _copies(path) == [broken]
    assert links.hidden_accounts() == ["New"]


@pytest.mark.parametrize("broken", [b'{"hidden": ["Old"', b'{"hidden": "Old"}', b"\xff\xfe"])
def test_corrupt_accounts_file_is_copied_before_the_write(broken):
    path = Path(ha.get_hidden_accounts_path())
    path.write_bytes(broken)

    assert ha.load() == set() and _copies(path) == []
    ha.set_hidden("New", True)

    assert _copies(path) == [broken]
    assert ha.load() == {"new"}


def test_a_copy_that_cannot_be_made_stops_the_write(monkeypatch):
    import shutil

    path = Path(ha.get_hidden_accounts_path())
    path.write_bytes(b"broken")
    links.hidden_path().write_bytes(b"something,else\n")

    def refuse(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copyfile", refuse)

    with pytest.raises(OSError):
        ha.set_hidden("New", True)
    with pytest.raises(OSError):
        links.hide_accounts(["New"])
    assert path.read_bytes() == b"broken" and links.hidden_path().read_bytes() == b"something,else\n"


def test_missing_files_still_mean_empty_lists():
    assert ha.load() == set() and links.hidden_accounts() == []
    assert links.restore_accounts(["A"]) == []
    ha.set_hidden("A", True)
    links.hide_accounts(["A"])
    assert _copies(links.hidden_path()) == [] and _copies(Path(ha.get_hidden_accounts_path())) == []
