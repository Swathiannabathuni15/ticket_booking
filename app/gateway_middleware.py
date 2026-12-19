"""The API "gateway" check: every request is counted in Redis. Past the limit the request never reaches the
endpoint - the caller gets 429 + Retry-After.

  signed in : key = rl:user-sec:<user id>:<unix second>   limit = settings.rate_limit_user_per_second
  anonymous : key = rl:anon-sec:<address>:<second>        limit = settings.rate_limit_anon_per_second
              key = rl:anon-min:<address>:<minute>        limit = settings.rate_limit_anon_per_minute

SIGNED-IN VISITORS ARE COUNTED BY ACCOUNT (the user id from the login token), so a phone and a laptop on the same
wifi do not share a limit. Visitors with no valid token have no account, so they are counted by NETWORK ADDRESS.
Sign-in itself is limited per email / per phone number in app/rate_limit_deps.py.

THE ADDRESS. Behind a proxy or load balancer every request seems to come from the proxy, so TRUSTED_PROXY_HOPS
says how many proxies append to X-Forwarded-For; the address is then read from the right (the part our own proxy
wrote), never from the left (which the visitor can fake). Left at 0, only the connecting address is used.

What this does NOT cover (honest limits):
  - Many visitors behind one shared address (an office, a mobile carrier) share one anonymous limit, which is
    why the defaults are generous.
  - Someone with many addresses is not stopped by an address limit; that needs a CDN / firewall in front.
  - It is a fixed one-second window: a user can briefly send up to 2x the limit
    across a second boundary (see app/services/rate_limit.py).
  - It fails open: if Redis is down the request is allowed (and logged).
Webhooks (/webhooks/*), /health and the API docs are exempt: the bank is
authenticated by its signature, not by a user token.
"""

import json

from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings
from app.observability import error_body
from app.redis_client import get_redis
from app.security import decode_access_token
from app.services import rate_limit

EXEMPT_PREFIXES = ("/webhooks/", "/health", "/docs", "/openapi.json", "/redoc")
VERSION_PREFIX = "/api/v1"


def client_ip(scope: Scope) -> str:
    """The visitor's address: the connecting one, or (behind trusted proxies) the one our proxy saw."""
    hops = settings.trusted_proxy_hops
    if hops > 0:
        for name, value in scope["headers"]:
            if name == b"x-forwarded-for":
                parts = [p.strip() for p in value.decode("latin-1").split(",") if p.strip()]
                if len(parts) >= hops:
                    return parts[-hops]
    client = scope.get("client")
    return client[0] if client else "unknown"


def _user_id(scope: Scope) -> int | None:
    for name, value in scope["headers"]:
        if name == b"authorization":
            parts = value.decode("latin-1").split(" ", 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                return decode_access_token(parts[1])
    return None


class PerUserRateLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        path = scope.get("path", "")
        path = path.removeprefix(VERSION_PREFIX) if path.startswith(VERSION_PREFIX + "/") else path
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or path.startswith(EXEMPT_PREFIXES):
            return await self.app(scope, receive, send)
        uid = _user_id(scope)

        # tests swap the Redis client through FastAPI's dependency_overrides
        factory = scope["app"].dependency_overrides.get(get_redis, get_redis)
        if uid is not None:
            checks = [(f"user-sec:{uid}", settings.rate_limit_user_per_second, 1)]
        else:
            ip = client_ip(scope)
            checks = [
                (f"anon-sec:{ip}", settings.rate_limit_anon_per_second, 1),
                (f"anon-min:{ip}", settings.rate_limit_anon_per_minute, 60),
            ]
        try:
            for key, limit, window in checks:
                await run_in_threadpool(rate_limit.check, factory(), key, limit, window)
        except rate_limit.RateLimitExceeded as exc:
            body = json.dumps(error_body(429, "Too many requests, slow down", code="rate_limited")).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 429,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                        *((k.lower().encode(), v.encode()) for k, v in exc.headers().items()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
