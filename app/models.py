"""Database tables.

MOVIE DOMAIN
    Movie, Theatre and Screen are catalogue data (admin-created, rarely
    changed). Showtime ties a movie to a screen at a time, with a price per
    seat type. ShowtimeSeat is generated once, when the showtime is created,
    from the screen's layout - one row per bookable seat at that showtime.
    The same physical seat is a DIFFERENT ShowtimeSeat at 6pm and at 9pm,
    which is exactly what lets two showings of the same movie, on the same
    screen, be booked independently without colliding.

BOOKING AND THE DOUBLE-BOOKING GUARD
    A Booking can now cover several seats (one order, Stage 2 onward), so
    there's no single seat_id on Booking any more - BookingSeat is the
    junction table, one row per seat in the order. The partial unique index
    that used to live on bookings(seat_id) now lives on
    booking_seats(showtime_seat_id). Postgres partial indexes can't look
    across tables, which is why BookingSeat.status is a denormalized COPY of
    its parent Booking.status - every place that changes a Booking's status
    (payment_service, booking_service.cancel_booking) must write the same
    status onto its BookingSeat rows in the same transaction. That copy is
    the price of getting the real backstop (Layer 2: a DB constraint that
    holds even if the app logic above it has a bug) on a child table.
"""

from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    # email OR phone identifies a user (phone users sign in with an OTP and
    # have no email); both are unique when present.
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), unique=True, index=True, nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Movie(Base):
    __tablename__ = "movies"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    duration_minutes: Mapped[int] = mapped_column()
    poster_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    genre: Mapped[str] = mapped_column(String(100), default="", server_default="")
    language: Mapped[str] = mapped_column(String(50), default="English", server_default="English")
    rating: Mapped[float | None] = mapped_column(Numeric(3, 1), nullable=True)
    # Not set = already showing. A date in the future = "coming soon" (not bookable yet).
    release_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The movie page: a short story, the main cast [{"name", "character"}] and the YouTube id of the trailer.
    overview: Mapped[str | None] = mapped_column(Text, nullable=True)
    cast_json: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    trailer_youtube_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def status(self) -> str:
        return "coming_soon" if self.release_date and self.release_date > date.today() else "now_showing"


class Coupon(Base):
    """An offer code. kind "percent": `value` is a percentage (capped by max_discount_cents); kind "flat": `value`
    is an amount in cents. It applies to the SEAT total only (not food) and never takes a booking below Rs 1."""

    __tablename__ = "coupons"
    __table_args__ = (CheckConstraint("kind IN ('percent', 'flat')", name="ck_coupon_kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)  # always upper case
    description: Mapped[str] = mapped_column(String(200), default="", server_default="")
    kind: Mapped[str] = mapped_column(String(10))
    value: Mapped[int] = mapped_column()
    max_discount_cents: Mapped[int | None] = mapped_column(nullable=True)
    min_order_cents: Mapped[int] = mapped_column(default=0, server_default="0")
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_uses: Mapped[int | None] = mapped_column(nullable=True)  # in total, across everyone
    per_user_limit: Mapped[int] = mapped_column(default=1, server_default="1")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CouponRedemption(Base):
    """A coupon used on a booking. UNIQUE booking_id: one coupon per booking. A use counts only while the booking is
    not cancelled, so an abandoned or cancelled booking gives the use back."""

    __tablename__ = "coupon_redemptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    coupon_id: Mapped[int] = mapped_column(ForeignKey("coupons.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), unique=True)
    amount_cents: Mapped[int] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SnackItem(Base):
    """A food or drink item the cinema sells with a ticket."""

    __tablename__ = "snack_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(200), default="", server_default="")
    price_cents: Mapped[int] = mapped_column()
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BookingSnack(Base):
    """One line of food on a booking. The name and price are COPIED at order time, so changing the menu later never
    changes what someone already bought."""

    __tablename__ = "booking_snacks"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    snack_id: Mapped[int | None] = mapped_column(ForeignKey("snack_items.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(100))
    unit_price_cents: Mapped[int] = mapped_column()
    qty: Mapped[int] = mapped_column()


class Review(Base):
    """One person's star rating (and optional words) for one movie. UNIQUE (movie, user): a second review from the
    same person replaces the first. Only someone who has a paid booking for a show of that movie that has already
    started can write one (see app/routers/reviews.py), so reviews come from people who could have watched it."""

    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint("movie_id", "user_id", name="uq_review_movie_user"),
        CheckConstraint("stars BETWEEN 1 AND 5", name="ck_review_stars"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    stars: Mapped[int] = mapped_column()
    body: Mapped[str] = mapped_column("text", String(1000), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Theatre(Base):
    __tablename__ = "theatres"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    screens: Mapped[list["Screen"]] = relationship(back_populates="theatre")


class Screen(Base):
    """`layout` is a list of rows, each `{"row": "A", "seats": [...]}` where
    `seats` is a list of seat types (e.g. "regular", "premium") in column
    order, with `null` marking an aisle gap (no seat at that position).
    Column numbers used in ShowtimeSeat.seat_number are 1-based positions in
    THIS list, so a gap leaves a hole in the numbering rather than shifting
    later seats down - which is what lets a frontend later detect "there's an
    aisle after seat 6" just from the seat numbers present, without a
    separate x/y field.
    """

    __tablename__ = "screens"

    id: Mapped[int] = mapped_column(primary_key=True)
    theatre_id: Mapped[int] = mapped_column(ForeignKey("theatres.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    layout: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    theatre: Mapped[Theatre] = relationship(back_populates="screens")


class Showtime(Base):
    """`prices` maps seat type -> price (e.g. {"regular": 10.0, "premium":
    15.0}), used once, at creation, to stamp a price onto every
    ShowtimeSeat generated from the screen's layout. Changing `prices`
    afterwards does not retroactively change already-generated seats -
    same reasoning as a Seat's price not changing after it exists today.
    """

    __tablename__ = "showtimes"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexes: (movie, time) for a movie's upcoming shows, (screen, time) for the schedule's overlap
    # check, and time alone for "what's on in this window" (listings, dashboard).
    __table_args__ = (
        Index("ix_showtimes_movie_starts", "movie_id", "starts_at"),
        Index("ix_showtimes_screen_starts", "screen_id", "starts_at"),
        Index("ix_showtimes_starts_at", "starts_at"),
    )

    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id"))
    screen_id: Mapped[int] = mapped_column(ForeignKey("screens.id"))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    prices: Mapped[dict] = mapped_column(JSON)  # the BASE prices; seats carry the final ones
    # Which pricing rules changed the seat prices, e.g. "Weekend +20%". None = base prices.
    price_note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    movie: Mapped[Movie] = relationship()
    screen: Mapped[Screen] = relationship()
    seats: Mapped[list["ShowtimeSeat"]] = relationship(back_populates="showtime")

    @property
    def movie_title(self) -> str:
        return self.movie.title

    @property
    def screen_name(self) -> str:
        return self.screen.name

    @property
    def theatre_name(self) -> str:
        return self.screen.theatre.name

    @property
    def theatre_id(self) -> int:
        return self.screen.theatre_id

    @property
    def city(self) -> str:
        return self.screen.theatre.city


class ShowtimeSeat(Base):
    """One row per bookable seat at one showtime. `(showtime_id, row_label,
    seat_number)` is unique - the same identity a real showtime seat map has.
    This is the row `SELECT ... FOR UPDATE` locks during booking (Layer 1).
    """

    __tablename__ = "showtime_seats"
    # The unique (showtime, row, seat) index also serves "all seats of a showtime" (its first column),
    # so there is no separate showtime_id index to keep up to date on this, the biggest table.
    __table_args__ = (UniqueConstraint("showtime_id", "row_label", "seat_number", name="uq_seat_per_showtime"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    showtime_id: Mapped[int] = mapped_column(ForeignKey("showtimes.id"))
    row_label: Mapped[str] = mapped_column(String(5))
    seat_number: Mapped[int] = mapped_column()
    seat_type: Mapped[str] = mapped_column(String(20))
    price: Mapped[float] = mapped_column(Numeric(10, 2))

    showtime: Mapped[Showtime] = relationship(back_populates="seats")

    @property
    def label(self) -> str:
        return f"{self.row_label}{self.seat_number}"


class Booking(Base):
    """One order: a user, a showtime, a status, and the seats in
    `BookingSeat`. Two-step: `pending_payment` on creation, `confirmed` once
    POST /payments succeeds, or `cancelled` - either by the user or by the
    background job once `payment_due_at` passes unpaid (see
    app/services/payment_service.py and app/jobs/).
    """

    __tablename__ = "bookings"
    __table_args__ = (
        # Same user + same idempotency key = same booking (safe retries).
        UniqueConstraint("user_id", "idempotency_key", name="uq_user_idempotency_key"),
        # Small partial indexes for the background jobs and the dashboard: they only hold the rows
        # those queries look for, so they stay tiny and cheap however many bookings there are.
        Index("ix_bookings_unpaid_due", "payment_due_at", postgresql_where=text("status = 'pending_payment'")),
        Index("ix_bookings_paid_at", "paid_at", postgresql_where=text("status = 'confirmed'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    showtime_id: Mapped[int] = mapped_column(ForeignKey("showtimes.id"), index=True)
    # pending_payment | confirmed | cancelled
    status: Mapped[str] = mapped_column(String(20), default="pending_payment")
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # When an unpaid booking becomes cancellable by the sweep job. Only meaningful
    # while status == 'pending_payment'.
    payment_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # E-ticket (app/services/ticket_service.py): a random code issued when the booking is paid.
    # The QR code on the ticket points at it; scanning it at the door marks the ticket used.
    ticket_code: Mapped[str | None] = mapped_column(String(16), unique=True, index=True, nullable=True)
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmation_emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminder_emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Extras added at checkout (app/services/offers_service.py). The total to pay is
    # seat prices + snacks_cents - discount_cents, and it is fixed once a payment attempt exists.
    discount_cents: Mapped[int] = mapped_column(default=0, server_default="0")
    coupon_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    snacks_cents: Mapped[int] = mapped_column(default=0, server_default="0")

    seats: Mapped[list["BookingSeat"]] = relationship(back_populates="booking")
    snacks: Mapped[list["BookingSnack"]] = relationship(order_by="BookingSnack.id", cascade="all, delete-orphan")

    showtime: Mapped[Showtime] = relationship()
    attempts: Mapped[list["PaymentAttempt"]] = relationship(order_by="PaymentAttempt.id")

    @property
    def payment_status(self) -> str:
        """paid | processing (a charge is in flight / webhook awaited) | failed | unpaid"""
        if self.status == "confirmed":
            return "paid"
        # Only the simulated bank has a "charge in flight". A Razorpay attempt is "pending" from the moment
        # the order is created, i.e. while the customer is still choosing how to pay: that is "unpaid".
        if any(a.status == "pending" and a.provider == "simulated" for a in self.attempts):
            return "processing"
        if self.attempts and self.attempts[-1].status == "failed":
            return "failed"
        return "unpaid"

    @property
    def seats_cents(self) -> int:
        return sum(int(round(float(s.showtime_seat.price) * 100)) for s in self.seats)

    @property
    def total_cents(self) -> int:
        """What the customer pays: seats + food - coupon. (split_service.booking_total_cents is the same sum from SQL.)"""
        return self.seats_cents + self.snacks_cents - self.discount_cents

    @property
    def seat_labels(self) -> list[str]:
        return [s.showtime_seat.label for s in self.seats]

    @property
    def movie_title(self) -> str:
        return self.showtime.movie_title

    @property
    def theatre_name(self) -> str:
        return self.showtime.theatre_name

    @property
    def city(self) -> str:
        return self.showtime.city

    @property
    def starts_at(self) -> datetime:
        return self.showtime.starts_at

    @property
    def seat_ids(self) -> list[int]:
        """One booking can now cover several seats (Stage 2) - BookingOut
        reads this instead of a single seat_id."""
        return [s.showtime_seat_id for s in self.seats]


class BookingSeat(Base):
    """`status` is a denormalized copy of the parent Booking's status - see
    the module docstring for why. `showtime_seat_id` is unique while status
    is active: that partial index is Layer 2, the DB-level backstop against
    double-booking a seat, independent of whether the app code above it
    (booking_service.book_seat's row lock) has a bug.
    """

    __tablename__ = "booking_seats"
    __table_args__ = (
        Index(
            "uq_one_active_booking_seat_per_seat",
            "showtime_seat_id",
            unique=True,
            postgresql_where=text("status IN ('pending_payment', 'confirmed')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), index=True)
    showtime_seat_id: Mapped[int] = mapped_column(ForeignKey("showtime_seats.id"), index=True)
    # Mirrors Booking.status - see module docstring.
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    booking: Mapped[Booking] = relationship(back_populates="seats")
    showtime_seat: Mapped[ShowtimeSeat] = relationship()


class Payment(Base):
    """One row per successful payment. `booking_id` is unique: Postgres is
    the backstop against ever recording two payments for the same booking,
    the same role the partial unique index on booking_seats plays against
    double booking a seat - see payment_service.pay_booking.
    """

    __tablename__ = "payments"
    __table_args__ = (
        # Same user + same idempotency key = same payment (safe retries).
        UniqueConstraint("user_id", "idempotency_key", name="uq_payment_user_idempotency_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BillSplit(Base):
    """A paid booking's cost split between friends (A5). One split per
    booking (`booking_id` unique). Money is integer cents, never floats, so
    the shares can be made to add up to the total exactly.
    status: open | settled (every share paid) | cancelled
    """

    __tablename__ = "bill_splits"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), unique=True, index=True)
    total_cents: Mapped[int] = mapped_column()
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    booking: Mapped[Booking] = relationship()
    shares: Mapped[list["SplitShare"]] = relationship(back_populates="split", order_by="SplitShare.id")


class SplitShare(Base):
    """One person's part of a BillSplit. `nonce` is baked into the signed
    link; changing it would invalidate every link already handed out.
    status: unpaid | paid | cancelled
    """

    __tablename__ = "split_shares"

    id: Mapped[int] = mapped_column(primary_key=True)
    split_id: Mapped[int] = mapped_column(ForeignKey("bill_splits.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    amount_cents: Mapped[int] = mapped_column()
    is_owner: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(20), default="unpaid")
    nonce: Mapped[str] = mapped_column(String(32))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Real payments (Razorpay): the order made for this share (saved BEFORE the friend sees the payment
    # window, UNIQUE so an order belongs to exactly one share) and the payment that settled it.
    provider: Mapped[str] = mapped_column(String(20), default="simulated", server_default="simulated")
    gateway_order_id: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True)
    gateway_payment_id: Mapped[str | None] = mapped_column(String(60), nullable=True)

    split: Mapped[BillSplit] = relationship(back_populates="shares")


class LedgerEntry(Base):
    """The fake ledger: one row per money movement on a share. UNIQUE
    (share_id, kind) is the database backstop against charging a share twice,
    the same pattern as payments.booking_id.
    kind: payment | refund | reimburse
      payment   - a friend paid their share
      refund    - a paid share is given back to the friend (split or booking cancelled)
      reimburse - after the show starts, the booker's card is refunded what friends paid, so the booker
                  ends up paying only their own part
    `gateway_done` is False while a REAL money movement (a Razorpay refund) is still to be made or confirmed;
    the sweeper (split_service.process_pending_ledger) finishes those.
    """

    __tablename__ = "ledger_entries"
    __table_args__ = (
        UniqueConstraint("share_id", "kind", name="uq_ledger_share_kind"),
        Index("ix_ledger_gateway_pending", "id", postgresql_where=text("gateway_done = false")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    share_id: Mapped[int] = mapped_column(ForeignKey("split_shares.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    amount_cents: Mapped[int] = mapped_column()
    gateway_done: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PaymentAttempt(Base):
    """One try at paying a booking. Written (as `pending`) BEFORE the bank is
    called, so a crash or a lost reply never leaves us without a record of
    what we asked the bank to do. `idempotency_key` is the client's UUID;
    `gateway_key` ("<user_id>:<uuid>") is what the bank sees, so two users'
    keys can never collide there.
    status: pending | succeeded | failed | refunded
    """

    __tablename__ = "payment_attempts"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_attempt_user_key"),
        Index("ix_attempts_pending_created", "created_at", postgresql_where=text("status = 'pending'")),  # sweeper
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    gateway_key: Mapped[str] = mapped_column(String(140), unique=True)
    amount_cents: Mapped[int] = mapped_column()
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # Who handled the money: "simulated" or "razorpay". Decides where a refund goes.
    provider: Mapped[str] = mapped_column(String(20), default="simulated", server_default="simulated")
    # Razorpay's ORDER id ("order_..."), saved BEFORE the customer sees the payment window. UNIQUE, so one
    # order belongs to exactly one attempt, and a webhook can always be matched back to it.
    gateway_order_id: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True)
    # The bank's payment id ("pay_..." for Razorpay), set when the money moved. Used to refund.
    charge_id: Mapped[str | None] = mapped_column(String(60), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # For a "refunded" attempt: when the bank confirmed the money was returned. Still empty after a few minutes
    # means the refund is stuck: the admin "Refunds" page lists those. (refund_failures counts the tries that failed.)
    refund_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refund_settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refund_failures: Mapped[int] = mapped_column(default=0, server_default="0")
    refund_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class GatewayCharge(Base):
    """THE BANK'S OWN RECORDS (simulated). In real life this table lives in
    the payment provider's system, not ours; it is here only so the demo can
    show what a bank does: one charge per idempotency key, ever.
    status: succeeded | failed | refunded
    """

    __tablename__ = "gateway_charges"

    id: Mapped[int] = mapped_column(primary_key=True)
    charge_id: Mapped[str] = mapped_column(String(60), unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(140), unique=True)
    amount_cents: Mapped[int] = mapped_column()
    status: Mapped[str] = mapped_column(String(20))
    failure_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebhookEvent(Base):
    """Every webhook event id we have processed. UNIQUE(event_id) is what makes
    a re-delivered webhook (banks retry!) harmless."""

    __tablename__ = "webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(80), unique=True)
    type: Mapped[str] = mapped_column(String(60))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PushSubscription(Base):
    """One browser/phone that agreed to get notifications (Web Push). `endpoint`
    is the push service's address for that device and is unique; p256dh/auth
    are the keys used to encrypt messages to it."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    endpoint: Mapped[str] = mapped_column(String(1000), unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReminderSent(Base):
    """One row per booking whose "starts soon" reminder was sent. UNIQUE
    booking_id is what stops a second worker (or a re-run) sending it twice."""

    __tablename__ = "reminders_sent"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), unique=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RefreshToken(Base):
    """One sign-in's long-lived "renewal ticket" (the cookie value). Only its HASH is stored, so a database leak
    does not hand out sessions. Every use swaps it for a new one in the same `family_id` (one family = one sign-in
    on one device); using an OLD one again means it was copied, so the whole family is cancelled.
    See app/services/refresh_service.py."""

    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    family_id: Mapped[str] = mapped_column(String(32), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    session_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # when the person really signed in
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PricingRule(Base):
    """A price change for shows at certain times, e.g. "Weekend +20%" or "Morning -15%".
    Rules are applied when a showtime is CREATED (app/services/pricing_service.py), so a price a
    customer has seen never changes under them. Several matching rules add up."""

    __tablename__ = "pricing_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    # Days of the week it applies on, Monday=0 .. Sunday=6. Empty = every day.
    days: Mapped[list] = mapped_column(JSON, default=list)
    # Local start-time window in minutes after midnight [start, end). None = any time.
    start_minute: Mapped[int | None] = mapped_column(nullable=True)
    end_minute: Mapped[int | None] = mapped_column(nullable=True)
    seat_type: Mapped[str | None] = mapped_column(String(30), nullable=True)  # None = every seat type
    percent: Mapped[int] = mapped_column()  # +20 = 20% dearer, -15 = 15% cheaper
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
