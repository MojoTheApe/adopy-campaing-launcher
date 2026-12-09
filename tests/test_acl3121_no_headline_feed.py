"""ACL-3121: a Website ad with several primary texts and no headline is not blocked, offline.

Several texts with a Stories / Reels file (two files), or in an ad set with several ads (one file with both
labels), and no headline used to be an ERROR in Check plan, a plan problem in `creator` and a write-policy
refusal. Now the ad goes as the labelled feed with exactly one empty headline carrying both labels - the shape
Ads Manager itself sent for an ad without a headline (ACL-2584 HAR) - and the only note is the grey
`texts_stories_first`. Instant Form keeps its warning. Graph is the fake Meta of ACL-1761; no network.
"""
from __future__ import annotations

import copy
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creative_recovery as rec  # noqa: E402
from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.fb_api import write_policy as wp  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft, _run  # noqa: E402
from tests.test_acl2528_form_several_texts import _node_matrix  # noqa: E402
from tests.test_acl2611_texts_vertical import _mp4s, instant, run_instant  # noqa: E402


@pytest.fixture(autouse=True)
def _offline(tmp_path, monkeypatch):
    """No network and no DNS; config in a temp folder (never %LOCALAPPDATA%\\ACL)."""
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "acl-config"))

    def _blocked(*_a, **_k):
        raise AssertionError("network is blocked in ACL-3121 tests")

    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)


T_MAIN, T_VERT = wp.instant_labels("titles")


def _labels(item):
    return [x["name"] for x in item.get("adlabels", [])]


def _objs(meta, kind):
    return [o for o in meta.objects.values() if o["_kind"] == kind]


def _params(cre):
    return {k: v for k, v in cre.items() if k in (
        "name", "object_story_spec", "asset_feed_spec", "degrees_of_freedom_spec", "contextual_multi_ads", "adlabels")}


def _feed_creatives(meta):
    return [c for c in _objs(meta, "creative") if "asset_feed_spec" in c]


def owner_case(tmp_path, *, typed=False, placements=None):
    """The owner's shape: Ad 1 and Ad 2 one text each; Ad 3 four primary texts, main video + 9:16 video.

    No headline anywhere in the ad set.
    """
    d = _draft(tmp_path, video=True, ads=3)
    for ad in d.ad_sets[0].ads:
        ad.ad_title = ""
    three = d.ad_sets[0].ads[2]
    _mp4s(tmp_path, three)
    bodies = [f"Body {i}" for i in range(2, 6)]
    if typed:
        three.typed_texts = {"name": "Typed", "bodies": bodies, "headlines": [], "descriptions": []}
        three.copy_name = ""
        three.ad_body, three.ad_link_description = bodies[0], ""
    else:
        three.ad_body = bodies[0]
        three.text_variants = [{"name": f"T{i}", "body": b, "headline": "", "description": ""}
                               for i, b in enumerate(bodies[1:], 3)]
    if placements is not None:
        d.ad_sets[0].placements = placements
    return d


def multi_ad_case(tmp_path, *, placements=None):
    """One file, a set of three ads, Ad 1 with three primary texts, no headline in the set."""
    d = _draft(tmp_path, ads=3)
    for ad in d.ad_sets[0].ads:
        ad.ad_title = ""
    one = d.ad_sets[0].ads[0]
    one.text_variants = [{"name": f"T{i}", "body": f"Body variant {i}", "headline": "", "description": ""}
                         for i in (2, 3)]
    if placements is not None:
        d.ad_sets[0].placements = placements
    return d


ADVANTAGE = {"mode": "advantage_plus"}
BOTH_GROUPS = {"mode": "manual", "facebook_positions": ["feed", "story"], "instagram_positions": ["stream", "story"]}


def _assert_no_headline_feed(fs, n_bodies):
    assert fs["optimization_type"] == "PLACEMENT"
    assert fs["titles"] == [{"text": "", "adlabels": [{"name": T_MAIN}, {"name": T_VERT}]}]
    b_main, b_vert = wp.instant_labels("bodies")
    assert [_labels(x) for x in fs["bodies"]] == [[b_main, b_vert]] + [[b_main]] * (n_bodies - 1)
    assert all(x["text"].strip() for x in fs["bodies"])
    assert "descriptions" not in fs or all(x["text"].strip() for x in fs["descriptions"])
    main, vert = fs["asset_customization_rules"]
    assert main["customization_spec"] == {}  # the catch-all Meta requires (2490266 without it)
    assert vert["customization_spec"], "the Stories / Reels rule is never empty"
    assert main["title_label"] == {"name": T_MAIN} and vert["title_label"] == {"name": T_VERT}


# ───────────────────────── Task 1: write policy + page helper ─────────────────────────

def _owner_creative(tmp_path):
    meta = FakeMeta()
    meta.next_id = 100000
    out, _ = _run(meta, owner_case(tmp_path))
    assert out.error == "", out.error
    feed, = _feed_creatives(meta)
    return _params(feed)


def _multi_ad_creative(tmp_path):
    meta = FakeMeta()
    out, _ = _run(meta, multi_ad_case(tmp_path))
    assert out.error == "", out.error
    feed, = _feed_creatives(meta)
    return _params(feed)


SHAPES = {"two_files": _owner_creative, "one_file": _multi_ad_creative}


def _with(cre, key, value):
    bad = copy.deepcopy(cre)
    if value is None:
        bad["asset_feed_spec"].pop(key)
    else:
        bad["asset_feed_spec"][key] = value
    return bad


def _bad_variants(cre):
    fs = cre["asset_feed_spec"]
    lab = [{"name": T_MAIN}, {"name": T_VERT}]
    body0 = fs["bodies"][0]
    return {
        "whitespace_headline": _with(cre, "titles", [{"text": " ", "adlabels": lab}]),
        "second_empty_headline": _with(cre, "titles", [{"text": "", "adlabels": lab},
                                                       {"text": "", "adlabels": [{"name": T_MAIN}]}]),
        "empty_and_real_headline": _with(cre, "titles", [{"text": "", "adlabels": lab},
                                                         {"text": "Head", "adlabels": [{"name": T_MAIN}]}]),
        "empty_headline_without_labels": _with(cre, "titles", [{"text": ""}]),
        "empty_headline_main_label_only": _with(cre, "titles", [{"text": "", "adlabels": [{"name": T_MAIN}]}]),
        "empty_list": _with(cre, "titles", []),
        "no_titles": _with(cre, "titles", None),
        "empty_body": _with(cre, "bodies", [{**body0, "text": ""}] + fs["bodies"][1:]),
        "empty_description": _with(cre, "descriptions",
                                   [{"text": "", "adlabels": [{"name": n} for n in wp.instant_labels("descriptions")]}]),
    }


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_labelled_website_feed_accepts_one_empty_headline_with_both_labels(tmp_path, shape):
    cre = SHAPES[shape](tmp_path)
    assert cre["asset_feed_spec"]["titles"] == [{"text": "", "adlabels": [{"name": T_MAIN}, {"name": T_VERT}]}]
    assert wp.check(ACT, "POST", f"/{ACT}/adcreatives", cre) == "adcreatives"


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_labelled_website_feed_refuses_whitespace_or_second_empty_headline(tmp_path, shape):
    bad = _bad_variants(SHAPES[shape](tmp_path))
    for name in ("whitespace_headline", "second_empty_headline", "empty_and_real_headline",
                 "empty_headline_without_labels", "empty_headline_main_label_only", "empty_list"):
        with pytest.raises(wp.WriteRefused):
            wp.check(ACT, "POST", f"/{ACT}/adcreatives", bad[name])


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_labelled_website_feed_refuses_empty_body_or_description(tmp_path, shape):
    bad = _bad_variants(SHAPES[shape](tmp_path))
    for name in ("empty_body", "empty_description"):
        with pytest.raises(wp.WriteRefused, match="non-empty texts"):
            wp.check(ACT, "POST", f"/{ACT}/adcreatives", bad[name])


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_labelled_website_feed_without_titles_key_is_still_refused(tmp_path, shape):
    bad = _bad_variants(SHAPES[shape](tmp_path))["no_titles"]
    with pytest.raises(wp.WriteRefused) as e:
        wp.check(ACT, "POST", f"/{ACT}/adcreatives", bad)
    assert "not verified yet" not in str(e.value)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_page_helper_agrees_with_python_on_the_lone_empty_headline(tmp_path, shape):
    cre = SHAPES[shape](tmp_path)
    rows = [(f"acl3121_{shape}_ok", cre, False, True, "")]
    rows += [(f"acl3121_{shape}_{name}", params, False, False, "") for name, params in _bad_variants(cre).items()]
    for _name, params, _on_ad, allowed, _edge in rows:  # Python side of the matrix
        if allowed:
            wp.check(ACT, "POST", f"/{ACT}/adcreatives", params)
        else:
            with pytest.raises(wp.WriteRefused):
                wp.check(ACT, "POST", f"/{ACT}/adcreatives", params)
    out = _node_matrix(rows)
    for name, _params, _on_ad, allowed, _edge in rows:
        got = out[name]
        if allowed:
            assert got.get("body") == {"id": "5"}, (name, got)
        else:
            assert got.get("error") == "write_refused", (name, got)


# ───────────────────────── Task 2: plan and payload ─────────────────────────

@pytest.mark.parametrize("typed", [False, True], ids=["library", "typed"])
@pytest.mark.parametrize("placements", [None, BOTH_GROUPS], ids=["default", "manual_both_groups"])
def test_vertical_multi_text_no_headline_website_plans_and_builds_labelled_feed(tmp_path, typed, placements):
    draft = owner_case(tmp_path, typed=typed, placements=placements)
    plan = cr.plan_from_draft(draft)  # no PlanError
    ad3 = plan.ad_sets[0].ads[2]
    assert ad3.multi_text and ad3.vertical_path and ad3.titles == []
    meta = FakeMeta()
    meta.next_id = 100000
    out, _ = _run(meta, owner_case(tmp_path, typed=typed, placements=placements))
    assert out.error == "", out.error
    assert out.readback["ok"], out.mismatches
    assert len(_objs(meta, "ad")) == 3
    feed, = _feed_creatives(meta)
    fs = feed["asset_feed_spec"]
    _assert_no_headline_feed(fs, 4)
    assert [_labels(x) for x in fs["videos"]] == [[wp.instant_labels("videos")[0]], [wp.instant_labels("videos")[1]]]
    assert wp.check(ACT, "POST", f"/{ACT}/adcreatives", _params(feed)) == "adcreatives"


@pytest.mark.parametrize("placements", [None, ADVANTAGE, BOTH_GROUPS], ids=["none", "advantage", "manual_both"])
def test_multi_ad_set_multi_text_no_headline_website_plans_and_builds_labelled_feed(tmp_path, placements):
    plan = cr.plan_from_draft(multi_ad_case(tmp_path, placements=placements))
    assert plan.ad_sets[0].ads[0].one_file_labelled
    meta = FakeMeta()
    out, _ = _run(meta, multi_ad_case(tmp_path, placements=placements))
    assert out.error == "", out.error
    assert out.readback["ok"], out.mismatches
    feed, = _feed_creatives(meta)
    fs = feed["asset_feed_spec"]
    _assert_no_headline_feed(fs, 3)
    assert len(fs["images"]) == 1 and _labels(fs["images"][0]) == list(wp.instant_labels("images"))
    assert wp.check(ACT, "POST", f"/{ACT}/adcreatives", _params(feed)) == "adcreatives"


def test_one_group_placements_still_send_first_texts_without_a_feed(tmp_path):
    """FM7: one-group manual placements keep the ACL-3080 fallback (never an empty Stories / Reels rule)."""
    feed_only = {"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": ["stream"]}
    meta = FakeMeta()
    out, _ = _run(meta, multi_ad_case(tmp_path, placements=feed_only))
    assert out.error == "", out.error
    assert not _feed_creatives(meta)
    assert any("only Feed or only Stories / Reels placements" in w for w in out.warnings), out.warnings


CASES = {"two_files": owner_case, "one_file": multi_ad_case}


@pytest.mark.parametrize("shape", sorted(CASES))
def test_a_rerun_reuses_the_no_headline_creative(tmp_path, shape):
    """FM6: the readback and reuse treat the lone empty headline as equal; Publish again creates nothing."""
    meta = FakeMeta()
    meta.next_id = 100000
    first, _ = _run(meta, CASES[shape](tmp_path))
    assert first.error == "" and first.readback["ok"], first.mismatches
    n_posts = len(meta.posts)
    second, client = _run(meta, CASES[shape](tmp_path))
    assert second.error == "" and second.created == {}
    assert len(meta.posts) == n_posts and client.writes == 0


@pytest.mark.parametrize("shape", sorted(CASES))
@pytest.mark.parametrize("read_back", ["blank", "missing"])
def test_meta_reading_the_empty_headline_back_differently_still_matches(tmp_path, read_back, shape):
    """FM6 extra: Meta may read the lone "" back as " " (ACL-2290) or drop `titles`; that is not a mismatch."""
    meta = FakeMeta()
    meta.next_id = 100000
    out, _ = _run(meta, CASES[shape](tmp_path))
    assert out.error == ""
    feed, = _feed_creatives(meta)
    if read_back == "blank":
        feed["asset_feed_spec"]["titles"] = [{"text": " ", "adlabels": [{"name": T_MAIN}, {"name": T_VERT}]}]
    else:
        feed["asset_feed_spec"].pop("titles")
    again, _ = _run(meta, CASES[shape](tmp_path))
    assert again.error == "", again.error
    assert again.readback["ok"], again.mismatches
    assert len(_feed_creatives(meta)) == 1, "no duplicate creative"


def test_creative_recovery_matches_the_no_headline_creative_as_meta_returns_it(tmp_path):
    """An unknown-result creative write is reconciled with the row Meta returns (no second creative)."""
    meta = FakeMeta()
    meta.next_id = 100000
    out, _ = _run(meta, owner_case(tmp_path))
    assert out.error == ""
    feed, = _feed_creatives(meta)
    row = meta._out(feed)
    assert rec.matches(ACT, _params(feed), row)
    assert rec.complete(_params(feed), row)


# ───────────────────────── Task 3: Check plan (Python == page) ─────────────────────────

def _client_owner_case():
    return {"objective": "leads", "link": "https://example.invalid/l?utm_source=x", "country": "US", "budget": 20,
            "ad_sets": [{"name": "S", "destination": "website", "age_min": 25, "age_max": 55,
                         "ads": [{"name": "A1", "file": "a.mp4", "bodies": ["a"], "body": "a", "headline": "",
                                  "cta": "LEARN_MORE"},
                                 {"name": "A2", "file": "b.mp4", "bodies": ["b"], "body": "b", "headline": "",
                                  "cta": "LEARN_MORE"},
                                 {"name": "A3", "file": "c.mp4", "vertical_file": "c_story.mp4",
                                  "bodies": ["c1", "c2", "c3", "c4"], "body": "c1", "headline": "", "headlines": [],
                                  "cta": "LEARN_MORE"}]}]}


def _by_rule(inp):
    return {v["rule"]: v for v in pf.evaluate_client(inp)}


def test_owner_case_4_texts_stories_no_headline_is_not_blocked():
    from tests.test_acl1819_preflight import _harness
    inp = _client_owner_case()
    got = _by_rule(inp)
    assert got["feed_texts"]["status"] == pf.OK
    assert got["texts_stories_first"]["status"] == pf.WARNING and 3 in got["texts_stories_first"]["ads"]
    assert not [v for v in got.values() if v["status"] == pf.ERROR], [v for v in got.values() if v["status"] == pf.ERROR]
    assert _harness("--evaluate", {"x": inp})["x"] == pf.evaluate_client(inp)


def test_multi_ad_no_headline_is_not_blocked():
    from tests.test_acl1819_preflight import _harness
    inp = {"destination": "website", "objective": "leads", "link": "https://example.invalid/l?utm_source=x",
           "country": "US", "budget": 20, "age_min": 25, "age_max": 55,
           "ads": [{"name": "A1", "file": "a.png", "bodies": ["a", "b", "c"], "headlines": [], "body": "a",
                    "headline": "", "cta": "LEARN_MORE"},
                   {"name": "A2", "file": "a.png", "bodies": ["d"], "body": "d", "headline": "", "cta": "LEARN_MORE"},
                   {"name": "A3", "file": "a.png", "bodies": ["e"], "body": "e", "headline": "", "cta": "LEARN_MORE"}]}
    got = _by_rule(inp)
    assert got["feed_texts"]["status"] == pf.OK
    assert not [v for v in got.values() if v["status"] == pf.ERROR]
    assert _harness("--evaluate", {"x": inp})["x"] == pf.evaluate_client(inp)


def test_instant_form_no_headline_warning_unchanged():
    from tests.test_acl1819_preflight import _harness
    inp = {"destination": "instant_form", "objective": "leads", "link": "https://example.invalid/l?a=1",
           "country": "US", "budget": 10, "age_min": 18, "age_max": 65,
           "ads": [{"name": "A", "file": "a.png", "vertical_file": "v.png", "body": "a", "bodies": ["a", "b"],
                    "headline": "", "headlines": [], "cta": "LEARN_MORE", "form_id": "7"}]}
    verdict = _by_rule(inp)["feed_texts"]
    assert verdict["status"] == pf.WARNING and verdict["ads"] == [1]
    assert _harness("--evaluate", {"x": inp})["x"] == pf.evaluate_client(inp)


def test_feed_texts_can_never_be_red():
    rule = next(r for r in pf.RULES if r["id"] == "feed_texts")
    assert rule["severity"] == pf.WARNING
    assert "not verified yet" not in rule["hint"] and "blocked" not in rule["hint"]
    assert "Instant Form" in rule["label"]
    assert pf.JSON_PATH.read_text(encoding="utf-8") == pf.export_json()


def test_instant_form_several_texts_no_headline_still_publishes_with_the_lone_empty_title(tmp_path):
    d = instant(tmp_path, extra=1)
    ad = d.ad_sets[0].ads[0]
    ad.ad_title = ""
    ad.text_variants = [{"name": "T2", "body": "Body 2", "headline": "", "description": ""}]
    meta, out = run_instant(d)
    assert out.error == "", out.error
    fs = next(o for o in meta.objects.values() if o["_kind"] == "creative")["asset_feed_spec"]
    assert [x["text"] for x in fs["titles"]] == [""]


# ───────────────────────── Task 4: Meta's own words for that ad in the Publish result ─────────────────────────

META_TITLE = "Invalid headline settings"
META_MSG = "The ad needs a headline for the selected placements."


def _refusal(code=100, sub=1885999, **over):
    err = {"message": "Invalid parameter", "type": "OAuthException", "code": code, "error_subcode": sub,
           "is_transient": False, "error_user_title": META_TITLE, "error_user_msg": META_MSG}
    err.update(over)
    return {"status": 400, "body": {"error": err}}


class RefusingMeta(FakeMeta):
    """Meta refuses the labelled-feed creative (Ad 3 of the owner case) with a definite code-100 answer."""

    def __init__(self, reply=None):
        super().__init__()
        self.next_id = 100000
        self.reply = reply or _refusal()
        self.feed_posts = 0

    def write(self, path, params, files=None, filename="", **kw):
        if path.endswith("/adcreatives") and "asset_feed_spec" in params:
            wp.check(ACT, "POST", path, params, files)  # the policy accepts it; Meta is the one refusing
            self.feed_posts += 1
            return self.reply
        return super().write(path, params, files=files, filename=filename, **kw)


def test_meta_refusal_of_the_no_headline_creative_shows_meta_text_for_that_ad(tmp_path):
    from src.web import publish_api
    meta = RefusingMeta()
    out, _ = _run(meta, owner_case(tmp_path))
    assert out.error and out.stop_kind == "graph_error"
    line = out.failure.line()
    assert line.startswith("Ad 3: Meta: "), line
    assert META_MSG.rstrip(".") in line and META_TITLE in line
    assert meta.feed_posts == 1, "a definite refusal is never re-sent with another shape"
    res = publish_api.result_dict(out)
    assert META_MSG.rstrip(".") in res["error"] and "Ad 3" in res["error"]
    assert res["failure"]["key"] == "meta_ad_refusal" and META_MSG.rstrip(".") in res["failure"]["line"]
    problem, = out.problems
    assert problem["title"].startswith("Ad 3: Meta: ") and META_MSG.rstrip(".") in problem["title"]


def test_catalog_known_code_at_creative_stage_still_shows_meta_text():
    from src.fb_api import error_catalog as cat
    from src.fb_api import graph as g
    from src.fb_api import plain_errors as pe
    from tests.test_acl2814_definite_refusal import _client
    assert cat.explain(100, 1885999, "").known  # the catalog knows code 100 ...
    c = _client(_refusal())
    with pytest.raises(g.GraphError) as caught:
        c.post(f"/{ACT}/adcreatives", {"name": "x"})
    for what, n in (("ad 3: creative", "3"), ("ad 12", "12")):
        caught.value.stage = pe.stage_of(what)
        f = pe.classify(caught.value, kind="graph_error")
        assert f.key == "meta_ad_refusal" and f.short == f"Ad {n}: Meta: {META_TITLE} — {META_MSG.rstrip('.')}"
        assert f.next_step == cat.explain(100, 1885999, "").action_en  # ... and its advice stays the next step
        assert f.details.get("raw")
    assert "meta_ad_refusal" not in __import__("src.fb_api.stop_reason", fromlist=["x"]).OVERRIDABLE


def test_only_title_or_only_message_is_shown_alone():
    from src.fb_api import graph as g
    from src.fb_api import plain_errors as pe
    from tests.test_acl2814_definite_refusal import _client
    for over, want in (({"error_user_msg": ""}, META_TITLE), ({"error_user_title": ""}, META_MSG.rstrip(".")),
                       ({"error_user_msg": META_TITLE}, META_TITLE)):
        c = _client(_refusal(**over))
        with pytest.raises(g.GraphError) as caught:
            c.post(f"/{ACT}/adcreatives", {"name": "x"})
        caught.value.stage = pe.stage_of("ad 3: creative")
        assert pe.classify(caught.value).short == f"Ad 3: Meta: {want}"


def test_other_stops_keep_their_lines():
    """FM4: an ad-set stop, a transient answer, an upload refusal and the pixel line are unchanged."""
    from src.fb_api import graph as g
    from src.fb_api import plain_errors as pe
    from tests.test_acl2814_definite_refusal import _client
    c = _client(_refusal())
    with pytest.raises(g.GraphError) as caught:
        c.post(f"/{ACT}/adsets", {"name": "x"})
    exc = caught.value
    for what in ("ad set 'S'", "campaign", "ad 3: image upload"):
        exc.stage = pe.stage_of(what)
        assert pe.classify(exc).key == "catalog", what
    exc.stage = pe.stage_of("ad 3: creative")
    exc.details["is_transient"] = True
    assert pe.classify(exc).key == "catalog"
    exc.details["is_transient"] = False
    pixel = _client(_refusal(sub=1784033))
    with pytest.raises(g.GraphError) as caught:
        pixel.post(f"/{ACT}/ads", {"name": "x"})
    caught.value.stage = pe.stage_of("ad 3")
    line = pe.classify(caught.value, ctx={"pixel": "222"}).line()
    assert line.startswith("Meta: pixel 222 is no longer available"), line


def _creative_refusal(**over):
    from src.fb_api import graph as g
    from tests.test_acl2814_definite_refusal import _client
    c = _client(_refusal(**over))
    with pytest.raises((g.GraphError, g.GraphStop)) as caught:
        c.post(f"/{ACT}/adcreatives", {"name": "x"})
    from src.fb_api import plain_errors as pe
    caught.value.stage = pe.stage_of("ad 3: creative")
    return caught.value


def test_mapped_codes_keep_their_own_key_at_the_creative_stage():
    """A Meta code with its own class (policy 368, targeting_merged) wins over the new ad line."""
    from src.fb_api import plain_errors as pe
    assert pe.classify(_creative_refusal(code=368, sub=1)).key == "policy_block"
    assert pe.classify(_creative_refusal(sub=1870226)).key == "targeting_merged"


def test_meta_words_are_scrubbed_in_the_ad_line():
    from src.fb_api import plain_errors as pe
    token = "EAAB" + "x" * 40
    f = pe.classify(_creative_refusal(error_user_msg=f"see https://example.invalid/x?access_token={token}"))
    assert f.key == "meta_ad_refusal" and token not in f.short and token not in f.line()


def test_a_refusal_without_is_transient_keeps_the_catalog_line():
    """Meta did not say the refusal is definite: no Meta words are promoted, the catalog line stays."""
    from src.fb_api import plain_errors as pe
    exc = _creative_refusal()
    exc.details.pop("is_transient", None)
    assert pe.classify(exc).key == "catalog"


def test_a_class_named_by_metas_text_keeps_its_line_at_the_creative_stage():
    """FM4: an unknown code whose text names an account-level class keeps that class, not the ad line."""
    from src.fb_api import plain_errors as pe
    exc = _creative_refusal(code=3999, sub=999999, message="The ad account is not active")
    assert pe.classify(exc).key == "account_blocked"
    assert pe.classify(_creative_refusal(code=3999, sub=999999)).key == "meta_ad_refusal"
