"""Unit tests for auto HR outreach, 3-tier drafting, 5-day cooldown, and reply monitoring."""

import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from app.db.sqlite_store import SQLiteStore
from app.models.job import JobOpportunityInput
from app.models.profile import DEFAULT_PROFILE
from app.services.scoring_engine import score_job_against_profile
from app.services.approval_service import (
    send_hr_reply_telegram_alert,
    send_mail_sent_telegram_alert,
)
from app.services.email_generator import (
    generate_application_email,
    summarize_hr_reply,
    summarize_job_one_line,
)
from app.services.gmail_service import fetch_hr_replies


def _sample_job(title: str = ".NET Developer", url: str = "https://example.com/job/1") -> JobOpportunityInput:
    return JobOpportunityInput(
        company="Contoso Tech",
        job_title=title,
        job_description="We are hiring a backend engineer with C#, ASP.NET Core, and SQL Server.",
        job_location="Bengaluru",
        job_source="LinkedIn",
        source_url=url,
    )


def _sample_scoring(job: JobOpportunityInput):
    return score_job_against_profile(job, DEFAULT_PROFILE)


def test_three_tier_email_drafting_and_summaries():
    job = _sample_job()
    scoring = _sample_scoring(job)

    d_elig = generate_application_email(
        "j1", job, scoring, "hr@contoso.com", DEFAULT_PROFILE, gemini_api_key="", outreach_mode="eligible"
    )
    assert "Application for .NET Developer" in d_elig.subject

    d_more = generate_application_email(
        "j2", _sample_job("Senior .NET Developer"), scoring, "hr@contoso.com", DEFAULT_PROFILE,
        gemini_api_key="", outreach_mode="dotnet_more_exp"
    )
    assert "Interest in .NET Opportunities" in d_more.subject
    assert "higher experience" in d_more.body

    d_other = generate_application_email(
        "j3", _sample_job("Java Developer"), scoring, "hr@contoso.com", DEFAULT_PROFILE,
        gemini_api_key="", outreach_mode="other_role"
    )
    assert "Inquiry for .NET Developer Opportunities" in d_other.subject
    assert "any .NET vacancies" in d_other.body

    one_line = summarize_job_one_line(job, api_key="")
    assert "\n" not in one_line
    assert len(one_line) <= 140

    rep_summary = summarize_hr_reply("Contoso Tech", ".NET Developer", "Hi Dinesh, can we schedule a call tomorrow?")
    assert "schedule a call" in rep_summary


def test_hr_role_5_day_cooldown_and_distinct_url_rule():
    store = SQLiteStore(":memory:")
    base_time = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)

    store.upsert_job_opportunity(
        {
            "job_id": "job-1",
            "company": "Contoso",
            "job_title": ".NET Developer",
            "job_description": "C# role",
            "job_location": "Bengaluru",
            "job_source": "LinkedIn",
            "source_url": "https://example.com/jobs/101",
            "canonical_url": "https://example.com/jobs/101",
            "fingerprint": "fp-1",
            "cross_portal_key": "cp-1",
            "eligibility_status": "ACCEPT",
            "job_processing_status": "READY_FOR_HR_RESEARCH",
            "created_date": base_time.isoformat(),
        }
    )
    store.save_email_draft("job-1", "hr@contoso.com", "Subj", "Body", "resume.pdf", base_time.isoformat())
    store.approve_email("job-1")
    store.mark_email_sent("job-1", "msg-1")
    store._conn.execute(
        "UPDATE email_approvals SET sent_timestamp = ? WHERE job_id = ?",
        (base_time.isoformat(), "job-1"),
    )
    store._conn.commit()

    # Different role to same HR -> allowed immediately
    res_diff_role = store.check_hr_role_send_cooldown(
        "hr@contoso.com", "ASP.NET Core Developer", "https://example.com/jobs/102", now_utc=base_time + timedelta(hours=2)
    )
    assert res_diff_role["allowed"] is True

    # Same role within 5 days -> blocked
    res_within_5d = store.check_hr_role_send_cooldown(
        "hr@contoso.com", ".NET Developer", "https://example.com/jobs/999", now_utc=base_time + timedelta(days=3)
    )
    assert res_within_5d["allowed"] is False

    # Same role after 5+ days with SAME URL -> blocked
    res_same_url = store.check_hr_role_send_cooldown(
        "hr@contoso.com", ".NET Developer", "https://example.com/jobs/101", now_utc=base_time + timedelta(days=6)
    )
    assert res_same_url["allowed"] is False

    # Same role after 5+ days with DIFFERENT URL -> allowed
    res_diff_url = store.check_hr_role_send_cooldown(
        "hr@contoso.com", ".NET Developer", "https://example.com/jobs/202", now_utc=base_time + timedelta(days=6)
    )
    assert res_diff_url["allowed"] is True
    store.close()


def test_gmail_reply_monitoring_and_telegram_alerts():
    store = SQLiteStore(":memory:")
    store.upsert_job_opportunity(
        {
            "job_id": "job-r1",
            "company": "Acme Corp",
            "job_title": ".NET Engineer",
            "job_description": "C# role",
            "job_location": "Remote",
            "job_source": "LinkedIn",
            "source_url": "https://acme.com/jobs/1",
            "canonical_url": "https://acme.com/jobs/1",
            "fingerprint": "fp-r1",
            "cross_portal_key": "cp-r1",
            "eligibility_status": "ACCEPT",
            "job_processing_status": "READY_FOR_HR_RESEARCH",
            "created_date": datetime.now(timezone.utc).isoformat(),
        }
    )
    store.save_email_draft("job-r1", "recruiter@acme.com", "Subj", "Body", "resume.pdf", "2026-12-31T00:00:00Z")
    store.approve_email("job-r1")
    store.mark_email_sent("job-r1", "sent-1")

    encoded_body = base64.urlsafe_b64encode(b"Hi Dinesh, we would like to schedule an interview.").decode("ascii")
    mock_svc = MagicMock()
    mock_svc.users().messages().list().execute.return_value = {"messages": [{"id": "reply-1"}]}
    mock_svc.users().messages().get().execute.return_value = {
        "id": "reply-1",
        "snippet": "Hi Dinesh",
        "payload": {
            "mimeType": "text/plain",
            "headers": [{"name": "From", "value": "HR <recruiter@acme.com>"}],
            "body": {"data": encoded_body},
        },
    }

    replies = fetch_hr_replies(store, gmail_service_obj=mock_svc)
    assert len(replies) == 1
    assert replies[0]["company"] == "Acme Corp"
    assert "schedule an interview" in replies[0]["reply_text"]

    store.record_hr_reply_notified("reply-1", "job-r1", "recruiter@acme.com", "Interview invite.")
    assert fetch_hr_replies(store, gmail_service_obj=mock_svc) == []

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"ok": True}
    with patch("app.services.approval_service.httpx.post", return_value=mock_resp) as mock_post:
        assert send_mail_sent_telegram_alert("tok", "chat", "Acme Corp", ".NET Engineer", "One line summary.", "24 Dec 2026") is True
        sent_text = mock_post.call_args.kwargs["json"]["text"]
        assert "<b>Mail Sent</b>" in sent_text
        assert "One line summary." in sent_text

        assert send_hr_reply_telegram_alert("tok", "chat", "Acme Corp", ".NET Engineer", "Interview invite.", "24 Dec 2026") is True
        reply_text = mock_post.call_args.kwargs["json"]["text"]
        assert "<b>Reply from the HR</b>" in reply_text
        assert "🤖 AI Summary: Interview invite." in reply_text

    store.close()


def test_email_send_targets_user_account(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main as app_main

    sent = []

    def fake_send(credentials_path, recipient, subject, body, **kwargs):
        sent.append({"recipient": recipient, "subject": subject, "body": body})
        return "test-msg-1"

    monkeypatch.setattr("app.main.send_gmail_message", fake_send)
    monkeypatch.setattr("app.main.settings.dry_run_emails", False)
    monkeypatch.setattr("app.main.settings.gmail_credentials_path", "gmail-oauth.json")

    client = TestClient(app_main.app)
    res = client.post("/api/gmail/test-send")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "sent"
    assert data["recipient"] == "dinesh15831@gmail.com"
    assert sent[0]["recipient"] == "dinesh15831@gmail.com"


def test_auto_send_blocked_for_rejected_cloud_role_even_with_hr_email(monkeypatch):
    from app import main as app_main

    auto_sent_calls = []

    def fake_auto_send(**kwargs):
        auto_sent_calls.append(kwargs)
        return {"status": "sent"}

    monkeypatch.setattr("app.main.settings.auto_send_hr_emails", True)
    monkeypatch.setattr("app.main._auto_draft_and_send_for_hr", fake_auto_send)

    job = _sample_job(title="Cloud Developer - Hyderabad", url="https://example.com/job/cloud-999")
    job.job_description = "Cloud Developer role with C#, Azure, Kubernetes. Send resume to hr@intellisovers.com."
    res = app_main.intake_and_persist_job(job)

    assert res.eligibility.decision.value == "REJECT"
    assert auto_sent_calls == []
