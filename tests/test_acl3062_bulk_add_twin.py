"""ACL-3062: bulk add of a workbook name whose Multilogin-named row exists — found, not added; ready reads that row."""
from __future__ import annotations

import csv

from tests.test_acl3012_local_bulk_add import buyer  # noqa: F401 — the buyer machine in a temp folder
from tests.test_acl3031_bulk_add_ready import A1, _add, _ready, fakes  # noqa: F401


def _rows():
    from src.web import app as app_mod

    with open(app_mod.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _put_kld_row():
    from src.web import app as app_mod

    path = app_mod.get_ad_account_map_path()
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write("KLD_BFM_901,,,A,f-901,p-901\n")


def test_bulk_add_rule_equal_name_is_found_not_added(fakes):
    _put_kld_row()
    before = len(_rows())
    _add("FacebookMKTOBFM901, PE")
    assert len(_rows()) == before, "the workbook name is the KLD row, no second row"
    d = _ready("FacebookMKTOBFM901")
    assert d["profile"]["state"] == "ok" and d["ad_account"]["state"] == "ok", d
    rows = {r["account_name"]: r for r in _rows()}
    assert "FacebookMKTOBFM901" not in rows
    assert rows["KLD_BFM_901"]["ad_account_id"] == A1, "the ad account was written to the KLD row"
    assert d["readiness"]["act"] == A1
