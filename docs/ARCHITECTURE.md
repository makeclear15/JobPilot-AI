# JobPilot AI — Technical Architecture

## 1. High-Level Architecture

Two independent discovery pipelines feed into **one shared job-processing engine** (no duplicated business logic):

```text
[Automation 1: LinkedIn Manual URL Intake] ──┐
                                              ├──▶ [Shared Job-Processing Engine]
[Automation 2: Job Portals / Career Feeds] ──┘
                                                       │
   ┌───────────────────────────────────────────────────┘
   ▼
1. Extract & Normalize Job Data
2. Fingerprint & Duplicate Detection (Company + Title + URL)
3. Deterministic Eligibility Engine (NO AI override allowed)
4. Prompt-Injection Sanitization + Gemini Weighted Scoring (0–10)
5. HR Contact Research & Verification (Verified only enter email queue)
6. Personalized Email Draft Generation
7. Human Approval Gate (Telegram / Dashboard — mandatory before send)
8. Gmail OAuth Send + Google Sheets Tracker + Daily Report
```

---

## 2. Deterministic Eligibility Engine (Pre-AI Gate)

Runs **before** Gemini is ever called:

1. **Role Filter:** Must match `.NET` / `C#` / `ASP.NET Core` / `ASP.NET Web API` / `.NET MAUI` / `.NET Full Stack`.
2. **Explicit Exclusion Filter:** Immediately rejects `Java Developer`, `Python Developer`, `PHP Developer`, `Node.js Developer`, `Android Developer`, generic frontend-only roles—even if overlapping keywords appear.
3. **Experience Filter (Actual = 2 years):**
   - `0–2`, `1–2`, `2` years → **Eligible**
   - `2–3` years → **Review** (check employer flexibility)
   - `3–4` years → **Reject by default** (unless explicit 2-year flexibility)
   - `5+` years → **Auto-Reject**
4. **Freshness & Status:** Reject closed listings and listings posted > 24 hours ago (for new discovery).
5. **Completeness:** Flag missing/unclear critical fields for **Manual Review**.

---

## 3. Weighted AI Scoring Model (0–10)

| Criteria | Weight |
|---|---:|
| Technical skills match | 30% |
| Experience compatibility | 20% |
| Job responsibilities | 15% |
| Role relevance | 10% |
| Location compatibility | 10% |
| Salary compatibility | 10% |
| Joining availability | 5% |

- `9.0–10.0`: Excellent match
- `8.0–8.9`: Strong match
- `7.1–7.9`: Worth reviewing (threshold `> 7.0` proceeds to HR research)
- `<= 7.0`: Reject

---

## 4. Security & AI Safety Controls

- **Untrusted Input Isolation:** Job descriptions, web pages, and recruiter emails are wrapped as untrusted data; known prompt-injection patterns are stripped/flagged and never executed.
- **Least Privilege:** Gemini cannot send emails, alter profile rules, or bypass the deterministic eligibility engine.
- **Approval Integrity:** Approval tokens bind `(job_id, recipient, subject, body_hash, attachment_version)`. Any edit invalidates prior approval.
- **Idempotency:** Duplicate sends are blocked by `(job_id, recipient)` send-lock + Gmail message ID persistence.
