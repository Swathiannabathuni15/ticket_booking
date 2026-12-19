"""Captcha for password sign-in, asked for only after repeated failures (Cloudflare Turnstile).

WHY NOT LOCK THE ACCOUNT
    A lockout lets anyone who knows your email stop YOU from signing in. A captcha only slows down scripts:
    a real person solves it and carries on. So after `captcha_after_failures` wrong passwords for an email
    (within `captcha_failure_window_seconds`), sign-in needs a captcha token; the plain per-email rate limit
    (see rate_limit_deps) stays as the hard ceiling either way.

HOW
    The browser's widget gives a one-time token. We send it, with our secret key, to Turnstile's verify
    address and sign the person in only if Turnstile says it is valid. The counter lives in Redis and resets
    on a successful sign-in.

WHEN THINGS BREAK
    - Redis down: we cannot count, so nobody is asked (the rate limiter fails open the same way).
    - Turnstile unreachable: a token cannot be checked, so it is refused. Only people who were already asked
      for a captcha are affected; everyone else signs in as normal.
    - Counting is per EMAIL (like the login rate limit), not per IP: behind a proxy every visitor can share
      one address, which would wrongly ask everyone. Guessing many accounts with one password is not caught here.
"""

import contextlib
import logging

import httpx
import redis

from app.config import settings

log = logging.getLogger("captcha")
TIMEOUT_SECONDS = 5


def enabled() -> bool:
    return settings.captcha_provider == "turnstile"


def _key(email: str) -> str:
    return f"loginfail:{email.strip().lower()}"


def required(r: redis.Redis, email: str) -> bool:
    if not enabled():
        return False
    try:
        return int(r.get(_key(email)) or 0) >= settings.captcha_after_failures
    except redis.exceptions.RedisError:
        return False


def record_failure(r: redis.Redis, email: str) -> None:
    if not enabled():
        return
    try:
        key = _key(email)
        n = r.incr(key)
        if n == 1:
            r.expire(key, settings.captcha_failure_window_seconds)
    except redis.exceptions.RedisError:
        log.warning("could not count a failed sign-in (Redis unreachable)")


def forget(r: redis.Redis, email: str) -> None:
    if not enabled():
        return
    with contextlib.suppress(redis.exceptions.RedisError):
        r.delete(_key(email))


def _post(token: str) -> dict:
    """The call to Turnstile. (Tests replace this function.)"""
    r = httpx.post(
        settings.turnstile_verify_url,
        data={"secret": settings.turnstile_secret_key, "response": token},
        timeout=TIMEOUT_SECONDS,
    )
    r.raise_for_status()
    return r.json()


def verify(token: str) -> bool:
    """True only if Turnstile says this token is valid. Never raises."""
    if not enabled() or not settings.turnstile_secret_key:
        return False
    try:
        return _post(token).get("success") is True
    except (httpx.HTTPError, ValueError):
        log.warning("could not reach the captcha service; refusing the token")
        return False
