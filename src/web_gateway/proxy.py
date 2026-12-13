"""ACL-3098: потоковый прокси шлюз → ребёнок (любой метод, запрос и ответ потоком).

Тело запроса не буферизуется (загрузка креатива), ответ отдаётся по мере прихода (NDJSON
прогресса, StreamingResponse отчётов). Веб-сокетов в дешборде нет. Повторов нет: POST,
нажатый дважды, дойдёт до ребёнка ровно дважды, а не больше.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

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


async def forward(client: httpx.AsyncClient, request: Request, *, port: int, secret: str, email: str,
                  role: str) -> StreamingResponse:
    """Переслать запрос ребёнку. httpx.TransportError — наверх (шлюз ответит 502)."""
    query = request.url.query
    url = f"http://127.0.0.1:{port}{request.url.path}" + (f"?{query}" if query else "")
    method = request.method.upper()
    body: Any = request.stream() if method not in ("GET", "HEAD", "OPTIONS") else None
    upstream = client.build_request(method, url, headers=child_headers(request, port=port, secret=secret,
                                                                          email=email, role=role), content=body)
    resp = await client.send(upstream, stream=True)
    headers = []
    for name, value in resp.headers.multi_items():
        low = name.lower()
        if low in RESPONSE_DROP:
            continue
        if low == "location":
            value = _local_location(value, port)
        headers.append((low, value))
    out = StreamingResponse(resp.aiter_raw(), status_code=resp.status_code, background=BackgroundTask(resp.aclose))
    out.raw_headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers]
    return out
