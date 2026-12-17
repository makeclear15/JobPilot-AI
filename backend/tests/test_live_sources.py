"""Unit tests for live public job APIs and Gmail Job Alert ingestion."""

import base64
from datetime import datetime, timedelta, timezone

from app.services.live_sources import (
    ArbeitnowJobSource,
    GmailJobAlertSource,
    JobicyJobSource,
    RemotiveJobSource,
    parse_job_alert_email,
)


class _DummyResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_remotive_source_filters_last_24h():
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(hours=3)).isoformat()
    old_iso = (now - timedelta(hours=40)).isoformat()

    def fake_get(url, params=None, timeout=12):
        return _DummyResponse(
            {
                "jobs": [
                    {
                        "company_name": "Contoso",
                        "title": "ASP.NET Core Developer",
                        "description": "<p>C# .NET 8 SQL Server</p>",
                        "candidate_required_location": "Remote",
                        "url": "https://remotive.com/job/1",
                        "publication_date": recent_iso,
                    },
                    {
                        "company_name": "OldCorp",
                        "title": ".NET Developer",
                        "description": "Old",
                        "url": "https://remotive.com/job/2",
                        "publication_date": old_iso,
                    },
                ]
            }
        )

    res = RemotiveJobSource(http_get=fake_get).fetch_recent_jobs(now - timedelta(hours=24))
    assert res.status == "ok"
    assert len(res.jobs) == 1
    assert res.jobs[0].company == "Contoso"


def test_arbeitnow_and_jobicy_sources_filter_dotnet_and_time():
    now = datetime.now(timezone.utc)
    ts = int((now - timedelta(hours=2)).timestamp())

    def fake_arbeitnow(url, timeout=12):
        return _DummyResponse(
            {
                "data": [
                    {"company_name": "NetCo", "title": "C# .NET Developer", "description": "ASP.NET Core", "url": "https://arbeitnow.com/1", "remote": True, "created_at": ts},
                    {"company_name": "JavaCo", "title": "Java Developer", "description": "Spring Boot", "url": "https://arbeitnow.com/2", "remote": True, "created_at": ts},
                ]
            }
        )

    res_a = ArbeitnowJobSource(http_get=fake_arbeitnow).fetch_recent_jobs(now - timedelta(hours=24))
    assert res_a.status == "ok"
    assert len(res_a.jobs) == 1
    assert res_a.jobs[0].company == "NetCo"

    def fake_jobicy(url, params=None, timeout=12):
        return _DummyResponse(
            {
                "jobs": [
                    {"companyName": "MauiCo", "jobTitle": ".NET MAUI Developer", "jobDescription": "<p>MAUI C#</p>", "jobGeo": "Anywhere", "url": "https://jobicy.com/1", "pubDate": (now - timedelta(hours=1)).isoformat()}
                ]
            }
        )

    res_j = JobicyJobSource(http_get=fake_jobicy).fetch_recent_jobs(now - timedelta(hours=24))
    assert res_j.status == "ok"
    assert len(res_j.jobs) == 1


def test_gmail_job_alert_parsing_and_missing_creds():
    now = datetime.now(timezone.utc)
    res_missing = GmailJobAlertSource(credentials_path="").fetch_recent_jobs(now - timedelta(hours=24))
    assert res_missing.status == "inaccessible"

    jobs = parse_job_alert_email(
        subject="New .NET Developer jobs in Bengaluru",
        sender="jobalerts-noreply@linkedin.com",
        body='Apply here: https://www.linkedin.com/jobs/view/991122 C# ASP.NET Core 2 years',
        received_at=now,
    )
    assert len(jobs) == 1
    assert jobs[0].job_source == "LinkedIn Job Alert (Gmail)"
    assert "linkedin.com/jobs/view/991122" in jobs[0].source_url


def test_gmail_job_alert_mocked_service(tmp_path):
    creds = tmp_path / "gmail-oauth.json"
    creds.write_text("{}", encoding="utf-8")
    now = datetime.now(timezone.utc)
    raw_body = base64.urlsafe_b64encode(
        b"Hiring C# ASP.NET Core Developer https://www.naukri.com/job-listings-123"
    ).decode("utf-8")

    class _Exec:
        def __init__(self, data):
            self._d = data

        def execute(self):
            return self._d

    class _Msgs:
        def list(self, **kw):
            return _Exec({"messages": [{"id": "m1"}]})

        def get(self, **kw):
            return _Exec(
                {
                    "internalDate": str(int(now.timestamp() * 1000)),
                    "payload": {
                        "headers": [
                            {"name": "Subject", "value": "Job Alert: .NET Developer"},
                            {"name": "From", "value": "alerts@naukri.com"},
                        ],
                        "body": {"data": raw_body},
                    },
                }
            )

    class _Users:
        def messages(self):
            return _Msgs()

    class _Svc:
        def users(self):
            return _Users()

    src = GmailJobAlertSource(credentials_path=str(creds), service_loader=lambda p: _Svc())
    res = src.fetch_recent_jobs(now - timedelta(hours=24))
    assert res.status == "ok"
    assert len(res.jobs) == 1
    assert res.jobs[0].job_source == "Naukri Job Alert (Gmail)"


def test_adzuna_jooble_ats_and_cutshort_gmail():
    from app.services.live_sources import AdzunaIndiaJobSource, JoobleJobSource, PublicATSJobSource

    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(hours=2)).isoformat()

    def fake_adzuna_get(url, params=None, timeout=15):
        return _DummyResponse(
            {
                "results": [
                    {
                        "title": ".NET Developer",
                        "description": "C# ASP.NET Core SQL Server",
                        "company": {"display_name": "Acme India"},
                        "location": {"display_name": "Bengaluru"},
                        "redirect_url": "https://adzuna.in/job/1",
                        "created": recent_iso,
                    }
                ]
            }
        )

    adz = AdzunaIndiaJobSource("id", "key", http_get=fake_adzuna_get).fetch_recent_jobs(now - timedelta(hours=24))
    assert adz.status == "ok" and len(adz.jobs) == 1 and adz.jobs[0].company == "Acme India"

    def fake_jooble_post(url, json=None, timeout=15):
        return _DummyResponse(
            {
                "jobs": [
                    {
                        "title": "ASP.NET Core Developer",
                        "snippet": "C# .NET 8",
                        "company": "FinCo",
                        "location": "Chennai",
                        "link": "https://in.jooble.org/desc/1",
                        "updated": recent_iso,
                    }
                ]
            }
        )

    jbl = JoobleJobSource("jkey", country="in", locations=["Bengaluru"], http_post=fake_jooble_post).fetch_recent_jobs(now - timedelta(hours=24))
    assert jbl.status == "ok" and len(jbl.jobs) == 1 and jbl.jobs[0].company == "FinCo"

    def fake_ats_get(url, timeout=10):
        return _DummyResponse(
            {
                "jobs": [
                    {
                        "title": "Software Engineer (.NET)",
                        "content": "<p>C# ASP.NET Core</p>",
                        "location": {"name": "Bengaluru"},
                        "absolute_url": "https://boards.greenhouse.io/postman/jobs/1",
                        "updated_at": recent_iso,
                    }
                ]
            }
        )

    ats = PublicATSJobSource([{"company_name": "Postman", "ats_type": "greenhouse", "board_slug": "postman", "enabled": 1}], http_get=fake_ats_get).fetch_recent_jobs(now - timedelta(hours=24))
    assert ats.status == "ok" and len(ats.jobs) == 1 and ats.jobs[0].job_source == "Greenhouse ATS"

    cut = parse_job_alert_email("Cutshort Alert: .NET Developer", "alerts@cutshort.io", "https://cutshort.io/job/123 C# .NET", now)
    assert len(cut) == 1 and cut[0].job_source == "Cutshort Job Alert (Gmail)"
