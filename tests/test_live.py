"""Live updates (app/live.py): seat changes and payment confirmations pushed to open pages.

An SSE connection never ends, and Starlette's TestClient cannot read a stream that does not end, so these tests
drive the event stream itself (the same async generator the endpoint returns) next to the real API."""

import asyncio

import pytest
import redis

from app import live
from app.config import settings
from tests.conftest import (
    _test_redis,
    book_seat_pending,
    hold_seats,
    make_showtime_with_seats,
    signup_and_login,
)


@pytest.fixture(autouse=True)
def _reset_hub():
    saved = settings.live_max_connections
    yield
    settings.live_max_connections = saved


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await live.hub.close()

    return asyncio.run(wrapper())


async def _next(gen, timeout=3):
    return await asyncio.wait_for(gen.__anext__(), timeout)


def test_a_published_change_reaches_the_open_page_and_only_that_page():
    async def scenario():
        watching = live.event_stream(live.showtime_channel(901), ping_seconds=5)
        elsewhere = live.event_stream(live.showtime_channel(902), ping_seconds=0.4)
        assert "event: ready" in await _next(watching) and "event: ready" in await _next(elsewhere)
        assert live.hub.connections == 2
        live.publish_showtime(901)
        assert await _next(watching) == 'data: {"type": "seats"}\n\n'
        assert await _next(elsewhere) == ": ping\n\n"  # nothing for the other showtime, just the keep-alive
        await watching.aclose()
        await elsewhere.aclose()
        assert live.hub.connections == 0 and live.hub.queues == {}  # closing frees everything

    run(scenario())


def test_the_user_channel_carries_the_booking_id():
    async def scenario():
        gen = live.event_stream(live.user_channel(42), ping_seconds=5)
        await _next(gen)
        live.publish_user(42, 7)
        assert await _next(gen) == 'data: {"type": "booking", "booking_id": 7}\n\n'
        await gen.aclose()

    run(scenario())


def test_many_pages_share_one_redis_subscription():
    async def scenario():
        gens = [live.event_stream(live.showtime_channel(903), ping_seconds=5) for _ in range(20)]
        for g in gens:
            await _next(g)
        live.publish_showtime(903)
        for g in gens:
            assert await _next(g) == 'data: {"type": "seats"}\n\n'
        assert live.hub._task is not None  # the single listener that fed all 20
        for g in gens:
            await g.aclose()

    run(scenario())


def test_there_is_a_cap_on_open_streams():
    settings.live_max_connections = 1

    async def scenario():
        first = live.event_stream(live.showtime_channel(904))
        await _next(first)
        with pytest.raises(live.TooManyStreams):
            await _next(live.event_stream(live.showtime_channel(904)))
        await first.aclose()

    run(scenario())


def test_publishing_never_breaks_the_request_when_redis_is_down(monkeypatch):
    dead = redis.Redis(port=1, socket_connect_timeout=0.2, socket_timeout=0.2)
    monkeypatch.setattr(live, "get_redis", lambda: dead)
    live.publish_showtime(1)  # must not raise
    live.publish_user(1, 1)


# ---------- the one-time ticket for the user stream ----------


def test_user_stream_ticket_is_signed_in_only_short_lived_and_single_use(client):
    assert client.post("/api/v1/live/ticket").status_code == 401
    h = signup_and_login(client, "live@example.com")
    t = client.post("/api/v1/live/ticket", headers=h).json()
    assert t["expires_in"] == 30
    r = _test_redis()
    assert r.ttl(f"live_ticket:{t['ticket']}") <= 30
    user_id = live.consume_ticket(r, t["ticket"])
    assert user_id is not None
    assert live.consume_ticket(r, t["ticket"]) is None  # used up
    assert client.get("/api/v1/live/me?ticket=made-up").status_code == 401


# ---------- the real triggers ----------


def test_holding_a_seat_updates_everyone_watching_that_show(client):
    h = signup_and_login(client, "a@example.com")
    st = make_showtime_with_seats(client, rows=1, seats_per_row=3)

    async def scenario():
        gen = live.event_stream(live.showtime_channel(st["showtime_id"]), ping_seconds=5)
        await _next(gen)
        await asyncio.to_thread(hold_seats, client, h, [st["seats"][0]["id"]])
        assert await _next(gen) == 'data: {"type": "seats"}\n\n'
        await asyncio.to_thread(client.delete, f"/api/v1/holds/{st['seats'][0]['id']}", headers=h)  # letting go too
        assert await _next(gen) == 'data: {"type": "seats"}\n\n'
        await gen.aclose()

    run(scenario())


def test_a_confirmed_payment_is_pushed_to_the_bookers_page_at_once(client):
    h = signup_and_login(client, "pay@example.com")
    st = make_showtime_with_seats(client, rows=1, seats_per_row=2, price=100)
    booking = book_seat_pending(client, h, st["seats"][0]["id"])
    r = client.get("/api/v1/me", headers=h)
    user_id = r.json()["id"]

    async def scenario():
        mine = live.event_stream(live.user_channel(user_id), ping_seconds=5)
        await _next(mine)
        await asyncio.to_thread(
            client.post, "/api/v1/payments", json={"booking_id": booking["id"]}, headers={**h, "Idempotency-Key": "k"}
        )
        assert await _next(mine) == f'data: {{"type": "booking", "booking_id": {booking["id"]}}}\n\n'
        await mine.aclose()

    run(scenario())
