"""Cookie sign-in: a short access token plus a rotating HttpOnly refresh cookie (app/services/refresh_service.py)."""

import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import RefreshToken
from app.security import decode_token
from app.services import refresh_service
from tests.conftest import signup_and_login

# The cookie only travels on the sign-in paths, so these tests use the versioned address the browser uses.
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
CSRF = {"X-CSRF-Protection": "1"}
BODY = {"email": "r@example.com", "password": "password123"}


def _bearer(t):
    return {"Authorization": f"Bearer {t}"}


@pytest.fixture()
def signed_in(client):
    client.post("/auth/signup", json=BODY)
    r = client.post(LOGIN, json=BODY)
    assert r.status_code == 200
    return r


def _cookie(client):
    return client.cookies.get(settings.refresh_cookie_name)


def test_login_sets_an_httponly_cookie_and_a_short_access_token(client, signed_in):
    header = signed_in.headers["set-cookie"]
    assert header.startswith(f"{settings.refresh_cookie_name}=")
    assert "HttpOnly" in header and "SameSite=Lax" in header and f"Path={settings.refresh_cookie_path}" in header
    claims = decode_token(signed_in.json()["access_token"])
    assert claims["exp"] - time.time() <= settings.jwt_expire_minutes * 60 + 5  # minutes, not a month


def test_the_database_keeps_only_a_hash_of_the_cookie(client, signed_in, db):
    row = db.scalar(select(RefreshToken))
    assert row.token_hash != _cookie(client) and len(row.token_hash) == 64


def test_refresh_swaps_the_cookie_and_returns_a_new_access_token(client, signed_in):
    first = _cookie(client)
    r = client.post(REFRESH, headers=CSRF)
    assert r.status_code == 200
    assert _cookie(client) != first
    me = client.get("/me", headers=_bearer(r.json()["access_token"]))
    assert me.status_code == 200 and me.json()["email"] == BODY["email"]


def test_refresh_needs_the_csrf_header(client, signed_in):
    assert client.post(REFRESH).status_code == 403
    assert client.post(REFRESH, headers={"X-CSRF-Protection": "0"}).status_code == 403
    assert client.post(REFRESH, headers=CSRF).status_code == 200  # the cookie was not spent by the refusals


def test_refresh_without_a_cookie_is_401(client):
    assert client.post(REFRESH, headers=CSRF).status_code == 401


def test_a_garbage_cookie_is_refused_and_cleared(client):
    client.cookies.set(settings.refresh_cookie_name, "garbage", path=settings.refresh_cookie_path)
    r = client.post(REFRESH, headers=CSRF)
    assert r.status_code == 401
    assert "Max-Age=0" in r.headers["set-cookie"]


def test_using_an_old_cookie_later_cancels_the_whole_sign_in(client, signed_in, db):
    """Someone copied the cookie. Whoever uses the OLD value after the grace window, the sign-in is cancelled."""
    old = _cookie(client)
    assert client.post(REFRESH, headers=CSRF).status_code == 200
    current = _cookie(client)
    # pretend the first rotation happened a minute ago
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == refresh_service._hash(old)))
    row.used_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    client.cookies.set(settings.refresh_cookie_name, old, path=settings.refresh_cookie_path)
    r = client.post(REFRESH, headers=CSRF)
    assert r.status_code == 401 and "for your safety" in r.json()["detail"]
    # ...and the newest cookie is dead too, because the family was cancelled
    client.cookies.set(settings.refresh_cookie_name, current, path=settings.refresh_cookie_path)
    assert client.post(REFRESH, headers=CSRF).status_code == 401


def test_two_tabs_refreshing_together_are_not_an_attack(client, signed_in):
    """The second request carries the same old cookie a moment later: it gets an access token, no new cookie."""
    first = _cookie(client)
    assert client.post(REFRESH, headers=CSRF).status_code == 200
    rotated = _cookie(client)
    client.cookies.set(settings.refresh_cookie_name, first, path=settings.refresh_cookie_path)
    r = client.post(REFRESH, headers=CSRF)
    assert r.status_code == 200 and "set-cookie" not in r.headers
    client.cookies.set(settings.refresh_cookie_name, rotated, path=settings.refresh_cookie_path)
    assert client.post(REFRESH, headers=CSRF).status_code == 200  # the family is still alive


def test_logout_cancels_the_cookie_and_the_access_token(client, signed_in):
    token = signed_in.json()["access_token"]
    cookie = _cookie(client)
    r = client.post(LOGOUT, headers=_bearer(token))
    assert r.status_code == 204 and "Max-Age=0" in r.headers["set-cookie"]
    assert client.get("/me", headers=_bearer(token)).status_code == 401
    client.cookies.set(settings.refresh_cookie_name, cookie, path=settings.refresh_cookie_path)  # a stolen copy
    assert client.post(REFRESH, headers=CSRF).status_code == 401


def test_logout_without_anything_still_succeeds(client):
    assert client.post(LOGOUT).status_code == 204


def test_signing_in_twice_makes_independent_sessions(client, signed_in, db):
    first = _cookie(client)
    client.post(LOGIN, json=BODY)  # a second device
    second = _cookie(client)
    assert first != second
    assert len({row.family_id for row in db.scalars(select(RefreshToken))}) == 2
    # logging out of one device does not end the other
    client.post(LOGOUT)
    client.cookies.set(settings.refresh_cookie_name, first, path=settings.refresh_cookie_path)
    assert client.post(REFRESH, headers=CSRF).status_code == 200


def test_an_expired_cookie_is_refused(client, signed_in, db):
    row = db.scalar(select(RefreshToken))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert client.post(REFRESH, headers=CSRF).status_code == 401


def test_a_session_cannot_be_renewed_forever(client, signed_in, db):
    """Even a perfectly used cookie dies max_session_days after the REAL sign-in."""
    row = db.scalar(select(RefreshToken))
    row.session_start = datetime.now(UTC) - timedelta(days=settings.max_session_days + 1)
    db.commit()
    assert client.post(REFRESH, headers=CSRF).status_code == 401


def test_each_rotation_keeps_the_original_start_time(client, signed_in, db):
    started = db.scalar(select(RefreshToken)).session_start
    token = client.post(REFRESH, headers=CSRF).json()["access_token"]
    assert abs(decode_token(token)["sst"] - started.timestamp()) < 2
    assert {row.session_start for row in db.scalars(select(RefreshToken))} == {started}


def test_the_cookie_never_outlives_the_session_cap(db, client):
    uid = client.get("/me", headers=signup_and_login(client, "cap@example.com")).json()["id"]
    now = datetime.now(UTC)
    start = now - timedelta(days=settings.max_session_days - 1)
    refresh_service.start_family(db, uid, now=start)
    row = db.scalars(select(RefreshToken).where(RefreshToken.user_id == uid)).all()[-1]
    assert row.expires_at <= start + timedelta(days=settings.max_session_days)


def test_two_refreshes_at_the_same_time_do_not_both_rotate(client, signed_in, db):
    """Row locking: the second caller sees the first's rotation."""
    from concurrent.futures import ThreadPoolExecutor

    from app.db import SessionLocal

    token = _cookie(client)

    def go(_):
        with SessionLocal() as s:
            return refresh_service.rotate(s, token).new_token is not None

    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(go, range(4)))
    assert results.count(True) == 1  # exactly one rotation; the rest were inside the grace window


def test_otp_sign_in_also_sets_the_cookie(client, monkeypatch):
    monkeypatch.setattr(settings, "otp_dev_mode", True)
    sent = client.post("/auth/otp/request", json={"email": "otp@example.com"}).json()
    r = client.post("/api/v1/auth/otp/verify", json={"email": "otp@example.com", "code": sent["dev_otp"]})
    assert r.status_code == 200 and settings.refresh_cookie_name in r.headers["set-cookie"]


def test_cors_allows_the_cookie_for_the_website_only(client):
    ok = client.options(
        REFRESH,
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-csrf-protection",
        },
    )
    assert ok.headers.get("access-control-allow-credentials") == "true"
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    evil = client.options(REFRESH, headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert evil.headers.get("access-control-allow-origin") is None


def test_production_checks_the_cookie_settings(monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", False)
    assert any("COOKIE_SECURE" in p for p in settings.production_problems())
    monkeypatch.setattr(settings, "cookie_secure", True)
    assert not any("COOKIE_SECURE" in p for p in settings.production_problems())
