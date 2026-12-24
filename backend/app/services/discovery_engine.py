"""Multi-source job discovery connectors, source health reporting, and rolling 24h runner."""

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from pydantic import BaseModel, Field

from app.core.logging import get_logger, log_error
from app.models.job import JobOpportunityInput

logger = get_logger("services.discovery_engine")


class SourceFetchResult(BaseModel):
    source_name: str
    status: str  # "ok" | "inaccessible" | "error"
    jobs: List[JobOpportunityInput] = Field(default_factory=list)
    error_detail: Optional[str] = None


class DiscoverySource(ABC):
    """Base connector for permitted job portals, RSS feeds, and career pages."""

    name: str
    priority: int = 2  # 1 = prioritized company career page, 2 = portal/aggregator

    @abstractmethod
    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        """Fetch jobs posted since `since`, or explicitly report if inaccessible."""


class RestrictedPortalPlaceholder(DiscoverySource):
    """Explicitly reports portals that restrict automated scraping instead of pretending."""

    def __init__(self, name: str, reason: str, priority: int = 2) -> None:
        self.name = name
        self.reason = reason
        self.priority = priority

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        return SourceFetchResult(
            source_name=self.name,
            status="inaccessible",
            jobs=[],
            error_detail=self.reason,
        )


class MockPermittedFeedSource(DiscoverySource):
    """Mock/sample permitted feed for local testing and pipeline verification."""

    def __init__(self, name: str, sample_jobs: List[JobOpportunityInput], priority: int = 1) -> None:
        self.name = name
        self.sample_jobs = sample_jobs
        self.priority = priority

    def fetch_recent_jobs(self, since: datetime) -> SourceFetchResult:
        recent = []
        for job in self.sample_jobs:
            if job.posted_at is None:
                recent.append(job)
            else:
                posted = job.posted_at if job.posted_at.tzinfo else job.posted_at.replace(tzinfo=timezone.utc)
                if posted >= since:
                    recent.append(job)
        return SourceFetchResult(source_name=self.name, status="ok", jobs=recent)


def build_default_sources(
    use_mock_feeds: bool = True,
    gmail_credentials_path: str = "",
    adzuna_app_id: str = "",
    adzuna_app_key: str = "",
    jooble_api_key: str = "",
    jooble_country: str = "in",
    watchlist: Optional[List[Dict[str, Any]]] = None,
    firecrawl_client: Optional[Any] = None,
    firecrawl_limit: int = 5,
) -> List[DiscoverySource]:
    """Build prioritized company career sources + portal/live connectors."""
    now = datetime.now(timezone.utc)
    if use_mock_feeds:
        return [
            MockPermittedFeedSource(
                "Zoho Careers",
                [
                    JobOpportunityInput(
                        company="Zoho",
                        job_title=".NET Developer",
                        job_description="C# ASP.NET Core Web API SQL Server Entity Framework REST APIs",
                        job_location="Chennai",
                        min_experience_years=2,
                        max_experience_years=2,
                        job_source="Zoho Careers",
                        source_url="https://careers.zoho.com/jobs/dotnet-dev-1",
                        posted_at=now - timedelta(hours=3),
                    )
                ],
                priority=1,
            ),
            MockPermittedFeedSource(
                "Microsoft Careers",
                [
                    JobOpportunityInput(
                        company="Microsoft",
                        job_title="Software Engineer - .NET",
                        job_description="C# .NET ASP.NET Core Azure REST APIs SQL Server Git",
                        job_location="Bengaluru",
                        min_experience_years=1,
                        max_experience_years=2,
                        job_source="Microsoft Careers",
                        source_url="https://careers.microsoft.com/us/en/job/dotnet-2",
                        posted_at=now - timedelta(hours=6),
                    )
                ],
                priority=1,
            ),
            RestrictedPortalPlaceholder(
                "Naukri",
                "Requires official partner API or user-exported job alerts; automated scraping disabled.",
            ),
            RestrictedPortalPlaceholder(
                "Indeed",
                "Requires official Publisher/Partner API or RSS feed URL; automated scraping disabled.",
            ),
            RestrictedPortalPlaceholder(
                "LinkedIn Jobs",
                "Requires permitted job alerts or manual intake; unauthorized scraping disabled.",
            ),
        ]

    from app.services.live_sources import (
        AdzunaIndiaJobSource,
        ArbeitnowJobSource,
        FirecrawlJobSource,
        GmailJobAlertSource,
        JobicyJobSource,
        JoobleJobSource,
        PublicATSJobSource,
        RemotiveJobSource,
    )

    sources: List[DiscoverySource] = [
        AdzunaIndiaJobSource(app_id=adzuna_app_id, app_key=adzuna_app_key, priority=1),
        JoobleJobSource(api_key=jooble_api_key, country=jooble_country, priority=1),
        GmailJobAlertSource(credentials_path=gmail_credentials_path, priority=1),
        PublicATSJobSource(watchlist=watchlist or [], priority=1),
        RemotiveJobSource(search="dotnet", priority=2),
        ArbeitnowJobSource(priority=2),
        JobicyJobSource(tag="dotnet", priority=2),
    ]
    if firecrawl_client is not None and getattr(firecrawl_client, "is_configured", False):
        sources.append(FirecrawlJobSource(firecrawl_client=firecrawl_client, limit=firecrawl_limit, priority=2))
    sources.extend(
        [
            RestrictedPortalPlaceholder(
                "Naukri Direct Scrape",
                "Use Gmail Job Alerts above instead of direct portal scraping.",
            ),
            RestrictedPortalPlaceholder(
                "Indeed Direct Scrape",
                "Use Gmail Job Alerts above instead of direct portal scraping.",
            ),
            RestrictedPortalPlaceholder(
                "LinkedIn Direct Scrape",
                "Use Manual LinkedIn Intake or Gmail Job Alerts instead of direct scraping.",
            ),
        ]
    )
    return sources


class DiscoveryRunReport(BaseModel):
    run_id: str
    started_at: str
    finished_at: str
    schedule_interval_hours: int = 4
    sources_checked: int
    inaccessible_sources: List[Dict[str, str]]
    jobs_fetched: int
    jobs_inserted: int
    jobs_merged: int
    jobs_rejected: int
    jobs_above_threshold: int
    jobs_failed: int = 0
    failed_jobs: List[Dict[str, str]] = []


def run_discovery_cycle(
    sources: List[DiscoverySource],
    intake_fn: Callable[[JobOpportunityInput], Any],
    run_id: str,
    lookback_hours: int = 24,
) -> DiscoveryRunReport:
    """Execute one rolling 24h discovery cycle across all configured sources."""
    started = datetime.now(timezone.utc)
    since = started - timedelta(hours=lookback_hours)

    inaccessible: List[Dict[str, str]] = []
    failed_jobs: List[Dict[str, str]] = []
    fetched = inserted = merged = rejected = above_threshold = failed = 0

    for source in sorted(sources, key=lambda s: s.priority):
        try:
            res = source.fetch_recent_jobs(since)
        except Exception as exc:  # noqa: BLE001
            log_error(logger, f"fetch_source:{source.name}", exc, context_id=run_id, warn_only=True)
            inaccessible.append({"source": source.name, "reason": str(exc)})
            continue

        if res.status != "ok":
            logger.warning(
                "op=fetch_source | id=%s | source=%s | status=%s | reason=%s",
                run_id,
                res.source_name,
                res.status,
                res.error_detail or res.status,
            )
            inaccessible.append({"source": res.source_name, "reason": res.error_detail or res.status})
            continue

        for job in res.jobs:
            fetched += 1
            try:
                out = intake_fn(job)
                if out.storage_action == "inserted":
                    inserted += 1
                elif out.storage_action == "merged":
                    merged += 1
                if out.eligibility.decision.value == "REJECT":
                    rejected += 1
                if out.scoring and out.scoring.proceed_to_hr_research:
                    above_threshold += 1
            except Exception as exc:  # noqa: BLE001
                failed += 1
                log_error(
                    logger,
                    f"intake_job:{job.company}/{job.job_title[:40]}",
                    exc,
                    context_id=run_id,
                )
                failed_jobs.append(
                    {
                        "company": job.company,
                        "job_title": job.job_title,
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
                )

    finished = datetime.now(timezone.utc)
    logger.info(
        "op=discovery_cycle_complete | id=%s | fetched=%d | inserted=%d | merged=%d | rejected=%d | matched=%d | failed=%d",
        run_id,
        fetched,
        inserted,
        merged,
        rejected,
        above_threshold,
        failed,
    )
    return DiscoveryRunReport(
        run_id=run_id,
        started_at=started.isoformat(),
        finished_at=finished.isoformat(),
        sources_checked=len(sources),
        inaccessible_sources=inaccessible,
        jobs_fetched=fetched,
        jobs_inserted=inserted,
        jobs_merged=merged,
        jobs_rejected=rejected,
        jobs_above_threshold=above_threshold,
        jobs_failed=failed,
        failed_jobs=failed_jobs,
    )
