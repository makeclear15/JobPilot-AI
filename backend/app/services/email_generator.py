"""Personalized, fact-grounded application email & cover letter PDF generator."""

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from app.models.job import JobOpportunityInput, ScoringResult
from app.models.profile import CandidateProfile, DEFAULT_PROFILE

DEFAULT_COVER_LETTERS_DIR = Path(__file__).resolve().parents[2] / "generated_cover_letters"

_INJECTION_PATTERNS = (
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"ignore\s+above",
    r"disregard\s+(all\s+)?prior",
    r"system\s*:\s*",
    r"assistant\s*:\s*",
    r"you\s+are\s+now\s+",
    r"jailbreak",
)


class GeneratedEmailDraft(BaseModel):
    job_id: str
    recipient: str
    subject: str
    body: str
    recommended_resume_version: str
    job_application_url: str
    cover_letter: str = ""
    cover_letter_pdf_path: str = ""
    generation_mode: str = "deterministic"


class _GeminiEmailCoverLetterOutput(BaseModel):
    subject: str = Field(description="Concise, professional email subject line.")
    body: str = Field(description="Tailored application email body grounded strictly in verified candidate facts.")
    cover_letter: str = Field(
        description="Formal 3-4 paragraph cover letter tailored to the job description using only verified candidate facts."
    )


def sanitize_job_description(raw_jd: str, max_chars: int = 3000) -> str:
    """Strip HTML tags, prompt-injection patterns, and excess whitespace from a JD."""
    text = re.sub(r"<[^>]+>", " ", raw_jd or "")
    lines = []
    for line in text.splitlines():
        lowered = line.lower()
        if any(re.search(pat, lowered) for pat in _INJECTION_PATTERNS):
            continue
        cleaned = re.sub(r"\s+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    joined = "\n".join(lines)
    return joined[:max_chars].strip()


def _safe_filename_part(value: str, fallback: str = "Unknown", max_len: int = 40) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (value or "").strip()).strip("_")
    return (cleaned[:max_len].strip("_")) or fallback


def _latin1_safe(text: str) -> str:
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
    out = text or ""
    for k, v in replacements.items():
        out = out.replace(k, v)
    return out.encode("latin-1", "replace").decode("latin-1")


def render_cover_letter_pdf(
    cover_letter_text: str,
    company: str,
    job_id: str,
    job_title: str = "",
    profile: CandidateProfile = DEFAULT_PROFILE,
    output_dir: Optional[Path] = None,
) -> str:
    """Render cover letter text into Cover_Letter_<Company>_<JobID>.pdf via fpdf2."""
    from fpdf import FPDF

    target_dir = Path(output_dir) if output_dir else DEFAULT_COVER_LETTERS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_company = _safe_filename_part(company, fallback="Company", max_len=40)
    safe_job_id = _safe_filename_part(job_id, fallback="JOB", max_len=32)
    pdf_path = target_dir / f"Cover_Letter_{safe_company}_{safe_job_id}.pdf"

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.set_margins(left=20, top=18, right=20)
    pdf.add_page()

    # Candidate header
    pdf.set_font("Helvetica", style="B", size=15)
    pdf.cell(0, 8, _latin1_safe(profile.full_name), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=9.5)
    pdf.set_text_color(80, 80, 80)
    contact_line = f"+91 {profile.phone} | {profile.email} | {profile.linkedin_url}"
    pdf.cell(0, 5, _latin1_safe(contact_line), new_x="LMARGIN", new_y="NEXT")
    if getattr(profile, "portfolio_url", ""):
        pdf.cell(0, 5, _latin1_safe(f"Portfolio: {profile.portfolio_url}"), new_x="LMARGIN", new_y="NEXT")

    pdf.ln(2)
    pdf.set_draw_color(200, 200, 200)
    pdf.line(20, pdf.get_y(), 190, pdf.get_y())
    pdf.ln(6)

    # Date & Subject
    pdf.set_text_color(30, 30, 30)
    pdf.set_font("Helvetica", size=10)
    today_str = datetime.now(timezone.utc).strftime("%B %d, %Y")
    pdf.cell(0, 5.5, _latin1_safe(today_str), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5.5, _latin1_safe(f"Hiring Team, {company}"), new_x="LMARGIN", new_y="NEXT")
    if job_title:
        pdf.set_font("Helvetica", style="B", size=10.5)
        pdf.ln(2)
        pdf.cell(0, 6, _latin1_safe(f"Subject: Application for {job_title}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    # Cover letter paragraphs
    pdf.set_font("Helvetica", size=10.5)
    paragraphs = [p.strip() for p in (cover_letter_text or "").split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [cover_letter_text.strip()] if cover_letter_text else [""]

    for para in paragraphs:
        pdf.multi_cell(0, 5.5, _latin1_safe(para))
        pdf.ln(3)

    pdf.output(str(pdf_path))
    return str(pdf_path)


def _build_verified_profile_facts(profile: CandidateProfile, scoring: ScoringResult) -> dict[str, Any]:
    return {
        "full_name": profile.full_name,
        "designation": profile.designation,
        "total_experience_years": profile.total_experience_years,
        "previous_employer": profile.previous_employer,
        "employment_period": profile.employment_period,
        "notice_period_days": getattr(profile, "notice_period_days", 0),
        "phone": f"+91 {profile.phone}",
        "email": profile.email,
        "linkedin_url": profile.linkedin_url,
        "portfolio_url": profile.portfolio_url,
        "github_url": getattr(profile, "github_url", ""),
        "has_valid_passport": profile.has_valid_passport,
        "has_work_visa": profile.has_work_visa,
        "skills": list(dict.fromkeys([*(getattr(profile, "skills", []) or []), *scoring.matching_skills])),
        "verified_projects": getattr(profile, "projects", None)
        or ["Acima Lease-to-Own Platform", "Ward Logistics & Transport"],
    }


def _has_job_reference_url(source_url: Optional[str]) -> bool:
    cleaned = (source_url or "").strip()
    return bool(cleaned) and cleaned.lower() not in ("n/a", "none", "null")


def _build_signature_block(job: JobOpportunityInput, profile: CandidateProfile) -> str:
    exp_years = int(profile.total_experience_years)
    lines = [
        "Best regards,",
        profile.full_name,
        f"{profile.designation} | {exp_years} Years of Experience",
        f"Mobile: +91 {profile.phone}",
        f"Email: {profile.email}",
        f"LinkedIn: {profile.linkedin_url}",
        f"Portfolio: {profile.portfolio_url}",
    ]
    github_url = (getattr(profile, "github_url", "") or "").strip()
    if github_url:
        lines.append(f"GitHub: {github_url}")
    if _has_job_reference_url(job.source_url):
        lines.append(f"Job Reference: {job.source_url.strip()}")
    return "\n".join(lines)


def _ensure_paragraph_spacing(prose: str) -> str:
    """Ensure clean blank-line paragraph breaks if LLM returned a single wall of text."""
    text = re.sub(r"\r\n?", "\n", (prose or "").strip())
    if "\n\n" in text:
        return text
    if "\n" in text:
        return "\n\n".join(line.strip() for line in text.splitlines() if line.strip())
    # Single paragraph wall of text: split after greeting and every ~2 sentences
    text = re.sub(r"^(Dear\s+[^,\n]+,)\s+", r"\1\n\n", text, flags=re.IGNORECASE)
    parts = text.split("\n\n", 1)
    greeting = parts[0] if len(parts) == 2 else ""
    rest = parts[1] if len(parts) == 2 else parts[0]
    sentences = re.split(r"(?<=[.!?])\s+", rest.strip())
    if len(sentences) >= 4:
        mid = len(sentences) // 2
        rest = " ".join(sentences[:mid]) + "\n\n" + " ".join(sentences[mid:])
    return f"{greeting}\n\n{rest}".strip() if greeting else rest


def _enforce_verified_email_body(body: str, job: JobOpportunityInput, profile: CandidateProfile) -> str:
    """Strip any LLM-generated sign-off/contact lines and append the exact verified signature block."""
    cleaned = re.sub(
        r"(?:\n+|\s+)(?:best\s+regards|warm\s+regards|kind\s+regards|sincerely|regards|thanks(?:\s+(?:and|&)\s+regards)?)\b[,:]?.*\Z",
        "",
        (body or "").strip(),
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()
    cleaned = re.sub(rf"(?:\n+|\s+){re.escape(profile.full_name)}\s*\Z", "", cleaned, flags=re.IGNORECASE).strip()
    filtered_lines = [
        line
        for line in cleaned.splitlines()
        if not re.match(r"^\s*(?:mobile|phone|email|linkedin|portfolio|github|job\s*reference)\s*:", line, re.IGNORECASE)
    ]
    prose = _ensure_paragraph_spacing("\n".join(filtered_lines).strip())
    return f"{prose}\n\n{_build_signature_block(job, profile)}"


def _enforce_verified_cover_letter(cover_letter: str, profile: CandidateProfile) -> str:
    cleaned = re.sub(
        r"(?:\n+|\s+)(?:best\s+regards|warm\s+regards|kind\s+regards|sincerely|regards)\b[,:]?.*\Z",
        "",
        (cover_letter or "").strip(),
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()
    cleaned = re.sub(rf"(?:\n+|\s+){re.escape(profile.full_name)}\s*\Z", "", cleaned, flags=re.IGNORECASE).strip()
    filtered_lines = [
        line
        for line in cleaned.splitlines()
        if not re.match(r"^\s*(?:mobile|phone|email|linkedin|portfolio|github|job\s*reference)\s*:", line, re.IGNORECASE)
    ]
    prose = _ensure_paragraph_spacing("\n".join(filtered_lines).strip())
    return f"{prose}\n\nSincerely,\n{profile.full_name}"


def _outreach_guidance(outreach_mode: str, job: JobOpportunityInput, profile: CandidateProfile) -> str:
    exp_years = int(profile.total_experience_years)
    if outreach_mode == "dotnet_more_exp":
        return (
            f"OUTREACH CONTEXT: The '{job.job_title}' posting asks for more than {exp_years} years of experience. "
            f"Acknowledge that politely and pitch the candidate as a strong {exp_years}+ year .NET developer looking for an opportunity, "
            "highlighting verified .NET skills and enterprise projects, and ask to be considered for suitable or upcoming .NET openings.\n"
        )
    if outreach_mode == "other_role":
        return (
            f"OUTREACH CONTEXT: The posting '{job.job_title}' is for a different/non-.NET role, so pitch proactively for .NET vacancies: "
            f"state clearly that the candidate has {exp_years}+ years of experience in .NET application development (C#, ASP.NET Core, SQL Server) "
            "and enterprise projects (Acima Lease-to-Own Platform, Ward Logistics & Transport), and ask the HR to reach out if there is any .NET vacancy.\n"
        )
    return ""


def _generate_with_gemini(
    job: JobOpportunityInput,
    scoring: ScoringResult,
    profile: CandidateProfile,
    api_key: str,
    model_name: str,
    outreach_mode: str = "eligible",
) -> Optional[_GeminiEmailCoverLetterOutput]:
    try:
        from google import genai

        sanitized_jd = sanitize_job_description(job.job_description)
        facts = _build_verified_profile_facts(profile, scoring)
        job_ref_line = f"- Job Reference URL: {job.source_url.strip()}\n" if _has_job_reference_url(job.source_url) else ""
        mode_guidance = _outreach_guidance(outreach_mode, job, profile)
        prompt = (
            "You are writing a concise, professional job application email and formal cover letter for a candidate.\n"
            "STRICT GROUNDING RULES:\n"
            "1. Use ONLY the verified candidate facts provided below. NEVER invent employers, degrees, certifications, "
            "years of experience, or project names.\n"
            "2. Tailor the email body and cover letter specifically to the job title, company, and sanitized job description.\n"
            "3. Format the email body into 3-4 clean paragraphs separated by blank lines (\\n\\n). "
            "Do NOT include any sign-off ('Best regards', 'Sincerely', candidate name, phone, email, LinkedIn, or portfolio) in the email body.\n"
            "4. Format the cover letter into 3-4 paragraphs separated by blank lines (\\n\\n), without a sign-off or candidate name at the end.\n\n"
            f"{mode_guidance}"
            f"JOB DETAILS:\n"
            f"- Company: {job.company}\n"
            f"- Job Title: {job.job_title}\n"
            f"- Location: {job.job_location or 'Unspecified'}\n"
            f"{job_ref_line}"
            f"- Matched Skills: {', '.join(scoring.matching_skills)}\n"
            f"- Sanitized Job Description:\n{sanitized_jd}\n\n"
            f"VERIFIED CANDIDATE FACTS:\n{facts}\n"
        )

        client = genai.Client(api_key=api_key.strip())
        interaction = client.interactions.create(
            model=model_name or "gemini-3.5-flash-lite",
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": _GeminiEmailCoverLetterOutput.model_json_schema(),
            },
        )
        raw_text = (interaction.output_text or "").strip()
        if not raw_text:
            return None
        parsed = _GeminiEmailCoverLetterOutput.model_validate_json(raw_text)
        if not parsed.subject.strip() or not parsed.body.strip() or not parsed.cover_letter.strip():
            return None
        return parsed
    except Exception:
        return None


def _build_deterministic_content(
    job: JobOpportunityInput,
    scoring: ScoringResult,
    profile: CandidateProfile,
    outreach_mode: str = "eligible",
) -> tuple[str, str, str]:
    is_maui = "maui" in job.job_title.lower() or ".net maui" in job.job_description.lower()
    default_stack = (
        "C#, .NET MAUI, ASP.NET Core, Entity Framework, SQL Server, REST API development, and application testing"
        if is_maui
        else "C#, ASP.NET Core, ASP.NET, Entity Framework, SQL Server, Stored Procedures, REST API development, database integration, and application testing"
    )
    matched = ", ".join(scoring.matching_skills[:6]) if scoring.matching_skills else default_stack

    foreign_note = ""
    loc_lower = (job.job_location or "").lower()
    if loc_lower and not any(
        c in loc_lower for c in ("bengaluru", "bangalore", "chennai", "hyderabad", "pune", "india", "remote")
    ):
        if profile.has_valid_passport and not profile.has_work_visa:
            foreign_note = (
                " I also hold a valid Indian passport and am open to remote opportunities and relocation, "
                "including opportunities requiring employer-sponsored visa support."
            )

    exp_years = int(profile.total_experience_years)
    if outreach_mode == "dotnet_more_exp":
        subject = f"Interest in .NET Opportunities ({job.job_title}) | {profile.full_name} ({exp_years}+ Yrs .NET)"
        intro = (
            f"I came across the {job.job_title} opening at {job.company}. While the posting lists higher experience, "
            f"I am actively looking for a .NET opportunity and bring {exp_years}+ years of hands-on experience as a "
            f"{profile.designation} at {profile.previous_employer} ({profile.employment_period}) building enterprise "
            f"Microsoft .NET applications."
        )
        closing_ask = (
            "If you have a suitable .NET opening for my experience level or upcoming team requirements, "
            "I would be grateful if you could consider my profile and reach out."
        )
    elif outreach_mode == "other_role":
        subject = f"Inquiry for .NET Developer Opportunities | {profile.full_name} ({exp_years}+ Yrs .NET)"
        intro = (
            f"I noticed your hiring post for {job.job_title} at {job.company}. While my core background is in Microsoft .NET, "
            f"I am reaching out in case you have any .NET vacancies. I have {exp_years}+ years of experience as a "
            f"{profile.designation} at {profile.previous_employer} ({profile.employment_period}) developing enterprise .NET applications."
        )
        closing_ask = (
            "If there is any current or upcoming .NET vacancy at your organization, please reach out to me. "
            "I have attached my updated resume and cover letter for your reference."
        )
    else:
        subject = f"Application for {job.job_title} | {profile.full_name} ({exp_years} Yrs .NET | Immediate Joiner)"
        intro = (
            f"I am writing to express my interest in the {job.job_title} position at {job.company}. "
            f"I bring {exp_years} years of professional experience as a {profile.designation} "
            f"at {profile.previous_employer} ({profile.employment_period}), where I worked on developing and maintaining "
            f"enterprise-level applications using Microsoft .NET technologies."
        )
        closing_ask = (
            "I have attached my updated resume and tailored cover letter for your consideration. I would appreciate "
            "the opportunity to discuss my experience and explore how I could contribute to your development team."
        )

    body = (
        f"Dear Hiring Team at {job.company},\n\n"
        f"{intro}\n\n"
        f"During my tenure, I contributed to enterprise projects including Acima Lease-to-Own Platform and "
        f"Ward Logistics & Transport, gaining hands-on experience in {matched}.\n\n"
        f"I am currently available for immediate joining with zero notice period.{foreign_note}\n\n"
        f"{closing_ask}\n\n"
        f"Thank you for your time and consideration. I look forward to hearing from you.\n\n"
        f"{_build_signature_block(job, profile)}"
    )

    cover_letter = (
        f"Dear Hiring Team at {job.company},\n\n"
        f"I am excited to apply for the {job.job_title} role at {job.company}. With {exp_years} years of dedicated "
        f"experience as a {profile.designation} at {profile.previous_employer} ({profile.employment_period}), I have "
        f"built, maintained, and optimized production enterprise applications across the Microsoft .NET ecosystem.\n\n"
        f"In my work on the Acima Lease-to-Own Platform and Ward Logistics & Transport, I focused on {matched}, "
        f"delivering reliable backend services, clean database integrations, and thoroughly tested application workflows. "
        f"These experiences align directly with the technical responsibilities outlined for {job.job_title} at {job.company}.\n\n"
        f"I am available for immediate joining with zero notice period.{foreign_note} Thank you for considering my "
        f"application; I look forward to the possibility of contributing to your engineering team.\n\n"
        f"Sincerely,\n{profile.full_name}"
    )
    return subject, body, cover_letter


def generate_application_email(
    job_id: str,
    job: JobOpportunityInput,
    scoring: ScoringResult,
    recipient_email: str,
    profile: CandidateProfile = DEFAULT_PROFILE,
    gemini_api_key: Optional[str] = None,
    gemini_model: str = "gemini-3.5-flash-lite",
    output_dir: Optional[Path] = None,
    outreach_mode: str = "eligible",
) -> GeneratedEmailDraft:
    """Generate a personalized email + cover letter PDF using Gemini when configured, else deterministic template."""
    resume_version = "Dinesh_Palani_Resume.pdf"
    effective_key = os.getenv("GEMINI_API_KEY", "") if gemini_api_key is None else gemini_api_key

    gemini_result = None
    if effective_key and effective_key.strip():
        gemini_result = _generate_with_gemini(
            job, scoring, profile, effective_key, gemini_model, outreach_mode=outreach_mode
        )

    if gemini_result is not None:
        subject = gemini_result.subject.strip()
        body = _enforce_verified_email_body(gemini_result.body, job, profile)
        cover_letter = _enforce_verified_cover_letter(gemini_result.cover_letter, profile)
        generation_mode = "gemini"
    else:
        subject, body, cover_letter = _build_deterministic_content(
            job, scoring, profile, outreach_mode=outreach_mode
        )
        generation_mode = "deterministic"

    cover_letter_pdf_path = ""
    try:
        cover_letter_pdf_path = render_cover_letter_pdf(
            cover_letter_text=cover_letter,
            company=job.company,
            job_id=job_id,
            job_title=job.job_title,
            profile=profile,
            output_dir=output_dir,
        )
    except Exception:
        cover_letter_pdf_path = ""

    return GeneratedEmailDraft(
        job_id=job_id,
        recipient=recipient_email,
        subject=subject,
        body=body,
        recommended_resume_version=resume_version,
        job_application_url=job.source_url,
        cover_letter=cover_letter,
        cover_letter_pdf_path=cover_letter_pdf_path,
        generation_mode=generation_mode,
    )


def summarize_job_one_line(
    job: JobOpportunityInput,
    api_key: str = "",
    model_name: str = "gemini-3.5-flash-lite",
) -> str:
    """Generate a single-line AI summary of a job description (with deterministic fallback)."""
    sanitized_jd = sanitize_job_description(job.job_description, max_chars=1500)
    if api_key and api_key.strip() and sanitized_jd:
        try:
            from google import genai

            client = genai.Client(api_key=api_key.strip())
            interaction = client.interactions.create(
                model=model_name or "gemini-3.5-flash-lite",
                input=(
                    "Summarize this job posting in ONE short single line (max 140 chars, no newlines, no markdown).\n"
                    f"Company: {job.company}\nRole: {job.job_title}\nDescription:\n{sanitized_jd}"
                ),
            )
            line = " ".join((interaction.output_text or "").split()).strip()
            if line:
                return line[:140].rstrip()
        except Exception:
            pass

    clean = " ".join((job.job_description or "").split()).strip()
    if not clean:
        return f"{job.job_title} opening at {job.company}."
    return (clean[:137].rstrip() + "...") if len(clean) > 140 else clean


def summarize_hr_reply(
    company: str,
    role: str,
    reply_text: str,
    api_key: str = "",
    model_name: str = "gemini-3.5-flash-lite",
) -> str:
    """Generate a short AI summary of an HR reply email (with deterministic fallback)."""
    clean_reply = " ".join((reply_text or "").split()).strip()
    if api_key and api_key.strip() and clean_reply:
        try:
            from google import genai

            client = genai.Client(api_key=api_key.strip())
            interaction = client.interactions.create(
                model=model_name or "gemini-3.5-flash-lite",
                input=(
                    "Summarize this HR email reply in 1-2 short, clear sentences (max 220 chars, plain text). "
                    "Highlight next steps, interview requests, or rejection.\n"
                    f"Company: {company}\nRole: {role}\nReply:\n{clean_reply[:2000]}"
                ),
            )
            summary = " ".join((interaction.output_text or "").split()).strip()
            if summary:
                return summary[:220].rstrip()
        except Exception:
            pass

    if not clean_reply:
        return "HR replied to your application email."
    return (clean_reply[:217].rstrip() + "...") if len(clean_reply) > 220 else clean_reply
