# JobPilot AI

**AI-Powered Job Discovery, Resume Matching, Human-in-the-Loop Email Outreach & Interview Quiz Platform**

> **Golden Rule:** AI discovers, scores, drafts, and prepares. **Only you can authorize an application email to be sent.**

---

## Overview

JobPilot AI automates the repetitive parts of technical job hunting while keeping full human control over every outgoing application:

- **Multi-Source Job Discovery**: Fetches roles from live job APIs (Arbeitnow, Adzuna, Jooble), Gmail job alerts (LinkedIn / Indeed), and manual or bulk LinkedIn post intake (JSON, CSV, Excel, or description-only posts).
- **Deterministic Eligibility + AI Scoring**: Runs rule-based filtering (tech stack, experience bounds, exclusions, non-English auto-translation) before scoring candidates (`0–10`) with Gemini / Groq.
- **HR Contact Discovery**: Extracts published recruiter emails from job posts and optionally enriches company domains via Snov.io / Hunter.io with strict daily/monthly quota caps.
- **Human-in-the-Loop Approval & Gmail Outreach**: Drafts tailored cover letters (PDF) and application emails, sends interactive **Telegram** approval cards (with webhook support), and dispatches via Gmail API only after explicit approval.
- **Analytics & Application Tracker**: Full React + TypeScript dashboard synced with SQLite/PostgreSQL and Google Sheets.
- **Scheduled Interview Prep Bot**: Dedicated `@jobpilot_quiz_bot` delivering concise 1-line technical MCQs to Telegram on an IST schedule (`10:30`, `13:30`, `16:30` IST) or on-demand.

---

## Screenshots

### Analytics Dashboard & KPIs
![Analytics Dashboard Overview](docs/screenshots/dashboard-overview.png)

### Eligibility Breakdown, Sources & Score Distribution
![Analytics Charts and Trends](docs/screenshots/dashboard-analytics.png)

### Application Tracker
![Application Tracker](docs/screenshots/application-tracker.png)

### Automation Control & Quiz Bot
![Automation Control Center](docs/screenshots/automation-control.png)

---

## Architecture

```text
┌─────────────────────────┐      ┌──────────────────────────────────┐
│   React + Vite UI       │─────▶│   FastAPI Backend (Render)       │
│  (Analytics, Discovery, │      │  - Eligibility & Gemini Scorer   │
│   Approvals, Tracker)   │      │  - HR Research (Snov / Hunter)   │
└─────────────────────────┘      │  - Gmail OAuth + PDF Cover Letter│
                                 │  - Google Sheets Sync            │
┌─────────────────────────┐      │  - SQLite (dev) / Postgres (prod)│
│ Cloudflare Cron Worker  │─────▶└──────────────────────────────────┘
│ - Keep-alive (9AM-5PM)  │                 ▲           ▲
│ - Scheduled Discovery   │                 │           │
└─────────────────────────┘      ┌──────────┴───┐   ┌───┴──────────┐
                                 │ Approval Bot │   │  Quiz Bot    │
                                 │  (Webhook)   │   │  (Webhook)   │
                                 └──────────────┘   └──────────────┘
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Backend** | Python 3.12+, FastAPI, Pydantic, Uvicorn |
| **Frontend** | React, TypeScript, Vite |
| **Database** | SQLite (local dev) / PostgreSQL via `psycopg` (production) |
| **AI & LLM** | Google Gemini API (`google-genai`), Groq API fallback |
| **Outreach & Sync** | Gmail API (OAuth2), Google Sheets API, `fpdf2` |
| **Notifications & Bots** | Telegram Bot API (Approval Webhook + Quiz Webhook) |
| **Scheduling** | Cloudflare Workers Cron Triggers (`cron-worker/`) |

---

## Local Setup

### 1. Backend
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -v
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend
```powershell
cd frontend
npm install
npm run dev
```

### 3. Environment Variables
Copy `.env.example` to `.env` and configure your keys (never commit `.env` or credential JSONs):
- `GEMINI_API_KEY`, `GROQ_API_KEY`
- `DATABASE_URL` (`sqlite:///./jobpilot.db` or PostgreSQL URL)
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_WEBHOOK_SECRET`, `TELEGRAM_USE_WEBHOOK`
- `QUIZ_BOT_TOKEN`, `QUIZ_WEBHOOK_SECRET`
- `GMAIL_CREDENTIALS_PATH`, `DRY_RUN_EMAILS` (`false` to send live emails via Gmail)
- `GOOGLE_SHEETS_CREDENTIALS_PATH`, `GOOGLE_SHEET_ID`

---

## Cloud Deployment & Scheduling

- **Backend**: Deployed on Render (`render.yaml`).
- **Cloudflare Cron Worker** (`cron-worker/`):
  - `*/13 3-11 * * *` — Lightweight `/health` keep-alive ping every 13 minutes from **8:30 AM – 5:29 PM IST** (stays well within Render's 750 free hours/month).
  - `0 5,8,11 * * *` — Triggers live Job Discovery at **10:30 AM, 1:30 PM, and 4:30 PM IST**.
- **Outside 9 AM – 5 PM IST**:
  - Opening the frontend automatically wakes the backend (with a loading spinner) and pings `/health` every 13 minutes while the tab stays open.
  - Telegram Approval (`/webhooks/telegram`) and Quiz (`/webhooks/quiz-telegram`) webhooks wake the backend on demand whenever you interact with either bot.
