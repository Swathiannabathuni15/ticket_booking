"""Sign in with Google.

HOW IT WORKS
    The website shows Google's own sign-in button. When the person approves, Google hands the BROWSER an "ID token":
    a JWT signed by Google that says who they are (email, name) and for which website it was made. The browser sends
    that token to us and WE check it ourselves; we never take the browser's word for who someone is:
      - the signature must match one of Google's public keys (fetched from Google, cached by PyJWT),
      - `aud` must be OUR client id (so a token Google made for some other website is useless here),
      - `iss` must be Google, and the token must not be expired,
      - `email_verified` must be true (Google has checked the person owns that address).
    Then the email picks the account (made on first sign-in), exactly as the email-code sign-in does.

SET UP (free): Google Cloud console > APIs & Services > Credentials > Create OAuth client ID > Web application.
    Add your website address (for local use http://localhost:5173) under "Authorised JavaScript origins".
    Put the client id in .env as GOOGLE_CLIENT_ID. It is public (the page needs it); there is no secret to keep.
    Without it the Google button stays switched off.
"""

import logging
from dataclasses import dataclass

import jwt
from jwt import PyJWKClient

from app.config import settings

log = logging.getLogger("auth.google")
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("accounts.google.com", "https://accounts.google.com")

_jwks = PyJWKClient(GOOGLE_CERTS_URL, cache_keys=True, lifespan=3600, timeout=5)


class InvalidGoogleToken(Exception):
    """The token is not a good, current ID token made for this website."""


@dataclass
class GoogleIdentity:
    email: str
    name: str | None


def enabled() -> bool:
    return bool(settings.google_client_id)


def _signing_key(token: str):
    """Google's public key for this token. (Tests replace this function.)"""
    return _jwks.get_signing_key_from_jwt(token).key


def verify(token: str) -> GoogleIdentity:
    if not enabled():
        raise InvalidGoogleToken("Google sign-in is not set up")
    try:
        claims = jwt.decode(
            token,
            _signing_key(token),
            algorithms=["RS256"],  # never accept "none" or a shared-secret algorithm
            audience=settings.google_client_id,
            options={"require": ["exp", "iat", "aud", "iss", "sub"]},
            leeway=10,  # a few seconds of clock difference between Google and us
        )
    except (jwt.PyJWTError, jwt.PyJWKClientError) as exc:
        log.info("google token refused: %s", type(exc).__name__)
        raise InvalidGoogleToken(type(exc).__name__) from None
    except Exception as exc:  # the key fetch failed: network down, Google unreachable...
        log.warning("could not check a Google token: %s", type(exc).__name__)
        raise InvalidGoogleToken("could not reach Google") from None
    if claims.get("iss") not in ISSUERS:
        raise InvalidGoogleToken("wrong issuer")
    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is not True:
        raise InvalidGoogleToken("email not verified")
    return GoogleIdentity(email=email, name=claims.get("name"))
