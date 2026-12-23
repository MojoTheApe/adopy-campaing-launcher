from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from src import web_staging_release as release


SHA = "a" * 40
TAG = "source-" + SHA


@pytest.fixture
def staging(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(release, "verify_export", lambda path: {"tag": TAG})
    host = Mock(spec=release.Supervisor)
    lease = Mock(spec=release.Lease)
    host.staging_lease.return_value = nullcontext(lease)
    previous = release.Pair(root / "old", root / "old", root / "older")
    lease.current.return_value = previous
    for name in ("isolated_owner", "idle", "environment_matches", "trusted_tls",
                 "protected_backup_verified", "checkpoint", "synthetic_dashboard"):
        getattr(lease, name).return_value = True
    lease.gateway_version.return_value = lease.dashboard_version.return_value = TAG

    def switch(pair):
        lease.current.return_value = pair
        return True

    lease.activate.side_effect = switch
    lease.restore_and_verify.side_effect = switch
    return host, root, lease, previous


@pytest.mark.parametrize("gate", ["idle", "isolated_owner", "environment_matches", "trusted_tls",
                                  "protected_backup_verified", "checkpoint"])
def test_block(staging, gate):
    host, root, lease, _ = staging
    getattr(lease, gate).return_value = False
    with pytest.raises(release.ReleaseError):
        release.update_staging(host, root, SHA)
    lease.activate.assert_not_called()


def test_missing_control_or_wrong_export(staging):
    host, root, lease, _ = staging
    for provider in (None, host):
        with pytest.raises(release.ReleaseError):
            release.update_staging(provider, root, "b" * 40)
    lease.activate.assert_not_called()


@pytest.mark.parametrize("failure", ["gateway_version", "dashboard_version", "synthetic_dashboard",
                                     "partial", "exception", "rollback"])
def test_restore(staging, failure):
    host, root, lease, previous = staging
    if failure == "partial":
        lease.activate.side_effect = None
    elif failure == "exception":
        lease.activate.side_effect = OSError()
    elif failure == "rollback":
        lease.dashboard_version.return_value = "old"
        lease.restore_and_verify.side_effect = OSError()
    else:
        getattr(lease, failure).return_value = False
    with pytest.raises((release.ReleaseError, OSError)) as error:
        release.update_staging(host, root, SHA)
    if failure == "rollback":
        assert "Rollback unconfirmed" in str(error.value)
    lease.restore_and_verify.assert_called_once_with(previous)


@pytest.mark.parametrize("child,result", [(TAG, "verified"), (None, "pending-login")])
def test_pair(staging, child, result):
    host, root, lease, _ = staging
    lease.dashboard_version.return_value = child
    assert release.update_staging(host, root, SHA) == result
    assert lease.current() == release.Pair(root, root, root)
    lease.restore_and_verify.assert_not_called()


def test_pending_recheck_never_switches_again(staging):
    host, root, lease, _ = staging
    lease.dashboard_version.return_value = None
    assert release.update_staging(host, root, SHA) == "pending-login"
    lease.dashboard_version.return_value = "old"
    with pytest.raises(release.ReleaseError, match="Dashboard mismatch"):
        release.check_after_login(host, root, SHA)
    lease.dashboard_version.return_value = TAG
    assert release.check_after_login(host, root, SHA) == "verified"
    lease.activate.assert_called_once()
    lease.protected_backup_verified.assert_called_once()
