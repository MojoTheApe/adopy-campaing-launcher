"""Offline Access policy model and real Gateway verifier with synthetic identities."""
import json
from pathlib import Path

import pytest

from src.web_gateway.trust import AccessError, JwksCache, verify_access_jwt
from tests.test_acl3098_gateway_trust import KEY_A, claims

PLAN = json.loads((Path(__file__).resolve().parents[1] / "deploy/acl-hub/test/staging-access.json")
                  .read_text(encoding="utf-8"))
OLD, STAGE = PLAN["incumbent"], PLAN["stage"]


def test_isolated_resources():
    for field in "host team aud tunnel service credential config root worker database".split():
        assert OLD[field] and STAGE[field] and OLD[field] != STAGE[field]
    assert len(set(OLD["ports"] + STAGE["ports"])) == 4
    assert OLD["unknownHost"] == STAGE["unknownHost"] == 404


@pytest.mark.parametrize("identity,network,permit", [
    (False, False, False), (False, True, False), (True, False, False), (True, True, True),
])
def test_edge_policy_model(identity, network, permit):
    evidence = {"corporate-idp": identity, "approved-network": network}
    for route in PLAN.values():
        policy = route["policy"]
        assert policy == {"domain": "example.com", "require": list(evidence), "otherwise": "deny"}
        assert all(evidence[item] for item in policy["require"]) is permit


def token(route, **changes):
    payload = claims(iss="https://" + route["team"], aud=[route["aud"]])
    return KEY_A.sign({**payload, **changes})


def verify(route, jwt):
    def fetch(url):
        assert url == "https://" + route["team"] + "/cdn-cgi/access/certs"
        return {"keys": [KEY_A.jwk]}

    return verify_access_jwt(jwt, team_domain=route["team"], aud=route["aud"],
                             allowed_domains=[route["policy"]["domain"]],
                             jwks=JwksCache(route["team"], fetch=fetch))


def test_gateway_isolation_even_with_shared_synthetic_signer():
    original = token(OLD)
    before = verify(OLD, original).email
    assert verify(STAGE, token(STAGE)).email == before
    with pytest.raises(AccessError):
        verify(OLD, token(STAGE))
    for change in [{"aud": [OLD["aud"]]}, {"iss": "https://" + OLD["team"]},
                   {"email": "buyer@outside.invalid"}, {"exp": 1}]:
        with pytest.raises(AccessError):
            verify(STAGE, token(STAGE, **change))
    assert verify(OLD, original).email == before
