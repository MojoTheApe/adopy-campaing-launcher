"""ACL-3098: прокси шлюза отдаёт поток по мере прихода и не теряет большое тело запроса."""
from __future__ import annotations

import asyncio
import hashlib

import httpx
from fastapi.testclient import TestClient
from starlette.requests import Request

from src.web_gateway import proxy
from tests.test_acl3098_gateway_trust import CHILD_PORT, KEY_A, PUBLIC, claims, echo_child, gw  # noqa: F401


class GatedStream(httpx.AsyncByteStream):
    """Ответ ребёнка строками NDJSON; вторая строка — только после сигнала теста."""

    def __init__(self) -> None:
        self.release_second = asyncio.Event()
        self.sent: list[bytes] = []

    async def __aiter__(self):
        first = b'{"step": 1}\n'
        self.sent.append(first)
        yield first
        await self.release_second.wait()
        second = b'{"step": 2, "done": true}\n'
        self.sent.append(second)
        yield second


def _request(method: str = "GET", path: str = "/api/progress", query: bytes = b"") -> Request:
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": query,
             "headers": [(b"accept", b"application/x-ndjson"), (b"x-acl-web-user", b"forged")],
             "scheme": "http", "server": ("127.0.0.1", 9400), "client": ("127.0.0.1", 50000), "root_path": ""}
    return Request(scope, receive)


def test_ndjson_stream_is_passed_through_incrementally():
    stream = GatedStream()
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, headers={"content-type": "application/x-ndjson"}, stream=stream)

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        res = await proxy.forward(client, _request(query=b"job=1"), port=CHILD_PORT, secret="sec",
                                  email="user.a@example.com", role="buyer")
        chunks = res.body_iterator.__aiter__()
        first = await asyncio.wait_for(chunks.__anext__(), timeout=5)
        # Первая строка уже у клиента, а вторую ребёнок ещё не отдал.
        assert first == b'{"step": 1}\n' and len(stream.sent) == 1
        stream.release_second.set()
        second = await asyncio.wait_for(chunks.__anext__(), timeout=5)
        assert second == b'{"step": 2, "done": true}\n'
        await client.aclose()
        return res

    res = asyncio.run(run())
    assert res.status_code == 200
    assert str(seen[0].url) == f"http://127.0.0.1:{CHILD_PORT}/api/progress?job=1"
    assert seen[0].headers["x-acl-web-user"] == "user.a@example.com"


def test_large_upload_body_is_preserved(gw):  # noqa: F811
    blob = bytes(range(256)) * (6 * 1024 * 4)     # 6 МБ
    res = gw.client.post("/upload-creative", content=blob, headers={
        "Cf-Access-Jwt-Assertion": KEY_A.sign(claims()), "Origin": f"https://{PUBLIC}",
        "Content-Type": "application/octet-stream"})
    assert res.status_code == 200
    got = gw.child.state.requests[-1]["body"]
    assert len(got) == len(blob) and hashlib.sha256(got).digest() == hashlib.sha256(blob).digest()


def test_refresh_keeps_the_period_through_the_gateway(gw):  # noqa: F811
    res = gw.client.post("/refresh?date_from=2026-11-01&date_to=2026-11-07&span=", headers={
        "Cf-Access-Jwt-Assertion": KEY_A.sign(claims()), "Sec-Fetch-Site": "same-origin", "Accept": "application/json"})
    assert res.status_code == 200
    assert res.json()["path"] == "/refresh"
    req = gw.child.state.requests[-1]
    assert req["method"] == "POST"
    assert req["query"] == "date_from=2026-11-01&date_to=2026-11-07&span="


def test_loopback_redirect_becomes_a_public_path():
    assert proxy._local_location(f"http://127.0.0.1:{CHILD_PORT}/?a=1#x", CHILD_PORT) == "/?a=1#x"
    assert proxy._local_location("/builder", CHILD_PORT) == "/builder"
    assert proxy._local_location("https://other.example/x", CHILD_PORT) == "https://other.example/x"


def test_dashboard_has_no_websockets():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "web"
    hits = [p.name for p in root.rglob("*") if p.suffix in (".py", ".html", ".js") and p.is_file()
            and ("new WebSocket" in p.read_text(encoding="utf-8", errors="ignore")
                 or "@app.websocket" in p.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == []


def test_gateway_client_trusts_no_env_proxy():
    client = proxy.new_client()
    try:
        assert client._trust_env is False
    finally:
        asyncio.run(client.aclose())
