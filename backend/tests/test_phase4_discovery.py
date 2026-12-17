"""Phase 4 automated tests for multi-source discovery, 24h filter, and inaccessible source reporting."""

from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.main import app
from app.models.job import JobOpportunityInput
from app.services.discovery_engine import MockPermittedFeedSource, run_discovery_cycle
from app.services.sheets_tracker import GoogleSheetsTracker


def test_discovery_filters_old_jobs_and_reports_inaccessible_sources(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "disc.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    resp = client.post("/api/discovery/run?use_mock_feeds=true")
    assert resp.status_code == 200
    report = resp.json()
    assert report["schedule_interval_hours"] == 4
    assert report["jobs_fetched"] == 2
    assert report["jobs_inserted"] == 2
    assert report["jobs_above_threshold"] == 2
    # Restricted portals must be explicitly reported, never faked
    inaccessible_names = {s["source"] for s in report["inaccessible_sources"]}
    assert {"Naukri", "Indeed", "LinkedIn Jobs"}.issubset(inaccessible_names)

    logs = client.get("/api/discovery/logs").json()
    assert len(logs) == 1
    assert logs[0]["execution_status"] == "COMPLETED_WITH_WARNINGS"


def test_discovery_excludes_jobs_older_than_24h():
    now = datetime.now(timezone.utc)
    src = MockPermittedFeedSource(
        "Zoho Careers",
        [
            JobOpportunityInput(
                company="Zoho",
                job_title=".NET Developer",
                job_description="C# ASP.NET Core SQL Server",
                job_source="Zoho Careers",
                source_url="https://careers.zoho.com/old",
                posted_at=now - timedelta(hours=36),
            )
        ],
    )
    report = run_discovery_cycle([src], lambda j: None, run_id="RUN-OLD", lookback_hours=24)
    assert report.jobs_fetched == 0
