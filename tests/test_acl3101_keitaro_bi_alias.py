"""ACL-3101: the Keitaro alias is the account's BI name (KLD_BFM_080 -> FacebookMKTOBFM080). No network."""
import json
import random
import re
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.analysis_agent import account_names as names  # noqa: E402
from src.keitaro import client as k  # noqa: E402
from src.web import limited_qa  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3101 tests must not reach the network")
    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)


@pytest.fixture
def rules_at(monkeypatch):
    """Point account_names at another rules file with a fresh cache (restored after the test)."""
    def use(path):
        monkeypatch.setattr(names, "_RULES_PATH", Path(path))
        monkeypatch.setattr(names, "_CACHE", {"stamp": None, "rules": [], "checked": 0.0})
    return use


@pytest.fixture(autouse=True)
def _fixed_rules(rules_at, tmp_path):
    """N4: the tables below do not depend on later edits of config/account_name_rules.json."""
    path = tmp_path / "fixed_rules.json"
    path.write_text(json.dumps({"rules": [{"prefixes": ["KLD_BFL_", "FacebookMKTOBFL"]},
                                          {"prefixes": ["KLD_BFM_", "FacebookMKTOBFM"]}]}), encoding="utf-8")
    rules_at(path)


# --- Task 1: account_names.bi_name ---------------------------------------------------------------------------

BI_NAME = {
    "KLD_BFM_080": "FacebookMKTOBFM080",
    "kld_bfm_080": "FacebookMKTOBFM080",
    "KLD_BFM_080 Chile": "FacebookMKTOBFM080",
    "Facebook KLD_BFM_080": "FacebookMKTOBFM080",
    "KLD_BFL_b98": "FacebookMKTOBFLB98",
    "FacebookMKTOBFM080": "FacebookMKTOBFM080",
    "MKTOBFM080": "FacebookMKTOBFM080",
    "facebookmktobfm080": "FacebookMKTOBFM080",
    "FacebookMKTOBFLB98 SV Ait": "FacebookMKTOBFLB98",
    "Doc659 - Jane Roe": "",
    "Doc533": "",
    "KLD_BFM_": "",
    None: "",
    "": "",
}


@pytest.mark.parametrize("name, expected", BI_NAME.items())
def test_bi_name(name, expected):
    assert names.bi_name(name) == expected


@pytest.mark.parametrize("payload", [None, "not json {", '{"rules": [{"prefixes": ["KLD_BFM_"]}]}'],
                         ids=["missing", "broken-json", "one-prefix-rule-is-invalid"])
def test_bi_name_without_rules_is_empty_and_never_raises(rules_at, tmp_path, payload):
    path = tmp_path / "rules.json"
    if payload is not None:
        path.write_text(payload, encoding="utf-8")
    rules_at(path)
    assert names.bi_name("KLD_BFM_080") == ""
    assert names.bi_name("FacebookMKTOBFM080") == ""


def test_bi_name_needs_a_facebook_prefix_in_the_rule(rules_at, tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"rules": [{"prefixes": ["KLD_BFM_", "MKTOBFM"]}]}), encoding="utf-8")
    rules_at(path)
    assert names.rule_split("KLD_BFM_080") is not None
    assert names.bi_name("KLD_BFM_080") == ""


def test_bi_name_takes_the_first_facebook_prefix_in_file_order(rules_at, tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"rules": [{"prefixes": ["Acme_", "facebookACME", "FacebookAcmeTwo"]}]}),
                    encoding="utf-8")
    rules_at(path)
    assert names.bi_name("Acme_z5") == "facebookACMEZ5"


# --- Task 2: alias_for uses it --------------------------------------------------------------------------------

ALIAS = {name: bi for name, bi in BI_NAME.items() if bi}
ALIAS.update({"Doc659 - Jane Roe": "FacebookDoc659", "Doc533": "FacebookDoc533", "MKTOBFM034": "FacebookMKTOBFM034"})
ALIAS.update({  # [Q1-A] a rule name drops any tail, before the ACL-3083 "<code> - <name>" split
    "KLD_BFM_080 - Jane Roe": "FacebookMKTOBFM080", "FacebookMKTOBFM080 - Chile": "FacebookMKTOBFM080",
    "KLD_BFM_080 / Jane": "FacebookMKTOBFM080", "Facebook_KLD_BFM_080": "FacebookMKTOBFM080",
    "Facebook: KLD_BFM_080": "FacebookMKTOBFM080", "KLD_BFM_080\tChile": "FacebookMKTOBFM080",
    "a xyz": "Facebookaxyz",  # step 4: a one-letter code keeps today's glued alias
    # N1 (owner): a tail is dropped only after a code with a digit, so different accounts never share one alias
    "KLD BFM 080": "FacebookKLDBFM080", "Facebook Ads 1": "FacebookAds1", "Main 1": "FacebookMain1",
    "Main 2": "FacebookMain2", "Main EC": "FacebookMainEC", "Doc533 EC": "FacebookDoc533",
})


@pytest.mark.parametrize("label, expected", ALIAS.items())
def test_alias_is_the_bi_name(label, expected):
    assert k.alias_for(label) == expected


def test_one_account_under_two_names_gets_one_alias():
    """N1 from the #2099 integration review."""
    labels = ["KLD_BFM_034", "FacebookMKTOBFM034", "MKTOBFM034", "KLD_BFM_034 Saudi"]
    assert {k.alias_for(x) for x in labels} == {"FacebookMKTOBFM034"}


@pytest.mark.parametrize("label", list(ALIAS) + ["Doc533 EC", "FacebookDQ365 EC", "Facebook Doc659", "a xyz"])
def test_alias_is_idempotent(label):
    assert k.alias_for(k.alias_for(label)) == k.alias_for(label)


@pytest.mark.parametrize("payload", [None, "not json {"], ids=["missing", "broken"])
def test_rules_file_missing_or_broken_keeps_todays_alias(rules_at, tmp_path, payload):
    path = tmp_path / "rules.json"
    if payload is not None:
        path.write_text(payload, encoding="utf-8")
    rules_at(path)
    assert k.alias_for("KLD_BFM_080") == "FacebookKLD_BFM_080"
    assert k.alias_for("Doc659 - Jane Roe") == "FacebookDoc659"
    assert k.alias_for("MKTOBFM034") == "FacebookMKTOBFM034"
    assert k.alias_for("FacebookMKTOBFM034") == "FacebookMKTOBFM034"


def test_rules_file_missing_keeps_todays_alias(rules_at, tmp_path):
    rules_at(tmp_path / "absent.json")
    assert k.alias_for("KLD_BFM_080") == "FacebookKLD_BFM_080"


def test_broken_rules_file_keeps_todays_alias(rules_at, tmp_path):
    path = tmp_path / "rules.json"
    path.write_text('{"rules": [{"prefixes": null}]}', encoding="utf-8")
    rules_at(path)
    assert k.alias_for("KLD_BFL_b98") == "FacebookKLD_BFL_b98"


def test_a_rule_id_with_other_characters_keeps_todays_error():
    with pytest.raises(k.ValidationError) as exc:
        k.alias_for("KLD_BFM_08.0")
    assert str(exc.value) == ('Facebook account "KLD_BFM_08.0" can\'t be used for the Keitaro alias: '
                              'only letters, digits and _ are allowed (or use "<code> - <name>").')


@pytest.mark.parametrize("label, expected", [
    ("Doc533 EC", "FacebookDoc533"), ("FacebookDQ365 EC", "FacebookDQ365"), ("Facebook Doc659", "FacebookDoc659"),
    ("facebook DQ365 EC Ait", "FacebookDQ365"),
])
def test_a_letters_and_digits_tail_is_dropped(label, expected):
    assert k.alias_for(label) == expected


@pytest.mark.parametrize("label", ["Doc659 -Jane", "Doc659 / Jane", "Doc659 -", "Doc659 ‐ Jane", "Doc#1 EC"])
def test_other_tails_keep_todays_named_error(label):
    """The tail rule takes letters/digits words only; anything else keeps the ACL-3083 outcome."""
    with pytest.raises(k.ValidationError) as exc:
        k.alias_for(label)
    assert "is required" not in str(exc.value)


_TAIL = re.compile(r"^[A-Za-z0-9]+( [A-Za-z0-9]+)*$")


def _alias_before_3101(label):
    """Copy of alias_for on main b8a748763 (rules ignored): the frozen reference. Do not import it."""
    text = " ".join(str(label or "").split())
    if not text:
        raise k.ValidationError("required")
    glued = "".join(text.split())
    glued = glued[8:] if glued[:8].lower() == "facebook" else glued
    if re.fullmatch(r"[A-Za-z0-9_]{2,60}", glued):
        return "Facebook" + glued
    parts = re.split(r"\s+[-–—]\s+", text, maxsplit=1)
    if len(parts) == 2:
        code = "".join(parts[0].split())
        code = code[8:] if code[:8].lower() == "facebook" else code
        if re.fullmatch(r"[A-Za-z0-9_]{2,60}", code):
            return "Facebook" + code
    raise k.ValidationError("refused")


def _expected_3101(label):
    """Plan reference for non-rule labels: a letters/digits tail after the code is dropped."""
    text = " ".join(str(label or "").split())
    rest = re.sub(r"^facebook\s+", "", text, flags=re.I)
    if " " in rest:
        head, tail = rest.split(" ", 1)
        code = k._alias_text(head)
        # N1 (owner: «да, добавляй защиту»): only a code with a digit drops its tail
        if _TAIL.fullmatch(tail) and re.fullmatch(r"[A-Za-z0-9_]{2,60}", code) and re.search(r"[0-9]", code):
            return "Facebook" + code
    return _alias_before_3101(label)


def _canonical(alias):
    """An alias that is itself a rule name becomes the BI name (KLD_ BFM_080 -> FacebookKLD_BFM_080 -> ...MKTOBFM080)."""
    bi = names.bi_name(alias)
    return bi if bi and re.fullmatch(r"[A-Za-z0-9_]{2,60}", bi[8:]) else alias


def test_alias_never_raises_for_a_label_accepted_before():
    """R1: only rule names and letters/digits tails change; an accepted label stays accepted; a refused one
    never says "is required"."""
    rng = random.Random(3101)
    alphabet = "KLDBFMTO_kldbfmto0189 -–#.\t" + "Facebook"
    for _ in range(5000):
        label = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        if rng.random() < 0.4:
            label = rng.choice(["KLD_BFM_", "KLD_BFL_", "FacebookMKTOBFM", "MKTOBFL", "Facebook ", "kld_bfm_",
                                "KLD_BFM_ ", "mktobfm ", "FacebookMKTOBFM ", "KLD_ "]) + label
        try:
            _alias_before_3101(label)
            accepted = True
        except k.ValidationError:
            accepted = False
        bi = names.bi_name(label)
        if bi and re.fullmatch(r"[A-Za-z0-9_]{2,60}", bi[8:]):
            assert k.alias_for(label) == bi, label  # only rule names change...
            assert k.alias_for(bi) == bi, label
            continue
        try:
            expected = _canonical(_expected_3101(label))  # ...and letters/digits tails
        except k.ValidationError:
            expected = None
        if expected is not None:
            assert k.alias_for(label) == expected, label
        alias = None
        if accepted:
            alias = k.alias_for(label)
            assert re.fullmatch(r"Facebook[A-Za-z0-9_]{2,60}", alias), label
        elif label.strip():
            try:
                alias = k.alias_for(label)
            except k.ValidationError as exc:
                assert "is required" not in str(exc), label
            else:
                assert re.fullmatch(r"Facebook[A-Za-z0-9_]{2,60}", alias), label
        if alias is not None:
            assert k.alias_for(alias) == alias, label  # F1: every branch is stable


def test_keitaro_client_imports_without_pandas():
    """R5: the client reads account_names (stdlib only) and still does not pull in pandas or the web app."""
    code = "import sys; import src.keitaro.client; print('pandas' in sys.modules, 'src.web.app' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["False", "False"]


# --- Task 3: the landing URL alias equals the BI account name ------------------------------------------------

def test_landing_alias_equals_the_bi_account_name():
    from src.analysis_agent.analyze_fb_stats import normalize_account_alias
    import pandas as pd

    bi = pd.DataFrame({"Account Alias": ["FacebookMKTOBFM080", "FacebookDoc659"]})
    rows = set(bi["Account Alias"])
    for label, expected in [("KLD_BFM_080", "FacebookMKTOBFM080"), ("KLD_BFM_080 Chile", "FacebookMKTOBFM080"),
                            ("FacebookMKTOBFM080", "FacebookMKTOBFM080"), ("Doc659 - Jane Roe", "FacebookDoc659")]:
        url = k.offer_url("https://lp.example/p?x=1", label, "1005")
        alias = parse_qs(urlsplit(url).query)["alias"]
        assert alias == [expected], label
        assert alias[0] in rows
        assert normalize_account_alias(alias[0]) == alias[0]


def _domains_and_networks(method, path):
    if path == "/domains":
        return [{"id": 230, "name": "tkr.t.example", "group_id": 9, "group": "Tigers", "state": "active",
                 "network_status": "active"}]
    if path in ("/affiliate_networks", "/traffic_sources"):
        return [{"id": 5, "name": "Facebook_YA_Latam"}]
    return None


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)


def test_limited_qa_kld_record_creates_offers_with_the_bi_alias(config, monkeypatch):
    calls = []

    def fake(method, path, *, params=None, body=None):
        calls.append((method, path, body))
        known = _domains_and_networks(method, path)
        if known is not None:
            return known
        if path == "/offers":
            return {"id": 100 + len(calls)}
        if path == "/campaigns":
            return {"id": 222, "alias": "AbCd1234"}
        return {}

    monkeypatch.setattr(k, "_call", fake)
    rid = str(uuid.uuid4())
    limited_qa.save_request({
        "request_id": rid, "status": "succeeded", "result_urls": ["https://domain.com/a", "https://domain.com/b"],
        "target_domain": "domain.com", "country": "Chile", "facebook_account": "KLD_BFM_080",
        "requester_id": "4006", "created_at": "2026-12-07T10:00:00+00:00"})
    limited_qa.create_tracking_link(rid, "Mercado Libre", 230)
    offers = [c[2] for c in calls if c[:2] == ("POST", "/offers")]
    campaigns = [c[2] for c in calls if c[:2] == ("POST", "/campaigns")]
    assert len(offers) == 2 and len(campaigns) == 1
    for body in offers:
        assert "?alias=FacebookMKTOBFM080&" in body["action_payload"]
        assert " - FacebookMKTOBFM080 - " in body["name"]
    assert campaigns[0]["name"] == offers[0]["name"]
    assert not [c for c in calls if "KLD_" in json.dumps(c[2])]
    assert limited_qa.get_request(rid)["facebook_account"] == "KLD_BFM_080"


# --- review fixes (silent-failure-hunter) ---------------------------------------------------------------------

@pytest.mark.parametrize("label", ["KLD_BFM_08ſ", "KLD_BFM_0ß", "KLD_BFM_0K1"])
def test_a_non_ascii_rule_id_keeps_todays_error(label):
    """casefold() turns some non-ASCII letters into ASCII; such an id is not an account id."""
    assert names.bi_name(label) == ""
    with pytest.raises(k.ValidationError) as exc:
        k.alias_for(label)
    assert "is required" not in str(exc.value)


def test_bi_name_matches_and_names_from_one_rules_snapshot(monkeypatch):
    """A reload between two reads must not take the prefix from another rule."""
    first = [["KLD_BFL_", "FacebookMKTOBFL"], ["KLD_BFM_", "FacebookMKTOBFM"]]
    swapped = [first[1], first[0]]
    reads = iter([first] + [swapped] * 10)
    monkeypatch.setattr(names, "_snapshot", lambda: next(reads))
    assert names.bi_name("KLD_BFM_080") == "FacebookMKTOBFM080"


def test_a_deeply_nested_rules_file_keeps_todays_alias(rules_at, tmp_path):
    path = tmp_path / "rules.json"
    path.write_text("[" * 200000, encoding="utf-8")
    rules_at(path)
    assert names.bi_name("KLD_BFM_080") == ""
    assert k.alias_for("KLD_BFM_080") == "FacebookKLD_BFM_080"


# --- review round 1 (Reviewer-R1207D) -------------------------------------------------------------------------

@pytest.mark.parametrize("label, expected", [
    ("KLD_BFM_ 080", "FacebookMKTOBFM080"),
    ("mktobfm 0b", "FacebookMKTOBFM0B"),
    ("KLD_BFM_ 080 - Jane Roe", "FacebookMKTOBFM080"),
    ("FacebookMKTOBFM 0a - Jane Roe", "FacebookMKTOBFM0A"),
    ("Facebook KLD_BFL_ b98 Chile", "FacebookMKTOBFLB98"),
    ("KLD_ BFM_080", "FacebookMKTOBFM080"),  # step 4 glues it into a rule name: canonicalised once
])
def test_a_space_after_the_rule_prefix_keeps_the_id(label, expected):
    """F1: the id after a bare rule prefix is never dropped, and the result is stable."""
    assert k.alias_for(label) == expected
    assert k.alias_for(expected) == expected


@pytest.mark.parametrize("label, expected", [
    ("KLD_BFM_", "FacebookKLD_BFM_"), ("KLD_BFM_ - Jane Roe", "FacebookKLD_BFM_"),  # no id at all: today's alias
    ("KLD_BFM_ Chile EC", "FacebookMKTOBFMCHILE"),  # the next word is taken as the id, never the bare prefix
])
def test_a_bare_rule_prefix_keeps_todays_alias_or_takes_the_next_word(label, expected):
    assert k.alias_for(label) == expected
    assert k.alias_for(expected) == expected


def test_the_tail_rule_applies_without_rules_too(rules_at, tmp_path):
    """N2: without the rules file a KLD label keeps its old alias but still drops a letters/digits tail [Q2-A]."""
    rules_at(tmp_path / "absent.json")
    assert k.alias_for("KLD_BFM_080 Chile") == "FacebookKLD_BFM_080"


def test_a_deeply_nested_rules_file_is_no_rules_for_every_reader(rules_at, tmp_path):
    """N3: the RecursionError catches in _snapshot and rules_status, not only bi_name's guard."""
    path = tmp_path / "rules.json"
    path.write_text("[" * 200000, encoding="utf-8")
    rules_at(path)
    assert names.account_key("KLD_BFM_080") == "kld_bfm_080"
    assert names.rule_split("KLD_BFM_080") is None
    status = names.rules_status()
    assert status["ok"] is False and status["error"]


def test_a_rule_without_a_facebook_prefix_keeps_todays_alias(rules_at, tmp_path):
    """N5."""
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"rules": [{"prefixes": ["KLD_BFM_", "MKTOBFM"]}]}), encoding="utf-8")
    rules_at(path)
    assert k.alias_for("KLD_BFM_080") == "FacebookKLD_BFM_080"


def test_codes_without_a_digit_keep_their_tail_so_accounts_stay_apart():
    """N1, owner: «да, добавляй защиту» — `Main 1` and `Main 2` are two accounts, not one `FacebookMain`."""
    assert k.alias_for("Main 1") != k.alias_for("Main 2")
    assert k.alias_for("FacebookDQ365 EC") == k.alias_for("DQ365") == "FacebookDQ365"
