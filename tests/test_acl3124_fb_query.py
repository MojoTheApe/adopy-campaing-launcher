"""ACL-3124 Task 1: the Facebook macro query on Keitaro links (pure helpers, no I/O)."""
from __future__ import annotations

import socket

import pytest

from src.keitaro import client, fb_query as fq

OWNER = ("utm_source={{site_source_name}}&fbclid={fbclid}&utm_placement={{placement}}&campaign_id={{campaign.id}}"
         "&adset_id={{adset.id}}&ad_id={{ad.id}}&adset_name={{adset.name}}&ad_name={{ad.name}}"
         "&utm_campaign={{campaign.name}}")
BASE = "https://tkr.example.com/AbC123"


_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No network or DNS; loopback only (the Windows asyncio loop opens a local socket pair)."""
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *a, **kw):
        if host not in _LOOPBACK:
            raise AssertionError("ACL-3124 tests must not reach the network")
        return real_getaddrinfo(host, *a, **kw)

    def connect(self, address):
        if not (isinstance(address, tuple) and address[0] in _LOOPBACK):
            raise AssertionError("ACL-3124 tests must not reach the network")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)


def test_the_query_is_the_owner_string_exactly():
    assert fq.FB_QUERY == OWNER


def test_the_query_matches_the_keitaro_campaign_parameters_in_order():
    built = "&".join(f"{p['name']}={p['placeholder']}" for p in client.CAMPAIGN_PARAMETERS.values()
                     if p["placeholder"])
    assert fq.FB_QUERY == built
    assert fq.FB_PAIRS == tuple(tuple(pair.split("=", 1)) for pair in OWNER.split("&"))


@pytest.mark.parametrize("url", [BASE, BASE + "/", BASE + "?x=1", BASE + "#f", "HTTPS://TKR.example.com/a",
                                 "https://tkr.example.com:8443/a", "https://tkr.sub.example.com/a"])
def test_keitaro_links(url):
    assert fq.is_keitaro_link(url)


@pytest.mark.parametrize("url", ["https://fb.me/", "https://example.com/a", "https://tkr.example.com/",
                                 "https://tkr.example.com", "https://tkr.example.com/a/b", "http://tkr.example.com/a",
                                 "https://xtkr.example.com/a", "https://tkr/a", "", None, 5,
                                 " https://tkr.example.com/a", "https://tkr.example.com/a b"])
def test_not_keitaro_links(url):
    assert not fq.is_keitaro_link(url)


def test_bare_link_gets_the_whole_query():
    assert fq.with_fb_query(BASE) == f"{BASE}?{OWNER}"
    assert fq.with_fb_query(BASE + "/") == f"{BASE}/?{OWNER}"


def test_full_link_is_unchanged():
    full = f"{BASE}?{OWNER}"
    assert fq.with_fb_query(full) == full


def test_partial_link_keeps_what_is_there_and_appends_the_rest_in_owner_order():
    got = fq.with_fb_query(BASE + "?utm_source=x&adset_id={{adset.id}}")
    rest = "&".join(p for p in OWNER.split("&") if not p.startswith(("utm_source=", "adset_id=")))
    assert got == f"{BASE}?utm_source=x&adset_id={{{{adset.id}}}}&{rest}"


def test_empty_values_are_filled():
    got = fq.with_fb_query(BASE + "?adset_id=&ad_id")
    assert got.startswith(BASE + "?adset_id={{adset.id}}&ad_id={{ad.id}}&utm_source=")
    assert fq.has_fb_macros(got)


def test_foreign_value_is_kept_and_not_duplicated():
    got = fq.with_fb_query(BASE + "?adset_id=123")
    assert got.startswith(BASE + "?adset_id=123&utm_source=")
    assert got.count("adset_id=") == 1
    assert not fq.has_fb_macros(got)


def test_empty_segments_are_dropped():
    got = fq.with_fb_query(BASE + "?a=1&&b=2")
    assert got == f"{BASE}?a=1&b=2&{OWNER}"


def test_fragment_stays_at_the_end():
    assert fq.with_fb_query(BASE + "#f") == f"{BASE}?{OWNER}#f"
    assert fq.with_fb_query(BASE + "?a=1#f") == f"{BASE}?a=1&{OWNER}#f"


def test_trailing_question_mark():
    got = fq.with_fb_query(BASE + "?")
    assert got == f"{BASE}?{OWNER}"
    assert "?&" not in got


def test_keys_are_case_sensitive():
    got = fq.with_fb_query(BASE + "?ADSET_ID=1")
    assert got == f"{BASE}?ADSET_ID=1&{OWNER}"


@pytest.mark.parametrize("url", ["https://fb.me/", "https://example.com/x", "https://example.com/x?a=1",
                                 "https://tkr.example.com/a/b", "http://tkr.example.com/a", "", None])
def test_other_links_are_returned_as_they_are(url):
    assert fq.with_fb_query(url) is url


@pytest.mark.parametrize("url", [BASE, BASE + "/", BASE + "?", BASE + "?utm_source=x", BASE + "?adset_id=&ad_id=",
                                 BASE + "?adset_id=123", BASE + "?a=1&&b=2", BASE + "#f", f"{BASE}?{OWNER}"])
def test_idempotent_and_never_percent_encoded(url):
    once = fq.with_fb_query(url)
    assert fq.with_fb_query(once) == once
    assert "%7B" not in once.upper() and "%7D" not in once.upper()


def test_has_fb_macros():
    assert fq.has_fb_macros(f"{BASE}?{OWNER}")
    assert fq.has_fb_macros(BASE + "?ad_id={{ad.id}}&adset_id={{adset.id}}")
    assert not fq.has_fb_macros(BASE + "?adset_id={{adset.id}}")
    assert not fq.has_fb_macros(BASE + "?adset_id={{adset.id}}&ad_id=7")
    assert not fq.has_fb_macros(BASE)
    assert not fq.has_fb_macros(BASE + "#adset_id={{adset.id}}&ad_id={{ad.id}}")
    assert not fq.has_fb_macros(None)
    # review N1: a repeated adset_id / ad_id with another value is not attributed either
    assert not fq.has_fb_macros(f"{BASE}?{OWNER}&ad_id=123")
    assert not fq.has_fb_macros(BASE + "?adset_id=1&adset_id={{adset.id}}&ad_id={{ad.id}}")
    assert fq.has_fb_macros(f"{BASE}?{OWNER}&adset_id={{{{adset.id}}}}")


def test_tracking_url_builds_the_full_link_for_any_domain():
    assert fq.tracking_url("t.example.org", "AbCd1234") == f"https://t.example.org/AbCd1234?{OWNER}"


def test_percent_encoded_macros_are_written_as_plain_braces():
    """Review: a value pasted from Meta with %7B%7B…%7D%7D is the same macro; publish sends plain braces."""
    enc = BASE + "?adset_id=%7B%7Badset.id%7D%7D&ad_id=%7b%7bad.id%7d%7d&utm_source=x%7D"
    got = fq.with_fb_query(enc)
    assert got.startswith(BASE + "?adset_id={{adset.id}}&ad_id={{ad.id}}&utm_source=x%7D&fbclid=")
    assert fq.has_fb_macros(got) and fq.with_fb_query(got) == got
    assert not fq.has_fb_macros(enc)
