import { describe, expect, it, vi } from "vitest";
import { backoff, openStream, parseEvent, throttle, type Source } from "./live";

class FakeSource implements Source {
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  private ready: (() => void)[] = [];
  constructor(public url: string) {}
  addEventListener(name: string, fn: () => void) { if (name === "ready") this.ready.push(fn); }
  close() { this.closed = true; }
  open() { this.ready.forEach((f) => f()); }
  send(data: string) { this.onmessage?.({ data }); }
  fail() { this.onerror?.(); }
}

/** Run a stream with fake sources and a manual clock. */
function harness(getUrl: () => Promise<string>) {
  const sources: FakeSource[] = [];
  const waits: { ms: number; fn: () => void; cancelled: boolean }[] = [];
  const events: unknown[] = [];
  const ready = vi.fn();
  const stop = openStream(
    getUrl,
    (e) => events.push(e),
    ready,
    (url) => { const s = new FakeSource(url); sources.push(s); return s; },
    (ms, fn) => { const w = { ms, fn, cancelled: false }; waits.push(w); return () => { w.cancelled = true; }; },
  );
  return { sources, waits, events, ready, stop };
}
const tick = () => new Promise((r) => setTimeout(r, 0));

describe("parseEvent", () => {
  it("reads the two messages the server sends", () => {
    expect(parseEvent('{"type":"seats"}')).toEqual({ type: "seats" });
    expect(parseEvent('{"type":"booking","booking_id":7}')).toEqual({ type: "booking", booking_id: 7 });
  });
  it("ignores anything else", () => {
    expect(parseEvent("not json")).toBeNull();
    expect(parseEvent('{"type":"booking"}')).toBeNull();
    expect(parseEvent('{"type":"other"}')).toBeNull();
  });
});

describe("openStream", () => {
  it("delivers events and does not call onReady for the first connection", async () => {
    const h = harness(async () => "u1");
    await tick();
    h.sources[0].open();
    h.sources[0].send('{"type":"seats"}');
    expect(h.events).toEqual([{ type: "seats" }]);
    expect(h.ready).not.toHaveBeenCalled();
  });

  it("reconnects after an error with a NEW url and tells the page to refresh", async () => {
    let n = 0;
    const h = harness(async () => `ticket-${++n}`);
    await tick();
    h.sources[0].open();
    h.sources[0].fail();
    expect(h.sources[0].closed).toBe(true);
    expect(h.waits[0].ms).toBe(backoff(0));
    h.waits[0].fn();
    await tick();
    expect(h.sources[1].url).toBe("ticket-2");
    h.sources[1].open();
    expect(h.ready).toHaveBeenCalledTimes(1);
  });

  it("backs off longer while the server stays down, and resets once it answers", async () => {
    const h = harness(async () => "u");
    await tick();
    h.sources[0].fail(); h.waits[0].fn(); await tick();
    h.sources[1].fail();
    expect(h.waits[1].ms).toBeGreaterThan(h.waits[0].ms);
    h.waits[1].fn(); await tick();
    h.sources[2].open();
    h.sources[2].fail();
    expect(h.waits[2].ms).toBe(backoff(0));
  });

  it("retries when getting the url fails (e.g. signed out)", async () => {
    let fail = true;
    const h = harness(async () => { if (fail) throw new Error("no"); return "u"; });
    await tick();
    expect(h.sources).toHaveLength(0);
    expect(h.waits).toHaveLength(1);
    fail = false;
    h.waits[0].fn(); await tick();
    expect(h.sources).toHaveLength(1);
  });

  it("stops cleanly: closes the source and cancels a pending retry", async () => {
    const h = harness(async () => "u");
    await tick();
    h.sources[0].fail();
    h.stop();
    expect(h.waits[0].cancelled).toBe(true);
    h.waits[0].fn(); await tick();
    expect(h.sources).toHaveLength(1);   // no new connection after stop
  });
});

describe("throttle", () => {
  it("turns a burst into one call", () => {
    vi.useFakeTimers();
    const fn = vi.fn();
    const t = throttle(fn, 300);
    t.call(); t.call(); t.call();
    expect(fn).not.toHaveBeenCalled();
    vi.advanceTimersByTime(300);
    expect(fn).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });
});
