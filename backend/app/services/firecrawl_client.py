"""Firecrawl Cloud REST API client with strict monthly/daily credit caps and URL safety guards."""

from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from app.core.http_retry import request_with_retry
from app.db.sqlite_store import SQLiteStore

_SKIP_SCRAPE_HOSTS = (
    "linkedin.com",
    "lnkd.in",
    "mail.google.com",
    "accounts.google.com",
    "naukri.com",
    "indeed.com",
    "foundit.in",
)


class FirecrawlQuotaExceeded(RuntimeError):
    """Raised when local daily/monthly Firecrawl credit cap is reached."""


def is_scrapable_url(url: str) -> bool:
    """Return True only for public http(s) URLs that are not auth-gated job portals."""
    if not url:
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = parsed.netloc.lower()
    return not any(blocked in host for blocked in _SKIP_SCRAPE_HOSTS)


class FirecrawlClient:
    """Quota-protected Firecrawl Cloud v2 client for JD enrichment, HR page lookup, and job search."""

    BASE_URL = "https://api.firecrawl.dev/v2"

    def __init__(
        self,
        api_key: str = "",
        store: Optional[SQLiteStore] = None,
        monthly_limit: int = 800,
        daily_cap: int = 25,
        http_post: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.store = store
        self.monthly_limit = monthly_limit
        self.daily_cap = daily_cap
        self._http_post = http_post or httpx.post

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
        counts = self.store.get_api_usage_counts("firecrawl")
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
            raise FirecrawlQuotaExceeded(f"Firecrawl monthly cap ({self.monthly_limit}) reached.")
        if q["daily_used"] + credits > self.daily_cap:
            raise FirecrawlQuotaExceeded(f"Firecrawl daily cap ({self.daily_cap}) reached.")
        self.store.record_api_usage("firecrawl", endpoint, credits)

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _post_with_retry(self, url: str, body: Dict[str, Any], timeout: int) -> Any:
        req_fn = None if self._http_post is httpx.post else (lambda _m, u, **kw: self._http_post(u, **kw))
        return request_with_retry(
            "POST",
            url,
            http_request_fn=req_fn,
            headers=self._headers(),
            json=body,
            timeout=timeout,
        )

    def scrape_markdown(
        self,
        url: str,
        only_main_content: bool = True,
        timeout: int = 25,
    ) -> Optional[str]:
        """Scrape a single public URL to clean Markdown (1 credit). Returns None if skipped/unavailable."""
        if not self.is_configured or not is_scrapable_url(url):
            return None
        self._check_and_consume("scrape", credits=1)
        resp = self._post_with_retry(
            f"{self.BASE_URL}/scrape",
            {
                "url": url.strip(),
                "formats": ["markdown"],
                "onlyMainContent": only_main_content,
            },
            timeout,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        if not payload.get("success", True):
            return None
        data = payload.get("data") or {}
        md = (data.get("markdown") or "").strip()
        return md or None

    def search_jobs(
        self,
        query: str,
        limit: int = 5,
        tbs: str = "qdr:d",
        timeout: int = 25,
    ) -> List[Dict[str, Any]]:
        """Run a fast `instant` web search for recent job postings (2 credits)."""
        if not self.is_configured or not (query or "").strip():
            return []
        self._check_and_consume("search", credits=2)
        resp = self._post_with_retry(
            f"{self.BASE_URL}/search",
            {
                "query": query.strip(),
                "limit": max(1, min(int(limit), 10)),
                "lane": "instant",
                "sources": ["web"],
                "tbs": tbs,
            },
            timeout,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        data = payload.get("data") or {}
        if isinstance(data, dict):
            return list(data.get("web") or [])
        if isinstance(data, list):
            return list(data)
        return []
