"""Paired staging release. Only an authorized host supervisor may supply the lease."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Protocol

from src.web_source_identity import verify_export


@dataclass(frozen=True)
class Pair:
    action_root: Path
    working_directory: Path
    install_dir: Path


class Lease(Protocol):
    """Exclusive maintenance lock, including admission of new work."""

    def isolated_owner(self) -> bool: ...
    def idle(self) -> bool: ...
    def current(self) -> Pair: ...
    def environment_matches(self, root: Path) -> bool: ...
    def trusted_tls(self) -> bool: ...
    def protected_backup_verified(self) -> bool: ...
    def checkpoint(self, previous: Pair) -> bool: ...
    def activate(self, target: Pair) -> None: ...
    def gateway_version(self) -> str: ...
    def dashboard_version(self) -> str | None: ...
    def synthetic_dashboard(self) -> bool: ...
    def restore_and_verify(self, previous: Pair) -> bool: ...


class Supervisor(Protocol):
    def staging_lease(self) -> AbstractContextManager[Lease]: ...


class ReleaseError(RuntimeError):
    pass


def require(condition: bool, reason: str) -> None:
    if condition is not True:
        raise ReleaseError(reason)


def update_staging(host: Supervisor | None, root: Path, approved_sha: str) -> str:
    """The operator supplies the independently reviewed SHA, never a branch."""
    if host is None:
        raise ReleaseError("No authorized Staging supervisor")
    require(re.fullmatch(r"[0-9a-f]{40}", approved_sha) is not None, "Invalid SHA")
    expected = "source-" + approved_sha
    target = Pair(root, root, root)
    with host.staging_lease() as lease:
        require(lease.isolated_owner(), "Unconfirmed Staging ownership")
        require(root.resolve(strict=True) == root, "Ambiguous candidate")
        require(verify_export(root)["tag"] == expected, "Wrong export")
        require(lease.environment_matches(root), "Unverified environment")
        require(lease.trusted_tls(), "TLS not verified")
        require(lease.idle(), "Active work")
        previous = lease.current()
        require(lease.protected_backup_verified(), "Backup failed")
        require(lease.checkpoint(previous), "No durable rollback checkpoint")
        require(lease.current() == previous and lease.idle() is True, "State changed")
        try:
            lease.activate(target)
            return _verify_pair(lease, target, expected)
        except BaseException:
            try:
                restored = lease.restore_and_verify(previous) is True and lease.current() == previous
            except Exception:
                restored = False
            if not restored:
                raise ReleaseError("Rollback unconfirmed, keep maintenance lock") from None
            raise


def _verify_pair(lease: Lease, target: Pair, expected: str) -> str:
    require(lease.current() == target, "Startup paths differ")
    require(lease.gateway_version() == expected, "Gateway mismatch")
    require(lease.synthetic_dashboard(), "Synthetic check failed")
    child = lease.dashboard_version()
    if child is None:
        return "pending-login"
    require(child == expected, "Dashboard mismatch")
    return "verified"


def check_after_login(host: Supervisor, root: Path, approved_sha: str) -> str:
    """Recheck without requesting another activation or backup."""
    require(re.fullmatch(r"[0-9a-f]{40}", approved_sha) is not None, "Invalid SHA")
    expected = "source-" + approved_sha
    with host.staging_lease() as lease:
        require(lease.isolated_owner(), "Unconfirmed Staging ownership")
        require(root.resolve(strict=True) == root, "Ambiguous candidate")
        require(verify_export(root)["tag"] == expected, "Wrong export")
        require(lease.environment_matches(root), "Unverified environment")
        require(lease.trusted_tls(), "TLS not verified")
        return _verify_pair(lease, Pair(root, root, root), expected)
