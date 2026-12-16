"""ACL-3098: веб-шлюз — `127.0.0.1:<gateway_port>` (по умолчанию 9400) за Cloudflare Tunnel.

Каждый запрос, кроме `/health`:
1. JWT Cloudflare Access проверен (`trust.verify_access_jwt`): нет — 401, неверный — 403, нет
   ключей — 503. Заголовкам с почтой не верим.
2. Изменения (POST/PUT/PATCH/DELETE) — только со своего публичного адреса (M6).
3. Роль и ключ сотрудника — у ACL Hub по тому же JWT (`hub_identity`).
4. Свой ребёнок сотрудника (`children`), запрос туда потоком (`proxy`), все входящие `x-acl-*`,
   `cf-*` и cookie сняты, свои `x-acl-gateway`/`x-acl-web-user`/`x-acl-web-role` поставлены.
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import ipaddress
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from src.web_gateway import proxy
from src.web_gateway.children import Children, holder_of
from src.web_gateway.config import GatewayConfig
from src.web_gateway.hub_identity import HubSessions
from src.web_gateway.nodes import NO_NODE_MESSAGE, NodeHealth, NodeMap, RouteError, node_down_message
from src.web_gateway.trust import AccessError, JwksCache, csrf_ok, jwt_from_request, verify_access_jwt

log = logging.getLogger(__name__)

#: ACL-3199 N4: сколько запусков сотрудников идёт разом (остальные ждут в своей очереди).
SPAWN_WORKERS = 4
#: Сколько ждать (без потока) чужого уже идущего запуска того же сотрудника (запуск — до 120 с).
START_WAIT_S = 130.0
ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def secure_headers(response: Response) -> Response:
    """Те же защитные заголовки, что у дешборда (`src/web/app.py::_secure_headers`), для ответов шлюза."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    return response


def _page(status: int, title: str, message: str) -> Response:
    body = (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
            f"<body style='font-family:system-ui,sans-serif;max-width:36em;margin:4em auto'>"
            f"<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p></body></html>")
    return secure_headers(HTMLResponse(body, status_code=status))


TITLES = {401: "Sign in required", 403: "Access denied", 502: "Workspace not reachable",
          503: "Temporarily unavailable", 504: "Workspace did not answer"}
ADMIN_ROLE = "admin"
NOT_CONFIGURED = "The server is not configured yet: the team settings file is missing. Tell the admin."
MOVE_WARNING = "Drafts and history stay on the old server."
NOT_STOPPED_WARNING = ("The old server did not confirm that it stopped the buyer's workspace; "
                       "check that server before the buyer starts work.")
SAVE_FAILED_MESSAGE = "The server could not save which computer you work on. Tell the admin."
#: ACL-3184: a connection to the node failed (it is down). Read/write timeouts are a slow answer, not a dead node.
NODE_DOWN_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)
NODE_CALL_TIMEOUT_S = 10.0


def peer_ip(host: str | None) -> str:
    """Client address normalised (IPv4-mapped IPv6 unwrapped); empty when it is not an IP."""
    try:
        ip = ipaddress.ip_address(str(host or "").strip().strip("[]"))
    except ValueError:
        return ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip)


class PeerGuard:
    """ACL-3184 D6: a node answers only the primary computer(s) (`allowed_peers`), on every path."""

    def __init__(self, app: Any, allowed: tuple[str, ...]) -> None:
        self.app = app
        self.allowed = frozenset(peer_ip(p) for p in allowed) - {""}

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client") or ("", 0)
            if peer_ip(client[0]) not in self.allowed:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                await error(403, "This server only answers the main server.")(scope, receive, send)
                return
        await self.app(scope, receive, send)


NodeCall = Callable[..., "tuple[int, dict[str, Any]]"]


def _default_node_call(method: str, url: str, *, jwt: str, params: dict[str, str] | None = None,
                       body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """Primary → node admin call (`/_node/*`) with the admin's own Access JWT."""
    with httpx.Client(timeout=NODE_CALL_TIMEOUT_S, trust_env=False, follow_redirects=False) as c:
        resp = c.request(method, url, params=params, json=body, headers={"cf-access-jwt-assertion": jwt})
        try:
            data = resp.json()
        except ValueError:
            data = {}
    return resp.status_code, data if isinstance(data, dict) else {}


def error(status: int, message: str) -> Response:
    return _page(status, TITLES.get(status, "Error"), message)


def create_app(cfg: GatewayConfig, *, jwks: JwksCache, hub: HubSessions, children: Children,
               version: str = "", client_factory: Callable[[], httpx.AsyncClient] = proxy.new_client,
               now: Callable[[], float] | None = None, node_map: NodeMap | None = None,
               health: NodeHealth | None = None, coordinator: Any = None,
               node_call: NodeCall = _default_node_call) -> FastAPI:
    state: dict[str, Any] = {}
    #: ACL-3184: routing between nodes only with a nodes.json that lists another computer (primary mode).
    routing = node_map is not None and health is not None and node_map.multi and not cfg.is_node
    #: holder → email of employees seen since start (admin page only; never written to disk).
    seen: dict[str, str] = {}
    spawn_pool = ThreadPoolExecutor(max_workers=SPAWN_WORKERS, thread_name_prefix="acl-spawn")

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        spawn_pool.shutdown(wait=False, cancel_futures=True)
        if state.get("client") is not None:
            await state["client"].aclose()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.spawn_pool = spawn_pool
    app.state.node_health = health if routing else None
    if cfg.is_node:
        app.add_middleware(PeerGuard, allowed=cfg.allowed_peers)

    def client() -> httpx.AsyncClient:
        if state.get("client") is None:
            state["client"] = client_factory()
        return state["client"]

    @app.get("/health", include_in_schema=False)
    async def health_route() -> Response:
        # ACL-3199 N3: координатор мест (свой поток на 9450) умер — шлюз не «зелёный»: дети ждали бы
        # «очередь сервера» вечно, а снаружи всё выглядело бы исправным.
        slots_alive = getattr(app.state, "slots_alive", None)
        if slots_alive is not None and not slots_alive():
            return secure_headers(JSONResponse({"app": "ACL-Web", "ok": False, "version": version,
                                                "error": "slot coordinator is not running"}, status_code=503))
        if cfg.is_node:
            # Only the primary reaches it (PeerGuard): free slots go to it, never to the internet.
            free = coordinator.free_slots() if coordinator is not None else None
            return secure_headers(JSONResponse({"app": "ACL-Web", "ok": True, "mode": "node", "node_id": cfg.node_id,
                                                "version": version, "free_slots": free}))
        return secure_headers(JSONResponse({"app": "ACL-Web", "ok": True, "version": version}))

    async def verified(request: Request, *, csrf: bool = True) -> Any:
        """(token, identity) of a request with a valid Access JWT, or the error page."""
        token = jwt_from_request(request.headers, request.cookies)
        try:
            ident = await asyncio.to_thread(
                verify_access_jwt, token, team_domain=cfg.team_domain, aud=cfg.aud,
                allowed_domains=cfg.allowed_email_domains, jwks=jwks, now=now() if now else None)
        except AccessError as exc:
            return error(exc.status, exc.message)
        if csrf and not csrf_ok(request.method, request.headers, cfg.public_origin):
            return error(403, "Cross-site request blocked")
        return token, ident

    async def admin_only(request: Request, *, csrf: bool = True) -> Any:
        """(token, identity) of a Hub admin, or the error page (401/403/503)."""
        got = await verified(request, csrf=csrf)
        if isinstance(got, Response):
            return got
        token, ident = got
        try:
            hub_ident, _fresh = await asyncio.to_thread(hub.resolve, token, ident.email, ident.exp)
        except AccessError as exc:
            return error(exc.status, exc.message)
        if str(hub_ident.role or "").strip().lower() != ADMIN_ROLE:
            return error(403, "Only an admin can do this.")
        return token, ident

    async def body_of(request: Request) -> tuple[dict[str, Any], bool]:
        """JSON body, or a form from the admin page (then the answer is a redirect back to the page)."""
        kind = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if kind == "application/x-www-form-urlencoded":
            form = await request.form()
            return {k: str(v) for k, v in form.items()}, True
        try:
            data = json.loads(await request.body() or b"{}")
        except ValueError:
            data = None
        return (data if isinstance(data, dict) else {}), False

    if cfg.is_node:
        # ACL-3184 D6/B5: calls of the primary's admin API. Peer (PeerGuard) + valid JWT + Hub role admin;
        # no browser Origin on a server-made call, so no CSRF check here (everything else keeps it).
        @app.get("/_node/holder-status", include_in_schema=False)
        async def node_holder_status(request: Request) -> Response:
            got = await admin_only(request, csrf=False)
            if isinstance(got, Response):
                return got
            holder = request.query_params.get("holder", "")
            if coordinator is None:
                return secure_headers(JSONResponse({"busy": False, "running": 0, "waiting": 0, "kept": 0}))
            return secure_headers(JSONResponse(await asyncio.to_thread(coordinator.holder_busy, holder)))

        @app.post("/_node/stop-child", include_in_schema=False)
        async def node_stop_child(request: Request) -> Response:
            got = await admin_only(request, csrf=False)
            if isinstance(got, Response):
                return got
            data, _ = await body_of(request)
            stopped = await asyncio.to_thread(children.stop_holder, str(data.get("holder") or ""))
            return secure_headers(JSONResponse({"stopped": stopped}))

    if routing:
        _admin_routes(app, cfg, node_map, health, children, coordinator, node_call, admin_only, body_of, seen)

    @app.api_route("/{path:path}", methods=ALL_METHODS, include_in_schema=False)
    async def gateway(request: Request, path: str) -> Response:
        got = await verified(request)
        if isinstance(got, Response):
            return got
        token, ident = got
        if not routing and not cfg.shared_env.is_file():
            # ACL-3098 B3: без общих настроек команды ребёнку не на чем работать.
            return error(503, NOT_CONFIGURED)
        try:
            hub_ident, fresh = await asyncio.to_thread(hub.resolve, token, ident.email, ident.exp)
        except AccessError as exc:
            return error(exc.status, exc.message)
        if routing:
            # ACL-3184: after the Hub accepted the employee (M8): their node; a new one is pinned now.
            holder = holder_of(ident.email)
            seen[holder] = ident.email
            try:
                node = await asyncio.to_thread(node_map.route, holder, health)
            except RouteError as exc:
                return error(exc.status, exc.message)
            except OSError:
                log.exception("Could not save the node of employee %s", holder)
                return error(503, SAVE_FAILED_MESSAGE)
            except Exception:
                log.exception("Could not route employee %s to a node", holder)
                return error(503, NO_NODE_MESSAGE)
            if not node.local:
                # The node checks its own team settings file; this computer's file is not needed for them.
                return await to_node(request, node, token)
            if not cfg.shared_env.is_file():
                return error(503, NOT_CONFIGURED)
        try:
            running = children.get(ident.email)
            # Этого сотрудника уже запускают: ждём без потока, а не занимаем рабочих пула под его замком.
            waited = 0.0
            while running is not None and running.lock.locked() and waited < START_WAIT_S:
                await asyncio.sleep(0.2)
                waited += 0.2
            if running is not None and running.lock.locked():
                return error(503, "Your workspace is still starting, reload the page in a moment.")
            if running is not None and running.alive() and running.ready:
                child = await asyncio.to_thread(children.ensure, ident.email, hub_ident.key, fresh)
            else:
                # ACL-3199 N4: запуск (до 120 с) — в своём ограниченном пуле: после рестарта шлюза
                # массовые запуски не забивают общий пул, и запросы к живым детям и проверки JWT не ждут.
                child = await asyncio.get_running_loop().run_in_executor(
                    spawn_pool, children.ensure, ident.email, hub_ident.key, fresh)
        except AccessError as exc:
            return error(exc.status, exc.message)
        proxy_proc = child.proc
        try:
            response = await proxy.forward(client(), request, port=child.port, secret=child.secret,
                                           email=ident.email, role=hub_ident.role)
            await asyncio.to_thread(children.mark_reachable, ident.email, expected_proc=proxy_proc)
            return response
        except httpx.TransportError as exc:
            log.warning("Workspace proxy failed: %s", type(exc).__name__)
            # В потоке: замок ребёнка может держать его запуск (до 120 с) — цикл событий не ждёт.
            # Только отказ соединения: таймауты пула и ответа — общий клиент шлюза или долгий запрос,
            # по ним чужой исправный процесс перезапускать нельзя.
            await asyncio.to_thread(children.mark_unreachable, ident.email,
                                    connect_failed=isinstance(exc, httpx.ConnectError), expected_proc=proxy_proc)
            return error(502, "Your workspace is not reachable right now, reload the page in a moment.")

    async def to_node(request: Request, node: Any, token: str) -> Response:
        # Down = 503 for this node's employees only. Nothing is moved, re-pinned or started anywhere.
        if not health.is_up(node.id):
            return error(503, node_down_message(node.label))
        try:
            return await proxy.forward_to_node(client(), request, base_url=node.url, jwt=token)
        except NODE_DOWN_ERRORS as exc:
            log.warning("Node %s is not reachable: %s", node.id, type(exc).__name__)
            health.mark_down(node.id)
            return error(503, node_down_message(node.label))
        except httpx.TimeoutException as exc:
            log.warning("Node %s did not answer in time: %s", node.id, type(exc).__name__)
            return error(504, "Your workspace server did not answer in time, reload the page in a moment.")
        except httpx.TransportError as exc:
            log.warning("Node %s proxy failed: %s", node.id, type(exc).__name__)
            return error(502, "Your workspace server is not reachable right now, reload the page in a moment.")

    return app


def _admin_routes(app: FastAPI, cfg: GatewayConfig, node_map: NodeMap, health: NodeHealth, children: Any,
                  coordinator: Any, node_call: NodeCall, admin_only: Any, body_of: Any,
                  seen: dict[str, str]) -> None:
    """ACL-3184 D8: the admin's node list, move and enable (primary gateway; Hub role admin; CSRF on changes)."""

    def listing() -> dict[str, Any]:
        pins = node_map.assignments()
        out = []
        for node in node_map.nodes():
            info = health.info(node.id)
            holders = sorted(h for h, nid in pins.items() if nid == node.id)
            out.append({"id": node.id, "label": node.label, "enabled": node.enabled, "local": node.local,
                        "up": info["up"], "version": info["version"] if not node.local else None,
                        "free_slots": info["free_slots"], "pinned": len(holders),
                        "holders": [{"holder": h, **({"email": seen[h]} if h in seen else {})} for h in holders]})
        return {"nodes": out, "policy": node_map.policy, "last_poll": health.last_poll}

    def answer(status: int, data: dict[str, Any], form: bool) -> Response:
        if form:
            return secure_headers(Response(status_code=303, headers={"location": "/_gateway/admin/nodes/page"}))
        return secure_headers(JSONResponse(data, status_code=status))

    def busy_on(node: Any, holder: str, token: str) -> tuple[bool, str]:
        """(busy, reason). A source that cannot be asked counts as busy: we cannot check that the buyer is idle."""
        if node.local:
            if coordinator is None:
                return False, ""
            state = coordinator.holder_busy(holder)
            return bool(state.get("busy")), "The buyer has a running job or an open profile on that server."
        if not health.is_up(node.id):
            return True, "That server is down: cannot check that the buyer is idle."
        try:
            status, data = node_call("GET", node.url + "/_node/holder-status", jwt=token, params={"holder": holder})
        except Exception as exc:
            log.warning("Node %s holder check failed: %s", node.id, type(exc).__name__)
            return True, "That server did not answer: cannot check that the buyer is idle."
        if status != 200 or not isinstance(data.get("busy"), bool):
            return True, "That server did not answer: cannot check that the buyer is idle."
        return data["busy"], "The buyer has a running job or an open profile on that server."

    def stop_on(node: Any, holder: str, token: str) -> bool:
        """True when the old computer confirmed (stopped, or nothing was running)."""
        try:
            if node.local:
                children.stop_holder(holder)
                return True
            status, _ = node_call("POST", node.url + "/_node/stop-child", jwt=token, body={"holder": holder})
            if status == 200:
                return True
            log.error("Node %s did not stop the moved buyer's workspace (HTTP %s)", node.id, status)
        except Exception:
            log.exception("Could not stop the moved buyer's workspace on node %s", node.id)
        return False

    def move(email: str, to: str, token: str) -> tuple[int, dict[str, Any]]:
        email = email.strip().lower()
        if "@" not in email:
            return 400, {"error": "Give the buyer's email."}
        target = node_map.node(to)
        if target is None:
            return 404, {"error": "Unknown server."}
        holder = holder_of(email)
        source_id = node_map.assignment(holder)
        if source_id == target.id:
            return 200, {"moved": False, "node": target.id}
        if not target.enabled or not health.is_up(target.id):
            return 400, {"error": "That server is disabled or down."}
        # While the move runs, no request of this buyer is routed (it waits on a 503 "being moved"), so
        # nothing can start a job or a workspace on the old computer between the idle check and the stop.
        if not node_map.begin_move(holder):
            return 409, {"error": "This buyer is already being moved."}
        try:
            source = node_map.node(source_id) if source_id else None
            if source is not None:
                busy, why = busy_on(source, holder, token)
                if busy:
                    return 409, {"error": why}
            if not node_map.assign_if(holder, source_id, target.id):
                return 409, {"error": "The buyer's server changed meanwhile. Try again."}
            log.info("Admin moved employee %s from %s to %s", holder, source_id, target.id)
            stopped = stop_on(source, holder, token) if source is not None else True
        finally:
            node_map.end_move(holder)
        seen.setdefault(holder, email)
        out = {"moved": True, "node": target.id, "warning": MOVE_WARNING, "stopped": stopped}
        if not stopped:
            out["warning"] = f"{MOVE_WARNING} {NOT_STOPPED_WARNING}"
        return 200, out

    @app.get("/_gateway/admin/nodes", include_in_schema=False)
    async def admin_nodes(request: Request) -> Response:
        got = await admin_only(request)
        if isinstance(got, Response):
            return got
        return secure_headers(JSONResponse(await asyncio.to_thread(listing)))

    @app.post("/_gateway/admin/nodes/move", include_in_schema=False)
    async def admin_move(request: Request) -> Response:
        got = await admin_only(request)
        if isinstance(got, Response):
            return got
        data, form = await body_of(request)
        status, out = await asyncio.to_thread(move, str(data.get("email") or ""), str(data.get("to") or ""), got[0])
        # A move whose old workspace was not confirmed stopped is shown, not hidden behind a redirect.
        return answer(status, out, form and status == 200 and out.get("stopped", True))

    @app.post("/_gateway/admin/nodes/enable", include_in_schema=False)
    async def admin_enable(request: Request) -> Response:
        got = await admin_only(request)
        if isinstance(got, Response):
            return got
        data, form = await body_of(request)
        raw = data.get("enabled")
        enabled = raw if isinstance(raw, bool) else str(raw).strip().lower() in ("1", "true", "on", "yes")
        node_id = str(data.get("node_id") or "")
        if not await asyncio.to_thread(node_map.set_enabled, node_id, enabled):
            return answer(404, {"error": "Unknown server."}, False)
        log.info("Admin set node %s enabled=%s", node_id, enabled)
        return answer(200, {"node_id": node_id, "enabled": enabled}, form)

    @app.get("/_gateway/admin/nodes/page", include_in_schema=False)
    async def admin_page(request: Request) -> Response:
        got = await admin_only(request)
        if isinstance(got, Response):
            return got
        return secure_headers(HTMLResponse(_admin_html(await asyncio.to_thread(listing))))


def _admin_html(data: dict[str, Any]) -> str:
    esc = html.escape
    rows = []
    options = "".join(f"<option value='{esc(n['id'])}'>{esc(n['label'])}</option>" for n in data["nodes"])
    for n in data["nodes"]:
        people = ", ".join(esc(h.get("email") or h["holder"]) for h in n["holders"]) or "-"
        toggle = "0" if n["enabled"] else "1"
        rows.append(
            f"<tr><td>{esc(n['label'])}</td><td>{'up' if n['up'] else 'DOWN'}</td>"
            f"<td>{'yes' if n['enabled'] else 'no'}</td><td>{esc(str(n['free_slots']))}</td>"
            f"<td>{esc(str(n['version'] or ''))}</td><td>{n['pinned']}</td><td>{people}</td>"
            f"<td><form method='post' action='/_gateway/admin/nodes/enable'>"
            f"<input type='hidden' name='node_id' value='{esc(n['id'])}'>"
            f"<input type='hidden' name='enabled' value='{toggle}'>"
            f"<button>{'Disable for new buyers' if n['enabled'] else 'Enable'}</button></form></td></tr>")
    return ("<!doctype html><html><head><meta charset='utf-8'><title>Workspace servers</title></head>"
            "<body style='font-family:system-ui,sans-serif;margin:2em'><h1>Workspace servers</h1>"
            "<table border='1' cellpadding='6' style='border-collapse:collapse'><tr><th>Server</th><th>State</th>"
            "<th>New buyers</th><th>Free slots</th><th>Version</th><th>Buyers</th><th>Who</th><th></th></tr>"
            + "".join(rows) + "</table><h2>Move a buyer</h2>"
            "<p>The buyer must be idle. " + esc(MOVE_WARNING) + "</p>"
            "<form method='post' action='/_gateway/admin/nodes/move'><input name='email' type='email' "
            "placeholder='buyer email' required> to <select name='to'>" + options + "</select> "
            "<button>Move</button></form></body></html>")
