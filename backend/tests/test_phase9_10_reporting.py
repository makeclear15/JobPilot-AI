"""Phase 9 & 10 automated test for daily monitoring report."""

from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.main import app
from app.services.sheets_tracker import GoogleSheetsTracker


def test_daily_report_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "rep.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    client.post("/api/discovery/run?use_mock_feeds=true")
    report = client.get("/api/reports/daily").json()
    assert report["jobs_discovered"] == 2
    assert report["jobs_eligible"] == 2
    assert report["jobs_above_7"] == 2
    assert report["automation_runs"] == 1
