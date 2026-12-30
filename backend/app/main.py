"""JobPilot AI FastAPI entrypoint."""

import asyncio
import hmac
import inspect
import os
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError

from app.core.config import get_settings, materialize_secret_files
from app.core.http_retry import request_with_retry
from app.core.logging import configure_logging, get_logger, log_error
from app.db.factory import StoreType, create_store
from app.models.job import EligibilityDecision, EligibilityResult, JobOpportunityInput, ScoringResult
from app.models.profile import CandidateProfile, apply_profile_updates, get_active_profile
from app.services import approval_service
from app.services.approval_service import (
    build_approval_expiry_iso,
    build_telegram_approval_card,
    handle_telegram_webhook_update,
    poll_telegram_callbacks_once,
    register_telegram_webhook,
    send_hr_reply_telegram_alert,
    send_mail_sent_telegram_alert,
)
from app.services.discovery_engine import DiscoveryRunReport, build_default_sources, run_discovery_cycle
from app.services.eligibility_engine import _is_non_english, evaluate_eligibility
from app.services.email_generator import (
    generate_application_email,
    summarize_hr_reply,
    summarize_job_one_line,
)
from app.services.fingerprint import compute_cross_portal_key
from app.services.gemini_matcher import evaluate_with_gemini_and_retry, translate_job_to_english
from app.services.gmail_service import (
    GmailAuthError,
    check_gmail_auth_status,
    fetch_hr_replies,
    send_approved_email,
    send_gmail_message,
)
from app.services.hr_research import HRContactResult, research_hr_contact
from app.services.linkedin_intake import LinkedInPostIntakeRequest, extract_from_linkedin_post
from app.services.sheets_tracker import GoogleSheetsTracker
from app.services.firecrawl_client import FirecrawlClient, FirecrawlQuotaExceeded, is_scrapable_url
from app.services.hunter_client import HunterClient
from app.services.snov_client import SnovClient
from app.services.quiz_bot import (
    get_due_batch_keys,
    handle_quiz_webhook_update,
    register_quiz_webhook,
    run_quiz_batch,
)

settings = get_settings()
configure_logging(settings.app_env, settings.log_level)
logger = get_logger("main")
materialize_secret_files(settings)
store: StoreType = create_store(settings.database_url)

# Hydrate live in-memory profile from SQLite/Postgres if previously saved
_persisted_profile = store.load_profile()
if _persisted_profile:
    try:
        apply_profile_updates(_persisted_profile)
    except Exception as exc:
        log_error(logger, "hydrate_profile", exc, warn_only=True)

sheets_tracker = GoogleSheetsTracker(
    credentials_path=settings.google_sheets_credentials_path,
    sheet_id=settings.google_sheet_id,
)

_telegram_offset = 0
_job_locks_guard = threading.Lock()
_job_locks: Dict[str, threading.Lock] = {}


def _get_job_lock(job_id: str) -> threading.Lock:
    with _job_locks_guard:
        lock = _job_locks.get(job_id)
        if lock is None:
            lock = threading.Lock()
            _job_locks[job_id] = lock
        return lock


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    sig = inspect.signature(fn)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


def _sync_approval_to_sheets(job_id: str) -> None:
    saved = store.get_email_approval(job_id)
    if saved:
        sheets_tracker.upsert_email_approval(saved)


def _sync_application_tracking(job_id: str, email_status: str, application_status: str) -> Optional[Dict[str, Any]]:
    job_row = store.get_job(job_id)
    if not job_row:
        return None
    record = {
        "job_id": job_id,
        "company": job_row["company"],
        "job_title": job_row["job_title"],
        "job_source": job_row["job_source"],
        "application_date": _utc_now_iso(),
        "email_status": email_status,
        "application_status": application_status,
        "interview_status": "Pending",
    }
    saved = store.upsert_application_tracking(record)
    sheets_tracker.upsert_application_tracking(saved)
    return saved


def _sync_telegram_outcomes_to_sheets(outcomes: List[Dict[str, Any]]) -> None:
    for item in outcomes or []:
        job_id = item.get("job_id")
        if not job_id:
            continue
        _sync_approval_to_sheets(job_id)
        approval = store.get_email_approval(job_id)
        if approval and approval.get("gmail_message_id"):
            _sync_application_tracking(job_id, email_status="Sent", application_status="Applied")


def _enrich_jobs(jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    hr_by_job: Dict[str, Dict[str, Any]] = {}
    for contact in store.list_hr_contacts():
        jid = contact.get("job_id")
        if jid and jid not in hr_by_job:
            hr_by_job[jid] = contact

    approvals_by_job: Dict[str, Dict[str, Any]] = {
        a["job_id"]: a for a in store.list_email_approvals() if a.get("job_id")
    }

    enriched: List[Dict[str, Any]] = []
    for job in jobs:
        jid = job["job_id"]
        hr = hr_by_job.get(jid)
        has_hr = bool(hr and hr.get("verification_status") == "Verified" and hr.get("hr_email"))
        appr = approvals_by_job.get(jid)
        item = dict(job)
        item["action_performed"] = item.get("action_performed") or "New"
        item["apply_status"] = item.get("apply_status") or "Not Applied"
        item["has_hr_contact"] = has_hr
        item["hr_email"] = hr.get("hr_email") if has_hr else None
        item["recruiter_name"] = hr.get("recruiter_name") if hr else None
        item["verification_status"] = hr.get("verification_status") if hr else None
        item["approval_status"] = appr.get("approval_status") if appr else None
        item["email_subject"] = appr.get("email_subject") if appr else None
        item["email_body"] = appr.get("email_body") if appr else None
        item["recipient"] = appr.get("recipient") if appr else None
        item["cover_letter_text"] = appr.get("cover_letter_text") if appr else None
        item["cover_letter_path"] = appr.get("cover_letter_path") if appr else None
        enriched.append(item)
    return enriched


async def _telegram_poll_loop() -> None:
    global _telegram_offset
    while True:
        try:
            _telegram_offset, outcomes = await asyncio.to_thread(
                _call_with_supported_kwargs,
                poll_telegram_callbacks_once,
                store,
                bot_token=settings.telegram_bot_token,
                chat_id=settings.telegram_chat_id,
                offset=_telegram_offset,
                dry_run=settings.dry_run_emails,
                gmail_credentials_path=settings.gmail_credentials_path,
                gemini_api_key=settings.gemini_api_key,
                gemini_model=settings.gemini_model,
                resume_pdf_path=settings.resume_pdf_path,
                sheets_tracker=sheets_tracker,
            )
            if outcomes:
                _sync_telegram_outcomes_to_sheets(outcomes)
        except Exception as exc:
            log_error(logger, "telegram_poll_loop", exc, warn_only=True)
        await asyncio.sleep(5)


async def _quiz_scheduler_loop() -> None:
    """Background loop sending scheduled IST quiz batches with catch-up guard."""
    while True:
        try:
            due_keys = await asyncio.to_thread(
                get_due_batch_keys,
                store,
                settings.quiz_batch_times_ist,
            )
            for batch_key in due_keys:
                await asyncio.to_thread(
                    run_quiz_batch,
                    store,
                    get_active_profile(),
                    bot_token=settings.quiz_bot_token,
                    chat_id=settings.telegram_chat_id,
                    batch_size=settings.quiz_batch_size,
                    source="scheduled",
                    batch_key=batch_key,
                    groq_api_key=settings.groq_api_key,
                    groq_model=settings.groq_model,
                    gemini_api_key=settings.gemini_api_key,
                    gemini_model=settings.gemini_model,
                    deliver_live=True,
                )
        except Exception as exc:
            log_error(logger, "quiz_scheduler_loop", exc, warn_only=True)
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = None
    quiz_task = None
    if (
        settings.telegram_bot_token
        and settings.telegram_chat_id
        and not settings.telegram_use_webhook
        and "pytest" not in sys.modules
    ):
        task = asyncio.create_task(_telegram_poll_loop())
    if (
        settings.quiz_bot_token
        and settings.telegram_chat_id
        and "pytest" not in sys.modules
    ):
        quiz_task = asyncio.create_task(_quiz_scheduler_loop())
    logger.info("op=startup | env=%s | storage=%s", settings.app_env, "postgres" if settings.database_url.startswith("postgres") else "sqlite")
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
        if quiz_task is not None:
            quiz_task.cancel()
        try:
            store.close()
        except Exception as exc:
            log_error(logger, "shutdown_close_store", exc, warn_only=True)
        logger.info("op=shutdown | status=clean")


_cors_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]

app = FastAPI(title=settings.app_name, version="0.4.0", lifespan=lifespan)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:10]
    request.state.request_id = req_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = req_id
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    req_id = getattr(request.state, "request_id", None)
    log_error(logger, f"http:{request.method}:{request.url.path}", exc, context_id=req_id)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "An unexpected internal error occurred. Please try again later.",
            "request_id": req_id,
        },
    )


@app.middleware("http")
async def admin_auth_middleware(request: Request, call_next):
    expected = settings.admin_password.strip()
    if (
        expected
        and request.method != "OPTIONS"
        and request.url.path.startswith("/api/")
    ):
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        if not token or not hmac.compare_digest(token, expected):
            return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


class EvaluationResponse(BaseModel):
    eligibility: EligibilityResult
    scoring: ScoringResult | None = None


class IntakeResponse(BaseModel):
    job_id: str
    storage_action: str
    sources_count: int
    eligibility: EligibilityResult
    scoring: ScoringResult | None = None
    scoring_mode: str | None = None
    hr_contact: HRContactResult | None = None
    sheets_sync: Dict[str, Any] | None = None


class EditEmailRequest(BaseModel):
    recipient: str
    subject: str
    body: str
    cover_letter: Optional[str] = None


class ApplyStatusRequest(BaseModel):
    status: str


@app.get("/live")
def liveness_check():
    """Lightweight process liveness probe (zero DB/network calls)."""
    return {"status": "alive"}


@app.get("/health")
def health_check():
    """Basic application status without expensive DB queries."""
    storage_kind = "postgres" if settings.database_url.startswith("postgres") else "sqlite"
    return {
        "status": "ok",
        "app": settings.app_name,
        "env": settings.app_env,
        "dry_run_emails": settings.dry_run_emails,
        "gemini_configured": bool(settings.gemini_api_key),
        "storage": storage_kind,
        "sheets_mode": "live" if sheets_tracker.is_live else "mock",
    }


@app.get("/ready")
def readiness_check():
    """On-demand dependency readiness check (verifies DB connectivity)."""
    try:
        db_ok = store.ping()
    except Exception as exc:
        log_error(logger, "readiness_db_ping", exc)
        db_ok = False
    if not db_ok:
        return JSONResponse(status_code=503, content={"status": "not_ready", "database": "unreachable"})
    return {"status": "ready", "database": "ok"}


@app.get("/api/profile")
def get_profile() -> Dict[str, Any]:
    return {
        **get_active_profile().model_dump(),
        "resume_pdf_path": settings.resume_pdf_path,
    }


@app.put("/api/profile")
def update_profile(payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        updated = apply_profile_updates(payload)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    store.save_profile(updated.model_dump())
    return {
        **updated.model_dump(),
        "resume_pdf_path": settings.resume_pdf_path,
    }


@app.post("/api/profile/resume")
async def upload_resume_pdf(file: UploadFile = File(...)) -> Dict[str, Any]:
    filename = file.filename or ""
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only .pdf resume files are supported.")
    content = await file.read()
    if not content or not content.lstrip().startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Uploaded file is empty or not a valid PDF.")

    dest_path = Path("resumes") / "Dinesh_Palani_Resume.pdf"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(content)

    resolved_str = str(dest_path)
    settings.resume_pdf_path = resolved_str
    os.environ["RESUME_PDF_PATH"] = resolved_str
    return {
        "status": "ok",
        "resume_pdf_path": resolved_str,
        "filename": "Dinesh_Palani_Resume.pdf",
    }


@app.post("/api/jobs/evaluate", response_model=EvaluationResponse)
def evaluate_job(job: JobOpportunityInput):
    profile = get_active_profile()
    eligibility = evaluate_eligibility(job, profile)
    scoring = None
    if eligibility.decision in (EligibilityDecision.ACCEPT, EligibilityDecision.REVIEW):
        scoring, _, _ = evaluate_with_gemini_and_retry(
            job,
            profile,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            threshold=settings.score_threshold,
            groq_api_key=settings.groq_api_key,
            groq_model=settings.groq_model,
        )
    return EvaluationResponse(eligibility=eligibility, scoring=scoring)


@app.post("/api/jobs/intake", response_model=IntakeResponse)
def intake_and_persist_job(job: JobOpportunityInput):
    """Shared pipeline: evaluate, deduplicate-skip, score, merge in SQLite, research HR, and sync to Sheets."""
    profile = get_active_profile()
    pre_eligibility = evaluate_eligibility(job, profile)
    cross_key = compute_cross_portal_key(job.company, job.job_title)
    existing = store.find_existing_job(pre_eligibility.fingerprint, cross_key)

    firecrawl = _get_firecrawl_client()
    if (
        not existing
        and firecrawl.is_configured
        and len((job.job_description or "").strip()) < settings.firecrawl_min_jd_chars
        and is_scrapable_url(job.source_url)
    ):
        try:
            enriched_md = firecrawl.scrape_markdown(job.source_url)
            if enriched_md and len(enriched_md) > len((job.job_description or "").strip()):
                job = job.model_copy(update={"job_description": enriched_md[:6000]})
        except FirecrawlQuotaExceeded as exc:
            log_error(logger, "firecrawl_jd_enrich_quota", exc, warn_only=True)
        except Exception as exc:
            log_error(logger, "firecrawl_jd_enrich", exc, warn_only=True)

    if _is_non_english(f"{job.job_title} {job.job_description}"):
        translated_title, translated_desc = translate_job_to_english(
            job.job_title,
            job.job_description,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            groq_api_key=settings.groq_api_key,
            groq_model=settings.groq_model,
        )
        job = job.model_copy(update={"job_title": translated_title, "job_description": translated_desc})
    eligibility = evaluate_eligibility(job, profile)
    cross_key = compute_cross_portal_key(job.company, job.job_title)
    existing = store.find_existing_job(eligibility.fingerprint, cross_key)

    scoring = None
    scoring_mode = "duplicate_skipped" if existing else None
    if not existing and eligibility.decision in (EligibilityDecision.ACCEPT, EligibilityDecision.REVIEW):
        scoring, scoring_mode, _ = evaluate_with_gemini_and_retry(
            job,
            profile,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            threshold=settings.score_threshold,
            groq_api_key=settings.groq_api_key,
            groq_model=settings.groq_model,
        )

    job_id = job.job_id or f"JOB-{uuid.uuid4().hex[:8].upper()}"
    created_iso = _utc_now_iso()
    record = {
        "job_id": job_id,
        "fingerprint": eligibility.fingerprint,
        "cross_portal_key": compute_cross_portal_key(job.company, job.job_title),
        "company": job.company,
        "job_title": job.job_title,
        "job_description": job.job_description,
        "job_location": job.job_location,
        "experience_required": job.experience_text or (
            f"{job.min_experience_years}-{job.max_experience_years} yrs"
            if job.min_experience_years is not None
            else ""
        ),
        "salary_range": (
            f"{job.salary_min_lpa}-{job.salary_max_lpa} LPA"
            if job.salary_min_lpa is not None
            else ""
        ),
        "job_source": job.job_source,
        "source_url": job.source_url,
        "posted_date": job.posted_at.isoformat() if job.posted_at else "",
        "match_score": scoring.match_score if scoring else None,
        "confidence_score": scoring.confidence_score if scoring else None,
        "ai_explanation": "; ".join(scoring.reasons_for_recommendation) if scoring else "; ".join(eligibility.reasons),
        "eligibility_status": eligibility.decision.value,
        "job_processing_status": "READY_FOR_HR_RESEARCH" if (scoring and scoring.proceed_to_hr_research) else "FILTERED",
        "created_date": created_iso,
    }
    storage_res = store.upsert_job_opportunity(record)
    sheets_res = None
    hr_contact = None
    if storage_res["action"] == "inserted":
        sheets_res = sheets_tracker.upsert_job_opportunity(record)
        if (
            eligibility.decision != EligibilityDecision.REJECT
            and (scoring and scoring.proceed_to_hr_research)
        ) or "@" in job.job_description:
            hr_contact = research_hr_contact(
                storage_res["job_id"],
                job,
                store=store,
                snov_client=_get_snov_client(),
                hunter_client=_get_hunter_client(),
                firecrawl_client=firecrawl,
                use_snov=bool(scoring and scoring.match_score >= 8.0),
            )
            hr_record = _hr_to_record(hr_contact)
            store.save_hr_contact(hr_record)
            sheets_tracker.upsert_hr_contact(hr_record)
            if (
                hr_contact.hr_email
                and settings.auto_send_hr_emails
                and eligibility.decision != EligibilityDecision.REJECT
                and (scoring and scoring.proceed_to_hr_research)
            ):
                try:
                    _auto_draft_and_send_for_hr(
                        job_id=storage_res["job_id"],
                        job=job,
                        eligibility=eligibility,
                        scoring=scoring,
                        hr_email=hr_contact.hr_email,
                    )
                except Exception as exc:
                    log_error(logger, "auto_hr_send", exc, warn_only=True)

    return IntakeResponse(
        job_id=storage_res["job_id"],
        storage_action=storage_res["action"],
        sources_count=storage_res["sources_count"],
        eligibility=eligibility,
        scoring=scoring,
        scoring_mode=scoring_mode,
        hr_contact=hr_contact,
        sheets_sync=sheets_res,
    )


def _determine_outreach_mode(eligibility: EligibilityResult, job: JobOpportunityInput) -> str:
    if eligibility.decision != EligibilityDecision.REJECT:
        return "eligible"
    reasons_text = " ".join(eligibility.reasons).lower()
    text = f"{job.job_title} {job.job_description}".lower()
    if "experience" in reasons_text or (".net" in text or "c#" in text or "asp.net" in text):
        return "dotnet_more_exp"
    return "other_role"


def _auto_draft_and_send_for_hr(
    job_id: str,
    job: JobOpportunityInput,
    eligibility: EligibilityResult,
    scoring: Optional[ScoringResult],
    hr_email: str,
) -> Dict[str, Any]:
    """Draft, auto-approve, and send an email when an HR contact is found, respecting 5-day cooldown."""
    cooldown = store.check_hr_role_send_cooldown(
        hr_email=hr_email,
        role_title=job.job_title,
        source_url=job.source_url,
        cooldown_days=5,
    )
    if not cooldown.get("allowed"):
        logger.info("op=auto_hr_send_skipped | job_id=%s | reason=%s", job_id, cooldown.get("reason"))
        return {"status": "skipped", "reason": cooldown.get("reason")}

    profile = get_active_profile()
    effective_scoring = scoring or score_job_against_profile(job, profile)
    outreach_mode = _determine_outreach_mode(eligibility, job)

    with _get_job_lock(job_id):
        draft = _call_with_supported_kwargs(
            generate_application_email,
            job_id,
            job,
            effective_scoring,
            hr_email,
            profile,
            gemini_api_key=settings.gemini_api_key,
            gemini_model=settings.gemini_model,
            outreach_mode=outreach_mode,
        )
        expiry = build_approval_expiry_iso(settings.approval_expiry_hours)
        attachment_path = settings.resume_pdf_path or draft.recommended_resume_version
        cover_letter_text = getattr(draft, "cover_letter", "") or ""
        cover_letter_path = getattr(draft, "cover_letter_pdf_path", "") or ""
        store.save_email_draft(
            job_id=job_id,
            recipient=draft.recipient,
            subject=draft.subject,
            body=draft.body,
            attachment_version=attachment_path,
            approval_expiry=expiry,
            cover_letter_text=cover_letter_text,
            cover_letter_path=cover_letter_path,
        )
        store.approve_email(job_id)
        attachments = [p for p in [attachment_path, cover_letter_path] if p]
        send_res = _call_with_supported_kwargs(
            send_approved_email,
            store,
            job_id,
            dry_run=settings.dry_run_emails,
            credentials_path=settings.gmail_credentials_path,
            attachment_paths=attachments or None,
        )
        _sync_approval_to_sheets(job_id)
        if send_res.get("status") in ("sent", "dry_run_sent"):
            _sync_application_tracking(job_id, "SENT", "Applied")
            one_line_summary = summarize_job_one_line(
                job,
                api_key=settings.gemini_api_key,
                model_name=settings.gemini_model,
            )
            if settings.telegram_bot_token and settings.telegram_chat_id and "pytest" not in sys.modules:
                send_mail_sent_telegram_alert(
                    settings.telegram_bot_token,
                    settings.telegram_chat_id,
                    company=job.company,
                    role=job.job_title,
                    ai_summary=one_line_summary,
                )
        return send_res


def _check_and_notify_hr_replies(gmail_service_obj: Any = None) -> List[Dict[str, Any]]:
    """Poll Gmail inbox for new HR replies, summarize with AI, and notify on Telegram."""
    replies = fetch_hr_replies(
        store,
        credentials_path=settings.gmail_credentials_path,
        gmail_service_obj=gmail_service_obj,
    )
    notified: List[Dict[str, Any]] = []
    for rep in replies:
        summary = summarize_hr_reply(
            company=rep["company"],
            role=rep["role"],
            reply_text=rep["reply_text"],
            api_key=settings.gemini_api_key,
            model_name=settings.gemini_model,
        )
        if settings.telegram_bot_token and settings.telegram_chat_id and "pytest" not in sys.modules:
            send_hr_reply_telegram_alert(
                settings.telegram_bot_token,
                settings.telegram_chat_id,
                company=rep["company"],
                role=rep["role"],
                ai_summary=summary,
            )
        store.record_hr_reply_notified(
            reply_message_id=rep["reply_message_id"],
            job_id=rep["job_id"],
            hr_email=rep["hr_email"],
            summary=summary,
        )
        if rep["job_id"]:
            _sync_application_tracking(rep["job_id"], "REPLIED", "HR Replied")
        notified.append({**rep, "ai_summary": summary})
    return notified


def _get_snov_client() -> SnovClient:
    return SnovClient(
        client_id=settings.snov_client_id,
        client_secret=settings.snov_client_secret,
        store=store,
        monthly_limit=settings.snov_monthly_limit,
        daily_cap=settings.snov_daily_cap,
    )


def _get_hunter_client() -> HunterClient:
    return HunterClient(
        api_key=settings.hunter_api_key,
        store=store,
        monthly_limit=settings.hunter_monthly_limit,
        daily_cap=settings.hunter_daily_cap,
    )


def _get_firecrawl_client() -> FirecrawlClient:
    return FirecrawlClient(
        api_key=settings.firecrawl_api_key,
        store=store,
        monthly_limit=settings.firecrawl_monthly_limit,
        daily_cap=settings.firecrawl_daily_cap,
    )


def _hr_to_record(hr: HRContactResult) -> Dict[str, Any]:
    return {
        "contact_id": hr.contact_id,
        "job_id": hr.job_id,
        "company": hr.company,
        "company_website": hr.company_website,
        "company_domain": hr.company_domain,
        "recruiter_name": hr.recruiter_name,
        "hr_designation": hr.hr_designation,
        "hr_email": hr.hr_email,
        "linkedin_profile": hr.linkedin_profile,
        "contact_source": hr.contact_source,
        "verification_status": hr.verification_status.value,
        "contact_confidence": hr.contact_confidence,
        "evidence_url": hr.evidence_url,
        "research_date": hr.research_date,
        "last_verified_date": hr.last_verified_date,
        "outreach_status": hr.outreach_status,
    }


@app.get("/api/hr/contacts")
def list_hr_contacts() -> List[Dict[str, Any]]:
    return store.list_hr_contacts()


class FindHRRequest(BaseModel):
    company_domain: str = ""
    use_snov: bool = True


class UpdateHRRequest(BaseModel):
    recruiter_name: str | None = None
    hr_designation: str | None = None
    hr_email: str | None = None
    linkedin_profile: str | None = None
    company_website: str | None = None
    company_domain: str | None = None
    verification_status: str | None = None


class WatchlistRequest(BaseModel):
    company_name: str
    ats_type: str
    board_slug: str
    company_domain: str = ""


@app.post("/api/hr/find/{job_id}")
def find_hr_for_job(job_id: str, req: FindHRRequest | None = None):
    job_row = store.get_job(job_id)
    if not job_row:
        raise HTTPException(status_code=404, detail="Job not found.")
    job_input = JobOpportunityInput(
        job_id=job_id,
        company=job_row["company"],
        job_title=job_row["job_title"],
        job_description=job_row["job_description"],
        job_location=job_row.get("job_location"),
        job_source=job_row["job_source"],
        source_url=job_row["source_url"],
    )
    hr = research_hr_contact(
        job_id,
        job_input,
        store=store,
        snov_client=_get_snov_client(),
        hunter_client=_get_hunter_client(),
        firecrawl_client=_get_firecrawl_client(),
        company_domain=req.company_domain if req else "",
        use_snov=req.use_snov if req else True,
    )
    hr_rec = _hr_to_record(hr)
    store.save_hr_contact(hr_rec)
    sheets_tracker.upsert_hr_contact(hr_rec)
    return hr_rec


@app.post("/api/hr/verify/{contact_id}")
def verify_hr_contact(contact_id: str):
    contacts = [c for c in store.list_hr_contacts() if c.get("contact_id") == contact_id or c.get("job_id") == contact_id]
    if not contacts:
        raise HTTPException(status_code=404, detail="HR contact not found.")
    c = contacts[0]
    if not c.get("hr_email"):
        raise HTTPException(status_code=400, detail="No HR email to verify.")
    snov = _get_snov_client()
    hunter = _get_hunter_client()
    if snov.is_configured:
        res = snov.verify_email(c["hr_email"])
    elif hunter.is_configured:
        res = hunter.verify_email(c["hr_email"])
    else:
        raise HTTPException(status_code=400, detail="Neither Snov.io nor Hunter.io credentials are configured.")
    updated = store.update_hr_contact(
        contact_id,
        {
            "verification_status": res["status"],
            "contact_confidence": res["confidence"],
            "last_verified_date": _utc_now_iso(),
        },
    )
    if updated:
        sheets_tracker.upsert_hr_contact(updated)
    return updated


@app.put("/api/hr/{contact_id}")
def edit_hr_contact(contact_id: str, req: UpdateHRRequest):
    updated = store.update_hr_contact(contact_id, req.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="HR contact not found.")
    sheets_tracker.upsert_hr_contact(updated)
    return updated


@app.get("/api/watchlist")
def get_watchlist() -> List[Dict[str, Any]]:
    return store.list_watchlist()


@app.post("/api/watchlist")
def add_watchlist(req: WatchlistRequest) -> Dict[str, Any]:
    return store.add_watchlist_item(req.company_name, req.ats_type, req.board_slug, req.company_domain)


@app.delete("/api/watchlist/{item_id}")
def remove_watchlist(item_id: int) -> Dict[str, Any]:
    return {"deleted": store.delete_watchlist_item(item_id)}


@app.get("/api/snov/usage")
def get_snov_usage() -> Dict[str, Any]:
    snov = _get_snov_client()
    return {"configured": snov.is_configured, **snov.remaining_quota()}


@app.get("/api/hunter/usage")
def get_hunter_usage() -> Dict[str, Any]:
    hunter = _get_hunter_client()
    return {"configured": hunter.is_configured, **hunter.remaining_quota()}


@app.get("/api/firecrawl/usage")
def get_firecrawl_usage() -> Dict[str, Any]:
    fc = _get_firecrawl_client()
    return {"configured": fc.is_configured, **fc.remaining_quota()}


@app.get("/api/approvals")
def list_approvals() -> List[Dict[str, Any]]:
    jobs_by_id = {j["job_id"]: j for j in store.list_jobs()}
    approvals = store.list_email_approvals()
    enriched: List[Dict[str, Any]] = []
    for item in approvals:
        row = dict(item)
        job = jobs_by_id.get(row.get("job_id", ""))
        if job:
            row["company"] = job.get("company")
            row["job_title"] = job.get("job_title")
            row["job_source"] = job.get("job_source")
            row["source_url"] = job.get("source_url")
            row["match_score"] = job.get("match_score")
        enriched.append(row)
    return enriched


@app.post("/api/approvals/{job_id}/draft")
def create_approval_draft(job_id: str):
    """Generate personalized email draft + cover letter ONLY if HR contact is Verified (idempotent against double-taps)."""
    with _get_job_lock(job_id):
        existing = store.get_email_approval(job_id)
        if existing and existing.get("approval_status") in ("PENDING", "APPROVED", "SENT"):
            return {
                "draft": existing,
                "telegram_card": {
                    "job_id": job_id,
                    "message_text": "",
                    "actions": [],
                    "delivery_mode": "deduped",
                    "delivered": False,
                },
                "approval": existing,
                "status": "already_drafted",
            }

        job_row = store.get_job(job_id)
        if not job_row:
            raise HTTPException(status_code=404, detail="Job not found.")
        contacts = [c for c in store.list_hr_contacts() if c["job_id"] == job_id]
        if not contacts or contacts[0]["verification_status"] != "Verified" or not contacts[0].get("hr_email"):
            raise HTTPException(status_code=400, detail="Verified HR contact required before entering approval queue.")

        profile = get_active_profile()
        job_input = JobOpportunityInput(
            job_id=job_id,
            company=job_row["company"],
            job_title=job_row["job_title"],
            job_description=job_row["job_description"],
            job_location=job_row.get("job_location"),
            job_source=job_row["job_source"],
            source_url=job_row["source_url"],
        )
        scoring, _, _ = evaluate_with_gemini_and_retry(
            job_input,
            profile,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            threshold=settings.score_threshold,
        )
        draft = _call_with_supported_kwargs(
            generate_application_email,
            job_id,
            job_input,
            scoring,
            contacts[0]["hr_email"],
            profile,
            gemini_api_key=settings.gemini_api_key,
            gemini_model=settings.gemini_model,
        )
        expiry = build_approval_expiry_iso(settings.approval_expiry_hours)
        attachment_path = settings.resume_pdf_path or draft.recommended_resume_version
        cover_letter_text = getattr(draft, "cover_letter", "") or ""
        cover_letter_path = getattr(draft, "cover_letter_pdf_path", "") or ""
        res = store.save_email_draft(
            job_id=job_id,
            recipient=draft.recipient,
            subject=draft.subject,
            body=draft.body,
            attachment_version=attachment_path,
            approval_expiry=expiry,
            cover_letter_text=cover_letter_text,
            cover_letter_path=cover_letter_path,
        )
        saved = store.get_email_approval(job_id)
        _sync_approval_to_sheets(job_id)
        card = build_telegram_approval_card(
            job_id,
            job_row,
            contacts[0],
            saved or {},
            settings.telegram_bot_token,
            settings.telegram_chat_id,
            deliver_live=bool(settings.telegram_bot_token and settings.telegram_chat_id),
        )
        return {"draft": res, "telegram_card": card.model_dump(), "approval": saved}


@app.put("/api/approvals/{job_id}/edit")
def edit_approval_draft(job_id: str, req: EditEmailRequest):
    """Editing an approved email resets approval_status to PENDING."""
    existing = store.get_email_approval(job_id) or {}
    res = store.save_email_draft(
        job_id=job_id,
        recipient=req.recipient,
        subject=req.subject,
        body=req.body,
        attachment_version=settings.resume_pdf_path or existing.get("attachment_version", ""),
        approval_expiry=build_approval_expiry_iso(settings.approval_expiry_hours),
        cover_letter_text=req.cover_letter if req.cover_letter is not None else existing.get("cover_letter_text", ""),
        cover_letter_path=existing.get("cover_letter_path", ""),
    )
    _sync_approval_to_sheets(job_id)
    return res


@app.post("/api/approvals/{job_id}/approve")
def approve_draft(job_id: str):
    res = store.approve_email(job_id)
    _sync_approval_to_sheets(job_id)
    return res


@app.post("/api/approvals/{job_id}/reject")
def reject_draft(job_id: str):
    res = store.reject_email(job_id)
    _sync_approval_to_sheets(job_id)
    return res


@app.post("/api/approvals/{job_id}/send")
def send_draft(job_id: str):
    saved_before = store.get_email_approval(job_id) or {}
    attachments = [p for p in [settings.resume_pdf_path, saved_before.get("cover_letter_path")] if p]
    res = _call_with_supported_kwargs(
        send_approved_email,
        store,
        job_id,
        dry_run=settings.dry_run_emails,
        credentials_path=settings.gmail_credentials_path,
        attachment_paths=attachments or None,
    )
    _sync_approval_to_sheets(job_id)
    saved_after = store.get_email_approval(job_id)
    if saved_after and saved_after.get("gmail_message_id"):
        _sync_application_tracking(job_id, email_status="Sent", application_status="Applied")
    return res


@app.post("/api/telegram/poll")
def poll_telegram_updates():
    """Fetch pending Telegram inline-button clicks (APPROVE AND SEND / REJECT / EDIT / SAVE)."""
    global _telegram_offset
    _telegram_offset, outcomes = _call_with_supported_kwargs(
        poll_telegram_callbacks_once,
        store,
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        offset=_telegram_offset,
        dry_run=settings.dry_run_emails,
        gmail_credentials_path=settings.gmail_credentials_path,
        gemini_api_key=settings.gemini_api_key,
        gemini_model=settings.gemini_model,
        resume_pdf_path=settings.resume_pdf_path,
        sheets_tracker=sheets_tracker,
    )
    if outcomes:
        _sync_telegram_outcomes_to_sheets(outcomes)
    return {"processed": len(outcomes), "outcomes": outcomes}


@app.post("/webhooks/telegram")
async def telegram_approval_webhook(request: Request):
    """Telegram webhook endpoint for JobPilot Approval bot (outside /api/* so approvals wake Render anytime)."""
    expected_secret = settings.telegram_webhook_secret.strip()
    if expected_secret:
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "").strip()
        if not provided or not hmac.compare_digest(provided, expected_secret):
            raise HTTPException(status_code=403, detail="Invalid webhook secret token.")
    try:
        update = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc

    result = await asyncio.to_thread(
        handle_telegram_webhook_update,
        update,
        store,
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        dry_run=settings.dry_run_emails,
        gmail_credentials_path=settings.gmail_credentials_path,
        gemini_api_key=settings.gemini_api_key,
        gemini_model=settings.gemini_model,
        resume_pdf_path=settings.resume_pdf_path,
        sheets_tracker=sheets_tracker,
    )
    if result.get("outcomes"):
        _sync_telegram_outcomes_to_sheets(result["outcomes"])
    return {"ok": True, **result}


@app.post("/api/telegram/webhook/register")
def register_approval_bot_webhook(req: "QuizWebhookRegisterRequest"):
    """One-time helper to register the Approval Telegram bot webhook URL."""
    if not settings.telegram_bot_token:
        raise HTTPException(status_code=400, detail="TELEGRAM_BOT_TOKEN is not configured.")
    return register_telegram_webhook(
        bot_token=settings.telegram_bot_token,
        webhook_url=req.webhook_url,
        secret_token=settings.telegram_webhook_secret,
    )


class QuizWebhookRegisterRequest(BaseModel):
    webhook_url: str


class TriggerQuizRequest(BaseModel):
    topic: Optional[str] = None
    list_type: Optional[str] = None


class QuizTopicRequest(BaseModel):
    topic: str


class QuizRoadmapUpdateRequest(BaseModel):
    track: str = "C#"
    current_step_index: Optional[int] = None
    mode: Optional[str] = None


@app.post("/webhooks/quiz-telegram")
async def quiz_telegram_webhook(request: Request):
    """Telegram webhook endpoint for JobPilot Quiz bot (outside /api/* so mobile /quiz wakes Render)."""
    expected_secret = settings.quiz_webhook_secret.strip()
    if expected_secret:
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "").strip()
        if not provided or not hmac.compare_digest(provided, expected_secret):
            raise HTTPException(status_code=403, detail="Invalid webhook secret token.")
    try:
        update = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc

    result = await asyncio.to_thread(
        handle_quiz_webhook_update,
        update,
        store,
        get_active_profile(),
        bot_token=settings.quiz_bot_token,
        allowed_chat_id=settings.telegram_chat_id,
        batch_size=settings.quiz_batch_size,
        groq_api_key=settings.groq_api_key,
        groq_model=settings.groq_model,
        gemini_api_key=settings.gemini_api_key,
        gemini_model=settings.gemini_model,
        deliver_live=bool(settings.quiz_bot_token),
    )
    return {"ok": True, **result}


@app.get("/api/quiz/topics/{list_type}")
def get_quiz_topics(list_type: str) -> List[Dict[str, Any]]:
    try:
        return store.list_quiz_topics(list_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/quiz/topics/{list_type}")
def add_quiz_topic_item(list_type: str, req: QuizTopicRequest) -> Dict[str, Any]:
    try:
        return store.add_quiz_topic(list_type, req.topic)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/quiz/topics/{list_type}/{item_id}")
def update_quiz_topic_item(list_type: str, item_id: int, req: QuizTopicRequest) -> Dict[str, Any]:
    try:
        updated = store.update_quiz_topic(list_type, item_id, req.topic)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Quiz topic not found.")
    return updated


@app.delete("/api/quiz/topics/{list_type}/{item_id}")
def delete_quiz_topic_item(list_type: str, item_id: int) -> Dict[str, Any]:
    try:
        return {"deleted": store.delete_quiz_topic(list_type, item_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/quiz/send")
def trigger_quiz_batch(req: Optional[TriggerQuizRequest] = None):
    """Manually send one batch of random (or topic-specific) interview MCQs to Telegram."""
    if not settings.quiz_bot_token or not settings.telegram_chat_id:
        raise HTTPException(status_code=400, detail="QUIZ_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured.")
    return run_quiz_batch(
        store,
        get_active_profile(),
        bot_token=settings.quiz_bot_token,
        chat_id=settings.telegram_chat_id,
        batch_size=settings.quiz_batch_size,
        source="on_demand",
        batch_key=None,
        topic=req.topic if req else None,
        list_type=req.list_type if req else "custom",
        groq_api_key=settings.groq_api_key,
        groq_model=settings.groq_model,
        gemini_api_key=settings.gemini_api_key,
        gemini_model=settings.gemini_model,
        deliver_live=True,
    )


@app.get("/api/quiz/roadmap")
def get_quiz_roadmap(track: str = "C#"):
    """Return the ordered study roadmap steps and current progress for a track."""
    from app.services.quiz_roadmap import get_roadmap_steps, get_step_context

    state = store.get_quiz_roadmap_state(track)
    steps = get_roadmap_steps(track)
    ctx = get_step_context(state["current_step_index"], track)
    return {
        "track": track,
        "mode": state["mode"],
        "current_step_index": ctx["index"],
        "total_steps": ctx["total"],
        "current_step": ctx["current"].model_dump(),
        "previous_step": ctx["previous"].model_dump() if ctx["previous"] else None,
        "next_step": ctx["next"].model_dump() if ctx["next"] else None,
        "steps": [s.model_dump() for s in steps],
    }


@app.put("/api/quiz/roadmap")
def update_quiz_roadmap(req: QuizRoadmapUpdateRequest):
    """Switch quiz mode ('roadmap' | 'random') or jump to a specific roadmap step."""
    if req.mode is not None and req.mode not in ("roadmap", "random"):
        raise HTTPException(status_code=400, detail="mode must be 'roadmap' or 'random'.")
    state = store.set_quiz_roadmap_state(
        track=req.track,
        current_step_index=req.current_step_index,
        mode=req.mode,
    )
    return {"status": "updated", **state}


@app.post("/api/quiz/webhook/register")
def register_quiz_bot_webhook(req: QuizWebhookRegisterRequest):
    """One-time helper to register the JobPilot Quiz Telegram webhook URL."""
    if not settings.quiz_bot_token:
        raise HTTPException(status_code=400, detail="QUIZ_BOT_TOKEN is not configured.")
    return register_quiz_webhook(
        bot_token=settings.quiz_bot_token,
        webhook_url=req.webhook_url,
        secret_token=settings.quiz_webhook_secret,
    )


@app.get("/api/reports/daily")
def get_daily_report() -> Dict[str, Any]:
    """Compute live daily monitoring summary & dashboard analytics from SQLite."""
    jobs = store.list_jobs()
    contacts = store.list_hr_contacts()
    approvals = store.list_email_approvals()
    logs = store.list_automation_logs()

    eligible = [j for j in jobs if j["eligibility_status"] in ("ACCEPT", "REVIEW")]
    above_7 = [j for j in eligible if (j.get("match_score") or 0) > settings.score_threshold]
    verified_hr = [c for c in contacts if c["verification_status"] == "Verified"]
    unverified_hr = [c for c in contacts if c["verification_status"] in ("Unverified", "Partially verified")]
    not_found_hr = [c for c in contacts if c["verification_status"] in ("Not found", "Not Found", "Invalid")]
    hr_found_with_email = [c for c in contacts if c.get("hr_email")]
    discovery_rate = round((len(hr_found_with_email) / len(above_7) * 100.0), 1) if above_7 else 0.0
    pending_approvals = [a for a in approvals if a["approval_status"] == "PENDING"]
    sent_emails = [a for a in approvals if a.get("gmail_message_id")]
    failed_ops = [a for a in approvals if a["approval_status"] == "SEND_FAILED_LOCKED"]

    sent_job_ids = {a["job_id"] for a in sent_emails}
    applied_job_ids = {
        j["job_id"]
        for j in jobs
        if (j.get("apply_status") or "Not Applied") in ("Apply button clicked", "Applied")
    } | sent_job_ids

    source_breakdown: Dict[str, int] = {}
    for j in jobs:
        src = j.get("job_source") or "Unknown"
        source_breakdown[src] = source_breakdown.get(src, 0) + 1

    recent_activity: List[Dict[str, Any]] = []
    for j in jobs[:5]:
        recent_activity.append(
            {
                "type": "job",
                "title": f"{j.get('job_title', '')} - {j.get('company', '')}",
                "detail": f"Score: {j.get('match_score') if j.get('match_score') is not None else 'N/A'} | {j.get('eligibility_status', '')}",
                "timestamp": j.get("created_date") or "",
                "tab": "discovery",
                "job_id": j.get("job_id"),
            }
        )
    for a in approvals[:5]:
        recent_activity.append(
            {
                "type": "approval",
                "title": f"Email {a.get('approval_status', 'PENDING')} ({a.get('recipient', '')})",
                "detail": a.get("email_subject", ""),
                "timestamp": a.get("sent_timestamp") or a.get("approval_timestamp") or a.get("created_at") or "",
                "tab": "approvals",
                "job_id": a.get("job_id"),
            }
        )
    for log in logs[:5]:
        recent_activity.append(
            {
                "type": "automation",
                "title": f"Run {log.get('execution_id', '')}",
                "detail": log.get("execution_status", ""),
                "timestamp": log.get("start_time") or "",
                "tab": "automation",
                "job_id": None,
            }
        )
    recent_activity.sort(key=lambda x: x.get("timestamp") or "", reverse=True)

    return {
        "jobs_discovered": len(jobs),
        "jobs_eligible": len(eligible),
        "jobs_rejected": len([j for j in jobs if j["eligibility_status"] == "REJECT"]),
        "jobs_above_7": len(above_7),
        "verified_hr_contacts": len(verified_hr),
        "hr_contacts_found": len(hr_found_with_email),
        "unverified_hr_emails": len(unverified_hr),
        "hr_contacts_not_found": len(not_found_hr),
        "contact_discovery_success_rate": discovery_rate,
        "pending_approvals": len(pending_approvals),
        "emails_approved_and_sent": len(sent_emails),
        "failed_operations": len(failed_ops),
        "automation_runs": len(logs),
        "jobs_applied": len(applied_job_ids),
        "source_breakdown": source_breakdown,
        "recent_activity": recent_activity[:10],
    }


@app.get("/api/jobs")
def list_persisted_jobs() -> List[Dict[str, Any]]:
    return _enrich_jobs(store.list_jobs())


@app.post("/api/jobs/{job_id}/viewed")
def mark_job_viewed(job_id: str) -> Dict[str, Any]:
    res = store.mark_job_viewed(job_id)
    if res.get("status") == "not_found":
        raise HTTPException(status_code=404, detail="Job not found.")
    return res


@app.post("/api/jobs/{job_id}/apply-status")
def update_job_apply_status(job_id: str, req: ApplyStatusRequest) -> Dict[str, Any]:
    try:
        res = store.update_apply_status(job_id, req.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if res.get("status") == "not_found":
        raise HTTPException(status_code=404, detail="Job not found.")

    if req.status in ("Apply button clicked", "Applied", "Rejected"):
        approval = store.get_email_approval(job_id)
        email_status = "Sent" if (approval and approval.get("gmail_message_id")) else "Not Sent"
        _sync_application_tracking(job_id, email_status=email_status, application_status=req.status)
    return res


@app.get("/api/apply-links")
def list_apply_links(hr_filter: str = Query(default="all")) -> List[Dict[str, Any]]:
    eligible_jobs = [
        j for j in store.list_jobs() if j.get("eligibility_status") in ("ACCEPT", "REVIEW")
    ]
    enriched = _enrich_jobs(eligible_jobs)
    normalized_filter = hr_filter.strip().lower()
    if normalized_filter == "no_hr":
        enriched = [j for j in enriched if not j["has_hr_contact"]]
    elif normalized_filter == "with_hr":
        enriched = [j for j in enriched if j["has_hr_contact"]]

    enriched.sort(
        key=lambda j: (
            j.get("match_score") is not None,
            float(j.get("match_score") or 0.0),
            j.get("created_date") or "",
        ),
        reverse=True,
    )
    return enriched


@app.get("/api/applications")
def list_applications() -> List[Dict[str, Any]]:
    return store.list_application_tracking()


@app.post("/api/linkedin/intake")
def intake_linkedin_post(req: LinkedInPostIntakeRequest):
    """Permitted manual LinkedIn post URL intake routed through the shared engine."""
    try:
        extracted = extract_from_linkedin_post(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    result = intake_and_persist_job(extracted.job_input).model_dump()
    result["published_hr_email"] = extracted.published_hr_email
    return result


@app.post("/api/linkedin/parse-upload")
async def parse_linkedin_upload(file: UploadFile = File(...)):
    """Parse a 2-column .xlsx or .csv file into normalized {post_url, post_text} rows for bulk intake."""
    import csv
    import io

    filename = (file.filename or "").lower()
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    raw_rows: List[List[str]] = []
    if filename.endswith(".csv"):
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        for r in reader:
            raw_rows.append([str(c or "").strip() for c in r])
    elif filename.endswith((".xlsx", ".xlsm")):
        try:
            import openpyxl  # type: ignore
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail="openpyxl is not installed on the backend. Upload a .csv file or install openpyxl>=3.1.0.",
            ) from exc
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        for row in ws.iter_rows(values_only=True):
            raw_rows.append([str(c or "").strip() for c in row])
        wb.close()
    else:
        raise HTTPException(status_code=400, detail="Only .xlsx, .xlsm, or .csv files are supported.")

    raw_rows = [r for r in raw_rows if any(cell for cell in r)]
    if not raw_rows:
        return {"count": 0, "rows": []}

    url_idx, desc_idx, start_row = 0, 1, 0
    header_lower = [c.lower() for c in raw_rows[0]]
    url_keys = ("url", "link", "linkedin", "post_url")
    desc_keys = ("desc", "text", "post_text", "body", "content", "job")
    found_url = next((i for i, h in enumerate(header_lower) if any(k in h for k in url_keys)), None)
    found_desc = next((i for i, h in enumerate(header_lower) if i != found_url and any(k in h for k in desc_keys)), None)
    if found_url is not None or found_desc is not None:
        url_idx = found_url if found_url is not None else -1
        desc_idx = found_desc if found_desc is not None else (1 if url_idx == 0 else 0)
        start_row = 1

    parsed_rows: List[Dict[str, str]] = []
    for r in raw_rows[start_row:]:
        post_url = r[url_idx].strip() if 0 <= url_idx < len(r) else ""
        post_text = r[desc_idx].strip() if 0 <= desc_idx < len(r) else ""
        if not post_url and not post_text:
            continue
        parsed_rows.append({"post_url": post_url, "post_text": post_text})

    return {"count": len(parsed_rows), "rows": parsed_rows}


_automation_status: Dict[str, Any] = {
    "is_running": False,
    "started_at": None,
    "workflow_name": None,
}


def _send_telegram_status_ping(message: str) -> None:
    if not settings.telegram_bot_token or not settings.telegram_chat_id or "pytest" in sys.modules:
        return
    try:
        resp = request_with_retry(
            "POST",
            f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
            max_attempts=2,
            json={
                "chat_id": settings.telegram_chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
        if resp.status_code != 200:
            logger.warning("op=telegram_status_ping | status=%d", resp.status_code)
    except Exception as exc:
        log_error(logger, "telegram_status_ping", exc, warn_only=True)


@app.get("/api/discovery/status")
def get_discovery_status() -> Dict[str, Any]:
    return _automation_status


@app.get("/api/gmail/status")
def get_gmail_status():
    """Return Gmail OAuth connection and refresh-token health status."""
    return check_gmail_auth_status(settings.gmail_credentials_path)


@app.post("/api/gmail/check-replies")
def check_gmail_hr_replies():
    """Manually trigger Gmail HR reply monitoring and Telegram notifications."""
    notified = _check_and_notify_hr_replies()
    return {"checked": True, "new_replies": len(notified), "replies": notified}


@app.post("/api/gmail/test-send")
def send_test_email():
    """Send a test email to the configured test recipient (defaults to dinesh15831@gmail.com)."""
    recipient = (settings.test_email_recipient or "dinesh15831@gmail.com").strip()
    subject = "JobPilot AI — Email Delivery Test"
    body = (
        "Hi Dinesh,\n\n"
        "This is a test email from JobPilot AI confirming Gmail sending is working.\n\n"
        "Regards,\nJobPilot AI"
    )
    if settings.dry_run_emails or not settings.gmail_credentials_path:
        return {"status": "dry_run_sent", "recipient": recipient, "subject": subject}
    try:
        msg_id = send_gmail_message(settings.gmail_credentials_path, recipient, subject, body)
    except GmailAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {"status": "sent", "recipient": recipient, "gmail_message_id": msg_id}


@app.post("/api/discovery/run", response_model=DiscoveryRunReport)
def trigger_discovery_run(use_mock_feeds: bool = False):
    """Run one rolling 24h multi-source discovery cycle (scheduled every 4 hours)."""
    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
    _automation_status["is_running"] = True
    _automation_status["started_at"] = datetime.now(timezone.utc).isoformat()
    _automation_status["workflow_name"] = "automation_2_multi_source_discovery"
    _send_telegram_status_ping(
        f"🚀 <b>JobPilot AI</b> — <i>Automation Started</i>\n"
        f"<code>{run_id}</code>"
    )

    try:
        before_ids = {j["job_id"] for j in store.list_jobs()}
        sources = build_default_sources(
            use_mock_feeds=use_mock_feeds,
            gmail_credentials_path=settings.gmail_credentials_path,
            adzuna_app_id=settings.adzuna_app_id,
            adzuna_app_key=settings.adzuna_app_key,
            jooble_api_key=settings.jooble_api_key,
            jooble_country=settings.jooble_country,
            watchlist=store.list_watchlist(only_enabled=True),
            firecrawl_client=_get_firecrawl_client(),
            firecrawl_limit=settings.firecrawl_discovery_limit_per_run,
        )
        report = run_discovery_cycle(sources, intake_and_persist_job, run_id=run_id)
        try:
            _check_and_notify_hr_replies()
        except Exception as exc:
            log_error(logger, "hr_reply_monitor", exc, warn_only=True)
    finally:
        _automation_status["is_running"] = False
        _automation_status["started_at"] = None
        _automation_status["workflow_name"] = None
        _send_telegram_status_ping(
            f"🛑 <b>JobPilot AI</b> — <i>Automation Stopped</i>\n"
            f"<code>{run_id}</code>"
        )
    warnings: List[str] = []
    if report.inaccessible_sources:
        warnings.append(f"{len(report.inaccessible_sources)} inaccessible sources")
    if report.jobs_failed:
        warnings.append(f"{report.jobs_failed} failed jobs")

    if report.jobs_fetched > 0 and report.jobs_failed == report.jobs_fetched:
        exec_status = "FAILED"
    elif warnings:
        exec_status = "COMPLETED_WITH_WARNINGS"
    else:
        exec_status = "COMPLETED"
    err_details = "; ".join(warnings)
    store.log_automation_run(
        execution_id=run_id,
        workflow_name="automation_2_multi_source_discovery",
        start_time=report.started_at,
        end_time=report.finished_at,
        execution_status=exec_status,
        error_details=err_details,
    )
    sheets_tracker.append_automation_log(
        {
            "execution_id": run_id,
            "workflow_name": "automation_2_multi_source_discovery",
            "start_time": report.started_at,
            "end_time": report.finished_at,
            "execution_status": exec_status,
            "error_details": err_details,
            "retry_count": 0,
            "workflow_version": "1.0",
        }
    )

    daily = get_daily_report()
    status_icon = "✅" if exec_status == "COMPLETED" else ("⚠️" if exec_status == "COMPLETED_WITH_WARNINGS" else "❌")
    threshold_lbl = f"{settings.score_threshold:g}"
    report_msg = (
        f"{status_icon} <b>JobPilot AI — Run &amp; Daily Report</b>\n"
        f"Run: <code>{run_id}</code>  •  <i>{exec_status}</i>\n"
        f"────────────────────\n"
        f"• <b>Fetched:</b> {report.jobs_fetched}  "
        f"(<i>New: {report.jobs_inserted} · Dup: {report.jobs_merged} · Failed: {report.jobs_failed}</i>)\n"
        f"• <b>Rejected:</b> {report.jobs_rejected}  •  <b>Matching (&gt;{threshold_lbl}):</b> {report.jobs_above_threshold}\n"
        f"• <b>Total Discovered:</b> {daily['jobs_discovered']}  •  <b>Eligible:</b> {daily['jobs_eligible']}\n"
        f"• <b>Verified HR:</b> {daily['verified_hr_contacts']}  •  <b>Pending Approvals:</b> {daily['pending_approvals']}\n"
        f"• <b>Emails Sent:</b> {daily['emails_approved_and_sent']}  •  <b>Failed Ops:</b> {daily['failed_operations']}"
    )
    _send_telegram_status_ping(report_msg)

    send_summary_fn = getattr(approval_service, "send_matching_jobs_summary", None)
    if send_summary_fn is not None:
        new_matches = [
            j
            for j in _enrich_jobs(store.list_jobs())
            if j["job_id"] not in before_ids
            and j.get("eligibility_status") in ("ACCEPT", "REVIEW")
            and (j.get("match_score") or 0) > settings.score_threshold
        ]
        if new_matches:
            _call_with_supported_kwargs(
                send_summary_fn,
                new_matches,
                bot_token=settings.telegram_bot_token,
                chat_id=settings.telegram_chat_id,
                deliver_live=bool(settings.telegram_bot_token and settings.telegram_chat_id),
                run_id=run_id,
                threshold=settings.score_threshold,
            )

    return report


@app.get("/api/discovery/logs")
def get_discovery_logs() -> List[Dict[str, Any]]:
    return store.list_automation_logs()


@app.get("/linkedin-intake", response_class=HTMLResponse)
def linkedin_intake_page():
    """Simple local HTML form to paste LinkedIn #hiring dotnet post URLs and text."""
    return """<!doctype html>
<html>
<head><meta charset="utf-8"><title>JobPilot AI - LinkedIn Intake</title>
<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem}input,textarea{width:100%;padding:.6rem;margin:.4rem 0 1rem;box-sizing:border-box}button{padding:.7rem 1.2rem;cursor:pointer}</style>
</head>
<body>
<h2>JobPilot AI — LinkedIn Post Intake</h2>
<form id="f">
  <label>LinkedIn Post URL *</label>
  <input id="url" required placeholder="https://www.linkedin.com/posts/..." />
  <label>Company (optional)</label>
  <input id="company" placeholder="e.g. Acme Tech" />
  <label>Designation (optional)</label>
  <input id="designation" placeholder="e.g. .NET Developer" />
  <label>Post Text / Job Description *</label>
  <textarea id="text" rows="7" required placeholder="Paste the LinkedIn post content here..."></textarea>
  <button type="submit">Evaluate &amp; Save</button>
</form>
<pre id="out"></pre>
<script>
document.getElementById('f').onsubmit = async (e) => {
  e.preventDefault();
  const r = await fetch('/api/linkedin/intake', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      post_url: document.getElementById('url').value,
      company: document.getElementById('company').value || null,
      designation: document.getElementById('designation').value || null,
      post_text: document.getElementById('text').value
    })
  });
  document.getElementById('out').textContent = JSON.stringify(await r.json(), null, 2);
};
</script>
</body></html>"""
