"""Opt-in Windows profile companion. No listener, script interpreter or account store."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from config import token_vault


def _identity(origin, employee, device):
    site = urlsplit(origin)
    if (site.scheme != "https" or not site.hostname or origin != "https://" + site.hostname
            or not re.fullmatch(r"[a-z0-9.-]+", site.hostname)
            or not re.fullmatch(r"device:[a-z0-9_-]{1,80}", device)
            or not re.fullmatch(r"[^\s@]+@[^\s@]+", employee)):
        raise ValueError("Invalid enrollment")
    return {"origin": origin, "employee": employee, "device": device}


def enroll(path: Path):
    if path.exists():
        raise ValueError("Revoke the previous enrollment before replacement")
    config = _identity(input("Approved Hub HTTPS origin: ").strip(),
                       input("Employee email: ").strip().lower(),
                       "device:" + input("Assigned workstation slug: ").strip())
    key = secrets.token_hex(32)
    raw = token_vault.protect_bytes(json.dumps(dict(config, key=key)).encode())
    with path.open("xb") as out:
        out.write(raw)
    print("Provide this registration digest to the authorized administrator:")
    print(hashlib.sha256(key.encode()).hexdigest())


def exchange(config):
    import requests

    session = requests.Session()
    session.trust_env = False
    url = config["origin"] + "/v1/profile-device"

    def send(**data):
        response = session.post(url, json=dict(data, device=config["device"], employee=config["employee"], protocol=1),
                                headers={"Authorization": "Bearer " + config["key"]},
                                allow_redirects=False, timeout=(4, 8))
        if response.status_code == 403:
            raise PermissionError("Device enrollment refused")
        if response.status_code != 200:
            raise RuntimeError("Command unavailable")
        return response.json()
    return send


def launcher(instance):
    from src.meta_campaign_agent.multilogin_config import get_multilogin_instance
    from src.meta_campaign_agent.multilogin_launcher import MultiloginLauncher

    return MultiloginLauncher(get_multilogin_instance(instance))


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value and UUID(value).int != 0


def step(identity, send, provider=launcher, *, gone=None, notice=None):
    """At most one consumed, current, registered device command under a local lease."""
    from src.fb_ads_rpa.profile_lease import profile_lock
    if gone is None:
        from src.fb_api.profile import wait_gone as gone
    command = send(op="poll")["command"]
    if command is None:
        return "waiting"
    if (not isinstance(command, dict) or set(command) != {"id", "action", "epoch", "profile"}
            or command["action"] not in ("open", "close") or type(command["epoch"]) is not int
            or command["epoch"] < 1 or not _uuid(command["id"]) or not _uuid(command["profile"])):
        raise ValueError("Unexpected command")
    pid = command["profile"]
    if notice:
        notice("Pending local " + command["action"])
    lease = profile_lock(pid)
    if not lease.acquire(blocking=False):
        return "busy"
    try:
        grant = send(op="redeem", **command)
        if (any(grant.get(k) != command[k] for k in ("profile", "epoch", "action"))
                or any(grant.get(k) != identity[k] for k in ("employee", "device"))
                or not _uuid(grant.get("receipt")) or grant.get("instance") not in ("A", "B")
                or not isinstance(grant.get("folder"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", grant["folder"])
                or type(grant.get("until")) is not int):
            raise ValueError("Workstation or grant mismatch")
        result = "failed"
        try:
            client = provider(grant["instance"])
            folder = grant["folder"]
            if command["action"] == "open":
                if client.profile_run_state(pid) != "stopped":
                    raise RuntimeError("Initial closure is unknown")
                if not 0 < grant["until"] - time.time() * 1000 <= 15000:
                    raise RuntimeError("Expired command")
                if send(op="confirm", receipt=grant["receipt"], **command).get("ok") is not True:
                    raise RuntimeError("Ownership confirmation refused")
                if grant["until"] <= time.time() * 1000:
                    raise RuntimeError("Expired command")
                started = client.start_profile(folder, pid, headless=False)
                if started.profile_id == pid and client.profile_run_state(pid) == "running":
                    result = "opened"
            else:
                if not 0 < grant["until"] - time.time() * 1000 <= 15000:
                    raise RuntimeError("Expired command")
                client.stop_profile(pid, folder_id=folder)
                if gone(pid) and client.profile_run_state(pid) == "stopped":
                    result = "closed"
        except Exception:
            # Never emit provider payloads or infer that an ambiguous start has stopped.
            result = "failed"
        reply = send(op="report", receipt=grant["receipt"], result=result, **command)
        if reply.get("ok") is not True:
            raise RuntimeError("Receipt unconfirmed")
        return result
    finally:
        lease.release()


def self_test():
    """Installed console probe. Only an ephemeral synthetic profile and mock provider."""
    from types import SimpleNamespace
    from src.fb_ads_rpa.profile_lease import profile_lock
    identity = _identity("https://hub.example.test", "user@example.test", "device:demo")
    if token_vault.unprotect_bytes(token_vault.protect_bytes(b"fixture")) != b"fixture":
        return 1
    pid = str(uuid4())
    state = {"running": False}
    def start(folder, profile, headless):
        if profile != pid or headless or not profile_lock(pid).held_by_current_thread():
            raise ValueError("Lease not held")
        state["running"] = True
        return SimpleNamespace(profile_id=pid)
    def stop(profile, folder_id):
        state["running"] = False
    client = SimpleNamespace(profile_run_state=lambda _: "running" if state["running"] else "stopped",
                             start_profile=start, stop_profile=stop)
    for action, result, epoch in (("open", "opened", 3), ("close", "closed", 4)):
        command = dict(id=str(uuid4()), action=action, profile=pid, epoch=epoch)
        def send(op, **body):
            if op == "poll":
                return {"command": command}
            if op == "redeem":
                return dict(identity, **command, folder="demo", instance="A", receipt=str(uuid4()),
                            until=int(time.time()*1000)+10000)
            if op == "confirm":
                return {"ok": True}
            return {"ok": body["result"] == result}
        if step(identity, send, lambda _: client, gone=lambda _: not state["running"]) != result:
            return 1
    return int(state["running"])


def main(mode, directory):
    if not sys.stdout:
        return 2
    path = Path(directory) / "profile-agent.dpapi"
    try:
        if mode == "--profile-agent-check":
            return self_test()
        if mode == "--profile-agent-enroll":
            enroll(path)
            return 0
        config = json.loads(token_vault.unprotect_bytes(path.read_bytes()))
        identity = _identity(config["origin"], config["employee"], config["device"])
        send = exchange(config)
        previous = None
        while True:
            try:
                current = step(identity, send, notice=lambda msg: print(msg, flush=True))
            except PermissionError:
                print("Enrollment refused. Contact your administrator.")
                return 3
            except Exception:
                current = "offline or unconfirmed; verify ownership before use"
            if current != previous:
                print("Profile companion:", current, flush=True)
                previous = current
            time.sleep(5)
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("Profile companion unavailable. Check your enrollment and local setup.")
        return 1
