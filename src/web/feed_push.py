"""Bounded invalidations for one authenticated Web child. Never stream rows."""
from __future__ import annotations

import asyncio
import os
import time

from fastapi.responses import Response, StreamingResponse

from src.web import operational_auth, operational_feed, web_child


PERIOD = 2.0
MAX_TABS = 4
MAX_LIFETIME = 60
READ_TIMEOUT = 8


def enabled():
    return web_child.is_web_child() and os.getenv("ACL_FEED_PUSH") == "1"


def _sample():
    """Both underlying reads use the current named key, roster last."""
    try:
        status, data = operational_feed.read("", "")
        if status == 200:
            actor = data["actor"]
            return actor["email"], actor["role"], operational_feed.validator(data)
        if status in (401, 403):
            return False
    except operational_auth.Denied as exc:
        if exc.status in (401, 403):
            return False
    except Exception:
        # Leave existing conditional polling running on transport/format failures.
        pass
    return None


class Channel:
    """One child per identity, one event loop per child. No background idle polling."""

    def __init__(self):
        self.active = 0
        self.task = None
        self.next_at = 0.0

    async def _read(self):
        await asyncio.sleep(max(0, self.next_at - time.monotonic()))
        if not self.active:
            return None
        self.next_at = time.monotonic() + PERIOD
        return await asyncio.to_thread(_sample)

    async def sample(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._read())
        # A tab disconnect must not cancel a read needed by another tab.
        return await asyncio.shield(self.task)

    async def events(self, user, expiry):
        stop = time.monotonic() + MAX_LIFETIME
        role = previous = None
        revision = 0
        while enabled() and web_child.web_user() == user:
            remaining = min(expiry - time.time(), stop - time.monotonic(), READ_TIMEOUT)
            if remaining <= 0:
                return
            try:
                sample = await asyncio.wait_for(self.sample(), timeout=remaining)
            except asyncio.TimeoutError:
                return
            if time.time() >= expiry or time.monotonic() >= stop or web_child.web_user() != user:
                return
            if sample is None:
                return
            if not sample or sample[0] != user or (role and sample[1] != role):
                yield "event: reset\ndata: {}\n\n"
                return
            role = sample[1]
            if sample[2] != previous:
                previous = sample[2]
                revision += 1
                yield f'id: {revision}\ndata: {{"revision":{revision}}}\n\n'
            else:
                yield ": current\n\n"


class Subscription(StreamingResponse):
    async def __call__(self, scope, receive, send):
        # Reserve at ASGI entry, release even if cancelled before the first yield.
        if _channel.active >= MAX_TABS:
            return await Response(status_code=429, headers={"Retry-After": "30"})(scope, receive, send)
        _channel.active += 1
        try:
            await super().__call__(scope, receive, send)
        finally:
            _channel.active -= 1


_channel = Channel()


async def open_stream(request):
    if not enabled():
        return Response(status_code=404)
    user = web_child.web_user()
    try:
        expiry = int(request.headers.get("x-acl-access-exp", "0"))
    except ValueError:
        return Response(status_code=403)
    if not user or expiry <= time.time() or request.headers.get("x-acl-web-user") != user:
        return Response(status_code=403)
    return Subscription(_channel.events(user, expiry), media_type="text/event-stream",
                        headers={"Cache-Control": "private, no-store, no-transform", "X-Accel-Buffering": "no"})
