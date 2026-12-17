"""Phase 5 & 6 automated tests: Gemini retry/backoff and HR Contact Research Engine."""

from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.main import app
from app.models.job import JobOpportunityInput
from app.services.gemini_matcher import evaluate_with_gemini_and_retry
from app.services.hr_research import ContactVerificationStatus, research_hr_contact
from app.services.sheets_tracker import GoogleSheetsTracker


def _sample_job(**overrides) -> JobOpportunityInput:
    base = {
        "company": "FinTech Labs",
        "job_title": "ASP.NET Core Developer",
        "job_description": "C# ASP.NET Core Web API SQL Server Entity Framework REST APIs Git",
        "job_location": "Bengaluru",
        "min_experience_years": 2,
        "max_experience_years": 2,
        "job_source": "LinkedIn",
        "source_url": "https://linkedin.com/jobs/view/777",
        "posted_at": datetime.now(timezone.utc) - timedelta(hours=2),
    }
    base.update(overrides)
    return JobOpportunityInput(**base)


def test_17_gemini_api_fails_logs_and_retries_with_backoff():
    sleeps = []

    def failing_llm(api_key, model, prompt):
        raise RuntimeError("429 Rate Limit")

    result, mode, attempts = evaluate_with_gemini_and_retry(
        _sample_job(),
        api_key="fake-key",
        max_retries=3,
        base_delay_seconds=0.5,
        llm_callable=failing_llm,
        sleep_fn=lambda d: sleeps.append(d),
    )
    assert attempts == 3
    assert sleeps == [0.5, 1.0]
    assert mode == "deterministic_fallback_after_error"
    assert any("Gemini unavailable after 3 retries" in r for r in result.reasons_for_rejection)


def test_12_hr_email_not_found_blocks_approval_queue():
    hr = research_hr_contact("JOB-12", _sample_job())
    assert hr.verification_status == ContactVerificationStatus.NOT_FOUND
    assert hr.hr_email is None
    assert hr.can_enter_approval_queue is False
    assert hr.fallback_application_url == "https://linkedin.com/jobs/view/777"


def test_hr_ignores_noreply_and_verifies_published_email():
    hr_noreply = research_hr_contact(
        "JOB-13",
        _sample_job(job_description="C# ASP.NET Core developer. Automated mail from noreply@fintech.com"),
    )
    assert hr_noreply.verification_status == ContactVerificationStatus.NOT_FOUND
    assert hr_noreply.can_enter_approval_queue is False

    hr_verified = research_hr_contact(
        "JOB-14",
        _sample_job(job_description="C# ASP.NET Core developer. Apply at talent@fintech.com"),
    )
    assert hr_verified.verification_status == ContactVerificationStatus.VERIFIED
    assert hr_verified.hr_email == "talent@fintech.com"
    assert hr_verified.can_enter_approval_queue is True


def test_hr_ignores_candidate_own_email():
    hr_self = research_hr_contact(
        "JOB-SELF",
        _sample_job(job_description="This job alert was sent to dinesh15831@gmail.com. C# ASP.NET Core."),
    )
    assert hr_self.verification_status == ContactVerificationStatus.NOT_FOUND
    assert hr_self.hr_email is None
    assert hr_self.can_enter_approval_queue is False


def test_intake_persists_hr_contact_for_high_scoring_job(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "hr_test.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    job = _sample_job(job_description="C# ASP.NET Core SQL Server REST APIs Entity Framework. Email hr@fintech.com")
    resp = client.post("/api/jobs/intake", json=job.model_dump(mode="json"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["hr_contact"]["verification_status"] == "Verified"
    assert body["hr_contact"]["hr_email"] == "hr@fintech.com"

    contacts = client.get("/api/hr/contacts").json()
    assert len(contacts) == 1
    assert contacts[0]["hr_email"] == "hr@fintech.com"


def test_snov_domain_cache_and_daily_quota_cap(tmp_path):
    from app.services.snov_client import SnovClient

    class _DummyResp:
        def __init__(self, payload):
            self._p = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._p

    calls = []
    def fake_post(url, data=None, headers=None, timeout=15):
        calls.append(url)
        if "oauth" in url:
            return _DummyResp({"access_token": "tok"})
        return _DummyResp({"emails": [{"email": "ta@zoho.com", "firstName": "Priya", "lastName": "S", "position": "Technical Recruiter", "status": "verified"}]})

    store = SQLiteStore(str(tmp_path / "snov.db"))
    snov = SnovClient("cid", "csec", store=store, monthly_limit=50, daily_cap=1, http_post=fake_post)
    job = _sample_job(company="Zoho", source_url="https://zoho.com/careers/1", job_description="C# ASP.NET Core developer")

    # First call uses 1 Snov credit and caches verified HR contact
    hr1 = research_hr_contact("JOB-Z1", job, store=store, snov_client=snov, use_snov=True)
    assert hr1.hr_email == "ta@zoho.com"
    assert hr1.contact_source == "Snov.io"
    store.save_hr_contact({
        "contact_id": hr1.contact_id,
        "job_id": hr1.job_id,
        "company": hr1.company,
        "company_domain": hr1.company_domain,
        "recruiter_name": hr1.recruiter_name,
        "hr_designation": hr1.hr_designation,
        "hr_email": hr1.hr_email,
        "contact_source": hr1.contact_source,
        "verification_status": hr1.verification_status.value,
        "evidence_url": hr1.evidence_url,
        "research_date": hr1.research_date,
    })

    # Second call for same company/domain hits SQLite Domain Cache with 0 Snov credits
    hr2 = research_hr_contact("JOB-Z2", job, store=store, snov_client=snov, use_snov=True)
    assert hr2.hr_email == "ta@zoho.com"
    assert hr2.contact_source == "Domain Cache"
    assert snov.remaining_quota()["daily_used"] == 1

    # Third call for a different domain respects daily_cap=1
    job_other = _sample_job(company="OtherCo", source_url="https://otherco.com/jobs/9", job_description="C# ASP.NET Core")
    hr3 = research_hr_contact("JOB-O1", job_other, store=store, snov_client=snov, use_snov=True)
    assert hr3.verification_status == ContactVerificationStatus.NOT_FOUND
    store.close()
