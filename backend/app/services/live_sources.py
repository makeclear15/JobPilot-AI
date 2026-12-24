"""Live permitted job discovery connectors: public APIs + Gmail Job Alert ingestion."""

import base64
import html
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

from app.models.job import JobOpportunityInput
from app.services.discovery_engine import DiscoverySource, SourceFetchResult
from app.services.gmail_service import load_gmail_service

_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def _strip_html(raw: str) -> str:
    text = _TAG_RE.sub(" ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _parse_iso_dt(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class RemotiveJobSource(DiscoverySource):
    """Official Remotive public JSON API (remote tech jobs)."""

    def __init__(self, search: str = "dotnet", priority: int = 2, http_get: Optional[Callable[..., Any]] = None) -> None:
        self.name = "Remotive API"
        self.search = search
        self.priority = priority
        self._http_get = http_get or httpx.get

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        try:
            resp = self._http_get(
                "https://remotive.com/api/remote-jobs",
                params={"search": self.search},
                timeout=12,
            )
            resp.raise_for_status()
            jobs_json = resp.json().get("jobs", [])
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail=str(exc))

        results: List[JobOpportunityInput] = []
        for item in jobs_json:
            posted = _parse_iso_dt(item.get("publication_date", ""))
            if posted and posted < since:
                continue
            results.append(
                JobOpportunityInput(
                    company=item.get("company_name") or "Unknown",
                    job_title=item.get("title") or "",
                    job_description=_strip_html(item.get("description") or ""),
                    job_location=item.get("candidate_required_location") or "Remote",
                    job_source=self.name,
                    source_url=item.get("url") or "https://remotive.com",
                    posted_at=posted,
                )
            )
        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


class ArbeitnowJobSource(DiscoverySource):
    """Official Arbeitnow public JSON API."""

    def __init__(self, priority: int = 2, http_get: Optional[Callable[..., Any]] = None) -> None:
        self.name = "Arbeitnow API"
        self.priority = priority
        self._http_get = http_get or httpx.get

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        try:
            resp = self._http_get("https://www.arbeitnow.com/api/job-board-api", timeout=12)
            resp.raise_for_status()
            items = resp.json().get("data", [])
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail=str(exc))

        results: List[JobOpportunityInput] = []
        for item in items:
            created_ts = item.get("created_at")
            posted = datetime.fromtimestamp(created_ts, tz=timezone.utc) if isinstance(created_ts, (int, float)) else None
            if posted and posted < since:
                continue
            title = item.get("title") or ""
            desc = _strip_html(item.get("description") or "")
            if not any(k in (title + " " + desc).lower() for k in (".net", "c#", "asp.net", "dotnet", "maui")):
                continue
            results.append(
                JobOpportunityInput(
                    company=item.get("company_name") or "Unknown",
                    job_title=title,
                    job_description=desc,
                    job_location="Remote" if item.get("remote") else (item.get("location") or ""),
                    job_source=self.name,
                    source_url=item.get("url") or "https://www.arbeitnow.com",
                    posted_at=posted,
                )
            )
        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


class JobicyJobSource(DiscoverySource):
    """Official Jobicy public remote jobs JSON API."""

    def __init__(self, tag: str = "dotnet", priority: int = 2, http_get: Optional[Callable[..., Any]] = None) -> None:
        self.name = "Jobicy API"
        self.tag = tag
        self.priority = priority
        self._http_get = http_get or httpx.get

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        try:
            resp = self._http_get(
                "https://jobicy.com/api/v2/remote-jobs",
                params={"count": 25, "tag": self.tag},
                timeout=12,
            )
            resp.raise_for_status()
            items = resp.json().get("jobs", [])
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail=str(exc))

        results: List[JobOpportunityInput] = []
        for item in items:
            posted = _parse_iso_dt(item.get("pubDate", ""))
            if posted and posted < since:
                continue
            results.append(
                JobOpportunityInput(
                    company=item.get("companyName") or "Unknown",
                    job_title=item.get("jobTitle") or "",
                    job_description=_strip_html(item.get("jobDescription") or item.get("jobExcerpt") or ""),
                    job_location=item.get("jobGeo") or "Remote",
                    job_source=self.name,
                    source_url=item.get("url") or "https://jobicy.com",
                    posted_at=posted,
                )
            )
        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


_NON_JOB_EMAIL_PATTERNS = (
    "your application has been submitted",
    "application has been submitted",
    "application was submitted",
    "application received",
    "thank you for applying",
    "thanks for applying",
    "we received your application",
    "we have received your application",
    "if you notice an error in your application",
    "good luck! if you notice an error",
    "application confirmation",
    "interview confirmation",
    "password reset",
    "verify your email",
    "one-time passcode",
    "security alert",
)

_IGNORED_URL_FRAGMENTS = (
    "mail.google.com",
    "gmail.com",
    "indeedapply/confirmemail",
    "/confirmemail/",
    "unsubscribe",
)


def _is_non_job_email(subject: str, clean_body: str, urls: List[str]) -> bool:
    """Return True if the email is an application confirmation/receipt rather than a job alert."""
    combined = f"{subject} {clean_body}".lower()
    if any(pat in combined for pat in _NON_JOB_EMAIL_PATTERNS):
        return True
    if urls and all("confirmemail" in u.lower() for u in urls):
        return True
    return False


def _is_valid_job_portal_url(url: str) -> bool:
    lower = (url or "").strip().lower()
    if not lower.startswith(("http://", "https://")):
        return False
    return not any(frag in lower for frag in _IGNORED_URL_FRAGMENTS)


def parse_job_alert_email(subject: str, sender: str, body: str, received_at: Optional[datetime] = None) -> List[JobOpportunityInput]:
    """Extract normalized JobOpportunityInput items from a Gmail job alert email."""
    clean_body = _strip_html(body)
    portal_domains = (
        "linkedin.com/jobs",
        "naukri.com",
        "indeed.com",
        "foundit.in",
        "wellfound.com",
        "cutshort.io",
        "instahyre.com",
        "hirist.tech",
        "hirist.com",
    )
    urls = [
        u
        for u in _URL_RE.findall(body or "")
        if any(d in u.lower() for d in portal_domains) and _is_valid_job_portal_url(u)
    ]

    if _is_non_job_email(subject, clean_body, urls):
        return []

    s_lower = (sender + " " + subject).lower()
    source_name = "Gmail Job Alert"
    for key, label in (
        ("linkedin", "LinkedIn Job Alert (Gmail)"),
        ("naukri", "Naukri Job Alert (Gmail)"),
        ("indeed", "Indeed Job Alert (Gmail)"),
        ("cutshort", "Cutshort Job Alert (Gmail)"),
        ("instahyre", "Instahyre Job Alert (Gmail)"),
        ("hirist", "Hirist Job Alert (Gmail)"),
        ("wellfound", "Wellfound Job Alert (Gmail)"),
    ):
        if key in s_lower:
            source_name = label
            break

    if not urls and not any(k in (subject + " " + clean_body).lower() for k in (".net", "c#", "asp.net", "maui")):
        return []

    # Never fall back to https://mail.google.com as an Apply URL.
    first_url = urls[0] if urls else ""
    if not first_url:
        return []

    title_match = re.search(r"([A-Za-z0-9.#/+\- ]*(?:\.NET|C#|ASP\.NET|MAUI)[A-Za-z0-9.#/+\- ]*)", subject + " " + clean_body, flags=re.IGNORECASE)
    job_title = title_match.group(1).strip()[:80] if title_match else ".NET Developer (Job Alert)"

    return [
        JobOpportunityInput(
            company="Job Alert Referral",
            job_title=job_title,
            job_description=clean_body[:2000] or subject,
            job_source=source_name,
            source_url=first_url,
            posted_at=received_at or datetime.now(timezone.utc),
        )
    ]


class GmailJobAlertSource(DiscoverySource):
    """Reads recent job alert emails from Gmail via OAuth (LinkedIn/Naukri/Indeed alerts)."""

    def __init__(self, credentials_path: str = "", priority: int = 1, service_loader: Optional[Callable[[str], Any]] = None) -> None:
        self.name = "Gmail Job Alerts"
        self.credentials_path = credentials_path
        self.priority = priority
        self._service_loader = service_loader or load_gmail_service

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        if not self.credentials_path or not Path(self.credentials_path).exists():
            return SourceFetchResult(
                source_name=self.name,
                status="inaccessible",
                error_detail="Gmail OAuth credentials path not configured.",
            )
        try:
            service = self._service_loader(self.credentials_path)
            query = (
                'newer_than:1d (subject:"job alert" OR subject:".NET" OR from:jobalerts-noreply@linkedin.com '
                'OR from:naukri OR from:indeed OR from:cutshort OR from:instahyre OR from:hirist OR from:wellfound)'
            )
            resp = service.users().messages().list(userId="me", q=query, maxResults=15).execute()
            messages = resp.get("messages", [])
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail=str(exc))

        results: List[JobOpportunityInput] = []
        for m in messages:
            msg = service.users().messages().get(userId="me", id=m["id"], format="full").execute()
            headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
            subject = headers.get("subject", "")
            sender = headers.get("from", "")
            body_data = msg.get("payload", {}).get("body", {}).get("data", "")
            if not body_data:
                for part in msg.get("payload", {}).get("parts", []) or []:
                    if part.get("mimeType") in ("text/plain", "text/html") and part.get("body", {}).get("data"):
                        body_data = part["body"]["data"]
                        break
            decoded = base64.urlsafe_b64decode(body_data + "==").decode("utf-8", errors="ignore") if body_data else msg.get("snippet", "")
            internal_ms = int(msg.get("internalDate", "0"))
            received_at = datetime.fromtimestamp(internal_ms / 1000.0, tz=timezone.utc) if internal_ms else datetime.now(timezone.utc)
            if received_at < since:
                continue
            results.extend(parse_job_alert_email(subject, sender, decoded, received_at))

        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


class AdzunaIndiaJobSource(DiscoverySource):
    """Official Adzuna India API (free tier)."""

    def __init__(
        self,
        app_id: str = "",
        app_key: str = "",
        priority: int = 1,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.name = "Adzuna India API"
        self.app_id = app_id
        self.app_key = app_key
        self.priority = priority
        self._http_get = http_get or httpx.get

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        if not self.app_id or not self.app_key:
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail="Adzuna API credentials not configured.")
        try:
            resp = self._http_get(
                "https://api.adzuna.com/v1/api/jobs/in/search/1",
                params={
                    "app_id": self.app_id,
                    "app_key": self.app_key,
                    "results_per_page": 20,
                    "what": ".NET C# ASP.NET",
                    "max_days_old": 2,
                    "sort_by": "date",
                },
                timeout=15,
            )
            resp.raise_for_status()
            items = resp.json().get("results", [])
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail=str(exc))

        results: List[JobOpportunityInput] = []
        for item in items:
            posted = _parse_iso_dt(item.get("created", ""))
            if posted and posted < since:
                continue
            comp = (item.get("company") or {}).get("display_name") or "Unknown"
            loc = (item.get("location") or {}).get("display_name") or "India"
            results.append(
                JobOpportunityInput(
                    company=comp,
                    job_title=item.get("title") or ".NET Developer",
                    job_description=_strip_html(item.get("description") or ""),
                    job_location=loc,
                    job_source=self.name,
                    source_url=item.get("redirect_url") or "https://www.adzuna.in",
                    posted_at=posted,
                )
            )
        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


class JoobleJobSource(DiscoverySource):
    """Official Jooble India API (POST https://in.jooble.org/api/{api_key})."""

    def __init__(
        self,
        api_key: str = "",
        country: str = "in",
        locations: Optional[List[str]] = None,
        priority: int = 1,
        http_post: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.name = "Jooble India API"
        self.api_key = api_key
        self.country = country or "in"
        self.locations = locations or ["Bengaluru", "Chennai", "Remote"]
        self.priority = priority
        self._http_post = http_post or httpx.post

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        if not self.api_key:
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail="Jooble API key not configured.")

        url = f"https://{self.country}.jooble.org/api/{self.api_key}"
        results: List[JobOpportunityInput] = []
        seen_urls = set()
        try:
            for loc in self.locations:
                resp = self._http_post(
                    url,
                    json={"keywords": ".NET Developer", "location": loc, "page": "1", "companysearch": False},
                    timeout=15,
                )
                resp.raise_for_status()
                for item in resp.json().get("jobs", []):
                    link = item.get("link") or ""
                    if link in seen_urls:
                        continue
                    seen_urls.add(link)
                    posted = _parse_iso_dt(item.get("updated", ""))
                    if posted and posted < since:
                        continue
                    results.append(
                        JobOpportunityInput(
                            company=item.get("company") or "Unknown",
                            job_title=item.get("title") or ".NET Developer",
                            job_description=_strip_html(item.get("snippet") or ""),
                            job_location=item.get("location") or loc,
                            job_source=self.name,
                            source_url=link or "https://in.jooble.org",
                            posted_at=posted,
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(source_name=self.name, status="inaccessible", error_detail=str(exc))

        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


class PublicATSJobSource(DiscoverySource):
    """Fetches public Greenhouse, Lever, Ashby, SmartRecruiters, and Workable boards from watchlist."""

    def __init__(
        self,
        watchlist: List[Dict[str, Any]],
        priority: int = 1,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.name = "Public ATS Watchlist"
        self.watchlist = [w for w in watchlist if w.get("enabled", 1)]
        self.priority = priority
        self._http_get = http_get or httpx.get

    def _is_dotnet_role(self, title: str, desc: str) -> bool:
        hay = (title + " " + desc).lower()
        return any(k in hay for k in (".net", "c#", "asp.net", "dotnet", "maui"))

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        if not self.watchlist:
            return SourceFetchResult(source_name=self.name, status="ok", jobs=[])

        results: List[JobOpportunityInput] = []
        for entry in self.watchlist:
            ats = (entry.get("ats_type") or "").lower()
            slug = entry.get("board_slug") or ""
            cname = entry.get("company_name") or slug
            if not slug:
                continue
            try:
                if ats == "greenhouse":
                    r = self._http_get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout=10)
                    r.raise_for_status()
                    for item in r.json().get("jobs", []):
                        title = item.get("title") or ""
                        desc = _strip_html(item.get("content") or "")
                        if not self._is_dotnet_role(title, desc):
                            continue
                        posted = _parse_iso_dt(item.get("updated_at", ""))
                        if posted and posted < since:
                            continue
                        loc = (item.get("location") or {}).get("name") or ""
                        results.append(
                            JobOpportunityInput(
                                company=cname,
                                job_title=title,
                                job_description=desc[:2000],
                                job_location=loc,
                                job_source="Greenhouse ATS",
                                source_url=item.get("absolute_url") or f"https://boards.greenhouse.io/{slug}",
                                posted_at=posted,
                            )
                        )
                elif ats == "lever":
                    r = self._http_get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=10)
                    r.raise_for_status()
                    for item in r.json() if isinstance(r.json(), list) else []:
                        title = item.get("text") or ""
                        desc = _strip_html(item.get("descriptionPlain") or item.get("description") or "")
                        if not self._is_dotnet_role(title, desc):
                            continue
                        ts = item.get("createdAt")
                        posted = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc) if isinstance(ts, (int, float)) else None
                        if posted and posted < since:
                            continue
                        loc = (item.get("categories") or {}).get("location") or ""
                        results.append(
                            JobOpportunityInput(
                                company=cname,
                                job_title=title,
                                job_description=desc[:2000],
                                job_location=loc,
                                job_source="Lever ATS",
                                source_url=item.get("hostedUrl") or f"https://jobs.lever.co/{slug}",
                                posted_at=posted,
                            )
                        )
                elif ats == "ashby":
                    r = self._http_get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=10)
                    r.raise_for_status()
                    for item in r.json().get("jobs", []):
                        title = item.get("title") or ""
                        desc = _strip_html(item.get("descriptionPlain") or item.get("descriptionHtml") or "")
                        if not self._is_dotnet_role(title, desc):
                            continue
                        posted = _parse_iso_dt(item.get("publishedAt", ""))
                        if posted and posted < since:
                            continue
                        results.append(
                            JobOpportunityInput(
                                company=cname,
                                job_title=title,
                                job_description=desc[:2000],
                                job_location=item.get("location") or "",
                                job_source="Ashby ATS",
                                source_url=item.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug}",
                                posted_at=posted,
                            )
                        )
                elif ats == "smartrecruiters":
                    r = self._http_get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings", timeout=10)
                    r.raise_for_status()
                    for item in r.json().get("content", []):
                        title = item.get("name") or ""
                        if not self._is_dotnet_role(title, ""):
                            continue
                        posted = _parse_iso_dt(item.get("releasedDate", ""))
                        if posted and posted < since:
                            continue
                        loc = (item.get("location") or {}).get("city") or ""
                        results.append(
                            JobOpportunityInput(
                                company=cname,
                                job_title=title,
                                job_description=title,
                                job_location=loc,
                                job_source="SmartRecruiters ATS",
                                source_url=f"https://careers.smartrecruiters.com/{slug}",
                                posted_at=posted,
                            )
                        )
                elif ats == "workable":
                    r = self._http_get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", timeout=10)
                    r.raise_for_status()
                    for item in r.json().get("jobs", []):
                        title = item.get("title") or ""
                        if not self._is_dotnet_role(title, ""):
                            continue
                        posted = _parse_iso_dt(item.get("published_on", ""))
                        if posted and posted < since:
                            continue
                        results.append(
                            JobOpportunityInput(
                                company=cname,
                                job_title=title,
                                job_description=title,
                                job_location=item.get("city") or "",
                                job_source="Workable ATS",
                                source_url=item.get("url") or f"https://apply.workable.com/{slug}",
                                posted_at=posted,
                            )
                        )
            except Exception:
                continue

        return SourceFetchResult(source_name=self.name, status="ok", jobs=results)


class FirecrawlJobSource(DiscoverySource):
    """Targeted Firecrawl Cloud instant search for recent .NET/C# roles on ATS & career pages."""

    DEFAULT_QUERY = (
        '(".NET Developer" OR "C# Developer" OR "ASP.NET Core") '
        "(India OR Remote) (site:boards.greenhouse.io OR site:jobs.lever.co OR site:jobs.ashbyhq.com OR inurl:careers)"
    )

    def __init__(
        self,
        firecrawl_client: Optional[Any] = None,
        query: str = "",
        limit: int = 5,
        priority: int = 2,
    ) -> None:
        self.name = "Firecrawl Web Discovery"
        self.firecrawl_client = firecrawl_client
        self.query = (query or self.DEFAULT_QUERY).strip()
        self.limit = limit
        self.priority = priority

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        if not self.firecrawl_client or not self.firecrawl_client.is_configured:
            return SourceFetchResult(
                source_name=self.name,
                status="inaccessible",
                error_detail="Firecrawl API key not configured.",
            )
        try:
            items = self.firecrawl_client.search_jobs(
                self.query,
                limit=self.limit,
                tbs="qdr:d",
            )
        except Exception as exc:  # noqa: BLE001
            return SourceFetchResult(
                source_name=self.name,
                status="inaccessible",
                error_detail=str(exc),
            )

        jobs: List[JobOpportunityInput] = []
        seen_urls = set()
        for item in items:
            url = (item.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            title = _strip_html(item.get("title") or ".NET Developer")[:160]
            desc = _strip_html(item.get("description") or item.get("snippet") or title)
            host = url.split("/")[2].lower().lstrip("www.") if "://" in url else "Company"
            company = host.split(".")[0].capitalize() if host else "Company"
            jobs.append(
                JobOpportunityInput(
                    company=company,
                    job_title=title,
                    job_description=desc or title,
                    job_location="India / Remote",
                    job_source=self.name,
                    source_url=url,
                )
            )
        return SourceFetchResult(source_name=self.name, status="ok", jobs=jobs)
