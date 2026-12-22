/**
 * Cloudflare Worker Cron Trigger for JobPilot AI.
 *
 * Replaces GitHub Actions scheduled auto-discovery with exact, cloud-native
 * cron triggers running at:
 *   - 10:00 AM IST (04:30 UTC)
 *   -  5:00 PM IST (11:30 UTC)
 *
 * Required secret:
 *   BACKEND_URL     - Base URL of the JobPilot AI backend (e.g. https://jobpilot-ai-backend.onrender.com)
 * Optional secret:
 *   ADMIN_PASSWORD  - Bearer token if ADMIN_PASSWORD is configured on the backend
 */

const MAX_WAKE_ATTEMPTS = 12;
const WAKE_DELAY_MS = 10_000;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function buildHeaders(adminPassword) {
  const headers = { "Content-Type": "application/json" };
  if (adminPassword && adminPassword.trim()) {
    headers["Authorization"] = `Bearer ${adminPassword.trim()}`;
  }
  return headers;
}

async function wakeUpBackend(baseUrl) {
  const healthUrl = `${baseUrl}/health`;
  for (let attempt = 1; attempt <= MAX_WAKE_ATTEMPTS; attempt++) {
    try {
      const res = await fetch(healthUrl, { method: "GET" });
      if (res.ok) {
        console.log(`Backend is awake on attempt ${attempt} (HTTP ${res.status}).`);
        return;
      }
      console.log(`Wake attempt ${attempt}/${MAX_WAKE_ATTEMPTS}: HTTP ${res.status}`);
    } catch (err) {
      console.log(`Wake attempt ${attempt}/${MAX_WAKE_ATTEMPTS} error: ${err.message}`);
    }
    if (attempt < MAX_WAKE_ATTEMPTS) {
      await sleep(WAKE_DELAY_MS);
    }
  }
  console.warn("Backend did not confirm HTTP 200 during wake-up; proceeding to trigger discovery.");
}

async function runDiscovery(env) {
  if (!env.BACKEND_URL || !env.BACKEND_URL.trim()) {
    throw new Error("BACKEND_URL secret is not set on this Cloudflare Worker.");
  }

  const baseUrl = env.BACKEND_URL.trim().replace(/\/+$/, "");
  const headers = buildHeaders(env.ADMIN_PASSWORD);

  await wakeUpBackend(baseUrl);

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
    console.log(`Telegram poll status: HTTP ${telegramRes.status}`);
  } catch (err) {
    console.warn(`Telegram poll error (non-fatal): ${err.message}`);
  }
}

async function keepAlive(env) {
  if (!env.BACKEND_URL || !env.BACKEND_URL.trim()) {
    throw new Error("BACKEND_URL secret is not set on this Cloudflare Worker.");
  }
  const baseUrl = env.BACKEND_URL.trim().replace(/\/+$/, "");
  const healthUrl = `${baseUrl}/health`;
  const res = await fetch(healthUrl, {
    method: "GET",
    signal: AbortSignal.timeout(25_000),
  });
  console.log(`Keep-alive ping ${healthUrl}: HTTP ${res.status}`);
}

export default {
  async scheduled(controller, env, ctx) {
    console.log(`Cron triggered: ${controller.cron} at ${new Date(controller.scheduledTime).toISOString()}`);
    if (controller.cron.startsWith("*/13")) {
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
