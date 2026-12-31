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
import hashlib
import html
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from src.web_gateway import proxy
from src.web_gateway.children import Children
from src.web_gateway.config import GatewayConfig
from src.web_gateway.hub_identity import HubSessions
from src.web_gateway.trust import LEEWAY_S, AccessError, JwksCache, csrf_ok, jwt_from_request, verify_access_jwt

log = logging.getLogger(__name__)

#: ACL-3199 N4: сколько запусков сотрудников идёт разом (остальные ждут в своей очереди).
SPAWN_WORKERS = 4
#: Сколько ждать (без потока) чужого уже идущего запуска того же сотрудника (запуск — до 120 с).
START_WAIT_S = 130.0
#: ACL-3431: the page posts here; Cloudflare then clears its cookie and ends the Access session.
LOGOUT_PATH = "/web-logout"
ACCESS_LOGOUT = "/cdn-cgi/access/logout"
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


def signed_out() -> Response:
    """The browser still sends a sign-in it has ended: Cloudflare has not cleared it yet."""
    return secure_headers(HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Signed out</title></head>"
        "<body style='font-family:system-ui,sans-serif;max-width:36em;margin:4em auto'><h1>Signed out</h1>"
        f"<p><a href='{ACCESS_LOGOUT}'>Finish signing out</a>, then open the site again to sign in.</p></body></html>",
        status_code=401))


TITLES = {401: "Sign in required", 403: "Access denied", 502: "Workspace not reachable",
          503: "Temporarily unavailable"}


def error(status: int, message: str) -> Response:
    return _page(status, TITLES.get(status, "Error"), message)


def create_app(cfg: GatewayConfig, *, jwks: JwksCache, hub: HubSessions, children: Children,
               version: str = "", client_factory: Callable[[], httpx.AsyncClient] = proxy.new_client,
               now: Callable[[], float] | None = None) -> FastAPI:
    state: dict[str, Any] = {}
    spawn_pool = ThreadPoolExecutor(max_workers=SPAWN_WORKERS, thread_name_prefix="acl-spawn")

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        spawn_pool.shutdown(wait=False, cancel_futures=True)
        if state.get("client") is not None:
            await state["client"].aclose()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.spawn_pool = spawn_pool

    def client() -> httpx.AsyncClient:
        if state.get("client") is None:
            state["client"] = client_factory()
        return state["client"]

    @app.get("/health", include_in_schema=False)
    async def health() -> Response:
        # ACL-3199 N3: координатор мест (свой поток на 9450) умер — шлюз не «зелёный»: дети ждали бы
        # «очередь сервера» вечно, а снаружи всё выглядело бы исправным.
        slots_alive = getattr(app.state, "slots_alive", None)
        if slots_alive is not None and not slots_alive():
            return secure_headers(JSONResponse({"app": "ACL-Web", "ok": False, "version": version,
                                                "error": "slot coordinator is not running"}, status_code=503))
        return secure_headers(JSONResponse({"app": "ACL-Web", "ok": True, "version": version}))

    ended: dict[bytes, float] = {}      # ACL-3431: sign-ins ended by Log out (hash → expiry), never the token itself

    def clock() -> float:
        return now() if now else time.time()

    def verify(token: str):
        return verify_access_jwt(token, team_domain=cfg.team_domain, aud=cfg.aud,
                                 allowed_domains=cfg.allowed_email_domains, jwks=jwks, now=now() if now else None)

    @app.post(LOGOUT_PATH, include_in_schema=False)
    async def logout(request: Request) -> Response:
        """End this browser's sign-in only. The workspace, its builds and other browsers keep running."""
        if not csrf_ok(request.method, request.headers, cfg.public_origin):
            return error(403, "Cross-site request blocked")
        token = jwt_from_request(request.headers, request.cookies)
        try:
            ident = await asyncio.to_thread(verify, token)
        except AccessError:
            pass                        # nothing valid to end here; Cloudflare still clears its cookie
        else:
            for key in [k for k, exp in ended.items() if exp < clock()]:
                del ended[key]
            ended[hashlib.sha256(token.encode()).digest()] = ident.exp + LEEWAY_S
        response = secure_headers(RedirectResponse(ACCESS_LOGOUT, status_code=303))
        response.headers["Clear-Site-Data"] = '"cache"'     # not "storage": unsaved drafts live there
        return response

    @app.api_route("/{path:path}", methods=ALL_METHODS, include_in_schema=False)
    async def gateway(request: Request, path: str) -> Response:
        token = jwt_from_request(request.headers, request.cookies)
        try:
            ident = await asyncio.to_thread(verify, token)
        except AccessError as exc:
            return error(exc.status, exc.message)
        if hashlib.sha256(token.encode()).digest() in ended:
            return signed_out()
        if not csrf_ok(request.method, request.headers, cfg.public_origin):
            return error(403, "Cross-site request blocked")
        if not cfg.shared_env.is_file():
            # ACL-3098 B3: без общих настроек команды ребёнку не на чем работать.
            return error(503, "The server is not configured yet: the team settings file is missing. "
                              "Tell the admin.")
        try:
            hub_ident, fresh = await asyncio.to_thread(hub.resolve, token, ident.email, ident.exp)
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
        request.state.access_exp = ident.exp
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

    return app
