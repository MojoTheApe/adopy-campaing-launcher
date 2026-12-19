import asyncio
import json
from dataclasses import replace

import pytest

from src.meta_campaign_agent.drive_media import SharedDriveLibrary
from src.meta_campaign_agent import creative_finder, web_drive_library
from src.fb_ads_rpa.creative_pairing import plan_for_path
from src.web import app as web
from tests.test_acl3388_drive_media import FakeProvider, asset

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def test_actual_builder_catalog_preview_and_publish_resolver(tmp_path, monkeypatch):
    provider = FakeProvider()
    provider.entries["image-a"] = asset("image-a", "campaign_123_post.png", "a", PNG)
    provider.entries["image-b"] = asset("image-b", "campaign_123_story.png", "a", PNG)
    provider.data.update({"image-a": PNG, "image-b": PNG})
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    monkeypatch.setattr(web_drive_library, "web_library", lambda: library)
    result = json.loads(asyncio.run(web.api_creatives()).body)
    assert result["source"] == "drive" and len(result["files"]) == 2
    post, story = result["files"]
    assert post["filename"].endswith("post.png") and story["filename"].endswith("story.png")
    assert post["vertical_partner"] == story["selection"]
    assert post["rel_path"] == "A/campaign_123_post.png"
    assert "image-a" not in json.dumps(result) and "image-b" not in json.dumps(result)
    preview = asyncio.run(web.creative_file(path=post["selection"]))
    assert preview.status_code == 200 and preview.media_type == "image/png"
    chosen = creative_finder.find_creative_file(tmp_path, post["selection"], fresh=True)
    assert chosen.read_bytes() == PNG
    assert (chosen.parent / story["filename"]).read_bytes() == PNG
    plan = plan_for_path(str(chosen))
    assert plan.square_file == post["filename"] and plan.vertical_file == story["filename"] and plan.replace_vertical
    with pytest.raises(creative_finder.CreativeNotFoundError):
        creative_finder.find_creative_file(tmp_path, post["filename"], fresh=True)
    provider.entries["image-b"] = replace(provider.entries["image-b"], version="2")
    with pytest.raises(creative_finder.CreativeNotFoundError):
        creative_finder.find_creative_file(tmp_path, post["selection"], fresh=True)
    provider.fail = True
    failed = asyncio.run(web.api_creatives())
    assert failed.status_code == 503 and json.loads(failed.body)["files"] == []
    assert asyncio.run(web.creative_file(path=post["selection"])).status_code == 503


def test_missing_server_credential_fails_closed_and_desktop_ignores_config(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    config = shared / web_drive_library.CONFIG_FILE
    config.write_text(json.dumps({"root_id": "root", "credential_file": "missing.json"}), encoding="utf-8")
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared / ".env"))
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.test")
    from src.meta_campaign_agent.drive_media import MediaUnavailable
    with pytest.raises(MediaUnavailable):
        web_drive_library.web_library()
    monkeypatch.delenv("ACL_WEB_USER")
    assert web_drive_library.web_library() is None
    local = tmp_path / "local.png"
    local.write_bytes(PNG)
    assert creative_finder.find_creative_file(tmp_path, "local.png") == local



def test_catalog_explicitly_reports_missing_verification_metadata(tmp_path, monkeypatch):
    provider = FakeProvider()
    provider.entries["image-a"] = replace(provider.entries["image-a"], sha256="")
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    monkeypatch.setattr(web_drive_library, "web_library", lambda: library)
    result = json.loads(asyncio.run(web.api_creatives()).body)
    assert len(result["files"]) == 1
    assert result["omitted"] == 1 and result["unverifiable"] == 1
    assert result["files"][0]["rel_path"] == "B/image.png"
    assert not (tmp_path / "cache").exists()


def test_drive_preview_cannot_be_reused_without_current_provider_check(tmp_path, monkeypatch):
    from tests.test_acl_1615_creative_index import _MP4, _SyncClient

    provider = FakeProvider()
    provider.entries["movie"] = replace(asset("movie", "demo.mp4", "a", _MP4), mime="video/mp4")
    provider.data["movie"] = _MP4
    library = SharedDriveLibrary(provider, "root", tmp_path / "cache")
    monkeypatch.setattr(web_drive_library, "web_library", lambda: library)
    selected = next(item.selection for item in library.discover().media if item.entry.file_id == "movie")
    client = _SyncClient()
    params = {"path": selected}

    full = client.get("/creative-file", params=params)
    assert full.status_code == 200 and full.content == _MP4
    assert "no-store" in full.headers["cache-control"]
    conditional = {"If-None-Match": full.headers["etag"]}
    not_modified = client.get("/creative-file", params=params, headers=conditional)
    assert not_modified.status_code == 304
    assert "no-store" in not_modified.headers["cache-control"]
    ranged = client.get("/creative-file", params=params, headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206 and ranged.content == _MP4[:10]
    assert "no-store" in ranged.headers["cache-control"]

    provider.entries["movie"] = replace(provider.entries["movie"], version="2")
    obsolete = client.get("/creative-file", params=params, headers=conditional)
    assert obsolete.status_code == 404 and "no-store" in obsolete.headers["cache-control"]
    provider.fail = True
    unavailable = client.get("/creative-file", params=params, headers=conditional)
    assert unavailable.status_code == 503 and "no-store" in unavailable.headers["cache-control"]
