"""ACCS lookup confirms identity and a single complete Jira result."""
import pytest

from src.jira_agent import accs

META_ID = "1234567890123456"
DOMAIN = "https://assigned.example"


def issue(key, account, domain=DOMAIN):
    def paragraph(text):
        return {"type": "paragraph", "content": [{"type": "text", "text": text}]}

    return {"key": key, "fields": {"description": {"type": "doc", "content": [
        paragraph(f"Ad account: {account}"), paragraph(f"Domain: {domain}"),
    ]}}}


@pytest.fixture
def search(monkeypatch):
    monkeypatch.setenv("JIRA_EMAIL", "jira@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "test-token")
    calls = []

    def mock_search(*pages):
        pages = iter(pages)

        def post(url, *, json, auth, **kwargs):
            response = next(pages)
            calls.append(dict(json))
            assert url.endswith("/rest/api/3/search/jql")
            assert auth == ("jira@example.com", "test-token")
            assert json["fields"] == ["description"]
            return response

        monkeypatch.setattr(accs.requests, "post", post)
        return calls

    return mock_search


class Page:
    def __init__(self, *rows, cursor=None, status=200):
        self.rows = rows
        self.cursor = cursor
        self.status_code = status

    def json(self):
        return {"issues": self.rows, "isLast": self.cursor is None, "nextPageToken": self.cursor}


def test_uses_exact_meta_id_from_description_across_pages(search):
    calls = search(
        Page(issue("ACCS-1", META_ID + "0"), cursor="next"),
        Page(issue("ACCS-2", "act_" + META_ID)),
    )
    assert accs.target_domain("act_" + META_ID) == (DOMAIN, False)
    assert META_ID in calls[0]["jql"]
    assert calls[1]["nextPageToken"] == "next"


def test_multiple_cards_for_same_id_are_ambiguous(search):
    search(Page(issue("ACCS-1", META_ID), issue("ACCS-2", META_ID)))
    assert accs.target_domain(META_ID) == ("", True)


@pytest.mark.parametrize("response", [Page(status=403), Page(), Page(issue("ACCS-1", META_ID, ""))])
def test_missing_or_unavailable_domain_keeps_local_fallback(search, response):
    search(response)
    assert accs.target_domain(META_ID) == ("", False)


def test_search_refuses_unvalidated_meta_id(search):
    calls = search()
    assert accs.target_domain(META_ID + '") OR project = MAR') == ("", False)
    assert calls == []
