"""Meta names languages, countries and interests in the profile's own language; ACL must ask for English names."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_acl1761_api_create import FakeMeta, _draft, _run  # noqa: E402


class PortugueseMeta(FakeMeta):
    """A Portuguese profile: Portuguese names unless the request asks for English ones."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.searches = []

    def _get(self, path, params):
        if path == "/search" or path.endswith("/targetingsearch"):
            self.searches.append(params)
            if params.get("type") == "adlocale" and params.get("locale") != "en_US":
                return {"data": [{"key": 1002, "name": "Espanhol (todos)"}, {"key": 23, "name": "Espanhol"}]}
        return super()._get(path, params)


def test_spanish_is_kept_on_a_portuguese_profile(tmp_path):
    meta = PortugueseMeta()
    out, _ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "", out.error
    created = [body for path, body in meta.posts if path.endswith("/adsets")]
    assert created and all(body["targeting"]["locales"] for body in created)
    assert not any("removed language" in note for note in out.warnings)


def test_every_targeting_search_asks_for_english_names(tmp_path):
    meta = PortugueseMeta()
    _run(meta, _draft(tmp_path, ads=1))
    assert {"adlocale", "adgeolocation"} <= {p.get("type") for p in meta.searches}
    assert [p for p in meta.searches if p.get("locale") != "en_US"] == []
