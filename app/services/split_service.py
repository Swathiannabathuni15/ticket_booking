"""Split the bill (A5): after a booking is PAID, its owner splits the cost
with friends. Each friend pays their share through a signed, expiring link -
no account needed. With PAYMENT_PROVIDER=simulated the payment is a fake ledger entry; with razorpay it is
a real (test-mode) Razorpay payment, one order per share.

WHERE THE MONEY GOES (razorpay). The booker paid the whole price up front. Friends' shares are collected
by us too. To make the booker pay only their own part we REFUND THE BOOKER'S CARD what the friends paid
("reimburse"), but only AFTER THE SHOW STARTS. Why then: before the show, either side can still cancel, and
a split or booking cancelled after the booker was already refunded would leave us out of pocket. Cancelling
a paid booking is only possible until REFUND_CUTOFF_MINUTES before the show, so cancellation and
reimbursement can never both happen. Before the show, everything is simply held and refunded as it was paid.

MONEY IS INTEGER CENTS. 10.00 / 3 can't be represented exactly, so equal
splits give everyone `total // n` cents and hand the leftover cents, one
each, to the first shares (so 1000 / 3 -> 334, 333, 333). Shares always add
up to the total exactly - that is checked, not assumed.

DOUBLE PAY: paying locks the share row, and ledger_entries has UNIQUE
(share_id, kind), so a second payment (double click, retry, two tabs) either
sees "paid" and returns the original result, or is rejected by Postgres.
"""

import logging
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import required
from app.models import (
    BillSplit,
    Booking,
    BookingSeat,
    LedgerEntry,
    PaymentAttempt,
    Showtime,
    ShowtimeSeat,
    SplitShare,
)
from app.security import ShareTokenExpired, ShareTokenInvalid, decode_share_token
from app.services import razorpay_gateway

log = logging.getLogger("split")


class SplitError(Exception):
    pass


class BookingNotFound(SplitError):
    pass


class NotYourBooking(SplitError):
    pass


class BookingNotPaid(SplitError):
    pass


class SplitAlreadyExists(SplitError):
    pass


class SplitNotFound(SplitError):
    pass


class BadShares(SplitError):
    """Wrong total, non-positive share, too many shares, ..."""


class ShareAlreadyPaid(SplitError):
    pass


class WrongProvider(SplitError):
    """The fake payment is switched off while Razorpay is the provider."""


class SplitLocked(SplitError):
    """The show has started and friends' money is being settled with the booker: too late to cancel."""


class SplitClosed(SplitError):
    """Split cancelled or its booking was cancelled - nothing to pay."""


class ShareLinkExpired(SplitError):
    pass


class ShareLinkInvalid(SplitError):
    pass


def booking_total_cents(db: Session, booking_id: int) -> int:
    """What the booking costs: seats + food - coupon. Every payment and every split starts from THIS number
    (same sum as Booking.total_cents)."""
    prices = db.scalars(
        select(ShowtimeSeat.price)
        .join(BookingSeat, BookingSeat.showtime_seat_id == ShowtimeSeat.id)
        .where(BookingSeat.booking_id == booking_id)
    ).all()
    seats = sum(int((Decimal(p) * 100).to_integral_value()) for p in prices)
    extras = db.execute(select(Booking.snacks_cents, Booking.discount_cents).where(Booking.id == booking_id)).one()
    return seats + extras[0] - extras[1]


def equal_shares(total_cents: int, n: int) -> list[int]:
    base, extra = divmod(total_cents, n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def _now() -> datetime:
    return datetime.now(UTC)


def create_split(
    db: Session,
    user_id: int,
    booking_id: int,
    friends: list[str],
    mode: str,
    custom_cents: list[int] | None,
    include_owner: bool,
) -> BillSplit:
    """`friends` are display names. With include_owner the owner is share #0
    (already paid - they covered the booking up front)."""
    try:
        booking = db.scalar(
            select(Booking).where(Booking.id == booking_id).with_for_update().execution_options(populate_existing=True)
        )
        if booking is None:
            raise BookingNotFound(booking_id)
        if booking.user_id != user_id:
            raise NotYourBooking(booking_id)
        if booking.status != "confirmed":
            raise BookingNotPaid(booking_id)
        if db.scalar(select(BillSplit.id).where(BillSplit.booking_id == booking_id)) is not None:
            raise SplitAlreadyExists(booking_id)

        names = (["You"] if include_owner else []) + friends
        n = len(names)
        if n < 1 or n > settings.split_max_shares:
            raise BadShares(f"Need between 1 and {settings.split_max_shares} shares")
        if not friends:
            raise BadShares("Add at least one friend")

        total = booking_total_cents(db, booking_id)
        if mode == "equal":
            amounts = equal_shares(total, n)
        else:
            if custom_cents is None or len(custom_cents) != n:
                raise BadShares(f"Provide exactly {n} amounts (one per share)")
            amounts = custom_cents
            if sum(amounts) != total:
                raise BadShares(f"Shares add up to {sum(amounts)} cents but the total is {total}")
        if any(a <= 0 for a in amounts):
            raise BadShares("Every share must be more than zero")

        split = BillSplit(booking_id=booking_id, total_cents=total, status="open")
        db.add(split)
        db.flush()
        for i, (name, amount) in enumerate(zip(names, amounts, strict=False)):
            owner = include_owner and i == 0
            share = SplitShare(
                split_id=split.id,
                name=name,
                amount_cents=amount,
                is_owner=owner,
                status="paid" if owner else "unpaid",
                nonce=secrets.token_hex(8),
                paid_at=_now() if owner else None,
            )
            db.add(share)
            db.flush()
            if owner:
                db.add(LedgerEntry(share_id=share.id, kind="payment", amount_cents=amount))
        _refresh_settled(split)
        db.commit()
        db.refresh(split)
        return split
    except IntegrityError as exc:  # two concurrent creates: the unique booking_id wins
        db.rollback()
        raise SplitAlreadyExists(booking_id) from exc
    except Exception:
        db.rollback()
        raise


def get_split(db: Session, user_id: int, booking_id: int) -> BillSplit:
    booking = db.get(Booking, booking_id)
    if booking is None:
        raise BookingNotFound(booking_id)
    if booking.user_id != user_id:
        raise NotYourBooking(booking_id)
    split = db.scalar(select(BillSplit).where(BillSplit.booking_id == booking_id))
    if split is None:
        raise SplitNotFound(booking_id)
    return split


def _refresh_settled(split: BillSplit) -> None:
    active = [s for s in split.shares if s.status != "cancelled"]
    if split.status == "open" and active and all(s.status == "paid" for s in active):
        split.status = "settled"


def cancel_split_in_txn(db: Session, split: BillSplit) -> None:
    """Close the split and refund paid shares (ledger entry, one per share).
    Caller owns the transaction. Idempotent."""
    if split.status == "cancelled":
        return
    split.status = "cancelled"
    for share in split.shares:
        if share.status == "paid" and not share.is_owner:
            # A real (Razorpay) refund is made right after commit by process_pending_ledger; until then the
            # entry says "money still to move", so a crash in between cannot lose it.
            db.add(
                LedgerEntry(
                    share_id=share.id,
                    kind="refund",
                    amount_cents=share.amount_cents,
                    gateway_done=share.provider != "razorpay",
                )
            )
        share.status = "cancelled"


def cancel_split(db: Session, user_id: int, booking_id: int) -> BillSplit:
    try:
        split = get_split(db, user_id, booking_id)
        db.execute(
            select(BillSplit)
            .where(BillSplit.id == split.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if required(db.get(Booking, split.booking_id), "booking").showtime.starts_at <= _now():
            raise SplitLocked(split.id)  # friends' money is being settled with the booker: too late
        cancel_split_in_txn(db, split)
        db.commit()
    except Exception:
        db.rollback()
        raise
    process_pending_ledger(db)  # give real money back now (the sweeper retries anything that fails)
    return split


def cancel_split_for_booking_in_txn(db: Session, booking_id: int) -> None:
    """Hook for booking cancellation: the booking is gone, so the split is too."""
    split = db.scalar(select(BillSplit).where(BillSplit.booking_id == booking_id))
    if split is not None:
        cancel_split_in_txn(db, split)


def resolve_share(db: Session, token: str, lock: bool = False) -> SplitShare:
    """Verify the signed link and load its share. Raises ShareLinkInvalid /
    ShareLinkExpired. A valid signature with the wrong nonce is invalid."""
    try:
        share_id, nonce = decode_share_token(token)
    except ShareTokenExpired as exc:
        raise ShareLinkExpired from exc
    except ShareTokenInvalid as exc:
        raise ShareLinkInvalid from exc
    stmt = select(SplitShare).where(SplitShare.id == share_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    share = db.scalar(stmt)
    if share is None or not secrets.compare_digest(share.nonce, nonce):
        raise ShareLinkInvalid
    return share


def pay_share(db: Session, token: str) -> tuple[SplitShare, bool]:
    """Pay a share via its link. Returns (share, newly_paid). Paying an
    already-paid share is a no-op that returns (share, False)."""
    if settings.payment_provider != "simulated":
        raise WrongProvider(settings.payment_provider)  # the fake payment would be free money
    try:
        share = resolve_share(db, token, lock=True)
        split = required(
            db.scalar(
                select(BillSplit)
                .where(BillSplit.id == share.split_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ),
            "split",
        )
        booking = required(db.get(Booking, split.booking_id), "booking")
        if share.status == "paid":
            db.rollback()
            return share, False
        if share.status == "cancelled" or split.status == "cancelled" or booking.status != "confirmed":
            raise SplitClosed(share.id)
        db.add(LedgerEntry(share_id=share.id, kind="payment", amount_cents=share.amount_cents))
        share.status = "paid"
        share.paid_at = _now()
        db.flush()
        db.refresh(split)
        _refresh_settled(split)
        db.commit()
        return share, True
    except IntegrityError:
        db.rollback()
        share = resolve_share(db, token)
        if share.status == "paid":
            return share, False
        raise
    except Exception:
        db.rollback()
        raise


# ------------------------------------------------------------------ real money (Razorpay)


def start_share_order(db: Session, token: str) -> tuple[SplitShare, dict]:
    """Step 1 for a friend: the Razorpay order for their share, saved in our database BEFORE the payment
    window opens. Asking again (a double click, a reload) returns the SAME order. Returns (share, order)."""
    try:
        share = resolve_share(db, token, lock=True)
        split = required(
            db.scalar(
                select(BillSplit)
                .where(BillSplit.id == share.split_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ),
            "split",
        )
        booking = required(db.get(Booking, split.booking_id), "booking")
        if share.status == "paid":
            raise ShareAlreadyPaid(share.id)
        if share.status == "cancelled" or split.status == "cancelled" or booking.status != "confirmed":
            raise SplitClosed(share.id)
        if share.gateway_order_id is None:
            order = razorpay_gateway.create_order(
                share.amount_cents, receipt=f"sh{share.id}", notes={"share_id": str(share.id)}
            )
            share.gateway_order_id = order["id"]
            share.provider = "razorpay"
        db.commit()
    except Exception:
        db.rollback()
        raise
    return share, {"id": share.gateway_order_id, "amount": share.amount_cents, "currency": razorpay_gateway.CURRENCY}


def settle_share_payment(db: Session, share_id: int, payment_id: str) -> SplitShare:
    """Razorpay says this share's payment went through. Safe to call any number of times, from the browser
    confirmation, the webhook or both. If the share can no longer be paid (the split or booking was
    cancelled meanwhile) the money is refunded instead."""
    try:
        share = required(
            db.scalar(
                select(SplitShare)
                .where(SplitShare.id == share_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ),
            "share",
        )
        split = required(
            db.scalar(
                select(BillSplit)
                .where(BillSplit.id == share.split_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ),
            "split",
        )
        booking = required(db.get(Booking, split.booking_id), "booking")
        if share.status == "paid":
            db.commit()
            return share
        share.gateway_payment_id = payment_id
        share.provider = "razorpay"
        if share.status == "cancelled" or split.status == "cancelled" or booking.status != "confirmed":
            has_refund = db.scalar(
                select(LedgerEntry.id).where(LedgerEntry.share_id == share.id, LedgerEntry.kind == "refund")
            )
            if has_refund is None:
                db.add(
                    LedgerEntry(share_id=share.id, kind="refund", amount_cents=share.amount_cents, gateway_done=False)
                )
            share.status = "cancelled"
        else:
            db.add(LedgerEntry(share_id=share.id, kind="payment", amount_cents=share.amount_cents))
            share.status = "paid"
            share.paid_at = _now()
            db.flush()
            db.refresh(split)
            _refresh_settled(split)
        db.commit()
    except Exception:
        db.rollback()
        raise
    process_pending_ledger(db)
    return share


def settle_splits(db: Session, now: datetime | None = None) -> int:
    """Once a show has started, queue the refund of the booker's card for what their friends paid
    ("reimburse"; see the module docstring for why only then). One ledger row per share (UNIQUE share+kind),
    so running this again and again, or from two workers, queues each share once. Returns shares queued."""
    now = now or _now()
    queued = 0
    shares = db.scalars(
        select(SplitShare)
        .join(BillSplit, BillSplit.id == SplitShare.split_id)
        .join(Booking, Booking.id == BillSplit.booking_id)
        .join(Showtime, Showtime.id == Booking.showtime_id)
        .where(
            SplitShare.status == "paid",
            SplitShare.is_owner.is_(False),
            BillSplit.status != "cancelled",
            Booking.status == "confirmed",
            Showtime.starts_at <= now,
            ~select(LedgerEntry.id)
            .where(LedgerEntry.share_id == SplitShare.id, LedgerEntry.kind == "reimburse")
            .exists(),
        )
        .limit(200)
    ).all()
    for share in shares:
        try:
            db.add(
                LedgerEntry(
                    share_id=share.id,
                    kind="reimburse",
                    amount_cents=share.amount_cents,
                    gateway_done=share.provider != "razorpay",  # a fake-ledger share has no real money to move
                )
            )
            db.commit()
            queued += 1
        except IntegrityError:
            db.rollback()
    if queued:
        process_pending_ledger(db)
    return queued


def _ledger_payment_id(db: Session, entry: LedgerEntry, share: SplitShare) -> str | None:
    """Which Razorpay payment a ledger entry is refunded against."""
    if entry.kind == "refund":
        return share.gateway_payment_id  # the friend's own payment
    split = db.get(BillSplit, share.split_id)
    attempt = db.scalar(
        select(PaymentAttempt).where(
            PaymentAttempt.booking_id == (split.booking_id if split else -1),
            PaymentAttempt.provider == "razorpay",
            PaymentAttempt.charge_id.is_not(None),
        )
    )
    return attempt.charge_id if attempt else None  # the booker's payment


def process_pending_ledger(db: Session, limit: int = 50) -> int:
    """Make the real Razorpay refunds that ledger entries are waiting for. Safe to run from several workers
    (a row is skipped while another worker has it) and any number of times: before refunding it looks for a
    refund already tagged with this entry's id, so a crash between "Razorpay refunded" and "we noted it"
    does not refund twice. Returns entries finished."""
    done, skipped = 0, [-1]
    for _ in range(limit):
        entry = db.scalar(
            select(LedgerEntry)
            .where(LedgerEntry.gateway_done.is_(False), LedgerEntry.id.not_in(skipped))
            .order_by(LedgerEntry.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if entry is None:
            break
        share = required(db.get(SplitShare, entry.share_id), "share")
        payment_id = _ledger_payment_id(db, entry, share)
        if payment_id is None:
            log.error("ledger entry %s (%s) has no Razorpay payment to refund against", entry.id, entry.kind)
            skipped.append(entry.id)
            db.rollback()
            continue
        try:
            tag = str(entry.id)
            existing = razorpay_gateway.payment_refunds(payment_id)
            if not any(isinstance(r.get("notes"), dict) and r["notes"].get("ledger_id") == tag for r in existing):
                razorpay_gateway.refund(payment_id, entry.amount_cents, notes={"ledger_id": tag})
        except (razorpay_gateway.GatewayUnavailable, razorpay_gateway.NotConfigured):
            skipped.append(entry.id)
            db.rollback()
            continue
        entry.gateway_done = True
        db.commit()
        done += 1
    return done


def reconcile_share_orders(db: Session, limit: int = 100) -> int:
    """Safety net for a friend who paid but whose browser and webhook both went missing: ask Razorpay about
    shares that have an order but are still unpaid. (Recent shows only: each check is a call to Razorpay.)"""
    since = _now() - timedelta(days=1)
    shares = db.scalars(
        select(SplitShare)
        .join(BillSplit, BillSplit.id == SplitShare.split_id)
        .join(Booking, Booking.id == BillSplit.booking_id)
        .join(Showtime, Showtime.id == Booking.showtime_id)
        .where(SplitShare.status == "unpaid", SplitShare.gateway_order_id.is_not(None), Showtime.starts_at > since)
        .limit(limit)
    ).all()
    fixed = 0
    for share in shares:
        try:
            payments = razorpay_gateway.order_payments(share.gateway_order_id or "")
        except (razorpay_gateway.GatewayUnavailable, razorpay_gateway.NotConfigured):
            continue
        captured = next((p for p in payments if p.get("status") == "captured"), None)
        if captured:
            settle_share_payment(db, share.id, captured["id"])
            fixed += 1
    return fixed


def run_split_jobs(db: Session) -> int:
    """The background round for split-bill money. Does nothing unless Razorpay is the provider."""
    if settings.payment_provider != "razorpay":
        return 0
    return reconcile_share_orders(db) + settle_splits(db) + process_pending_ledger(db)
