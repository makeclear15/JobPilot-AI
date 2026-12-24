"""Unit tests for Firecrawl Cloud integration, quota caps, JD enrichment, and HR lookup."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.models.job import JobOpportunityInput
from app.services.discovery_engine import build_default_sources
from app.services.firecrawl_client import (
    FirecrawlClient,
    FirecrawlQuotaExceeded,
    is_scrapable_url,
)
from app.services.hr_research import research_hr_contact
from app.services.live_sources import FirecrawlJobSource


class _DummyResp:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_is_scrapable_url_filters_auth_gated_portals():
    assert is_scrapable_url("https://careers.acme.com/jobs/dotnet") is True
    assert is_scrapable_url("http://boards.greenhouse.io/acme/jobs/123") is True
    assert is_scrapable_url("https://www.linkedin.com/jobs/view/123") is False
    assert is_scrapable_url("https://lnkd.in/abc") is False
    assert is_scrapable_url("https://mail.google.com/mail/u/0") is False
    assert is_scrapable_url("https://www.naukri.com/job-listings-123") is False
    assert is_scrapable_url("ftp://example.com/file") is False
    assert is_scrapable_url("") is False


def test_firecrawl_scrape_and_quota_caps(tmp_path: Path):
    store = SQLiteStore(str(tmp_path / "fc.db"))
    calls = []

    def fake_post(url, headers=None, json=None, timeout=25):
        calls.append((url, headers, json))
        return _DummyResp({"success": True, "data": {"markdown": "# Senior .NET Developer\nC# ASP.NET Core 2 years"}})

    client = FirecrawlClient(
        api_key="fc-test-key",
        store=store,
        monthly_limit=5,
        daily_cap=2,
        http_post=fake_post,
    )

    # Blocked URL should return None and consume 0 credits
    assert client.scrape_markdown("https://www.linkedin.com/jobs/view/999") is None
    assert client.remaining_quota()["daily_used"] == 0

    # Two valid scrapes consume daily_cap=2
    md1 = client.scrape_markdown("https://careers.acme.com/job/1")
    md2 = client.scrape_markdown("https://careers.acme.com/job/2")
    assert "ASP.NET Core" in md1
    assert "ASP.NET Core" in md2
    assert len(calls) == 2
    assert calls[0][1]["Authorization"] == "Bearer fc-test-key"
    assert calls[0][2]["formats"] == ["markdown"]

    # Third scrape hits daily cap
    with pytest.raises(FirecrawlQuotaExceeded):
        client.scrape_markdown("https://careers.acme.com/job/3")
    store.close()


def test_firecrawl_search_jobs_instant_and_source(tmp_path: Path):
    store = SQLiteStore(str(tmp_path / "fc_search.db"))

    def fake_post(url, headers=None, json=None, timeout=25):
        assert url.endswith("/search")
        assert json["lane"] == "instant"
        assert json["tbs"] == "qdr:d"
        return _DummyResp(
            {
                "success": True,
                "data": {
                    "web": [
                        {
                            "url": "https://boards.greenhouse.io/contoso/jobs/42",
                            "title": ".NET Developer at Contoso",
                            "description": "2 years C# ASP.NET Core Web API SQL Server",
                        }
                    ]
                },
            }
        )

    client = FirecrawlClient(api_key="fc-test", store=store, monthly_limit=10, daily_cap=5, http_post=fake_post)
    src = FirecrawlJobSource(firecrawl_client=client, limit=5)
    res = src.fetch_recent_jobs(datetime.now(timezone.utc))
    assert res.status == "ok"
    assert len(res.jobs) == 1
    assert res.jobs[0].job_source == "Firecrawl Web Discovery"
    assert "Contoso" in res.jobs[0].job_title
    assert client.remaining_quota()["daily_used"] == 2

    # build_default_sources attaches FirecrawlJobSource when configured
    sources = build_default_sources(use_mock_feeds=False, firecrawl_client=client)
    assert any(isinstance(s, FirecrawlJobSource) for s in sources)
    store.close()


def test_hr_research_uses_firecrawl_careers_before_paid_apis(tmp_path: Path):
    store = SQLiteStore(str(tmp_path / "fc_hr.db"))

    def fake_post(url, headers=None, json=None, timeout=25):
        if json["url"].endswith("/careers"):
            return _DummyResp({"success": True, "data": {"markdown": "Send resumes to talent@acme-tech.in"}})
        return _DummyResp({"success": True, "data": {"markdown": ""}})

    fc = FirecrawlClient(api_key="fc-test", store=store, monthly_limit=10, daily_cap=5, http_post=fake_post)
    job = JobOpportunityInput(
        company="Acme Tech",
        job_title=".NET Developer",
        job_description="C# ASP.NET Core 2 years experience",
        job_location="Bengaluru",
        job_source="PublicATS",
        source_url="https://acme-tech.in/jobs/dotnet",
    )
    hr = research_hr_contact("JOB-1", job, store=store, firecrawl_client=fc, use_snov=True)
    assert hr.hr_email == "talent@acme-tech.in"
    assert hr.contact_source == "Firecrawl Careers Scrape"
    assert hr.can_enter_approval_queue is True
    store.close()


def test_firecrawl_usage_endpoint_and_jd_enrichment(monkeypatch):
    from app import main as main_mod

    def fake_scrape(url, **kwargs):
        return (
            "Full JD: Looking for a .NET Developer with 2 years experience in C#, "
            "ASP.NET Core, Entity Framework, SQL Server, and REST APIs in Bengaluru."
        )

    fc = FirecrawlClient(api_key="fc-test", store=main_mod.store, monthly_limit=800, daily_cap=25)
    monkeypatch.setattr(fc, "scrape_markdown", fake_scrape)
    monkeypatch.setattr(main_mod, "_get_firecrawl_client", lambda: fc)

    client = TestClient(main_mod.app)
    usage_resp = client.get("/api/firecrawl/usage")
    assert usage_resp.status_code == 200
    assert usage_resp.json()["configured"] is True
    assert usage_resp.json()["monthly_limit"] == 800

    # Short snippet gets enriched before eligibility/scoring
    short_job = JobOpportunityInput(
        company="EnrichCorp",
        job_title=".NET Developer",
        job_description="Short snippet",
        job_location="Bengaluru",
        job_source="Adzuna India API",
        source_url="https://careers.enrichcorp.example/jobs/991",
    )
    res = main_mod.intake_and_persist_job(short_job)
    saved = [j for j in main_mod.store.list_jobs() if j["job_id"] == res.job_id][0]
    assert "Entity Framework" in saved["job_description"]
