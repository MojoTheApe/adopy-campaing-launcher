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
