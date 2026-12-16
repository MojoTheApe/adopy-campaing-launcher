"""ACL-3098: потоковый прокси шлюз → ребёнок (любой метод, запрос и ответ потоком).

Тело запроса не буферизуется (загрузка креатива), ответ отдаётся по мере прихода (NDJSON
прогресса, StreamingResponse отчётов). Веб-сокетов в дешборде нет. Повторов нет: POST,
нажатый дважды, дойдёт до ребёнка ровно дважды, а не больше.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import StreamingResponse

from src.web_gateway.trust import MUTATING, forward_headers

#: Долгие маршруты дешборда (сборка отчёта, публикация) отвечают минутами.
TIMEOUT = httpx.Timeout(connect=5.0, read=900.0, write=900.0, pool=10.0)
RESPONSE_DROP = frozenset({"connection", "keep-alive", "transfer-encoding", "proxy-connection", "te",
                           "trailer", "upgrade"})


def new_client() -> httpx.AsyncClient:
    # trust_env=False: прокси системы и переменные окружения к loopback-ребёнку не применяются.
    return httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, follow_redirects=False)


def child_headers(request: Request, *, port: int, secret: str, email: str, role: str) -> list[tuple[str, str]]:
    headers = forward_headers(request.headers.items())
    headers += [("host", f"127.0.0.1:{port}"), ("x-acl-gateway", secret),
                ("x-acl-web-user", email), ("x-acl-web-role", role)]
    if request.method.upper() in MUTATING:
        headers.append(("origin", f"http://127.0.0.1:{port}"))
    return headers


def _local_location(value: str, port: int) -> str:
    """`Location` ребёнка на loopback становится путём на публичном адресе."""
    parts = urlsplit(value)
    if parts.netloc and parts.hostname in ("127.0.0.1", "localhost") and parts.port == port:
        return parts.path + (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")
    return value


def child_path(request: Request) -> str:
    """ACL-3199 N5: путь как пришёл (`raw_path`), не декодированный: `%3F`, `%23`, `%2F` внутри сегмента
    доходят до ребёнка, а не режут путь. Без `raw_path` — заново закодированный `url.path`."""
    raw = request.scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("latin-1")
        if text.startswith("/") and not any(ch in text for ch in "?# \r\n"):
            return text
    return quote(request.url.path, safe="/:@!$&'()*+,;=-._~")


async def _stream(client: httpx.AsyncClient, request: Request, url: str, headers: list[tuple[str, str]],
                  location: Any = None) -> StreamingResponse:
    method = request.method.upper()
    body: Any = request.stream() if method not in ("GET", "HEAD", "OPTIONS") else None
    upstream = client.build_request(method, url, headers=headers, content=body)
    resp = await client.send(upstream, stream=True)
    out_headers = []
    for name, value in resp.headers.multi_items():
        low = name.lower()
        if low in RESPONSE_DROP:
            continue
        if low == "location" and location is not None:
            value = location(value)
        out_headers.append((low, value))
    out = StreamingResponse(resp.aiter_raw(), status_code=resp.status_code, background=BackgroundTask(resp.aclose))
    out.raw_headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in out_headers]
    return out


def _target(base: str, request: Request) -> str:
    query = request.url.query
    return f"{base}{child_path(request)}" + (f"?{query}" if query else "")


async def forward(client: httpx.AsyncClient, request: Request, *, port: int, secret: str, email: str,
                  role: str) -> StreamingResponse:
    """Переслать запрос ребёнку. httpx.TransportError — наверх (шлюз ответит 502)."""
    return await _stream(client, request, _target(f"http://127.0.0.1:{port}", request),
                         child_headers(request, port=port, secret=secret, email=email, role=role),
                         location=lambda value: _local_location(value, port))


def node_headers(request: Request, *, host: str, jwt: str) -> list[tuple[str, str]]:
    """ACL-3184 D5: заголовки для узла. Всё, чем снаружи можно выдать себя за другого, снято
    (`x-acl-*`, `cf-*`, cookie, `x-forwarded-*`); узел верит только JWT Access, который сам проверит.
    Origin и Sec-Fetch-Site браузера сохраняются: узел делает ту же проверку CSRF."""
    headers = forward_headers(request.headers.items())
    headers += [("host", host), ("cf-access-jwt-assertion", jwt)]
    origin = request.headers.get("origin")
    if origin:
        headers.append(("origin", origin))
    return headers


async def forward_to_node(client: httpx.AsyncClient, request: Request, *, base_url: str,
                          jwt: str) -> StreamingResponse:
    """ACL-3184: переслать запрос сотрудника на его узел (`http://<private-ip>:<port>`), путь — как пришёл (N5).

    `Location` узла не меняется: узел уже перевёл адрес своего ребёнка в путь. httpx.TransportError — наверх.
    """
    host = urlsplit(base_url).netloc
    return await _stream(client, request, _target(base_url, request), node_headers(request, host=host, jwt=jwt))
