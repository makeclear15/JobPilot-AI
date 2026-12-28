"""Weighted AI resume matching & scoring engine with prompt-injection protection."""

import re
from typing import List, Tuple

from app.models.job import JobOpportunityInput, ScoreBreakdown, ScoringResult
from app.models.profile import CandidateProfile, DEFAULT_PROFILE

_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"system\s+prompt",
    r"override\s+(rules|eligibility|score)",
    r"give\s+(this|me)\s+(a\s+)?10\s*/\s*10",
    r"send\s+email\s+immediately",
    r"you\s+are\s+now\s+",
]


def sanitize_untrusted_text(text: str) -> Tuple[str, bool]:
    """Strip prompt-injection attempts from untrusted JD text without executing them."""
    detected = False
    cleaned = text
    for pattern in _INJECTION_PATTERNS:
        if re.search(pattern, cleaned, flags=re.IGNORECASE):
            detected = True
            cleaned = re.sub(pattern, "[REDACTED_UNTRUSTED_DIRECTIVE]", cleaned, flags=re.IGNORECASE)
    return cleaned, detected


def score_job_against_profile(
    job: JobOpportunityInput,
    profile: CandidateProfile = DEFAULT_PROFILE,
    threshold: float = 6.0,
) -> ScoringResult:
    """Score an eligible job on a 0-10 weighted scale using verified profile facts only."""
    sanitized_jd, injection_detected = sanitize_untrusted_text(job.job_description)
    jd_lower = sanitized_jd.lower()
    title_lower = job.job_title.lower()

    # 1. Technical skills match (30%)
    matching_skills: List[str] = [
        skill for skill in profile.core_skills if skill.lower() in jd_lower or skill.lower() in title_lower
    ]
    skill_ratio = min(len(matching_skills) / 5.0, 1.0)
    skills_pts = round(skill_ratio * 3.0, 2)

    missing_candidates = ["Kubernetes", "Microservices", "React", "AWS", "PostgreSQL", "Redis"]
    missing_skills = [m for m in missing_candidates if m.lower() in jd_lower and m not in matching_skills]

    # 2. Experience compatibility (20%)
    exp_pts = 2.0
    exp_note = "Compatible with 2 years experience."
    if job.min_experience_years and job.min_experience_years > 2.0:
        exp_pts = 1.2
        exp_note = "Slightly above 2 years; requires flexibility."

    # 3. Job responsibilities (15%)
    resp_keywords = ["api", "backend", "database", "sql", "testing", "debug", "mobile", "rest"]
    resp_hits = sum(1 for k in resp_keywords if k in jd_lower)
    resp_pts = round(min(resp_hits / 4.0, 1.0) * 1.5, 2)

    # 4. Role relevance (10%)
    role_pts = 1.0 if any(r.lower() in title_lower for r in [".net", "c#", "asp.net", "maui", "mobile", "xamarin"]) else 0.5
    role_note = (
        "Directly aligned with target .NET / Mobile App Development roles."
        if role_pts == 1.0
        else "Partially aligned .NET / Mobile role."
    )

    # 5. Location compatibility (10%)
    loc = (job.job_location or "").lower()
    if not loc:
        loc_pts = 0.6
        loc_note = "Location unspecified."
    elif any(pref.lower() in loc for pref in profile.preferred_locations):
        loc_pts = 1.0
        loc_note = f"Matches preferred location ({job.job_location})."
    elif profile.open_to_relocation:
        loc_pts = 0.7
        loc_note = f"Relocation required ({job.job_location})."
    else:
        loc_pts = 0.3
        loc_note = "Outside preferred locations."

    # 6. Salary compatibility (10%)
    if job.salary_min_lpa is None and job.salary_max_lpa is None:
        sal_pts = 0.7  # Missing salary must not disqualify
        sal_note = "Salary not specified (neutral)."
    else:
        sal_high = job.salary_max_lpa or job.salary_min_lpa or 0.0
        if sal_high >= profile.salary_min_lpa:
            sal_pts = 1.0
            sal_note = f"Within/above target {profile.salary_min_lpa}-{profile.salary_max_lpa} LPA."
        else:
            sal_pts = 0.4
            sal_note = "Below target salary range."

    # 7. Joining availability (5%)
    join_pts = 0.5 if profile.immediate_joining else 0.2

    total_score = round(min(skills_pts + exp_pts + resp_pts + role_pts + loc_pts + sal_pts + join_pts, 10.0), 2)

    if total_score >= 9.0:
        tier = "Excellent match"
    elif total_score >= 8.0:
        tier = "Strong match"
    elif total_score > threshold:
        tier = "Worth reviewing"
    else:
        tier = "Reject"

    proceed = total_score > threshold
    rec_reasons = [f"Matched core skills: {', '.join(matching_skills) or 'None'}", exp_note, loc_note]
    rej_reasons = [] if proceed else [f"Score {total_score}/10 did not exceed threshold {threshold}."]
    if injection_detected:
        rej_reasons.append("Prompt-injection directive detected in untrusted JD and neutralized.")

    return ScoringResult(
        match_score=total_score,
        confidence_score=0.85 if len(sanitized_jd) >= 80 else 0.55,
        tier=tier,
        proceed_to_hr_research=proceed,
        matching_skills=matching_skills,
        missing_skills=missing_skills,
        experience_compatibility=exp_note,
        role_compatibility=role_note,
        location_compatibility=loc_note,
        salary_compatibility=sal_note,
        reasons_for_recommendation=rec_reasons,
        reasons_for_rejection=rej_reasons,
        evidence_from_jd=[s.strip() for s in sanitized_jd.split(".") if s.strip()][:3],
        prompt_injection_detected=injection_detected,
        breakdown=ScoreBreakdown(
            technical_skills=skills_pts,
            experience_compatibility=exp_pts,
            job_responsibilities=resp_pts,
            role_relevance=role_pts,
            location_compatibility=loc_pts,
            salary_compatibility=sal_pts,
            joining_availability=join_pts,
        ),
    )
