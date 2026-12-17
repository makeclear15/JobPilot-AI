"""Snov.io free-tier API client with strict monthly/daily credit caps."""

from typing import Any, Callable, Dict, List, Optional

import httpx

from app.db.sqlite_store import SQLiteStore

_HR_TITLE_KEYWORDS = (
    "talent acquisition",
    "technical recruiter",
    "it recruiter",
    "hr manager",
    "recruitment lead",
    "recruiter",
    "human resources",
    "hiring manager",
    "people",
)


class SnovQuotaExceeded(RuntimeError):
    """Raised when local free-tier daily/monthly Snov.io cap is reached."""


class SnovClient:
    """Snov.io OAuth + Domain Search + Email Verification client."""

    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        store: Optional[SQLiteStore] = None,
        monthly_limit: int = 50,
        daily_cap: int = 3,
        http_post: Optional[Callable[..., Any]] = None,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.store = store
        self.monthly_limit = monthly_limit
        self.daily_cap = daily_cap
        self._http_post = http_post or httpx.post
        self._http_get = http_get or httpx.get
        self._access_token: Optional[str] = None

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def remaining_quota(self) -> Dict[str, int]:
        if not self.store:
            return {"daily_used": 0, "daily_cap": self.daily_cap, "monthly_used": 0, "monthly_limit": self.monthly_limit}
        counts = self.store.get_api_usage_counts("snov")
        return {
            "daily_used": counts["daily"],
            "daily_cap": self.daily_cap,
            "monthly_used": counts["monthly"],
            "monthly_limit": self.monthly_limit,
        }

    def _check_and_consume(self, endpoint: str, credits: int = 1) -> None:
        if not self.store:
            return
        q = self.remaining_quota()
        if q["monthly_used"] + credits > self.monthly_limit:
            raise SnovQuotaExceeded(f"Snov monthly free cap ({self.monthly_limit}) reached.")
        if q["daily_used"] + credits > self.daily_cap:
            raise SnovQuotaExceeded(f"Snov daily free cap ({self.daily_cap}) reached.")
        self.store.record_api_usage("snov", endpoint, credits)

    def _get_token(self) -> str:
        if self._access_token:
            return self._access_token
        resp = self._http_post(
            "https://api.snov.io/v1/oauth/access_token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=12,
        )
        resp.raise_for_status()
        self._access_token = resp.json()["access_token"]
        return self._access_token

    def domain_search(self, domain: str) -> List[Dict[str, Any]]:
        """Search Snov.io for emails on a company domain, prioritizing HR/Recruiter roles."""
        if not self.is_configured or not domain:
            return []
        self._check_and_consume("domain_search", credits=1)
        token = self._get_token()
        resp = self._http_post(
            "https://api.snov.io/v2/domain-emails-with-info",
            headers={"Authorization": f"Bearer {token}"},
            data={"domain": domain.strip().lower(), "type": "all", "limit": 10},
            timeout=15,
        )
        resp.raise_for_status()
        emails = resp.json().get("emails", []) or []

        def _rank(item: Dict[str, Any]) -> int:
            pos = (item.get("position") or "").lower()
            for idx, kw in enumerate(_HR_TITLE_KEYWORDS):
                if kw in pos:
                    return idx
            return 99

        return sorted(emails, key=_rank)

    def verify_email(self, email: str) -> Dict[str, Any]:
        """Check email verification status on Snov.io."""
        if not self.is_configured or not email:
            return {"status": "Unverified", "confidence": 0.0}
        self._check_and_consume("verify_email", credits=1)
        token = self._get_token()
        resp = self._http_post(
            "https://api.snov.io/v1/get-emails-verification-status",
            headers={"Authorization": f"Bearer {token}"},
            data={"emails[]": email.strip()},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or []
        if isinstance(data, list) and data:
            item = data[0]
            result_str = str(item.get("result") or item.get("status") or "").lower()
            if "valid" in result_str and "invalid" not in result_str:
                return {"status": "Verified", "confidence": 0.9}
            if "invalid" in result_str:
                return {"status": "Invalid", "confidence": 0.1}
        return {"status": "Unverified", "confidence": 0.5}
