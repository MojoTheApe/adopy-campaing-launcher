"""Attest only the exact Hub-approved account using the acting admin's ACM slot."""
import hashlib
import hmac
import json
import os
import re
import time

import requests

from src.web import mlx_slots


def attest(grant, action, ref, search, extract):
    key = grant["key"]
    secret = os.environ.get("WEB_ONBOARDING_PROOF_KEY", "")
    if len(secret) < 32 or not re.fullmatch(r"[a-zA-Z0-9_-]{2,100}", key):
        raise ValueError("configuration")

    def connected():
        return {s: (mlx_slots.claim_workspace(s), mlx_slots.trusted_name(s),
                    os.environ.get("MULTILOGIN_AUTOMATION_TOKEN_" + s))
                for s in mlx_slots.SLOTS if mlx_slots.has_token(s)}

    slots = connected()
    if not slots or any(not w or not n for w, n, _ in slots.values()) or mlx_slots.duplicate():
        raise ValueError("workspace")

    class Metadata:
        @staticmethod
        def post(url, **kwargs):
            response = requests.post(url, allow_redirects=False, **kwargs)
            if response.status_code == 200:
                data = response.json().get("data")
                rows = data if isinstance(data, list) else next(
                    (data[k] for k in ("profiles", "items", "list") if k in data), None)
                if (not isinstance(rows, list) or len(rows) >= 100 or len(extract(response.json())) != len(rows)
                        or isinstance(data, dict) and int(data.get("total", len(rows))) > len(rows)):
                    raise ValueError("incomplete")
            return response

    profiles, error = search(key, transport=Metadata)
    matches = [p for p in profiles if p["name"].strip().split(" ", 1)[0].casefold() == key.casefold()]
    if error or len(matches) != 1:
        raise ValueError("no unique profile")
    profile = matches[0]
    slot = profile["instance"]
    workspace, name, token = slots[slot]
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    response = requests.get("https://api.multilogin.com/workspace/folders", headers=headers,
                            timeout=12, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("folders")
    data = response.json()["data"]
    folders = data if isinstance(data, list) else data["folders"]
    if (not profile["folder_id"] or sum((f.get("folderID") or f.get("folder_id") or f.get("id"))
            == profile["folder_id"] for f in folders) != 1
            or slots != connected()):
        raise ValueError("folder or slot changed")
    message = json.dumps(dict(profile, workspace=name, workspace_id=workspace, challenge=grant["challenge"],
                              action=action, ref=ref, at=int(time.time()*1000)), separators=(",", ":"))
    return {"message": message, "signature": hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()}
