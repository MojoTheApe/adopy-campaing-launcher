"""AdsPower as a second profile provider next to Multilogin.

One rule keeps the two apart: an AdsPower profile id is always written with its provider,
``adspower:<id>``, and its connection code (the ``multilogin_instance`` column) is ``ADS``.
The prefix travels wherever the bare profile id does (map, Hub row, lease, start), so no code has
to guess the provider, and an older build that reads such a row refuses it as "not a UUID" instead
of looking for it in a Multilogin workspace.
"""
from __future__ import annotations

import re

PREFIX = "adspower:"
INSTANCE = "ADS"
NAME = "AdsPower"

_RAW_ID = re.compile(r"[a-z0-9_-]{4,64}")


def is_adspower(profile_id: object) -> bool:
    return str(profile_id or "").strip().lower().startswith(PREFIX)


def raw_id(profile_id: object) -> str:
    """The id AdsPower itself knows, or "" when this is not a valid AdsPower profile id."""
    value = str(profile_id or "").strip().lower()
    if not value.startswith(PREFIX):
        return ""
    value = value[len(PREFIX):]
    return value if _RAW_ID.fullmatch(value) else ""


def canonical_id(profile_id: object) -> str:
    """``adspower:<id>`` in one spelling (locks and Hub comparisons), or ""."""
    raw = raw_id(profile_id)
    return PREFIX + raw if raw else ""


def binding_matches(profile_id: object, instance: object) -> bool:
    """The id and the connection code name the same provider."""
    return is_adspower(profile_id) == (str(instance or "").strip().upper() == INSTANCE)
