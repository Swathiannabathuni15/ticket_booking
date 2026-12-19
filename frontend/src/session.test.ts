import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, request, silentRefresh, tokenStore } from "./api";

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

let calls: { url: string; auth: string | null; credentials: RequestCredentials | undefined; csrf: string | null }[];
const expired = vi.fn();

function serve(handler: (url: string, auth: string | null) => Response) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    const h = new Headers(init.headers);
    calls.push({ url, auth: h.get("Authorization"), credentials: init.credentials, csrf: h.get("X-CSRF-Protection") });
    return handler(url, h.get("Authorization"));
  }));
}

beforeEach(() => {
  calls = [];
  tokenStore.clear();
  vi.stubGlobal("window", { dispatchEvent: expired });
  expired.mockClear();
});
afterEach(() => vi.unstubAllGlobals());

describe("cookie sign-in", () => {
  it("keeps the access token in memory and sends the cookie only when asked", async () => {
    tokenStore.set("A1");
    serve(() => json(200, { ok: true }));
    await request("GET", "/me");
    expect(calls[0].auth).toBe("Bearer A1");
    expect(calls[0].credentials).toBe("include");
  });

  it("renews an expired access token once and repeats the call with the new one", async () => {
    tokenStore.set("OLD");
    serve((url, auth) => {
      if (url.endsWith("/auth/refresh")) return json(200, { access_token: "NEW" });
      return auth === "Bearer NEW" ? json(200, { id: 1 }) : json(401, { detail: "expired" });
    });
    expect(await request("GET", "/me")).toEqual({ id: 1 });
    expect(calls.map((c) => c.url.split("/api/v1")[1])).toEqual(["/me", "/auth/refresh", "/me"]);
    expect(calls[1].csrf).toBe("1");
    expect(tokenStore.get()).toBe("NEW");
    expect(expired).not.toHaveBeenCalled();
  });

  it("signs out when the refresh cookie is dead", async () => {
    tokenStore.set("OLD");
    serve((url) => (url.endsWith("/auth/refresh") ? json(401, { detail: "ended" }) : json(401, { detail: "expired" })));
    await expect(request("GET", "/me")).rejects.toBeInstanceOf(ApiError);
    expect(tokenStore.get()).toBeNull();
    expect(expired).toHaveBeenCalled();
  });

  it("many calls failing at once share ONE refresh (the server rotates the cookie on every use)", async () => {
    tokenStore.set("OLD");
    serve((url, auth) => {
      if (url.endsWith("/auth/refresh")) return json(200, { access_token: "NEW" });
      return auth === "Bearer NEW" ? json(200, {}) : json(401, {});
    });
    await Promise.all([request("GET", "/a"), request("GET", "/b"), request("GET", "/c")]);
    expect(calls.filter((c) => c.url.endsWith("/auth/refresh"))).toHaveLength(1);
  });

  it("does not try to renew a failed login (no token yet)", async () => {
    serve(() => json(401, { detail: "Wrong email or password" }));
    await expect(request("POST", "/auth/login", { body: {}, auth: false })).rejects.toThrow("Wrong email or password");
    expect(calls).toHaveLength(1);
  });

  it("a network failure while renewing does not sign the person out", async () => {
    tokenStore.set("X");
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("offline"); }));
    expect(await silentRefresh()).toBeNull();
    expect(tokenStore.get()).toBe("X");   // still signed in: only a dead cookie ends the session
  });
});
