"""ACL-3098: в файлах веб-режима только заполнители — ни настоящих почт, ни IP, ни имён хостов и ПК.

Сам тест не содержит ни одного настоящего имени: проверки структурные (почты вне example-доменов,
IP вне документационных сетей, имена ПК Windows по умолчанию `DESKTOP-XXXXXX`, команда Access не
заполнитель). Свой список запрещённых слов (имена ПК, домены, команды) владелец кладёт в файл ВНЕ
репозитория, по слову в строке, и указывает путь в `ACL_PLACEHOLDER_DENY_FILE`.
"""
from __future__ import annotations

import ipaddress
import os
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
    ROOT / "packaging" / "windows" / "acl_web_task.ps1",  # linux-ok: a file name as data
    ROOT / "docs" / "system" / "changelog.d" / "ACL-3098.md",
    *sorted(p for p in (ROOT / "tests").glob("test_acl3098_*.py") if p.name != Path(__file__).name),
    # ACL-3184: multi-node
    *sorted((ROOT / "tests").glob("test_acl3184_*.py")),
    ROOT / "docs" / "system" / "changelog.d" / "ACL-3184.md",
    # ACL-3173: buyer holds
    ROOT / "src" / "web" / "buyer_holds.py",
    ROOT / "src" / "web" / "buyer_hold_api.py",
    ROOT / "src" / "web" / "templates" / "_buyer_hold.html",
    *sorted((ROOT / "tests").glob("test_acl3173_*.py")),
    ROOT / "docs" / "system" / "changelog.d" / "ACL-3173.md",
]
#: Уже существующие файлы, которые меняет ACL-3098: проверяются целиком.
TOUCHED_FILES = [ROOT / rel for rel in (
    "config/paths.py", "serve.py", "src/analysis_agent/account_refresh.py", "src/web/app.py",
    "src/web/profile_slots.py", "src/web/publish_jobs.py", "src/web/run_limits.py", "src/web/user_accounts.py",
    "deploy/acl-hub/src/users.js", "deploy/acl-hub/test/session.test.js",
)]
#: Строки больших существующих файлов, которые добавил ACL-3098 (узнаются по этим словам).
TOUCHED = {
    ROOT / "deploy" / "acl-hub" / "wrangler.toml": ("CF_ACCESS",),
    ROOT / "deploy" / "acl-hub" / "README.md": ("cf_access_jwt", "CF_ACCESS"),
}
SAFE_DOMAINS = ("example.com", "example.net", "example.org", "example", "test", "invalid", "localhost")
SAFE_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24",
                                               "203.0.113.0/24")]
#: Имена ПК Windows по умолчанию: `DESKTOP-`/`LAPTOP-` и 7 знаков.
PC_NAME = re.compile(r"\b(?:desktop|laptop)-[a-z0-9]{6,}\b", re.IGNORECASE)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
CF_HOST = re.compile(r"([A-Za-z0-9<>_.-]*)\.cloudflareaccess\.com")


def _deny_words() -> list[str]:
    path = os.environ.get("ACL_PLACEHOLDER_DENY_FILE", "").strip()
    if not path:
        return []
    deny = Path(path)
    assert not deny.resolve().is_relative_to(ROOT.resolve()), "the deny list must live outside the repo"
    return [w.strip().lower() for w in deny.read_text(encoding="utf-8").splitlines() if w.strip()]


#: Отметка на строке выше: следующая строка намеренно содержит домен-двойник (тест точного совпадения).
LOOKALIKE_MARK = "placeholder-lookalike:"


def _lines():
    for path in [*NEW_FILES, *TOUCHED_FILES]:
        assert path.is_file(), path
        prev = ""
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if LOOKALIKE_MARK not in prev:
                yield path, n, line
            prev = line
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
    deny = _deny_words()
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
            low = line.lower()
            if PC_NAME.search(line) or any(w in low for w in deny):
                bad.append(where)
        else:
            for m in CF_HOST.finditer(line):
                team = m.group(1)
                if not (team.startswith("<") or "placeholder" in team or "REPLACE_WITH" in team
                        or team in ("", "other", "other-team")):
                    bad.append(f"{where} {team}")
    assert bad == []


def test_owner_deny_list_is_applied(tmp_path, monkeypatch):
    """The owner's private word list (outside the repo) is read and enforced."""
    deny = tmp_path / "deny.txt"
    deny.write_text("ACL-Web" + chr(10), encoding="utf-8")   # a word that IS in the files: must be reported
    monkeypatch.setenv("ACL_PLACEHOLDER_DENY_FILE", str(deny))
    with pytest.raises(AssertionError):
        test_only_placeholders("names")


def test_pc_name_pattern_is_structural():
    assert PC_NAME.search("host DESKTOP-ABC1234 here")
    assert PC_NAME.search("laptop-x1y2z3w")
    assert not PC_NAME.search("desktop-only mode")
