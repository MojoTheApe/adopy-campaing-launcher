"""Open and close one AdsPower profile under the same rules as a Multilogin one.

Order: provider match, the profile's own lock key, the proxy, then the window. A profile without a
proxy, or whose proxy cannot be read, is never opened or attached to: it would reach Facebook from
this computer's own IP address.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from src.adspower import INSTANCE, binding_matches, canonical_id
from src.adspower.client import TIMEOUT, AdsPowerClient, AdsPowerError

NO_PROXY_MESSAGE = ("This AdsPower profile has no proxy set, so it would reach Facebook from this computer's own "
                    "IP address. Add the proxy to the profile in AdsPower, then try again.")
UNKNOWN_PROXY_MESSAGE = "AdsPower did not say which proxy this profile uses, so it was not opened."
ELSEWHERE_MESSAGE = ("This AdsPower profile is open on another computer. Close it there, then try again. "
                     "Nothing was started.")
MISMATCH_MESSAGE = "The profile id and its connection name different browsers (AdsPower and Multilogin)."
PORT_WAIT_S = 40.0
STOP_WAIT_S = 45.0
POLL_S = 1.0


def _wait_port(client: Any, profile_id: str, sleep: Callable[[float], None], budget_s: float) -> str:
    waited = 0.0
    while True:
        state = client.state(profile_id)
        if state.active and state.port:
            return state.port
        if waited >= budget_s:
            return ""
        sleep(POLL_S)
        waited += POLL_S


def open_adspower(profile_id: str, folder_id: str, instance: str, *,
                  on_wait: Callable[[str], None] | None = None,
                  client_factory: Callable[[], Any] = AdsPowerClient,
                  sleep: Callable[[float], None] = time.sleep):
    """``OpenedProfile`` of a window that was open already, or that this call opened."""
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError, physical_profile_key
    from src.fb_ads_rpa.profile_trouble import NO_PROXY
    from src.fb_api import launch
    from src.fb_api.profile import OpenedProfile, ProfileError, _sync_error, _wait_for_sync
    from src.web import buyer_holds, operational_auth, profile_ownership

    pid = canonical_id(profile_id)
    if not pid or not binding_matches(profile_id, instance):
        raise ProfileError(MISMATCH_MESSAGE, code="provider_mismatch")
    # `buyer_holds` skips an id the lease does not know, so an unknown key must stop here, not pass.
    try:
        physical_profile_key(pid)
    except ProfileLeaseError as exc:
        raise ProfileError(f"{exc} Nothing was started.", code="profile_lease") from exc
    buyer_holds.check_profile_id(pid, "adspower start")

    try:
        client = client_factory()
        has_proxy = client.info(pid).has_proxy
        if has_proxy is not True:
            raise ProfileError(NO_PROXY_MESSAGE if has_proxy is False else UNKNOWN_PROXY_MESSAGE, code=NO_PROXY)
        state = client.state(pid)
        if state.active:
            port = state.port or _wait_port(client, pid, sleep, PORT_WAIT_S)
            if not port:
                raise ProfileError("The profile is open in AdsPower but has no automation port. Close it in AdsPower, "
                                   "then try again. Nothing was stopped.", code="open_by_hand")
            return OpenedProfile(pid, folder_id, INSTANCE, port, None, False, client)
        if client.opened_elsewhere(pid):
            raise ProfileError(ELSEWHERE_MESSAGE, code="open_elsewhere")
        why = _wait_for_sync(pid, on_wait, sleep)
        if why:
            raise _sync_error(why)
        with launch.pacer().slot():
            # The wait above can be long: assignment, hold and lease are checked again right before the start.
            operational_auth.verify_actual_profile(pid, folder_id, instance)
            profile_ownership.require_dispatch_lease(pid)
            buyer_holds.check_profile_id(pid, "adspower start dispatch")
            try:
                port = client.start(pid)
            except AdsPowerError as exc:
                if exc.code != TIMEOUT:
                    raise
                port = ""   # the window may still be coming up: look, never send a second start
        port = port or _wait_port(client, pid, sleep, PORT_WAIT_S)
        if not port:
            raise ProfileError("AdsPower did not finish opening the profile. Check its window in AdsPower, "
                               "then try again. Nothing was stopped.", code="profile_closing")
    except AdsPowerError as exc:
        raise ProfileError(str(exc), code=exc.code) from exc
    launch.mark_started(port, pid)
    launch.mark_reopened(pid)
    return OpenedProfile(pid, folder_id, INSTANCE, port, None, True, client, started_now=True)


def stop_adspower(profile_id: str, *, client_factory: Callable[[], Any] = AdsPowerClient,
                  sleep: Callable[[float], None] = time.sleep) -> str:
    """Close the profile through AdsPower only, never by killing a process: "closed" or "still_running"."""
    from src.fb_api import launch, stop_log

    pid = canonical_id(profile_id)
    if not pid:
        raise AdsPowerError(MISMATCH_MESSAGE, "provider_mismatch")
    client = client_factory()
    if not client.state(pid).active:
        return "closed"
    launch.wait_start_settled(pid)
    client.stop(pid)
    stop_log.record_stop(pid)
    waited = 0.0
    while client.state(pid).active:
        if waited >= STOP_WAIT_S:
            return "still_running"
        sleep(POLL_S)
        waited += POLL_S
    return "closed"
