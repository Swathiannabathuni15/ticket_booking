// API client: token handling + one place that turns HTTP failures into messages.
/** Where the backend is. From a phone, "localhost" is the PHONE itself, so when the page
 *  was opened by the laptop's network address (e.g. http://192.168.1.20:5173) we point
 *  at that same address on port 8000. An explicit VITE_API_URL still wins, except when it
 *  says localhost but the page was opened from another address. */
export function apiBase(env: string | undefined = import.meta.env.VITE_API_URL, loc: Pick<Location, "protocol" | "hostname"> = window.location): string {
  const local = new Set(["localhost", "127.0.0.1", "::1"]);
  if (env) {
    try {
      const u = new URL(env);
      if (!(local.has(u.hostname) && !local.has(loc.hostname))) return env.replace(/\/$/, "");
      return `${loc.protocol}//${loc.hostname}:${u.port || "8000"}`;
    } catch { /* fall through to the default */ }
  }
  return `${loc.protocol}//${loc.hostname}:8000`;
}
const BASE = typeof window === "undefined" ? "http://localhost:8000" : apiBase();  // no window in unit tests
/** All endpoints are versioned: a future incompatible API change goes to /api/v2 without breaking this site. */
const API = `${BASE}/api/v1`;

// The access token lives in MEMORY only (a script that gets into the page cannot read it after a reload). The long
// part of the sign-in is an HttpOnly cookie the browser keeps and JavaScript cannot see. This hint only remembers
// "this browser has signed in before", so first-time visitors do not call /auth/refresh for nothing.
const HINT_KEY = "tb_signed_in";
let accessToken: string | null = null;
try { localStorage.removeItem("tb_token"); } catch { /* an old token from before cookie sign-in: forget it */ }
const hint = {
  get: () => { try { return localStorage.getItem(HINT_KEY) === "1"; } catch { return false; } },
  set: () => { try { localStorage.setItem(HINT_KEY, "1"); } catch { /* private mode: sign-in just won't survive a reload */ } },
  clear: () => { try { localStorage.removeItem(HINT_KEY); } catch { /* ignore */ } },
};

/** Addresses for the live (Server-Sent Events) streams. The browser opens these itself, so they are full URLs. */
export const liveUrl = {
  showtime: (id: number) => `${API}/live/showtimes/${id}`,
  me: (ticket: string) => `${API}/live/me?ticket=${encodeURIComponent(ticket)}`,
};

export const tokenStore = {
  get: () => accessToken,
  set: (t: string) => { accessToken = t; hint.set(); },
  clear: () => { accessToken = null; hint.clear(); },
  /** Was this browser signed in before? Then ask the server (with the cookie) for a fresh access token. */
  maybeSignedIn: () => hint.get(),
};

let refreshing: Promise<string | null> | null = null;
/** Get a new access token using the refresh cookie. Several callers at once share ONE request (the server rotates
 *  the cookie on every use). Returns null if the session is over; a network failure keeps the current state. */
export function silentRefresh(): Promise<string | null> {
  refreshing ??= (async () => {
    try {
      const res = await fetch(API + "/auth/refresh", { method: "POST", credentials: "include", headers: { "X-CSRF-Protection": "1" } });
      if (!res.ok) { if (res.status === 401 || res.status === 403) tokenStore.clear(); return null; }
      const { access_token } = (await res.json()) as { access_token: string };
      tokenStore.set(access_token);
      return access_token;
    } catch { return null; }
  })().finally(() => { refreshing = null; });
  return refreshing;
}

export class ApiError extends Error {
  constructor(public status: number, message: string, public retryAfter?: number, public code?: string) {
    super(message);
  }
}

/** Fired on any 401 while logged in, so the app can drop the session and go to /login. */
export const SESSION_EXPIRED = "tb:session-expired";

export function friendlyMessage(status: number, detail: string, retryAfter?: number): string {
  switch (status) {
    case 401:
      return detail || "Please log in again.";
    case 409:
      return detail || "That conflicts with the current state - refresh and try again.";
    case 429:
      return `Too many requests - try again${retryAfter ? ` in ${retryAfter}s` : " shortly"}.`;
    case 503:
      // The server's own reason (e.g. "The assistant is not configured") beats a generic line.
      return detail || "The service is temporarily unavailable. Please try again in a moment.";
    default:
      return detail || `Something went wrong (${status}).`;
  }
}

/** On a server error, add the request id the server logged it under, so a report can be traced. */
export function withReference(status: number, message: string, body: unknown): string {
  const rid = (body as { request_id?: unknown } | null)?.request_id;
  return status >= 500 && typeof rid === "string" && rid !== "-" ? `${message} (Reference: ${rid.slice(0, 8)})` : message;
}

/** The machine-readable reason the server gives with an error (e.g. "captcha_required"). */
function codeOf(body: unknown): string | undefined {
  const c = (body as { code?: unknown } | null)?.code;
  return typeof c === "string" ? c : undefined;
}

function detailOf(body: unknown): string {
  const d = (body as { detail?: unknown } | null)?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((e) => (e as { msg?: string }).msg ?? "invalid input").join("; ");
  return "";
}

export async function request<T>(
  method: string,
  path: string,
  opts: { body?: unknown; headers?: Record<string, string>; auth?: boolean } = {},
): Promise<T> {
  const send = (token: string | null) => {
    const headers: Record<string, string> = { ...opts.headers };
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    if (token && opts.auth !== false) headers.Authorization = `Bearer ${token}`;
    return fetch(API + path, {
      method,
      headers,
      credentials: "include",   // the sign-in cookie (only the /auth endpoints use it)
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  };

  let token = tokenStore.get();
  let res: Response;
  try {
    res = await send(token);
    // The 15-minute access token ran out: renew it quietly and repeat the call once. (A 401 means the server
    // did nothing, so repeating even a POST is safe.)
    if (res.status === 401 && token && opts.auth !== false) {
      const fresh = await silentRefresh();
      if (fresh) { token = fresh; res = await send(fresh); }
    }
  } catch {
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.");
  }
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const retry = Number(res.headers.get("Retry-After")) || undefined;
    if (res.status === 401 && token && opts.auth !== false) {
      tokenStore.clear();
      window.dispatchEvent(new Event(SESSION_EXPIRED));
    }
    throw new ApiError(res.status, withReference(res.status, friendlyMessage(res.status, detailOf(body), retry), body), retry, codeOf(body));
  }
  return body as T;
}

/** A random UUID. crypto.randomUUID() only exists on https:// pages (and localhost), so on a
 *  phone opening http://192.168... it is MISSING and calling it crashes the page. The
 *  fallback builds a proper version-4 UUID from crypto.getRandomValues (which works on
 *  plain http too), and only as a last resort from Math.random. */
export function uuid(): string {
  const c = (globalThis as { crypto?: Crypto }).crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  const b = new Uint8Array(16);
  if (c && typeof c.getRandomValues === "function") c.getRandomValues(b);
  else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
  b[6] = (b[6] & 0x0f) | 0x40;   // version 4
  b[8] = (b[8] & 0x3f) | 0x80;   // variant
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
/** Demo cards: the bank approves, declines, or charges but the reply is lost. */
/** What the payment window needs. key_id is the PUBLIC key; the amount is what the server says the booking costs. */
export type RazorpayOrder = {
  key_id: string; order_id: string; amount: number; currency: string; booking_id: number; name: string; description: string;
};
export type PayMethod = "tok_ok" | "tok_decline" | "tok_timeout";

// ---- types ----
/** Who a one-time code is for: a phone number OR an email address. */
export type OtpTarget = { phone: string } | { email: string };
export type OtpSent = {
  channel: "sms" | "email" | "screen";   // screen = demo mode, no provider configured
  destination: string;                   // masked, safe to show
  expires_in_seconds: number;
  dev_otp: string | null;
};
export type User = { id: number; email: string | null; phone: string | null; is_admin: boolean };
export type Movie = {
  id: number; title: string; duration_minutes: number;
  poster_url: string | null; genre: string; language: string; rating: number | null;
  release_date: string | null; status: "now_showing" | "coming_soon";
};
export type CastMember = { name: string; character: string };
export type MovieDetail = Movie & {
  overview: string | null; cast: CastMember[]; trailer_youtube_id: string | null; viewer_rating: number | null; review_count: number;
};
export type Review = { id: number; stars: number; text: string; author: string; created_at: string; mine: boolean };
export type Reviews = { average: number | null; count: number; can_review: boolean; mine: Review | null; items: Review[] };
export type Theatre = { id: number; name: string; city: string };
export type Screen = { id: number; theatre_id: number; name: string; layout: unknown[] };
export type Showtime = {
  id: number; movie_id: number; screen_id: number; starts_at: string;
  movie_title: string; screen_name: string; theatre_name: string; theatre_id: number; city: string;
  price_note?: string | null;   // e.g. "Weekend +20%"
};
export type SeatStatus = "available" | "held" | "held_by_me" | "booked";
export type Seat = {
  id: number; label: string; seat_type: string; price: number; status: SeatStatus; available: boolean;
};
export type Booking = {
  id: number; showtime_id: number; seat_ids: number[]; seat_labels: string[];
  movie_title: string; theatre_name: string; city: string; starts_at: string; total_cents: number;
  status: "pending_payment" | "confirmed" | "cancelled";
  /** paid | processing (waiting for the bank / webhook) | failed | unpaid */
  payment_status: "paid" | "processing" | "failed" | "unpaid";
  created_at: string; payment_due_at: string | null; paid_at: string | null; user_id?: number;
  discount_cents: number; coupon_code: string | null; snacks_cents: number; snacks: BookingSnack[];
};
export type BookingSnack = { name: string; unit_price_cents: number; qty: number };
export type Snack = { id: number; name: string; description: string; price_cents: number };
export type SnackAdmin = Snack & { active: boolean };
export type CouponIn = {
  code: string; description: string; kind: "percent" | "flat"; value: number; max_discount_cents: number | null;
  min_order_cents: number; valid_from: string | null; valid_until: string | null; max_uses: number | null;
  per_user_limit: number; active: boolean;
};
export type Coupon = CouponIn & { id: number; used: number };
export type SeatOption = {
  labels: string[];                 // Best view / Best value / Cheapest / Also good / Closest to your budget
  seat_ids: number[]; seat_labels: string[]; seat_type: string;
  price_each: number; total_price: number;
  visibility: number;               // 0-100: how well you would see the screen
  screen_angle: number; side_angle: number; neck_angle: number; rows_from_screen: number; off_centre: number;
  across_aisle: boolean; aisle_seat: boolean;
  reasons: string[]; warnings: string[]; over_budget_by: number | null;
};
export type SeatOptions = { showtime_id: number; count: number; message: string | null; options: SeatOption[] };
export type BestShow = {
  showtime_id: number; starts_at: string; movie_title: string; theatre_name: string; city: string; screen_name: string;
  seat_ids: number[]; seat_labels: string[]; seat_type: string; total_price: number;
  rows_from_screen: number; off_centre: number; score: number;
};
export type FinderFilters = {
  count: number; city?: string | null; centre_only?: boolean; not_too_close?: boolean;
  max_price?: number; time_of_day?: string;
};
export type Share = {
  id: number; name: string; amount_cents: number; is_owner: boolean;
  status: "unpaid" | "paid" | "cancelled"; paid_at: string | null; link: string | null;
};
export type Split = {
  id: number; booking_id: number; total_cents: number; status: string; paid_cents: number; shares: Share[];
};
export type ShareView = {
  name: string; amount_cents: number; status: string; movie_title: string; starts_at: string; seats: string[];
};

export type TicketState = "valid" | "used" | "cancelled";
export type TicketPublic = {
  ticket_code: string; state: TicketState; movie_title: string; poster_url: string | null;
  theatre_name: string; city: string; screen_name: string; starts_at: string; seat_labels: string[];
  checked_in_at: string | null;
};
export type Ticket = TicketPublic & {
  booking_id: number; ticket_url: string; qr_image: string; ends_at: string; total_cents: number; directions_url: string;
  discount_cents: number; snacks: BookingSnack[];
};
export type CheckInResult = "admitted" | "already_used" | "cancelled" | "too_early" | "expired" | "invalid";
export type CheckIn = { result: CheckInResult; message: string; ticket: TicketPublic | null };

/** Download a file that needs the sign-in token (a plain <a href> can't send it). */
export async function downloadWithAuth(path: string, filename: string): Promise<void> {
  const get = (token: string | null) => fetch(API + path, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  let res: Response;
  try {
    res = await get(tokenStore.get());
    if (res.status === 401 && tokenStore.get()) {
      const fresh = await silentRefresh();   // the short access token may just have run out
      if (fresh) res = await get(fresh);
    }
  } catch {
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ApiError(res.status, friendlyMessage(res.status, detailOf(body)));
  }
  const url = URL.createObjectURL(await res.blob());
  const a = Object.assign(document.createElement("a"), { href: url, download: filename });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** What a scanned QR code (or typed text) says, as a ticket code: "…/ticket/ABCD-EFGH-JKLM" or "abcd efgh jklm". */
export function ticketCodeFrom(text: string): string | null {
  const fromUrl = text.match(/\/ticket\/([A-Za-z0-9-]+)/);
  const raw = (fromUrl ? fromUrl[1] : text).replace(/[^A-Za-z0-9]/g, "").toUpperCase();
  if (!/^[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{12}$/.test(raw)) return null;
  return `${raw.slice(0, 4)}-${raw.slice(4, 8)}-${raw.slice(8)}`;
}

export type DayStat = { date: string; bookings: number; tickets: number; revenue_cents: number };
export type ShowStat = {
  showtime_id: number; starts_at: string; movie_title: string; theatre_name: string; city: string; screen_name: string;
  seats_total: number; seats_sold: number; occupancy_percent: number; revenue_cents: number;
};
export type Dashboard = {
  days: number; from_date: string; to_date: string; timezone: string;
  totals: {
    revenue_cents: number; bookings: number; tickets: number; avg_ticket_cents: number; occupancy_percent: number;
    shows: number; started: number; abandoned: number; pending: number;
  };
  per_day: DayStat[]; shows: ShowStat[]; top_movies: { title: string; tickets: number; revenue_cents: number }[];
};
export type PricingRuleIn = {
  name: string; days: number[]; start_minute: number | null; end_minute: number | null;
  seat_type: string | null; percent: number; active: boolean;
};
export type PricingRule = PricingRuleIn & { id: number; summary: string };
export type PricePreview = { base: Record<string, number>; final: Record<string, number>; note: string | null };

// ---- endpoints ----
export const api = {
  signup: (email: string, password: string) =>
    request<User>("POST", "/auth/signup", { body: { email, password }, auth: false }),
  login: (email: string, password: string, captchaToken?: string) =>
    request<{ access_token: string }>("POST", "/auth/login", { body: { email, password, captcha_token: captchaToken }, auth: false }),
  me: () => request<User>("GET", "/me"),
  logout: () => request<void>("POST", "/auth/logout"),
  config: () => request<{ test_cards: boolean; payment_provider: "simulated" | "razorpay"; captcha_site_key: string | null; google_client_id: string | null }>("GET", "/config", { auth: false }),
  razorpayOrder: (bookingId: number, key: string) =>
    request<RazorpayOrder>("POST", "/payments/razorpay/order", { body: { booking_id: bookingId }, headers: { "Idempotency-Key": key } }),
  razorpayVerify: (v: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) =>
    request<Booking>("POST", "/payments/razorpay/verify", { body: v }),
  otpRequest: (target: OtpTarget) =>
    request<OtpSent>("POST", "/auth/otp/request", { body: target, auth: false }),
  google: (credential: string) =>
    request<{ access_token: string }>("POST", "/auth/google", { body: { credential }, auth: false }),
  otpVerify: (target: OtpTarget, code: string) =>
    request<{ access_token: string }>("POST", "/auth/otp/verify", { body: { ...target, code }, auth: false }),
  cities: () => request<string[]>("GET", "/cities", { auth: false }),
  movies: (city?: string | null, status?: "now_showing" | "coming_soon") =>
    request<Movie[]>("GET", `/movies?limit=100${city ? `&city=${encodeURIComponent(city)}` : ""}${status ? `&status=${status}` : ""}`, { auth: false }),
  movie: (id: number) => request<MovieDetail>("GET", `/movies/${id}`, { auth: false }),
  reviews: (movieId: number) => request<Reviews>("GET", `/movies/${movieId}/reviews`),   // sends the token when there is one: "mine"
  writeReview: (movieId: number, stars: number, text: string) =>
    request<Review>("PUT", `/movies/${movieId}/reviews/mine`, { body: { stars, text } }),
  deleteReview: (movieId: number) => request<void>("DELETE", `/movies/${movieId}/reviews/mine`),
  showtimes: (opts: { movieId?: number; city?: string | null } = {}) =>
    request<Showtime[]>(
      "GET",
      `/showtimes?limit=100${opts.movieId ? `&movie_id=${opts.movieId}` : ""}${opts.city ? `&city=${encodeURIComponent(opts.city)}` : ""}`,
      { auth: false },
    ),
  bestShows: (movieId: number, f: FinderFilters) => {
    const q = new URLSearchParams({ count: String(f.count), limit: "8" });
    if (f.city) q.set("city", f.city);
    if (f.centre_only) q.set("centre_only", "true");
    if (f.not_too_close) q.set("not_too_close", "true");
    if (f.max_price) q.set("max_price", String(f.max_price));
    if (f.time_of_day) q.set("time_of_day", f.time_of_day);
    return request<BestShow[]>("GET", `/movies/${movieId}/best-seats?${q}`);
  },
  seatOptions: (showtimeId: number, f: { count: number; max_total?: number; prefer_aisle?: boolean }) => {
    const q = new URLSearchParams({ count: String(f.count) });
    if (f.max_total) q.set("max_total", String(f.max_total));
    if (f.prefer_aisle) q.set("prefer_aisle", "true");
    return request<SeatOptions>("GET", `/showtimes/${showtimeId}/seat-options?${q}`);
  },
  showtime: (id: number) => request<Showtime>("GET", `/showtimes/${id}`, { auth: false }),
  bestSeats: (showtimeId: number, count: number, seatType?: string) =>
    request<Seat[]>("GET", `/showtimes/${showtimeId}/best-seats?count=${count}${seatType ? `&seat_type=${seatType}` : ""}`),
  seats: (showtimeId: number) => request<Seat[]>("GET", `/showtimes/${showtimeId}/seats`),
  snacks: () => request<Snack[]>("GET", "/snacks", { auth: false }),
  checkCoupon: (bookingId: number, code: string) =>
    request<{ code: string; description: string; discount_cents: number }>("POST", "/coupons/check", { body: { booking_id: bookingId, code } }),
  setExtras: (bookingId: number, couponCode: string | null, snacks: { snack_id: number; qty: number }[]) =>
    request<Booking>("PUT", `/bookings/${bookingId}/extras`, { body: { coupon_code: couponCode, snacks } }),
  adminCoupons: () => request<Coupon[]>("GET", "/admin/coupons"),
  createCoupon: (c: CouponIn) => request<Coupon>("POST", "/admin/coupons", { body: c }),
  updateCoupon: (id: number, c: CouponIn) => request<Coupon>("PUT", `/admin/coupons/${id}`, { body: c }),
  adminSnacks: () => request<SnackAdmin[]>("GET", "/admin/snacks"),
  createSnack: (s: { name: string; description: string; price_cents: number; active: boolean }) => request<SnackAdmin>("POST", "/admin/snacks", { body: s }),
  updateSnack: (id: number, s: { name: string; description: string; price_cents: number; active: boolean }) => request<SnackAdmin>("PUT", `/admin/snacks/${id}`, { body: s }),
  hold: (seatIds: number[]) =>
    request<{ seat_ids: number[]; ttl_seconds: number }>("POST", "/holds", { body: { seat_ids: seatIds } }),
  release: (seatId: number) => request<void>("DELETE", `/holds/${seatId}`),
  book: (seatIds: number[], key: string) =>
    request<Booking>("POST", "/bookings", { body: { seat_ids: seatIds }, headers: { "Idempotency-Key": key } }),
  myBookings: () => request<Booking[]>("GET", "/bookings/me"),
  cancelBooking: (id: number) => request<Booking>("DELETE", `/bookings/${id}`),
  pay: (bookingId: number, key: string, method: PayMethod = "tok_ok") =>
    request<Booking>("POST", "/payments", {
      body: { booking_id: bookingId, payment_method: method },
      headers: { "Idempotency-Key": key },
    }),
  createSplit: (
    id: number,
    body: { friends: string[]; include_owner: boolean; mode: "equal" | "custom"; custom_cents?: number[] },
  ) => request<Split>("POST", `/bookings/${id}/split`, { body }),
  getSplit: (id: number) => request<Split>("GET", `/bookings/${id}/split`),
  cancelSplit: (id: number) => request<Split>("DELETE", `/bookings/${id}/split`),
  shareOrder: (token: string) =>
    request<Omit<RazorpayOrder, "booking_id">>("POST", `/pay/share/${token}/razorpay/order`, { auth: false }),
  shareVerify: (token: string, v: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) =>
    request<Share>("POST", `/pay/share/${token}/razorpay/verify`, { body: v, auth: false }),
  viewShare: (token: string) => request<ShareView>("GET", `/pay/share/${token}`, { auth: false }),
  payShare: (token: string) => request<Share>("POST", `/pay/share/${token}`, { auth: false }),
  chat: (message: string) => request<{ reply: string }>("POST", "/agent/chat", { body: { message } }),
  pushPublicKey: () => request<{ public_key: string }>("GET", "/push/public-key", { auth: false }),
  pushSubscribe: (sub: { endpoint: string; keys: { p256dh: string; auth: string } }) =>
    request<{ subscribed: boolean }>("POST", "/push/subscribe", { body: sub }),
  pushUnsubscribe: (endpoint: string) => request<{ subscribed: boolean }>("DELETE", "/push/subscribe", { body: { endpoint } }),
  pushTest: () => request<{ sent: number }>("POST", "/push/test"),
  liveTicket: () => request<{ ticket: string; expires_in: number }>("POST", "/live/ticket"),
  ticket: (bookingId: number) => request<Ticket>("GET", `/bookings/${bookingId}/ticket`),
  emailTicket: (bookingId: number) => request<{ sent_to: string }>("POST", `/bookings/${bookingId}/ticket/email`),
  ticketCalendar: (bookingId: number) => downloadWithAuth(`/bookings/${bookingId}/ticket.ics`, `ticket-${bookingId}.ics`),
  publicTicket: (code: string) => request<TicketPublic>("GET", `/tickets/${encodeURIComponent(code)}`, { auth: false }),
  checkIn: (code: string) => request<CheckIn>("POST", `/tickets/${encodeURIComponent(code)}/check-in`),
  // admin
  dashboard: (days: number) => request<Dashboard>("GET", `/admin/dashboard?days=${days}`),
  stuckRefunds: () => request<StuckRefunds>("GET", "/admin/refunds"),
  retryRefund: (attemptId: number) => request<{ result: string }>("POST", `/admin/refunds/${attemptId}/retry`),
  retrySplitRefunds: () => request<{ result: string }>("POST", "/admin/refunds/split/retry"),
  pricingRules: () => request<PricingRule[]>("GET", "/admin/pricing-rules"),
  createPricingRule: (body: PricingRuleIn) => request<PricingRule>("POST", "/admin/pricing-rules", { body }),
  updatePricingRule: (id: number, body: PricingRuleIn) => request<PricingRule>("PUT", `/admin/pricing-rules/${id}`, { body }),
  deletePricingRule: (id: number) => request<void>("DELETE", `/admin/pricing-rules/${id}`),
  pricePreview: (screenId: number, startsAt: string) =>
    request<PricePreview>("GET", `/admin/pricing-rules/preview?screen_id=${screenId}&starts_at=${encodeURIComponent(startsAt)}`),
  adminBookings: (status?: string) =>
    request<Booking[]>("GET", `/admin/bookings?limit=200${status ? `&status=${status}` : ""}`),
  screens: () => request<Screen[]>("GET", "/screens", { auth: false }),
  createMovie: (body: { title: string; duration_minutes: number; genre?: string; language?: string; rating?: number; poster_url?: string }) =>
    request<Movie>("POST", "/movies", { body }),
  createShowtime: (body: { movie_id: number; screen_id: number; starts_at: string; prices: Record<string, number> }) =>
    request<Showtime>("POST", "/showtimes", { body }),
};

export const CUR = "₹";
export type StuckRefunds = {
  threshold_minutes: number;
  payments: { attempt_id: number; booking_id: number; user_email: string | null; amount_cents: number; provider: string;
    charge_id: string | null; reason: string | null; failures: number; last_error: string | null; since: string }[];
  split_money: { entry_id: number; kind: string; share_id: number; amount_cents: number; since: string }[];
};

export const money = (cents: number) => `${CUR}${(cents / 100).toFixed(2)}`;
export const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
