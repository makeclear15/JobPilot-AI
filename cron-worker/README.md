# JobPilot AI — Cloudflare Cron Scheduler

Replaces `.github/workflows/auto-discovery.yml` with a **Cloudflare Workers Cron Trigger** so job discovery runs on time in the cloud (no laptop required, free tier supported).

## Schedule

| Local Time (IST) | UTC Cron Expression | Action |
|---|---|---|
| **10:00 AM IST** | `30 4 * * *` | Wake backend → run discovery → poll Telegram |
| **5:00 PM IST** | `30 11 * * *` | Wake backend → run discovery → poll Telegram |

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
