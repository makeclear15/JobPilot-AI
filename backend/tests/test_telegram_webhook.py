"""Tests for the Approval Telegram bot webhook endpoint."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main as app_main
from app.db.sqlite_store import SQLiteStore
from app.services.sheets_tracker import GoogleSheetsTracker


def test_telegram_approval_webhook_rejects_invalid_secret(monkeypatch):
    monkeypatch.setattr(app_main.settings, "telegram_webhook_secret", "top-secret-123")
    client = TestClient(app_main.app)

    resp = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        json={"update_id": 1},
    )
    assert resp.status_code == 403


def test_telegram_approval_webhook_processes_callback(tmp_path, monkeypatch):
    store = SQLiteStore(str(tmp_path / "tg_webhook.db"))
    monkeypatch.setattr(app_main, "store", store)
    monkeypatch.setattr(app_main, "sheets_tracker", GoogleSheetsTracker())
    monkeypatch.setattr(app_main.settings, "telegram_bot_token", "fake-bot-token")
    monkeypatch.setattr(app_main.settings, "telegram_chat_id", "999999")
    monkeypatch.setattr(app_main.settings, "telegram_webhook_secret", "top-secret-123")

    client = TestClient(app_main.app)
    with patch("app.services.approval_service.request_with_retry") as mock_http:
        mock_http.return_value.status_code = 200
        resp = client.post(
            "/webhooks/telegram",
            headers={"X-Telegram-Bot-Api-Secret-Token": "top-secret-123"},
            json={
                "update_id": 1001,
                "callback_query": {
                    "id": "cq-1",
                    "message": {"chat": {"id": 999999}},
                    "data": "later:JOB-TEST1",
                },
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["processed"] == 1
    assert data["outcomes"][0]["action"] == "later"
    assert data["outcomes"][0]["status"] == "saved_for_later"
    store.close()


def test_draft_endpoint_prevents_duplicate_telegram_on_double_tap(tmp_path, monkeypatch):
    from app.models.job import JobOpportunityInput
    from app.services.fingerprint import compute_cross_portal_key, compute_job_fingerprint

    store = SQLiteStore(str(tmp_path / "draft_dedupe.db"))
    monkeypatch.setattr(app_main, "store", store)
    monkeypatch.setattr(app_main, "sheets_tracker", GoogleSheetsTracker())

    job_id = "JOB-DEDUPE1"
    store.upsert_job_opportunity(
        {
            "job_id": job_id,
            "fingerprint": compute_job_fingerprint("Acme", ".NET Dev", "https://example.com/1"),
            "cross_portal_key": compute_cross_portal_key("Acme", ".NET Dev"),
            "company": "Acme",
            "job_title": ".NET Dev",
            "job_description": "C# ASP.NET Core SQL Server 2 years",
            "job_location": "Bengaluru",
            "experience_required": "2 yrs",
            "salary_range": "",
            "job_source": "Manual",
            "source_url": "https://example.com/1",
            "posted_date": "",
            "match_score": 8.5,
            "confidence_score": 0.9,
            "ai_explanation": "Good match",
            "eligibility_status": "ACCEPT",
            "job_processing_status": "READY_FOR_HR_RESEARCH",
            "created_date": "2026-12-22T00:00:00Z",
        }
    )
    store.save_hr_contact(
        {
            "contact_id": "HR-1",
            "job_id": job_id,
            "company": "Acme",
            "hr_name": "HR",
            "hr_email": "hr@acme.example.com",
            "email_source": "manual",
            "verification_status": "Verified",
            "confidence": 1.0,
        }
    )

    client = TestClient(app_main.app)
    first = client.post(f"/api/approvals/{job_id}/draft")
    assert first.status_code == 200
    second = client.post(f"/api/approvals/{job_id}/draft")
    assert second.status_code == 200
    assert second.json()["status"] == "already_drafted"
    assert second.json()["telegram_card"]["delivered"] is False
    store.close()
