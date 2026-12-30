# JobPilot AI — Complete Requirements, Architecture, Module & Logic Reference

> **Golden Rule:** AI discovers, filters, scores, drafts, and prepares. **Only the human user can authorize an outgoing application email.**

---

## 1. Expected Outcomes & Verification Map (Where to Check)

Before diving into code, this table defines **what the system is supposed to do** and **where to verify each outcome**.

| # | Expected Outcome | Where to Check |
|---|---|---|
| 1 | **Backend stays awake during IST daytime (8:30 AM – 5:29 PM IST)** and spins down after 15 min idle outside that window (Render free tier). | **Render Logs** (`GET /health` every 13 min) & **Cloudflare Worker Logs** (`jobpilot-cron-scheduler` → Observability / `npx wrangler tail`). |
| 2 | **Automated Job Discovery runs at 10:30 AM, 1:30 PM, and 4:30 PM IST** (`0 5,8,11 * * *` UTC). | **Render Logs** (`POST /api/discovery/run`), **Automation Control Center** (`/api/discovery/logs`), **Telegram Approval Bot** (Start/Stop/Daily Report pings), **Google Sheets** (`Automation_Logs` tab). |
| 3 | **Multi-Source Job Ingestion & Deduplication**: Jobs from Remotive, Arbeitnow, Jobicy, Gmail Job Alerts, Adzuna, Jooble, Public ATS (Greenhouse/Lever), and LinkedIn manual/bulk intake are normalized and deduplicated by `(company, title, canonical_url)` fingerprint + cross-portal key. | **Dashboard / Job Discovery** (`GET /api/jobs`), DB table `job_opportunities`, **Google Sheets** (`Job_Opportunities` tab). |
| 4 | **Deterministic Eligibility Gate (Pre-AI)**: Non-English posts are translated first; roles are accepted/reviewed/rejected strictly by target roles (`.NET`, `C#`, `ASP.NET Core`, `.NET MAUI`, `Mobile App Development`, etc.), explicit exclusions (`Cloud`, `DevOps`, `AWS`, `Azure`, `GCP`, `Java`, `Python`, `PHP`, `Node.js`, `Android`), experience (`2 yrs` baseline), and freshness (`<= 24h`). Rejected roles never trigger auto-send HR emails. | `eligibility_status` (`ACCEPT` / `REVIEW` / `REJECT`) in `job_opportunities` & Job Details UI. |
| 5 | **Weighted AI Scoring (`0–10`)**: Eligible/Review jobs are scored via Gemini (`gemini-3.5-flash-lite`) with Groq fallback (`openai/gpt-oss-20b`), with prompt-injection sanitization. Jobs above `SCORE_THRESHOLD` (`6.0`) proceed to HR research. | `match_score`, `confidence_score`, `ai_explanation` in `job_opportunities` & **Job Details** page. |
| 6 | **HR Contact Research & Quota Protection**: Extracts emails from JD (excluding candidate's own email and `noreply@` / portal domains) and enriches via Hunter.io / Snov.io within daily/monthly caps. | `hr_contacts` & `api_usage_log` tables, **Apply Links** & **HR Contacts** UI (`GET /api/hr/contacts`, `/api/snov/usage`, `/api/hunter/usage`). |
| 7 | **Tailored Email + PDF Cover Letter + Human Approval Gate**: Drafts email and `Dinesh_Cover_letter.pdf` (using verified profile facts only), sends interactive Telegram approval card, and blocks sending until explicitly approved (`PENDING → APPROVED → SENT`). Any edit invalidates prior approval via `content_hash`. | **Approval Center** (`/api/approvals`), **Telegram Approval Bot**, `email_approvals` table, `backend/generated_cover_letters/`. |
| 8 | **Gmail Dispatch & Application Tracking**: Sends email via Gmail OAuth2 (attaching Resume PDF + `Dinesh_Cover_letter.pdf`) with `(job_id, recipient)` duplicate-send lock; logs to `application_tracking` and Google Sheets. | **Application Tracker** (`/api/applications`), Gmail Sent folder, **Google Sheets** (`Email_Approvals`, `Application_Tracking` tabs). |
| 9 | **Scheduled Interview Prep Quiz Bot**: `@jobpilot_quiz_bot` sends 3 concise 1-line MCQs at `10:30, 13:30, 16:30` IST (or on-demand via `/api/quiz/send` or Telegram webhook). | **Telegram Quiz Bot**, `quiz_history` table, **Automation Control Center** (Quiz Topics & Trigger). |

---

## 2. Cloud Scheduling & Why Render Logs Showed Shutdown at 02:36 AM (Not Running at 9:00 AM)

### How Scheduling Actually Works
JobPilot AI runs on **Render Free Tier** (`render.yaml`), which **automatically shuts down (spins down) the web service after 15 minutes of zero HTTP traffic**.

Look at the Render log timestamps from the screenshot:
- `02:20:56 AM` – `02:21:24 AM IST`: `GET /api/discovery/status` (`200 OK`) from IP `49.37.217.1` (user's browser/session).
- `02:36:24 AM IST` (`2026-12-22T21:06:24Z` UTC): Exactly **15 minutes** after the last request (`02:21:24 AM`), Render gracefully shut down the container (`op=shutdown | status=clean`). That shutdown at 2:36 AM is normal Render free-tier behavior.

### Why It Was NOT Awake at 9:00 AM / 10:30 AM IST
1. **Schedule is configured in Cloudflare Workers (`cron-worker/wrangler.toml`), NOT inside Render**:
   - `*/13 3-11 * * *` (UTC) = **8:30 AM – 5:29 PM IST** every 13 minutes → calls `keepAlive()` (`GET /health` retry loop with a **2-minute (`120_000` ms) maximum** cold-start budget).
   - `0 5,8,11 * * *` (UTC) = **10:30 AM, 1:30 PM, 4:30 PM IST** → calls `runDiscovery()` (`wakeUpBackend()` + `POST /api/discovery/run` + `POST /api/telegram/poll`).
2. **Where to check why 8:30 AM / 9:00 AM / 10:30 AM didn't wake Render**:
   - **Check Cloudflare Workers & Pages Dashboard** → `jobpilot-cron-scheduler` → **Triggers / Cron Triggers** & **Logs (Observability)**:
     - Was `npx wrangler deploy` run after the latest `wrangler.toml` edit?
     - Is `BACKEND_URL` pointing to the exact active Render URL (`https://jobpilot-ai-backend-e2l6.onrender.com`)?
     - Is `ADMIN_PASSWORD` set as a Worker secret matching Render's `ADMIN_PASSWORD`? (Note: `/health` is public, but `/api/discovery/run` requires `Authorization: Bearer <ADMIN_PASSWORD>`).
   - **Cold-start handling in `keepAlive()` (`cron-worker/src/index.js`, fixed in `BUG-04`)**:
     - `keepAlive()` now retries `GET /health` with a `30_000` ms per-attempt timeout and `10_000` ms retry delay within a **2-minute (`120_000` ms) maximum** total budget, catching timeouts/non-200 responses cleanly without throwing unhandled Worker errors.
   - **Schedule docs synchronized (`BUG-04`)**: `cron-worker/src/index.js` JSDoc header and `cron-worker/README.md` now match `wrangler.toml` (`8:30 AM – 5:29 PM IST` keep-alive + `10:30 AM, 1:30 PM, 4:30 PM IST` discovery).

---

## 3. System Architecture

```text
┌──────────────────────────────────┐       ┌──────────────────────────────────────────────┐
│  React + TypeScript + Vite UI    │──────▶│         FastAPI Backend (Render)             │
│  (frontend/src/App.tsx)          │       │  app/main.py (Auth, CORS, Lifespan, Routes)  │
│  - Wakes backend & pings /health │       │                                              │
│    every 13m while tab is open   │       │  ┌────────────────────────────────────────┐  │
└──────────────────────────────────┘       │  │      Shared Job-Processing Engine      │  │
                                           │  │  1. Non-English Translate (Gemini/Groq)│  │
┌──────────────────────────────────┐       │  │  2. Deterministic Eligibility Gate     │  │
│  Cloudflare Cron Worker          │──────▶│  │  3. Fingerprint + Cross-Portal Dedup   │  │
│  (cron-worker/src/index.js)      │       │  │  4. Prompt-Injection Sanitizer         │  │
│  - */13 3-11 * * * -> /health    │       │  │  5. Weighted AI Scorer (Gemini / Groq) │  │
│  - 0 5,8,11 * * *  -> discovery  │       │  │  6. HR Research (JD + Hunter + Snov)   │  │
└──────────────────────────────────┘       │  └────────────────────────────────────────┘  │
                                           │                                              │
┌──────────────────────────────────┐       │  ┌──────────────────┐  ┌──────────────────┐  │
│  Telegram Bots (Webhooks / Poll) │◀─────▶│  │ Approval Service │  │    Quiz Bot      │  │
│  - Approval Bot (/webhooks/...)  │       │  │ + Email/PDF Gen  │  │ (IST Scheduler)  │  │
│  - Quiz Bot (/webhooks/quiz-...) │       │  └────────┬─────────┘  └──────────────────┘  │
└──────────────────────────────────┘       └───────────┼──────────────────────────────────┘
                                                       │
                    ┌──────────────────────────────────┼──────────────────────────────────┐
                    ▼                                  ▼                                  ▼
         ┌────────────────────┐            ┌────────────────────┐             ┌────────────────────┐
         │ SQLite (dev) /     │            │ Gmail API (OAuth2) │             │ Google Sheets API  │
         │ PostgreSQL (prod)  │            │ + Resume & CL PDFs │             │ (5-tab Tracker)    │
         └────────────────────┘            └────────────────────┘             └────────────────────┘
```

---

## 4. Module & File Structure

```text
JobPilot-AI/
├── .env.example                          # Environment variable template
├── .github/workflows/ci.yml              # CI: backend pytest + frontend npm run build
├── docker-compose.yml                    # Local container orchestration
├── render.yaml                           # Render Web Service blueprint (Python 3.12.7, free plan)
├── README.md                             # Project overview & deployment summary
├── docs/
│   ├── ARCHITECTURE.md                   # High-level pipeline, scoring weights, safety rules
│   ├── BUG_LIST.md                       # Resolved bugs (BUG-01..03) & enhancements (ENH-01)
│   └── ROADMAP.md                        # 10-phase implementation roadmap
├── cron-worker/
│   ├── wrangler.toml                     # Cloudflare Worker cron triggers & BACKEND_URL var
│   ├── src/index.js                      # scheduled() -> keepAlive() / runDiscovery()
│   └── README.md                         # Worker deployment & local test instructions
├── resumes/
│   └── Dinesh_Palani_Resume.pdf          # Default candidate resume attached to applications
├── frontend/
│   ├── package.json                      # React 18, TypeScript, Vite scripts
│   ├── vite.config.ts                    # Vite dev/build config
│   └── src/
│       ├── main.tsx                      # React root mount
│       ├── styles.css                    # Application styling
│       └── App.tsx                       # Full SPA (8 views, auth, keep-alive, API client)
└── backend/
    ├── Dockerfile                        # Backend container image
    ├── pytest.ini                        # Pytest configuration
    ├── requirements.txt                  # FastAPI, Pydantic, google-genai, psycopg, fpdf2, etc.
    ├── app/
    │   ├── main.py                       # FastAPI app, middleware, lifespan loops, all API routes
    │   ├── core/
    │   │   ├── config.py                 # Pydantic BaseSettings + base64 secret materialization
    │   │   ├── http_retry.py             # request_with_retry() for 429/5xx/timeouts
    │   │   └── logging.py                # Centralized stdout logger + secret redaction filter
    │   ├── models/
    │   │   ├── job.py                    # JobOpportunityInput, EligibilityResult, ScoringResult
    │   │   └── profile.py                # CandidateProfile, ProjectExperience, DEFAULT_PROFILE
    │   ├── db/
    │   │   ├── factory.py                # create_store() -> SQLiteStore or PostgresStore
    │   │   ├── sqlite_store.py           # SQLite persistence (11 tables) + approval hash lock
    │   │   └── postgres_store.py         # PostgreSQL (psycopg) persistence with identical schema
    │   └── services/
    │       ├── discovery_engine.py       # DiscoverySource ABC, build_default_sources(), run_discovery_cycle()
    │       ├── live_sources.py           # Remotive, Arbeitnow, Jobicy, Gmail Alerts, Adzuna, Jooble, PublicATS
    │       ├── linkedin_intake.py        # LinkedIn post URL validation & metadata extraction
    │       ├── fingerprint.py            # URL canonicalization, SHA256 fingerprint, cross-portal key
    │       ├── eligibility_engine.py     # Pre-AI deterministic filter + non-English detector
    │       ├── scoring_engine.py         # Prompt-injection sanitizer + deterministic weighted scorer
    │       ├── gemini_matcher.py         # Gemini + Groq structured JSON scoring & translation
    │       ├── hr_research.py            # JD email extraction, domain inference, Firecrawl/Hunter/Snov enrichment
    │       ├── firecrawl_client.py       # Firecrawl Cloud v2 client with daily/monthly caps & URL guards
    │       ├── hunter_client.py          # Hunter.io API client with daily/monthly quota caps
    │       ├── snov_client.py            # Snov.io OAuth + domain search with daily/monthly quota caps
    │       ├── email_generator.py        # Email & Cover Letter generation (Gemini + deterministic) + PDF
    │       ├── approval_service.py       # Telegram approval cards, inline callbacks, webhook/poll, expiry
    │       ├── gmail_service.py          # Gmail OAuth2 draft/send with PDF attachments & send-lock
    │       ├── sheets_tracker.py         # Google Sheets 5-tab sync adapter
    │       └── quiz_bot.py               # @jobpilot_quiz_bot MCQ generator, IST scheduler, webhook
    ├── scripts/
    │   ├── auth_gmail.py                 # One-time local Gmail OAuth token generator
    │   ├── migrate_sqlite_to_postgres.py # Data migration helper
    │   ├── run_4h_scheduler.py           # Standalone 4h catch-up CLI runner
    │   └── run_4h_job.ps1                # Windows Task Scheduler wrapper
    └── tests/                            # 13 pytest modules covering Phases 1–10, quiz, hosting, reliability
```

---

## 5. Core Application Logic & Functions

### 5.1 App Boot, Middleware & Background Loops (`backend/app/main.py`)
- **`lifespan()`**:
  - Starts `_telegram_poll_loop()` (every 5s) **only if** `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` are set and `TELEGRAM_USE_WEBHOOK=false`.
  - Starts `_quiz_scheduler_loop()` (every 60s) if `QUIZ_BOT_TOKEN` & `TELEGRAM_CHAT_ID` are set; checks `get_due_batch_keys()` against `QUIZ_BATCH_TIMES_IST` (`10:30,13:30,16:30`).
  - Hydrates `DEFAULT_PROFILE` from `store.load_profile()` on startup; closes DB store on shutdown.
- **Middleware**:
  - `request_id_middleware`: Attaches `X-Request-ID` to every request/response.
  - `admin_auth_middleware`: If `ADMIN_PASSWORD` is configured, enforces `Authorization: Bearer <token>` on all `/api/*` routes (constant-time `hmac.compare_digest`).
  - `unhandled_exception_handler`: Logs error with `request_id` and returns sanitized HTTP 500 JSON.

### 5.2 Job Discovery & Intake Pipelines
1. **Multi-Source Discovery (`discovery_engine.py`, `live_sources.py`)**:
   - `build_default_sources()` constructs:
     - **Live free APIs**: `RemotiveJobSource`, `ArbeitnowJobSource`, `JobicyJobSource`.
     - **Gmail Job Alerts**: `GmailJobAlertSource` (`parse_job_alert_email()` parses LinkedIn/Indeed alert emails).
     - **Keyed APIs** (when env keys present): `AdzunaIndiaJobSource`, `JoobleJobSource`, `FirecrawlJobSource` (`instant` web search for recent `.NET`/`C#` ATS & career postings).
     - **Company Watchlist**: `PublicATSJobSource` for enabled companies in `company_watchlist` (Greenhouse/Lever boards).
   - `run_discovery_cycle()` fetches from each source, catches per-source failures into `inaccessible_sources`, passes each job into `intake_and_persist_job()`, and returns `DiscoveryRunReport`.
   - `trigger_discovery_run()` (`POST /api/discovery/run`) sets `_automation_status["is_running"] = True`, sends Telegram `"Automation Started"` / `"Automation Stopped"` pings, logs the run to `automation_logs` + Google Sheets, sends the `"Run & Daily Report"` summary, and triggers `send_matching_jobs_summary()` for new matches above `SCORE_THRESHOLD`.
2. **LinkedIn Intake (`linkedin_intake.py`, `main.py`)**:
   - `POST /api/linkedin/intake`: `validate_linkedin_post_url()` + `extract_from_linkedin_post()` parses single posts or description-only text into `JobOpportunityInput` and feeds `intake_and_persist_job()`.
   - `POST /api/linkedin/parse-upload`: Parses uploaded `.json`, `.csv`, `.xlsx` bulk files into normalized rows.

### 5.3 Shared Job-Processing Engine (`intake_and_persist_job` in `main.py`)
Every discovered or manually submitted job flows through one shared pipeline:
1. **Full-JD Enrichment (`firecrawl_client.py`)**: Before eligibility/scoring, if a non-duplicate job has a short JD (`< firecrawl_min_jd_chars`) and a public scrapable URL (never LinkedIn/Gmail/auth portals), scrapes clean Markdown within `firecrawl_daily_cap`/`firecrawl_monthly_limit`.
2. **Language Check & Translation**: `_is_non_english()` detects non-English text; `translate_job_to_english()` translates title & description via Gemini/Groq before eligibility.
2. **Deterministic Eligibility (`eligibility_engine.py`)**:
   - `evaluate_eligibility(job, profile)` runs **before AI** (AI cannot override a `REJECT`):
     - Rejects closed jobs or postings older than 24h (when `posted_at` is provided).
     - Rejects explicit excluded roles (`Java`, `Python`, `PHP`, `Node.js`, `Android` developer).
     - Requires target role/stack alignment (`.NET`, `C#`, `ASP.NET`, `.NET MAUI`, etc.).
     - Evaluates experience bounds against `profile.total_experience_years` (`2.0` yrs): `0–2`/`2` → `ACCEPT`, `2–3` → `REVIEW`, `3–4` → `REJECT` (unless `explicit_two_year_flexibility`), `5+` → `REJECT`.
3. **Fingerprinting & Deduplication (`fingerprint.py`)**:
   - `compute_job_fingerprint(company, title, canonical_url)` and `compute_cross_portal_key(company, title)`.
   - `store.find_existing_job()` skips redundant AI scoring (`scoring_mode = "duplicate_skipped"`) if already persisted, then `store.upsert_job_opportunity()` merges source metadata.
4. **Prompt-Injection Sanitization & Weighted AI Scoring (`scoring_engine.py`, `gemini_matcher.py`)**:
   - `sanitize_untrusted_text()` strips/flags injection patterns.
   - `evaluate_with_gemini_and_retry()` calls Gemini structured JSON (or Groq fallback, or deterministic `score_job_against_profile()` fallback) using the 7-criteria weighted rubric (`30%` skills, `20%` experience, `15%` responsibilities, `10%` role, `10%` location, `10%` salary, `5%` joining).
   - Sets `proceed_to_hr_research = match_score > threshold` (`6.0`).
5. **HR Contact Research (`hr_research.py`, `hunter_client.py`, `snov_client.py`)**:
   - `research_hr_contact()` extracts emails from the JD, filtering out `DEFAULT_PROFILE.email` and non-HR prefixes/domains (`noreply@`, `support@`, `@linkedin.com`, etc.) via `_is_valid_hr_email()`.
   - If none found in JD, infers domain (`infer_company_domain()`), checks `/careers` and `/contact` via `FirecrawlClient` (when `use_snov=True`), and otherwise queries `HunterClient` or `SnovClient` (Snov gated to `match_score >= 8.0`), enforcing daily & monthly caps logged in `api_usage_log` (usage endpoints: `/api/firecrawl/usage`, `/api/hunter/usage`, `/api/snov/usage`).

### 5.4 Email Generation, Approval Gate & Gmail Send
1. **Drafting (`email_generator.py`)**:
   - `generate_application_email()` uses Gemini (or deterministic fallback) constrained to `_build_verified_profile_facts()` so no unverified claims are invented.
   - `_enforce_verified_email_body()`, `_enforce_verified_cover_letter()`, and `_ensure_paragraph_spacing()` guarantee clean paragraph spacing and a single verified signature block.
   - `render_cover_letter_pdf()` writes a formatted PDF via `fpdf2` to `backend/generated_cover_letters/`.
2. **Human Approval Gate (`approval_service.py`, `sqlite_store.py`)**:
   - `compute_approval_content_hash(recipient, subject, body, attachment)` binds the exact email content.
   - Editing (`PUT /api/approvals/{job_id}/edit`) recomputes the hash and **invalidates any prior approval** (resets `approval_status` to `PENDING`).
   - `build_telegram_approval_card()` sends an interactive Telegram card with **Approve & Send**, **Reject**, and **View** inline buttons.
   - `handle_telegram_callback_data()` (via webhook `/webhooks/telegram` or polling) uses per-job locking (`_get_cb_lock`) so double-taps cannot send twice.
3. **Gmail Send (`gmail_service.py`)**:
   - `send_approved_email()` verifies `approval_status == "APPROVED"` and checks `gmail_message_id` idempotency lock, attaches `RESUME_PDF_PATH` + cover letter PDF (renamed in MIME header to `Dinesh_Cover_letter.pdf`), and sends via Gmail OAuth2 (unless `DRY_RUN_EMAILS=true`).
   - OAuth token/refresh errors (`invalid_grant` / missing token) raise `GmailAuthError` before any Gmail send request is made, returning `error_code: "gmail_auth_required"` without locking the approval as `SEND_FAILED_LOCKED`.
   - `GET /api/gmail/status` reports live Gmail OAuth token health (`ok`, `expired_or_revoked`, `not_configured`); `backend/scripts/auth_gmail.py` uses `access_type="offline", prompt="consent"` and prints `GMAIL_TOKEN_B64` for Render updates.
   - Updates `application_tracking` and syncs to Google Sheets (`sheets_tracker.py`).

### 5.5 Database Schema (`sqlite_store.py` & `postgres_store.py`)
Both stores maintain 11 identical tables:
- `job_opportunities` (jobs, fingerprints, scores, eligibility, viewed/apply status)
- `hr_contacts` (discovered HR emails, verification status, evidence URL)
- `email_approvals` (drafts, `content_hash`, `approval_status`, `gmail_message_id`, expiry)
- `application_tracking` (sent date, email/application/interview status)
- `automation_logs` (run IDs, start/end timestamps, status, error details)
- `candidate_profile` (persisted profile JSON)
- `company_watchlist` (companies for PublicATS discovery)
- `api_usage_log` (Hunter/Snov daily/monthly quota tracking)
- `quiz_history` (sent quiz batch keys & questions to prevent repeats)
- `custom_quiz_topics` & `automatic_quiz_topics` (user-managed interview quiz topics)
- `quiz_roadmap_progress` (step-by-step C# roadmap cursor & `roadmap`/`random` mode, exposed via `GET`/`PUT /api/quiz/roadmap`)

### 5.6 Frontend SPA (`frontend/src/App.tsx`)
Single-page React + TypeScript application with 8 views (`Page` union):
1. `dashboard`: KPI cards, eligibility breakdown, source distribution, score histogram, daily report.
2. `discovery`: Job discovery feed, search/sort, manual & bulk LinkedIn intake, trigger discovery run.
3. `details`: Full JD, AI score breakdown, eligibility reasons, HR research/verify/edit actions, draft trigger.
4. `apply_links`: Direct apply links filtered by `all` / `no_hr` / `with_hr`, mark viewed/applied.
5. `approvals`: Human approval queue — edit subject/body, approve, reject, send.
6. `tracker`: Application tracking table synced with `application_tracking`.
7. `automation`: Discovery run logs, company watchlist management, Snov/Hunter usage meters, Quiz Bot topic manager & manual trigger.
8. `profile`: Live `CandidateProfile` editor & Resume PDF upload (`POST /api/profile/resume`).

Includes automatic backend wake-up (`GET /health` retry with loading banner) and a 13-minute `/health` keep-alive interval while the browser tab is open, plus `/api/discovery/status` polling for the live `"Automation Running"` sidebar indicator.
