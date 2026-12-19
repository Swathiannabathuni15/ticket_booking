"""Cookie sign-in with rotating refresh tokens.

THE IDEA
    A sign-in gives the browser two things:
      - an ACCESS token (15 minutes): kept in the page's memory only and sent as "Authorization: Bearer ...".
        Nothing for a script injected into the page to find in local storage after a reload.
      - a REFRESH token: a random value in an HttpOnly cookie that JavaScript cannot read. When the access token
        runs out, the page asks /auth/refresh, and the browser attaches the cookie by itself.

ROTATION
    Every refresh swaps the cookie for a new value and marks the old one used. So a copy of the cookie works
    at most once, and the real browser's next refresh would then present an OLD value:
      - that is REUSE. Either the thief used it first or the real browser did; we cannot tell which, so the
        whole family (that one sign-in) is cancelled and the person signs in again. A stolen cookie therefore
        cannot quietly live on.
      - But two tabs refreshing at the same instant also look like reuse. So a repeat within a few seconds
        (`refresh_reuse_grace_seconds`) is answered with a new access token only, with no new cookie.

WHAT IS STORED
    Only a SHA-256 hash of each token (a random 256-bit value needs no slow password hash), so a database leak
    gives nobody a session. A family lives at most `max_session_days` from the real sign-in, however often it
    is refreshed.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import RefreshToken


class InvalidRefresh(Exception):
    """Unknown, expired, cancelled or too-old token: sign in again."""


class ReuseDetected(InvalidRefresh):
    """An old token was presented again: the family was cancelled."""


@dataclass
class Rotation:
    user_id: int
    session_start: datetime
    new_token: str | None  # None inside the grace window: keep the cookie you have


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _expiry(session_start: datetime, now: datetime) -> datetime:
    return min(
        now + timedelta(days=settings.refresh_token_days), session_start + timedelta(days=settings.max_session_days)
    )


def _add(db: Session, user_id: int, family_id: str, session_start: datetime, now: datetime) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(
        RefreshToken(
            user_id=user_id,
            family_id=family_id,
            token_hash=_hash(raw),
            session_start=session_start,
            created_at=now,
            expires_at=_expiry(session_start, now),
        )
    )
    return raw


def start_family(db: Session, user_id: int, now: datetime | None = None) -> str:
    """A fresh sign-in. Returns the cookie value."""
    now = now or datetime.now(UTC)
    raw = _add(db, user_id, secrets.token_hex(16), now, now)
    db.commit()
    return raw


def revoke_family(db: Session, family_id: str, now: datetime | None = None) -> None:
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now or datetime.now(UTC))
    )
    db.commit()


def revoke_token(db: Session, token: str) -> None:
    """Logout: cancel the sign-in this cookie belongs to. Unknown tokens are ignored."""
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == _hash(token)))
    if row is not None:
        revoke_family(db, row.family_id)


def rotate(db: Session, token: str, now: datetime | None = None) -> Rotation:
    now = now or datetime.now(UTC)
    row = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == _hash(token))
        .with_for_update()  # two refreshes of the same cookie take turns
        .execution_options(populate_existing=True)
    )
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        db.rollback()
        raise InvalidRefresh()
    if now - row.session_start > timedelta(days=settings.max_session_days):
        revoke_family(db, row.family_id, now)
        raise InvalidRefresh()
    if row.used_at is not None:
        if now - row.used_at <= timedelta(seconds=settings.refresh_reuse_grace_seconds):
            result = Rotation(row.user_id, row.session_start, None)
            db.rollback()
            return result
        revoke_family(db, row.family_id, now)  # an old token again: assume it was copied
        raise ReuseDetected()
    row.used_at = now
    new = _add(db, row.user_id, row.family_id, row.session_start, now)
    result = Rotation(row.user_id, row.session_start, new)
    db.commit()
    return result


def delete_expired(db: Session, now: datetime | None = None) -> int:
    """Housekeeping: forget tokens that can never be used again (a week after they ended)."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=7)
    result = db.execute(
        RefreshToken.__table__.delete().where(  # type: ignore[attr-defined]
            (RefreshToken.expires_at < cutoff) | (RefreshToken.revoked_at < cutoff)
        )
    )
    db.commit()
    return result.rowcount  # type: ignore[attr-defined]
