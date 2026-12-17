"""Phase 2 automated tests for SQLite persistence, approval locks, and Google Sheets 5-tab tracker."""

from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.main import app
from app.services.fingerprint import compute_cross_portal_key, compute_job_fingerprint
from app.services.sheets_tracker import GoogleSheetsTracker, TABS_SCHEMA


def test_sqlite_cross_portal_merge_and_dedup():
    store = SQLiteStore(":memory:")
    cross_key = compute_cross_portal_key("Acme Corp", ".NET Developer")

    r1 = store.upsert_job_opportunity(
        {
            "job_id": "JOB-1",
            "fingerprint": compute_job_fingerprint("Acme Corp", ".NET Developer", "https://naukri.com/1"),
            "cross_portal_key": cross_key,
            "company": "Acme Corp",
            "job_title": ".NET Developer",
            "job_description": "C# ASP.NET Core SQL Server",
            "job_source": "Naukri",
            "source_url": "https://naukri.com/1",
            "eligibility_status": "ACCEPT",
            "job_processing_status": "READY_FOR_HR_RESEARCH",
        }
    )
    r2 = store.upsert_job_opportunity(
        {
            "job_id": "JOB-2",
            "fingerprint": compute_job_fingerprint("Acme Corp", ".NET Developer", "https://indeed.com/2"),
            "cross_portal_key": cross_key,
            "company": "Acme Corp",
            "job_title": ".NET Developer",
            "job_description": "C# ASP.NET Core SQL Server",
            "job_source": "Indeed",
            "source_url": "https://indeed.com/2",
            "eligibility_status": "ACCEPT",
            "job_processing_status": "READY_FOR_HR_RESEARCH",
        }
    )
    assert r1["action"] == "inserted"
    assert r2["action"] == "merged"
    assert r2["job_id"] == "JOB-1"
    assert r2["sources_count"] == 2
    assert len(store.list_jobs()) == 1
    store.close()


def test_13_15_19_approval_gate_duplicate_lock_and_edit_invalidation():
    store = SQLiteStore(":memory:")
    store.save_email_draft("JOB-10", "hr@acme.com", "Application for .NET Developer", "Initial body")

    # Scenario 13: Approval not received -> DO NOT SEND
    assert store.mark_email_sent("JOB-10", "msg-001") is False

    # Approve, then edit body -> Scenario 19: must invalidate approval
    assert store.approve_email("JOB-10")["status"] == "APPROVED"
    store.save_email_draft("JOB-10", "hr@acme.com", "Application for .NET Developer", "Edited body")
    assert store.get_email_approval("JOB-10")["approval_status"] == "PENDING"
    assert store.mark_email_sent("JOB-10", "msg-001") is False

    # Re-approve and send once -> Scenario 15: second send blocked
    assert store.approve_email("JOB-10")["status"] == "APPROVED"
    assert store.mark_email_sent("JOB-10", "msg-001") is True
    assert store.mark_email_sent("JOB-10", "msg-002") is False
    store.close()


def test_sheets_five_tabs_and_mock_sync():
    assert list(TABS_SCHEMA.keys()) == [
        "Job Opportunities",
        "HR Contacts",
        "Email Approvals",
        "Application Tracking",
        "Automation Logs",
    ]
    tracker = GoogleSheetsTracker()
    res = tracker.append_job_opportunity(
        {
            "job_id": "JOB-99",
            "company": "Contoso",
            "job_title": "ASP.NET Core Developer",
            "job_description": "C# ASP.NET Core REST APIs",
            "job_source": "LinkedIn",
            "source_url": "https://linkedin.com/jobs/99",
            "eligibility_status": "ACCEPT",
            "job_processing_status": "READY_FOR_HR_RESEARCH",
        }
    )
    assert res["mode"] == "mock"
    assert res["rows"] == 1


def test_intake_api_persists_to_sqlite_and_sheets(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "test_api.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    payload = {
        "company": "Zoho",
        "job_title": ".NET Developer",
        "job_description": "C# ASP.NET Core Web API SQL Server Entity Framework REST APIs",
        "job_location": "Chennai",
        "min_experience_years": 2,
        "max_experience_years": 2,
        "job_source": "Zoho Careers",
        "source_url": "https://careers.zoho.com/dotnet-1",
        "posted_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
    }
    resp = client.post("/api/jobs/intake", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["storage_action"] == "inserted"
    assert body["sheets_sync"]["mode"] == "mock"

    jobs = client.get("/api/jobs").json()
    assert len(jobs) == 1
    assert jobs[0]["company"] == "Zoho"
