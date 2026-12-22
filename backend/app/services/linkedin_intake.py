"""Permitted LinkedIn manual post URL intake and text normalization (no scraping)."""

import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from app.models.job import JobOpportunityInput

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_LINKEDIN_URL_IN_TEXT_RE = re.compile(
    r"https?://(?:[a-z0-9-]+\.)?(?:linkedin\.com|lnkd\.in)/[^\s,;\"'<>)]+",
    flags=re.IGNORECASE,
)
_FREE_EMAIL_DOMAINS = {
    "gmail",
    "yahoo",
    "outlook",
    "hotmail",
    "icloud",
    "proton",
    "protonmail",
    "live",
    "aol",
    "msn",
    "ymail",
}
_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:technologies|technology|tech|llc|inc|ltd|limited|corp|corporation|solutions|systems|group|consulting|services|labs|studio|studios|soft|software|infotek|staffing|ab|bv|gmbh|pvt|private)\b",
    flags=re.IGNORECASE,
)


class LinkedInPostIntakeRequest(BaseModel):
    post_url: Optional[str] = ""
    post_text: str = Field(default="")
    company: Optional[str] = None
    designation: Optional[str] = None
    location: Optional[str] = None
    posted_at: Optional[datetime] = None


class LinkedInExtractedMetadata(BaseModel):
    job_input: JobOpportunityInput
    published_hr_email: Optional[str] = None


def validate_linkedin_post_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    host = parsed.netloc.lower()
    return parsed.scheme in ("http", "https") and ("linkedin.com" in host or host == "lnkd.in" or host.endswith(".lnkd.in"))


def extract_from_linkedin_post(req: LinkedInPostIntakeRequest) -> LinkedInExtractedMetadata:
    """Normalize a manually pasted LinkedIn hiring post (URL optional) into JobOpportunityInput."""
    raw_url = (req.post_url or "").strip()
    text = (req.post_text or "").strip()

    if raw_url:
        if not validate_linkedin_post_url(raw_url):
            raise ValueError("Invalid LinkedIn post URL. Must be an https://...linkedin.com/... or https://lnkd.in/... URL.")
    else:
        url_in_text = _LINKEDIN_URL_IN_TEXT_RE.search(text)
        if url_in_text:
            candidate_url = url_in_text.group(0).rstrip(".,;:")
            if validate_linkedin_post_url(candidate_url):
                raw_url = candidate_url

    if not raw_url and len(text) < 5:
        raise ValueError("Provide a LinkedIn post URL or a post description (at least 5 characters).")

    # Extract optional published email (never guessed)
    email_match = _EMAIL_RE.search(text)
    published_email = email_match.group(0) if email_match else None

    # Best-effort designation extraction using word boundaries
    designation = (req.designation or "").strip()
    if not designation:
        numbered_dotnet = re.search(
            r"(?:^|\s)[1-9][\).\-]\s*([^\n,|]{3,60}(?:\.net|c#|asp\.net|maui)[^\n,|]{0,30}?)(?=\s+[2-9][\).\-]|\s+if\s+you|\n|$)",
            text,
            flags=re.IGNORECASE,
        )
        role_match = (
            numbered_dotnet
            or re.search(
                r"\b(?:urgent\s+hiring|hiring\s+alert|hiring\s+now|hiring|looking\s+for|role|position)\b\s*[:\-–|]\s*([^\n|]{3,90})",
                text,
                flags=re.IGNORECASE,
            )
            or re.search(
                r"\b(?:hiring|looking\s+for)\b\s+([^\n,|]{3,80}(?:\.net|c#|asp\.net|maui)[^\n,|]{0,40})",
                text,
                flags=re.IGNORECASE,
            )
            or re.search(
                r"^[^—\-\n]{2,60}\s+[—\-]\s+((?:sr\.?|senior|junior|lead|principal|staff|full\s*stack|backend|frontend)?\s*[^\n.]{3,70}?(?:developer|engineer|architect|consultant|lead|specialist|sre))\b",
                text,
                flags=re.IGNORECASE,
            )
        )
        designation = role_match.group(1).strip() if role_match else ".NET Developer"
        # Trim trailing section markers like ". Location: ...", ". Experience: ...", "- New York City, NY (Hybrid)", "at Company"
        designation = re.split(
            r"\.\s+(?:Location|Experience|Duration|Skills|Must\s+Have|Visa|Job\s+Type|Engagement|Availability|Language|Frontend|Backend|Responsibilities|Email|Apply)\b|\s+-\s+(?:New York|Bengaluru|Bangalore|Chennai|Hyderabad|Pune|Remote|Egypt)|\s+\bat\b\s+",
            designation,
            flags=re.IGNORECASE,
        )[0].rstrip(" .-|–:").lstrip(" -|–:")
        if not designation:
            designation = ".NET Developer"

    # Best-effort company extraction
    company = (req.company or "").strip()
    if not company:
        header_paren = re.match(r"^[^(\n—]{2,50}\(([^)\n]{2,50})\)\s*[—\-]", text)
        header_prefix = re.match(r"^([^(\n—]{2,60})\s+—\s+", text)
        comp_match = re.search(
            r"(?:\bcompany\b\s*[:\-]\s*|\bat\s+)([A-Z][A-Za-z0-9 &._-]{1,45}?)(?=\s+(?:in|for|is|with|on)\b|[.,\n!]|$)",
            text,
        )
        if header_paren:
            company = header_paren.group(1).strip()
        elif comp_match:
            company = comp_match.group(1).strip()
        elif header_prefix and _COMPANY_SUFFIX_RE.search(header_prefix.group(1)):
            company = header_prefix.group(1).strip()
        elif published_email:
            domain = published_email.split("@")[1].split(".")[0]
            if domain.lower() not in _FREE_EMAIL_DOMAINS:
                company = domain.capitalize()
            elif header_prefix:
                company = f"LinkedIn ({header_prefix.group(1).strip()})"
            else:
                company = "LinkedIn Hiring Post"
        elif header_prefix:
            company = f"LinkedIn ({header_prefix.group(1).strip()})"
        else:
            company = "LinkedIn Hiring Post"

    # Best-effort location extraction if not explicitly provided
    location = (req.location or "").strip() or None
    if not location:
        loc_match = re.search(r"\bLocation\s*[:\-]\s*([^\n.]{2,80})", text, flags=re.IGNORECASE)
        if loc_match:
            location = loc_match.group(1).strip(" .")
        else:
            for city in ("Bengaluru", "Bangalore", "Chennai", "Hyderabad", "Pune", "Remote", "Egypt", "New York City, NY", "New York", "USA"):
                if re.search(rf"\b{re.escape(city)}\b", text, flags=re.IGNORECASE):
                    location = city
                    break

    job_input = JobOpportunityInput(
        company=company,
        job_title=designation,
        job_description=text or f"LinkedIn post: {raw_url}",
        job_location=location,
        experience_text=text or None,
        job_source="LinkedIn Post",
        source_url=raw_url,
        posted_at=req.posted_at or datetime.now(timezone.utc),
    )
    return LinkedInExtractedMetadata(job_input=job_input, published_hr_email=published_email)
