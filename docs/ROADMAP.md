# JobPilot AI — Implementation Roadmap

- **Phase 1: Foundation** *(Current)* — Environment audit, project structure, `.env.example`, profile source-of-truth, deterministic eligibility engine, fingerprint deduplicator, weighted scoring engine, FastAPI base endpoints, Phase 1 unit tests.
- **Phase 2: Database & Tracking** — SQLAlchemy models (SQLite local / PostgreSQL prod), migrations, normalized job fingerprints, Google Sheets 5-tab tracker adapter.
- **Phase 3: LinkedIn Intake (Automation 1)** — Permitted manual post URL intake endpoint & UI form, post parsing, shared engine integration.
- **Phase 4: Multi-Source Discovery (Automation 2)** — Permitted APIs/RSS/career-page connectors (Naukri/Indeed/LinkedIn Jobs/Wellfound/company pages where permitted), 4-hour scheduler, rolling 24h filter, source health reporting.
- **Phase 5: Gemini AI Processing** — Live `google-genai` structured JSON scoring & explanation generation with retry/backoff and quota tracking.
- **Phase 6: HR Contact Research** — Public recruiter/TA contact lookup, verification status (`Verified`, `Partially verified`, `Unverified`, `Not found`), fallback to application URL.
- **Phase 7: Email Automation** — Personalized draft generation, Gmail OAuth draft/send with resume attachment and duplicate-send lock.
- **Phase 8: Human Approval System** — Telegram bot inline actions + Approval Center queue, expiry timer, edit-invalidates-approval rule.
- **Phase 9: React + TypeScript Dashboard** — All 7 SaaS pages (Dashboard, Job Discovery, Job Details, Approval Center, Application Tracker, Automation Control Center, Profile Settings).
- **Phase 10: DevSecOps** — Full 20-scenario E2E test suite, linting, security checks, Dockerfile, `docker-compose.yml`, GitHub Actions CI/CD.
