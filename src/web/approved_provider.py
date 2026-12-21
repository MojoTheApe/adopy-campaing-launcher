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
    slot, key = grant["instance"], grant["key"]
    secret = os.environ.get("WEB_ONBOARDING_PROOF_KEY", "")
    if len(secret) < 32 or slot not in ("A", "B") or not re.fullmatch(r"[a-zA-Z0-9_-]{2,100}", key):
        raise ValueError("configuration")
    workspace = mlx_slots.claim_workspace(slot)
    if (not workspace or workspace != grant["workspace_id"] or mlx_slots.duplicate()
            or not mlx_slots.trusted_name(slot) or mlx_slots.trusted_name(slot) != grant["workspace"]):
        raise ValueError("workspace")
    token = os.environ["MULTILOGIN_AUTOMATION_TOKEN_" + slot]
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json", "Content-Type": "application/json"}

    class Metadata:
        @staticmethod
        def post(url, **kwargs):
            response = requests.post(url, allow_redirects=False, **kwargs)
            if response.status_code == 200:
                data = response.json().get("data")
                rows = data if isinstance(data, list) else data.get("profiles") or data.get("items") or data.get("list") or []
                if (not isinstance(rows, list) or len(rows) >= 100 or len(extract(response.json())) != len(rows)
                        or isinstance(data, dict) and int(data.get("total", len(rows))) > len(rows)):
                    raise ValueError("incomplete")
            return response

    profiles, error = search(Metadata, headers, key)
    matches = [p for p in profiles if p["name"].strip().split(" ", 1)[0].casefold() == key.casefold()]
    if error or len(matches) != 1:
        raise ValueError("no unique profile")
    profile = matches[0]
    response = requests.get("https://api.multilogin.com/workspace/folders", headers=headers,
                            timeout=12, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("folders")
    data = response.json()["data"]
    folders = data if isinstance(data, list) else data["folders"]
    if (not profile["folder_id"] or sum((f.get("folderID") or f.get("folder_id") or f.get("id"))
            == profile["folder_id"] for f in folders) != 1
            or os.environ.get("MULTILOGIN_AUTOMATION_TOKEN_" + slot) != token
            or mlx_slots.trusted_name(slot) != grant["workspace"]):
        raise ValueError("folder or slot changed")
    message = json.dumps(dict(profile, workspace_id=workspace, challenge=grant["challenge"],
                              action=action, ref=ref, at=int(time.time()*1000)), separators=(",", ":"))
    return {"message": message, "signature": hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()}
