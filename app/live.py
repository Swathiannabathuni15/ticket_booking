"""Live updates pushed to the website: seats turning grey the moment someone holds them, a payment
confirming the instant it is confirmed.

WHY NOT KAFKA. A browser cannot talk to Kafka (or Redis, or any message broker): it only speaks HTTP. So
something has to sit between and PUSH to the page. We use Server-Sent Events (SSE), a plain one-way HTTP
stream that browsers support natively (EventSource) and that reconnects by itself. The messages travel
between our server processes over Redis pub/sub, which we already run.

THE MESSAGES ARE ONLY "SOMETHING CHANGED". {"type": "seats"} on a showtime's channel, {"type": "booking",
"booking_id": N} on a user's channel. They carry no data: the page reacts by re-reading the normal API,
which applies all the usual rules (who may see what). So a lost, duplicated or late message can never show
wrong or private data, and the website keeps a slow background refresh as a safety net (a hold that simply
EXPIRES does not publish anything).

ONE REDIS SUBSCRIPTION PER SERVER PROCESS, however many pages are open: the hub below listens once to
"live:*" and hands each message to the queues of the pages that care.

PRIVACY. Anyone may listen to a showtime channel (the seat map is public anyway). A user's channel needs a
one-time ticket (POST /live/ticket, signed in, valid 30 s, used once), because the browser's EventSource
cannot send an Authorization header and a long-lived token must not travel in a URL.
"""

import asyncio
import contextlib
import json
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable

import redis
import redis.asyncio as aioredis

from app.config import settings
from app.redis_client import get_redis

log = logging.getLogger("live")

TICKET_TTL_SECONDS = 30
PING_SECONDS = 15


def showtime_channel(showtime_id: int) -> str:
    return f"live:showtime:{showtime_id}"


def user_channel(user_id: int) -> str:
    return f"live:user:{user_id}"


# ------------------------------------------------------------------ publishing (called from request code)


def _publish(channel: str, payload: dict) -> None:
    """Best effort: a failure here must never fail the booking, hold or payment that caused it."""
    try:
        get_redis().publish(channel, json.dumps(payload))
    except redis.exceptions.RedisError:
        log.warning("could not publish to %s (Redis unreachable)", channel)


def publish_showtime(showtime_id: int) -> None:
    _publish(showtime_channel(showtime_id), {"type": "seats"})


def publish_user(user_id: int, booking_id: int) -> None:
    _publish(user_channel(user_id), {"type": "booking", "booking_id": booking_id})


# ------------------------------------------------------------------ one-time tickets for the user stream


def issue_ticket(r: redis.Redis, user_id: int) -> str:
    ticket = secrets.token_urlsafe(24)
    r.set(f"live_ticket:{ticket}", str(user_id), ex=TICKET_TTL_SECONDS)
    return ticket


def consume_ticket(r: redis.Redis, ticket: str) -> int | None:
    """The user id the ticket was issued to, or None. A ticket works ONCE: the read and the delete are one
    atomic transaction, so two requests with the same ticket cannot both get it. (Not GETDEL: that needs
    Redis 6.2, and this must work on older servers too.)"""
    key = f"live_ticket:{ticket}"
    try:
        pipe = r.pipeline(transaction=True)
        pipe.get(key)
        pipe.delete(key)
        value = pipe.execute()[0]
    except redis.exceptions.RedisError:
        return None
    return int(value) if value else None


# ------------------------------------------------------------------ the hub: one subscription, many pages


class LiveHub:
    def __init__(self) -> None:
        self.queues: dict[str, set[asyncio.Queue[str]]] = {}
        self.connections = 0
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready: asyncio.Event | None = None

    def _ensure_running(self) -> None:
        loop = asyncio.get_running_loop()
        if self._task is None or self._task.done() or self._loop is not loop:
            self.queues, self.connections = {}, 0  # (anything from an old event loop is gone with it)
            self._loop, self._ready = loop, asyncio.Event()
            self._task = loop.create_task(self._run(self._ready))

    async def _run(self, ready: asyncio.Event) -> None:
        while True:
            client = aioredis.from_url(settings.redis_url, decode_responses=True)
            try:
                pubsub = client.pubsub()
                await pubsub.psubscribe("live:*")
                ready.set()
                async for message in pubsub.listen():
                    if message["type"] == "pmessage":
                        self._dispatch(message["channel"], message["data"])
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("live hub lost Redis; retrying in 2s")
                ready.clear()
            finally:
                with contextlib.suppress(Exception):
                    await client.aclose()
            await asyncio.sleep(2)

    def _dispatch(self, channel: str, data: str) -> None:
        for q in list(self.queues.get(channel, ())):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(data)  # full = a slow page: it will catch up on the next message

    async def subscribe(self, channel: str) -> asyncio.Queue[str]:
        if self.connections >= settings.live_max_connections:
            raise TooManyStreams()
        self._ensure_running()
        assert self._ready is not None
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=50)
        self.queues.setdefault(channel, set()).add(q)
        self.connections += 1
        # Wait (briefly) until the subscription is live, so nothing published after this point is missed.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._ready.wait(), 2)
        return q

    def unsubscribe(self, channel: str, q: asyncio.Queue[str]) -> None:
        qs = self.queues.get(channel)
        if qs is not None and q in qs:
            qs.discard(q)
            self.connections = max(0, self.connections - 1)
            if not qs:
                del self.queues[channel]

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None


class TooManyStreams(Exception):
    pass


hub = LiveHub()


async def event_stream(
    channel: str,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ping_seconds: float = PING_SECONDS,
) -> AsyncIterator[str]:
    """The text of one SSE connection: a ready event, then one `data:` line per message and a comment
    line every `ping_seconds` so proxies keep the connection open and dead clients are noticed."""
    q = await hub.subscribe(channel)
    try:
        yield "retry: 3000\n\nevent: ready\ndata: {}\n\n"
        while True:
            try:
                data = await asyncio.wait_for(q.get(), ping_seconds)
            except TimeoutError:
                if is_disconnected is not None and await is_disconnected():
                    return
                yield ": ping\n\n"
                continue
            yield f"data: {data}\n\n"
    finally:
        hub.unsubscribe(channel, q)
