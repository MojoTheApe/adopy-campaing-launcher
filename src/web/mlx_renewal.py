"""ACL-3600: on the Web a buyer or team lead renews the team's Multilogin sign-in, only into the same workspace.

An admin is not limited by anything here. The rule that lets somebody renew is the one that shows the banner:
the saved token is expired, about to expire, or Multilogin refused it.
"""
from __future__ import annotations

import os
from typing import Mapping

from src.fb_api import mlx_session
from src.web import mlx_slots, web_child

DUE = frozenset({"expired", "warning", "refused"})

NOT_SET_UP = "This Multilogin connection is not set up. Only an admin can connect it. Nothing was changed."
NO_SAVED_WORKSPACE = ("This connection has no saved Multilogin workspace, so only an admin can connect it. "
                      "Nothing was changed.")
STILL_WORKING = ("This Multilogin connection is working, so only an admin can replace it. "
                 "Nothing was changed - refresh the page.")
UNCONFIRMED = ("Multilogin did not list this login's workspaces, so the connected one could not be confirmed. "
               "Nothing was changed - try again.")


NEWER_KEPT = ("A newer Multilogin sign-in is already saved, so it was kept. "
              "Nothing was changed - refresh the page.")
UNREADABLE_KEPT = ("Multilogin returned a sign-in whose expiry time cannot be read, so the saved one was kept. "
                   "Nothing was changed - try again.")


def keeps_saved(slot: str, token: str, env: Mapping[str, str]) -> str:
    """ACL-3615: why the saved, still valid token must not give way to `token`; "" when it may.

    Of two tokens of one workspace the later expiry wins. A saved token that is expired, unreadable
    or refused by Multilogin protects nothing.
    """
    key = f"MULTILOGIN_AUTOMATION_TOKEN_{slot}"
    saved = (env.get(key) or "").strip()
    if not saved or saved == token:
        return ""
    current = mlx_session.token_expiry(slot, env=env)
    if current["state"] not in ("ok", "warning") or mlx_session.is_refused(slot, env=env):
        return ""
    new = mlx_session.token_expiry(slot, env={key: token})["expires_epoch"]
    if new is None:
        return UNREADABLE_KEPT
    same = mlx_slots.token_workspace(saved) == mlx_slots.token_workspace(token)
    return NEWER_KEPT if same and new < current["expires_epoch"] else ""


def connection_state(slot: str, env: Mapping[str, str] | None = None) -> dict:
    """`token_expiry` of the slot; on the Web a token Multilogin refused reads as `refused`."""
    item = mlx_session.token_expiry(slot, env=env)
    if web_child.is_web_child() and item["has_token"] and mlx_session.is_refused(slot, env=env):
        item["state"] = "refused"
    return item


def saved_workspace(slot: str, env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return (env.get(f"MULTILOGIN_WORKSPACE_ID_{slot}") or "").strip().lower()


def other_workspace(slot: str, env: Mapping[str, str] | None = None) -> str:
    name = mlx_slots.workspace_name(slot, env)
    return ("This login leads to a different Multilogin workspace than the connected one"
            + (f" ({name})" if name else "") + ". Nothing was changed - use a login of that workspace, "
            "or ask an admin.")


def why_not(slot: str, env: Mapping[str, str] | None = None) -> str:
    """Why a non-admin may not renew this connection at all; "" when they may."""
    env = os.environ if env is None else env
    if not mlx_slots.has_token(slot, env):
        return NOT_SET_UP
    if not saved_workspace(slot, env):
        return NO_SAVED_WORKSPACE
    return "" if connection_state(slot, env)["state"] in DUE else STILL_WORKING


def why_not_save(slot: str, token: str, env: Mapping[str, str]) -> str:
    """The same question for the obtained token, on the values read under the write lock."""
    reason = why_not(slot, env)
    if reason:
        return reason
    return "" if mlx_slots.token_workspace(token) == saved_workspace(slot, env) else other_workspace(slot, env)
