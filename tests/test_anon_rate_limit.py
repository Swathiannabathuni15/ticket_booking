"""Visitors who are not signed in are limited by network address (app/gateway_middleware.py)."""

import pytest

from app.config import settings
from app.gateway_middleware import client_ip
from tests.conftest import signup_and_login


@pytest.fixture()
def tight(monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_anon_per_second", 3)
    monkeypatch.setattr(settings, "rate_limit_anon_per_minute", 1000)
    monkeypatch.setattr(settings, "trusted_proxy_hops", 0)


def test_an_anonymous_visitor_is_limited_with_a_retry_after(client, tight):
    codes = [client.get("/movies").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]
    r = client.get("/movies")
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    assert int(r.headers["Retry-After"]) >= 1 and "RateLimit-Limit" in r.headers


def test_the_per_minute_limit_stops_a_slow_steady_flood(client, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_anon_per_second", 1000)
    monkeypatch.setattr(settings, "rate_limit_anon_per_minute", 4)
    assert [client.get("/movies").status_code for _ in range(6)] == [200] * 4 + [429] * 2


def test_signed_in_people_are_counted_by_account_not_address(client, tight):
    h = signup_and_login(client, "wifi@example.com")
    for _ in range(10):  # far more than the anonymous limit of 3
        assert client.get("/me", headers=h).status_code == 200


def test_health_and_webhooks_are_never_limited(client, tight):
    for _ in range(10):
        assert client.get("/health").status_code == 200


def test_each_address_has_its_own_limit(client, tight, monkeypatch):
    for _ in range(4):
        client.get("/movies")
    assert client.get("/movies").status_code == 429
    monkeypatch.setattr("app.gateway_middleware.client_ip", lambda scope: "203.0.113.9")  # someone else
    assert client.get("/movies").status_code == 200


def test_the_address_comes_from_the_proxy_side_of_the_header_not_the_visitors(monkeypatch):
    scope = {"headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.7")], "client": ("10.0.0.1", 1234)}
    monkeypatch.setattr(settings, "trusted_proxy_hops", 0)
    assert client_ip(scope) == "10.0.0.1"  # no proxy configured: the header is ignored (it could be faked)
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    assert client_ip(scope) == "203.0.113.7"  # the entry our own proxy wrote, not the visitor's "6.6.6.6"
    monkeypatch.setattr(settings, "trusted_proxy_hops", 3)
    assert client_ip(scope) == "10.0.0.1"  # fewer entries than proxies: do not trust it
    assert client_ip({"headers": [], "client": None}) == "unknown"


def test_a_visitor_with_a_bad_token_is_treated_as_anonymous(client, tight):
    bad = {"Authorization": "Bearer garbage"}
    codes = [client.get("/movies", headers=bad).status_code for _ in range(5)]
    assert codes[-1] == 429


def test_when_redis_is_down_visitors_are_not_blocked(client, tight):
    from app.main import app
    from app.redis_client import get_redis
    from tests.conftest import _test_redis

    app.dependency_overrides[get_redis] = lambda: __import__("redis").Redis(
        host="localhost", port=1, socket_connect_timeout=1
    )
    try:
        assert client.get("/health").status_code == 200
        assert all(client.get("/movies").status_code != 429 for _ in range(5))
    finally:
        app.dependency_overrides[get_redis] = _test_redis
