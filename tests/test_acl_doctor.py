"""Fail-closed checks used before a campaign-manager machine is enrolled."""
from __future__ import annotations

import json

import pytest

from scripts import acl_doctor as doctor


@pytest.fixture(autouse=True)
def reset_failure_count():
    doctor._failed = 0
    yield
    doctor._failed = 0


def test_placeholder_account_map_is_a_failure(tmp_path, monkeypatch, capsys) -> None:
    account_map = tmp_path / "accounts.csv"
    account_map.write_text(
        "account_name,ad_account_id,profile_id\nExample,act_1234567890,your-profile-uuid\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(doctor, "get_ad_account_map_path", lambda: str(account_map))

    doctor.check_account_map()

    assert doctor._failed == 1
    assert "placeholder" in capsys.readouterr().out


def test_every_account_needs_a_multilogin_profile(tmp_path, monkeypatch, capsys) -> None:
    account_map = tmp_path / "accounts.csv"
    account_map.write_text(
        "account_name,ad_account_id,profile_id\nReal,act_987654,\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(doctor, "get_ad_account_map_path", lambda: str(account_map))

    doctor.check_account_map()

    assert doctor._failed == 1
    assert "no Multilogin profile_id" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("engine", "backend", "failures"),
    [
        ("recorded_flow", "rpa", 0),
        ("", "rpa", 1),
        ("llm_agent", "rpa", 1),
        ("recorded_flow", "api", 1),
    ],
)
def test_runtime_safety_allows_only_verified_draft_backend(
    engine, backend, failures, monkeypatch
) -> None:
    monkeypatch.setenv("FB_RPA_ENGINE", engine)
    monkeypatch.setenv("FB_PUBLISH_BACKEND", backend)
    monkeypatch.setenv("ACL_FB_BACKEND", "api")

    doctor.check_runtime_safety()

    assert doctor._failed == failures


def test_checkout_only_env_is_not_production_ready(tmp_path, monkeypatch) -> None:
    repo_env = tmp_path / "repo.env"
    repo_env.write_text("FB_RPA_ENGINE=recorded_flow\n", encoding="utf-8")
    monkeypatch.setattr(doctor, "get_env_files", lambda: [str(repo_env)])
    monkeypatch.setattr(doctor, "get_machine_env_path", lambda: str(tmp_path / "machine.env"))

    doctor.check_env_location()

    assert doctor._failed == 1


def test_valid_service_account_is_accepted_when_oauth_is_absent(
    tmp_path, monkeypatch
) -> None:
    service = tmp_path / "service.json"
    service.write_text(
        json.dumps(
            {
                # Build the sentinel at runtime so the secret scanner does not
                # mistake this intentionally fake fixture for a committed
                # Google credential JSON file.
                "type": "service" + "_account",
                "client_email": "acl@example.invalid",
                "private_key": "not-a-real-key",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GSHEET_OAUTH_CLIENT", str(tmp_path / "absent.json"))
    monkeypatch.setenv("GOOGLE_CREDENTIALS_JSON", str(service))

    doctor.check_google_client()

    assert doctor._failed == 0


def test_invalid_google_json_fails_readiness(tmp_path, monkeypatch) -> None:
    invalid = tmp_path / "credentials.json"
    invalid.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GSHEET_OAUTH_CLIENT", str(invalid))
    monkeypatch.setenv("GOOGLE_CREDENTIALS_JSON", str(tmp_path / "absent.json"))

    doctor.check_google_client()

    assert doctor._failed == 1


def test_machine_local_oauth_is_accepted(tmp_path, monkeypatch) -> None:
    oauth = tmp_path / "ACL" / "oauth_client.json"
    oauth.parent.mkdir()
    oauth.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "fake.apps.example.invalid",
                    "client_secret": "not-a-real-secret",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(doctor, "get_google_oauth_client_path", lambda: str(oauth))
    monkeypatch.setenv("GOOGLE_CREDENTIALS_JSON", str(tmp_path / "absent.json"))

    doctor.check_google_client()

    assert doctor._failed == 0


def _stats_source_env(monkeypatch, tmp_path, *, bi: bool, saved_days: int = 0):
    """ACL-3094: the doctor looks at BI and the local archive, never at a workbook."""
    from datetime import date, timedelta
    from src.analysis_agent import bi_archive, bi_stats
    from tests.test_acl3094_stats_without_workbook import _raw

    monkeypatch.setenv("BI_ARCHIVE_PATH", str(tmp_path / "archive.sqlite3"))
    monkeypatch.setattr(bi_stats, "bi_enabled", lambda: bi)
    if saved_days:
        days = [date(2026, 10, 1) + timedelta(days=n) for n in range(saved_days)]
        bi_archive.ingest_bi_window(bi_stats.normalize(_raw(days)))


def test_stats_source_bi(tmp_path, monkeypatch, capsys) -> None:
    _stats_source_env(monkeypatch, tmp_path, bi=True)
    doctor.check_stats_source()
    out = capsys.readouterr().out
    assert doctor._failed == 0
    assert "[ ok ]" in out
    assert "BI" in out and "workbook" not in out.lower()


def test_stats_source_ignores_workbook_env(tmp_path, monkeypatch, capsys) -> None:
    book = tmp_path / "stats.xlsx"
    book.write_bytes(b"x")
    monkeypatch.setenv("FB_STATS_EXCEL", str(book))
    _stats_source_env(monkeypatch, tmp_path, bi=False)
    doctor.check_stats_source()
    out = capsys.readouterr().out
    assert doctor._failed == 0  # a warning, not a failure
    assert "[warn]" in out and "BI is not connected" in out and "no saved statistics" in out
    assert "workbook" not in out.lower() and str(book) not in out


def test_stats_source_archive_without_bi(tmp_path, monkeypatch, capsys) -> None:
    _stats_source_env(monkeypatch, tmp_path, bi=False, saved_days=2)
    doctor.check_stats_source()
    out = capsys.readouterr().out
    assert doctor._failed == 0
    assert "[warn]" in out and "saved days (2)" in out


def test_stats_source_broken_archive_is_named(tmp_path, monkeypatch, capsys) -> None:
    _stats_source_env(monkeypatch, tmp_path, bi=False)
    (tmp_path / "archive.sqlite3").write_bytes(b"not a database at all, just junk bytes" * 4)
    doctor.check_stats_source()
    out = capsys.readouterr().out
    assert doctor._failed == 0
    assert "could not be read" in out and "DatabaseError" in out
    assert "no saved statistics" not in out


def test_stats_source_bi_still_checks_the_archive(tmp_path, monkeypatch, capsys) -> None:
    # Review F3: with BI on, an unreadable archive is named, with its message.
    _stats_source_env(monkeypatch, tmp_path, bi=True)
    (tmp_path / "archive.sqlite3").write_bytes(b"not a database at all, just junk bytes" * 4)
    doctor.check_stats_source()
    out = capsys.readouterr().out
    assert doctor._failed == 0
    assert "[warn]" in out and "could not be read" in out and "DatabaseError" in out


def test_stats_source_uses_the_full_read(tmp_path, monkeypatch, capsys) -> None:
    # Review F3: the doctor reads the archive the way the dashboard does.
    from src.analysis_agent import bi_archive

    _stats_source_env(monkeypatch, tmp_path, bi=False, saved_days=2)

    def broken(path=None):
        raise ValueError("bad row")

    monkeypatch.setattr(bi_archive, "read_archive", broken)
    doctor.check_stats_source()
    out = capsys.readouterr().out
    assert "could not be read" in out and "ValueError: bad row" in out
    assert "saved days" not in out


def test_runtime_safety_rejects_retired_rpa_campaign_configuration(monkeypatch):
    monkeypatch.setenv("FB_PUBLISH_BACKEND", "rpa")
    monkeypatch.setenv("FB_RPA_ENGINE", "recorded_flow")
    monkeypatch.setenv("ACL_FB_BACKEND", "rpa")
    doctor.check_runtime_safety()
    assert doctor._failed == 1
