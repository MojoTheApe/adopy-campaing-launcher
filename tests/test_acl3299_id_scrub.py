# -*- coding: utf-8 -*-
"""ACL-3299: targeted scrub rules for ids glued to words and for short account numbers in context.

Every number here is made up. Each id form is hidden through `run_telemetry.scrub` and through Sentry's
`before_send` (message, breadcrumb, extra); each allowed id stays exactly as it was.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import acl_sentry  # noqa: E402
from src.fb_ads_rpa import run_telemetry as rt  # noqa: E402

# (text, numbers that must disappear, pieces that must be in the result)
HIDDEN = [
    # R1 (review N1): double-encoded `act=` and `act_`.
    ("next%3Dx%253Fact%253D1234567%2526y", ("1234567",), ("act%253D<hidden>",)),
    ("next%3D%252Fact%255F2345678%252F", ("2345678",), ()),
    # R2 (FU1): a known id word glued with `_` to the number, short or long.
    ("page_123456789012345 pixel_2345678 business_3456789012345", ("123456789012345", "2345678", "3456789012345"),
     ("page_<hidden>", "pixel_<hidden>", "business_<hidden>")),
    ("ad_account_id_4567890 adaccount_5678901 account_id_6789012", ("4567890", "5678901", "6789012"),
     ("ad_account_id_<hidden>",)),
    ("campaign_7890123 adset_8901234 ad_set_9012345 creative_1234321 ad_2345432 Page_Id_3456543",
     ("7890123", "8901234", "9012345", "1234321", "2345432", "3456543"), ()),
    # R3: an id key with a 6–9 digit value, bare, quoted, JSON and percent-encoded.
    ("account_id=1234567 ad_account_id: 23456789", ("1234567", "23456789"), ("account_id=<hidden>",)),
    ('{"ad_account_id": "345678901", \'page_id\': \'4567890\'}', ("345678901", "4567890"), ('"ad_account_id": "<hidden>"',)),
    ("pixel_id%3D5678901 campaign_id%253D6789012 adset_id = 7890123 creativeid=8901234 business_id:901234567",
     ("5678901", "6789012", "7890123", "8901234", "901234567"), ()),
    # Six digits is already an account number; the key may be upper case.
    ("page_id=123456 PAGE_ID=7654321", ("123456", "7654321"), ("page_id=<hidden>", "PAGE_ID=<hidden>")),
    # Encoded and escaped JSON, lists, plural keys (review of the first round).
    ("ad_account_id%22%3A%221234567 %7B%22page_id%22%3A2345678", ("1234567", "2345678"), ()),
    ('{\\"account_id\\":\\"3456789\\"}', ("3456789",), ()),
    ("account_id=4567890,5678901 account_ids=6789012, 7890123", ("4567890", "5678901", "6789012", "7890123"), ()),
    # R4 (FU2): the word "account" right before a 6–9 digit number.
    ("Account 1234567 is blocked; ad account 23456789 too", ("1234567", "23456789"), ("Account <hidden>",)),
    ("Ad account ID: 345678901, account number 4567890, account no. 5678901, account #6789012",
     ("345678901", "4567890", "5678901", "6789012"), ()),
    ("q=account%201234567&r=account+2345678 account id=3456789", ("1234567", "2345678", "3456789"), ()),
]

KEPT = [
    "r11111111111111",                      # report id (test_report_delivery_review)
    "550e8400e29b41d4a716446655440000",     # dash-less event id
    "111111_2222222222_3333333333_n",       # picture file name
    "camp_0_adset_1_pixel camp_12_ad_3_creative_type",  # form keys with small indexes
    "account 2 of 5, accounts: 3, 7 accounts 1234567 rows",  # counts, plural, not an account number
    "page 1234567 and pixel fired",         # prose without an id key or glue
    "campaign_12345 adset_99",              # short indexes under 6 digits
    "xpage_1234567 myaccount_id=1234567",   # a longer word is not the id key
    "xaccount 1234567",                     # nor is a longer word ending in "account"
    "page_id=12345 campaign_id: 99",        # values under 6 digits are indexes, not ids
    "account: 120000 ms timeout, campaign_id=250000 bytes",  # a number with a unit is a measurement
    "campaign_20261213 adset_20261231_v2",  # a date stamp in a name, not an id
]


@pytest.mark.parametrize("text, hidden, kept", HIDDEN)
def test_scrub_hides_each_targeted_id_form(text, hidden, kept):
    out = rt.scrub(text)
    for number in hidden:
        assert number not in out, (number, out)
    for piece in kept:
        assert piece in out, (piece, out)


@pytest.mark.parametrize("text", KEPT)
def test_scrub_keeps_allowed_ids_and_ordinary_numbers(text):
    assert rt.scrub(text) == text


@pytest.mark.parametrize("text, hidden, kept", HIDDEN)
def test_before_send_hides_each_targeted_id_form_everywhere(text, hidden, kept):
    event = acl_sentry._before_send({
        "message": f"step failed: {text}",
        "breadcrumbs": {"values": [{"category": "log", "message": text}]},
        "extra": {"page_context": {"note": text}},
    }, {})
    blob = json.dumps(event, ensure_ascii=False)
    for number in hidden:
        assert number not in blob, (number, blob)


@pytest.mark.parametrize("text", KEPT)
def test_before_send_keeps_allowed_ids(text):
    event = acl_sentry._before_send({"message": text, "extra": {"note": text}}, {})
    assert event["message"] == text and event["extra"]["note"] == text, event


def test_a_long_run_of_spaces_after_account_is_scrubbed_in_linear_time():
    import time

    text = "account" + " " * 100_000 + "x"
    started = time.perf_counter()
    assert rt.scrub(text) == text
    assert time.perf_counter() - started < 2.0
