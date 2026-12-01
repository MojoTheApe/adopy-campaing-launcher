"""ACL-2782: the stored-page state is one compact line in the header, not a big red box."""
import re
import time

from src.web import report_store
from src.web.report_store import StoredPage, decorate

HEADER = (
    '<html><body><header class="page-header"><div class="head-meta"><dl class="brand-meta">'
    '<div><dt>Last updated:</dt><dd id="acl-built-at">x</dd></div>'
    '<div><dt>Version:</dt><dd id="acl-version">v1</dd></div>'
    '</dl></div></header><h1>Report</h1></body></html>'
)
OLD_PAGE = "<html><body><h1>old build</h1></body></html>"
SLOTS = {
    "accounts": [{"account": "ACC_ONE", "state": "running"}, {"account": "ACC_TWO", "state": "waiting_slot"}],
    "running": [{"job_id": "a", "profile": "p", "kept": False}, {"job_id": "b", "profile": "q", "kept": True}],
}


def note(html):
    return re.search(r'<span id="acl-stored-note">(.*?)</span>', html, re.S).group(1)


def stored(age_s, reasons=()):
    return StoredPage(HEADER, time.time() - age_s, list(reasons))


def test_deferred_line_has_age_counts_and_names():
    out = decorate(stored(720, ["source"]), deferred=True, slots=SLOTS)
    text = note(out)
    assert "Saved 12 min ago" in text
    assert "waiting for 2 publishes (ACC_ONE, ACC_TWO)" in text and "profile window" not in text
    assert "updates by itself" in text


def test_deferred_without_publishes_is_neutral():
    text = note(decorate(stored(60), deferred=True, slots={"accounts": [], "running": [{"kept": True}]}))
    assert "rebuild is waiting for the computer" in text and "memory" not in text and "profile window" not in text


def test_singular_forms():
    slots = {"accounts": [{"account": "ONLY"}], "running": []}
    assert "waiting for 1 publish (ONLY)" in note(decorate(stored(60), deferred=True, slots=slots))


def test_many_names_are_cut():
    slots = {"accounts": [{"account": f"A{i}"} for i in range(5)], "running": []}
    text = note(decorate(stored(60), deferred=True, slots=slots))
    assert "5 publishes (A0, A1, A2 +2)" in text


def test_outdated_line_has_short_reason():
    text = note(decorate(stored(7200, ["code", "settings"])))
    assert "Saved 2 h ago" in text and "dashboard has been updated" in text and "rebuilding" in text


def test_cached_line():
    text = note(decorate(stored(300)))
    assert text.startswith("Saved 5 min ago") and "refreshing" in text


def test_error_line_is_red_and_stops_polling():
    out = decorate(stored(300, ["source"]), error="BI is down")
    assert 'data-state="error"' in out and 'data-polling="0"' in out
    assert "refresh failed: BI is down" in note(out) and "#b91c1c" in out


def test_no_big_box_no_red_frame():
    for kwargs in ({}, {"deferred": True, "slots": SLOTS}, {"error": "boom"}):
        out = decorate(stored(7200, ["code", "source"]), **kwargs)
        assert "OUTDATED" not in out and "Do not rely" not in out
        assert "acl-stored-frame" not in out and "inset 0 0 0 4px" not in out
        assert "position:fixed" not in out.split('id="acl-stored-bar"')[1].split(">")[0]
        assert "left:1rem;bottom:1rem" not in out


def test_line_sits_in_the_header_status_line():
    out = decorate(stored(300))
    meta = out[out.index('class="brand-meta"'):out.index("</dl>")]
    assert 'id="acl-stored-bar"' in meta
    assert 'id="acl-stored-connections"' in meta  # Connections stays reachable
    assert out.index("<script>") > out.index("</dl>")  # the script runs after the line exists


def test_old_page_without_header_gets_small_fixed_chip_at_top():
    out = decorate(StoredPage(OLD_PAGE, time.time() - 300, ["source"]))
    style = out.split('id="acl-stored-bar"')[1].split(">")[0]
    assert "position:fixed" in style and "top:6px" in style and "bottom" not in style
    assert out.index("acl-stored-bar") < out.index("old build")
    assert 'id="acl-stored-connections"' in out
    assert note(out).startswith("Saved 5 min ago")


def test_names_are_escaped():
    slots = {"accounts": [{"account": "<i>x</i>"}], "running": []}
    out = decorate(stored(60), deferred=True, slots=slots)
    assert "<i>x</i>" not in out and "&lt;i&gt;x&lt;/i&gt;" in out


def test_page_text_is_untouched():
    out = decorate(stored(300))
    assert "<h1>Report</h1>" in out and out.endswith("</body></html>")
