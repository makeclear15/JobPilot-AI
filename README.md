# JobPilot AI

**AI-Powered Intelligent Job Discovery, Resume Matching & Application Automation Platform**

> **Golden Rule:** AI can discover, analyze, recommend, and prepare. **Only you can authorize an application email to be sent.**

---

## 1. Environment & Stack Status

| Component | Planned Stack | Local Status | Notes |
|---|---|---|---|
| **Backend API** | Python + FastAPI | Ready (`Python 3.14` via `py`) | Modular shared engine |
| **Frontend Dashboard** | React + TypeScript | Ready (`Node v24.21`, `npm 11.19`) | Planned in Phase 9 |
| **Database (Local Dev)** | SQLite (dev) / PostgreSQL (prod) | `psql` not installed locally | Uses SQLAlchemy so local runs on SQLite and Docker/Cloud runs on PostgreSQL |
| **AI Engine** | Google Gemini API (`google-genai`) | Requires `GEMINI_API_KEY` | Deterministic rule engine runs *before* Gemini; mock/rule-based fallback in tests |
| **Email** | Gmail OAuth | Connected via Antigravity Gmail plugin (`dinesh15831@gmail.com`) | Direct API OAuth creds needed for standalone backend |
| **Tracking** | Google Sheets API | Requires Google Service Account / OAuth | Mocked in Phase 1–2 tests until creds provided |
| **Approvals** | Telegram Bot + Web Dashboard | Requires `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` | Built in Phase 8 |
| **Containers** | Docker / Docker Compose | `docker` not installed locally | `Dockerfile` & `docker-compose.yml` added in Phase 10 |

---

## 2. Credentials Required (When Enabling Live Integrations)

Do **not** commit `.env` or any secrets to Git. Copy `.env.example` to `.env`:

- `GEMINI_API_KEY` — Google AI Studio API key (free tier has RPM/RPD limits; a Gemini Pro consumer subscription does **not** grant unlimited API access).
- `DATABASE_URL` — `sqlite:///./jobpilot.db` for local Windows dev, or `postgresql+psycopg://...` for PostgreSQL.
- `GOOGLE_SHEETS_CREDENTIALS_PATH` & `GOOGLE_SHEET_ID` — For `JobPilot AI – Job Application Tracker`.
- `GMAIL_CREDENTIALS_PATH` — OAuth client JSON for draft/send (never passwords).
- `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` — For one-tap human approval notifications.

---

## 3. Running Phase 1 Locally (Windows)

```powershell
cd C:\Users\Dinesh\.gemini\antigravity\scratch\JobPilot-AI\backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -v
uvicorn app.main:app --reload --port 8000
```
