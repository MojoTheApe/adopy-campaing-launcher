from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import requests

from src.meta_campaign_agent.multilogin_config import MultiloginInstanceConfig

log = logging.getLogger(__name__)

# ACL-2040: сколько раз спрашивать основной адрес остановки и пауза между.
_STOP_PRIMARY_TRIES = 3
_STOP_RETRY_PAUSE_S = 2.0


#: ACL-2300: `status` values of /profile/statuses. Anything else is "unknown" -> no lock release.
#: Adjust here once the live strings for a hand-opened and a "Locked" profile are captured.
MLX_RUNNING_STATUSES = frozenset({"running", "starting", "stopping", "browser_running",
                                  "browser_starting", "browser_stopping"})
MLX_STOPPED_STATUSES = frozenset({"stopped"})


def _reply_message(r: Any) -> str:
    try:
        body = r.json()
        status = body.get("status") if isinstance(body, dict) else None
        msg = status.get("message") if isinstance(status, dict) else r.text
    except ValueError:
        msg = r.text[:200]
    return msg or ""


def _already_stopped(r: Any) -> bool:
    return "already stopped" in _reply_message(r).lower()


class MultiloginLauncherError(RuntimeError):
    """Отказ лаунчера. `status` / `error_code` — для классификации (ACL-1826):
    403 FORBIDDEN_REQUEST на слоте B значит потерю общей сессии Multilogin."""

    def __init__(self, message: str = "", *, status: int | None = None, error_code: str = ""):
        super().__init__(message)
        self.status = status
        self.error_code = error_code


@dataclass
class StartedProfile:
    profile_id: str
    folder_id: str
    port: str | None = None
    ws_endpoint: str | None = None
    # Аддитивный признак (ACL-1760): True только когда запуск был настоящим стартом.
    # Ответ 409 / «уже запущен» его не ставит: профиль чужой, закрывать его нельзя.
    newly_started: bool = False


#: ACL-2822: сколько секунд не спрашиваем адрес поиска folder_id, который не ответил и ни разу не отвечал.
DEAD_ENDPOINT_TTL_S = 600.0
_folder_ok: set[str] = set()
_folder_dead: dict[str, float] = {}


def _order_folder_endpoints(endpoints: list[str], now: float | None = None) -> list[str]:
    now = time.monotonic() if now is None else now
    ordered = [e for e in endpoints if e in _folder_ok] + [e for e in endpoints if e not in _folder_ok]
    alive = [e for e in ordered if now - _folder_dead.get(e, -DEAD_ENDPOINT_TTL_S) >= DEAD_ENDPOINT_TTL_S
             or e in _folder_ok]
    return alive or ordered[-1:]


def _note_folder_endpoint(endpoint: str, *, answered: bool) -> None:
    if answered:
        _folder_ok.add(endpoint)
        _folder_dead.pop(endpoint, None)
    elif endpoint not in _folder_ok:
        _folder_dead[endpoint] = time.monotonic()


def _retire_failed_folder_endpoints(failed: list[str], any_answered: bool) -> None:
    """ACL-2822: адрес помечаем мёртвым только если другой адрес в этом же поиске ответил успешно.
    Если не ответил ни один — это сбой сети или самого поиска, а не адреса, и ничего не запоминаем."""
    if any_answered:
        for ep in failed:
            _note_folder_endpoint(ep, answered=False)


class MultiloginLauncher:
    def __init__(self, config: MultiloginInstanceConfig, *, timeout: float = 120.0):
        self.config = config
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.config.automation_token}",
        }

    def _resolve_folder_id(self, profile_id: str) -> str | None:
        """Try to find folder_id for a profile_id via the workspace profiles API.

        ACL-2822: адрес, который уже отвечал, идёт первым; адрес, который не ответил (ошибка или не 200)
        и ни разу не отвечал, пропускаем на `DEAD_ENDPOINT_TTL_S` секунд — без него ждали до 15 с зря.
        Последний оставшийся адрес спрашиваем всегда: пропуск не должен лишить нас обоих.
        """
        endpoints = _order_folder_endpoints([
            f"{self.config.launcher_base_v2.split('/api/')[0]}/profile?limit=100",
            f"https://api.multilogin.com/profile?limit=100",
        ])
        failed: list[str] = []
        any_answered = False
        for ep in endpoints:
            try:
                r = requests.get(ep, headers=self._headers(), timeout=15)
                if r.status_code != 200:
                    failed.append(ep)
                    continue
                any_answered = True
                _note_folder_endpoint(ep, answered=True)
                body = r.json()
                data = body.get("data") or {}
                profiles = data.get("profiles") if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for p in (profiles or []):
                    pid = p.get("profile_id") or p.get("id") or ""
                    if pid == profile_id:
                        _retire_failed_folder_endpoints(failed, any_answered)
                        return p.get("folder_id") or p.get("folderID") or None
            except Exception:
                failed.append(ep)
                continue
        _retire_failed_folder_endpoints(failed, any_answered)
        return None

    def start_profile(self, folder_id: str | None, profile_id: str, *, headless: bool = False) -> StartedProfile:
        # ACL-3173 layer 2: a profile with a buyer is never started, even by a path without a lease.
        from src.web import buyer_holds

        buyer_holds.check_profile_id(profile_id, "multilogin start")
        # ACL-3639: данные профиля на этой машине называют его слот — в другом слоте его не открываем.
        from src.web import mlx_slots

        own_slot = mlx_slots.profile_binding(profile_id)[1]
        used_slot = getattr(self.config, "instance_id", "")
        if own_slot and used_slot and own_slot != used_slot:
            raise MultiloginLauncherError(
                f"This Multilogin profile belongs to slot {own_slot}, and the account is set to slot {used_slot}. "
                "Connect the account again in Accounts.")
        headless_str = 'true' if headless else 'false'
        resolved_folder = (folder_id or "").strip() or None

        # If no folder_id, try to look it up via profiles API
        if not resolved_folder:
            resolved_folder = self._resolve_folder_id(profile_id)

        if not resolved_folder:
            raise MultiloginLauncherError(
                f"profile_id={profile_id}: could not determine folder_id. "
                "Please open the Multilogin app, find the profile, copy its Folder ID "
                "and save it via the dashboard."
            )

        url = (
            f"{self.config.launcher_base_v2}/profile/f/{resolved_folder}/p/{profile_id}/start"
            f"?automation_type=playwright&headless_mode={headless_str}"
        )
        request_headers = self._headers()
        from src.web import profile_ownership
        profile_ownership.require_dispatch_lease(profile_id)
        buyer_holds.check_profile_id(profile_id, "multilogin start dispatch")
        r = requests.get(url, headers=request_headers, timeout=self.timeout)
        try:
            body: dict[str, Any] = r.json()
        except ValueError:
            raise MultiloginLauncherError(f"Start profile: invalid JSON HTTP {r.status_code}: {r.text[:500]}")

        if r.status_code >= 400:
            status_block = body.get("status") or {}
            msg = status_block.get("message") if isinstance(status_block, dict) else r.text
            error_code = (status_block.get("error_code") or "").upper() if isinstance(status_block, dict) else ""

            # Profile already running — Multilogin returns port in data even on error
            already_running = (
                "ALREADY_RUNNING" in error_code
                or "PROFILE_ALREADY_RUNNING" in error_code
                or "ALREADY RUNNING" in (msg or "").upper()
                or "already running" in (msg or "").lower()
                or "browser process is running" in (msg or "").lower()
                or "can't lock profile" in (msg or "").lower()
                or "cant lock profile" in (msg or "").lower()
                or "cannot lock" in (msg or "").lower()
                or r.status_code == 409
            )
            if already_running:
                data = body.get("data") if isinstance(body.get("data"), dict) else {}
                port = data.get("port")
                ws = data.get("wsEndpoint") or data.get("ws_endpoint") or data.get("webSocketDebuggerUrl")
                if port:
                    # Reuse the running profile's debug port
                    if isinstance(ws, str) and ws.startswith("ws://"):
                        ws = None
                    return StartedProfile(
                        profile_id=profile_id,
                        folder_id=resolved_folder or "",
                        port=str(port),
                        ws_endpoint=str(ws).strip() if ws else None,
                    )
                # No port in response — try to get it from the running-profiles endpoint
                running_port = self._get_running_profile_port(profile_id)
                if running_port:
                    return StartedProfile(
                        profile_id=profile_id,
                        folder_id=resolved_folder or "",
                        port=running_port,
                    )
            if r.status_code in (403, 404):
                from src.web import operational_auth

                grant = operational_auth.current_grant()
                if grant and grant.slot_missing and grant.profile_id == profile_id.lower():
                    # ACL-3639: слот нигде не записан, открывали как A — другой слот не пробуем.
                    log.warning("Multilogin start HTTP %s for profile %s with no saved slot: %s",
                                r.status_code, profile_id, r.text[:500])
                    # Причину отказа Multilogin не прячем; ответ 404 человеку дословно не показываем.
                    cause = f": {msg}" if r.status_code == 403 and msg else ""
                    raise MultiloginLauncherError(
                        f"Multilogin refused to open this profile{cause}. "
                        + operational_auth.missing_message(["multilogin_instance"]))
            if r.status_code == 404:
                log.warning("Multilogin start HTTP 404 for profile %s: %s", profile_id, r.text[:500])
                raise MultiloginLauncherError(
                    "This Multilogin profile was removed or belongs to another workspace. "
                    "Find it by name in Accounts and connect it again.", status=404, error_code=error_code)
            raise MultiloginLauncherError(f"Start profile failed HTTP {r.status_code}: {msg}",
                                          status=r.status_code, error_code=error_code)

        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        port = data.get("port")
        ws = data.get("wsEndpoint") or data.get("ws_endpoint") or data.get("webSocketDebuggerUrl")
        if isinstance(ws, str) and ws.startswith("ws://"):
            # Playwright connect_over_cdp expects http URL; strip ws:// host part if full URL given
            ws = None
        return StartedProfile(
            profile_id=profile_id,
            folder_id=resolved_folder or "",
            port=str(port) if port else None,
            ws_endpoint=str(ws).strip() if ws else None,
            newly_started=True,
        )

    def _get_running_profile_port(self, profile_id: str) -> str | None:
        """Query the launcher for the debug port of an already-running profile."""
        # Multilogin X: GET /profile/f/{folder}/p/{profile_id} or /running-profiles
        for endpoint in [
            f"{self.config.launcher_base_v2}/profile/running",
            f"{self.config.launcher_base_v1}/profile/running",
            f"{self.config.launcher_base_v2}/profiles/running",
        ]:
            try:
                r = requests.get(endpoint, headers=self._headers(), timeout=10)
                if r.status_code != 200:
                    continue
                items = r.json()
                if isinstance(items, dict):
                    items = items.get("data") or []
                if not isinstance(items, list):
                    continue
                for item in items:
                    pid = item.get("profile_id") or item.get("id") or ""
                    if pid == profile_id:
                        port = item.get("port") or item.get("debug_port")
                        if port:
                            return str(port)
            except Exception:
                continue
        return None

    def profile_run_state(self, profile_id: str) -> str | None:
        """What Multilogin says about one profile: "running", "stopped" or None (unknown) (ACL-2300).

        Read-only `GET /api/v1/profile/statuses` (`data.states`, keyed by profile id). On the real
        launcher `states` also lists profiles that are NOT running, with status "stopped", so the
        decision is made from the `status` value, never from presence alone. A profile absent from
        `states` is "stopped". Non-200, a bad shape (no `data.states` dict), an exception, or a
        status that is neither in MLX_RUNNING_STATUSES nor in MLX_STOPPED_STATUSES (empty or
        non-string included) is None: the caller must not release the lock then.
        """
        try:
            r = requests.get(f"{self.config.launcher_base_v1}/profile/statuses",
                             headers=self._headers(), timeout=10)
            if r.status_code != 200:
                return None
            body = r.json()
            data = body.get("data") if isinstance(body, dict) else None
            states = data.get("states") if isinstance(data, dict) else None
        except Exception:
            return None
        if not isinstance(states, dict):
            return None
        entry = states.get(profile_id)
        if entry is None:
            for key, value in states.items():
                if isinstance(value, dict) and value.get("profile_id") == profile_id:
                    entry = value
                    break
        if entry is None:
            return "stopped"
        status = entry.get("status") if isinstance(entry, dict) else None
        if not isinstance(status, str):
            return None
        status = status.strip().lower()
        if status in MLX_RUNNING_STATUSES:
            return "running"
        if status in MLX_STOPPED_STATUSES:
            return "stopped"
        return None

    def release_stale_lock(self, profile_id: str, folder_id: str | None = None) -> None:
        """Release the lock Multilogin X keeps on a profile that was stopped by hand (ACL-2300).

        After a manual Stop, MLX Desktop shows the profile as "Locked" until someone clicks it,
        and a start answers HTTP 500 "can't lock profile". The only documented launcher call that
        releases a profile is the stop call of Multilogin's own Postman collection
        (`GET /api/v1/profile/stop/p/{profile_id}`, see `stop_profile`); there is no separate
        documented unlock address, and none is invented here. A profile that is not running
        answers "already stopped", which `stop_profile` treats as done.

        The caller must have checked that the profile is NOT running on this machine.
        Raises MultiloginLauncherError when the launcher refuses.
        """
        self.stop_profile(profile_id, folder_id=folder_id)

    def stop_profile(self, profile_id: str, folder_id: str | None = None) -> None:
        """Stop a running MLX profile through the launcher.

        The address is `GET /api/v1/profile/stop/p/{profile_id}` — no folder in
        the path, unlike start. Taken from Multilogin's own Postman collection
        and confirmed on launcher 12.13.0 (2026-09-16): a profile that is not
        running answers 500 "profile already stopped", which is a structured
        reply and not a routing miss.

        Before that the code tried three other addresses, and every one of
        them was "404 page not found" on the launcher in use. The caller then
        fell back to killing Mimic for the profile, and the run survived — but
        a kill is not a stop: the profile's state is whatever Chrome flushed,
        and Multilogin's own "in use by" for it is left to time out. The first
        live run after ACL-1200 went that way (FacebookDQ501, 12:08:36).

        "Already stopped" is treated as done: the caller wanted the profile
        not running, and it is not. The old addresses stay as a tail, so a
        launcher that still serves one of them keeps working; a 404 is logged
        with the address it came from, once, so the next move of the API can
        be read off the log instead of rediscovered.
        """
        candidates = [f"{self.config.launcher_base_v1}/profile/stop/p/{profile_id}"]
        resolved_folder = (folder_id or "").strip() or None
        if resolved_folder:
            candidates.append(
                f"{self.config.launcher_base_v2}/profile/f/{resolved_folder}/p/{profile_id}/stop"
            )
        candidates += [
            f"{self.config.launcher_base_v2}/profile/{profile_id}/stop",
            f"{self.config.launcher_base_v1}/profile/stop",
        ]

        last_err: str = ""
        # ACL-2040: обрыв или 5xx на основном адресе — не «маршрута нет».
        # 16.10 23:10 (Doc120) один такой сбой отправил перебор к старым
        # адресам, все ответили 404, окно осталось открытым, а в ошибке стоял
        # 404 последнего — настоящая причина терялась. Основной адрес теперь
        # спрашивается ещё до двух раз, а его сбой и попадает в ошибку.
        primary_err: str = ""
        for index, url in enumerate(candidates):
            params = {"profile_id": profile_id} if url.endswith("/profile/stop") else {}
            tries = _STOP_PRIMARY_TRIES if index == 0 else 1
            r = None
            for attempt in range(tries):
                if attempt:
                    time.sleep(_STOP_RETRY_PAUSE_S)
                try:
                    r = requests.get(url, headers=self._headers(), params=params, timeout=self.timeout)
                except requests.Timeout as exc:
                    # Зависший лаунчер: повтор ждал бы ещё полный таймаут,
                    # пока держится замок профиля. Не повторяем.
                    last_err = str(exc)
                    r = None
                    break
                except Exception as exc:
                    last_err = str(exc)
                    r = None
                    continue
                if r.status_code < 500 or _already_stopped(r):
                    break
                last_err = f"HTTP {r.status_code}: {_reply_message(r)}"
            if r is None or (r.status_code >= 500 and not _already_stopped(r)):
                if index == 0:
                    primary_err = last_err
                    log.warning("MLX stop on the main address failed %d times: %s", tries, last_err)
                continue
            if r.status_code < 400:
                return
            msg = _reply_message(r)
            if "already stopped" in msg.lower():
                return
            last_err = f"HTTP {r.status_code}: {msg}"
            if r.status_code == 404:
                log.info("MLX stop address not served here: %s", url.split("/api/", 1)[-1])
                continue
            break
        if primary_err:
            last_err = f"(main address) {primary_err}; older addresses: {last_err}"
        raise MultiloginLauncherError(f"Stop profile failed {last_err}")
