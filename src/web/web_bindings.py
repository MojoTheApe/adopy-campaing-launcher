"""ACL-3498: account bindings of a Web person. The Hub decides and stores; the workspace map is a copy.

Desktop writes its own map file first and tells the Hub afterwards. In Web the order is the other way round: the
Hub checks that the account is in the person's scope and that the profile and the ad account do not belong to a
different account (the same account may be with several people), and
only the row it returns goes into this workspace.
"""
from __future__ import annotations

from src.web import my_buyers, operational_auth as auth, user_accounts

FIELDS = user_accounts.SERVER_FIELDS

_REFUSED = {
    "profile_taken": "This Multilogin profile belongs to a different ad account.",
    "ad_account_taken": "This ad account already works through another Multilogin profile.",
    "several": "People have this account with different profiles in the Hub. An admin must correct it.",
    "shared": "Other people work with this account too. A team lead or an admin can change its profile.",
    "scope": "This account is outside your accounts.",
    "stale": "The account changed at the same moment. Try again.",
}


def _own_row(name: str) -> dict | None:
    wanted = auth.account_key(name)
    data = auth.scope()
    # Another tail ("Elf191 PE" beside "Elf191 SA") is a row of its own; the Hub tells whether it is the same account.
    rows = [r for r in auth._all_rows(data) if auth.account_key(r.get("account_name")) == wanted]
    rows = auth._pick(data, rows, name=name)
    if len(rows) > 1:
        raise auth.Denied(409, _REFUSED["several"])
    return rows[0] if rows else None


def _claim(name: str, country: str) -> tuple[str, dict]:
    """Add an account to this person by name; the profile and the ad account are checked and bound separately."""
    answer = user_accounts.add_to_hub([{"account_name": name, **({"country": country} if country else {})}])
    if answer["status"] == "refused":
        raise auth.Denied(409, f"The Hub refused this account ({answer.get('error')}).")
    if answer["status"] != "ok":
        raise auth.Denied(503, "The Hub did not answer. Nothing was saved. Try again.")
    result = answer["results"].get(user_accounts._name_key(name)) or {}
    if result.get("similar_to"):
        raise auth.Denied(409, f"Not added: {user_accounts.similar_refusal(result['similar_to'])}.")
    if result.get("status") == "taken":
        raise auth.Denied(409, f"{result.get('by_name') or 'Another person'} has a different account with this name or profile.")
    if result.get("status") not in ("added", "already_mine"):
        raise auth.Denied(503, "The Hub did not confirm this account. Try again.")
    # The Hub saved it with single spaces (`_add_row`): the binding is sent under that name.
    return " ".join(name.split()), ({"shared_with": result.get("by_name") or "another person"} if result.get("shared") else {})


def _two_names(name: str, other: object) -> str:
    return (f"{name} and {str(other or '').strip() or 'another of your accounts'} are one account under two names. "
            "To change the profile or the ad account, ask a team lead or an admin to remove one of the names first.")


def _moves(row: dict, fields: dict) -> bool:
    """The values would replace the profile or the ad account the row already has."""
    return any(fields.get(key) and value(row.get(key)) and value(row.get(key)) != value(fields[key])
               for key, value in (("profile_id", auth._profile_id), ("ad_account_id", auth._canonical)))


def save(name: str, values: dict) -> dict:
    """Save binding fields of one account in scope; an account the person does not have is added first."""
    mark = next(user_accounts._order)       # ACL-3733: the values are this old
    fields = {k: str(values.get(k) or "").strip() for k in FIELDS if str(values.get(k) or "").strip()}
    row = _own_row(name)
    if row and auth._text(row.get("account_name")).lower() != name.strip().lower() and _moves(row, fields):
        # The person names an account that is saved under another name: never re-point that one silently.
        raise auth.Denied(409, _two_names(name, row["account_name"]))
    kept, note = (row["account_name"], {}) if row else user_accounts.read_at(
        mark, _claim, name, fields.get("country", ""))
    if fields:
        _actor, key = auth._named_key()
        status, data = my_buyers._call(my_buyers._transport(), "POST", "/v1/my-accounts/binding", key,
                                       {"account_name": kept, "fields": fields})
        data = data if isinstance(data, dict) else {}
        if status != 200 or not isinstance(data.get("row"), dict):
            code = str(data.get("code") or "")
            if code == "profile_taken" and str(data.get("account_name") or "").strip():
                raise auth.Denied(409, f"This Multilogin profile belongs to {data['account_name']}. "
                                       "Add the account under that name to work with it.")
            if code == "two_names":
                raise auth.Denied(409, _two_names(name, data.get("account_name")))
            if code in _REFUSED:
                raise auth.Denied(403 if code == "scope" else 409, _REFUSED[code])
            if status == 400:
                raise auth.Denied(400, f"The Hub refused these values ({data.get('error') or 'invalid'}).")
            raise auth.Denied(403 if status in (401, 403) else 503, "The Hub did not save this account. Try again.")
        saved = data["row"]
        user_accounts.superseded(user_accounts._email_of(key), str(saved.get("account_name") or kept), fields, mark)
    else:
        saved = row or _own_row(kept) or {"account_name": kept}
    with user_accounts._lock:
        user_accounts.merge_into_map([saved], [])
    user_accounts.restore([kept, name], since=mark)    # ACL-3744: removed meanwhile - stays removed
    return {"ok": True, "saved": kept, "hub": "sent", **note}
