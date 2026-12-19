"""Captcha on password sign-in: asked for after repeated failures, never a lockout."""

import pytest
import redis

from app.config import settings
from app.services import captcha
from tests.conftest import _test_redis

BODY = {"email": "c@example.com", "password": "password123"}
WRONG = {**BODY, "password": "wrong-password"}


@pytest.fixture()
def turnstile(client, monkeypatch):
    """Captcha on, with a fake Turnstile that accepts only the token 'good'."""
    monkeypatch.setattr(settings, "captcha_provider", "turnstile")
    monkeypatch.setattr(settings, "turnstile_site_key", "site-key")
    monkeypatch.setattr(settings, "turnstile_secret_key", "secret-key")
    monkeypatch.setattr(settings, "captcha_after_failures", 3)
    monkeypatch.setattr(settings, "rate_limit_login_per_window", 1000)
    calls: list[str] = []

    def fake_post(token: str) -> dict:
        calls.append(token)
        return {"success": token == "good"}

    monkeypatch.setattr(captcha, "_post", fake_post)
    client.post("/auth/signup", json=BODY)
    return calls


def test_off_by_default_never_asks(client, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_login_per_window", 1000)
    client.post("/auth/signup", json=BODY)
    for _ in range(6):
        assert client.post("/auth/login", json=WRONG).status_code == 401
    assert client.post("/auth/login", json=BODY).status_code == 200
    assert client.get("/config").json()["captcha_site_key"] is None


def test_config_shows_only_the_public_key(client, turnstile):
    cfg = client.get("/config").json()
    assert cfg["captcha_site_key"] == "site-key"
    assert "secret-key" not in client.get("/config").text


def test_asked_only_after_the_third_wrong_password(client, turnstile):
    for _ in range(3):
        assert client.post("/auth/login", json=WRONG).status_code == 401
    r = client.post("/auth/login", json=BODY)  # even the RIGHT password must pass the captcha first
    assert r.status_code == 428
    assert r.json()["code"] == "captcha_required"


def test_a_solved_captcha_lets_the_real_owner_in_and_resets_the_count(client, turnstile):
    for _ in range(3):
        client.post("/auth/login", json=WRONG)
    assert client.post("/auth/login", json={**BODY, "captcha_token": "good"}).status_code == 200
    assert client.post("/auth/login", json=BODY).status_code == 200  # no captcha needed any more


def test_a_bad_token_is_refused_and_a_wrong_password_with_a_good_token_is_still_401(client, turnstile):
    for _ in range(3):
        client.post("/auth/login", json=WRONG)
    assert client.post("/auth/login", json={**BODY, "captcha_token": "bad"}).status_code == 428
    assert client.post("/auth/login", json={**WRONG, "captcha_token": "good"}).status_code == 401


def test_the_password_is_not_checked_until_the_captcha_passes(client, turnstile):
    """A script must not be able to keep guessing: without a captcha the answer is always 428."""
    for _ in range(3):
        client.post("/auth/login", json=WRONG)
    for _ in range(5):
        assert client.post("/auth/login", json=WRONG).status_code == 428


def test_unknown_emails_count_too_so_the_captcha_does_not_reveal_who_has_an_account(client, turnstile):
    ghost = {"email": "nobody@example.com", "password": "password123"}
    for _ in range(3):
        assert client.post("/auth/login", json=ghost).status_code == 401
    assert client.post("/auth/login", json=ghost).status_code == 428


def test_one_persons_failures_do_not_affect_another(client, turnstile):
    for _ in range(3):
        client.post("/auth/login", json=WRONG)
    other = {"email": "other@example.com", "password": "password123"}
    client.post("/auth/signup", json=other)
    assert client.post("/auth/login", json=other).status_code == 200


def test_the_counter_expires_by_itself(client, turnstile):
    for _ in range(3):
        client.post("/auth/login", json=WRONG)
    r = _test_redis()
    key = "loginfail:c@example.com"
    assert 0 < r.ttl(key) <= settings.captcha_failure_window_seconds
    r.delete(key)
    assert client.post("/auth/login", json=BODY).status_code == 200


def test_when_turnstile_is_unreachable_the_token_is_refused_but_others_sign_in(client, turnstile, monkeypatch):
    import httpx

    def boom(token: str) -> dict:
        raise httpx.ConnectError("down")

    for _ in range(3):
        client.post("/auth/login", json=WRONG)
    monkeypatch.setattr(captcha, "_post", boom)
    assert client.post("/auth/login", json={**BODY, "captcha_token": "good"}).status_code == 428
    other = {"email": "fine@example.com", "password": "password123"}
    client.post("/auth/signup", json=other)
    assert client.post("/auth/login", json=other).status_code == 200


def test_when_redis_is_down_nobody_is_asked(client, turnstile):
    class Down:
        def get(self, *a, **k):
            raise redis.exceptions.ConnectionError("down")

        incr = expire = delete = get

    assert captcha.required(Down(), "c@example.com") is False  # type: ignore[arg-type]
    captcha.record_failure(Down(), "c@example.com")  # type: ignore[arg-type]  (must not raise)
    captcha.forget(Down(), "c@example.com")  # type: ignore[arg-type]


def test_production_needs_keys_when_the_captcha_is_on(monkeypatch):
    monkeypatch.setattr(settings, "captcha_provider", "turnstile")
    monkeypatch.setattr(settings, "turnstile_site_key", "")
    assert any("TURNSTILE" in p for p in settings.production_problems())
