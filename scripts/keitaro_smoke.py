"""Один живой прогон Keitaro: оффер + кампания + поток на аккаунте Doc533 (бренд TEST в имени).

  python scripts\\keitaro_smoke.py                       создать (посадочная по умолчанию)
  python scripts\\keitaro_smoke.py URL                   создать с другой посадочной
  python scripts\\keitaro_smoke.py --delete OFFER CAMP   удалить созданное

Ключи KEITARO_API_URL / KEITARO_API_KEY берутся из машинного .env.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

from config import paths  # noqa: E402

for line in Path(paths.get_machine_env_path()).read_text(encoding="utf-8").splitlines():
    if line.startswith(("KEITARO_API_URL=", "KEITARO_API_KEY=")):
        k, v = line.split("=", 1)
        os.environ[k] = v.strip()

from src.keitaro import client as kt  # noqa: E402

REQUESTER = "1106"  # Evgeni, Wolves, JS_Latam
DEFAULT_LANDING = "https://gridmarblereport.com/bcp_2_es_lp_rga"  # результат Limited_QA b92c3431

if len(sys.argv) >= 4 and sys.argv[1] == "--delete":
    if int(sys.argv[3]):  # 0 = кампании нет, убрать только оффер
        kt.remove("campaigns", int(sys.argv[3]))
    kt.remove("offers", int(sys.argv[2]))
    print("deleted offer", sys.argv[2], "and campaign", sys.argv[3])
    sys.exit(0)

if len(sys.argv) >= 4 and sys.argv[1] == "--show":
    offer = kt._call("GET", f"/offers/{int(sys.argv[2])}")
    camp = kt._call("GET", f"/campaigns/{int(sys.argv[3])}")
    streams = kt._call("GET", f"/campaigns/{int(sys.argv[3])}/streams") or []
    print("OFFER   ", {k: offer.get(k) for k in ("id", "name", "group_id", "affiliate_network_id", "state")})
    print("  url   ", offer.get("action_payload"))
    print("CAMPAIGN", {k: camp.get(k) for k in ("id", "name", "alias", "type", "group_id", "domain_id",
                                               "traffic_source_id", "state")})
    print("  params", camp.get("parameters"))
    for s in streams:
        print("STREAM  ", {k: s.get(k) for k in ("id", "name", "type", "schema", "state", "weight")},
              "offers:", [(o.get("offer_id"), o.get("share"), o.get("state")) for o in s.get("offers") or []])
    sys.exit(0)

if len(sys.argv) >= 3 and sys.argv[1] == "--probe":
    oid = int(sys.argv[2])
    tries = [("GET", f"/offers/{oid}", None),
             ("PUT", f"/offers/{oid}", {"name": f"zz-test-removed-{oid}", "state": "deleted"}),
             ("POST", f"/offers/{oid}/delete", None), ("GET", f"/offers/{oid}", None)]
    for method, path, body in tries:
        try:
            data = kt._call(method, path, body=body)
            keys = ("id", "name", "state") if isinstance(data, dict) else ()
            print("OK  ", method, path, {k: data.get(k) for k in keys} if keys else "")
            if method != "GET":
                break
        except kt.KeitaroError as exc:
            print("FAIL", method, path, str(exc)[:90].replace("\n", " "))
    sys.exit(0)

if len(sys.argv) >= 2 and sys.argv[1] == "--find":
    want = kt.offer_name(REQUESTER, "LATAM", "Doc533", "ES", "TEST", "EC")
    found = [o for o in kt._call("GET", "/offers", params={"limit": 1000}) or [] if o.get("name") == want]
    for o in found:
        print("offer", o["id"], "-", o["name"])
    print(f"Удалить: python scripts\\keitaro_smoke.py --delete {found[0]['id']} 0" if found else "Не найден.")
    sys.exit(0)

landing = sys.argv[1] if len(sys.argv) >= 2 else DEFAULT_LANDING
domains = kt.list_tracking_domains(REQUESTER)
if not domains:
    sys.exit("No active tracking domains in this manager's group.")
name = kt.offer_name(REQUESTER, "LATAM", "Doc533", "ES", "TEST", "EC")
print("landing:", landing)
print("domain: ", domains[0])
print("name:   ", name)
out = kt.create_tracking_link(REQUESTER, "LATAM", name, landing, "Doc533", domains[0]["id"])
print(json.dumps(out, indent=2))
print(f"\nУдалить: python scripts\\keitaro_smoke.py --delete {out['offer_id']} {out['campaign_id']}")
