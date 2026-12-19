"""The booking confirmation email: the e-ticket with its QR code, seats, time, place and a calendar file.

EXACTLY ONE EMAIL PER BOOKING, even though three things can confirm a payment (the pay call, the bank's
webhook, the sweeper) and the sweeper also retries. Before sending, we CLAIM the booking with one atomic
UPDATE ... WHERE confirmation_emailed_at IS NULL. Only the caller whose UPDATE changed a row sends; everyone
else sees 0 rows and stops. If the send fails, the claim is undone so the next sweep tries again.

NEVER BLOCKS PAYMENT. Sending happens after the payment is committed, in a background thread, and every error
is caught and logged. With no SMTP settings (the demo) nothing is sent and the ticket is still on the website.
Phone-only accounts have no email address; they see the ticket in "My bookings".
"""

import html
import logging
import threading
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, required
from app.models import Booking, Showtime, User
from app.services import ticket_service
from app.services.otp_delivery import DeliveryFailed, email_configured, smtp_send

log = logging.getLogger("tickets.email")

# Tests set this to False so the email is sent before the call returns.
RUN_IN_THREAD = True
# The sweeper only catches up on recent bookings, so turning email on later doesn't mail every old customer.
CATCH_UP_WINDOW = timedelta(days=1)


def _local(dt: datetime) -> datetime:
    try:
        return dt.astimezone(ZoneInfo(settings.display_timezone))
    except Exception:
        return dt


def build_message(booking: Booking, to: str) -> EmailMessage:
    st = booking.showtime
    code = required(booking.ticket_code, "ticket code")
    start = _local(st.starts_at)
    when = start.strftime("%a, %d %b %Y, %I:%M %p")
    seats = ", ".join(booking.seat_labels)
    total = f"Rs. {booking.total_cents / 100:,.2f}"
    link = ticket_service.ticket_url(code)
    directions = ticket_service.directions_url(st.theatre_name, st.city)
    brand = settings.otp_brand
    food = ", ".join(f"{x.qty} x {x.name}" for x in booking.snacks)
    food_text = f"Food: {food} (collect at the counter)\n" if food else ""

    msg = EmailMessage()
    msg["Subject"] = f"Your tickets: {st.movie_title} on {start.strftime('%d %b, %I:%M %p')}"
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg.set_content(
        f"Your booking is confirmed.\n\n"
        f"{st.movie_title}\n{when}\n{st.theatre_name}, {st.city} ({st.screen_name})\n"
        f"Seats: {seats}\n{food_text}Paid: {total}\n\n"
        f"Ticket code: {code}\nShow this at the entrance, or open: {link}\n\n"
        f"Directions: {directions}\n\n- {brand}\n"
    )
    e = html.escape  # movie and theatre names come from outside data: never trust them in HTML
    msg.add_alternative(
        f"""\
<!doctype html><html><body style="margin:0;background:#f2f2f2;font-family:Arial,Helvetica,sans-serif;color:#222">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" style="max-width:520px;background:#fff;border-radius:12px;overflow:hidden" cellpadding="0" cellspacing="0">
<tr><td style="background:#f84464;color:#fff;padding:16px 20px;font-size:18px;font-weight:bold">{e(brand)} &middot; Booking confirmed</td></tr>
<tr><td style="padding:20px">
  <div style="font-size:22px;font-weight:bold;margin-bottom:4px">{e(st.movie_title)}</div>
  <div style="color:#666">{e(when)}</div>
  <div style="color:#666;margin-bottom:12px">{e(st.theatre_name)}, {e(st.city)} &middot; {e(st.screen_name)}</div>
  <table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-top:1px dashed #ccc;border-bottom:1px dashed #ccc;margin:8px 0">
    <tr><td style="padding:10px 0;color:#666">Seats</td><td align="right" style="padding:10px 0;font-weight:bold">{e(seats)}</td></tr>
    {f'<tr><td style="padding:0 0 10px;color:#666">Food</td><td align="right" style="padding:0 0 10px">{e(food)}</td></tr>' if food else ""}
    <tr><td style="padding:0 0 10px;color:#666">Paid</td><td align="right" style="padding:0 0 10px;font-weight:bold">{e(total)}</td></tr>
  </table>
  <div style="text-align:center;margin:16px 0 4px"><img src="cid:ticket-qr" width="200" height="200" alt="Ticket QR code"></div>
  <div style="text-align:center;font-family:monospace;font-size:18px;letter-spacing:2px">{e(code)}</div>
  <div style="text-align:center;color:#666;font-size:13px;margin-bottom:16px">Show this QR code at the entrance.</div>
  <div style="text-align:center">
    <a href="{e(link)}" style="display:inline-block;background:#f84464;color:#fff;text-decoration:none;padding:10px 18px;border-radius:8px;margin:4px">Open ticket</a>
    <a href="{e(directions)}" style="display:inline-block;background:#333;color:#fff;text-decoration:none;padding:10px 18px;border-radius:8px;margin:4px">Directions</a>
  </div>
</td></tr></table>
<div style="color:#999;font-size:12px;margin-top:12px">The calendar file attached adds the show to your calendar.</div>
</td></tr></table></body></html>
""",
        subtype="html",
    )
    # The QR code as an inline image (cid:ticket-qr): most mail apps block images from links, not inline ones.
    required(msg.get_body(preferencelist=("html",)), "html part").add_related(
        ticket_service.qr_png(code), maintype="image", subtype="png", cid="<ticket-qr>"
    )
    msg.add_attachment(
        ticket_service.ics_for(booking).encode(),
        maintype="text",
        subtype="calendar",
        filename="ticket.ics",
        params={"method": "PUBLISH"},
    )
    return msg


def _address(db: Session, booking: Booking) -> str | None:
    return db.scalar(select(User.email).where(User.id == booking.user_id))


def send_confirmation(db: Session, booking_id: int, *, force: bool = False) -> bool:
    """Send the ticket email for one booking. Returns True if an email went out.
    force=True is the "email me my ticket again" button: it skips the once-only claim."""
    if not email_configured():
        return False
    booking = db.get(Booking, booking_id)
    if booking is None or booking.status != "confirmed" or not booking.ticket_code:
        return False
    to = _address(db, booking)
    if not to:
        return False  # phone-only account: nothing to send to
    now = datetime.now(UTC)
    if not force:
        result: CursorResult = db.execute(  # type: ignore[assignment]
            update(Booking)
            .where(Booking.id == booking_id, Booking.confirmation_emailed_at.is_(None))
            .values(confirmation_emailed_at=now)
        )
        claimed = result.rowcount
        db.commit()
        if not claimed:
            return False  # someone else already sent (or is sending) it
    try:
        smtp_send(build_message(booking, to))
    except DeliveryFailed:
        if not force:  # give the claim back so the sweeper tries again
            db.execute(update(Booking).where(Booking.id == booking_id).values(confirmation_emailed_at=None))
            db.commit()
        raise
    if force:
        booking.confirmation_emailed_at = now
        db.commit()
    return True


def _send_safely(booking_id: int) -> None:
    try:
        with SessionLocal() as db:
            send_confirmation(db, booking_id)
    except Exception:
        log.warning("confirmation email for booking %s not sent now; the sweeper will retry", booking_id)


def notify(booking_id: int) -> None:
    """Called right after a booking is confirmed. Never raises, never slows down the payment."""
    if not email_configured():
        return
    if RUN_IN_THREAD:
        threading.Thread(target=_send_safely, args=(booking_id,), name="ticket-email", daemon=True).start()
    else:
        _send_safely(booking_id)


def send_pending_confirmations(db: Session, now: datetime | None = None, limit: int = 50) -> int:
    """Sweeper: send emails for recently paid bookings that do not have one yet (the instant send failed,
    or the server restarted before it ran)."""
    if not email_configured():
        return 0
    now = now or datetime.now(UTC)
    ids = db.scalars(
        select(Booking.id)
        .join(User, User.id == Booking.user_id)
        .where(
            Booking.status == "confirmed",
            Booking.ticket_code.is_not(None),
            Booking.confirmation_emailed_at.is_(None),
            Booking.paid_at >= now - CATCH_UP_WINDOW,
            User.email.is_not(None),
        )
        .order_by(Booking.id)
        .limit(limit)
    ).all()
    sent = 0
    for booking_id in ids:
        try:
            sent += send_confirmation(db, booking_id)
        except DeliveryFailed:
            break  # the mail server is down: stop this round, try again next time
    return sent


# ---- "your movie starts soon" email --------------------------------------------------------------------------


def build_reminder(booking: Booking, to: str, now: datetime) -> EmailMessage:
    st = booking.showtime
    code = required(booking.ticket_code, "ticket code")
    minutes = max(1, int((st.starts_at - now).total_seconds() // 60) + 1)
    start = _local(st.starts_at)
    seats = ", ".join(booking.seat_labels)
    link = ticket_service.ticket_url(code)
    directions = ticket_service.directions_url(st.theatre_name, st.city)
    brand = settings.otp_brand
    e = html.escape  # movie and theatre names come from outside data: never trust them in HTML

    msg = EmailMessage()
    msg["Subject"] = f"{st.movie_title} starts in {minutes} minutes"
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg.set_content(
        f"Your movie is about to start. Have you reached {st.theatre_name}?\n\n"
        f"{st.movie_title}\nStarts at {start.strftime('%I:%M %p')} ({minutes} min from now)\n"
        f"{st.theatre_name}, {st.city} ({st.screen_name})\nSeats: {seats}\n\n"
        f"Your ticket: {link}\nTicket code: {code}\nDirections: {directions}\n\n- {brand}\n"
    )
    msg.add_alternative(
        f"""\
<!doctype html><html><body style="margin:0;background:#f2f2f2;font-family:Arial,Helvetica,sans-serif;color:#222">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" style="max-width:520px;background:#fff;border-radius:12px;overflow:hidden" cellpadding="0" cellspacing="0">
<tr><td style="background:#f84464;color:#fff;padding:16px 20px;font-size:18px;font-weight:bold">{e(brand)} &middot; Starting in {minutes} min</td></tr>
<tr><td style="padding:20px">
  <div style="font-size:22px;font-weight:bold;margin-bottom:4px">{e(st.movie_title)}</div>
  <div style="color:#666">Starts at {e(start.strftime("%I:%M %p"))}</div>
  <div style="color:#666;margin-bottom:12px">{e(st.theatre_name)}, {e(st.city)} &middot; {e(st.screen_name)}</div>
  <p>Have you reached the theatre? Seats: <strong>{e(seats)}</strong></p>
  <div style="text-align:center">
    <a href="{e(link)}" style="display:inline-block;background:#f84464;color:#fff;text-decoration:none;padding:10px 18px;border-radius:8px;margin:4px">Open ticket</a>
    <a href="{e(directions)}" style="display:inline-block;background:#333;color:#fff;text-decoration:none;padding:10px 18px;border-radius:8px;margin:4px">Directions</a>
  </div>
</td></tr></table></td></tr></table></body></html>
""",
        subtype="html",
    )
    return msg


def send_reminder_emails(db: Session, now: datetime | None = None, limit: int = 50) -> int:
    """Email owners of paid bookings whose show starts within `reminder_minutes`. Once per booking, using the
    same atomic claim as the confirmation email. Skipped for a booking made INSIDE that window: the person
    just paid, so a "starting soon" email a second later would only be noise."""
    if not email_configured():
        return 0
    now = now or datetime.now(UTC)
    window = timedelta(minutes=settings.reminder_minutes)
    ids = db.scalars(
        select(Booking.id)
        .join(Showtime, Showtime.id == Booking.showtime_id)
        .join(User, User.id == Booking.user_id)
        .where(
            Booking.status == "confirmed",
            Booking.ticket_code.is_not(None),
            Booking.reminder_emailed_at.is_(None),
            Booking.checked_in_at.is_(None),
            Showtime.starts_at > now,
            Showtime.starts_at <= now + window,
            (Booking.paid_at.is_(None)) | (Booking.paid_at <= Showtime.starts_at - window),
            User.email.is_not(None),
        )
        .order_by(Booking.id)
        .limit(limit)
    ).all()
    sent = 0
    for booking_id in ids:
        result: CursorResult = db.execute(  # type: ignore[assignment]
            update(Booking)
            .where(Booking.id == booking_id, Booking.reminder_emailed_at.is_(None))
            .values(reminder_emailed_at=now)
        )
        claimed = result.rowcount
        db.commit()
        if not claimed:
            continue  # another worker has it
        booking = db.get(Booking, booking_id)
        to = _address(db, booking) if booking else None
        try:
            if booking is None or not to:
                raise DeliveryFailed("no address")
            smtp_send(build_reminder(booking, to, now))
            sent += 1
        except DeliveryFailed:
            # give the claim back, so the next round tries again (while the show has not started)
            db.execute(update(Booking).where(Booking.id == booking_id).values(reminder_emailed_at=None))
            db.commit()
            break  # the mail server is down: stop this round
    return sent


# ---- refund email -------------------------------------------------------------------------------------------
# No "claim" column is needed: a refund is started exactly once per payment (the attempt flips to "refunded"
# under a row lock), and the caller sends this right after that single transition.

REFUND_REASONS = {
    "cancelled": "You cancelled this booking, so we are returning your payment.",
    "late": "Your payment reached us after the seats could no longer be held, so we are returning it in full.",
}


def build_refund(booking: Booking, to: str, amount_cents: int, reason: str) -> EmailMessage:
    st = booking.showtime
    start = _local(st.starts_at)
    amount = f"Rs. {amount_cents / 100:,.2f}"
    why = REFUND_REASONS.get(reason, REFUND_REASONS["cancelled"])
    brand = settings.otp_brand
    e = html.escape

    msg = EmailMessage()
    msg["Subject"] = f"Refund of {amount} for {st.movie_title}"
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg.set_content(
        f"{why}\n\nRefund: {amount}\n{st.movie_title}\n{start.strftime('%a, %d %b %Y, %I:%M %p')}\n"
        f"{st.theatre_name}, {st.city}\nSeats: {', '.join(booking.seat_labels)}\n\n"
        f"The money goes back to the card, UPI or bank account you paid with. Banks usually take 5 to 7 working "
        f"days to show it.\n\n- {brand}\n"
    )
    msg.add_alternative(
        f"""\
<!doctype html><html><body style="margin:0;background:#f2f2f2;font-family:Arial,Helvetica,sans-serif;color:#222">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" style="max-width:520px;background:#fff;border-radius:12px;overflow:hidden" cellpadding="0" cellspacing="0">
<tr><td style="background:#333;color:#fff;padding:16px 20px;font-size:18px;font-weight:bold">{e(brand)} &middot; Refund started</td></tr>
<tr><td style="padding:20px">
  <p>{e(why)}</p>
  <div style="font-size:22px;font-weight:bold;margin-bottom:4px">{e(amount)}</div>
  <div style="color:#666">{e(st.movie_title)} &middot; {e(start.strftime("%a, %d %b, %I:%M %p"))}</div>
  <div style="color:#666;margin-bottom:12px">{e(st.theatre_name)}, {e(st.city)} &middot; Seats {e(", ".join(booking.seat_labels))}</div>
  <p style="color:#666;font-size:14px">The money goes back to the card, UPI or bank account you paid with. Banks usually take 5 to 7 working days to show it.</p>
</td></tr></table></td></tr></table></body></html>
""",
        subtype="html",
    )
    return msg


def send_refund_notice(db: Session, booking_id: int, amount_cents: int, reason: str) -> bool:
    """Tell the owner a refund has started. Returns True if an email went out. Never raises."""
    if not email_configured():
        return False
    booking = db.get(Booking, booking_id)
    to = _address(db, booking) if booking else None
    if booking is None or not to:
        return False  # phone-only account
    try:
        smtp_send(build_refund(booking, to, amount_cents, reason))
        return True
    except DeliveryFailed:
        log.warning("refund email for booking %s not sent", booking_id)
        return False


def _refund_safely(booking_id: int, amount_cents: int, reason: str) -> None:
    try:
        with SessionLocal() as db:
            send_refund_notice(db, booking_id, amount_cents, reason)
    except Exception:
        log.warning("refund email for booking %s failed", booking_id)


def notify_refund(booking_id: int, amount_cents: int, reason: str) -> None:
    """Called right after a refund is started. Best effort, never raises, never slows the caller down."""
    if not email_configured():
        return
    if RUN_IN_THREAD:
        threading.Thread(
            target=_refund_safely, args=(booking_id, amount_cents, reason), name="refund-email", daemon=True
        ).start()
    else:
        _refund_safely(booking_id, amount_cents, reason)
