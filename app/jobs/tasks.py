"""Jobs a worker executes. Each one opens its own DB session - it may run in
a different process than the one that enqueued it.
"""

from app.db import SessionLocal
from app.services.payment_service import expire_unpaid_bookings, reconcile_pending_attempts


def expire_unpaid_bookings_job() -> int:
    with SessionLocal() as db:
        reconcile_pending_attempts(db)  # first: finish payments whose webhook never came
        return expire_unpaid_bookings(db)


def send_due_reminders_job() -> int:
    from app.services.push_service import send_due_reminders
    from app.services.ticket_email import send_reminder_emails

    with SessionLocal() as db:
        return send_due_reminders(db) + send_reminder_emails(db)


def extend_schedule_job() -> int:
    from app.redis_client import get_redis
    from app.services.schedule_service import extend_schedule_if_due

    with SessionLocal() as db:
        return extend_schedule_if_due(db, get_redis())


def send_pending_confirmations_job() -> int:
    from app.services.ticket_email import send_pending_confirmations

    with SessionLocal() as db:
        return send_pending_confirmations(db)


def split_money_job() -> int:
    from app.services.split_service import run_split_jobs

    with SessionLocal() as db:
        return run_split_jobs(db)


def delete_old_sessions_job() -> int:
    from app.services.refresh_service import delete_expired

    with SessionLocal() as db:
        return delete_expired(db)
