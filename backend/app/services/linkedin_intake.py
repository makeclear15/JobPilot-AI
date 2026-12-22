"""Permitted LinkedIn manual post URL intake and text normalization (no scraping)."""

import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from app.models.job import JobOpportunityInput

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


class LinkedInPostIntakeRequest(BaseModel):
    post_url: str
    post_text: str = Field(min_length=10)
    company: Optional[str] = None
    designation: Optional[str] = None
    location: Optional[str] = None
    posted_at: Optional[datetime] = None


class LinkedInExtractedMetadata(BaseModel):
    job_input: JobOpportunityInput
    published_hr_email: Optional[str] = None


def validate_linkedin_post_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    return parsed.scheme in ("http", "https") and ("linkedin.com" in host or host == "lnkd.in" or host.endswith(".lnkd.in"))


def extract_from_linkedin_post(req: LinkedInPostIntakeRequest) -> LinkedInExtractedMetadata:
    """Normalize a manually pasted LinkedIn hiring post into the shared JobOpportunityInput."""
    if not validate_linkedin_post_url(req.post_url):
        raise ValueError("Invalid LinkedIn post URL. Must be an https://...linkedin.com/... or https://lnkd.in/... URL.")

    text = req.post_text.strip()

    # Extract optional published email (never guessed)
    email_match = _EMAIL_RE.search(text)
    published_email = email_match.group(0) if email_match else None

    # Best-effort designation extraction using word boundaries (prefer numbered .NET item or explicit Hiring:/Role: lines)
    designation = (req.designation or "").strip()
    if not designation:
        numbered_dotnet = re.search(
            r"(?:^|\s)[1-9][\).\-]\s*([^\n,|]{3,60}(?:\.net|c#|asp\.net|maui)[^\n,|]{0,30}?)(?=\s+[2-9][\).\-]|\s+if\s+you|\n|$)",
            text,
            flags=re.IGNORECASE,
        )
        role_match = numbered_dotnet or re.search(
            r"\b(?:hiring|looking\s+for|role|position)\b\s*[:\-]\s*([^\n,|]{3,80})",
            text,
            flags=re.IGNORECASE,
        ) or re.search(
            r"\b(?:hiring|looking\s+for)\b\s+([^\n,|]{3,80}(?:\.net|c#|asp\.net|maui)[^\n,|]{0,40})",
            text,
            flags=re.IGNORECASE,
        )
        designation = role_match.group(1).strip() if role_match else ".NET Developer"
        # Trim trailing location/notes like "- New York City, NY (Hybrid)" and "at Company"
        designation = re.split(
            r"\s+-\s+(?:New York|Bengaluru|Bangalore|Chennai|Hyderabad|Pune|Remote|Egypt)|\s+\bat\b\s+",
            designation,
            flags=re.IGNORECASE,
        )[0].strip()

    # Best-effort company extraction using word boundaries (fallback to email domain)
    company = (req.company or "").strip()
    if not company:
        comp_match = re.search(
            r"(?:\bcompany\b\s*[:\-]\s*|\bat\s+)([A-Z][A-Za-z0-9 &._-]{1,45}?)(?=\s+(?:in|for|is|with|on)\b|[.,\n!]|$)",
            text,
        )
        if comp_match:
            company = comp_match.group(1).strip()
        elif published_email:
            domain = published_email.split("@")[1].split(".")[0]
            company = domain.capitalize()
        else:
            company = "LinkedIn Hiring Post"

    # Best-effort location extraction if not explicitly provided
    location = (req.location or "").strip() or None
    if not location:
        for city in ("Bengaluru", "Bangalore", "Chennai", "Hyderabad", "Pune", "Remote", "Egypt", "New York City, NY", "New York", "USA"):
            if re.search(rf"\b{re.escape(city)}\b", text, flags=re.IGNORECASE):
                location = city
                break

    job_input = JobOpportunityInput(
        company=company,
        job_title=designation,
        job_description=text,
        job_location=location,
        experience_text=text,
        job_source="LinkedIn Post",
        source_url=req.post_url.strip(),
        posted_at=req.posted_at or datetime.now(timezone.utc),
    )
    return LinkedInExtractedMetadata(job_input=job_input, published_hr_email=published_email)
