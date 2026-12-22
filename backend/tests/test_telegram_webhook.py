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
