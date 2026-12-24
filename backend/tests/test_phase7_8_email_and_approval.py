"""Phase 7 & 8 automated tests: email generation, Gmail failure lock, and human approval gate."""

from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.main import app
from app.services.approval_service import handle_telegram_callback_data
from app.services.gmail_service import send_approved_email
from app.services.sheets_tracker import GoogleSheetsTracker


def test_14_rejected_email_cannot_be_sent(tmp_path, monkeypatch):
    store = SQLiteStore(str(tmp_path / "rej.db"))
    monkeypatch.setattr("app.main.store", store)
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    store.save_email_draft("JOB-R1", "hr@acme.com", "Subject", "Body")
    assert client.post("/api/approvals/JOB-R1/reject").json()["status"] == "REJECTED"
    send_res = client.post("/api/approvals/JOB-R1/send").json()
    assert send_res["status"] == "blocked"
    assert "rejected" in send_res["reason"].lower()


def test_18_gmail_send_failure_locks_against_blind_resend():
    store = SQLiteStore(":memory:")
    store.save_email_draft("JOB-F1", "hr@acme.com", "Subject", "Body")
    store.approve_email("JOB-F1")

    def failing_gmail(recipient, subject, body, attachment):
        raise ConnectionError("Gmail API 503 Unavailable")

    res1 = send_approved_email(store, "JOB-F1", dry_run=False, gmail_send_fn=failing_gmail)
    assert res1["status"] == "send_failed"
    assert store.get_email_approval("JOB-F1")["approval_status"] == "SEND_FAILED_LOCKED"

    # Subsequent blind resend attempt must be blocked
    res2 = send_approved_email(store, "JOB-F1", dry_run=False, gmail_send_fn=lambda *a: "msg-ok")
    assert res2["status"] == "blocked"
    assert "blind resending" in res2["reason"].lower()
    store.close()


def test_full_e2e_draft_telegram_edit_approve_dryrun_send(tmp_path, monkeypatch):
    store = SQLiteStore(str(tmp_path / "e2e.db"))
    monkeypatch.setattr("app.main.store", store)
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    monkeypatch.setattr("app.main.settings.telegram_bot_token", "")
    monkeypatch.setattr("app.main.settings.gemini_api_key", "")
    monkeypatch.setattr("app.main.settings.groq_api_key", "")
    monkeypatch.setattr("app.main.settings.hunter_api_key", "")
    monkeypatch.setattr("app.main.settings.snov_client_id", "")
    monkeypatch.setattr("app.main.settings.dry_run_emails", True)
    monkeypatch.setattr("app.main.settings.auto_send_hr_emails", False)
    client = TestClient(app)

    job_payload = {
        "company": "FinTech Labs",
        "job_title": ".NET Developer",
        "job_description": "C# ASP.NET Core Web API SQL Server Entity Framework REST APIs. Email hr@fintech.com",
        "job_location": "Bengaluru",
        "min_experience_years": 2,
        "max_experience_years": 2,
        "job_source": "LinkedIn",
        "source_url": "https://linkedin.com/jobs/view/888",
        "posted_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
    }
    intake = client.post("/api/jobs/intake", json=job_payload).json()
    job_id = intake["job_id"]

    draft_resp = client.post(f"/api/approvals/{job_id}/draft").json()
    assert draft_resp["draft"]["status"] == "PENDING"
    assert "APPROVE AND SEND" in draft_resp["telegram_card"]["actions"]
    assert "AVASOFT" in draft_resp["telegram_card"]["message_text"]
    assert "https://dineshpalaniportfolio.lovable.app/" in draft_resp["telegram_card"]["message_text"]
    assert "https://www.linkedin.com/in/dineshpalani-dev/" in draft_resp["telegram_card"]["message_text"]

    # Approve -> Edit -> Approval invalidated -> Re-approve -> Dry-run send -> Duplicate blocked
    assert client.post(f"/api/approvals/{job_id}/approve").json()["status"] == "APPROVED"
    client.put(
        f"/api/approvals/{job_id}/edit",
        json={"recipient": "hr@fintech.com", "subject": "Updated Subject", "body": "Updated Body"},
    )
    assert client.post(f"/api/approvals/{job_id}/send").json()["status"] == "blocked"
    assert client.post(f"/api/approvals/{job_id}/approve").json()["status"] == "APPROVED"
    assert client.post(f"/api/approvals/{job_id}/send").json()["status"] == "dry_run_sent"
    assert client.post(f"/api/approvals/{job_id}/send").json()["status"] == "blocked"


def test_telegram_callback_approve_and_reject():
    store = SQLiteStore(":memory:")
    store.save_email_draft("JOB-TG1", "hr@acme.com", "Subj", "Body")
    res_app = handle_telegram_callback_data(store, "approve:JOB-TG1", dry_run=True)
    assert res_app["action"] == "approve"
    assert res_app["status"] == "dry_run_sent"

    store.save_email_draft("JOB-TG2", "hr@acme.com", "Subj2", "Body2")
    res_rej = handle_telegram_callback_data(store, "reject:JOB-TG2", dry_run=True)
    assert res_rej["action"] == "reject"
    assert res_rej["status"] == "REJECTED"
    store.close()


def test_configured_resume_pdf_attached_to_approval_draft(tmp_path, monkeypatch):
    pdf = tmp_path / "Dinesh_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    store = SQLiteStore(str(tmp_path / "att.db"))
    monkeypatch.setattr("app.main.store", store)
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    monkeypatch.setattr("app.main.settings.telegram_bot_token", "")
    monkeypatch.setattr("app.main.settings.gemini_api_key", "")
    monkeypatch.setattr("app.main.settings.groq_api_key", "")
    monkeypatch.setattr("app.main.settings.hunter_api_key", "")
    monkeypatch.setattr("app.main.settings.snov_client_id", "")
    monkeypatch.setattr("app.main.settings.resume_pdf_path", str(pdf))
    client = TestClient(app)

    intake = client.post(
        "/api/jobs/intake",
        json={
            "company": "Acme",
            "job_title": ".NET Developer",
            "job_description": "C# ASP.NET Core SQL Server 2 years. Email hr@acme.com",
            "job_location": "Bengaluru",
            "min_experience_years": 2,
            "max_experience_years": 2,
            "job_source": "LinkedIn",
            "source_url": "https://linkedin.com/jobs/view/555",
        },
    ).json()
    jid = intake["job_id"]
    client.post(f"/api/approvals/{jid}/draft")
    saved = store.get_email_approval(jid)
    assert saved["attachment_version"] == str(pdf)


def test_job_reference_omitted_when_source_url_missing():
    from app.models.job import JobOpportunityInput
    from app.models.profile import DEFAULT_PROFILE
    from app.services.email_generator import _build_signature_block

    job_no_url = JobOpportunityInput(
        company="Acme",
        job_title=".NET Developer",
        job_description="C# ASP.NET Core",
        job_location="Bengaluru",
        source_url="",
    )
    sig_no_url = _build_signature_block(job_no_url, DEFAULT_PROFILE)
    assert "GitHub: https://github.com/makeclear15" in sig_no_url
    assert "Job Reference:" not in sig_no_url

    job_with_url = JobOpportunityInput(
        company="Acme",
        job_title=".NET Developer",
        job_description="C# ASP.NET Core",
        job_location="Bengaluru",
        source_url="https://example.com/jobs/123",
    )
    sig_with_url = _build_signature_block(job_with_url, DEFAULT_PROFILE)
    assert "Job Reference: https://example.com/jobs/123" in sig_with_url


def test_edit_then_approve_and_send_uses_updated_content(tmp_path, monkeypatch):
    store = SQLiteStore(str(tmp_path / "edit_send.db"))
    monkeypatch.setattr("app.main.store", store)
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    monkeypatch.setattr("app.main.settings.telegram_bot_token", "")
    monkeypatch.setattr("app.main.settings.gemini_api_key", "")
    monkeypatch.setattr("app.main.settings.groq_api_key", "")
    monkeypatch.setattr("app.main.settings.hunter_api_key", "")
    monkeypatch.setattr("app.main.settings.snov_client_id", "")
    monkeypatch.setattr("app.main.settings.dry_run_emails", False)
    monkeypatch.setattr("app.main.settings.auto_send_hr_emails", False)
    monkeypatch.setattr("app.main.settings.gmail_credentials_path", "gmail-oauth.json")

    sent_payloads = []

    def fake_send_gmail_message(credentials_path, recipient, subject, body, **kwargs):
        sent_payloads.append({"recipient": recipient, "subject": subject, "body": body})
        return "msg-updated-123"

    monkeypatch.setattr("app.services.gmail_service.send_gmail_message", fake_send_gmail_message)
    client = TestClient(app)

    intake = client.post(
        "/api/jobs/intake",
        json={
            "company": "Acme",
            "job_title": ".NET Developer",
            "job_description": "C# ASP.NET Core SQL Server 2 years. Email hr@acme.com",
            "job_location": "Bengaluru",
            "min_experience_years": 2,
            "max_experience_years": 2,
            "job_source": "LinkedIn",
            "source_url": "",
        },
    ).json()
    jid = intake["job_id"]
    client.post(f"/api/approvals/{jid}/draft")
    assert client.post(f"/api/approvals/{jid}/approve").json()["status"] == "APPROVED"

    edit_res = client.put(
        f"/api/approvals/{jid}/edit",
        json={
            "recipient": "recruiter@acme.com",
            "subject": "Updated Subject Line",
            "body": "Updated Email Body Content",
        },
    )
    assert edit_res.status_code == 200
    assert edit_res.json()["status"] == "PENDING"

    assert client.post(f"/api/approvals/{jid}/approve").json()["status"] == "APPROVED"
    send_res = client.post(f"/api/approvals/{jid}/send").json()
    assert send_res["status"] == "sent"
    assert send_res["gmail_message_id"] == "msg-updated-123"
    assert sent_payloads == [
        {
            "recipient": "recruiter@acme.com",
            "subject": "Updated Subject Line",
            "body": "Updated Email Body Content",
        }
    ]
    store.close()
