"""ACL-3098: HTTP-вход машинного координатора мест (`127.0.0.1:<slot_port>`, по умолчанию 9450).

Туннель ведёт только на порт шлюза, поэтому сюда из интернета не попасть; сервер слушает
только loopback. Каждый запрос несёт `x-acl-slot-token` — случайное значение одного запуска шлюза,
которое дети получают в env и сразу убирают оттуда. Запрос с JWT Cloudflare Access (то есть
пришедший снаружи через какой-то прокси) отвергается даже с верным токеном.
"""
from __future__ import annotations

import hmac
import ipaddress
import logging
import threading
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.web_gateway.slots import SlotCoordinator

log = logging.getLogger(__name__)

TOKEN_HEADER = "x-acl-slot-token"
TICK_S = 5.0
#: ACL-3173 D8: how often expired buyer holds are tidied up (correctness never waits for this).
HOLD_SWEEP_S = 60.0


def check_loopback_host(host: str) -> None:
    """Только loopback: 127.0.0.0/8, ::1 или localhost. Иначе ValueError."""
    raw = str(host or "").strip().strip("[]")
    if raw.lower() == "localhost":
        return
    try:
        if ipaddress.ip_address(raw).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError(f"refusing to bind {host!r}: only a loopback address is allowed")


def _forbidden(why: str) -> JSONResponse:
    return JSONResponse({"error": why}, status_code=403)


def create_slots_app(coordinator: SlotCoordinator, token: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    expected = str(token or "").encode("utf-8")

    @app.middleware("http")
    async def slot_token_guard(request: Request, call_next):
        if request.headers.get("cf-access-jwt-assertion") is not None:
            return _forbidden("not reachable from outside")
        got = (request.headers.get(TOKEN_HEADER) or "").encode("utf-8")
        if not expected or not hmac.compare_digest(got, expected):
            return _forbidden("slot token required")
        return await call_next(request)

    async def body(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    @app.post("/slots/acquire")
    async def acquire(request: Request):
        b = await body(request)
        ans = coordinator.acquire(holder=str(b.get("holder") or ""), job_id=str(b.get("job_id") or ""),
                                  profile_id=str(b.get("profile_id") or ""), account=str(b.get("account") or ""))
        if ans.get("reason") == "bad_request":
            return JSONResponse(ans, status_code=400)
        return JSONResponse(ans, status_code=200 if ans.get("granted") else 202)

    @app.post("/slots/heartbeat")
    async def heartbeat(request: Request):
        return coordinator.heartbeat(str((await body(request)).get("lease_id") or ""))

    @app.post("/slots/release")
    async def release(request: Request):
        b = await body(request)
        return coordinator.release(str(b.get("lease_id") or ""), str(b.get("job_id") or ""))

    @app.post("/slots/warm")
    async def warm(request: Request):
        b = await body(request)
        return coordinator.warm(str(b.get("lease_id") or ""), kind=str(b.get("kind") or ""),
                                held=bool(b.get("held")))

    @app.post("/slots/touch")
    async def touch(request: Request):
        return coordinator.touch(str((await body(request)).get("lease_id") or ""))

    @app.post("/slots/reattach")
    async def reattach(request: Request):
        b = await body(request)
        ans = coordinator.reattach(lease_id=str(b.get("lease_id") or ""), holder=str(b.get("holder") or ""),
                                   job_id=str(b.get("job_id") or ""), profile_id=str(b.get("profile_id") or ""),
                                   account=str(b.get("account") or ""), state=str(b.get("state") or "running"),
                                   kind=str(b.get("kind") or ""), held=bool(b.get("held")))
        # N1: отказ позднему возврату — ответ по делу (200 с `refused`), а не ошибка запроса.
        # ACL-3173 B3: "gone" is an answer too (200), so the child forgets the lease instead of retrying.
        return JSONResponse(ans, status_code=200 if ans.get("ok") or ans.get("refused") or ans.get("gone")
                            else 400)

    @app.post("/slots/drop-profile")
    async def drop_profile(request: Request):
        b = await body(request)
        pid = str(b.get("profile_id") or "")
        if not pid:
            return JSONResponse({"error": "profile_id required"}, status_code=400)
        return coordinator.drop_profile(pid, str(b.get("reason") or "taken"))

    @app.post("/slots/profile")
    async def profile_status(request: Request):
        # ACL-3173 m3: the child has only a POST client.
        pid = str((await body(request)).get("profile_id") or "")
        if not pid:
            return JSONResponse({"error": "profile_id required"}, status_code=400)
        return coordinator.profile_status(pid)

    @app.get("/slots")
    async def status():
        return coordinator.snapshot()

    return app


def start_hold_sweeper(stop: threading.Event, every_s: float = HOLD_SWEEP_S, *,
                       sweep: Any = None) -> threading.Thread:
    """ACL-3173 D8: every `every_s`, audit expired buyer holds under their lease without releasing them.

    Only the gateway sweeps; children never do. An error in one round is logged and the next one runs.
    """
    if sweep is None:
        from src.web import buyer_holds

        sweep = buyer_holds.sweep

    def run() -> None:
        while not stop.wait(every_s):
            try:
                for hold in sweep() or ():
                    log.info("A buyer hold expired (account %s)", getattr(hold, "account", "?"))
            except Exception:
                log.exception("buyer hold sweep failed")

    th = threading.Thread(target=run, name="acl-hold-sweep", daemon=True)
    th.start()
    return th


def start_ticker(coordinator: SlotCoordinator, stop: threading.Event, tick_s: float = TICK_S) -> threading.Thread:
    """Раз в `tick_s`: просрочки, остывание тёплых окон и выдача ждущим."""
    def run() -> None:
        while not stop.wait(tick_s):
            try:
                coordinator.tick()
            except Exception:
                log.exception("slot coordinator tick failed")

    th = threading.Thread(target=run, name="acl-slot-tick", daemon=True)
    th.start()
    return th
