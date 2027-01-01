"""ACL-3615: parallel renewals, a false banner, the wrong-password limit, expired tokens, two-step sign-in.

Multilogin is faked; every login and token here is invented. The Web cases use the processes of ACL-3600.
"""
from __future__ import annotations

import base64
import json
import time

import pytest

from tests.test_acl3600_web_buyer_renews_multilogin import (ADMIN, BUYER, BUYER2, HOME, LOGIN, PASSWORD,
                                                            PASSWORD_HASH, _refused, web)  # noqa: F401
from tests.test_acl3591_web_shared_multilogin import OLD_A, WS_A, _env_file, _sha, _slot


def _jwt(**claims) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"workspaceID": WS_A, **claims}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


def _in(seconds: int) -> str:
    return _jwt(exp=int(time.time()) + seconds)


@pytest.mark.parametrize("late", [_in(86400), _jwt()], ids=["older", "unreadable"])
def test_of_two_renewals_the_newest_valid_token_stays(web, late):  # noqa: F811
    newest = _in(30 * 86400)
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    admin = web.person(ADMIN)
    then = "".join(f"{k}={json.dumps(v)}\n" for k, v in _slot("A", newest, WS_A).items())
    admin.multilogin((WS_A, "Team", late), meanwhile=then)      # somebody renews while this one signs in
    assert "kept" in _refused(admin.renew())
    assert web.shared.read_text(encoding="utf-8") == then and admin.token() == _sha(newest)


def test_the_saved_token_protects_only_while_it_is_valid(monkeypatch):
    from src.fb_api import mlx_session
    from src.web import mlx_renewal

    key = "MULTILOGIN_AUTOMATION_TOKEN_A"
    old, new = _in(86400), _in(2 * 86400)
    assert mlx_renewal.keeps_saved("A", old, {key: new})
    for saved in (old, _in(-60), _jwt(), ""):
        assert mlx_renewal.keeps_saved("A", new, {key: saved}) == ""
    assert mlx_renewal.keeps_saved("A", _jwt(), {key: _in(-60)}) == ""
    monkeypatch.setattr(mlx_session, "is_refused", lambda *a, **k: True)
    assert mlx_renewal.keeps_saved("A", old, {key: new}) == ""


def test_the_banner_goes_after_the_next_successful_request(web):  # noqa: F811
    token = _in(30 * 86400)
    _env_file(web.shared, **_slot("A", token, WS_A))
    buyer = web.person(BUYER)
    buyer.ask("world", world={"refused": [_sha(token)]})
    buyer.call("GET", "/multilogin-token-status?instance=A")
    assert buyer.states() == {"A": "refused"}
    assert buyer.call("POST", "/multilogin-search", {"search_text": "Doc1", "instance": "A"})[1]["ok"] is True
    assert buyer.states() == {"A": "ok"}


def test_after_five_wrong_passwords_multilogin_is_not_asked(web):  # noqa: F811
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    one, two = web.person(BUYER), web.person(BUYER2)
    for person in (one, two):
        person.multilogin(HOME, boom=True)
    for _ in range(6):                                          # a network failure is not a wrong password
        assert "reach" in _refused(one.renew())
    for person in (one, two):
        person.multilogin(HOME, boom=False, signin_status=401)
    for person in (one, two, one, two, one):                    # counted for the login, not for the person
        assert "401" in _refused(person.renew())
    one.calls(), two.calls()
    assert _refused(two.renew()) == ("Too many wrong passwords for this Multilogin login. "
                                     "Try again in 15 minutes.")
    assert two.calls() == []
    counter = web.shared.with_name("mlx_signin_limit.json")
    text = counter.read_text(encoding="utf-8")
    assert all(s not in text for s in (LOGIN, PASSWORD, PASSWORD_HASH))
    # fifteen minutes later
    counter.write_text(json.dumps({k: [t - 901 for t in v] for k, v in json.loads(text).items()}), encoding="utf-8")
    two.multilogin(HOME)
    assert two.renew()[1]["token_saved"] is True


def test_a_correct_password_resets_the_count(web):  # noqa: F811
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer = web.person(BUYER)
    for status in (401, 401, 401, 401, 200, 401, 401):
        _env_file(web.shared, **_slot("A", OLD_A, WS_A))
        buyer.multilogin(HOME, signin_status=status)
        answer = buyer.renew()[1]
        assert "Too many" not in str(answer.get("error"))
    assert "/user/signin" in buyer.calls()


def test_an_expired_token_is_not_saved(web):  # noqa: F811
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    buyer, admin = web.person(BUYER), web.person(ADMIN)
    before = web.shared.read_bytes()
    for person in (buyer, admin):
        person.multilogin((WS_A, "Team", _in(-60)))
        status, body = person.renew()
        assert body.get("token_saved") is not True
        assert "already expired" in (body.get("error") or body.get("token_error"))
    assert web.shared.read_bytes() == before


class _Answer:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, ""

    def json(self):
        return self._body


@pytest.mark.parametrize("status,body", [
    (401, {"status": {"message": "2FA code is required"}}),
    (403, {"status": {"error_code": "MFA_REQUIRED"}}),
    (200, {"data": {"mfa_required": True, "token": "session", "refresh_token": "r"}}),
    (200, {"status": {"message": "Two-factor authentication"}, "data": {}}),
])
def test_two_step_verification_has_its_own_message(status, body):
    from src.web import multilogin_auth

    class Mlx:
        calls = []

        def post(self, url, **kw):
            self.calls.append(url)
            return _Answer(status, body)

    out = multilogin_auth.sign_in(LOGIN, PASSWORD, requests_module=Mlx())
    assert out.ok is False and out.error == multilogin_auth.TWO_STEP and out.wrong_password is False
    assert len(Mlx.calls) == 1 and LOGIN not in out.error and PASSWORD not in out.error


def test_an_ordinary_answer_is_not_two_step():
    from src.web import multilogin_auth

    assert not multilogin_auth._asks_two_step(_Answer(401, {"status": {"message": "Wrong email or password"}}))
    assert not multilogin_auth._asks_two_step(
        _Answer(200, {"status": {"message": "2FA is off"}, "data": {"token": "s", "mfa_required": False}}))


def test_a_server_that_repeats_the_password_shows_it_to_nobody(web):  # noqa: F811
    _env_file(web.shared, **_slot("A", OLD_A, WS_A))
    admin = web.person(ADMIN)
    admin.multilogin(HOME, signin_status=401)
    answer = json.dumps(admin.renew()[1])
    admin.stop()
    shown = answer + admin.everything_shown()
    assert "401" in answer and all(s not in shown for s in (LOGIN, PASSWORD, PASSWORD_HASH))
