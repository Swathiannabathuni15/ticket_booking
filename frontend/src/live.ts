// Live updates from the server (Server-Sent Events). A message only says "something changed"; the page then
// asks the normal API for the new state. So a missed message can never show wrong data, only stale data
// until the next message, the next reconnect, or the slow safety-net poll.
import { api, liveUrl } from "./api";

export type LiveEvent = { type: "seats" } | { type: "booking"; booking_id: number };

/** The few parts of EventSource we use, so tests can supply a fake. */
export interface Source {
  onmessage: ((e: { data: string }) => void) | null;
  onerror: (() => void) | null;
  addEventListener(name: string, fn: () => void): void;
  close(): void;
}
export type SourceFactory = (url: string) => Source;

const browserSource: SourceFactory = (url) => new EventSource(url) as unknown as Source;

export function parseEvent(data: string): LiveEvent | null {
  try {
    const v = JSON.parse(data) as { type?: unknown; booking_id?: unknown };
    if (v.type === "seats") return { type: "seats" };
    if (v.type === "booking" && typeof v.booking_id === "number") return { type: "booking", booking_id: v.booking_id };
  } catch { /* a ping or garbage: ignore */ }
  return null;
}

export const BACKOFF_MS = [1000, 2000, 5000, 10000, 30000];
export const backoff = (attempt: number) => BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)];

/**
 * Keep a stream open until the returned function is called.
 *  - `getUrl` runs before EVERY connection (the "me" stream needs a fresh one-time ticket each time).
 *  - On reconnect (not the first time) `onReady` is called, because events may have been missed meanwhile.
 *  - Browsers give up for good after some errors (e.g. a rejected ticket), so we always reconnect ourselves.
 */
export function openStream(
  getUrl: () => Promise<string>,
  onEvent: (e: LiveEvent) => void,
  onReady: () => void = () => {},
  make: SourceFactory = browserSource,
  wait: (ms: number, fn: () => void) => () => void = (ms, fn) => { const t = setTimeout(fn, ms); return () => clearTimeout(t); },
): () => void {
  let stopped = false;
  let src: Source | null = null;
  let cancelWait: (() => void) | null = null;
  let attempt = 0;
  let first = true;

  function retry() {
    if (stopped) return;
    cancelWait = wait(backoff(attempt++), connect);
  }
  async function connect() {
    if (stopped) return;
    let url: string;
    try { url = await getUrl(); } catch { retry(); return; }
    if (stopped) return;
    const s = make(url);
    src = s;
    s.addEventListener("ready", () => {
      attempt = 0;
      if (!first) onReady();
      first = false;
    });
    s.onmessage = (m) => { const ev = parseEvent(m.data); if (ev) onEvent(ev); };
    s.onerror = () => { s.close(); if (src === s) src = null; retry(); };
  }
  connect();
  return () => { stopped = true; cancelWait?.(); src?.close(); src = null; };
}

/** Seat changes for one showtime (public). */
export function watchShowtime(id: number, onEvent: (e: LiveEvent) => void, onReady?: () => void, make?: SourceFactory) {
  return openStream(async () => liveUrl.showtime(id), onEvent, onReady, make);
}

/** Changes to the signed-in person's own bookings. */
export function watchMe(onEvent: (e: LiveEvent) => void, onReady?: () => void, make?: SourceFactory) {
  return openStream(async () => liveUrl.me((await api.liveTicket()).ticket), onEvent, onReady, make);
}

/** Run `fn` at most once per `ms`, plus once at the end of a burst, so a flood of events is one refresh. */
export function throttle(fn: () => void, ms = 300): { call: () => void; cancel: () => void } {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return {
    call: () => { if (timer === null) timer = setTimeout(() => { timer = null; fn(); }, ms); },
    cancel: () => { if (timer !== null) { clearTimeout(timer); timer = null; } },
  };
}
