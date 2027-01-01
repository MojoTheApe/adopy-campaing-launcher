"""ACL-3660: a new assignment puts a removed country back on Home; an asset row does not name an account."""
import pytest

from src.web import account_links, builder_hidden, user_settings
from tests.test_acl2899_user_accounts import acc, env, run  # noqa: F401
from tests.test_acl3040_user_settings import SettingsHub, country_links
from tests.test_acl3651_removed_country import Both, _buyer  # noqa: F401


class Returning(SettingsHub):
    """As the Hub does after a later assignment: the old removal is not sent, `returned` names the country."""

    back: tuple = ()

    def __call__(self, method, url, headers, body):
        status, hdrs, data = super().__call__(method, url, headers, body)
        if method == "GET" and status == 200 and self.back:
            gone = {(n.lower(), v.lower()) for n, v in self.back}
            data["links"] = [r for r in data["links"]
                             if not (r["removed_at"] and (r["account_name"].lower(), r["value"].lower()) in gone)]
            data["returned"] = [{"account_name": n, "value": v} for n, v in self.back]
        return status, hdrs, data

    def assigned_again(self, name, country):
        self.back = ((name, country),)
        self.version += 1


def _placed():
    hub = Both([acc("Alpha", country="Peru")])
    hub.settings = Returning()
    run(hub)
    assert country_links() == [("Alpha", "Peru")]
    return hub


def _remove(web):
    with user_settings.removing((lambda name: name == "Alpha") if web else None, "country", "Peru"):
        account_links.unlink("Alpha", "country", "Peru")
    builder_hidden.hide("", "Peru", ["Alpha"])           # as the Home button does


@pytest.mark.parametrize("web", (False, True))
def test_a_new_assignment_brings_a_removed_country_back(env, web):  # noqa: F811
    hub = _placed()
    _remove(web)
    run(hub)
    assert country_links() == [] and hub.settings.active_links() == []

    hub.settings.assigned_again("Alpha", "Peru")
    for _ in range(3):
        run(hub)
        assert country_links() == [("Alpha", "Peru")]
        assert not builder_hidden.is_hidden("", "Peru", "Alpha")
    assert hub.settings.active_links() == [("Alpha", "Peru")]


def test_a_country_removed_after_the_new_assignment_does_not_come_back(env):  # noqa: F811
    hub = _placed()
    _remove(False)
    for _ in range(3):
        run(hub)
        assert country_links() == [] and hub.settings.active_links() == []


def test_a_computer_that_did_not_see_the_removal_keeps_the_country(env):  # noqa: F811
    """Removed and assigned again before this computer asked: it must not take the country out."""
    hub = _placed()
    run(hub)
    hub.settings.links["alpha", "country", "peru"] = ("Alpha", "country", "Peru", True)
    hub.settings.assigned_again("Alpha", "Peru")
    for _ in range(3):
        run(hub)
        assert country_links() == [("Alpha", "Peru")]
    assert hub.settings.active_links() == [("Alpha", "Peru")]


def test_only_country_rows_name_an_account():
    rows = [{"account_name": "Alpha", "kind": "asset", "value": "x", "removed_at": None},
            {"account_name": "Beta", "kind": "country", "value": "Peru", "removed_at": "t"}]
    assert user_settings._parse_remote({"links": rows})[2] == ["Beta"]


def _without_marker():
    """The state file as an app before this change left it."""
    state = user_settings._read_state()
    state.pop("returned", None)
    user_settings._write_state(state)


@pytest.mark.parametrize("second", (False, True))
def test_a_country_the_older_app_had_already_read_is_placed_after_the_update(env, second):  # noqa: F811
    hub = _placed()
    if second:
        account_links.link("Alpha", "country", "Chile")
        run(hub)
    _remove(False)
    run(hub)
    # The older app with the new Hub: it drops its mark, places nothing and keeps the ETag of that answer.
    hub.settings.assigned_again("Alpha", "Peru")
    builder_hidden.unhide("", "Peru", ["Alpha"])
    state = user_settings._read_state()
    user_settings._write_state({**state, "out": [], "etag": f'"v{hub.settings.version}"'})
    _without_marker()
    for _ in range(3):
        run(hub)
        assert ("Alpha", "Peru") in country_links()
    assert ("Alpha", "Peru") in hub.settings.active_links()


def test_a_new_computer_places_a_returned_country_beside_another_one(env, monkeypatch):  # noqa: F811
    hub = Both([acc("Alpha", country="Peru")])
    hub.settings = Returning()
    hub.settings.links = {("alpha", "country", "chile"): ("Alpha", "country", "Chile", False),
                          ("alpha", "country", "peru"): ("Alpha", "country", "Peru", True)}
    hub.settings.assigned_again("Alpha", "Peru")
    for _ in range(3):
        run(hub)
        assert country_links() == [("Alpha", "Chile"), ("Alpha", "Peru")]
    assert hub.settings.active_links() == [("Alpha", "Chile"), ("Alpha", "Peru")]


@pytest.mark.parametrize("during", (False, True))
def test_a_returned_country_the_buyer_takes_off_now_does_not_come_back(env, during):  # noqa: F811
    """Taken off before the sync that would place it, or while that request is on its way."""
    hub = _placed()
    _remove(False)
    run(hub)
    hub.settings.assigned_again("Alpha", "Peru")
    run(hub)
    assert country_links() == [("Alpha", "Peru")]

    def off():
        account_links.unlink("Alpha", "country", "Peru")
        builder_hidden.hide("", "Peru", ["Alpha"])

    if during:
        hub.settings.version += 1
        answer = hub.settings

        def slow(method, url, headers, body):
            got = answer(method, url, headers, body)
            if method == "GET" and url.endswith("/v1/my-settings") and country_links():
                off()
            return got

        state = user_settings._read_state()
        user_settings._write_state({**state, "etag": ""})
        user_settings.sync(slow, "k", state["email"])
    else:
        off()
    hub.settings.back = ()                                # the Hub now has a newer removal
    for _ in range(3):
        run(hub)
        assert country_links() == [] and hub.settings.active_links() == []
