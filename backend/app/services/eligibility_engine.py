"""Deterministic pre-AI job eligibility engine (cannot be overridden by Gemini)."""

import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Set, Tuple

from app.models.job import EligibilityDecision, EligibilityResult, JobOpportunityInput
from app.models.profile import CandidateProfile, DEFAULT_PROFILE
from app.services.fingerprint import compute_job_fingerprint

_EXCLUDED_TITLE_PATTERNS = [
    r"\bjava\b",
    r"\bpython\b",
    r"\bphp\b",
    r"\bnode\.?js\b",
    r"\bandroid\b",
    r"\bios\s+developer\b",
    r"\breact\s+developer\b",
    r"\bangular\s+developer\b",
    r"\bfrontend\s+developer\b",
    r"\bfront-end\s+developer\b",
    r"\bcloud\b",
    r"\bdevops\b",
    r"\bsre\b",
    r"\bsite\s+reliability\b",
    r"\baws\b",
    r"\bazure\s+(?:developer|engineer|architect|administrator|admin|devops)\b",
    r"\bgcp\b",
    r"\bplatform\s+engineer\b",
    r"\binfrastructure\b",
    r"\bdata\s+(?:engineer|scientist|analyst)\b",
    r"\bmachine\s+learning\b",
    r"\bml\s+engineer\b",
    r"\bqa\b",
    r"\btest\s+engineer\b",
    r"\bautomation\s+tester\b",
]

_DOTNET_PATTERNS = [
    r"\.net\b",
    r"\bdotnet\b",
    r"\bc#",
    r"\basp\.net\b",
    r"\bmaui\b",
]

_MOBILE_TITLE_PATTERNS = [
    r"\bmobile\s+app(?:lication)?\s+(?:developer|engineer)\b",
    r"\bmobile\s+(?:developer|engineer)\b",
    r"\bcross[- ]platform\s+mobile\b",
    r"\bxamarin\b",
    r"\b\.net\s+maui\b",
    r"\bmaui\b",
]

_GENERIC_DEV_TITLE_PATTERNS = [
    r"\bsoftware\s+(?:engineer|developer)\b",
    r"\bfull[- ]?stack\s+developer\b",
    r"\bapplication\s+developer\b",
    r"\bbackend\s+(?:engineer|developer)\b",
    r"\bprogrammer\b",
    r"\bassociate\s+(?:engineer|developer)\b",
]

_FOREIGN_VISA_BLOCKER_PATTERNS = [
    r"\bonly\s+locals?\b",
    r"\blocals?\s+only\b",
    r"\bno\s+(?:visa\s+)?sponsorship\b",
    r"\bwithout\s+sponsorship\b",
    r"\bc2c\b",
    r"\bw2\b",
    r"\bgreen\s+card\b",
    r"\bus\s+citizen\b",
    r"\bwork\s+authorization\s+required\b",
    r"\bmust\s+be\s+authorized\s+to\s+work\b",
]

_NON_ENGLISH_STOPWORDS = {
    # German
    "und", "für", "mit", "bei", "der", "die", "das", "ein", "eine", "einen", "einem",
    "einer", "ist", "sind", "wir", "sie", "ihr", "ihre", "unser", "unsere", "unseren",
    "über", "auf", "von", "zu", "zum", "zur", "als", "auch", "nicht", "oder", "sowie",
    "durch", "nach", "aus", "im", "am", "an", "um", "werden", "wird", "haben", "hat",
    "kann", "können", "aufgaben", "profil", "anforderungen", "bewerbung", "kenntnisse",
    "erfahrung", "entwicklung", "zusammenarbeit", "verantwortung", "arbeitsweise",
    # French / Spanish / Dutch common words
    "avec", "pour", "dans", "nous", "vous", "sont", "une", "des", "les", "est",
    "para", "con", "una", "los", "las", "por", "como", "sobre", "requisitos",
    "met", "voor", "een", "van", "het", "zijn", "wij", "ervaring",
}


def _is_non_english(text: str) -> bool:
    """Return True if the text appears to be written in a non-English language (e.g. German)."""
    words = re.findall(r"[a-zäöüßéèêàáíóúñ]+", text.lower())
    if len(words) < 12:
        return False
    hits = sum(1 for w in words if w in _NON_ENGLISH_STOPWORDS)
    return hits >= 4 and (hits / len(words)) >= 0.05


def _extract_experience_range(job: JobOpportunityInput) -> Tuple[Optional[float], Optional[float]]:
    if job.min_experience_years is not None or job.max_experience_years is not None:
        return job.min_experience_years, job.max_experience_years

    text = f"{job.experience_text or ''} {job.job_description}".lower()
    range_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)", text)
    if range_match:
        return float(range_match.group(1)), float(range_match.group(2))

    single_match = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)", text)
    if single_match:
        val = float(single_match.group(1))
        return val, val

    return None, None


def evaluate_eligibility(
    job: JobOpportunityInput,
    profile: CandidateProfile = DEFAULT_PROFILE,
    seen_fingerprints: Optional[Set[str]] = None,
    now: Optional[datetime] = None,
) -> EligibilityResult:
    """Apply strict deterministic rules before any AI call."""
    reasons = []
    flags = []
    fp = compute_job_fingerprint(job.company, job.job_title, job.source_url)
    current_time = now or datetime.now(timezone.utc)

    # 1. Duplicate check
    if seen_fingerprints and fp in seen_fingerprints:
        return EligibilityResult(
            decision=EligibilityDecision.REJECT,
            reasons=["Duplicate job fingerprint detected."],
            fingerprint=fp,
        )

    # 2. Closed listing check
    if job.is_closed:
        return EligibilityResult(
            decision=EligibilityDecision.REJECT,
            reasons=["Job listing is closed."],
            fingerprint=fp,
        )

    # 3. 24-hour freshness check
    if job.posted_at is not None:
        posted = job.posted_at if job.posted_at.tzinfo else job.posted_at.replace(tzinfo=timezone.utc)
        if current_time - posted > timedelta(hours=24):
            return EligibilityResult(
                decision=EligibilityDecision.REJECT,
                reasons=["Job posted more than 24 hours ago (excluded from new discovery)."],
                fingerprint=fp,
            )

    title_lower = job.job_title.lower()
    jd_lower = job.job_description.lower()

    # 4. Explicit role exclusion (Java, Python, PHP, Node.js, Android, generic frontend)
    for pattern in _EXCLUDED_TITLE_PATTERNS:
        if re.search(pattern, title_lower):
            return EligibilityResult(
                decision=EligibilityDecision.REJECT,
                reasons=[f"Explicitly excluded role matched in title: {job.job_title}"],
                fingerprint=fp,
            )

    # 5. Must be a .NET or Mobile App Development role
    has_dotnet_title = any(re.search(p, title_lower) for p in _DOTNET_PATTERNS)
    has_mobile_title = any(re.search(p, title_lower) for p in _MOBILE_TITLE_PATTERNS)
    has_generic_title = any(re.search(p, title_lower) for p in _GENERIC_DEV_TITLE_PATTERNS)
    has_dotnet_jd = any(re.search(p, jd_lower) for p in _DOTNET_PATTERNS)
    if not (has_dotnet_title or has_mobile_title or (has_generic_title and has_dotnet_jd)):
        return EligibilityResult(
            decision=EligibilityDecision.REJECT,
            reasons=["Job is not a .NET or Mobile App Development role."],
            fingerprint=fp,
        )

    # 5b. Foreign visa / local-only blocker check (candidate holds passport only, no existing work visa)
    if not profile.has_work_visa:
        for pattern in _FOREIGN_VISA_BLOCKER_PATTERNS:
            if re.search(pattern, jd_lower) or re.search(pattern, title_lower):
                return EligibilityResult(
                    decision=EligibilityDecision.REJECT,
                    reasons=[f"Requires local residency or existing work authorization ({pattern}); candidate holds passport only."],
                    fingerprint=fp,
                )

    # 6. Experience compatibility (candidate has 2.0 years)
    min_exp, max_exp = _extract_experience_range(job)
    if min_exp is None and max_exp is None:
        flags.append("Missing experience requirement; flagged for manual review.")
    else:
        low = min_exp if min_exp is not None else max_exp
        high = max_exp if max_exp is not None else min_exp

        if low >= 5.0:
            return EligibilityResult(
                decision=EligibilityDecision.REJECT,
                reasons=[f"Requires {low}+ years; automatically rejected (candidate has {profile.total_experience_years} years)."],
                fingerprint=fp,
            )
        if 3.0 <= low < 5.0:
            if job.explicit_two_year_flexibility:
                flags.append("3-4 year role explicitly accepts 2 years; flagged for review.")
            else:
                return EligibilityResult(
                    decision=EligibilityDecision.REJECT,
                    reasons=[f"Requires {low} years; rejected by default (candidate has {profile.total_experience_years} years)."],
                    fingerprint=fp,
                )
        elif low > 2.0 or (low == 2.0 and high is not None and high >= 3.0):
            flags.append(f"Experience range ({low}-{high} yrs) requires review for 2-year flexibility.")
        else:
            reasons.append(f"Experience compatible ({low}-{high} yrs).")

    # 7. Incomplete job description check
    if len(job.job_description.strip()) < 40:
        flags.append("Job description is incomplete or too short; flagged for manual review.")

    if flags:
        return EligibilityResult(
            decision=EligibilityDecision.REVIEW,
            reasons=reasons + flags,
            flags=flags,
            fingerprint=fp,
        )

    reasons.append("Passed all deterministic .NET and experience eligibility rules.")
    return EligibilityResult(
        decision=EligibilityDecision.ACCEPT,
        reasons=reasons,
        fingerprint=fp,
    )
