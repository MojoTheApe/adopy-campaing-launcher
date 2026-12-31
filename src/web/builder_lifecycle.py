"""Server-owned archive intent and publication admission for builder drafts.

Content edits use the existing keep merge. Lifecycle changes have an independent
revision, so an old tab cannot undo Archive just by saving newer content.
"""
from __future__ import annotations

import copy
import json
import math
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from config.paths import _atomic_write, get_local_config_dir, machine_file_lock, person_dir
from src.web import builder_drafts as drafts

_lock = threading.RLock()


class Conflict(ValueError):
    """The caller must refresh, not retry a different lifecycle intent blindly."""


@contextmanager
def admission():
    # Global across buyers: old dashboards have no immutable buyer scope.
    with _lock, machine_file_lock(Path(get_local_config_dir()) / "builder_lifecycle.lock"):
        yield


def intent(record):
    value = record.get("lifecycle") if isinstance(record, dict) else None
    if (isinstance(value, dict) and value.get("state") in ("active", "archived")
            and isinstance(value.get("revision"), int) and not isinstance(value["revision"], bool)
            and value["revision"] > 0):
        return {"state": value["state"], "revision": value["revision"]}
    return {"state": "active", "revision": 0}


def records(data):
    forms = data.get("forms", {}) if isinstance(data, dict) else {}
    if not isinstance(forms, dict):
        return
    for key, entry in forms.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("campaigns"), list):
            continue
        for record in entry["campaigns"]:
            if isinstance(record, dict) and isinstance(record.get("id"), str):
                yield key, record


def without_lifecycle(data):
    """Ordinary keep writes cannot create or erase lifecycle authority."""
    result = copy.deepcopy(data)
    result.pop("lifecycle", None)
    for _, c in records(result):
        c.pop("lifecycle", None)
    return result


def _path():
    return drafts.path().with_name(drafts.path().name.replace("builder_drafts", "builder_lifecycle", 1))


def _read(path):
    try:
        raw = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {"saved_at": 0, "entries": {}}
    except (OSError, ValueError) as exc:
        raise Conflict("Could not read archive state. Repair it before publishing or changing the archive.") from exc
    if (not isinstance(raw, dict) or not isinstance(raw.get("entries"), dict)
            or not isinstance(raw.get("saved_at"), (float, int))
            or isinstance(raw["saved_at"], bool) or not math.isfinite(raw["saved_at"])):
        raise Conflict("Invalid archive state. Repair it before publishing.")
    for key, value in raw["entries"].items():
        if not isinstance(key, str) or "#" not in key or intent({"lifecycle": value})["revision"] == 0:
            raise Conflict("Invalid archive identity. Repair it before publishing.")
    return raw


def decorate(doc, buyer=None):
    """Present lifecycle with keep without storing two authoritative copies."""
    with drafts.for_buyer(buyer):
        registry = _read(_path())
    if not registry["entries"]:
        return doc
    result = copy.deepcopy(doc)
    result["data"] = without_lifecycle(result["data"])
    result["data"]["lifecycle"] = registry["entries"]
    result["saved_at"] = max(result["saved_at"], registry["saved_at"])
    return result


def change(buyer: str, refs: list, state: str, *, is_busy) -> dict:
    if not isinstance(buyer, str) or not buyer.strip():
        raise ValueError("Reload the dashboard to identify the draft owner.")
    if state not in ("active", "archived") or not isinstance(refs, list) or not 0 < len(refs) <= 1000:
        raise ValueError("Invalid archive request.")
    if any(not isinstance(r, dict) or not isinstance(r.get("key"), str)
           or "|" not in r["key"] or not isinstance(r.get("id"), str) or not r["id"]
           or not isinstance(r.get("revision"), int) or isinstance(r["revision"], bool)
           or r["revision"] < 0 for r in refs):
        raise ValueError("Invalid campaign identity or lifecycle revision.")
    if len({(r["key"], r["id"]) for r in refs}) != len(refs):
        raise ValueError("Duplicate campaign identity.")
    with admission(), drafts.for_buyer(buyer), drafts._transaction():
        # Recheck under the same lock held by publication until job admission.
        if is_busy():
            raise Conflict("Wait for the current check or publication before changing the archive.")
        docs = drafts._load_strict()
        keep = docs.get("keep")
        if not keep:
            raise Conflict("Save the campaigns before changing the archive.")
        data = copy.deepcopy(keep["data"])
        by_id = {(key, c["id"]): c for key, c in records(data)}
        registry = _read(_path())
        selected = []
        for ref in refs:
            record = by_id.get((ref["key"], ref["id"]))
            if record is None:
                raise Conflict("A campaign was removed. Refresh the working set.")
            identity = ref["key"] + '#' + ref["id"]
            old = intent({"lifecycle": registry["entries"].get(identity)})
            # A lost response can be retried with the same intent and revision.
            retry = old["state"] == state and old["revision"] == ref["revision"] + 1
            if old["revision"] != ref["revision"] and not retry:
                raise Conflict("The archive changed in another tab. Refresh before trying again.")
            selected.append((identity, old, retry))
        changed = False
        for identity, old, retry in selected:
            if retry or old["state"] == state:
                continue
            registry["entries"][identity] = {"state": state, "revision": old["revision"] + 1}
            changed = True
        if not changed:
            return decorate(keep, buyer)
        registry["saved_at"] = max(time.time() * 1000, registry["saved_at"] + 1)
        encoded = json.dumps(registry, ensure_ascii=False).encode("utf-8")
        if len(encoded) > drafts.MAX_DOC_BYTES:
            raise ValueError("The draft document is too large.")
        _atomic_write(_path(), encoded)
        return decorate(keep, buyer)


def check_publication(form, account: str, country: str) -> None:
    """Called inside admission(), after the idempotent existing-job lookup.

    Missing buyer/identity is an old dashboard, not permission to guess the
    currently selected buyer. Fail closed for affected accounts across buyers.
    """
    buyer = str(form.get("builder_buyer") or "").strip()
    registries = []
    from src.web import web_child
    if buyer and not web_child.is_web_child():
        with drafts.for_buyer(buyer):
            registries.append(_read(_path()))
    else:
        directory = Path(person_dir(get_local_config_dir()))
        for path in directory.glob("builder_lifecycle*.json"):
            registries.append(_read(path))
    archived = set()
    for registry in registries:
        for identity, life in registry["entries"].items():
            key, cid = identity.rsplit('#', 1)
            # Form keys use country panel IDs; account identity is stable across
            # display-country translations. Conservatively guard that account.
            if key.rsplit("|", 1)[-1].strip().casefold() == account.strip().casefold():
                if life["state"] == "archived":
                    archived.add(cid)
    if not archived:
        return
    count = int(form.get("camp_count") or 0)
    ids = [str(form.get(f"camp_{i}_builder_id") or "") for i in range(count)]
    if not buyer or not ids or any(not cid for cid in ids) or len(set(ids)) != len(ids):
        raise Conflict("This account has archived campaigns. Reload the dashboard before publishing.")
    if any(cid in archived for cid in ids):
        raise Conflict("An included campaign is archived. Restore it explicitly before publishing.")
