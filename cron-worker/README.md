# JobPilot AI — Cloudflare Cron Scheduler

Replaces `.github/workflows/auto-discovery.yml` with a **Cloudflare Workers Cron Trigger** so job discovery runs on time in the cloud (no laptop required, free tier supported).

## Schedule

| Local Time (IST) | UTC Cron Expression | Action |
|---|---|---|
| **8:30 AM – 5:29 PM IST** (every 13 min) | `*/13 3-11 * * *` | Keep-alive `GET /health` ping (up to 2-minute cold-start retry budget) |
| **10:30 AM IST** | `0 5,8,11 * * *` | Wake backend → run discovery → poll Telegram |
| **1:30 PM IST** | `0 5,8,11 * * *` | Wake backend → run discovery → poll Telegram |
| **4:30 PM IST** | `0 5,8,11 * * *` | Wake backend → run discovery → poll Telegram |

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
# Test discovery cron (10:30 AM IST / 05:00 UTC)
curl "http://localhost:8787/__scheduled?cron=0+5+*+*+*"

# Test keep-alive cron
curl "http://localhost:8787/__scheduled?cron=*/13+3-11+*+*+*"
```

## View Logs

```bash
npx wrangler tail
```
