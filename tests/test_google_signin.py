"""Sign in with Google: we verify Google's signed ID token ourselves (app/services/google_auth.py)."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import settings
from app.models import User
from app.services import google_auth

CLIENT_ID = "123-abc.apps.googleusercontent.com"
URL = "/api/v1/auth/google"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(key=KEY, **over):
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "1234567890",
        "email": "Gita@Example.com",
        "email_verified": True,
        "name": "Gita",
        "iat": now,
        "exp": now + 3600,
        **over,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture(autouse=True)
def google(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", CLIENT_ID)
    monkeypatch.setattr(google_auth, "_signing_key", lambda _t: KEY.public_key())  # "Google's" public key


def test_a_valid_token_creates_the_account_and_signs_in_with_a_cookie(client):
    r = client.post(URL, json={"credential": token()})
    assert r.status_code == 200 and settings.refresh_cookie_name in r.headers["set-cookie"]
    me = client.get("/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["email"] == "gita@example.com"  # lower-cased, one account per address


def test_signing_in_again_uses_the_same_account(client, db):
    client.post(URL, json={"credential": token()})
    client.post(URL, json={"credential": token()})
    assert db.query(User).count() == 1


def test_it_opens_an_existing_password_account_with_the_same_verified_email(client, db):
    client.post("/auth/signup", json={"email": "gita@example.com", "password": "password123"})
    r = client.post(URL, json={"credential": token()})
    assert r.status_code == 200 and db.query(User).count() == 1


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"key": OTHER_KEY}, id="signed-by-someone-else"),
        pytest.param({"aud": "someone-elses-site.apps.googleusercontent.com"}, id="made-for-another-website"),
        pytest.param({"iss": "https://evil.example"}, id="wrong-issuer"),
        pytest.param({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}, id="expired"),
        pytest.param({"email_verified": False}, id="email-not-verified"),
        pytest.param({"email_verified": None}, id="email-verified-missing"),
        pytest.param({"email": None}, id="no-email"),
    ],
)
def test_bad_tokens_are_refused_and_create_nothing(client, db, bad):
    key = bad.pop("key", KEY)
    r = client.post(URL, json={"credential": token(key, **bad)})
    assert r.status_code == 401 and "set-cookie" not in r.headers
    assert db.query(User).count() == 0


def test_an_unsigned_token_is_refused(client):
    unsigned = jwt.encode(
        {
            "iss": "accounts.google.com",
            "aud": CLIENT_ID,
            "email": "a@b.co",
            "email_verified": True,
            "sub": "1",
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
        },
        key=None,
        algorithm="none",
    )
    assert client.post(URL, json={"credential": unsigned}).status_code == 401


def test_garbage_is_refused(client):
    assert client.post(URL, json={"credential": "x" * 40}).status_code == 401
    assert client.post(URL, json={"credential": "short"}).status_code == 422


def test_off_without_a_client_id(client, monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "")
    assert client.post(URL, json={"credential": token()}).status_code == 503
    assert client.get("/config").json()["google_client_id"] is None


def test_the_website_learns_the_public_client_id(client):
    assert client.get("/config").json()["google_client_id"] == CLIENT_ID


def test_admins_must_use_their_password(client, db):
    client.post("/auth/signup", json={"email": "gita@example.com", "password": "password123"})
    db.query(User).update({"is_admin": True})
    db.commit()
    assert client.post(URL, json={"credential": token()}).status_code == 403


def test_when_google_cannot_be_reached_the_person_just_cannot_sign_in(client, monkeypatch):
    def down(_t):
        raise OSError("network down")

    monkeypatch.setattr(google_auth, "_signing_key", down)
    assert client.post(URL, json={"credential": token()}).status_code == 401
