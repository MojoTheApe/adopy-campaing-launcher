"""Unknown diagnostics use only the current scoped Hub response."""
import pytest

from src.web import operational_feed
from tests.test_acl3370_operational_feed import BINDING, REF, current, feed_data, rows  # noqa: F401


def test_missing_state_for_41_accounts(current):
    state, calls = current
    state["feed"] = feed_data(accounts=[
        dict(BINDING, canonical_id=str(100+i), key=str(i), ready=True) for i in range(41)
    ])
    status, data = operational_feed.read("", "")
    assert status == 200 and data["summary"]["statuses"] == {"unknown": 41}
    assert {r["status_reason"] for r in rows(data)} == {"state_unavailable"}
    assert len(calls) == 2


@pytest.mark.parametrize("fields,reason", [
    ({}, "no_confirmation"),
    ({"latest_attempt": "partial"}, "partial"),
    ({"latest_attempt": "failed"}, "failed"),
    ({"observed_at": "2026-12-01T12:00:00Z", "stale": True}, "stale"),
    ({"observed_at": "2026-12-01T12:00:00Z"}, "unresolved"),
    ({"binding_ref": "wrong"}, "no_unique_match"),
])
def test_unknown_evidence(current, fields, reason):
    state, _ = current
    obs = dict(BINDING, status="unknown", binding_ref=REF, latest_attempt_at="2026-12-02T12:00:00Z")
    state.update(state_status=200, observations=[{**obs, **fields}])
    row = rows(operational_feed.read("", "")[1])[0]
    assert row["status"] == "unknown" and row["status_reason"] == reason
    assert ("latest_attempt_at" in row) == (reason != "no_unique_match")
