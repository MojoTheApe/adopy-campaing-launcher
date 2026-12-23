"""Builder account lookup and explicit registration through the named Hub."""
import os
import re

from src.web import builder_access, operational_auth as auth
from src.web.approved_provider import attest


def _hub(actor, key, payload):
    import httpx

    url, headers = builder_access.proof_headers(actor, "builder-add-v1")
    try:
        response = httpx.post(url + "/v1/web-onboarding", follow_redirects=False, timeout=15,
                              headers={"Authorization": "Bearer " + key, **headers}, json=payload)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise auth.Denied(503, "Hub unavailable. Refresh the account list.") from None
    if response.status_code == 404:
        raise auth.Denied(404, "No approved match. Ask an admin to verify the account, owner and Meta ID.")
    if response.status_code in (403, 409) and isinstance(data, dict):
        raise auth.Denied(response.status_code, data.get("error") or "Check the approved account.")
    if response.status_code != 200 or not isinstance(data, dict):
        raise auth.Denied(503, "Hub onboarding is unavailable.")
    return data


def onboard(body, codes, search, extract):
    if not builder_access.enabled():
        raise auth.Denied(403, "Shared Builder is unavailable.")
    if not isinstance(body, dict):
        raise auth.Denied(400, "Invalid request.")
    action, query, country = (body.get(k) for k in ("action", "query", "country"))
    confirm = action == "confirm"
    fields = {"action", "query", "country"} | ({"ref"} if confirm else set())
    if "owner_choice" in body:
        fields.add("owner_choice")
    ref = body.get("ref", "")
    if (set(body) != fields or action not in ("preview", "confirm")
            or not isinstance(query, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{2,100}", query)
            or not isinstance(country, str) or not country.strip() or len(country) > 100
            or confirm and (not isinstance(ref, str) or not re.fullmatch("[a-f0-9]{64}", ref))):
        raise auth.Denied(400, "Enter an account number or exact account key.")
    actor, key = auth._named_key()
    if not confirm:
        matches = [r for r in builder_access.options()
                   if auth.account_key(r["name"]) == auth.account_key(query)
                   or query.isdigit() and r["name"].split()[0].endswith(query)]
        if len(matches) > 1:
            raise auth.Denied(409, "Several accounts match. Enter the complete account key.")
        if matches:
            return {"existing": matches[0]}
    code = codes.get(country.strip().lower(), country.strip().upper())
    if code not in codes.values():
        raise auth.Denied(400, "Choose a recognised country.")
    payload = dict(query=query, builder_country=code, environment=os.getenv("WEB_ONBOARDING_ENV", ""))
    if not payload["environment"]:
        raise auth.Denied(503, "Hub onboarding is not configured.")
    if "owner_choice" in body:
        if payload["environment"] != "acl-qa2428":
            raise auth.Denied(403, "Owner selection is available on Staging only.")
        owner = body["owner_choice"]
        scope = auth.scope()
        if (not isinstance(owner, str) or not owner or scope["actor"].get("email") != actor
                or scope["actor"].get("role") != "admin" or not any(
                    u.get("email") == owner and (owner == actor or u.get("role") == "buyer")
                    for u in scope.get("users", []))):
            raise auth.Denied(403, "Choose yourself or a current buyer.")
        payload["owner_choice"] = owner
    if confirm:
        payload["ref"] = ref
    grant = _hub(actor, key, dict(payload, action="check" if confirm else "preview"))
    if "owner_choice" in payload and grant.get("target") != payload["owner_choice"]:
        raise auth.Denied(409, "Owner changed. Search again.")
    if not grant.get("challenge") or not grant.get("target"):
        raise auth.Denied(409, "Account approval changed. Search again.")
    try:
        proof = attest(grant, action, ref, search, extract)
    except Exception:
        raise auth.Denied(409, "Cannot verify a unique profile. Check connected workspaces and folders.") from None
    data = _hub(actor, key, dict(payload, action=action, proof=proof))
    if not confirm:
        if data.get("target") != grant["target"] or data.get("country") != code or not data.get("ref"):
            raise auth.Denied(409, "Account approval changed. Search again.")
        return {k: data[k] for k in ("account_name", "country", "target", "ref")}
    if data.get("ok") is not True or not data.get("assignment_ref"):
        raise auth.Denied(409, "Refresh the account list before trying again.")
    try:
        return builder_access.select(data["assignment_ref"], country)
    except auth.Denied:
        raise auth.Denied(409, "Registered in Hub. Refresh Builder and choose the account.") from None
