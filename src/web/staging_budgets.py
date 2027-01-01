"""Campaign commands of a Web person: preview, confirm, status, always under one current account grant.

Budget commands keep an extra check of the exact field and value before every write (ACL-3485). Status, bid and
bulk edits use the Desktop runner; the grant is checked again before every write. No authority from browser fields.
"""
from contextlib import contextmanager
import re
import threading
import time
from types import SimpleNamespace

from src.fb_api import bulk_edit, commands
from src.web import campaign_commands as api, operational_auth as auth, web_child

_lock = threading.Lock()
# The child is actor-local. Restart invalidates previews instead of adopting old history.
_bindings = {}


def enabled():
    return web_child.is_web_child()


def require(condition):
    if not condition:
        raise auth.Denied(403, "This edit is unavailable. Check the account and preview again.")


def check(grant):
    require(enabled() and grant is not None and grant.actor == web_child.web_user()
            and grant.role in {"admin", "team_lead", "buyer"} and not grant.builder_only
            and (grant.role != "buyer" or grant.owner == grant.actor))
    auth.revalidate(grant)


class BudgetClient:
    def __init__(self, client, grant, allowed):
        self.client, self.grant, self.allowed = client, grant, allowed
        self.sent = set()

    def __getattr__(self, name):
        if name not in {"account", "reset_budget", "reconciled", "allow_writes"}:
            raise AttributeError(name)
        return getattr(self.client, name)

    def get(self, path, params):
        # Both runners reread every target before POST, then read back the saved values.
        raw = self.client.get(path, params)
        fields = set()
        if isinstance(raw, dict):
            for key in ("daily_budget", "lifetime_budget"):
                value = raw.get(key)
                if value is None or str(value) == "0":
                    continue
                if not re.fullmatch(r"[1-9][0-9]*", str(value)):
                    raise commands.CommandRefused("Invalid budget from Meta. Review again.", status=409)
                fields.add(key)
        if len(fields) != 1 or (self.allowed and fields != set(self.allowed.get(path, {}))):
            named = f' of "{raw["name"]}"' if isinstance(raw, dict) and raw.get("name") else ""
            raise commands.CommandRefused(f"Budget type{named} changed or unclear. Review again.",
                                          status=409, code="stale")
        return raw

    def post(self, path, params):
        check(self.grant)
        require(not api._guard() and path in self.allowed and path not in self.sent
                and params == self.allowed[path])
        self.sent.add(path)
        return self.client.post(path, params)


class GrantClient:
    """The Desktop command client; every write needs the same grant to be current."""

    def __init__(self, client, grant):
        self._client, self._grant = client, grant

    def __getattr__(self, name):
        return getattr(self._client, name)

    def __setattr__(self, name, value):
        if name in ("_client", "_grant"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._client, name, value)

    def post(self, *args, **kwargs):
        check(self._grant)
        require(not api._guard())
        return self._client.post(*args, **kwargs)


def command_sessions(grant):
    @contextmanager
    def open_command(account, writing):
        require(account == grant.account)
        check(grant)
        with auth.job_grant(grant), api.open_session(account, writing) as session:
            check(grant)
            require(auth._canonical(session.act) == grant.canonical_id)
            yield SimpleNamespace(act=session.act, client=GrantClient(session.client, grant))
    return open_command


def budget_only(body, bulk):
    changes = body.get("changes")
    return isinstance(changes, dict) and set(changes) == {"budget"} if bulk else body.get("command") == "set_budget"


def _remember(op, grant, allowed):
    with _lock:
        now = time.monotonic()
        for key in list(_bindings):
            if _bindings[key][0] <= now:
                del _bindings[key]
        require(len(_bindings) < 2048)
        binding = (now + 3600, grant, allowed, op["op_id"])
        _bindings[op["revision_id"]] = _bindings[op["op_id"]] = binding


def preview_command(body, bulk):
    label = body.get("account")
    require(isinstance(label, str) and label.strip())
    grant = auth.account(label)
    check(grant)
    run = api.run_bulk_preview if bulk else api.run_preview
    op, code = run({**body, "account": grant.account, "actor": grant.actor}, sessions=command_sessions(grant))
    if code == 200:
        check(grant)
        _remember(op, grant, None)
    return op, code


def sessions(grant, allowed=None):
    @contextmanager
    def open_budget(account, writing):
        require(account == grant.account and writing == (allowed is not None))
        check(grant)
        with auth.job_grant(grant), api.open_session(account, writing) as session:
            check(grant)
            require(auth._canonical(session.act) == grant.canonical_id)
            yield SimpleNamespace(act=session.act, client=BudgetClient(session.client, grant, allowed or {}))
    return open_budget


def preview(body, bulk):
    label = body.get("account")
    require(isinstance(label, str) and label.strip())
    if bulk:
        changes = body.get("changes")
        ids = body.get("campaigns")
        require(isinstance(changes, dict) and set(changes) == {"budget"})
        value = changes["budget"]
    else:
        require(body.get("command") == "set_budget")
        targets = body.get("targets")
        require(isinstance(targets, list) and all(
            isinstance(t, dict) and set(t) == {"id", "level"} and t["level"] in ("campaign", "adset")
            for t in targets))
        ids = [t["id"] for t in targets]
        value = body.get("value")
    require(isinstance(ids, list) and ids and all(
        isinstance(i, str) and re.fullmatch(r"[1-9][0-9]{0,29}", i) for i in ids)
        and len(ids) == len(set(ids)))
    require(re.fullmatch(r"[0-9]{1,12}(?:[.][0-9]{1,2})?", str(value)) and float(value) > 0)
    grant = auth.account(label)
    check(grant)
    options = dict(account=grant.account, actor=grant.actor)
    if bulk:
        op = bulk_edit.preview(commands.get_store(), sessions(grant), changes=changes, campaigns=ids, **options)
    else:
        op = commands.preview(commands.get_store(), sessions(grant), command="set_budget",
                              value=value, targets=targets, **options)
    check(grant)
    # ACL-3631: what cannot be changed is named in the preview with its reason; only the rest can be written.
    require(bulk or len(op["affected"]) + len(op["skipped"]) == len(ids))
    allowed = {}
    for item in op["affected"]:
        require(item["id"] in ids and item["field"] in ("daily_budget", "lifetime_budget"))
        allowed["/" + item["id"]] = {item["field"]: str(item["after"])}
    require(len(allowed) == len(op["affected"]))
    if allowed:
        _remember(op, grant, allowed)
    return op, 200


def dispatch(action, body):
    try:
        require(enabled())
        refused = api._guard()
        if refused:
            return refused
        if action in ("preview", "bulk"):
            bulk = action == "bulk"
            return preview(body, bulk) if budget_only(body, bulk) else preview_command(body, bulk)
        require(action in ("execute", "status"))
        key = body.get("revision_id" if action == "execute" else "op_id")
        require(isinstance(key, str) and key.startswith("rev_" if action == "execute" else "op_"))
        with _lock:
            binding = _bindings.get(key)
        require(binding and binding[0] > time.monotonic())
        _, grant, allowed, op_id = binding
        check(grant)
        if action == "status":
            return api.get_status(op_id)
        if allowed is None:
            return api.run_execute(body, sessions=command_sessions(grant))
        op = commands.execute(commands.get_store(), sessions(grant, allowed.copy()), revision_id=key,
                              idempotency_key=str(body.get("idempotency_key") or ""),
                              # ACL-3631: the saved list gets the new budget, as after the other commands
                              after_write=api._refresh_after_write, on_stale=api._refresh_stale,
                              after_release=api._refresh_after_release)
        return op, 202 if op["state"] in (commands.RUNNING, commands.VERIFYING) else 200
    except auth.Denied as exc:
        return {"error": str(exc)}, exc.status
    except commands.CommandRefused as exc:
        return api._refusal(exc)
    except Exception:
        return {"error": "Could not verify the budget operation. Check its status before retrying."}, 503
