"""Coupons and food added at checkout (app/services/offers_service.py). Money tests use the in-memory Razorpay."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from app.models import Booking, Coupon, SnackItem
from app.services.split_service import booking_total_cents
from tests.conftest import admin_headers, book_seat_pending, make_showtime_with_seats, signup_and_login
from tests.test_razorpay import _booking, _order, bank  # noqa: F401

EXTRAS = "/api/v1/bookings/{}/extras"


def _admin(client):
    return admin_headers(client, "offers-admin@example.com")


def _snack(client, name="Popcorn", price=15000):
    r = client.post("/admin/snacks", json={"name": name, "price_cents": price}, headers=_admin(client))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _coupon(client, code="SAVE10", **over):
    body = {"code": code, "kind": "percent", "value": 10, **over}
    r = client.post("/admin/coupons", json=body, headers=_admin(client))
    assert r.status_code == 201, r.text
    return r.json()


def _put(client, h, bid, coupon=None, snacks=()):
    return client.put(
        EXTRAS.format(bid),
        headers=h,
        json={"coupon_code": coupon, "snacks": [{"snack_id": i, "qty": q} for i, q in snacks]},
    )


# ---------- the menu ----------


def test_the_menu_is_public_and_only_shows_active_items(client):
    a = _snack(client, "Popcorn")
    b = _snack(client, "Cola", 8000)
    client.put(
        f"/admin/snacks/{b}", json={"name": "Cola", "price_cents": 8000, "active": False}, headers=_admin(client)
    )
    assert [s["name"] for s in client.get("/snacks").json()] == ["Popcorn"]
    assert a != b


def test_only_admins_manage_the_menu_and_coupons(client):
    u = signup_and_login(client, "u@example.com")
    assert client.post("/admin/snacks", json={"name": "X", "price_cents": 100}, headers=u).status_code == 403
    assert (
        client.post("/admin/coupons", json={"code": "ABC", "kind": "flat", "value": 100}, headers=u).status_code == 403
    )
    assert client.get("/admin/coupons", headers=u).status_code == 403


# ---------- food ----------


def test_food_is_added_at_the_servers_prices_and_changes_the_total(client, db):
    h, bid = _booking(client, price=250)
    pop, cola = _snack(client, "Popcorn", 15000), _snack(client, "Cola", 8000)
    r = _put(client, h, bid, snacks=[(pop, 2), (cola, 1)])
    assert r.status_code == 200
    b = r.json()
    assert b["snacks_cents"] == 38000 and b["total_cents"] == 25000 + 38000
    assert [(s["name"], s["qty"], s["unit_price_cents"]) for s in b["snacks"]] == [
        ("Popcorn", 2, 15000),
        ("Cola", 1, 8000),
    ]
    assert booking_total_cents(db, bid) == b["total_cents"]  # the payment code sees the same number


def test_a_later_menu_change_does_not_change_a_booking_already_made(client):
    h, bid = _booking(client, price=250)
    pop = _snack(client, "Popcorn", 15000)
    _put(client, h, bid, snacks=[(pop, 1)])
    client.put(f"/admin/snacks/{pop}", json={"name": "Popcorn XL", "price_cents": 99900}, headers=_admin(client))
    mine = client.get("/bookings/me", headers=h).json()[0]
    assert mine["snacks"][0]["name"] == "Popcorn" and mine["total_cents"] == 40000


def test_putting_extras_again_replaces_them_and_empty_clears_them(client):
    h, bid = _booking(client, price=250)
    pop = _snack(client)
    _put(client, h, bid, snacks=[(pop, 3)])
    assert _put(client, h, bid, snacks=[(pop, 1)]).json()["snacks_cents"] == 15000
    cleared = _put(client, h, bid).json()
    assert cleared["snacks"] == [] and cleared["total_cents"] == 25000


def test_unknown_inactive_or_repeated_food_is_refused_and_nothing_changes(client):
    h, bid = _booking(client, price=250)
    pop = _snack(client)
    _put(client, h, bid, snacks=[(pop, 1)])
    assert _put(client, h, bid, snacks=[(99999, 1)]).status_code == 400
    assert _put(client, h, bid, snacks=[(pop, 1), (pop, 2)]).status_code == 422
    assert _put(client, h, bid, snacks=[(pop, 0)]).status_code == 422
    assert _put(client, h, bid, snacks=[(pop, 11)]).status_code == 422
    assert client.get("/bookings/me", headers=h).json()[0]["snacks_cents"] == 15000  # the failed tries changed nothing


def test_the_browser_cannot_send_its_own_price(client):
    h, bid = _booking(client, price=250)
    pop = _snack(client)
    r = client.put(EXTRAS.format(bid), headers=h, json={"snacks": [{"snack_id": pop, "qty": 1, "unit_price_cents": 1}]})
    assert r.status_code == 200 and r.json()["snacks_cents"] == 15000  # the extra field was ignored


# ---------- coupons ----------


def test_a_percent_coupon_takes_off_the_seat_total_only(client):
    h, bid = _booking(client, price=250)
    _coupon(client, "SAVE10", value=10)
    pop = _snack(client)
    b = _put(client, h, bid, coupon=" save10 ", snacks=[(pop, 1)]).json()  # case and spaces do not matter
    assert b["coupon_code"] == "SAVE10" and b["discount_cents"] == 2500  # 10% of 250.00, not of the food
    assert b["total_cents"] == 25000 + 15000 - 2500


def test_a_flat_coupon_and_the_cap_on_a_percent_coupon(client):
    h, bid = _booking(client, price=250)
    _coupon(client, "FLAT50", kind="flat", value=5000)
    _coupon(client, "BIG", value=50, max_discount_cents=3000)
    assert _put(client, h, bid, coupon="FLAT50").json()["discount_cents"] == 5000
    assert _put(client, h, bid, coupon="BIG").json()["discount_cents"] == 3000  # 50% would be 125.00, capped at 30.00


def test_a_coupon_can_never_take_a_booking_below_one_rupee(client):
    h, bid = _booking(client, price=250)
    _coupon(client, "FREE", kind="flat", value=999999)
    b = _put(client, h, bid, coupon="FREE").json()
    assert b["total_cents"] == 100


def test_invalid_codes_are_refused_with_a_reason(client):
    h, bid = _booking(client, price=250)
    now = datetime.now(UTC)
    _coupon(client, "LATER", valid_from=(now + timedelta(days=1)).isoformat())
    _coupon(
        client,
        "GONE",
        valid_until=(now - timedelta(days=1)).isoformat(),
        valid_from=(now - timedelta(days=5)).isoformat(),
    )
    _coupon(client, "BIGORDER", min_order_cents=100000)
    off = _coupon(client, "OFF")
    client.put(
        f"/admin/coupons/{off['id']}",
        headers=_admin(client),
        json={**{k: off[k] for k in ("code", "kind", "value")}, "active": False},
    )
    for code, words in [
        ("NOPE", "not valid"),
        ("LATER", "not active yet"),
        ("GONE", "expired"),
        ("BIGORDER", "at least"),
        ("OFF", "not valid"),
    ]:
        r = _put(client, h, bid, coupon=code)
        assert r.status_code == 400 and words in r.json()["detail"] and r.json()["code"] == "coupon_invalid", (
            code,
            r.text,
        )
    assert client.get("/bookings/me", headers=h).json()[0]["discount_cents"] == 0


def test_check_shows_the_discount_without_applying_it(client):
    h, bid = _booking(client, price=250)
    _coupon(client, "SAVE10", description="10% off")
    r = client.post("/coupons/check", headers=h, json={"booking_id": bid, "code": "save10"})
    assert r.json() == {"code": "SAVE10", "description": "10% off", "discount_cents": 2500}
    assert client.get("/bookings/me", headers=h).json()[0]["discount_cents"] == 0
    assert client.post("/coupons/check", headers=h, json={"booking_id": bid, "code": "NOPE"}).status_code == 400
    other = signup_and_login(client, "other@example.com")
    assert client.post("/coupons/check", headers=other, json={"booking_id": bid, "code": "SAVE10"}).status_code == 404


def test_one_use_per_person_and_a_cancelled_booking_gives_the_use_back(client):
    h, bid = _booking(client, price=250)
    _coupon(client, "ONCE")
    assert _put(client, h, bid, coupon="ONCE").status_code == 200
    assert _put(client, h, bid, coupon="ONCE").status_code == 200  # the same booking can re-apply its own code
    seat2 = make_showtime_with_seats(client, rows=1, seats_per_row=2, price=100)["seats"][0]["id"]
    second = book_seat_pending(client, h, seat2)["id"]
    r = _put(client, h, second, coupon="ONCE")
    assert r.status_code == 400 and "already used" in r.json()["detail"]
    client.delete(f"/bookings/{bid}", headers=h)  # cancelling the first frees the use
    assert _put(client, h, second, coupon="ONCE").status_code == 200


def test_replacing_a_coupon_gives_the_old_one_back(client):
    h, bid = _booking(client, price=250)
    a, _b = _coupon(client, "AAA"), _coupon(client, "BBB", value=20)
    _put(client, h, bid, coupon="AAA")
    assert _put(client, h, bid, coupon="BBB").json()["discount_cents"] == 5000
    admin = _admin(client)
    used = {c["code"]: c["used"] for c in client.get("/admin/coupons", headers=admin).json()}
    assert used == {"AAA": 0, "BBB": 1} and a["code"] == "AAA"


def test_the_last_use_of_a_coupon_goes_to_only_one_of_two_people_at_the_same_time(client):
    _coupon(client, "LAST", max_uses=1, per_user_limit=5)
    people = []
    for i in range(2):
        h, bid = _booking(client, email=f"racer{i}@example.com", price=250)
        people.append((h, bid))
    with ThreadPoolExecutor(2) as ex:
        codes = list(ex.map(lambda p: _put(client, p[0], p[1], coupon="LAST").status_code, people))
    assert sorted(codes) == [200, 400]


def test_admin_coupon_validation_and_duplicate_codes(client):
    admin = _admin(client)
    assert (
        client.post("/admin/coupons", headers=admin, json={"code": "PCT", "kind": "percent", "value": 150}).status_code
        == 422
    )
    assert (
        client.post(
            "/admin/coupons", headers=admin, json={"code": "BAD CODE", "kind": "flat", "value": 100}
        ).status_code
        == 422
    )
    assert (
        client.post("/admin/coupons", headers=admin, json={"code": "x", "kind": "flat", "value": 100}).status_code
        == 422
    )
    _coupon(client, "dup")
    assert (
        client.post("/admin/coupons", headers=admin, json={"code": "DUP", "kind": "flat", "value": 100}).status_code
        == 409
    )


# ---------- who may change what, and when ----------


def test_only_the_owner_can_change_extras_and_only_before_payment_starts(client, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    pop = _snack(client)
    other = signup_and_login(client, "other@example.com")
    assert _put(client, other, bid, snacks=[(pop, 1)]).status_code == 404
    assert _put(client, h, 99999).status_code == 404
    _put(client, h, bid, snacks=[(pop, 1)])
    assert _order(client, h, bid).status_code == 200  # payment starts: the price is now fixed
    r = _put(client, h, bid, snacks=[(pop, 5)])
    assert r.status_code == 409 and "price is fixed" in r.json()["detail"]


def test_a_cancelled_booking_cannot_take_extras(client):
    h, bid = _booking(client, price=250)
    client.delete(f"/bookings/{bid}", headers=h)
    assert _put(client, h, bid).status_code == 409


# ---------- the money is the same everywhere ----------


def test_razorpay_is_asked_for_exactly_seats_plus_food_minus_coupon_and_a_refund_returns_all_of_it(client, db, bank):  # noqa: F811
    h, bid = _booking(client, price=250)
    _coupon(client, "SAVE10")
    pop = _snack(client)
    b = _put(client, h, bid, coupon="SAVE10", snacks=[(pop, 2)]).json()
    expected = 25000 - 2500 + 30000
    assert b["total_cents"] == expected == booking_total_cents(db, bid)
    oid = _order(client, h, bid).json()["order_id"]
    assert bank.orders[oid]["amount"] == expected
    from tests.test_refunds_and_splits import _sig

    pay = bank.pay(oid)
    ok = client.post(
        "/api/v1/payments/razorpay/verify",
        headers=h,
        json={"razorpay_order_id": oid, "razorpay_payment_id": pay["id"], "razorpay_signature": _sig(oid, pay["id"])},
    )
    assert ok.status_code == 200
    assert client.delete(f"/api/v1/bookings/{bid}", headers=h).status_code == 200
    assert bank.refunds == [(pay["id"], expected)]  # everything comes back, food and all
    assert db.get(Booking, bid).total_cents == expected


def test_the_simulated_bank_charges_the_same_total(client, db):
    h = signup_and_login(client, "sim@example.com")
    seat = make_showtime_with_seats(client, rows=1, seats_per_row=2, price=100)["seats"][0]["id"]
    bid = book_seat_pending(client, h, seat)["id"]
    pop = _snack(client)
    _put(client, h, bid, snacks=[(pop, 1)])
    r = client.post("/payments", json={"booking_id": bid}, headers={**h, "Idempotency-Key": "sim1"})
    assert r.status_code == 201
    from app.models import PaymentAttempt

    assert db.query(PaymentAttempt).one().amount_cents == 10000 + 15000


def test_models_have_what_the_migration_made(db):
    assert db.query(Coupon).count() == 0 and db.query(SnackItem).count() == 0


def test_food_shows_on_the_ticket_and_in_the_email(client, db):
    import email
    import email.policy

    from app.config import settings
    from app.services import ticket_email
    from tests.test_otp_delivery import _MailSink

    sink = _MailSink()
    saved = (settings.smtp_host, settings.smtp_port, settings.smtp_from, settings.smtp_starttls, settings.smtp_user)
    settings.smtp_host, settings.smtp_port, settings.smtp_from = "127.0.0.1", sink.port, "no-reply@ticketshow.test"
    settings.smtp_starttls, settings.smtp_user = False, ""
    ticket_email.RUN_IN_THREAD = False
    try:
        h = signup_and_login(client, "food@example.com")
        seat = make_showtime_with_seats(client, rows=1, seats_per_row=2, price=100)["seats"][0]["id"]
        bid = book_seat_pending(client, h, seat)["id"]
        _put(client, h, bid, snacks=[(_snack(client), 2)])
        sink.messages.clear()
        assert (
            client.post("/payments", json={"booking_id": bid}, headers={**h, "Idempotency-Key": "f1"}).status_code
            == 201
        )
        msg = email.message_from_string(sink.messages[0], policy=email.policy.default)
        assert "Food: 2 x Popcorn" in msg.get_body(preferencelist=("plain",)).get_content()
        t = client.get(f"/bookings/{bid}/ticket", headers=h).json()
        assert t["snacks"][0]["name"] == "Popcorn" and t["total_cents"] == 10000 + 30000
    finally:
        ticket_email.RUN_IN_THREAD = True
        settings.smtp_host, settings.smtp_port, settings.smtp_from, settings.smtp_starttls, settings.smtp_user = saved
        sink.close()
