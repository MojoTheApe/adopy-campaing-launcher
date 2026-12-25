"""Web BI rows require a manager code even when account aliases match."""
from datetime import date

import pytest

from src.analysis_agent import bi_archive, bi_stats, morning_service
from tests.test_acl103_bi_stats import ROW_FOREIGN, ROW_KNOWN, ROW_UNKNOWN_CM, _raw


@pytest.mark.parametrize("all_cms", ["0", "1"])
@pytest.mark.parametrize("fallback", [False, True])
def test_web_report_isolates_manager_and_source_notes(monkeypatch, tmp_path, all_cms, fallback):
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.com")
    monkeypatch.setenv("BI_STATS_ALL_CMS", all_cms)
    monkeypatch.setenv("BI_ARCHIVE_PATH", str(tmp_path / "archive.sqlite3"))
    monkeypatch.setattr(bi_stats, "bi_enabled", lambda: True)
    monkeypatch.setattr(bi_stats, "load_cm_map", lambda: {"1106": "Dudi", "222": "Other"})
    old = [ROW_FOREIGN[0], date(2025, 1, 1), *ROW_FOREIGN[2:]]
    other = ["222", *ROW_KNOWN[1:8], 7, 2, 20, 80]
    raw = _raw([ROW_KNOWN, other, ROW_UNKNOWN_CM, ROW_FOREIGN, old])
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda: raw)
    if fallback:
        def unavailable(window):
            raise OSError("synthetic failure")

        monkeypatch.setattr(bi_archive, "ingest_bi_window", unavailable)
    frame, source, note = morning_service._read_stats_rows()
    assert source == "bi"
    assert frame.groupby("CM")[["$ Spend", "# Leads"]].sum().to_dict("index") == {
        "Dudi": {"$ Spend": 12.5, "# Leads": 5},
        "Other": {"$ Spend": 20, "# Leads": 7},
    }
    assert "coverage" not in (note or "")
    if fallback:
        assert "archive unavailable" in note and frame.attrs["archive_failed"]
    else:
        assert note is None
        monkeypatch.setattr(bi_stats, "bi_enabled", lambda: False)
        saved, source, note = morning_service._read_stats_rows()
        assert source == "archive" and note == morning_service.NOT_CONNECTED_NOTE
        assert sorted(saved["CM"]) == ["Dudi", "Other"]


def test_web_placeholder_codes_never_establish_ownership(monkeypatch):
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.com")
    raw = _raw([[code, *ROW_KNOWN[1:]] for code in ("", None, " unknown ", "1106")])
    rows = bi_stats.normalize(raw)
    rows.attrs["unmapped_cm_rows"] = 3
    result = bi_stats.assign_cm(rows, {"": "Dudi", "Unknown": "Dudi", "unknown": "Dudi", "1106": "Dudi"})
    assert result["$ Spend"].tolist() == [12.5]
    assert "unmapped_cm_rows" not in result.attrs
