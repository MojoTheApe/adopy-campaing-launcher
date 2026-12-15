"""Read an assigned landing domain from Jira ACCS by exact Meta ad account ID."""
from __future__ import annotations

import os
import re

import requests

from src.jira_agent import JIRA_BASE_URL

_ACCOUNT_ID = re.compile(r"(?:act_)?([0-9]{5,30})", re.IGNORECASE)
_ACCOUNT_FIELD = re.compile(r"(?:ad account(?: id)?|meta (?:ad )?account(?: id)?)", re.IGNORECASE)


def account_id(value: str) -> str:
    match = _ACCOUNT_ID.fullmatch(value.strip())
    return match[1] if match else ""


def _description_text(node: object) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text") or ""
    if kind == "inlineCard":
        return (node.get("attrs") or {}).get("url") or ""
    if kind == "hardBreak":
        return "\n"
    children = [_description_text(child) for child in (node.get("content") or [])]
    if kind == "tableRow" and len(children) == 2:
        label, value = (child.strip() for child in children)
        return f"{label.rstrip(':')}: {value}\n"
    return "".join(children) + ("\n" if kind in {"paragraph", "heading"} else "")


def _account_fields(description: object) -> tuple[set[str], set[str]]:
    ids: set[str] = set()
    domains: set[str] = set()
    for line in _description_text(description).splitlines():
        label, sep, value = line.strip().partition(":")
        if not sep:
            continue
        label = label.strip().lstrip("- ").strip("*").strip()
        value = value.strip().strip("*").strip()
        if _ACCOUNT_FIELD.fullmatch(label):
            ids.add(account_id(value))
        elif label.casefold() == "domain":
            domains.add(value)
    return ids, domains


def target_domain(meta_account_id: str) -> tuple[str, bool]:
    """Return the confirmed Domain and whether ACCS identity is ambiguous."""
    wanted = account_id(meta_account_id)
    email = os.environ.get("JIRA_EMAIL", "").strip()
    token = os.environ.get("JIRA_API_TOKEN", "").strip().lstrip("\ufeff")
    if not all((wanted, email, token)):
        return "", False

    jql = f'project = ACCS AND (description ~ "{wanted}" OR description ~ "act_{wanted}")'
    body = {"jql": jql, "fields": ["description"], "maxResults": 25}
    matches: dict[str, set[str]] = {}
    try:
        # Bound the lookup and use a result only after Jira finishes the search.
        for _ in range(3):
            response = requests.post(
                f"{JIRA_BASE_URL.rstrip('/')}/rest/api/3/search/jql",
                json=body,
                auth=(email, token),
                headers={"Accept": "application/json"},
                timeout=(2, 3),
                allow_redirects=False,
            )
            if response.status_code != 200:
                return "", False
            page = response.json()
            for issue in page["issues"]:
                ids, domains = _account_fields(issue["fields"]["description"])
                if wanted in ids:
                    if ids != {wanted}:
                        return "", True
                    matches[issue["key"]] = domains
                    if len(matches) > 1:
                        return "", True
            if page.get("isLast") is True:
                domains = next(iter(matches.values()), set())
                domain = next(iter(domains)) if len(domains) == 1 else ""
                return domain, len(domains) > 1
            if not page.get("nextPageToken"):
                return "", False
            body["nextPageToken"] = page["nextPageToken"]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        # ACCS descriptions can contain credentials. Keep the response and errors server-side.
        return "", False
    return "", False
