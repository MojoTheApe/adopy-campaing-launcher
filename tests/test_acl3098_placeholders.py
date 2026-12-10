"""ACL-3098: в файлах веб-режима только заполнители — ни настоящих почт, ни IP, ни имён хостов и ПК."""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEW_FILES = [
    *sorted((ROOT / "src" / "web_gateway").glob("*.py")),
    ROOT / "serve_gateway.py",
    ROOT / "src" / "web" / "web_child.py",
    *sorted((ROOT / "deploy" / "acl-web").glob("*")),
    ROOT / "deploy" / "acl-hub" / "src" / "cf_access.js",
    ROOT / "packaging" / "windows" / "acl_web_task.ps1",
    ROOT / "docs" / "system" / "changelog.d" / "ACL-3098.md",
    *sorted(p for p in (ROOT / "tests").glob("test_acl3098_*.py") if p.name != Path(__file__).name),
]
#: Строки уже существующих файлов, которые добавил ACL-3098 (узнаются по этим словам).
TOUCHED = {
    ROOT / "deploy" / "acl-hub" / "wrangler.toml": ("CF_ACCESS",),
    ROOT / "deploy" / "acl-hub" / "README.md": ("cf_access_jwt", "CF_ACCESS"),
    ROOT / "deploy" / "acl-hub" / "test" / "session.test.js": ("TEAM", "AUD", "cf_access", "claims", "@"),
}
SAFE_DOMAINS = ("example.com", "example.net", "example.org", "example", "test", "invalid", "localhost")
SAFE_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24",
                                               "203.0.113.0/24")]
FORBIDDEN = re.compile(r"adopy|son-of-anton|soa[12]\b|desktop-[a-z0-9]{6,}", re.IGNORECASE)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
CF_HOST = re.compile(r"([A-Za-z0-9<>_.-]*)\.cloudflareaccess\.com")


def _lines():
    for path in NEW_FILES:
        assert path.is_file(), path
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            yield path, n, line
    for path, words in TOUCHED.items():
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(w in line for w in words):
                yield path, n, line


def _safe_domain(domain: str) -> bool:
    # Ключ юзера Hub — `<email>.<exp>.<hmac>`: всё после первой числовой части к домену не относится.
    domain = re.split(r"\.\d", domain.lower())[0]
    return any(domain == d or domain.endswith("." + d) for d in SAFE_DOMAINS)


@pytest.mark.parametrize("check", ["emails", "ips", "names", "access_team"])
def test_only_placeholders(check):
    bad = []
    for path, n, line in _lines():
        where = f"{path.relative_to(ROOT)}:{n}"
        if check == "emails":
            bad += [where for m in EMAIL.finditer(line) if not _safe_domain(m.group(1))
                    and not m.group(1).startswith("<")]
        elif check == "ips":
            for m in IPV4.finditer(line):
                try:
                    ip = ipaddress.ip_address(m.group(1))
                except ValueError:
                    continue
                if not any(ip in net for net in SAFE_NETS):
                    bad.append(f"{where} {ip}")
        elif check == "names":
            if FORBIDDEN.search(line) and "adopy-campaing-launcher/issues" not in line:
                bad.append(where)
        else:
            for m in CF_HOST.finditer(line):
                team = m.group(1)
                if not (team.startswith("<") or "placeholder" in team or "REPLACE_WITH" in team
                        or team in ("", "other", "other-team")):
                    bad.append(f"{where} {team}")
    assert bad == []
