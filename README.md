# Ticket Booking

A movie ticket booking website. You pick a city, pick a movie, pick your seats, and pay.

**The one big promise: the same seat can never be sold to two people**, even when hundreds of people press "book" at the same second.

Built with Python (FastAPI), React, PostgreSQL and Redis.

## The extra things we added

These are the parts that go beyond a basic booking site.

1. **Split the bill with friends.** After you pay, send each friend a link. They pay their share without making an account. Shares always add up to the exact total, and if you cancel, friends who already paid get their money back.
2. **A payment that is safe even if the network breaks.** Every payment attempt gets its own unique ID. If your phone switches off right after you press Pay, you are never charged twice, and the bank tells our server the result by itself, so your booking still gets confirmed.
3. **See the view from your seat.** Hover over a seat (or long-press on a phone) to see a picture of what the screen looks like from there.
4. **Smart seat picking.** Choose how many seats you need and click once: a group of seats next to each other is selected. Or press **Best available** for a few real choices (best view, best value, cheapest). Each one shows how well you would see the screen, the price, where it sits on a tiny hall map, and the reasons. It also thinks about the awkward cases: your budget, aisle seats, not leaving one lonely empty seat beside you, never mixing price tiers, and what to do when nothing fits together.
5. **An AI assistant that can't spend your money.** Ask it to find a movie or hold seats. It has no way to pay, so even a trick can't make it charge you.
6. **Fair rate limits.** Limits are counted per person (email, phone number or account), not per internet address. Too many tries gets a "slow down" reply.
7. **Proven under load.** We tested 1,000 users fighting for 260 seats. Zero seats were double booked.
8. **Real notifications before your movie.** Turn on reminders once and you get a system notification (like any app) 10 minutes before a show you paid for, and an email too if you signed in with an email address and the server can send mail: "Have you reached the theatre?", with Directions and "I'm here" buttons. It works even when the website is closed.
9. **Directions to the theatre.** One tap opens Google Maps with the route from where you are, and a small map shows on your confirmed booking. No API key needed.
10. **Stay signed in.** Sign in once and you stay signed in for 30 days. Every time you open the site the 30 days start again.
11. **A real 3D hall.** Tap "View in 3D" to see the hall from your seat's real position and height (drag to look around), or switch to the whole-hall overview and tap any seat to sit there. Built from our own seat layout.
12. **A seat finder.** On a movie page, find the best free seats together in every upcoming show: centre seats only, not too close, a price cap, and morning, afternoon, evening or night.
13. **Always-current listings.** 10 cities with several theatres each, "Now showing" and "Coming soon" rows, and a rolling schedule that keeps the next few days stocked with showtimes.
14. **QR e-tickets and a confirmation email.** When you pay, you get a ticket with a QR code (in **My bookings**, under **E-ticket**). It shows the movie, time, theatre, seats and amount, with buttons for Email me, Add to calendar, Print and Directions. If your account has an email address and email is set up, the same ticket (QR code, calendar file and all) is emailed to you, exactly once. At the door, staff open **Admin > Check-in**, scan the QR code (or type the code under it) and get a big green ADMIT or red DO NOT ADMIT. A ticket can only be used once, even if two staff scan it at the same moment, and a cancelled booking's ticket stops working.
15. **Weekend and evening prices.** In **Admin > Pricing**, add rules like "Weekend +20%", "Evening 6pm to 11pm +10%" or "Morning shows -15%", for all seats or one seat type. Matching rules add up, and a "Try it" box shows what a show would cost. Rules set the price of new showtimes only, so a price someone has already seen never changes. The seat page shows a tag like "Weekend +20%".
16. **An admin dashboard.** **Admin > Dashboard** shows revenue, tickets sold, average ticket price and how many started bookings got paid, a bar chart per day for revenue and for bookings (or the same as a table), how full every show is, and the top movies. Only paid bookings count, and days follow the cinema's clock.

Also included: city picker, movie posters, Telugu movies, email or phone-code sign in, a small admin area, and a white page with a soft moving background.

**How it fits together:** see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (diagrams of holds, payments, live updates and failures).

## How to run it

You need Python 3.12, Node 22, PostgreSQL and Redis (Docker is the easy way to get the last two).

Open a terminal in the project folder and do these steps in order.

**1. Install Python packages**
```
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**2. Start PostgreSQL and Redis**
```
docker compose up -d
```
No Docker? Start them yourself and create two databases: `ticketdb` and `ticketdb_test`.

**3. Create the tables**
```
alembic upgrade head
```

**4. Start the backend** (leave this terminal open)
```
uvicorn app.main:app --reload --reload-dir app
```
It is working if http://localhost:8000/docs opens.

**5. Add demo movies** (new terminal, backend must be running)
```
source .venv/bin/activate
python scripts/seed_demo.py
python scripts/seed_telugu.py
```

Then give every city several theatres and stock the next few days with showtimes (this talks to the database directly, so the backend doesn't need to be running):
```
python scripts/seed_cities.py
```
Showtimes are generated, so they run out. Keep them coming with either of these:
```
python scripts/schedule_showtimes.py          # run it once a day (adds only what is missing)
```
or set `AUTO_SCHEDULE_DAYS=4` in `.env` and the server's background loop does it every hour.

**A current movie list (optional).** To pull "now playing in India" and "coming soon" from TMDB (the official free movie database; needs a free key, and some networks block it, so step 1 can run on another device):
```
TMDB_API_KEY=your-key python scripts/sync_catalog.py fetch catalog.json     # where TMDB opens
python scripts/sync_catalog.py apply catalog.json                           # where the app is
```
It adds new movies, fills in release dates, real runtimes, genres and ratings, and a future release date puts a movie under "Coming soon". It supplies the movie list only. Showtimes stay generated.

**Real posters (optional).** Posters are drawn from the movie title by default. To get the real ones, make a free account at themoviedb.org, create an API key (Settings > API), put it in your `.env` file as `TMDB_API_KEY=your-key`, and run:
```
python scripts/fetch_posters.py all --language Telugu
```
`--language Telugu` keeps it to the real Telugu releases. The made-up demo movies (Midnight Express and so on) share names with real films, so leave them alone.
It also fills in the real runtime, genre and rating. It only uses a poster when the match is certain (same title, right language, a 2026 release), and lists the ones it was unsure about, so you can set those by hand in the Admin page. Small regional films are often missing from TMDB. If your network blocks TMDB, the docs at the top of `scripts/fetch_posters.py` show how to do the lookup step on another device. The posters are linked from TMDB's image server, and the website footer carries the credit TMDB asks for.

**6. Start the website** (another new terminal)
```
cd frontend
npm install
npm run dev
```

**7. Open http://localhost:5173**

## Try it

1. Pick a city, then a movie and a showtime.
2. Choose how many seats, then click a seat.
3. Press **Pay**, sign in (with a phone number, the code is shown on screen), and pay.
4. On the payment page, try the **Demo card** menu. "Bank charges, but the reply is lost" shows the safe-payment feature: the page says "Confirming..." and a few seconds later the booking confirms by itself.
5. Press **View e-ticket** to see your QR ticket. Then sign in as the admin (step 8), open **Admin > Check-in** and type the code under the QR code: the first time it says ADMIT, the second time DO NOT ADMIT. (Shows more than 3 hours away say "entry is not open yet", which is correct.) The QR code opens `http://localhost:5173/ticket/<code>`, so it only works from a phone if you set `PUBLIC_BASE_URL` to an address the phone can reach (see "Use it on your phone").
6. Press **Split the bill**, add friends, and open a link in a private window to pay as a friend.
7. Try the notification: click your email at the top right, press **Turn on ticket reminders**, allow it, then press **Send a test**. For the real thing, run `python scripts/demo_reminder.py` (makes a show starting in 12 minutes), book and pay for it, and make sure the two programs above are running. A notification appears when it is 10 minutes away.
8. Admin login: `admin@demo-cinema.com` / `demo-password-1`.

## Optional

- **Cancel unpaid bookings and send the "movie starts soon" notifications.** Both need these two programs running, each in its own terminal:
  ```
  python -m app.jobs.scheduler_loop
  python -m app.jobs.worker
  ```
- **Turn on the AI assistant.** Put one line in a file called `.env` in the project folder, then restart the backend:
  ```
  GEMINI_API_KEY=your-key-here
  ```
  (Free key from Google AI Studio. `ANTHROPIC_API_KEY=...` works too. If both are set, Gemini is used.) Without a key, the chat says the assistant is not set up. `.env` is never committed to git.

## Pay with Razorpay (test mode)

Out of the box payments use a **fake bank** (no keys, no real anything). To try real payment pages with **no real money**, use Razorpay's free test keys:

1. Make a free Razorpay account and, in the dashboard, switch to **Test Mode**. Go to Settings > API Keys > Generate Test Key. You get a Key Id (`rzp_test_...`) and a Key Secret.
2. In the dashboard turn on **automatic payment capture** (Settings > Configuration > Payment Capture), or the money stays "authorized" and is never taken.
3. Put the keys in your `.env` file (never in git) and restart the backend:
   ```
   PAYMENT_PROVIDER=razorpay
   RAZORPAY_KEY_ID=rzp_test_xxxxxxxxxxxxxx
   RAZORPAY_KEY_SECRET=your-key-secret
   RAZORPAY_WEBHOOK_SECRET=any-long-random-text-you-choose
   ```
   On a real server, keep the secrets in a secret store instead of a file (for example **Azure Key Vault**, injected as environment variables). The app only reads environment variables, so nothing changes in the code.
4. **Webhook** (so a payment is confirmed even if the customer closes the page): in the dashboard go to Settings > Webhooks > Add. The URL is `https://<your-public-address>/api/v1/webhooks/razorpay`, the secret is the same `RAZORPAY_WEBHOOK_SECRET`, and tick `payment.captured`, `payment.failed` and `order.paid`. Razorpay cannot reach `localhost`, so for local testing use a tunnel such as ngrok or cloudflared. Without a webhook everything still works: the page confirms the payment itself, and the background job checks with Razorpay every 30 seconds for any it missed.
5. Pay with Razorpay's test cards and UPI ids (listed in their docs, "Test Card Details"). The page then says "Confirming..." and shows your e-ticket.

How it stays safe:
- The server creates **one order per booking** for the exact price from our database, and **saves the order id before the payment window opens**. Pressing Pay twice, reloading or opening two tabs always gives the same order, never a second one.
- The browser's "I paid" counts only with Razorpay's signature (made with the key secret), and the webhook only with its own signature. Each webhook event is processed once (its id is stored), and a payment of a different amount than the booking is refused.
- If money arrives after the booking expired, it is **refunded automatically**. If that refund call fails, the background job retries it.
- While Razorpay is the provider, the fake card endpoint is switched **off**, so nobody can "pay" with the demo card.
- With `ENVIRONMENT=production` the server refuses to start with the fake bank or without the keys.

Also covered with Razorpay:
- **Cancelling a paid booking refunds it** (until `REFUND_CUTOFF_MINUTES`, 60 by default, before the show, and never after the ticket was scanned).
- **Split the bill:** each friend pays their own Razorpay order. If the split or booking is cancelled, every friend is refunded. After the show starts, the booker's card is partly refunded for what the friends paid. A failed refund is retried and is never made twice.

## Live updates

Seat maps and "your payment was confirmed" now update by themselves, without reloading. The server pushes a small "something changed" message (Server-Sent Events over Redis) and the page then asks the normal API for the new data. If Redis or the connection drops, the page reconnects, and a slow check every 20 seconds still catches anything missed (for example a hold that simply ran out). A message never carries data, so a missed one can only show slightly old seats, never wrong ones.

## How sign-in is kept (cookies)

- After sign-in the website gets a **15-minute access token** that lives only in the page's memory. Nothing is left in local storage for a script to steal.
- The long part of the sign-in is a **refresh cookie** that JavaScript cannot read (`HttpOnly`). When the access token runs out, the page quietly asks the server for a new one and repeats the call.
- **Rotation:** every refresh gives a new cookie and retires the old one. If an old cookie is ever used again after a few seconds, it was copied, so that whole sign-in is cancelled and the person signs in again. Two tabs refreshing at the same moment are allowed.
- The database keeps only a hash of each cookie. A sign-in ends 30 days after its last use (`REFRESH_TOKEN_DAYS`) and never lives past `MAX_SESSION_DAYS` (90) from the real sign-in. Logging out cancels the cookie too.
- The refresh call needs a custom header (`X-CSRF-Protection`), and the cookie is `SameSite=Lax`, so another website cannot trigger it.
- **On a real server** set `COOKIE_SECURE=true` (https only). If the website and the API are on different sites, use `COOKIE_SAMESITE=none` and keep `CORS_ORIGINS` exact.

## Captcha on sign-in

Instead of locking someone out, the server asks for a captcha only after **3 wrong passwords for the same email** (`CAPTCHA_AFTER_FAILURES`). A real person solves it and carries on. A script cannot keep guessing, because without a solved captcha it never even gets its password checked.

To turn it on, use [Cloudflare Turnstile](https://developers.cloudflare.com/turnstile/) (free). For testing, Cloudflare publishes dummy keys; look for "Testing" in their Turnstile docs.
```
CAPTCHA_PROVIDER=turnstile
TURNSTILE_SITE_KEY=...      # public: the website uses it to draw the box
TURNSTILE_SECRET_KEY=...    # secret: .env or your secret store only
```
It is off by default. Counting is per email (like the sign-in limit), not per address, so many accounts guessed with one password are not caught here.

## Backups
Run `python scripts/backup_db.py` to save the whole database to `backups/` (private folder, ignored by git).
`--restore-check` loads the newest backup into a scratch database and compares the row counts, so you know
a restore really works. `--keep N` deletes older files. Do a restore check once a week.

## Visitors who are not signed in
Each internet address may make 30 requests a second and 300 a minute. Signed-in users keep their own limit.
If the app sits behind a proxy or load balancer, set `TRUSTED_PROXY_HOPS` (for example `1`) so the real
visitor address is used. Leave it at `0` when nothing is in front.

## Google sign-in
Create an OAuth "Web" client in Google Cloud, add your site address as an allowed origin, and put the client
id in `.env` as `GOOGLE_CLIENT_ID`. The button then appears. The server checks Google's signature, the
audience, and that the email is verified. Admin accounts must use their password.

## Movie pages
Each movie has an overview, cast, a trailer and star reviews. Run `scripts/tmdb_lookup.py` then
`scripts/fetch_posters.py --all-movies` (needs `TMDB_API_KEY`) to fill them in. Only people who bought a
ticket for a show that has already started can write a review. Admins can remove a review.

## Offer codes and food
In Admin > "Offers & food" you can add offer codes (percent or flat, with a minimum, a use limit and a
per-person limit) and a food menu. A customer picks both on the checkout page, before paying. The offer
applies to tickets only and never takes a booking below Rs 1. A refund gives back the full amount, food
included.

## Failed refunds
Admin > "Refunds" lists refunds that have not settled after 10 minutes (`REFUND_STUCK_AFTER_MINUTES`) and
has a Retry button. A retry first asks Razorpay, so money is never refunded twice. Customers get an email
when a refund is made.

## Use it on your phone

The website is built for phones too (two-column movie grid, swipe-sideways seat map, pop-ups that slide up, big tap buttons).

To open it from a phone on the **same Wi-Fi** as your laptop:

1. Find the laptop's address: `hostname -I` (use the first one, like `192.168.1.20`).
2. Start the backend so it can be reached from other devices (instead of the normal command):
   ```
   uvicorn app.main:app --reload --reload-dir app --host 0.0.0.0
   ```
3. Start the website for the network:
   ```
   cd frontend
   npm run dev:phone
   ```
4. On the phone open `http://192.168.1.20:5173` (your address, port 5173).
5. So that QR codes on tickets open on the phone too, add `PUBLIC_BASE_URL=http://192.168.1.20:5173` to `.env` and restart the backend. (Tickets made before the change keep the same code; the QR picture just points at the new address.)

If it doesn't open: some office or guest Wi-Fi blocks devices from talking to each other, and a firewall on the laptop can block ports 5173 and 8000. A phone hotspot shared with the laptop works around the first problem. Only use this on a network you trust.

Notifications are the one thing that does **not** work this way: browsers only allow them on `https://` addresses, so a phone over plain `http://192.168...` can't get them (see "Things to know").

## Send real sign-in codes (optional)

Out of the box the code is shown on screen (demo mode). To really send it, put settings in your `.env` file and restart the backend. Set `OTP_DEV_MODE=false` once real sending works, so the code is no longer shown on screen.

**By email** (free, easiest). A Gmail account works if you turn on 2-step verification and create an "app password" (Google Account > Security > App passwords):
```
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your-16-letter-app-password
SMTP_FROM=you@gmail.com
```
On the sign-in window choose "Continue with Email" then "Email me a code instead".

The same settings also send the **booking confirmation email** with the QR e-ticket and a calendar file. It is sent right after payment, in the background, so a slow mail server never slows down paying. If sending fails, the background jobs try again every round (for up to a day after the payment), and each booking is emailed only once. People who signed in with a phone number have no email address, so they just use the ticket in **My bookings**.

**By SMS** needs a paid account with an SMS company:
```
OTP_SMS_PROVIDER=twilio
TWILIO_ACCOUNT_SID=...
TWILIO_AUTH_TOKEN=...
TWILIO_FROM=+1xxxxxxxxxx
```
or, for India:
```
OTP_SMS_PROVIDER=msg91
MSG91_AUTH_KEY=...
MSG91_TEMPLATE_ID=...
```
Be honest with yourself about these: a Twilio trial account only texts numbers you have verified, and in India MSG91 (and other companies) require an approved message template (called DLT). The SMS code is written from their public guides but has **not** been run against a real account here. The email code was tested against a real mail-server connection (a local one).

Codes work once, last 5 minutes, allow 5 wrong tries, and you can ask for at most 3 per minute.

## Tests

```
python -m pytest -q        # backend
cd frontend && npm test    # frontend
```

Code checks (the same ones CI runs). Install them once with `pip install -r requirements-dev.txt`:
```
ruff check . && ruff format --check .   # lint and formatting
mypy                                    # type checks
pip-audit -r requirements.txt           # known security holes in Python packages
cd frontend && npm audit --omit=dev     # the same for the website
```

## Load test result

1,000 users, 260 seats, on one laptop that also ran the test tools:

| Test | Slowest 5% of requests | Errors | Double bookings |
|---|---|---|---|
| Users arrive over 30 seconds | 67 ms | 0 | **0** |
| All 1,000 users at the same instant | 12.5 s | some "busy" replies | **0** |

The second test mostly shows one laptop running out of power. To run it yourself, see `scripts/loadtest.py`.

## Things to know (being honest)

- **Payments are pretend.** The bank is a simulation. The safety logic is real, but it has only been tested against the simulation, not a real bank.
- **Google and Apple sign in** buttons are shown but turned off. They need keys we don't have.
- **Sign-in codes are shown on screen** until you set up an email or SMS provider (see above).
- **Telugu movie list** comes from public release calendars, not from BookMyShow (it blocks automatic reading). Dates in those calendars disagree. Genres and ratings are blank where we didn't know them, and runtimes are placeholders.
- **Posters are generated** from the movie title until you run the TMDB poster script (needs your own free key) or an admin pastes an image link.
- **Notifications on a phone need https.** Browsers only allow them on `https://` addresses (and `localhost`, which is only your own computer). So they work on this laptop now, but a phone can only get them after the site is put online with https. On an iPhone you must also "Add to Home Screen" first. If notifications are not turned on, a small popup appears instead while the site is open.
- **This is not SMS.** Texting a phone number needs a paid SMS service.
- **Directions** find the theatre by its name and city using Google Maps. A very new or oddly named theatre may need its name fixed.
- **The "view from seat" picture and the 3D hall** are built from the hall's layout, not a real photo or scan of the cinema. The distances are assumptions.
- **Showtimes and theatres are generated.** Real listings from real cinemas need an agreement with the cinemas or a data company. Theatre names are made up.
- **Visitors who aren't signed in** are not rate limited on public pages, because there is no account to count.
- **The Docker files** for running everything together were written but never tried.
- The website has been tested by code, but not carefully clicked through by a person.

## Known limits I plan to fix later

These are real, and I know about them. None of them lets a seat be sold twice.

- **Locking someone out.** The plain sign-in limit (10 a minute per email) still applies, so someone can type wrong passwords for your email and block your sign-in for a minute. The captcha makes this much rarer, but does not remove the limit.
- **Rate-limit counters reset every minute,** so a short double burst is possible across the boundary.
- **Booking status is copied onto each seat row** so the database can enforce "one active booking per seat". Any new code that changes a booking's status must update that copy too.

Fixed already: logging out really ends the session (a stolen copy of the login stops working), a session can be renewed for at most 90 days, the test-card menu is off when `GATEWAY_ALLOW_TEST_METHODS=false`, and the seed scripts refuse the public demo admin password on a real server.

## Problems?

| Problem | Try this |
|---|---|
| No movies show up | Did you run the two seed commands? Is the backend running? Did you pick a city that has shows? |
| Website won't load | Stop it (Ctrl+C) and run `npm run dev` again. |
| Seat holds fail | Redis is not running. |
| Can't connect to database | PostgreSQL is not running. |
| TMDB site or poster script "can't be reached" | Some internet providers block TMDB. Change your DNS to 1.1.1.1 (Settings > Network > your Wi-Fi > IPv4 > DNS) or turn on Secure DNS in Chrome, or use a phone hotspot. |
| Chat says "not configured" | Add `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`) to `.env` as described above and restart the backend. |
| No movie or showtime is listed | Showtimes run out. Run `python scripts/schedule_showtimes.py`. |
