"""Unit tests for Hunter.io free-tier API client."""

import pytest

from app.db.sqlite_store import SQLiteStore
from app.services.hunter_client import HunterClient, HunterQuotaExceeded


class _DummyResponse:
    def __init__(self, payload, status_error=None):
        self._payload = payload
        self._status_error = status_error

    def raise_for_status(self):
        if self._status_error:
            raise self._status_error

    def json(self):
        return self._payload


def test_hunter_unconfigured_and_empty_inputs():
    client = HunterClient(api_key="")
    assert client.is_configured is False
    assert client.remaining_quota() == {
        "daily_used": 0,
        "daily_cap": 3,
        "monthly_used": 0,
        "monthly_limit": 25,
    }
    assert client.domain_search("example.com") == []
    assert client.verify_email("hr@example.com") == {
        "status": "Unverified",
        "confidence": 0.0,
    }

    configured = HunterClient(api_key="test-key")
    assert configured.is_configured is True
    assert configured.domain_search("") == []
    assert configured.verify_email("") == {"status": "Unverified", "confidence": 0.0}


def test_hunter_domain_search_ranks_hr_titles_and_consumes_quota(tmp_path):
    store = SQLiteStore(str(tmp_path / "hunter.db"))
    captured_calls = []

    def fake_get(url, params=None, timeout=15):
        captured_calls.append((url, params, timeout))
        return _DummyResponse(
            {
                "data": {
                    "emails": [
                        {"value": "sales@acme.com", "position": "Account Executive"},
                        {"value": "eng@acme.com", "position": "Software Engineer"},
                        {"value": "hr@acme.com", "position": "Technical Recruiter"},
                        {"value": "ta@acme.com", "position": "Talent Acquisition Lead"},
                    ]
                }
            }
        )

    client = HunterClient(
        api_key="hunter-key",
        store=store,
        monthly_limit=25,
        daily_cap=2,
        http_get=fake_get,
    )

    results = client.domain_search("  ACME.COM ")
    assert len(results) == 4
    # "talent acquisition" has lower index in _HR_TITLE_KEYWORDS than "technical recruiter"
    assert results[0]["value"] == "ta@acme.com"
    assert results[1]["value"] == "hr@acme.com"
    assert captured_calls[0][1]["domain"] == "acme.com"

    quota = client.remaining_quota()
    assert quota["daily_used"] == 1
    assert quota["monthly_used"] == 1
    store.close()


def test_hunter_verify_email_statuses_and_quota_caps(tmp_path):
    store = SQLiteStore(str(tmp_path / "hunter_verify.db"))

    responses = iter(
        [
            _DummyResponse({"data": {"status": "valid", "score": 85}}),
            _DummyResponse({"data": {"result": "undeliverable", "score": 10}}),
            _DummyResponse({"data": {"status": "unknown", "score": 50}}),
        ]
    )

    client = HunterClient(
        api_key="hunter-key",
        store=store,
        monthly_limit=5,
        daily_cap=3,
        http_get=lambda *a, **kw: next(responses),
    )

    res1 = client.verify_email(" valid@acme.com ")
    assert res1 == {"status": "Verified", "confidence": 0.9}

    res2 = client.verify_email("bad@acme.com")
    assert res2 == {"status": "Invalid", "confidence": 0.1}

    res3 = client.verify_email("maybe@acme.com")
    assert res3 == {"status": "Unverified", "confidence": 0.5}

    with pytest.raises(HunterQuotaExceeded, match="daily"):
        client.verify_email("over@acme.com")

    # Test monthly cap enforcement
    client_monthly = HunterClient(
        api_key="hunter-key",
        store=store,
        monthly_limit=3,
        daily_cap=10,
        http_get=lambda *a, **kw: _DummyResponse({"data": {}}),
    )
    with pytest.raises(HunterQuotaExceeded, match="monthly"):
        client_monthly.domain_search("acme.com")

    store.close()
