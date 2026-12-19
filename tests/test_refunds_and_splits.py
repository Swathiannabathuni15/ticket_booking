"""Refunds when a paid booking is cancelled, and split-bill shares paid through Razorpay (test mode):
friends pay real orders, are refunded if things are cancelled, and the booker's card is refunded what the
friends paid once the show has started. Razorpay is the in-memory fake from test_razorpay."""

from datetime import UTC, datetime, timedelta

from app.models import Booking, LedgerEntry, PaymentAttempt, SplitShare
from app.services import payment_service as pay_svc
from app.services import split_service as split_svc
from tests.conftest import book_seat_pending, make_showtime_with_seats, signup_and_login
from tests.test_razorpay import _booking, _captured_event, _order, _sig, _webhook, bank  # noqa: F401


def _pay_booking(client, bank, h, bid):  # noqa: F811
    """The booker pays through Razorpay: returns Razorpay's payment record."""
    oid = _order(client, h, bid).json()["order_id"]
    pay = bank.pay(oid)
    r = client.post(
        "/api/v1/payments/razorpay/verify",
        headers=h,
        json={"razorpay_order_id": oid, "razorpay_payment_id": pay["id"], "razorpay_signature": _sig(oid, pay["id"])},
    )
    assert r.status_code == 200, r.text
    return pay


def _start_in(db, bid, minutes):
    b = db.get(Booking, bid)
    b.showtime.starts_at = datetime.now(UTC) + timedelta(minutes=minutes)
    db.commit()


def _split(client, h, bid, friends=("Ravi", "Anu")):
    r = client.post(
        f"/api/v1/bookings/{bid}/split",
        headers=h,
        json={"friends": list(friends), "include_owner": True, "mode": "equal"},
    )
    assert r.status_code == 201, r.text
    return {s["name"]: s["link"].rsplit("/", 1)[1] for s in r.json()["shares"] if s["link"]}


def _share_order(client, token):
    return client.post(f"/api/v1/pay/share/{token}/razorpay/order")


def _friend_pays(client, bank, token):  # noqa: F811
    oid = _share_order(client, token).json()["order_id"]
    pay = bank.pay(oid)
    r = client.post(
        f"/api/v1/pay/share/{token}/razorpay/verify",
        json={"razorpay_order_id": oid, "razorpay_payment_id": pay["id"], "razorpay_signature": _sig(oid, pay["id"])},
    )
    assert r.status_code == 200, r.text
    return pay


# ---------- cancelling a paid booking refunds it ----------


def test_cancelling_a_paid_booking_refunds_the_money(client, db, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    pay = _pay_booking(client, bank, h, bid)
    r = client.delete(f"/api/v1/bookings/{bid}", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert bank.refunds == [(pay["id"], 25000)]
    a = db.query(PaymentAttempt).one()
    assert a.status == "refunded" and a.failure_reason == "booking cancelled by the customer"
    assert client.get(f"/api/v1/bookings/{bid}/ticket", headers=h).status_code == 409  # no ticket any more
    client.delete(f"/api/v1/bookings/{bid}", headers=h)  # cancelling twice does not refund twice
    assert len(bank.refunds) == 1


def test_a_paid_booking_cannot_be_cancelled_close_to_the_show_or_after_use(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    _start_in(db, bid, 30)  # inside the 60-minute cutoff
    r = client.delete(f"/api/v1/bookings/{bid}", headers=h)
    assert r.status_code == 409 and "60 minutes" in r.json()["detail"]
    assert client.get("/api/v1/bookings/me", headers=h).json()[0]["status"] == "confirmed" and bank.refunds == []
    _start_in(db, bid, 600)  # plenty of time again...
    b = db.get(Booking, bid)
    b.checked_in_at = datetime.now(UTC)  # ...but the ticket was already scanned at the door
    db.commit()
    r = client.delete(f"/api/v1/bookings/{bid}", headers=h)
    assert r.status_code == 409 and "already been used" in r.json()["detail"] and bank.refunds == []


def test_cancelling_an_unpaid_booking_refunds_nothing(client, bank):  # noqa: F811
    h, bid = _booking(client)
    assert client.delete(f"/api/v1/bookings/{bid}", headers=h).status_code == 200
    assert bank.refunds == []


def test_a_refund_that_fails_at_cancel_time_is_finished_by_the_sweeper(client, db, bank, monkeypatch):  # noqa: F811
    h, bid = _booking(client)
    pay = _pay_booking(client, bank, h, bid)
    bank.down = True
    assert client.delete(f"/api/v1/bookings/{bid}", headers=h).status_code == 200  # cancelling still works
    assert bank.refunds == []
    bank.down = False
    assert pay_svc.reconcile_pending_attempts(db) == 1
    assert bank.refunds == [(pay["id"], 25000)]
    assert pay_svc.reconcile_pending_attempts(db) == 0  # once only (the payment is now "refunded")


def test_the_fake_bank_refunds_on_cancel_too(client, db):
    h = signup_and_login(client, "fake@example.com")
    seat = make_showtime_with_seats(client, rows=1, seats_per_row=2, price=100)["seats"][0]["id"]
    bid = book_seat_pending(client, h, seat)["id"]
    assert (
        client.post("/api/v1/payments", json={"booking_id": bid}, headers={**h, "Idempotency-Key": "k"}).status_code
        == 201
    )
    assert client.delete(f"/api/v1/bookings/{bid}", headers=h).status_code == 200
    from app.models import GatewayCharge

    assert db.query(GatewayCharge).one().status == "refunded"


# ---------- friends pay their shares through Razorpay ----------


def test_a_friend_gets_one_order_for_their_share_and_pays_it(client, db, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)  # 25000 / 3 -> 8334, 8333, 8333 (the booker is share 0)
    a = _share_order(client, links["Ravi"]).json()
    assert a["amount"] == 8333 and a["key_id"] == "rzp_test_abc" and "secret" not in str(a).lower()
    assert _share_order(client, links["Ravi"]).json()["order_id"] == a["order_id"]  # same order every time
    assert len(bank.orders) == 2  # the booking's + this share's
    pay = bank.pay(a["order_id"])
    r = client.post(
        f"/api/v1/pay/share/{links['Ravi']}/razorpay/verify",
        json={
            "razorpay_order_id": a["order_id"],
            "razorpay_payment_id": pay["id"],
            "razorpay_signature": _sig(a["order_id"], pay["id"]),
        },
    )
    assert r.status_code == 200 and r.json()["status"] == "paid"
    share = db.query(SplitShare).filter(SplitShare.name == "Ravi").one()
    assert share.gateway_order_id == a["order_id"] and share.gateway_payment_id == pay["id"]
    assert db.query(LedgerEntry).filter(LedgerEntry.share_id == share.id, LedgerEntry.kind == "payment").count() == 1
    assert _share_order(client, links["Ravi"]).status_code == 409  # already paid


def test_the_fake_share_payment_is_off_with_razorpay_and_signatures_are_checked(client, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    assert client.post(f"/api/v1/pay/share/{links['Ravi']}").status_code == 400  # no free "demo" payments
    order = _share_order(client, links["Ravi"]).json()
    other = _share_order(client, links["Anu"]).json()
    pay = bank.pay(order["order_id"])
    url = f"/api/v1/pay/share/{links['Ravi']}/razorpay/verify"
    forged = {
        "razorpay_order_id": order["order_id"],
        "razorpay_payment_id": pay["id"],
        "razorpay_signature": "deadbeef",
    }
    assert client.post(url, json=forged).status_code == 400
    # a valid signature for ANOTHER share's order does not pay this share
    pay2 = bank.pay(other["order_id"])
    swapped = {
        "razorpay_order_id": other["order_id"],
        "razorpay_payment_id": pay2["id"],
        "razorpay_signature": _sig(other["order_id"], pay2["id"]),
    }
    assert client.post(url, json=swapped).status_code == 400
    assert client.post("/api/v1/pay/share/not-a-token/razorpay/order").status_code in (404, 410)


def test_a_share_is_settled_by_the_webhook_alone(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    oid = _share_order(client, links["Anu"]).json()["order_id"]
    r = _webhook(client, _captured_event(bank.pay(oid)), "evt_share")
    assert r.json()["result"] == "processed"
    assert _webhook(client, _captured_event(bank.pay(oid)), "evt_share").json()["result"] == "duplicate"
    assert db.query(SplitShare).filter(SplitShare.name == "Anu").one().status == "paid"
    wrong = _webhook(
        client, _captured_event(bank.pay(_share_order(client, links["Ravi"]).json()["order_id"], amount=5)), "evt_x"
    )
    assert wrong.json()["result"] == "amount_mismatch"


def test_the_sweeper_settles_a_share_whose_browser_and_webhook_were_lost(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    bank.pay(_share_order(client, links["Ravi"]).json()["order_id"])  # paid on Razorpay, we heard nothing
    assert split_svc.reconcile_share_orders(db) == 1
    assert db.query(SplitShare).filter(SplitShare.name == "Ravi").one().status == "paid"
    assert split_svc.reconcile_share_orders(db) == 0


# ---------- cancelling after friends paid ----------


def test_cancelling_the_split_refunds_the_friends_who_paid(client, db, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    friend = _friend_pays(client, bank, links["Ravi"])
    assert client.delete(f"/api/v1/bookings/{bid}/split", headers=h).status_code == 200
    assert bank.refunds == [(friend["id"], 8333)]  # only Ravi paid, only Ravi is refunded
    assert all(e.gateway_done for e in db.query(LedgerEntry).all())


def test_cancelling_the_booking_refunds_the_booker_and_every_friend(client, db, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    owner = _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    ravi, anu = _friend_pays(client, bank, links["Ravi"]), _friend_pays(client, bank, links["Anu"])
    assert client.delete(f"/api/v1/bookings/{bid}", headers=h).status_code == 200
    assert sorted(bank.refunds) == sorted([(owner["id"], 25000), (ravi["id"], 8333), (anu["id"], 8333)])


def test_a_friend_who_pays_after_the_split_was_cancelled_is_refunded(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    oid = _share_order(client, links["Ravi"]).json()["order_id"]  # the friend has the payment window open...
    client.delete(f"/api/v1/bookings/{bid}/split", headers=h)  # ...when the booker cancels the split
    pay = bank.pay(oid)
    assert _webhook(client, _captured_event(pay), "evt_late").json()["result"] == "processed"
    assert bank.refunds == [(pay["id"], 8333)]
    assert db.query(SplitShare).filter(SplitShare.name == "Ravi").one().status == "cancelled"


def test_a_refund_that_fails_is_retried_and_never_made_twice(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    friend = _friend_pays(client, bank, links["Ravi"])
    bank.down = True
    client.delete(f"/api/v1/bookings/{bid}/split", headers=h)
    assert bank.refunds == [] and db.query(LedgerEntry).filter(LedgerEntry.gateway_done.is_(False)).count() == 1
    bank.down = False
    assert split_svc.process_pending_ledger(db) == 1 and bank.refunds == [(friend["id"], 8333)]
    assert split_svc.process_pending_ledger(db) == 0
    # a crash after Razorpay refunded but before we noted it: the entry is still pending, the refund exists
    db.query(LedgerEntry).filter(LedgerEntry.kind == "refund").update({"gateway_done": False})
    db.commit()
    assert split_svc.process_pending_ledger(db) == 1
    assert len(bank.refunds) == 1  # found by its tag: NOT refunded a second time


# ---------- after the show starts ----------


def test_after_the_show_starts_the_bookers_card_is_refunded_what_friends_paid(client, db, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    owner = _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    _friend_pays(client, bank, links["Ravi"])
    _friend_pays(client, bank, links["Anu"])
    assert split_svc.settle_splits(db) == 0  # the show is in 2030: friends' money is simply held
    assert bank.refunds == []
    _start_in(db, bid, -5)  # the show has started
    assert split_svc.settle_splits(db) == 2
    assert bank.refunds == [(owner["id"], 8333), (owner["id"], 8333)]  # the booker now pays only their own part
    assert split_svc.settle_splits(db) == 0 and len(bank.refunds) == 2  # each share is reimbursed once
    # too late to undo it: cancelling would refund the friends a second time
    r = client.delete(f"/api/v1/bookings/{bid}/split", headers=h)
    assert r.status_code == 409 and "started" in r.json()["detail"]


def test_the_background_round_does_nothing_with_the_fake_bank(client, db):
    assert split_svc.run_split_jobs(db) == 0


# ---------- the admin "stuck refunds" view ----------


def _admin(client):
    from tests.conftest import admin_headers

    return admin_headers(client, "refund-admin@example.com")


def _age(db, minutes):
    """Pretend the refund started `minutes` ago (the page only lists ones that have waited a while)."""
    when = datetime.now(UTC) - timedelta(minutes=minutes)
    db.query(PaymentAttempt).filter(PaymentAttempt.status == "refunded").update({"refund_started_at": when})
    db.query(LedgerEntry).filter(LedgerEntry.gateway_done.is_(False)).update({"created_at": when})
    db.commit()


def test_a_refund_that_went_through_is_marked_settled_and_not_listed(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    client.delete(f"/api/v1/bookings/{bid}", headers=h)
    a = db.query(PaymentAttempt).one()
    assert a.refund_started_at is not None and a.refund_settled_at is not None and a.refund_failures == 0
    _age(db, 60)
    assert client.get("/api/v1/admin/refunds", headers=_admin(client)).json()["payments"] == []


def test_a_stuck_refund_is_listed_with_its_error_and_can_be_retried_once(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    pay = _pay_booking(client, bank, h, bid)
    bank.down = True
    client.delete(f"/api/v1/bookings/{bid}", headers=h)
    admin = _admin(client)
    # too fresh: the background job is still expected to handle it
    assert client.get("/api/v1/admin/refunds", headers=admin).json()["payments"] == []
    _age(db, 30)
    row = client.get("/api/v1/admin/refunds", headers=admin).json()["payments"][0]
    assert row["booking_id"] == bid and row["amount_cents"] == 25000 and row["failures"] >= 1
    assert "GatewayUnavailable" in row["last_error"] and row["charge_id"] == pay["id"]
    assert client.post(f"/api/v1/admin/refunds/{row['attempt_id']}/retry", headers=admin).json() == {"result": "failed"}
    bank.down = False
    assert client.post(f"/api/v1/admin/refunds/{row['attempt_id']}/retry", headers=admin).json() == {
        "result": "refunded"
    }
    assert bank.refunds == [(pay["id"], 25000)]
    # pressing it again must NOT refund twice: the bank already shows it as refunded
    assert client.post(f"/api/v1/admin/refunds/{row['attempt_id']}/retry", headers=admin).json() == {
        "result": "already_refunded"
    }
    assert len(bank.refunds) == 1
    assert client.get("/api/v1/admin/refunds", headers=admin).json()["payments"] == []


def test_the_sweeper_clears_the_flag_once_the_bank_has_the_money(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    bank.down = True
    client.delete(f"/api/v1/bookings/{bid}", headers=h)
    bank.down = False
    pay_svc.reconcile_pending_attempts(db)
    db.expire_all()
    assert db.query(PaymentAttempt).one().refund_settled_at is not None


def test_stuck_friend_refunds_are_listed_and_the_retry_button_finishes_them(client, db, bank):  # noqa: F811
    h, bid = _booking(client)
    _pay_booking(client, bank, h, bid)
    links = _split(client, h, bid)
    _friend_pays(client, bank, links["Ravi"])
    bank.down = True
    client.delete(f"/api/v1/bookings/{bid}/split", headers=h)
    _age(db, 30)
    admin = _admin(client)
    rows = client.get("/api/v1/admin/refunds", headers=admin).json()["split_money"]
    assert [r["kind"] for r in rows] == ["refund"]
    bank.down = False
    assert client.post("/api/v1/admin/refunds/split/retry", headers=admin).json() == {"result": "refunded"}
    assert client.get("/api/v1/admin/refunds", headers=admin).json()["split_money"] == []


def test_only_admins_can_see_or_retry_refunds(client, bank):  # noqa: F811
    user = signup_and_login(client, "nosy@example.com")
    assert client.get("/api/v1/admin/refunds", headers=user).status_code == 403
    assert client.post("/api/v1/admin/refunds/1/retry", headers=user).status_code == 403
    assert client.post("/api/v1/admin/refunds/split/retry", headers=user).status_code == 403
    assert client.post("/api/v1/admin/refunds/999/retry", headers=_admin(client)).status_code == 404
