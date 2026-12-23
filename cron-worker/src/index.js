/**
 * Cloudflare Worker Cron Trigger for JobPilot AI.
 *
 * Schedules (configured in wrangler.toml, always UTC):
 *   - `*\/13 3-11 * * *` -> Keep-alive `/health` ping every 13 min from 8:30 AM - 5:29 PM IST (03:00-11:59 UTC)
 *   - `0 5,8,11 * * *`  -> Job discovery + Telegram poll at 10:30 AM, 1:30 PM, 4:30 PM IST
 *
 * Configuration:
 *   BACKEND_URL     - Base URL of the JobPilot AI backend (e.g. https://jobpilot-ai-backend-e2l6.onrender.com)
 *   ADMIN_PASSWORD  - Optional Bearer token secret if ADMIN_PASSWORD is configured on the backend
 */

const MAX_WAKE_ATTEMPTS = 12;
const WAKE_DELAY_MS = 10_000;

export const KEEP_ALIVE_MAX_DURATION_MS = 120_000;
export const KEEP_ALIVE_ATTEMPT_TIMEOUT_MS = 30_000;
export const KEEP_ALIVE_RETRY_DELAY_MS = 10_000;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function buildHeaders(adminPassword) {
  const headers = { "Content-Type": "application/json" };
  if (adminPassword && adminPassword.trim()) {
    headers["Authorization"] = `Bearer ${adminPassword.trim()}`;
  }
  return headers;
}

export async function wakeUpBackend(baseUrl, options = {}) {
  const maxAttempts = options.maxAttempts ?? MAX_WAKE_ATTEMPTS;
  const delayMs = options.delayMs ?? WAKE_DELAY_MS;
  const sleepFn = options.sleepFn ?? sleep;
  const healthUrl = `${baseUrl}/health`;

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      const res = await fetch(healthUrl, { method: "GET" });
      await res.body?.cancel?.().catch(() => {});
      if (res.ok) {
        console.log(`Backend is awake on attempt ${attempt} (HTTP ${res.status}).`);
        return true;
      }
      console.log(`Wake attempt ${attempt}/${maxAttempts}: HTTP ${res.status}`);
    } catch (err) {
      console.log(`Wake attempt ${attempt}/${maxAttempts} error: ${err.message}`);
    }
    if (attempt < maxAttempts) {
      await sleepFn(delayMs);
    }
  }
  console.warn("Backend did not confirm HTTP 200 during wake-up; proceeding to trigger discovery.");
  return false;
}

export async function runDiscovery(env, options = {}) {
  if (!env.BACKEND_URL || !env.BACKEND_URL.trim()) {
    throw new Error("BACKEND_URL secret is not set on this Cloudflare Worker.");
  }

  const baseUrl = env.BACKEND_URL.trim().replace(/\/+$/, "");
  const headers = buildHeaders(env.ADMIN_PASSWORD);

  await wakeUpBackend(baseUrl, options);

  const discoveryUrl = `${baseUrl}/api/discovery/run?use_mock_feeds=false`;
  console.log(`Triggering job discovery: POST ${discoveryUrl}`);
  const discoveryRes = await fetch(discoveryUrl, {
    method: "POST",
    headers,
    signal: AbortSignal.timeout(120_000),
  });

  const discoveryBody = await discoveryRes.text();
  if (!discoveryRes.ok) {
    throw new Error(`Discovery failed (HTTP ${discoveryRes.status}): ${discoveryBody.slice(0, 500)}`);
  }
  console.log(`Discovery succeeded (HTTP ${discoveryRes.status}): ${discoveryBody.slice(0, 500)}`);

  const telegramUrl = `${baseUrl}/api/telegram/poll`;
  try {
    console.log(`Polling Telegram callbacks: POST ${telegramUrl}`);
    const telegramRes = await fetch(telegramUrl, {
      method: "POST",
      headers,
    });
    await telegramRes.body?.cancel?.().catch(() => {});
    console.log(`Telegram poll status: HTTP ${telegramRes.status}`);
  } catch (err) {
    console.warn(`Telegram poll error (non-fatal): ${err.message}`);
  }
}

export async function keepAlive(env, options = {}) {
  if (!env.BACKEND_URL || !env.BACKEND_URL.trim()) {
    throw new Error("BACKEND_URL secret is not set on this Cloudflare Worker.");
  }

  const baseUrl = env.BACKEND_URL.trim().replace(/\/+$/, "");
  const healthUrl = `${baseUrl}/health`;

  const maxDurationMs = Math.min(
    KEEP_ALIVE_MAX_DURATION_MS,
    Math.max(1, options.maxDurationMs ?? KEEP_ALIVE_MAX_DURATION_MS)
  );
  const attemptTimeoutMs = Math.max(1, options.attemptTimeoutMs ?? KEEP_ALIVE_ATTEMPT_TIMEOUT_MS);
  const retryDelayMs = Math.max(0, options.retryDelayMs ?? KEEP_ALIVE_RETRY_DELAY_MS);
  const nowFn = options.nowFn ?? Date.now;
  const sleepFn = options.sleepFn ?? sleep;

  const deadline = nowFn() + maxDurationMs;
  let attempt = 0;

  while (nowFn() < deadline) {
    attempt += 1;
    const remainingBeforeAttempt = deadline - nowFn();
    if (remainingBeforeAttempt <= 0) {
      break;
    }

    const perAttemptTimeout = Math.max(1, Math.min(attemptTimeoutMs, remainingBeforeAttempt));
    try {
      const res = await fetch(healthUrl, {
        method: "GET",
        signal: AbortSignal.timeout(perAttemptTimeout),
      });
      await res.body?.cancel?.().catch(() => {});
      if (res.ok) {
        console.log(`Keep-alive ping ${healthUrl} succeeded on attempt ${attempt}: HTTP ${res.status}`);
        return { ok: true, status: res.status, attempts: attempt };
      }
      console.warn(`Keep-alive attempt ${attempt} (${healthUrl}): HTTP ${res.status}`);
    } catch (err) {
      console.warn(`Keep-alive attempt ${attempt} (${healthUrl}) error: ${err.message}`);
    }

    const remainingAfterAttempt = deadline - nowFn();
    if (remainingAfterAttempt <= 0) {
      break;
    }

    if (retryDelayMs > 0) {
      if (remainingAfterAttempt <= retryDelayMs) {
        break;
      }
      await sleepFn(retryDelayMs);
    }
  }

  console.warn(
    `Keep-alive ping ${healthUrl} did not receive HTTP 200 within ${maxDurationMs}ms (${attempt} attempt(s)).`
  );
  return { ok: false, status: null, attempts: attempt };
}

export default {
  async scheduled(controller, env, ctx) {
    const cronExpr = controller?.cron ?? "";
    console.log(`Cron triggered: ${cronExpr} at ${new Date(controller.scheduledTime).toISOString()}`);
    if (cronExpr.startsWith("*/13")) {
      ctx.waitUntil(keepAlive(env));
    } else {
      ctx.waitUntil(runDiscovery(env));
    }
  },

  async fetch() {
    return Response.json({
      ok: true,
      service: "jobpilot-cron-scheduler",
      schedules_utc: ["*/13 3-11 * * *", "0 5,8,11 * * *"],
      schedules_ist: ["Keep-alive every 13 min (8:30 AM - 5:29 PM IST)", "10:30 AM IST", "1:30 PM IST", "4:30 PM IST"],
    });
  },
};
