"""Single Web host planning journal. Hub remains the only authority for identity."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing

from fastapi.responses import JSONResponse, Response

from src.analysis_agent.country_names import COUNTRY_CODES
from src.web import goals, operational_auth, web_child


def _json(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def _hash(data):
    return hashlib.sha256(_json(data).encode()).hexdigest()


def _connect(*, preview=False):
    shared = os.environ.get("ACL_SHARED_ENV", "")
    if not shared or not Path(shared).is_absolute():
        raise OSError("Web storage not configured")
    path = Path(shared).parent / "kpi-planning.sqlite"
    if path.is_symlink():
        raise OSError("Invalid Web storage")
    if preview and path.exists():
        return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db = sqlite3.connect(":memory:" if preview else path, timeout=5)
    db.execute("""CREATE TABLE IF NOT EXISTS goal_history(
        manager TEXT NOT NULL, revision INTEGER NOT NULL, actor TEXT NOT NULL,
        operation TEXT NOT NULL, digest TEXT NOT NULL, snapshot TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(manager, revision), UNIQUE(actor, operation))""")
    return db


def _latest(db, manager):
    row = db.execute("SELECT revision, snapshot FROM goal_history WHERE manager=? ORDER BY revision DESC LIMIT 1",
                     (manager,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (0, [])


def _roster():
    data = operational_auth.scope()
    actor = data["actor"]
    users = {actor["email"]: actor["email"]}
    # Hub filters removed memberships, disabled users and inactive teams.
    for entry in data.get("users", []):
        if actor["role"] == "admin" or (actor["role"] == "team_lead" and entry["role"] in ("buyer", "team_lead")):
            users[entry["email"]] = entry.get("name") or entry["email"]
    return actor["email"], users


def _target(manager):
    actor, users = _roster()
    who = manager or actor
    if not isinstance(who, str) or who not in users:
        raise operational_auth.Denied(403, "Manager is outside your current team.")
    return actor, users, who


def _change(rows, body):
    action = body.get("action")
    raw = body.get("goal")
    if action == "save" and isinstance(raw, dict):
        item = goals._clean(raw)
        country = item["country"]
    elif action == "delete":
        country = body.get("country")
    else:
        raise ValueError
    if not isinstance(country, str) or not country.strip():
        raise ValueError
    previous = next((row for row in rows if row["country"].casefold() == country.casefold()), None)
    if action == "delete" and not previous:
        raise ValueError
    result = [row for row in rows if row is not previous]
    if action == "save":
        # ACL-3526: the page no longer shows code and market. Empty ones keep what is stored; a new country
        # gets them from the same table as the starting goals, then from the shared country codes.
        known = goals.COUNTRY_INFO.get(country.casefold(), (COUNTRY_CODES.get(country.casefold(), ""), "Other"))
        for index, key in enumerate(("code", "market")):
            if not str(raw.get(key) or "").strip():
                item[key] = (previous or {}).get(key) or known[index]
        if previous and "assets" in previous and raw.get("assets") is None:
            item["assets"] = previous["assets"]
        result.append(item)
    return sorted(result, key=lambda row: (row.get("market") or "", row["country"]))


def _write(db, body):
    op = body.get("operation")
    if not isinstance(op, str) or not re.fullmatch("[a-f0-9]{32}", op) or type(body.get("revision")) is not int:
        raise ValueError
    actor, _, who = _target(body.get("cm"))
    db.execute("BEGIN IMMEDIATE")
    # Re-evaluate after waiting for a concurrent writer.
    if _target(who)[0] != actor:
        raise operational_auth.Denied(403, "Workspace identity changed.")
    digest = _hash([who, body])
    receipt = db.execute("SELECT digest FROM goal_history WHERE actor=? AND operation=?", (actor, op)).fetchone()
    version, rows = _latest(db, who)
    if receipt:
        if receipt[0] != digest:
            raise operational_auth.Denied(409, "Operation does not match the earlier save.")
    else:
        if version != body["revision"]:
            raise operational_auth.Denied(409, "Goals changed. Review the latest version before editing.")
        rows = _change(rows, body)
        version += 1
        db.execute("INSERT INTO goal_history(manager,revision,actor,operation,digest,snapshot) VALUES(?,?,?,?,?,?)",
                   (who, version, actor, op, digest, _json(rows)))
    db.commit()
    return {"ok": True, "cm": who, "revision": version, "goals": rows}


def _read(db, cm, overview):
    actor, users, who = _target(cm)
    db.execute("BEGIN")
    managers = []
    for email in sorted(users):
        row = {"cm": email, "name": users[email]}
        if overview or email == who:
            row["revision"], row["goals"] = _latest(db, email)
        managers.append(row)
    selected = next(item for item in managers if item["cm"] == who)
    return {"ok": True, "managers": managers, "actor": actor, **selected}


def endpoint(cm="", *, overview=False, body=None, etag=""):
    headers = {"Cache-Control": "private, no-store"}
    try:
        if not web_child.is_web_child():
            raise operational_auth.Denied(403, "Web workspace required.")
        with closing(_connect()) as db:
            if body is not None:
                if not isinstance(body, dict):
                    raise ValueError
                data = _write(db, body)
            else:
                data = _read(db, cm, overview)
                headers["ETag"] = '"' + _hash(data) + '"'
                if etag == headers["ETag"]:
                    return Response(status_code=304, headers=headers)
        return JSONResponse(data, headers=headers)
    except operational_auth.Denied as exc:
        status, message = exc.status, str(exc)
    except (TypeError, ValueError, OverflowError):
        status, message = 400, "Check the goal fields and revision."
    except (OSError, sqlite3.Error, KeyError):
        status, message = 503, "Shared goals are unavailable."
    return JSONResponse({"ok": False, "error": message}, status_code=status, headers=headers)


def own():
    actor, _ = _roster()
    with closing(_connect()) as db:
        return _latest(db, actor)[1]


def import_legacy(document, mapping, *, apply=False):
    """Explicit local admin import. Never infer identity from a display name.

    mapping is a reviewed map of legacy labels to candidate Hub emails.
    One transaction for the whole plan. No changes to legacy files.
    """
    if not web_child.is_web_child():
        raise operational_auth.Denied(403, "Web workspace required.")
    scope = operational_auth.scope()
    if scope["actor"]["role"] != "admin":
        raise operational_auth.Denied(403, "Administrator required.")
    authorized = {row["email"] for row in scope["users"]} | {scope["actor"]["email"]}
    targets = {}
    for label in sorted(document):
        choices = mapping.get(label, [])
        if isinstance(choices, list) and len(choices) == 1 and choices[0] in authorized:
            targets[label] = choices[0]
    plan = {}
    with closing(_connect(preview=not apply)) as db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        for label, rows in sorted(document.items()):
            target = targets.get(label)
            if not target or list(targets.values()).count(target) != 1:
                plan[label] = "unresolved"
                continue
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError("Invalid goals")
            if any(not isinstance(row.get("country"), str) for row in rows):
                raise ValueError("Invalid country")
            keys = [goals._clean(row)["country"].casefold() for row in rows]
            if len(set(keys)) != len(keys):
                raise ValueError("Duplicate country")
            digest = _hash([label, target, rows])
            if db.execute("SELECT 1 FROM goal_history WHERE manager=? AND operation=?",
                          (target, digest)).fetchone():
                plan[label] = "already imported"
            elif _latest(db, target)[0]:
                plan[label] = "existing history"
            else:
                plan[label] = "import"
                if apply:
                    db.execute("INSERT INTO goal_history(manager,revision,actor,operation,digest,snapshot) VALUES(?,1,?,?,?,?)",
                               (target, scope["actor"]["email"], digest, digest, _json(rows)))
        db.commit()
    return plan
