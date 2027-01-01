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
    hub.settings.back = (("Alpha", "Chile"),)            # some other country was brought back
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
