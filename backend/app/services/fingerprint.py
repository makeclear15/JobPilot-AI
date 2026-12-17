"""Normalized job fingerprinting and multi-portal duplicate merging."""

import hashlib
import re
from typing import Dict, List
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.models.job import JobOpportunityInput

_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "source"}


def _normalize_text(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def canonicalize_url(url: str) -> str:
    """Strip tracking query parameters and trailing slashes for stable matching."""
    parsed = urlparse(url.strip())
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query)
        if k.lower() not in _TRACKING_PARAMS
    ]
    clean_path = parsed.path.rstrip("/")
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            clean_path,
            "",
            urlencode(sorted(filtered_query)),
            "",
        )
    )


def compute_job_fingerprint(company: str, job_title: str, source_url: str = "") -> str:
    """Compute a deterministic fingerprint from normalized company, title, and canonical URL."""
    base = f"{_normalize_text(company)}|{_normalize_text(job_title)}|{canonicalize_url(source_url)}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def compute_cross_portal_key(company: str, job_title: str) -> str:
    """Secondary key for merging the same job posted across different portals."""
    return f"{_normalize_text(company)}|{_normalize_text(job_title)}"


def merge_portal_duplicates(jobs: List[JobOpportunityInput]) -> List[Dict]:
    """Merge identical jobs discovered across multiple portals into one opportunity."""
    merged: Dict[str, Dict] = {}
    for job in jobs:
        key = compute_cross_portal_key(job.company, job.job_title)
        fp = compute_job_fingerprint(job.company, job.job_title, job.source_url)
        if key not in merged:
            merged[key] = {
                "fingerprint": fp,
                "primary_job": job,
                "sources": [{"job_source": job.job_source, "source_url": job.source_url}],
            }
        else:
            existing_urls = {s["source_url"] for s in merged[key]["sources"]}
            if job.source_url not in existing_urls:
                merged[key]["sources"].append(
                    {"job_source": job.job_source, "source_url": job.source_url}
                )
    return list(merged.values())
