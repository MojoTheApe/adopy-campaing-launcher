import json

import pytest

from scripts.web_inventory_preflight import check


HUB = "https://127.0.0.1:12345"
ROW = dict(account_name="Synthetic968", user_email="buyer@example.invalid", resolve="multilogin",
           ad_account_id="123", country="CL")
ARGS = ("pilot", ROW["user_email"], ROW["account_name"], "CL", "123")
NOW = 9_000_000


@pytest.fixture
def prepared(tmp_path):
    for name in ("gateway", "shared"):
        (tmp_path / "root" / name).mkdir(parents=True)
    (tmp_path / "root/gateway/gateway.json").write_text(json.dumps({"hub_url": HUB}))
    (tmp_path / "root/shared/.env").write_text(
        f"ACL_HUB_URL={HUB}\nWEB_ONBOARDING_HUB={HUB}\nWEB_ONBOARDING_ENV=pilot\n")
    (tmp_path / "local.toml").write_text(f'[vars]\nHUB_URL="{HUB}"\nWEB_ONBOARDING_ENV="pilot"\n')
    inv = dict(environment="pilot", hub=HUB, rows=[ROW], verified_ms=NOW - 1000)
    (tmp_path / ".dev.vars").write_text("WEB_APPROVED_INVENTORY='" + json.dumps(inv) + "'\n")
    return tmp_path, inv


@pytest.fixture(params=[False, True], ids=["configured", "candidate"])
def pinned(prepared, request):
    base, inv = prepared
    candidate = base / "candidate.json" if request.param else None
    if candidate:
        candidate.write_text(json.dumps(inv))
    return base, lambda env="pilot": check(base, env, *ARGS[1:], candidate=candidate, now_ms=NOW)


@pytest.mark.parametrize("hub,allowed", [
    ("https://127.0.0.1:443", False), ("http://localhost:80", False),
    ("https://[::1]:443", False), ("https://localhost:0443", False),
    ("http://localhost:65536", False), ("http://localhost:8080/", False),
    ("https://[::1]:8443", True), ("http://localhost:443", True), ("https://127.0.0.1:80", True),
])
def test_origin_must_be_canonical_even_when_all_pins_agree(pinned, hub, allowed):
    base, validate = pinned
    for path in base.rglob("*"):
        if path.is_file():
            path.write_text(path.read_text().replace(HUB, hub))
    assert validate()[0] is allowed


@pytest.mark.parametrize("source,line", [
    ("root/shared/.env", "WEB_ONBOARDING_ENV=other"),
    ("root/shared/.env", "export 'ACL_HUB_URL'=other"),
    ("root/shared/.env", f"WEB_ONBOARDING_HUB={HUB}"),
    ("root/shared/.env", "WEB_ONBOARDING_ENV broken"),
    ("root/shared/.env", "WEB_ONBOARDING_ENV"),
    ("root/shared/.env", "web_onboarding_env=other"),
    (".dev.vars", "WEB_APPROVED_INVENTORY=other"),
    (".dev.vars", "HUB_URL=other"),
    (".dev.vars", "WEB_ONBOARDING_ENV=pilot"),
    (".dev.vars", "HUB_URL='unterminated"),
])
def test_reject_ambiguous_pins(pinned, source, line):
    base, validate = pinned
    path = base / source
    path.write_text(line + "\n" + path.read_text())
    ok, message = validate()
    assert not ok and line not in message and "other" not in message


@pytest.mark.parametrize("key", ["HUB_URL", "WEB_ONBOARDING_ENV"])
def test_duplicate_worker_pin_in_dotenv_alone(pinned, key):
    base, validate = pinned
    (base / "local.toml").write_text("[vars]\n")
    path = base / ".dev.vars"
    valid = f"HUB_URL={HUB}\nWEB_ONBOARDING_ENV=pilot\n" + path.read_text()
    path.write_text(valid)
    assert validate()[0]
    path.write_text(f"{key}=other\n" + valid)
    assert not validate()[0]


def test_reject_padded_environment(pinned):
    base, validate = pinned
    for path in base.rglob("*"):
        if path.is_file():
            path.write_text(path.read_text().replace("=pilot", '="pilot"').replace("pilot", " pilot "))
    assert not validate(" pilot ")[0]


def test_readonly_and_expiry(prepared):
    base, _ = prepared
    path = base / ".dev.vars"
    before = path.read_bytes()
    ok, message = check(base, *ARGS, now_ms=NOW)
    assert ok and "3599s" in message
    assert check(base, *ARGS, now_ms=NOW + 3598999)[0]
    assert not check(base, *ARGS, now_ms=NOW + 3599000)[0]
    assert path.read_bytes() == before


@pytest.mark.parametrize("bad", [
    dict(verified_ms=NOW + 1), dict(verified_ms=True), dict(environment="other"), dict(hub="https://example.invalid"),
    dict(rows=[]), dict(rows=[ROW, ROW]), dict(rows=[ROW, dict(ROW, account_name="Other")]),
    dict(rows=[dict(ROW, user_email="other@example.invalid")]), dict(rows=[dict(ROW, country="MX")]),
    dict(rows=[dict(ROW, account_name="Other968")]), dict(rows=[dict(ROW, ad_account_id="0123")]),
    dict(rows=[dict(ROW, profile_id="unexpected")]), dict(rows=[dict(ROW, resolve="other")]),
])
def test_candidate_rejected(prepared, bad):
    base, inv = prepared
    candidate = base / "candidate.json"
    candidate.write_text(json.dumps({**inv, **bad}))
    ok, message = check(base, *ARGS, candidate=candidate, now_ms=NOW)
    assert not ok and ROW["user_email"] not in message
    assert check(base, *ARGS, now_ms=NOW)[0]


def test_pin_and_parse_failures(prepared):
    base, inv = prepared
    candidate = base / "candidate.json"
    candidate.write_text(json.dumps(inv))
    assert check(base, *ARGS, candidate=candidate, now_ms=NOW)[0]
    candidate.write_text('{"rows":[],"rows":[]}')
    assert not check(base, *ARGS, candidate=candidate, now_ms=NOW)[0]
    (base / "root/gateway/gateway.json").write_text(json.dumps({"hub_url": "http://localhost:2"}))
    assert not check(base, *ARGS, now_ms=NOW)[0]


@pytest.mark.parametrize("candidate_mode", [False, True])
@pytest.mark.parametrize("query,alias", [
    ("968", "Synthetic968"),
    ("KLD_BFL_968", "FacebookMKTOBFL968"),
    ("FacebookMKTOBFM968", "kld_bfm_968"),
])
def test_hub_matching_before_exact_approval(prepared, candidate_mode, query, alias):
    base, inv = prepared
    candidate = base / "candidate.json" if candidate_mode else None

    def validate(rows):
        payload = json.dumps(dict(inv, rows=rows))
        if candidate:
            candidate.write_text(payload)
        else:
            (base / ".dev.vars").write_text(f"WEB_APPROVED_INVENTORY='{payload}'\n")
        return check(base, "pilot", ROW["user_email"], query, "CL", "123", candidate=candidate, now_ms=NOW)

    exact = dict(ROW, account_name=query)
    second = dict(ROW, account_name=alias, ad_account_id="456")
    assert validate([exact])[0]
    other = dict(second, user_email="other@example.invalid")
    assert validate([exact, dict(other, account_name="Different968")])[0]
    ok, message = validate([exact, other])
    if query.isdigit():
        assert ok
    else:
        assert not ok and "Ambiguous" in message
        assert all(value not in message for value in (query, alias, other["user_email"], "123", "456"))
    assert not validate([dict(exact, account_name=alias)])[0]
    ok, message = validate([exact, second])
    assert not ok
    assert "Ambiguous" in message
    assert all(value not in message for value in (query, alias, ROW["user_email"], "123", "456"))
