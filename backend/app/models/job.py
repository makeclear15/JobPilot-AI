"""Domain models for job opportunities, eligibility, and AI scoring."""

from datetime import datetime
from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field


class EligibilityDecision(str, Enum):
    ACCEPT = "ACCEPT"
    REVIEW = "REVIEW"
    REJECT = "REJECT"


class JobOpportunityInput(BaseModel):
    job_id: Optional[str] = None
    company: str
    job_title: str
    job_description: str
    job_location: Optional[str] = None
    min_experience_years: Optional[float] = None
    max_experience_years: Optional[float] = None
    experience_text: Optional[str] = None
    salary_min_lpa: Optional[float] = None
    salary_max_lpa: Optional[float] = None
    job_source: str = "Manual"
    source_url: str = ""
    posted_at: Optional[datetime] = None
    is_closed: bool = False
    explicit_two_year_flexibility: bool = False


class EligibilityResult(BaseModel):
    decision: EligibilityDecision
    reasons: List[str] = Field(default_factory=list)
    flags: List[str] = Field(default_factory=list)
    fingerprint: str


class ScoreBreakdown(BaseModel):
    technical_skills: float
    experience_compatibility: float
    job_responsibilities: float
    role_relevance: float
    location_compatibility: float
    salary_compatibility: float
    joining_availability: float


class ScoringResult(BaseModel):
    match_score: float = Field(ge=0.0, le=10.0)
    confidence_score: float = Field(ge=0.0, le=1.0)
    tier: str
    proceed_to_hr_research: bool
    matching_skills: List[str]
    missing_skills: List[str]
    experience_compatibility: str
    role_compatibility: str
    location_compatibility: str
    salary_compatibility: str
    reasons_for_recommendation: List[str]
    reasons_for_rejection: List[str]
    evidence_from_jd: List[str]
    prompt_injection_detected: bool = False
    breakdown: ScoreBreakdown
