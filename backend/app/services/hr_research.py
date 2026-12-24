"""HR Contact Research Engine (free-first cascade + Snov.io fallback, never guesses emails)."""

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel

from app.db.sqlite_store import SQLiteStore
from app.models.job import JobOpportunityInput
from app.models.profile import DEFAULT_PROFILE
from app.services.firecrawl_client import FirecrawlClient, FirecrawlQuotaExceeded
from app.services.hunter_client import HunterClient, HunterQuotaExceeded
from app.services.snov_client import SnovClient, SnovQuotaExceeded

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_GENERIC_NOREPLY = (
    "noreply@",
    "no-reply@",
    "donotreply@",
    "mailer-daemon@",
    "support@",
    "info@",
    "privacy@",
    "unsubscribe",
    "notifications@",
    "jobalerts",
)
_BLOCKED_DOMAINS = ("@linkedin.com", "@indeed.com", "@naukri.com", "@foundit.in")
_PORTAL_HOSTS = (
    "linkedin.com",
    "lnkd.in",
    "naukri.com",
    "indeed.com",
    "foundit.in",
    "wellfound.com",
    "adzuna.",
    "jooble.org",
    "remotive.com",
    "arbeitnow.com",
    "jobicy.com",
    "mail.google.com",
    "boards.greenhouse.io",
    "jobs.lever.co",
    "jobs.ashbyhq.com",
    "careers.smartrecruiters.com",
    "apply.workable.com",
)


def _is_valid_hr_email(email: str, candidate_email: str = "") -> bool:
    lower = (email or "").strip().lower()
    if not lower:
        return False
    if candidate_email and lower == candidate_email.strip().lower():
        return False
    if lower == DEFAULT_PROFILE.email.strip().lower():
        return False
    if any(lower.startswith(prefix) for prefix in _GENERIC_NOREPLY):
        return False
    if any(lower.endswith(dom) for dom in _BLOCKED_DOMAINS):
        return False
    return True


def infer_company_domain(company: str, source_url: str = "", explicit_domain: str = "") -> str:
    if explicit_domain:
        return explicit_domain.strip().lower()
    if source_url:
        host = urlparse(source_url).netloc.lower().lstrip("www.")
        if host and not any(p in host for p in _PORTAL_HOSTS):
            return host
    return ""


class ContactVerificationStatus(str, Enum):
    VERIFIED = "Verified"
    PARTIALLY_VERIFIED = "Partially verified"
    UNVERIFIED = "Unverified"
    INVALID = "Invalid"
    NOT_FOUND = "Not found"


class HRContactResult(BaseModel):
    contact_id: str = ""
    job_id: str
    company: str
    company_website: Optional[str] = None
    company_domain: Optional[str] = None
    recruiter_name: Optional[str] = None
    hr_designation: Optional[str] = None
    hr_email: Optional[str] = None
    linkedin_profile: Optional[str] = None
    contact_source: str = "Job Posting"
    verification_status: ContactVerificationStatus
    contact_confidence: float = 0.0
    evidence_url: str
    research_date: str
    last_verified_date: Optional[str] = None
    outreach_status: str = "Not Contacted"
    can_enter_approval_queue: bool
    fallback_application_url: str


def research_hr_contact(
    job_id: str,
    job: JobOpportunityInput,
    recruiter_name: Optional[str] = None,
    published_email: Optional[str] = None,
    store: Optional[SQLiteStore] = None,
    snov_client: Optional[SnovClient] = None,
    hunter_client: Optional[HunterClient] = None,
    firecrawl_client: Optional[FirecrawlClient] = None,
    company_domain: str = "",
    use_snov: bool = False,
) -> HRContactResult:
    """
    Free-first HR contact discovery cascade:
      1. Published email in job posting (never candidate email or portal/noreply)
      2. Cached Verified HR contact in SQLite for same domain/company
      3. Snov.io Domain Search (only when use_snov=True, domain is known, and free quota allows)
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    domain = infer_company_domain(job.company, job.source_url, company_domain)
    website = f"https://{domain}" if domain else None
    contact_id = f"HR-{job_id}"

    # Step 1: Published email in JD
    candidate_email = published_email if (published_email and _is_valid_hr_email(published_email)) else None
    if not candidate_email:
        for match in _EMAIL_RE.findall(job.job_description):
            if _is_valid_hr_email(match):
                candidate_email = match
                break

    if candidate_email:
        email_domain = candidate_email.split("@")[1].lower()
        return HRContactResult(
            contact_id=contact_id,
            job_id=job_id,
            company=job.company,
            company_website=website or f"https://{email_domain}",
            company_domain=domain or email_domain,
            recruiter_name=recruiter_name or "Talent Acquisition Team",
            hr_designation="Talent Acquisition / Recruiter",
            hr_email=candidate_email,
            contact_source="Job Posting",
            verification_status=ContactVerificationStatus.VERIFIED,
            contact_confidence=0.95,
            evidence_url=job.source_url,
            research_date=now_iso,
            last_verified_date=now_iso,
            can_enter_approval_queue=True,
            fallback_application_url=job.source_url,
        )

    # Step 2: Free SQLite domain/company cache
    if store is not None:
        cached = store.get_cached_hr_by_domain_or_company(domain, job.company)
        if cached and _is_valid_hr_email(cached.get("hr_email") or ""):
            return HRContactResult(
                contact_id=contact_id,
                job_id=job_id,
                company=job.company,
                company_website=cached.get("company_website") or website,
                company_domain=cached.get("company_domain") or domain,
                recruiter_name=cached.get("recruiter_name") or "Talent Acquisition Team",
                hr_designation=cached.get("hr_designation"),
                hr_email=cached["hr_email"],
                linkedin_profile=cached.get("linkedin_profile"),
                contact_source="Domain Cache",
                verification_status=ContactVerificationStatus.VERIFIED,
                contact_confidence=float(cached.get("contact_confidence") or 0.85),
                evidence_url=cached.get("evidence_url") or job.source_url,
                research_date=now_iso,
                last_verified_date=cached.get("last_verified_date") or now_iso,
                can_enter_approval_queue=True,
                fallback_application_url=job.source_url,
            )

    # Step 2.5: Firecrawl company careers/contact page scrape (saves Snov/Hunter credits)
    if use_snov and firecrawl_client is not None and firecrawl_client.is_configured and domain:
        for path in ("/careers", "/contact"):
            page_url = f"https://{domain}{path}"
            try:
                md = firecrawl_client.scrape_markdown(page_url)
            except FirecrawlQuotaExceeded:
                break
            except Exception:
                continue
            if not md:
                continue
            for match in _EMAIL_RE.findall(md):
                if _is_valid_hr_email(match):
                    return HRContactResult(
                        contact_id=contact_id,
                        job_id=job_id,
                        company=job.company,
                        company_website=website,
                        company_domain=domain,
                        recruiter_name=recruiter_name or "Talent Acquisition Team",
                        hr_designation="Talent Acquisition / Careers",
                        hr_email=match,
                        contact_source="Firecrawl Careers Scrape",
                        verification_status=ContactVerificationStatus.PARTIALLY_VERIFIED,
                        contact_confidence=0.8,
                        evidence_url=page_url,
                        research_date=now_iso,
                        can_enter_approval_queue=True,
                        fallback_application_url=job.source_url,
                    )

    # Step 3: Snov.io Domain Search (strictly gated by use_snov + known domain + free quota)
    if use_snov and snov_client is not None and snov_client.is_configured and domain:
        try:
            candidates = snov_client.domain_search(domain)
            for c in candidates:
                em = (c.get("email") or "").strip()
                if not _is_valid_hr_email(em):
                    continue
                full_name = " ".join(p for p in [c.get("firstName"), c.get("lastName")] if p).strip() or None
                status_raw = str(c.get("status") or "").lower()
                is_verified = "verified" in status_raw or "valid" in status_raw
                ver_status = ContactVerificationStatus.VERIFIED if is_verified else ContactVerificationStatus.UNVERIFIED
                return HRContactResult(
                    contact_id=contact_id,
                    job_id=job_id,
                    company=job.company,
                    company_website=website,
                    company_domain=domain,
                    recruiter_name=full_name or "Talent Acquisition Team",
                    hr_designation=c.get("position") or "Recruiter",
                    hr_email=em,
                    contact_source="Snov.io",
                    verification_status=ver_status,
                    contact_confidence=0.9 if is_verified else 0.6,
                    evidence_url=f"https://app.snov.io/domain-search?domain={domain}",
                    research_date=now_iso,
                    last_verified_date=now_iso if is_verified else None,
                    can_enter_approval_queue=is_verified,
                    fallback_application_url=job.source_url,
                )
        except SnovQuotaExceeded:
            pass
        except Exception:
            pass

    # Step 4: Hunter.io Domain Search fallback (strictly gated by use_snov/paid-fallback + known domain + free quota)
    if use_snov and hunter_client is not None and hunter_client.is_configured and domain:
        try:
            candidates = hunter_client.domain_search(domain)
            for c in candidates:
                em = (c.get("value") or "").strip()
                if not _is_valid_hr_email(em):
                    continue
                full_name = " ".join(p for p in [c.get("first_name"), c.get("last_name")] if p).strip() or None
                ver_raw = str((c.get("verification") or {}).get("status") or "").lower()
                confidence = float(c.get("confidence") or 0) / 100.0
                is_verified = ver_raw == "valid" or confidence >= 0.85
                ver_status = ContactVerificationStatus.VERIFIED if is_verified else ContactVerificationStatus.UNVERIFIED
                return HRContactResult(
                    contact_id=contact_id,
                    job_id=job_id,
                    company=job.company,
                    company_website=website,
                    company_domain=domain,
                    recruiter_name=full_name or "Talent Acquisition Team",
                    hr_designation=c.get("position") or "Recruiter",
                    hr_email=em,
                    contact_source="Hunter.io",
                    verification_status=ver_status,
                    contact_confidence=max(confidence, 0.85) if is_verified else max(confidence, 0.5),
                    evidence_url=f"https://hunter.io/search/{domain}",
                    research_date=now_iso,
                    last_verified_date=now_iso if is_verified else None,
                    can_enter_approval_queue=is_verified,
                    fallback_application_url=job.source_url,
                )
        except HunterQuotaExceeded:
            pass
        except Exception:
            pass

    return HRContactResult(
        contact_id=contact_id,
        job_id=job_id,
        company=job.company,
        company_website=website,
        company_domain=domain or None,
        recruiter_name=recruiter_name,
        hr_email=None,
        contact_source="Not Found",
        verification_status=ContactVerificationStatus.NOT_FOUND,
        contact_confidence=0.0,
        evidence_url=job.source_url,
        research_date=now_iso,
        can_enter_approval_queue=False,
        fallback_application_url=job.source_url,
    )
