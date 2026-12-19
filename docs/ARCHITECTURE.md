# How the system fits together

The one promise: **a seat is never sold twice.** Everything below exists to keep that promise, or to
keep the money honest. The diagrams render on GitHub.

## 1. The parts

```mermaid
flowchart LR
  B["Browser<br/>(React site)"]
  API["API<br/>(FastAPI)"]
  W["Worker + scheduler<br/>(background jobs)"]
  PG[("PostgreSQL<br/>the truth")]
  R[("Redis<br/>holds, rate limits,<br/>live messages")]
  RZ["Razorpay<br/>(payments)"]
  M["Email / push<br/>services"]

  B -- "HTTPS /api/v1" --> API
  B -. "live stream (SSE)" .- API
  API --> PG
  API --> R
  API -- "create order, refund" --> RZ
  RZ -- "signed webhook" --> API
  W --> PG
  W --> R
  W -- "ask about payments" --> RZ
  W --> M
```

| Part | Job | If it is down |
|---|---|---|
| PostgreSQL | Stores users, shows, seats, bookings, payments, money ledger. The final word. | Nothing works (correctly: we refuse rather than guess). |
| Redis | Seat holds, rate limits, one-time live tickets, live messages. | Holding and booking are refused (we **fail closed**). Live updates stop; the site falls back to slow polling. |
| API | Checks every rule and talks to the database. | Site is down. Paid money is safe: Razorpay's webhook is retried later. |
| Worker | Expires unpaid bookings, retries refunds, checks late payments, sends reminders. | Seats stay blocked a little longer; nothing is lost. |
| Razorpay | Takes the card. We never see card details. | No new payments; existing bookings and tickets still work. |

## 2. Choosing and holding seats (no double sale)

```mermaid
sequenceDiagram
  participant A as Person A
  participant API
  participant R as Redis
  participant DB as PostgreSQL
  A->>API: hold seats 12,13
  API->>R: one atomic script: take both seats or neither (expires in minutes)
  R-->>API: ok
  A->>API: book 12,13 (with a unique request key)
  API->>R: are the holds still mine?
  API->>DB: lock seat rows in a fixed order, check free, write booking
  Note over DB: a database rule also forbids two active<br/>bookings for one seat, even if our code had a bug
  DB-->>API: booking (pending payment)
  API-->>A: pay within 5 minutes
```

Three layers, each one a backstop for the one before:

1. **Redis hold** keeps people from fighting over a seat while they decide. It expires by itself.
2. **Row locks** (`SELECT ... FOR UPDATE`) make the final check-then-write atomic.
3. **A unique index** in the database makes a double sale impossible even if the code is wrong.

A **request key** on "book" and "pay" means a double click or a retry returns the first answer.

## 3. Paying (the browser may vanish at any moment)

```mermaid
sequenceDiagram
  participant B as Browser
  participant API
  participant DB as PostgreSQL
  participant RZ as Razorpay
  participant W as Worker
  B->>API: pay
  API->>RZ: create order (exact amount from OUR database)
  API->>DB: save order id BEFORE the customer sees anything
  B->>RZ: pays in Razorpay's window
  par three ways to learn the result, one repeat-safe step
    B->>API: order id + payment id + signature
  and
    RZ->>API: webhook (signed, event id remembered)
  and
    W->>RZ: sweeper asks "was this order paid?"
  end
  API->>DB: mark paid, issue ticket (safe to run twice)
  API-->>B: live message "your booking changed"
```

- The **amount** always comes from our database. A webhook with a different amount is refused.
- A **signature** is checked on both the browser's reply and the webhook. Each webhook **event id** is
  stored once, so a repeated delivery does nothing.
- If money arrives **after** the booking expired, it is **refunded**. A failed refund is retried and
  tagged, so it can never be refunded twice.
- **Cancel** a paid booking up to 60 minutes before the show (and never after check-in): the seats are
  freed and the money goes back.

## 4. Split bill

Each friend pays their own Razorpay order. Friends' money is held until the show starts, then the
booker's card is partly refunded (the "reimburse" step). If the split or booking is cancelled first,
every friend is refunded.

## 5. Live updates

```mermaid
flowchart LR
  E["Something changes<br/>(hold, booking, payment)"] --> P["publish to Redis"]
  P --> H["one subscription<br/>per server process"]
  H --> C1["Browser 1 (SSE)"]
  H --> C2["Browser 2 (SSE)"]
```

A message only says "something changed". The page then reloads from the normal API, so a lost message
can never show wrong data, only slightly old data. A slow poll covers holds that simply expire (those
send nothing). The private stream (your own bookings) needs a one-time 30-second ticket, because the
browser's stream cannot send a login header.

## 6. Staying signed in

```mermaid
sequenceDiagram
  participant B as Browser
  participant API
  participant DB as PostgreSQL
  B->>API: sign in (captcha asked only after 3 wrong passwords)
  API->>DB: store a HASH of a new refresh token (new "family")
  API-->>B: access token (15 min, kept in memory) + refresh cookie (HttpOnly)
  Note over B: ...15 minutes later, a call gets 401...
  B->>API: refresh (cookie + X-CSRF-Protection header)
  API->>DB: lock the token row, mark it used, store the next one
  API-->>B: new access token + new cookie, then the call is repeated
  Note over API,DB: an OLD cookie used again after a few seconds = copied:<br/>the whole family is cancelled
```

## 7. Background jobs

| Job | What it does |
|---|---|
| Expire unpaid | Cancels bookings past their pay-by time and frees the seats. |
| Payment sweeper | Asks Razorpay about orders we never heard back on; retries failed refunds. |
| Split money | Reimburses bookers after the show starts; retries pending ledger refunds. |
| Reminders | Browser push and an email, 10 minutes before the show, each once per booking. |
| Old sessions | Deletes sign-in cookies that ended a week ago. |

Jobs are written so that running them twice, or two workers running at once, is harmless.

## 8. What happens when things fail

| Failure | What the system does |
|---|---|
| Two people click the same seat together | One wins; the other is told the seat is taken. |
| Redis is down | Holds and bookings are refused. We do not sell on a guess. |
| Phone dies after paying | The webhook (or the sweeper) confirms the booking anyway. |
| Webhook delivered twice | The event id is already stored; nothing happens. |
| Someone posts a fake "paid" message | The signature check fails; refused. |
| Payment arrives after the seats expired | The money is refunded. |
| Our server crashes mid-refund | The refund is tagged, so the retry finds it and does not repeat it. |
| Browser's live stream drops | It reconnects with a new ticket and reloads the data. |
| Someone copies a sign-in cookie | The first reuse of an old cookie cancels that whole sign-in. |
| Someone guesses a password | After 3 misses a captcha is needed before the password is even checked. |

## 8b. Refunds, offers and food
- Every refund is tracked on its payment (started, settled, failures, last error). The sweeper retries
  unsettled ones, and the admin Refunds page shows the stuck ones.
- Offer code and food are set on the booking before any payment starts (the booking row is locked, and
  once a payment attempt exists the change is refused). Total = tickets + food - offer, the same sum in
  the booking, the split bill and the refund.

## 9. Where to look in the code

| Topic | File |
|---|---|
| Holds | `app/services/hold_service.py` |
| Booking, cancel, refund | `app/services/booking_service.py` |
| Payments, webhook, sweeper | `app/services/payment_service.py`, `app/services/razorpay_gateway.py` |
| Split bill | `app/services/split_service.py` |
| Live updates | `app/live.py`, `app/routers/live.py`, `frontend/src/live.ts` |
| Tickets and check-in | `app/services/ticket_service.py` |
| Sign-in cookies | `app/services/refresh_service.py`, `app/routers/auth.py`, `frontend/src/api.ts` |
| Captcha | `app/services/captcha.py`, `frontend/src/components/Captcha.tsx` |
| Reminder emails | `app/services/ticket_email.py` |
| Background jobs | `app/jobs/` |
| Settings and production checks | `app/config.py` |
