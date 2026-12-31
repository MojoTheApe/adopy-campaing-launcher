"""ACL-3651: a country removed in ACM stays removed: the Hub learns of every country the app placed."""
import re
from pathlib import Path

import pytest

from src.analysis_agent import country_names
from src.web import account_links, user_settings
from tests.test_acl2899_user_accounts import Hub, acc, env, run  # noqa: F401
from tests.test_acl3040_user_settings import SettingsHub, country_links


class Both:
    """The account list and the settings of one Hub."""

    def __init__(self, accounts):
        self.accounts, self.settings = Hub(accounts), SettingsHub()

    def __call__(self, method, url, headers, body):
        return (self.settings if url.endswith("/v1/my-settings") else self.accounts)(method, url, headers, body)


@pytest.fixture(autouse=True)
def _buyer(monkeypatch, env):  # noqa: F811
    monkeypatch.setattr("src.web.buyer.get_selected_cm", lambda: "")
    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(env))
    monkeypatch.setattr(account_links, "get_ad_account_map_path", lambda: str(env / "map.csv"))


@pytest.mark.parametrize("web", (False, True))
def test_a_country_taken_off_right_after_the_assignment_is_told_to_the_hub(env, web):  # noqa: F811
    hub = Both([acc("Alpha", country="Peru")])
    assert run(hub)["placed"] == 1
    assert hub.settings.active_links() == [("Alpha", "Peru")]        # known at once, not at the next sync
    with user_settings.removing((lambda name: name == "Alpha") if web else None, "country", "Peru"):
        account_links.unlink("Alpha", "country", "Peru")
    for _ in range(2):
        run(hub)
        assert country_links() == [] and hub.settings.active_links() == []
    assert [row[3] for row in hub.settings.links.values()] == [True]


def test_nothing_placed_means_no_second_request(env):  # noqa: F811
    hub = Both([acc("Alpha", country="Peru")])
    run(hub)
    posts = len(hub.settings.posts)
    run(hub)
    assert len(hub.settings.posts) == posts == 1


def test_a_hub_that_does_not_answer_is_not_asked_twice(env):  # noqa: F811
    hub = Both([acc("Alpha", country="Peru")])
    hub.settings.status = 503
    asked = []
    answer = hub.settings.__call__
    hub.settings = lambda *a: asked.append(a) or answer(*a)
    assert run(hub)["placed"] == 1
    assert len(asked) == 1


def test_the_hub_knows_the_same_countries_as_the_app():
    text = (Path(__file__).parents[1] / "deploy/acl-hub/src/countries.js").read_text(encoding="utf-8")
    table = text.split("NAMES = {", 1)[1].split("\n};", 1)[0]
    assert dict(re.findall(r'"([^"]+)": "([A-Z]{2})"', table)) == {
        **country_names.COUNTRY_CODES, **country_names._LINK_ALIASES}
