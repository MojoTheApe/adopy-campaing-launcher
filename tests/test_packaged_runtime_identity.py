import json
import sys

import serve_gateway
from src import packaged_runtime
from src.web import acl_update
from src.fb_ads_rpa import telemetry_sync


def test_packaged_version_and_update_check_never_need_git(tmp_path, monkeypatch):
    sha='f'*40
    (tmp_path/'acl-build-manifest.json').write_text(json.dumps({'runtime_source_sha':sha,'version':'0.1.0-test'}),encoding='utf-8')
    monkeypatch.setattr(sys,'frozen',True,raising=False)
    monkeypatch.setattr(sys,'_MEIPASS',str(tmp_path),raising=False)
    monkeypatch.setenv('ACL_SUPERVISED','1')
    monkeypatch.setattr(acl_update,'_installed',None)
    monkeypatch.setattr(telemetry_sync,'_VERSION_CACHE',None)
    def no_git(*a,**kw): raise AssertionError('frozen build must use embedded identity')
    monkeypatch.setattr(acl_update,'_git',no_git)
    monkeypatch.setattr(telemetry_sync,'_git',no_git)
    assert packaged_runtime.build_identity()['sha']==sha
    assert acl_update.installed()['sha']==sha
    state=acl_update.check(use_cache=False)
    assert state['ok'] and not state['available'] and not state['supervised']
    assert sha[:12] in telemetry_sync.flow_version()


def test_web_source_ignores_desktop_release_cache_and_git(monkeypatch):
    desktop_identity = {"sha": "b" * 40, "short": "b" * 12, "tag": "desktop-test"}
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(acl_update, "_installed", desktop_identity)
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.invalid")

    def no_git(*args, **kwargs):
        raise AssertionError("Web source cannot inherit a surrounding Git checkout")

    monkeypatch.setattr(acl_update, "_git", no_git)
    assert serve_gateway._version() == ""
    assert acl_update.installed() == {"sha": "", "short": "", "tag": ""}
    monkeypatch.delenv("ACL_WEB_USER")
    assert serve_gateway._version() == ""
    assert acl_update.installed() == desktop_identity


def test_web_frozen_exposes_its_own_embedded_identity(tmp_path, monkeypatch):
    manifest = tmp_path / "acl-build-manifest.json"
    manifest.write_text(json.dumps({"runtime_source_sha": "e" * 40, "version": "web-test"}), encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.invalid")
    assert serve_gateway._version() == acl_update.installed()["tag"] == "web-test"
    manifest.write_text('{"runtime_source_sha":"malformed","version":"web-test"}', encoding="utf-8")
    assert serve_gateway._version() == acl_update.installed()["tag"] == ""


def test_frozen_runtime_data_is_outside_program_files(tmp_path, monkeypatch):
    from config import paths
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setenv('ACL_CONFIG_DIR', str(tmp_path/'machine'))
    assert paths.get_runtime_workspace() == tmp_path/'machine/workspace'
    monkeypatch.setattr(sys, 'frozen', False)
    assert paths.get_runtime_workspace() == paths.PROJECT_ROOT


def test_desktop_health_retains_distinct_cached_version(monkeypatch):
    import asyncio
    import json
    from config import paths
    from src.web.app import health

    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.setattr(paths, "config_identity", lambda: "synthetic-desktop")
    monkeypatch.setattr(acl_update, "_installed", {"tag": "desktop-test", "sha": "b" * 40})
    response = asyncio.run(health())
    assert json.loads(response.body) == {
        "app": "ACL", "ok": True, "version": "desktop-test", "config": "synthetic-desktop",
    }
