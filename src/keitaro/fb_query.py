"""ACL-3124: the Facebook macro query every Keitaro tracking link must carry.

Pure helpers (no I/O, no network). Meta substitutes the ``{{…}}`` macros in the ad's Website URL; Keitaro reads
them into its campaign parameters (see ``client.CAMPAIGN_PARAMETERS``), so a deposit is attributed to its ad set
and ad. A bare ``https://tkr.<domain>/<alias>`` link reaches Keitaro without them.

The query is assembled from plain strings on purpose: ``urlencode`` would percent-encode the braces and Meta
would then not substitute the macros.
"""
from __future__ import annotations

import re
from typing import Any

# The owner's query, in this exact order (the non-empty placeholders of client.CAMPAIGN_PARAMETERS).
FB_PAIRS: tuple[tuple[str, str], ...] = (
    ("utm_source", "{{site_source_name}}"),
    ("fbclid", "{fbclid}"),
    ("utm_placement", "{{placement}}"),
    ("campaign_id", "{{campaign.id}}"),
    ("adset_id", "{{adset.id}}"),
    ("ad_id", "{{ad.id}}"),
    ("adset_name", "{{adset.name}}"),
    ("ad_name", "{{ad.name}}"),
    ("utm_campaign", "{{campaign.name}}"),
)
FB_QUERY = "&".join(f"{k}={v}" for k, v in FB_PAIRS)

#: Check plan note when ACL changed a Keitaro link (the draft builders record it; plan_from_draft shows it once).
ADDED_NOTE = "Tracking link: ACL added the Facebook parameters (adset_id, ad_id and the others) to the Keitaro link"

# A Keitaro campaign link: https + a host whose first label is "tkr" + exactly one path segment (the alias).
# Used case-insensitively here (re.I) and on the page (new RegExp(…, 'i')).
TRACKER_RE = r"^https://tkr\.[^\s/?#:]+(:\d+)?/[^\s/?#]+/?([?#]\S*)?$"
_TRACKER = re.compile(TRACKER_RE, re.I)

# The two pairs that carry the ad set and the ad: without them a deposit has no attribution.
_REQUIRED = (("adset_id", "{{adset.id}}"), ("ad_id", "{{ad.id}}"))
_PLACEHOLDER = dict(FB_PAIRS)


def is_keitaro_link(url: Any) -> bool:
    return isinstance(url, str) and bool(_TRACKER.match(url))


_ENCODED_BRACE = re.compile(r"%7[bBdD]")


def plain_braces(value: str) -> str:
    """%7B / %7D -> { / } (a macro pasted back from Meta is often encoded; Meta substitutes only plain braces)."""
    return _ENCODED_BRACE.sub(lambda m: "{" if m.group(0)[-1] in "bB" else "}", value)


def _split(url: str) -> tuple[str, list[str], str | None]:
    head, hashed, fragment = url.partition("#")
    base, _, query = head.partition("?")
    return base, [s for s in query.split("&") if s], (fragment if hashed else None)


def with_fb_query(url: Any) -> Any:
    """Add the missing Facebook pairs to a Keitaro link; any other value is returned as it is (same object).

    Keeps the existing query text (order, values, encoding); appends each owner pair whose key is missing, in the
    owner's order; fills a present key whose value is empty (or is the macro with %7B/%7D-encoded braces);
    leaves a key with another value as written. Empty
    ``&&`` segments are dropped and a ``#fragment`` stays at the end. Idempotent.
    """
    if not is_keitaro_link(url):
        return url
    base, segments, fragment = _split(url)
    seen: set[str] = set()
    out: list[str] = []
    for seg in segments:
        key, _, value = seg.partition("=")
        if key in _PLACEHOLDER and key not in seen and (value == "" or plain_braces(value) == _PLACEHOLDER[key]):
            seg = f"{key}={_PLACEHOLDER[key]}"
        seen.add(key)
        out.append(seg)
    out += [f"{k}={v}" for k, v in FB_PAIRS if k not in seen]
    return f"{base}?{'&'.join(out)}" + (f"#{fragment}" if fragment is not None else "")


def has_fb_macros(url: Any) -> bool:
    """True when the query (not the fragment) has adset_id={{adset.id}} and ad_id={{ad.id}}, and every repeat of
    those two keys holds the macro too (a second ``ad_id=123`` may be the one Keitaro reads)."""
    if not isinstance(url, str):
        return False
    values: dict[str, list[str]] = {}
    for seg in _split(url)[1]:
        key, _, value = seg.partition("=")
        values.setdefault(key, []).append(value)
    return all(values.get(k) and all(x == v for x in values[k]) for k, v in _REQUIRED)


def tracking_url(domain: str, alias: str) -> str:
    """The link Generate returns: the campaign alias on the chosen domain, with the whole query."""
    return f"https://{domain}/{alias}?{FB_QUERY}"
