"""The "your movie starts soon" email (app/services/ticket_email.py: send_reminder_emails)."""

import email
from datetime import UTC, datetime, timedelta

import pytest

from app.config import settings
from app.models import Booking, Showtime
from app.services import ticket_email
from tests.conftest import book_seat_pending, make_showtime_with_seats, signup_and_login
from tests.test_otp_delivery import _MailSink


@pytest.fixture(autouse=True)
def _settings():
    keys = ["smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from", "smtp_starttls"]
    saved = {k: getattr(settings, k) for k in keys}
    settings.smtp_host = ""
    ticket_email.RUN_IN_THREAD = False
    yield
    ticket_email.RUN_IN_THREAD = True
    for k, v in saved.items():
        setattr(settings, k, v)


@pytest.fixture()
def mail():
    sink = _MailSink()
    settings.smtp_host, settings.smtp_port, settings.smtp_from = "127.0.0.1", sink.port, "no-reply@ticketshow.test"
    settings.smtp_starttls, settings.smtp_user = False, ""
    yield sink
    sink.close()


def _booking(client, db, minutes, who="fan@example.com", paid_minutes_before_show=120):
    """A paid booking whose show starts `minutes` from now, paid `paid_minutes_before_show` before it."""
    h = signup_and_login(client, who)
    st = make_showtime_with_seats(client, rows=1, seats_per_row=2)
    b = book_seat_pending(client, h, st["seats"][0]["id"])
    assert (
        client.post("/payments", json={"booking_id": b["id"]}, headers={**h, "Idempotency-Key": f"k-{who}"}).status_code
        == 201
    )
    starts = datetime.now(UTC) + timedelta(minutes=minutes)
    db.get(Showtime, st["showtime_id"]).starts_at = starts
    db.get(Booking, b["id"]).paid_at = starts - timedelta(minutes=paid_minutes_before_show)
    db.commit()
    return b["id"]


def test_reminder_email_goes_out_once_with_the_details(client, db, mail):
    booking_id = _booking(client, db, minutes=8)
    mail.messages.clear()
    assert ticket_email.send_reminder_emails(db) == 1
    msg = email.message_from_string(mail.messages[0])
    assert "starts in" in msg["Subject"] and "Test Movie" in msg["Subject"]
    text = msg.get_payload(0).get_payload(decode=True).decode()
    assert "Test Theatre" in text and "google.com/maps" in text and "/ticket/" in text
    assert ticket_email.send_reminder_emails(db) == 0  # never twice
    assert db.get(Booking, booking_id).reminder_emailed_at is not None


def test_not_too_early_not_after_start_not_unpaid_not_used(client, db, mail):
    _booking(client, db, minutes=30, who="early@example.com")
    _booking(client, db, minutes=-5, who="late@example.com")
    used = _booking(client, db, minutes=5, who="used@example.com")
    db.get(Booking, used).checked_in_at = datetime.now(UTC)
    h = signup_and_login(client, "unpaid@example.com")
    st = make_showtime_with_seats(client, rows=1, seats_per_row=2)
    book_seat_pending(client, h, st["seats"][0]["id"])
    db.get(Showtime, st["showtime_id"]).starts_at = datetime.now(UTC) + timedelta(minutes=5)
    db.commit()
    mail.messages.clear()
    assert ticket_email.send_reminder_emails(db) == 0 and mail.messages == []


def test_a_booking_made_inside_the_window_gets_no_reminder(client, db, mail):
    _booking(client, db, minutes=6, paid_minutes_before_show=4)  # paid 4 minutes before: they know
    mail.messages.clear()
    assert ticket_email.send_reminder_emails(db) == 0


def test_no_email_when_smtp_is_off(client, db):
    _booking(client, db, minutes=5)
    assert ticket_email.send_reminder_emails(db) == 0


def test_phone_only_account_is_skipped(client, db, mail):
    from app.models import User

    booking_id = _booking(client, db, minutes=5)
    b = db.get(Booking, booking_id)
    db.get(User, b.user_id).email = None
    db.commit()
    mail.messages.clear()
    assert ticket_email.send_reminder_emails(db) == 0


def test_a_failed_send_is_retried_next_round(client, db, mail, monkeypatch):
    from app.services.otp_delivery import DeliveryFailed

    booking_id = _booking(client, db, minutes=5)
    real = ticket_email.smtp_send

    def down(msg):
        raise DeliveryFailed("down")

    monkeypatch.setattr(ticket_email, "smtp_send", down)
    mail.messages.clear()
    assert ticket_email.send_reminder_emails(db) == 0
    assert db.get(Booking, booking_id).reminder_emailed_at is None  # claim given back
    monkeypatch.setattr(ticket_email, "smtp_send", real)
    assert ticket_email.send_reminder_emails(db) == 1


def test_two_workers_cannot_both_send(client, db, mail):
    from app.db import SessionLocal

    _booking(client, db, minutes=5)
    mail.messages.clear()
    with SessionLocal() as other:
        first = ticket_email.send_reminder_emails(other)
    second = ticket_email.send_reminder_emails(db)
    assert (first, second) == (1, 0)
    assert len(mail.messages) == 1


# ---- refund email ----------------------------------------------------------------------------------------


def test_cancelling_a_paid_booking_emails_the_refund(client, db, mail):
    h = signup_and_login(client, "refund@example.com")
    st = make_showtime_with_seats(client, rows=1, seats_per_row=2, price=10.0)
    b = book_seat_pending(client, h, st["seats"][0]["id"])
    assert (
        client.post("/payments", json={"booking_id": b["id"]}, headers={**h, "Idempotency-Key": "rk"}).status_code
        == 201
    )
    mail.messages.clear()
    assert client.delete(f"/bookings/{b['id']}", headers=h).status_code in (200, 204)
    assert len(mail.messages) == 1
    msg = email.message_from_string(mail.messages[0])
    assert msg["Subject"].startswith("Refund of Rs. 10.00") and "Test Movie" in msg["Subject"]
    assert "5 to 7 working days" in msg.get_payload(0).get_payload(decode=True).decode()
    client.delete(f"/bookings/{b['id']}", headers=h)  # cancelling again must not email again
    assert len(mail.messages) == 1


def test_cancelling_an_unpaid_booking_sends_no_refund_email(client, db, mail):
    h = signup_and_login(client, "unpaid2@example.com")
    st = make_showtime_with_seats(client, rows=1, seats_per_row=2)
    b = book_seat_pending(client, h, st["seats"][0]["id"])
    mail.messages.clear()
    client.delete(f"/bookings/{b['id']}", headers=h)
    assert mail.messages == []


def test_refund_email_is_skipped_without_smtp_or_an_address(client, db):
    from app.models import User

    booking_id = _booking(client, db, minutes=60)
    assert ticket_email.send_refund_notice(db, booking_id, 1000, "cancelled") is False  # smtp off
    settings.smtp_host, settings.smtp_port, settings.smtp_from = "127.0.0.1", 1, "no-reply@ticketshow.test"
    b = db.get(Booking, booking_id)
    db.get(User, b.user_id).email = None
    db.commit()
    assert ticket_email.send_refund_notice(db, booking_id, 1000, "cancelled") is False  # phone-only account
