"""Named self-service and explicit Admin workspace authorization for Web Limited QA."""
from __future__ import annotations

from fastapi import HTTPException
from src.web import web_child, user_accounts, limited_qa, landing_workspace, operational_auth
from src.analysis_agent import web_bi_mapping
from src.keitaro import client as keitaro


class ScopeDenied(HTTPException):
    """A scoped integration request was refused."""


def _rows() -> tuple[str, list[dict]]:
    import httpx
    email = web_child.web_user()
    key = user_accounts.load_key()
    if not email or not key or user_accounts._email_of(key) != email:
        raise ScopeDenied(403, "A verified Web session is required.")
    try:
        delegated = landing_workspace.delegated_rows()
        if delegated is not None:
            return delegated
    except operational_auth.Denied as exc:
        raise ScopeDenied(exc.status, str(exc)) from None
    try:
        url = user_accounts.hub_url() + "/v1/my-accounts"
        if not url.startswith("https://"):
            raise ValueError
        response = httpx.get(url, headers={"Authorization": "Bearer " + key}, timeout=15, follow_redirects=False)
        if response.status_code in (401, 403):
            raise ScopeDenied(403, "A verified Web session is required.")
        if response.status_code != 200:
            raise ValueError
        rows = response.json()["accounts"]
        if not isinstance(rows, list):
            raise ValueError
    except (httpx.RequestError, ValueError, KeyError, TypeError):
        raise ScopeDenied(503, "Account assignments are unavailable.") from None
    return email, [r for r in rows if isinstance(r, dict) and r.get("user_email") == email and not r.get("removed_at")]


def _manager(email: str) -> tuple[str, str, str]:
    try:
        mapping = web_bi_mapping.load()
        code = mapping.emails[email] if mapping is not None else ""
        label = mapping.names[code] if mapping is not None else ""
        if not label or not code:
            raise ValueError
    except (OSError, ValueError, KeyError):
        raise ScopeDenied(503, "Check the Web user's approved BI manager mapping.") from None
    try:
        requester = limited_qa.prod_requesters()[label]
        if not requester:
            raise ValueError
    except (OSError, ValueError, KeyError, limited_qa.LimitedQaConfigError):
        raise ScopeDenied(503, "Ask the administrator to configure this manager in Limited QA.") from None
    return label, requester, str(code)


def require_tracking(code: str) -> None:
    # An unknown numeric ID must never fall back to a different manager by name.
    if code not in keitaro.MANAGERS:
        raise ScopeDenied(503, "Keitaro routing is missing for this manager. Ask the Keitaro administrator to confirm it.")


def check_revision(binding, revision):
    # The opaque reference is only a freshness check, never authority.
    current = binding[5] if binding and len(binding) == 8 else ""
    if current != revision:
        raise ScopeDenied(403, "Workspace assignment changed. Refresh Builder.")


def manager_scope(account: str = "", revision: str = "") -> tuple[str, str, str] | None:
    if not web_child.is_web_child():
        return None
    if revision and account:
        label, requester, binding = authorize(account)
        check_revision(binding, revision)
        return label, requester, binding[-1]
    email, rows = _rows()
    if email != web_child.web_user():
        label, requester, binding = _authorize(account, email, rows)
        check_revision(binding, revision)
        return label, requester, binding[-1]
    check_revision(None, revision)
    return _manager(email)


def _authorize(account: str, email: str, rows: list[dict]) -> tuple[str, str, list[str]]:
    matches = [r for r in rows if r.get("account_name") == account]
    if len(matches) != 1 or not matches[0].get("ad_account_id") or not matches[0].get("assigned_at"):
        raise ScopeDenied(403, "The account is not currently assigned to this Web user.")
    row = matches[0]
    label, requester, code = _manager(email)
    binding = [email, account, str(row["ad_account_id"]), str(row["assigned_at"]), requester, str(code)]
    try:
        grant = landing_workspace.check_projection(row)
    except operational_auth.Denied as exc:
        raise ScopeDenied(403 if exc.status == 409 else exc.status, str(exc)) from None
    if grant:
        binding[0] = grant.actor
        binding[4:4] = [grant.owner, grant.assignment]
    return label, requester, binding


def authorize(account: str) -> tuple[str, str, list[str]] | None:
    if not web_child.is_web_child():
        return None
    from src.web import builder_access
    try:
        shared = builder_access.landing_row(account)
    except operational_auth.Denied as exc:
        raise ScopeDenied(exc.status, str(exc)) from None
    if shared:
        return _authorize(account, shared["user_email"], [shared])
    email, rows = _rows()
    return _authorize(account, email, rows)


def verify_request_id(request_id: str) -> None:
    if web_child.is_web_child():
        verify(limited_qa.get_request(request_id) or {})


def verify(record: dict) -> None:
    if not web_child.is_web_child():
        return
    grant = authorize(str(record.get("facebook_account") or ""))
    if grant is None or record.get("web_binding") != grant[2] or record.get("requester_id") != grant[1]:
        raise ScopeDenied(403, "This request is not bound to the current assignment.")


def list_visible(rows: list[dict]) -> list[dict]:
    if not web_child.is_web_child():
        return rows
    # Do not leak retained rows after assignment changes; an unavailable
    # authoritative service returns an error, never an unfiltered history.
    from src.web import builder_access
    email, assignments = _rows()
    try:
        selected = builder_access.selected()
    except operational_auth.Denied as exc:
        raise ScopeDenied(exc.status, str(exc)) from None
    visible = []
    for row in rows:
        try:
            label = str(row.get("facebook_account") or "")
            item = selected.get(operational_auth.account_key(label))
            if item and item[0].owner != item[0].actor:
                grant = _authorize(label, item[0].owner, [dict(item[1], _delegated_grant=item[0])])
            else:
                grant = _authorize(label, email, assignments)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
        else:
            if row.get("web_binding") == grant[2] and row.get("requester_id") == grant[1]:
                visible.append(row)
    return visible


def validate_link(data: dict, expected: list[str] | None = None) -> list[str] | None:
    if not web_child.is_web_child():
        return
    grant = authorize(str(data.get("account") or ""))
    assert grant is not None
    if expected is not None and grant[2] != expected:
        raise ScopeDenied(403, "The current account assignment has changed.")
    if str(data.get("requester_id") or "") != grant[2][-1]:
        raise ScopeDenied(403, "Choose your approved Campaign Manager.")
    require_tracking(grant[2][-1])
    if str(data.get("source") or "manual").strip().lower() == "generated":
        record = limited_qa.get_request(str(data.get("request_id") or ""))
        if record is None:
            raise ScopeDenied(403, "This request is not bound to the current assignment.")
        verify(record)
        urls = data.get("landing_urls")
        if (not isinstance(urls, list) or not all(isinstance(url, str) for url in urls)
                or record.get("facebook_account") != data.get("account")
                or record.get("status") not in ("succeeded", "mixed")
                or sorted(record.get("result_urls") or []) != sorted(urls)):
            raise ScopeDenied(403, "The generated request and landing URLs must match.")
    return grant[2]


def validate_domain(data: dict, expected: list[str] | None = None) -> None:
    if not web_child.is_web_child():
        return
    binding = validate_link(data, expected)
    assert binding is not None
    domains = keitaro.list_tracking_domains(binding[-1])
    if str(data.get("domain_id") or "") not in {str(row["id"]) for row in domains}:
        raise ScopeDenied(403, "Choose a tracking domain assigned to your manager group.")
    validate_link(data, binding)
