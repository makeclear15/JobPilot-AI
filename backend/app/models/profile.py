"""Source-of-truth professional profile and targeting configuration."""

from typing import Any, Dict, List
from pydantic import BaseModel, Field


class ProjectExperience(BaseModel):
    name: str
    period: str
    technologies: List[str]
    responsibilities: List[str]


class CandidateProfile(BaseModel):
    full_name: str = "Dinesh Palani"
    email: str = "dinesh15831@gmail.com"
    phone: str = "7806816137"
    linkedin_url: str = "https://www.linkedin.com/in/dineshpalani-dev/"
    portfolio_url: str = "https://dineshpalaniportfolio.lovable.app/"
    github_url: str = "https://github.com/makeclear15"
    total_experience_years: float = 2.0
    previous_employer: str = "AVASOFT"
    designation: str = "Software Engineer"
    employment_period: str = "September 2024 - September 2026"
    currently_employed: bool = False
    immediate_joining: bool = True
    notice_period_days: int = 0

    core_skills: List[str] = Field(
        default_factory=lambda: [
            "C#",
            ".NET",
            ".NET MAUI",
            "ASP.NET Core",
            "ASP.NET Web API",
            "REST APIs",
            "SQL Server",
            "Angular",
            "Entity Framework",
            "JavaScript",
            "Azure DevOps",
            "Git",
            "Jira",
            "Postman",
        ]
    )

    target_roles: List[str] = Field(
        default_factory=lambda: [
            ".NET Developer",
            "C# Developer",
            "ASP.NET Core Developer",
            "ASP.NET Web API Developer",
            ".NET MAUI Developer",
            ".NET MAUI Mobile Developer",
            "Mobile App Developer",
            "Mobile Application Developer",
            "Cross-Platform Mobile Developer",
            ".NET Full Stack Developer",
            "Software Engineer - .NET",
            "Software Developer - .NET",
        ]
    )

    excluded_roles: List[str] = Field(
        default_factory=lambda: [
            "Cloud Developer",
            "Cloud Engineer",
            "DevOps Engineer",
            "Site Reliability Engineer",
            "Java Developer",
            "Java Backend Developer",
            "Python Developer",
            "PHP Developer",
            "Node.js Developer",
            "Android Developer",
        ]
    )

    preferred_locations: List[str] = Field(
        default_factory=lambda: ["Bangalore", "Bengaluru", "Remote", "Chennai"]
    )
    open_to_relocation: bool = True
    open_to_foreign_jobs: bool = True
    has_valid_passport: bool = True
    has_work_visa: bool = False
    salary_min_lpa: float = 10.0
    salary_max_lpa: float = 16.0

    projects: List[ProjectExperience] = Field(
        default_factory=lambda: [
            ProjectExperience(
                name="Acima Lease-to-Own Platform",
                period="June 2025 - August 2026",
                technologies=[
                    "C#",
                    ".NET MAUI",
                    "ASP.NET",
                    "JavaScript",
                    "SQL Server",
                    "Entity Framework",
                ],
                responsibilities=[
                    "Application development",
                    "Backend development",
                    "API integration",
                    "Database operations",
                    "Testing and support",
                ],
            ),
            ProjectExperience(
                name="Ward Logistics & Transport",
                period="September 2024 - May 2025",
                technologies=["C#", "ASP.NET", "Angular", "UWP", "SQL Server"],
                responsibilities=[
                    "Application development",
                    "Database operations",
                    "Stored procedures",
                ],
            ),
        ]
    )


DEFAULT_PROFILE = CandidateProfile()


def get_active_profile() -> CandidateProfile:
    """Return the live in-memory candidate profile."""
    return DEFAULT_PROFILE


def apply_profile_updates(profile_data: Dict[str, Any]) -> CandidateProfile:
    """Validate and apply profile updates in-place to the live DEFAULT_PROFILE."""
    merged = {**DEFAULT_PROFILE.model_dump(), **profile_data}
    updated = CandidateProfile.model_validate(merged)
    for field_name in CandidateProfile.model_fields:
        setattr(DEFAULT_PROFILE, field_name, getattr(updated, field_name))
    return DEFAULT_PROFILE
