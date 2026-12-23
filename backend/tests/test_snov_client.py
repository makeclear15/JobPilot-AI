"""Unit tests for Snov.io client (quota enforcement, OAuth token caching, domain search, and email verification)."""

import pytest

from app.db.sqlite_store import SQLiteStore
from app.services.snov_client import SnovClient, SnovQuotaExceeded


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_snov_unconfigured_and_quota_defaults():
    client = SnovClient()
    assert client.is_configured is False
    assert client.remaining_quota() == {
        "daily_used": 0,
        "daily_cap": 3,
        "monthly_used": 0,
        "monthly_limit": 50,
    }
    assert client.domain_search("acme.com") == []
    assert client.verify_email("hr@acme.com") == {"status": "Unverified", "confidence": 0.0}


def test_snov_token_caching_domain_search_ranking_and_verify():
    store = SQLiteStore(":memory:")
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if "oauth/access_token" in url:
            return _FakeResp({"access_token": "tok-123"})
        if "domain-emails-with-info" in url:
            return _FakeResp(
                {
                    "emails": [
                        {"email": "sales@acme.com", "position": "Account Executive"},
                        {"email": "recruiter@acme.com", "position": "Technical Recruiter"},
                        {"email": "ta@acme.com", "position": "Talent Acquisition Lead"},
                    ]
                }
            )
        if "get-emails-verification-status" in url:
            target = kwargs["data"]["emails[]"]
            if target == "ta@acme.com":
                return _FakeResp({"data": [{"result": "valid"}]})
            if target == "bad@acme.com":
                return _FakeResp({"data": [{"result": "invalid"}]})
            return _FakeResp({"data": [{"status": "unknown"}]})
        raise AssertionError(f"Unexpected URL: {url}")

    client = SnovClient(
        client_id="cid",
        client_secret="csec",
        store=store,
        monthly_limit=50,
        daily_cap=10,
        http_post=fake_post,
    )
    assert client.is_configured is True

    ranked = client.domain_search("Acme.com")
    assert [e["email"] for e in ranked] == ["ta@acme.com", "recruiter@acme.com", "sales@acme.com"]

    # Token is cached so oauth endpoint is only called once across multiple calls
    assert client.verify_email("ta@acme.com") == {"status": "Verified", "confidence": 0.9}
    assert client.verify_email("bad@acme.com") == {"status": "Invalid", "confidence": 0.1}
    assert client.verify_email("other@acme.com") == {"status": "Unverified", "confidence": 0.5}
    oauth_calls = [c for c in calls if "oauth/access_token" in c[0]]
    assert len(oauth_calls) == 1

    q = client.remaining_quota()
    assert q["daily_used"] == 4
    assert q["monthly_used"] == 4
    store.close()


def test_snov_daily_and_monthly_quota_caps():
    store = SQLiteStore(":memory:")

    def fake_post(url, **kwargs):
        if "oauth/access_token" in url:
            return _FakeResp({"access_token": "tok"})
        return _FakeResp({"emails": []})

    client_daily = SnovClient(
        client_id="cid",
        client_secret="csec",
        store=store,
        monthly_limit=50,
        daily_cap=1,
        http_post=fake_post,
    )
    client_daily.domain_search("a.com")
    with pytest.raises(SnovQuotaExceeded, match="daily"):
        client_daily.domain_search("b.com")

    client_monthly = SnovClient(
        client_id="cid",
        client_secret="csec",
        store=store,
        monthly_limit=1,
        daily_cap=10,
        http_post=fake_post,
    )
    with pytest.raises(SnovQuotaExceeded, match="monthly"):
        client_monthly.verify_email("hr@b.com")
    store.close()
