"""Coupons and food, added to a booking at checkout.

WHEN. Extras are set on a booking that is still unpaid, BEFORE any payment attempt exists. The payment amount is
read from the booking when the attempt starts (and a Razorpay order is made for exactly that amount), so changing the
price after that would let someone pay one amount for another. Both this module and the payment code lock the booking
row first, so they take turns: either the extras are in before the attempt, or the extras are refused.

WHO DECIDES THE PRICE. The server. The browser sends a coupon code and snack ids with quantities; names and prices
come from our database (and are copied onto the booking, so a later menu change never alters it).

COUPONS
  - code matching ignores case and spaces; a code can be switched off, can have a start / end time, a minimum order,
    a total number of uses and a limit per person.
  - It discounts the SEAT total only. It never takes the booking below Rs 1 (Razorpay refuses orders under that).
  - Uses are counted on bookings that are not cancelled, with the coupon row locked while counting, so two people
    taking the last use at the same instant cannot both get it.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Booking, BookingSnack, Coupon, CouponRedemption, PaymentAttempt, SnackItem
from app.services.booking_service import BookingNotFound

MIN_PAYABLE_CENTS = 100  # Rs 1: Razorpay's smallest order
MAX_SNACK_QTY = 10


class OffersError(Exception):
    """Something the customer can fix. args[0] is the message to show."""


class CouponInvalid(OffersError):
    pass


class SnackInvalid(OffersError):
    pass


class ExtrasLocked(OffersError):
    pass


@dataclass
class Quote:
    coupon: Coupon
    discount_cents: int


def normalize(code: str) -> str:
    return "".join((code or "").split()).upper()


def _uses(db: Session, coupon_id: int, user_id: int | None = None, except_booking: int | None = None) -> int:
    q = (
        select(func.count(CouponRedemption.id))
        .join(Booking, Booking.id == CouponRedemption.booking_id)
        .where(CouponRedemption.coupon_id == coupon_id, Booking.status != "cancelled")
    )
    if user_id is not None:
        q = q.where(CouponRedemption.user_id == user_id)
    if except_booking is not None:
        q = q.where(CouponRedemption.booking_id != except_booking)
    return int(db.scalar(q) or 0)


def quote_coupon(
    db: Session,
    user_id: int,
    code: str,
    seats_cents: int,
    *,
    booking_id: int | None = None,
    now: datetime | None = None,
    lock: bool = False,
) -> Quote:
    """What `code` would take off a seat total of `seats_cents`. Raises CouponInvalid with a plain reason."""
    now = now or datetime.now(UTC)
    stmt = select(Coupon).where(Coupon.code == normalize(code))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    coupon = db.scalar(stmt)
    if coupon is None or not coupon.active:
        raise CouponInvalid("That code is not valid.")
    if coupon.valid_from and now < coupon.valid_from:
        raise CouponInvalid("That code is not active yet.")
    if coupon.valid_until and now > coupon.valid_until:
        raise CouponInvalid("That code has expired.")
    if seats_cents < coupon.min_order_cents:
        raise CouponInvalid(f"That code needs tickets worth at least Rs {coupon.min_order_cents / 100:,.2f}.")
    if coupon.max_uses is not None and _uses(db, coupon.id, except_booking=booking_id) >= coupon.max_uses:
        raise CouponInvalid("That code has been used up.")
    if _uses(db, coupon.id, user_id, except_booking=booking_id) >= coupon.per_user_limit:
        raise CouponInvalid("You have already used that code.")
    if coupon.kind == "percent":
        discount = seats_cents * coupon.value // 100
        if coupon.max_discount_cents is not None:
            discount = min(discount, coupon.max_discount_cents)
    else:
        discount = coupon.value
    discount = max(0, min(discount, seats_cents - MIN_PAYABLE_CENTS))
    if discount <= 0:
        raise CouponInvalid("That code gives no discount on this order.")
    return Quote(coupon, discount)


def set_extras(
    db: Session, user_id: int, booking_id: int, coupon_code: str | None, snack_orders: list[tuple[int, int]]
) -> Booking:
    """Replace the coupon and food on an unpaid booking. `snack_orders` is [(snack_id, qty)]. All or nothing."""
    try:
        booking = db.scalar(
            select(Booking).where(Booking.id == booking_id).with_for_update().execution_options(populate_existing=True)
        )
        if booking is None or booking.user_id != user_id:
            raise BookingNotFound(booking_id)  # not yours looks the same as not there
        if booking.status != "pending_payment":
            raise ExtrasLocked("Food and offers can only be changed on a booking that is waiting for payment.")
        started = db.scalar(
            select(PaymentAttempt.id).where(
                PaymentAttempt.booking_id == booking_id, PaymentAttempt.status.in_(("pending", "succeeded"))
            )
        )
        if started is not None:
            raise ExtrasLocked(
                "Payment has already started, so the price is fixed. Cancel this booking to start again."
            )

        # food: names and prices come from the menu, never from the browser
        menu = {
            s.id: s for s in db.scalars(select(SnackItem).where(SnackItem.id.in_([i for i, _ in snack_orders]))).all()
        }
        lines = []
        for snack_id, qty in snack_orders:
            item = menu.get(snack_id)
            if item is None or not item.active:
                raise SnackInvalid("One of those food items is no longer available.")
            lines.append(BookingSnack(snack_id=item.id, name=item.name, unit_price_cents=item.price_cents, qty=qty))
        booking.snacks.clear()
        db.flush()
        booking.snacks.extend(lines)
        booking.snacks_cents = sum(line.unit_price_cents * line.qty for line in lines)

        # coupon: replace any earlier one
        old = db.scalar(select(CouponRedemption).where(CouponRedemption.booking_id == booking_id))
        if old is not None:
            db.delete(old)
            db.flush()
        booking.discount_cents, booking.coupon_code = 0, None
        if coupon_code and coupon_code.strip():
            q = quote_coupon(db, user_id, coupon_code, booking.seats_cents, booking_id=booking_id, lock=True)
            db.add(
                CouponRedemption(
                    coupon_id=q.coupon.id, user_id=user_id, booking_id=booking_id, amount_cents=q.discount_cents
                )
            )
            booking.discount_cents, booking.coupon_code = q.discount_cents, q.coupon.code
        db.commit()
        return booking
    except Exception:
        db.rollback()
        raise
