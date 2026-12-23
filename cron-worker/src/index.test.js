import { describe, it, mock, afterEach } from "node:test";
import assert from "node:assert/strict";
import worker, {
  KEEP_ALIVE_MAX_DURATION_MS,
  buildHeaders,
  keepAlive,
  runDiscovery,
} from "./index.js";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
  mock.restoreAll();
});

describe("buildHeaders", () => {
  it("omits Authorization when adminPassword is empty", () => {
    assert.deepEqual(buildHeaders(""), { "Content-Type": "application/json" });
    assert.deepEqual(buildHeaders("   "), { "Content-Type": "application/json" });
    assert.deepEqual(buildHeaders(undefined), { "Content-Type": "application/json" });
  });

  it("includes trimmed Bearer token when adminPassword is set", () => {
    assert.deepEqual(buildHeaders("  secret-123  "), {
      "Content-Type": "application/json",
      Authorization: "Bearer secret-123",
    });
  });
});

describe("keepAlive", () => {
  it("throws if BACKEND_URL is missing or blank", async () => {
    await assert.rejects(() => keepAlive({}), /BACKEND_URL/);
    await assert.rejects(() => keepAlive({ BACKEND_URL: "   " }), /BACKEND_URL/);
  });

  it("returns ok=true on first 200 response and trims trailing slashes", async () => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url, method: init.method, hasSignal: Boolean(init.signal) });
      return new Response("ok", { status: 200 });
    };

    const result = await keepAlive({ BACKEND_URL: "https://example.onrender.com///" });
    assert.deepEqual(result, { ok: true, status: 200, attempts: 1 });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "https://example.onrender.com/health");
    assert.equal(calls[0].method, "GET");
    assert.equal(calls[0].hasSignal, true);
  });

  it("retries across cold-start errors and 503s until 200 OK", async () => {
    let attempt = 0;
    let fakeNow = 0;
    const sleeps = [];

    globalThis.fetch = async () => {
      attempt += 1;
      fakeNow += 20_000;
      if (attempt === 1) {
        throw new Error("The operation timed out");
      }
      if (attempt === 2) {
        return new Response("booting", { status: 503 });
      }
      return new Response("ok", { status: 200 });
    };

    const result = await keepAlive(
      { BACKEND_URL: "https://example.onrender.com" },
      {
        nowFn: () => fakeNow,
        sleepFn: async (ms) => {
          sleeps.push(ms);
          fakeNow += ms;
        },
      }
    );

    assert.deepEqual(result, { ok: true, status: 200, attempts: 3 });
    assert.deepEqual(sleeps, [10_000, 10_000]);
  });

  it("stops within 2-minute max budget without throwing when backend stays down", async () => {
    let fakeNow = 0;
    let attempts = 0;
    const sleeps = [];

    globalThis.fetch = async () => {
      attempts += 1;
      fakeNow += 30_000;
      throw new Error("TimeoutError");
    };

    const result = await keepAlive(
      { BACKEND_URL: "https://example.onrender.com" },
      {
        maxDurationMs: 999_999, // must be capped at 120_000 ms
        nowFn: () => fakeNow,
        sleepFn: async (ms) => {
          sleeps.push(ms);
          fakeNow += ms;
        },
      }
    );

    assert.equal(KEEP_ALIVE_MAX_DURATION_MS, 120_000);
    assert.deepEqual(result, { ok: false, status: null, attempts: 3 });
    assert.ok(fakeNow <= KEEP_ALIVE_MAX_DURATION_MS);
    assert.deepEqual(sleeps, [10_000, 10_000]);
  });

  it("skips final retry sleep when remaining budget is <= retryDelayMs", async () => {
    let fakeNow = 0;
    const sleeps = [];

    globalThis.fetch = async () => {
      fakeNow += 35_000;
      return new Response("booting", { status: 503 });
    };

    const result = await keepAlive(
      { BACKEND_URL: "https://example.onrender.com" },
      {
        nowFn: () => fakeNow,
        sleepFn: async (ms) => {
          sleeps.push(ms);
          fakeNow += ms;
        },
      }
    );

    // Attempt 1: 0->35s, sleep 10s (45s)
    // Attempt 2: 45s->80s, sleep 10s (90s)
    // Attempt 3: 90s->125s (>=120s), breaks without sleeping
    assert.deepEqual(result, { ok: false, status: null, attempts: 3 });
    assert.deepEqual(sleeps, [10_000, 10_000]);
  });
});

describe("runDiscovery", () => {
  it("throws if BACKEND_URL is missing", async () => {
    await assert.rejects(() => runDiscovery({}), /BACKEND_URL/);
  });

  it("wakes backend, triggers discovery with auth header, and polls telegram", async () => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url, method: init.method, auth: init.headers?.Authorization });
      if (url.endsWith("/health")) {
        return new Response("ok", { status: 200 });
      }
      if (url.includes("/api/discovery/run")) {
        return new Response(JSON.stringify({ run_id: "r1" }), { status: 200 });
      }
      if (url.endsWith("/api/telegram/poll")) {
        return new Response(JSON.stringify({ processed: 0 }), { status: 200 });
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    await runDiscovery(
      { BACKEND_URL: "https://example.onrender.com/", ADMIN_PASSWORD: "pw" },
      { sleepFn: async () => {} }
    );

    assert.equal(calls.length, 3);
    assert.equal(calls[0].url, "https://example.onrender.com/health");
    assert.equal(calls[1].url, "https://example.onrender.com/api/discovery/run?use_mock_feeds=false");
    assert.equal(calls[1].method, "POST");
    assert.equal(calls[1].auth, "Bearer pw");
    assert.equal(calls[2].url, "https://example.onrender.com/api/telegram/poll");
    assert.equal(calls[2].method, "POST");
  });

  it("throws if discovery endpoint returns non-2xx", async () => {
    globalThis.fetch = async (url) => {
      if (url.endsWith("/health")) {
        return new Response("ok", { status: 200 });
      }
      return new Response("server error", { status: 500 });
    };

    await assert.rejects(
      () => runDiscovery({ BACKEND_URL: "https://example.onrender.com" }, { sleepFn: async () => {} }),
      /Discovery failed \(HTTP 500\)/
    );
  });

  it("does not throw if telegram poll fails", async () => {
    globalThis.fetch = async (url) => {
      if (url.endsWith("/health")) {
        return new Response("ok", { status: 200 });
      }
      if (url.includes("/api/discovery/run")) {
        return new Response("ok", { status: 200 });
      }
      throw new Error("network blip");
    };

    await assert.doesNotReject(() =>
      runDiscovery({ BACKEND_URL: "https://example.onrender.com" }, { sleepFn: async () => {} })
    );
  });
});

describe("worker handlers", () => {
  it("scheduled routes */13 cron to keepAlive and discovery cron to runDiscovery", async () => {
    const calledUrls = [];
    globalThis.fetch = async (url) => {
      calledUrls.push(url);
      return new Response("ok", { status: 200 });
    };

    const tasks = [];
    const ctx = { waitUntil: (p) => tasks.push(p) };
    const env = { BACKEND_URL: "https://example.onrender.com" };

    await worker.scheduled({ cron: "*/13 3-11 * * *", scheduledTime: Date.now() }, env, ctx);
    await Promise.all(tasks);
    assert.deepEqual(calledUrls, ["https://example.onrender.com/health"]);

    calledUrls.length = 0;
    tasks.length = 0;

    await worker.scheduled({ cron: "0 5,8,11 * * *", scheduledTime: Date.now() }, env, ctx);
    await Promise.all(tasks);
    assert.deepEqual(calledUrls, [
      "https://example.onrender.com/health",
      "https://example.onrender.com/api/discovery/run?use_mock_feeds=false",
      "https://example.onrender.com/api/telegram/poll",
    ]);

    calledUrls.length = 0;
    tasks.length = 0;
    await worker.scheduled({ scheduledTime: Date.now() }, env, ctx);
    await Promise.all(tasks);
    assert.deepEqual(calledUrls, [
      "https://example.onrender.com/health",
      "https://example.onrender.com/api/discovery/run?use_mock_feeds=false",
      "https://example.onrender.com/api/telegram/poll",
    ]);
  });

  it("fetch returns worker metadata JSON", async () => {
    const res = await worker.fetch();
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.ok, true);
    assert.equal(body.service, "jobpilot-cron-scheduler");
    assert.deepEqual(body.schedules_utc, ["*/13 3-11 * * *", "0 5,8,11 * * *"]);
    assert.equal(body.schedules_ist.length, 4);
  });
});
