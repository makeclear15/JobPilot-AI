# JobPilot AI — Cloudflare Cron Scheduler

Replaces `.github/workflows/auto-discovery.yml` with a **Cloudflare Workers Cron Trigger** so job discovery runs on time in the cloud (no laptop required, free tier supported).

## Schedule

Uses a single combined cron expression: **`0 5,8,11 * * *`** (1 of 5 free-tier cron slots).

| Local Time (IST) | UTC Time | Purpose | Action |
|---|---|---|---|
| **10:30 AM IST** | `05:00 UTC` | Main job-posting window | Wake backend → run discovery → poll Telegram |
| **1:30 PM IST** | `08:00 UTC` | Afternoon check | Wake backend → run discovery → poll Telegram |
| **4:30 PM IST** | `11:00 UTC` | Late afternoon check | Wake backend → run discovery → poll Telegram |

## Deploy

From `cron-worker/`:

```bash
# 1. Authenticate with Cloudflare
npx wrangler login

# 2. Set secrets (never commit these)
npx wrangler secret put BACKEND_URL
# Example value: https://jobpilot-ai-backend.onrender.com

npx wrangler secret put ADMIN_PASSWORD
# Same value as ADMIN_PASSWORD on your backend

# 3. Deploy the Worker and register the cron triggers
npx wrangler deploy
```

## Local Test

```bash
npx wrangler dev --test-scheduled
```

Then in another terminal:

```bash
curl "http://localhost:8787/__scheduled?cron=30+4+*+*+*"
```

## View Logs

```bash
npx wrangler tail
```
