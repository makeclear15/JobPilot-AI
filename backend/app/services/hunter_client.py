"""Hunter.io free-tier API client with strict monthly/daily credit caps."""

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


class HunterQuotaExceeded(RuntimeError):
    """Raised when local free-tier daily/monthly Hunter.io cap is reached."""


class HunterClient:
    """Hunter.io Domain Search + Email Verifier client."""

    def __init__(
        self,
        api_key: str = "",
        store: Optional[SQLiteStore] = None,
        monthly_limit: int = 25,
        daily_cap: int = 3,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.api_key = api_key
        self.store = store
        self.monthly_limit = monthly_limit
        self.daily_cap = daily_cap
        self._http_get = http_get or httpx.get

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def remaining_quota(self) -> Dict[str, int]:
        if not self.store:
            return {
                "daily_used": 0,
                "daily_cap": self.daily_cap,
                "monthly_used": 0,
                "monthly_limit": self.monthly_limit,
            }
        counts = self.store.get_api_usage_counts("hunter")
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
            raise HunterQuotaExceeded(f"Hunter monthly free cap ({self.monthly_limit}) reached.")
        if q["daily_used"] + credits > self.daily_cap:
            raise HunterQuotaExceeded(f"Hunter daily free cap ({self.daily_cap}) reached.")
        self.store.record_api_usage("hunter", endpoint, credits)

    def domain_search(self, domain: str) -> List[Dict[str, Any]]:
        """Search Hunter.io for emails on a company domain, prioritizing HR/Recruiter roles."""
        if not self.is_configured or not domain:
            return []
        self._check_and_consume("domain_search", credits=1)
        resp = self._http_get(
            "https://api.hunter.io/v2/domain-search",
            params={"domain": domain.strip().lower(), "api_key": self.api_key, "limit": 10},
            timeout=15,
        )
        resp.raise_for_status()
        emails = (resp.json().get("data") or {}).get("emails") or []

        def _rank(item: Dict[str, Any]) -> int:
            pos = (item.get("position") or "").lower()
            for idx, kw in enumerate(_HR_TITLE_KEYWORDS):
                if kw in pos:
                    return idx
            return 99

        return sorted(emails, key=_rank)

    def verify_email(self, email: str) -> Dict[str, Any]:
        """Verify an email address via Hunter.io."""
        if not self.is_configured or not email:
            return {"status": "Unverified", "confidence": 0.0}
        self._check_and_consume("verify_email", credits=1)
        resp = self._http_get(
            "https://api.hunter.io/v2/email-verifier",
            params={"email": email.strip(), "api_key": self.api_key},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        result_str = str(data.get("status") or data.get("result") or "").lower()
        score = float(data.get("score") or 0) / 100.0
        if result_str in ("valid", "deliverable"):
            return {"status": "Verified", "confidence": max(score, 0.9)}
        if result_str in ("invalid", "undeliverable"):
            return {"status": "Invalid", "confidence": 0.1}
        return {"status": "Unverified", "confidence": score or 0.5}
