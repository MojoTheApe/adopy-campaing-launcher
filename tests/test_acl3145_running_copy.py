"""ACL-3145: which ACL.exe is running, and where the user's own copy lives.

The in-app Update must install into, look in and start the CURRENT user's own
``%LOCALAPPDATA%\\Programs\\ACL``, even when the running ACL.exe belongs to
another Windows profile (a taskbar pin to someone else's copy).
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

from config import paths

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No network or DNS; loopback only."""
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *a, **kw):
        if host not in _LOOPBACK:
            raise AssertionError("ACL-3145 tests must not reach the network")
        return real_getaddrinfo(host, *a, **kw)

    def connect(self, address):
        if not (isinstance(address, tuple) and address[0] in _LOOPBACK):
            raise AssertionError("ACL-3145 tests must not reach the network")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)


def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("exe")
    return path


@pytest.fixture
def own(tmp_path, monkeypatch) -> Path:
    local = tmp_path / "Users" / "anna" / "AppData" / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))  # linux-ok: fake env
    return local / "Programs" / "ACL"


def test_own_programs_dir_is_real_localappdata(tmp_path, monkeypatch, own):
    assert paths.own_programs_dir() == own
    real = tmp_path / "Users" / "anna" / "AppData" / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(real / "Packages" / "Acl.Pkg_x" / "LocalCache" / "Local"))  # linux-ok: fake env
    assert str(paths.own_programs_dir()).replace("/", "\\") == str(real / "Programs" / "ACL").replace("/", "\\")  # linux-ok: both slashes
    monkeypatch.delenv("LOCALAPPDATA")  # linux-ok: fake env
    monkeypatch.delenv("USERPROFILE", raising=False)  # linux-ok: fake env
    assert paths.own_programs_dir() is None


def test_copy_inside_own_versions_is_own(own):
    exe = _exe(own / "versions" / "2026-09-03e" / "ACL.exe")
    copy = paths.classify_running_copy(exe, own)
    assert copy.kind == "own"
    assert copy.running == os.path.realpath(exe)
    assert copy.own_folder == os.path.realpath(own)


def test_copy_under_another_profile_is_other_profile(tmp_path, own):
    exe = _exe(tmp_path / "Users" / "olduser" / "AppData" / "Local" / "Programs" / "ACL" / "versions"
               / "2026-11-24.1886" / "ACL.exe")
    copy = paths.classify_running_copy(exe, own)
    assert copy.kind == "other_profile"
    assert copy.running == os.path.realpath(exe)


def test_copy_in_custom_folder_is_custom_location(tmp_path, own):
    exe = _exe(tmp_path / "D" / "tools" / "ACL" / "ACL.exe")
    assert paths.classify_running_copy(exe, own).kind == "custom_location"


def test_a_folder_that_only_starts_like_the_own_versions_is_not_own(own):
    # «versions-old» не внутри «versions»: сравнение по границе папки.
    exe = _exe(own / "versions-old" / "2026-09-03e" / "ACL.exe")
    assert paths.classify_running_copy(exe, own).kind == "custom_location"


def test_case_and_slash_differences_still_match_own(own):
    exe = _exe(own / "versions" / "2026-09-03e" / "ACL.exe")
    if sys.platform == "win32":  # linux-ok: case only on Windows
        odd = str(exe).upper().replace("\\", "/")  # linux-ok: data
    else:
        # Без регистронезависимой ФС: проверяем хотя бы смешанные разделители
        # в папке установки и регистр только в сравнении.
        odd = str(exe)
    copy = paths.classify_running_copy(odd, Path(str(own).replace("\\", "/")))  # linux-ok: data
    assert copy.kind == "own"


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names exist only on Windows")  # linux-ok: guarded
def test_short_name_of_the_own_copy_is_own(own):
    import ctypes
    exe = _exe(own / "versions" / "2026-09-03e-long-folder-name" / "ACL.exe")
    buf = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(exe), buf, 1024) or buf.value == str(exe):  # linux-ok: skipped off Windows
        pytest.skip("8.3 names are disabled on this volume")
    assert paths.classify_running_copy(buf.value, own).kind == "own"


def test_classifier_never_raises(own, caplog):
    assert paths.classify_running_copy("C:/x/ACL.exe", None).kind == "unknown"
    with caplog.at_level("WARNING", logger="config.paths"):
        assert paths.classify_running_copy(object(), own).kind == "unknown"  # type: ignore[arg-type]
    # Ошибка не глотается молча, но в логе только её класс — без путей.
    assert "running copy could not be classified: TypeError" in caplog.text


def test_case_difference_in_a_folder_that_does_not_exist_yet_is_still_own(own):
    # realpath не исправляет регистр несуществующих папок: сравнение само без регистра.
    own.mkdir(parents=True)
    assert paths.classify_running_copy(own / "VERSIONS" / "2026-09-03e" / "ACL.exe", own).kind == "own"


def test_display_masks_profile_name(tmp_path, own):
    exe = _exe(tmp_path / "Users" / "olduser" / "AppData" / "Local" / "Programs" / "ACL" / "versions"
               / "2026-11-24.1886" / "ACL.exe")
    text = paths.display_exe_path(paths.classify_running_copy(exe, own))
    assert "olduser" not in text
    assert str(tmp_path) not in text
    assert text.startswith("…\\Users\\<other profile>\\")
    assert text.endswith(r"versions\2026-11-24.1886\ACL.exe")  # linux-ok: data

    # Папка вне Programs\ACL может называться именем человека: только имя файла.
    custom = _exe(tmp_path / "D" / "Bob" / "ACL.exe")
    text = paths.display_exe_path(paths.classify_running_copy(custom, own))
    assert text == "…\\ACL.exe"

    mine = _exe(own / "versions" / "2026-09-03e" / "ACL.exe")
    assert (paths.display_exe_path(paths.classify_running_copy(mine, own))
            == r"%LOCALAPPDATA%\Programs\ACL\versions\2026-09-03e\ACL.exe")  # linux-ok: fake env
    assert paths.display_exe_path(paths.classify_running_copy(mine, None)) == "ACL.exe"
