"""Tests for lightweight logging, retry handling, health probes, and automation partial failure."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.core.http_retry import request_with_retry
from app.core.logging import redact_secrets
from app.main import app, store
from app.models.job import EligibilityDecision, JobOpportunityInput
from app.services.discovery_engine import DiscoverySource, SourceFetchResult, run_discovery_cycle
from app.services.gemini_matcher import evaluate_with_gemini_and_retry

client = TestClient(app)


def test_secret_redaction_masks_keys_and_tokens():
    sample = "Bearer my_secret_token_12345 api_key=AIzaSyDummyKeyValue1234567890 bot123456:ABCDEFghijklmnopQRSTuvwxyz"
    masked = redact_secrets(sample)
    assert "my_secret_token_12345" not in masked
    assert "AIzaSyDummyKeyValue1234567890" not in masked
    assert "ABCDEFghijklmnopQRSTuvwxyz" not in masked
    assert "[REDACTED]" in masked


def test_http_retry_retries_429_and_respects_retry_after_but_skips_400():
    calls = []
    waits = []

    def fake_request(method, url, **kwargs):
        calls.append(method)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, request=httpx.Request(method, url))
        return httpx.Response(200, json={"ok": True}, request=httpx.Request(method, url))

    resp = request_with_retry(
        "GET",
        "https://example.com/api",
        max_attempts=3,
        sleep_fn=waits.append,
        http_request_fn=fake_request,
    )
    assert resp.status_code == 200
    assert len(calls) == 2
    assert waits == [1.0]

    calls_400 = []

    def fake_400(method, url, **kwargs):
        calls_400.append(method)
        return httpx.Response(400, request=httpx.Request(method, url))

    resp_400 = request_with_retry(
        "GET",
        "https://example.com/bad",
        max_attempts=3,
        sleep_fn=lambda _: None,
        http_request_fn=fake_400,
    )
    assert resp_400.status_code == 400
    assert len(calls_400) == 1


def test_health_live_and_ready_endpoints():
    assert client.get("/live").json() == {"status": "alive"}
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200

    with patch.object(store, "ping", return_value=False):
        r = client.get("/ready")
        assert r.status_code == 503
        assert r.json()["status"] == "not_ready"


def test_discovery_cycle_continues_when_one_job_or_source_fails():
    class BrokenSource(DiscoverySource):
        name = "BrokenSource"
        priority = 1

        def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
            raise RuntimeError("network down")

    class GoodSource(DiscoverySource):
        name = "GoodSource"
        priority = 2

        def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
            return SourceFetchResult(
                source_name=self.name,
                status="ok",
                jobs=[
                    JobOpportunityInput(
                        company="FailCo",
                        job_title=".NET Engineer",
                        job_description="C# .NET backend role",
                        job_source="GoodSource",
                        source_url="https://example.com/1",
                    ),
                    JobOpportunityInput(
                        company="GoodCo",
                        job_title=".NET Developer",
                        job_description="C# ASP.NET Core developer",
                        job_source="GoodSource",
                        source_url="https://example.com/2",
                    ),
                ],
            )

    def fake_intake(job: JobOpportunityInput):
        if job.company == "FailCo":
            raise ValueError("simulated job failure")
        return SimpleNamespace(
            storage_action="inserted",
            eligibility=SimpleNamespace(decision=EligibilityDecision.ACCEPT),
            scoring=SimpleNamespace(proceed_to_hr_research=True),
        )

    report = run_discovery_cycle([BrokenSource(), GoodSource()], fake_intake, run_id="RUN-TEST1")
    assert report.jobs_fetched == 2
    assert report.jobs_inserted == 1
    assert report.jobs_failed == 1
    assert report.jobs_above_threshold == 1
    assert len(report.inaccessible_sources) == 1
    assert report.failed_jobs[0]["company"] == "FailCo"


def test_ai_permanent_401_error_does_not_retry():
    attempts = []

    def fake_llm(api_key, model, prompt):
        attempts.append(1)
        raise RuntimeError("401 invalid api key")

    job = JobOpportunityInput(
        company="Acme",
        job_title=".NET Developer",
        job_description="C# .NET Core 2 years experience",
        job_source="Test",
        source_url="https://example.com/job",
    )
    _, mode, used = evaluate_with_gemini_and_retry(
        job,
        api_key="dummy",
        max_retries=3,
        llm_callable=fake_llm,
        sleep_fn=lambda _: None,
    )
    assert mode == "deterministic_fallback_after_error"
    assert used == 1
    assert len(attempts) == 1
