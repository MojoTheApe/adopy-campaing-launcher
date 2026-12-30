"""ACL-3160: scripts/acl_hub_bi_push.py — read-only BI read, payload shape, secrets never printed.

BI and the hub are fully mocked; names, aliases and ad sets are made up.
"""
from __future__ import annotations

import datetime as dt
import json
import socket
from decimal import Decimal

import pytest

from scripts import acl_hub_bi_push as bp

PASSWORD = "pw-" + "q" * 24
KEY = "bipush_" + "k" * 30


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, tmp_path):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3160 tests must not reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "acl_config"))
    monkeypatch.setenv("BI_MYSQL_HOST", "bi.example.com")
    monkeypatch.setenv("BI_MYSQL_USER", "reader")
    monkeypatch.setenv("BI_MYSQL_PASSWORD", PASSWORD)
    monkeypatch.setenv("ACL_HUB_URL", "https://tkr.example.com/")
    monkeypatch.setenv("ACL_HUB_BI_PUSH_KEY", KEY)
    monkeypatch.setattr(bp, "_load_cm_map", lambda: dict(CM_MAP))


TOTALS = [
    (dt.date(2026, 12, 8), 1500, Decimal("3"), dt.datetime(2026, 12, 9, 19, 9, 0)),
    (dt.date(2026, 12, 9), 1677, Decimal("4"), dt.datetime(2026, 12, 10, 9, 6, 25)),
]
ROWS = [   # DATE, ACCOUNT_ALIAS, ADSET_NAME, CM_ID, SUM(FTDS)
    (dt.date(2026, 12, 8), "FacebookTst100", "CL_x_1", 7001, Decimal("3")),
    (dt.date(2026, 12, 9), "FacebookTst100", "CL_x_1", Decimal("7001"), Decimal("1")),
    (dt.date(2026, 12, 9), "facebooktst100", "cl_x_1", "7001", Decimal("1")),   # тот же ад-сет в другом регистре, код строкой
    (dt.date(2026, 12, 9), "FacebookTst200", None, None, Decimal("2")),            # без ад-сета и байера → Unknown
]
ACCOUNTS = [   # ACCOUNT_ALIAS, CM_ID, MAX(DATE)
    ("FacebookTst100", 7001, dt.date(2026, 12, 9)),
    ("FacebookTst200", "7002", dt.date(2026, 12, 8)),
    ("FacebookTst200", "7003", dt.date(2026, 12, 9)),   # аккаунт перешёл к другому байеру: берём последний день
    ("FacebookTst300", None, dt.date(2026, 12, 9)),     # байер неизвестен — не шлём
]
# Выдуманная карта кодов: в тестах её подставляет monkeypatch вместо bi_stats.load_cm_map().
CM_MAP = {"7001": "Buyer Uno", "7003": "Buyer Tres", "7999": "Buyer Unused"}
REAL_LOAD_CM_MAP = bp._load_cm_map


class FakeCursor:
    def __init__(self, log, results):
        self.log, self.results = log, results

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append((sql, params))

    def fetchall(self):
        return self.results.pop(0)


class FakeConn:
    def __init__(self, results):
        self.log, self.results, self.closed = [], list(results), False

    def cursor(self):
        return FakeCursor(self.log, self.results)

    def close(self):
        self.closed = True


def fake_connect(conn):
    def connect(cfg):
        # Как настоящий _connect: сессия только на чтение до любых запросов.
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        return conn
    return connect


def run(capsys, argv=(), *, results=(TOTALS, ROWS, ACCOUNTS), status=200, today=dt.date(2026, 12, 10)):
    conn = FakeConn(results)
    sent = []

    def post(url, body, headers):
        sent.append((url, json.loads(body), headers))
        return status, ("" if status == 200 else "bad payload: day 2026-12-09: ftds not an integer 1..1000")

    code = bp.main(list(argv), connect=fake_connect(conn), post=post, today=today)
    out = capsys.readouterr()
    return code, conn, sent, out.out + out.err


def test_window_covers_month_or_a_week():
    assert bp.window(dt.date(2026, 12, 10)) == (dt.date(2026, 12, 1), dt.date(2026, 12, 9))
    assert bp.window(dt.date(2026, 12, 3)) == (dt.date(2026, 11, 25), dt.date(2026, 12, 2))
    assert bp.window(dt.date(2026, 12, 1)) == (dt.date(2026, 11, 1), dt.date(2026, 11, 30))
    assert bp.window(dt.date(2027, 1, 1)) == (dt.date(2026, 12, 1), dt.date(2026, 12, 31))


def test_sql_is_read_only_grouped_and_filtered(capsys):
    code, conn, _, _ = run(capsys)
    assert code == 0
    sqls = [s for s, _ in conn.log]
    assert sqls[0] == "SET SESSION TRANSACTION READ ONLY"
    assert all(s.lstrip().upper().startswith(("SELECT", "SET SESSION TRANSACTION READ ONLY")) for s in sqls)
    assert "GROUP BY `DATE`" in sqls[1]
    assert "`FTDS` > 0" in sqls[2] and "GROUP BY `DATE`, `ACCOUNT_ALIAS`, `ADSET_NAME`, `CM_ID`" in sqls[2]
    assert "GROUP BY `ACCOUNT_ALIAS`, `CM_ID`" in sqls[3] and "MAX(`DATE`)" in sqls[3]
    assert len(sqls) == 4
    assert conn.log[1][1] == ("2026-12-01", "2026-12-09")
    assert conn.closed


def test_payload_shape(capsys):
    code, _, sent, _ = run(capsys)
    assert code == 0
    url, meta, headers = sent[0]
    assert url == "https://tkr.example.com/v1/bi-ftd"
    assert headers["Authorization"] == f"Bearer {KEY}"
    # без своего User-Agent Cloudflare режет запрос (403, код 1010) — хаб его не видит
    assert headers["User-Agent"] == bp.USER_AGENT and "urllib" not in bp.USER_AGENT.lower()
    # первый пуш — байеры: имена (только коды окна) и байер каждого аккаунта на его последний день
    assert meta == {
        "loaded_at": "2026-12-10T09:06:25+02:00", "days": [],
        "accounts": [{"alias": "FacebookTst100", "cm": "7001", "day": "2026-12-09"},
                     {"alias": "FacebookTst200", "cm": "7003", "day": "2026-12-09"}],
        "cms": [{"code": "7001", "name": "Buyer Uno"}, {"code": "7003", "name": "Buyer Tres"}],
    }
    assert sent[1][1] == {
        "loaded_at": "2026-12-10T09:06:25+02:00",
        "days": [
            {"day": "2026-12-08", "rows_total": 1500, "ftd_total": 3,
             "rows": [{"alias": "FacebookTst100", "adset": "CL_x_1", "cm": "7001", "ftds": 3}]},
            {"day": "2026-12-09", "rows_total": 1677, "ftd_total": 4,
             "rows": [{"alias": "FacebookTst100", "adset": "CL_x_1", "cm": "7001", "ftds": 2},
                      {"alias": "FacebookTst200", "adset": "Unknown", "cm": "Unknown", "ftds": 2}]},
        ],
    }
    assert len(sent) == 2
    assert all(set(r) == {"alias", "adset", "cm", "ftds"} for d in sent[1][1]["days"] for r in d["rows"])


def test_a_day_without_ftd_is_still_sent(capsys):
    _, _, sent, _ = run(capsys, results=([(dt.date(2026, 12, 9), 900, 0, "2026-12-10 09:00:00")], [], []))
    assert sent[0][1]["days"] == [{"day": "2026-12-09", "rows_total": 900, "ftd_total": 0, "rows": []}]


def test_dry_run_sends_nothing(capsys):
    code, _, sent, out = run(capsys, ["--dry-run"])
    assert code == 0
    assert sent == []
    assert "2 day(s) 2026-12-08..2026-12-09, 3 FTD row(s), 7 FTD" in out
    assert "nothing sent" in out


@pytest.mark.parametrize("status", [500, 401, 400, 413, 503])
def test_hub_error_exits_1(capsys, status):
    code, _, sent, out = run(capsys, status=status)
    assert code == 1
    assert len(sent) == 1
    assert f"HTTP {status}" in out


def test_bi_failure_exits_1_without_secrets(capsys):
    class Boom(Exception):
        pass

    def connect(cfg):
        raise Boom(2003, f"Can't connect to {cfg['host']} as {cfg['user']} with {cfg['password']}")

    code = bp.main([], connect=connect, post=lambda *a: (200, ""), today=dt.date(2026, 12, 10))
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 1
    assert "Boom 2003" in text
    for secret in (PASSWORD, KEY, "bi.example.com", "reader"):
        assert secret not in text


def test_unreachable_hub_exits_1(capsys, monkeypatch):
    class Opener:
        def open(self, *a, **kw):
            raise bp.urllib.error.URLError(f"no route to tkr.example.com with {KEY}")

    monkeypatch.setattr(bp.urllib.request, "build_opener", lambda *h: Opener())
    conn = FakeConn((TOTALS, ROWS, ACCOUNTS))
    code = bp.main([], connect=fake_connect(conn), today=dt.date(2026, 12, 10))
    out = capsys.readouterr()
    assert code == 1
    assert "hub not reachable (URLError)" in out.err
    assert KEY not in out.out + out.err


def test_no_secret_in_any_output(capsys):
    for argv, status in (((), 200), (("--dry-run",), 200), ((), 500)):
        _, _, _, out = run(capsys, argv, status=status)
        assert PASSWORD not in out and KEY not in out


def test_missing_settings_exit_1(capsys, monkeypatch):
    monkeypatch.delenv("ACL_HUB_BI_PUSH_KEY")
    code, conn, sent, out = run(capsys)
    assert code == 1 and sent == [] and conn.log == []
    assert "ACL_HUB_BI_PUSH_KEY" in out
    # dry run не нуждается в адресе хаба и ключе
    code, _, _, _ = run(capsys, ["--dry-run"])
    assert code == 0


def test_over_the_hub_limit_is_an_error_not_a_clamp(capsys):
    code, _, sent, out = run(capsys, results=(TOTALS, [(dt.date(2026, 12, 9), "FacebookTst100", "CL_x_1", 7001, 1001)], []))
    assert code == 1 and sent == []
    assert "over the hub limit" in out


def test_real_connect_opens_a_read_only_session(monkeypatch):
    import sys
    import types

    conn = FakeConn([])
    seen = {}

    def connect(**kw):
        seen.update(kw)
        return conn

    monkeypatch.setitem(sys.modules, "pymysql", types.SimpleNamespace(connect=connect))
    assert bp._connect(bp._settings()) is conn
    assert conn.log == [("SET SESSION TRANSACTION READ ONLY", None)]
    assert seen["database"] == "BI_Export" and seen["host"] == "bi.example.com"
    assert bp._table_ref(bp._settings()) == "`BI_Export`.`UF.Export`"


def test_hub_rejection_reason_is_printed(capsys):
    code, _, _, out = run(capsys, status=400)
    assert code == 1
    assert "HTTP 400: bad payload: day 2026-12-09: ftds not an integer 1..1000" in out


def test_real_post_reads_the_hub_reason_and_refuses_redirects(monkeypatch):
    import io

    seen = {}

    class Opener:
        def __init__(self, handlers):
            self.handlers = handlers

        def open(self, req, timeout):
            seen["auth"] = req.get_header("Authorization")
            raise bp.urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(b'{"error": "bad payload: more than 3000 rows"}'))

    monkeypatch.setattr(bp.urllib.request, "build_opener", lambda *h: Opener(h))
    assert bp._post("https://tkr.example.com/v1/bi-ftd", b"{}", {"Authorization": "Bearer x"}) == (400, "bad payload: more than 3000 rows")
    handler = bp._NoRedirect()
    req = bp.urllib.request.Request("https://tkr.example.com/v1/bi-ftd", headers={"Authorization": "Bearer x"})
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://other.example.com/") is None


def test_a_day_over_the_one_push_limit_fails_loudly(capsys):
    # 861 строка = 2 + 44 оператора D1 > 45: день не делится между пушами, значит — ошибка, а не обрезка
    many = [(dt.date(2026, 12, 9), "FacebookTst100", f"CL_{i}", 7001, 1) for i in range(861)]
    code, _, sent, out = run(capsys, results=(TOTALS, many, []))
    assert code == 1 and sent == []
    assert "2026-12-09: 861 FTD rows, over the hub limit for one push" in out


def _window38(rows_per_day=60):
    days = [dt.date(2026, 11, 2) + dt.timedelta(days=i) for i in range(38)]
    totals = [(d, 900, Decimal(rows_per_day), dt.datetime(2026, 12, 10, 9, 6, 25)) for d in days]
    rows = [(d, f"FacebookTst{k}", "CL_x_1", None, 1) for d in days for k in range(rows_per_day)]   # без байеров: только пуши дней
    return days, totals, rows


def test_a_38_day_window_goes_as_several_pushes_within_the_d1_free_budget(capsys):
    days, totals, rows = _window38()
    code, _, sent, out = run(capsys, results=(totals, rows, []), today=dt.date(2026, 12, 10))
    assert code == 0
    assert len(sent) > 1
    for _, body, _ in sent:
        stmts = sum(bp.day_statements(d) for d in body["days"])
        assert stmts <= bp.MAX_STMTS < 50, stmts
        assert len(json.dumps(body, ensure_ascii=False).encode("utf-8")) <= bp.MAX_BODY
        assert len(body["days"]) <= bp.MAX_DAYS and sum(len(d["rows"]) for d in body["days"]) <= bp.MAX_ROWS
    sent_days = [d["day"] for _, body, _ in sent for d in body["days"]]
    assert sorted(sent_days) == [d.isoformat() for d in days], "every day exactly once"
    assert sent[0][1]["days"][-1]["day"] == "2026-12-09", "newest days go first"
    assert sum(len(d["rows"]) for _, body, _ in sent for d in body["days"]) == 38 * 60
    assert f"hub accepted {len(sent)} part(s)" in out


def test_a_refused_part_stops_the_push_and_says_what_was_accepted(capsys):
    _, totals, rows = _window38()
    answers = [(200, ""), (503, "storage unavailable, retry")]
    sent = []

    def post(url, body, headers):
        sent.append(json.loads(body))
        return answers.pop(0) if answers else (200, "")

    code = bp.main([], connect=fake_connect(FakeConn((totals, rows, []))), post=post, today=dt.date(2026, 12, 10))
    out = capsys.readouterr()
    assert code == 1
    assert len(sent) == 2, "no part after the refused one"
    n = len(bp.split(bp.build_payload(totals, rows)))   # без аккаунтов: только пуши дней
    first, last = sent[1]["days"][0]["day"], sent[1]["days"][-1]["day"]
    assert f"part 2/{n} ({first}..{last}): hub answered HTTP 503: storage unavailable, retry; 1 of {n} part(s) accepted" in out.err
    assert KEY not in out.out + out.err


def test_push_limits_match_the_hub():
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "deploy" / "acl-hub" / "src" / "bi.js").read_text(encoding="utf-8")

    def const(name):
        m = re.search(rf"const {name} = ([0-9 *]+);", src)
        assert m, name
        return eval(m.group(1), {})  # noqa: S307 — только цифры и *

    assert const("ROWS_PER_INSERT") == bp.ROWS_PER_INSERT
    assert const("ACCOUNTS_PER_INSERT") == bp.ACCOUNTS_PER_INSERT
    assert const("CMS_PER_INSERT") == bp.CMS_PER_INSERT
    assert const("MAX_STMTS") == bp.MAX_STMTS
    assert const("MAX_BODY") == bp.MAX_BODY
    assert const("MAX_ROWS") == bp.MAX_ROWS
    assert const("MAX_DAYS") == bp.MAX_DAYS
    assert "2 + Math.ceil(rows / ROWS_PER_INSERT)" in src
    assert [bp.day_statements({"rows": [0] * n}) for n in (0, 1, 20, 21, 860)] == [2, 3, 3, 4, 45]
    assert "Math.ceil(accounts / ACCOUNTS_PER_INSERT) + Math.ceil(cms / CMS_PER_INSERT)" in src
    assert [bp.meta_statements(a, c) for a, c in ((0, 0), (33, 1), (34, 50), (34, 51))] == [0, 2, 3, 4]


def test_real_connect_closes_the_connection_when_read_only_fails(monkeypatch):
    import sys
    import types

    class RefusingConn(FakeConn):
        def cursor(self):
            class Cur(FakeCursor):
                def execute(self, sql, params=None):
                    raise RuntimeError("read only refused")
            return Cur(self.log, self.results)

    conn = RefusingConn([])
    monkeypatch.setitem(sys.modules, "pymysql", types.SimpleNamespace(connect=lambda **kw: conn))
    with pytest.raises(RuntimeError):
        bp._connect(bp._settings())
    assert conn.closed


def test_names_are_cut_to_200_utf16_units():
    name = "A" * 199 + "😀😀"
    cut = bp._name(name)
    assert len(cut.encode("utf-16-le")) // 2 <= 200
    assert cut == "A" * 199
    assert bp._name("  ") == "Unknown" and bp._name(None) == "Unknown"


def test_bad_port_exits_1_without_traceback(capsys, monkeypatch):
    monkeypatch.setenv("BI_MYSQL_PORT", "abc")
    code, conn, sent, out = run(capsys)
    assert code == 1 and sent == [] and conn.log == []
    assert "BI_MYSQL_PORT is not a number" in out


def test_buyer_names_come_only_from_the_bi_stats_loader(monkeypatch):
    from pathlib import Path

    import src.analysis_agent.bi_stats as bi_stats

    calls = []
    monkeypatch.setattr(bi_stats, "load_cm_map", lambda *a, **kw: calls.append(a) or {"7001": "Buyer Uno"})
    assert REAL_LOAD_CM_MAP() == {"7001": "Buyer Uno"}
    assert calls == [()], "the loader picks the path itself (local map after ACL-3162)"
    src = (Path(__file__).resolve().parents[1] / "scripts" / "acl_hub_bi_push.py").read_text(encoding="utf-8")
    assert "bi_cm_map" not in src, "no own reader of the map file"


def test_names_unreadable_push_goes_without_names(capsys, monkeypatch):
    def boom():
        raise OSError("no map")

    monkeypatch.setattr(bp, "_load_cm_map", boom)
    code, _, sent, out = run(capsys)
    assert code == 0
    assert sent[0][1]["cms"] == [] and len(sent[0][1]["accounts"]) == 2
    assert "buyer names not loaded (OSError); buyers will show as ?" in out


def test_many_accounts_go_as_several_buyer_pushes_within_the_budget(capsys):
    accounts = [(f"FacebookTst{k}", 7001 + k % 3, dt.date(2026, 12, 9)) for k in range(2000)]
    code, _, sent, out = run(capsys, results=(TOTALS, ROWS, accounts))
    assert code == 0
    meta = [b for _, b, _ in sent if not b["days"]]
    assert len(meta) >= 2
    for b in meta:
        assert bp.meta_statements(len(b["accounts"]), len(b["cms"])) <= bp.MAX_STMTS
        assert len(json.dumps(b, ensure_ascii=False).encode("utf-8")) <= bp.MAX_BODY
    assert sorted(a["alias"] for b in meta for a in b["accounts"]) == sorted(f"FacebookTst{k}" for k in range(2000))
    assert sent[-1][1]["days"], "days go after the buyers"
    assert "2000 account(s)" in out
