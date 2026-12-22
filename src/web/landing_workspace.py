"""Resolve explicit Admin delegation for landing actions from current Hub scope."""
from src.analysis_agent import web_bi_mapping
from src.web import buyer, operational_auth as auth, user_accounts, web_child


def delegated_rows():
    """An unselected or own workspace keeps the ordinary self-only path."""
    actor = web_child.web_user()
    if not actor:
        return None
    try:
        selected = buyer._path().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except (ValueError, OSError):
        raise auth.Denied(503, "Workspace selection is unavailable.") from None
    if not selected:
        return None
    try:
        mapping = web_bi_mapping.load()
    except (OSError, ValueError):
        raise auth.Denied(503, "Workspace mapping is unavailable.") from None
    if not mapping:
        raise auth.Denied(503, "Workspace mapping is missing.")
    owners = [email for email, code in mapping.emails.items() if mapping.names.get(code) == selected]
    if len(owners) != 1:
        raise auth.Denied(403, "Select an approved workspace buyer.")
    owner = owners[0]
    if owner == actor:
        return None
    if not user_accounts.hub_url().startswith("https://"):
        raise auth.Denied(503, "Secure Hub access is required.")
    scope = auth.scope()
    users = scope.get("users")
    matches = [u for u in users if isinstance(u, dict) and u.get("email") == owner] if isinstance(users, list) else []
    if (scope["actor"].get("role") != "admin" or scope["actor"].get("email") != actor
            or len(matches) != 1 or matches[0].get("role") != "buyer"):
        raise auth.Denied(403, "This buyer is outside your authorized workspace.")
    rows = []
    for row in scope["accounts"]:
        if (not isinstance(row, dict) or row.get("user_email") != owner or row.get("removed_at")
                or not row.get("assigned_at") or row.get("ready") is not True):
            continue
        grant = auth._grant(scope, row)
        rows.append(dict(row, _delegated_grant=grant))
    return owner, rows


def check_projection(row):
    grant = row.get("_delegated_grant")
    if grant:
        auth._assert_projection(grant, grant.account)
    return grant
