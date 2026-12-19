"""Admin-only read endpoints for the small admin UI (B5)."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.deps import require_admin
from app.models import Booking, LedgerEntry, PaymentAttempt, PricingRule, Screen, User
from app.schemas import (
    AdminBookingOut,
    DashboardOut,
    PricePreviewOut,
    PricingRuleIn,
    PricingRuleOut,
    RetryRefundOut,
    StuckPaymentRefundOut,
    StuckRefundsOut,
    StuckSplitRefundOut,
)
from app.services import payment_service, pricing_service, split_service, stats_service
from app.services.schedule_service import prices_for

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/bookings", response_model=list[AdminBookingOut])
def all_bookings(
    limit: int = 50,
    offset: int = 0,
    status: str | None = None,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    limit = max(1, min(limit, 200))
    stmt = select(Booking).order_by(Booking.id.desc()).limit(limit).offset(max(offset, 0))
    if status:
        stmt = stmt.where(Booking.status == status)
    return db.scalars(stmt).all()


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(days: int = 14, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Revenue and bookings per day, occupancy per show, top movies (see stats_service)."""
    return stats_service.dashboard(db, days)


# ---------- pricing rules ----------


def _out(rule: PricingRule) -> PricingRuleOut:
    out = PricingRuleOut.model_validate(rule)
    out.summary = pricing_service.describe(rule)
    return out


@router.get("/pricing-rules", response_model=list[PricingRuleOut])
def list_rules(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    return [_out(r) for r in db.scalars(select(PricingRule).order_by(PricingRule.id))]


@router.post("/pricing-rules", response_model=PricingRuleOut, status_code=status.HTTP_201_CREATED)
def create_rule(body: PricingRuleIn, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    rule = PricingRule(**body.model_dump())
    db.add(rule)
    db.commit()
    return _out(rule)


@router.put("/pricing-rules/{rule_id}", response_model=PricingRuleOut)
def update_rule(
    rule_id: int, body: PricingRuleIn, db: Session = Depends(get_db), _admin: User = Depends(require_admin)
):
    rule = db.get(PricingRule, rule_id)
    if rule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Rule not found")
    for k, v in body.model_dump().items():
        setattr(rule, k, v)
    db.commit()
    return _out(rule)


@router.delete("/pricing-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(rule_id: int, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    rule = db.get(PricingRule, rule_id)
    if rule is not None:
        db.delete(rule)
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/pricing-rules/preview", response_model=PricePreviewOut)
def preview(screen_id: int, starts_at: datetime, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """What a show on this screen at this time would cost with today's rules."""
    screen = db.get(Screen, screen_id)
    if screen is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Screen not found")
    base = prices_for(db, screen)
    priced = pricing_service.price_for(db, starts_at, base)
    return PricePreviewOut(base=base, final=priced.prices, note=priced.note)


@router.get("/refunds", response_model=StuckRefundsOut)
def stuck_refunds(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Refunds that were started but the bank has not confirmed for a while: the ones a person should look at.
    (The background job keeps retrying them; this page is for when it cannot get through.)"""
    minutes = settings.refund_stuck_after_minutes
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    attempts = db.execute(
        select(PaymentAttempt, User.email)
        .join(User, User.id == PaymentAttempt.user_id)
        .where(
            PaymentAttempt.status == "refunded",
            PaymentAttempt.refund_settled_at.is_(None),
            PaymentAttempt.refund_started_at < cutoff,
        )
        .order_by(PaymentAttempt.refund_started_at)
        .limit(200)
    ).all()
    entries = db.scalars(
        select(LedgerEntry)
        .where(LedgerEntry.gateway_done.is_(False), LedgerEntry.created_at < cutoff)
        .order_by(LedgerEntry.id)
        .limit(200)
    ).all()
    return StuckRefundsOut(
        threshold_minutes=minutes,
        payments=[
            StuckPaymentRefundOut(
                attempt_id=a.id,
                booking_id=a.booking_id,
                user_email=email,
                amount_cents=a.amount_cents,
                provider=a.provider,
                charge_id=a.charge_id,
                reason=a.failure_reason,
                failures=a.refund_failures,
                last_error=a.refund_error,
                since=a.refund_started_at,
            )
            for a, email in attempts
        ],
        split_money=[
            StuckSplitRefundOut(
                entry_id=e.id, kind=e.kind, share_id=e.share_id, amount_cents=e.amount_cents, since=e.created_at
            )
            for e in entries
        ],
    )


@router.post("/refunds/split/retry", response_model=RetryRefundOut)
def retry_split_refunds(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Make the waiting split-bill refunds now (friends' refunds and the booker's repayment)."""
    done = split_service.process_pending_ledger(db)
    return RetryRefundOut(result="refunded" if done else "failed")


@router.post("/refunds/{attempt_id}/retry", response_model=RetryRefundOut)
def retry_refund(attempt_id: int, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Try one stuck refund again now. It asks the bank first, so it can never refund the same payment twice."""
    try:
        return RetryRefundOut(result=payment_service.retry_refund(db, attempt_id))
    except payment_service.BookingNotPayable:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No refund is waiting for that payment") from None
