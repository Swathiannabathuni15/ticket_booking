"""Live updates over Server-Sent Events (see app/live.py for the design)."""

import redis
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app import live
from app.config import settings
from app.deps import get_current_user
from app.models import User
from app.redis_client import get_redis

router = APIRouter(prefix="/live", tags=["live"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}  # no-buffer: tell nginx not to hold events back


def _stream(request: Request, channel: str) -> StreamingResponse:
    return StreamingResponse(
        live.event_stream(channel, request.is_disconnected), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.get("/showtimes/{showtime_id}")
async def watch_showtime(showtime_id: int, request: Request):
    """Seat changes on one showtime. Public, like the seat map itself."""
    if live.hub.connections >= settings.live_max_connections:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Too many live connections, try again shortly")
    return _stream(request, live.showtime_channel(showtime_id))


@router.post("/ticket")
def live_ticket(user: User = Depends(get_current_user), r: redis.Redis = Depends(get_redis)):
    """A one-time ticket (30 s) for GET /live/me: the stream cannot send a login header."""
    try:
        return {"ticket": live.issue_ticket(r, user.id), "expires_in": live.TICKET_TTL_SECONDS}
    except redis.exceptions.RedisError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Live updates are unavailable") from None


@router.get("/me")
async def watch_me(ticket: str, request: Request, r: redis.Redis = Depends(get_redis)):
    """Changes to the signed-in user's own bookings (e.g. "your payment was confirmed")."""
    user_id = live.consume_ticket(r, ticket)
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired ticket")
    return _stream(request, live.user_channel(user_id))
