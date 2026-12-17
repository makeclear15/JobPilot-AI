"""4-hour catch-up scheduler: runs discovery on startup/interval if >= 4h since last run."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

from app.core.config import get_settings
from app.db.sqlite_store import SQLiteStore
from app.models.job import EligibilityDecision
from app.models.profile import CandidateProfile, DEFAULT_PROFILE
from app.services.approval_service import send_matching_jobs_summary
from app.services.discovery_engine import build_default_sources, run_discovery_cycle
from app.services.eligibility_engine import evaluate_eligibility
from app.services.fingerprint import compute_cross_portal_key
from app.services.gemini_matcher import evaluate_with_gemini_and_retry
from app.services.hr_research import research_hr_contact
from app.services.sheets_tracker import GoogleSheetsTracker

STATE_FILE_DEFAULT = Path(__file__).resolve().parent.parent / "last_automation_run.json"
INTERVAL_HOURS = 4


def should_run_now(state_file: Path, now: Optional[datetime] = None, interval_hours: int = INTERVAL_HOURS) -> bool:
    """Return True if no prior run exists or >= interval_hours have elapsed since last run."""
    current = now or datetime.now(timezone.utc)
    if not state_file.exists():
        return True
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        last_str = data.get("last_run_at")
        if not last_str:
            return True
        last_dt = datetime.fromisoformat(last_str)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        return (current - last_dt) >= timedelta(hours=interval_hours)
    except Exception:
        return True


def record_last_run(state_file: Path, run_id: str, now: Optional[datetime] = None) -> None:
    current = now or datetime.now(timezone.utc)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({"last_run_at": current.isoformat(), "last_run_id": run_id}, indent=2),
        encoding="utf-8",
    )


def send_telegram_summary(bot_token: str, chat_id: str, text: str) -> bool:
    if not bot_token or not chat_id:
        return False
    resp = httpx.post(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        json={"chat_id": chat_id, "text": text[:4000]},
        timeout=10,
    )
    return resp.status_code == 200 and resp.json().get("ok", False)


def _load_live_profile(store: SQLiteStore) -> CandidateProfile:
    if hasattr(store, "load_profile"):
        raw = store.load_profile()
        if isinstance(raw, CandidateProfile):
            return raw
        if isinstance(raw, dict):
            try:
                return CandidateProfile(**raw)
            except Exception:
                return DEFAULT_PROFILE
    return DEFAULT_PROFILE


def run_if_due(
    state_file: Path = STATE_FILE_DEFAULT,
    now: Optional[datetime] = None,
    force: bool = False,
    runner_fn: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Execute discovery if >= 4 hours elapsed (or force=True), otherwise skip."""
    current = now or datetime.now(timezone.utc)
    if not force and not should_run_now(state_file, current):
        return {"status": "skipped", "reason": "Less than 4 hours since last run."}

    if runner_fn is not None:
        out = runner_fn()
        record_last_run(state_file, out.get("run_id", "RUN-CUSTOM"), current)
        return {"status": "ran", **out}

    settings = get_settings()
    db_path = settings.database_url.replace("sqlite:///", "") if settings.database_url.startswith("sqlite:///") else "jobpilot.db"
    store = SQLiteStore(db_path=db_path)
    sheets = GoogleSheetsTracker(settings.google_sheets_credentials_path, settings.google_sheet_id)
    profile = _load_live_profile(store)
    new_matching_jobs: List[Dict[str, Any]] = []

    def _intake(job):
        elig = evaluate_eligibility(job, profile)
        cross_key = compute_cross_portal_key(job.company, job.job_title)
        existing = store.find_existing_job(elig.fingerprint, cross_key)
        scoring = None
        if not existing and elig.decision in (EligibilityDecision.ACCEPT, EligibilityDecision.REVIEW):
            scoring, _, _ = evaluate_with_gemini_and_retry(
                job,
                profile,
                settings.gemini_api_key,
                settings.gemini_model,
                settings.score_threshold,
                groq_api_key=settings.groq_api_key,
                groq_model=settings.groq_model,
            )
        jid = f"JOB-{uuid.uuid4().hex[:8].upper()}"
        record = {
            "job_id": jid,
            "fingerprint": elig.fingerprint,
            "cross_portal_key": compute_cross_portal_key(job.company, job.job_title),
            "company": job.company,
            "job_title": job.job_title,
            "job_description": job.job_description,
            "job_location": job.job_location,
            "experience_required": job.experience_text or "",
            "salary_range": "",
            "job_source": job.job_source,
            "source_url": job.source_url,
            "posted_date": job.posted_at.isoformat() if job.posted_at else "",
            "match_score": scoring.match_score if scoring else None,
            "confidence_score": scoring.confidence_score if scoring else None,
            "ai_explanation": "; ".join(scoring.reasons_for_recommendation) if scoring else "; ".join(elig.reasons),
            "eligibility_status": elig.decision.value,
            "job_processing_status": "READY_FOR_HR_RESEARCH" if (scoring and scoring.proceed_to_hr_research) else "FILTERED",
        }
        res = store.upsert_job_opportunity(record)
        record["job_id"] = res["job_id"]
        if res["action"] == "inserted":
            sheets.upsert_job_opportunity(record)
            if scoring and scoring.match_score > 7.0:
                new_matching_jobs.append(dict(record))
            if scoring and scoring.proceed_to_hr_research:
                hr = research_hr_contact(res["job_id"], job)
                hr_record = {
                    "job_id": hr.job_id,
                    "company": hr.company,
                    "recruiter_name": hr.recruiter_name,
                    "hr_email": hr.hr_email,
                    "verification_status": hr.verification_status.value,
                    "evidence_url": hr.evidence_url,
                    "research_date": hr.research_date,
                }
                store.save_hr_contact(hr_record)
                sheets.upsert_hr_contact(hr_record)

        class _Out:
            storage_action = res["action"]
            eligibility = elig
        _Out.scoring = scoring
        return _Out

    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
    send_telegram_summary(settings.telegram_bot_token, settings.telegram_chat_id, "JobPilot AI Automation Started")
    sources = build_default_sources(
        use_mock_feeds=False,
        gmail_credentials_path=settings.gmail_credentials_path,
        adzuna_app_id=settings.adzuna_app_id,
        adzuna_app_key=settings.adzuna_app_key,
        jooble_api_key=settings.jooble_api_key,
        jooble_country=settings.jooble_country,
        watchlist=store.list_watchlist(only_enabled=True),
    )
    report = run_discovery_cycle(sources, _intake, run_id=run_id)
    send_telegram_summary(settings.telegram_bot_token, settings.telegram_chat_id, "JobPilot AI Automation Stopped")
    exec_status = "COMPLETED" if not report.inaccessible_sources else "COMPLETED_WITH_WARNINGS"
    err_details = f"{len(report.inaccessible_sources)} inaccessible sources" if report.inaccessible_sources else ""
    store.log_automation_run(
        execution_id=run_id,
        workflow_name="automation_2_scheduled_4h",
        start_time=report.started_at,
        end_time=report.finished_at,
        execution_status=exec_status,
        error_details=err_details,
    )
    sheets.append_automation_log(
        {
            "execution_id": run_id,
            "workflow_name": "automation_2_scheduled_4h",
            "start_time": report.started_at,
            "end_time": report.finished_at,
            "execution_status": exec_status,
            "error_details": err_details,
        }
    )
    record_last_run(state_file, run_id, current)

    all_jobs = store.list_jobs()
    approvals = store.list_email_approvals()
    contacts = store.list_hr_contacts()
    stats_line = (
        f"JobPilot AI – Run & Daily Report ({run_id})\n"
        f"- Jobs fetched: {report.jobs_fetched} (New: {report.jobs_inserted} | Duplicates: {report.jobs_merged})\n"
        f"- Rejected this run: {report.jobs_rejected} | Score > 7.0: {report.jobs_above_threshold}\n"
        f"- Total discovered: {len(all_jobs)} | Verified HR contacts: {len([c for c in contacts if c['verification_status'] == 'Verified'])}\n"
        f"- Pending approvals: {len([a for a in approvals if a['approval_status'] == 'PENDING'])} | Sent: {len([a for a in approvals if a.get('gmail_message_id')])}"
    )
    send_telegram_summary(settings.telegram_bot_token, settings.telegram_chat_id, stats_line)
    if new_matching_jobs:
        send_matching_jobs_summary(
            new_matching_jobs,
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            deliver_live=True,
            run_id=run_id,
        )
    store.close()
    return {
        "status": "ran",
        "run_id": run_id,
        "jobs_fetched": report.jobs_fetched,
        "jobs_inserted": report.jobs_inserted,
        "matching_jobs": new_matching_jobs,
    }


if __name__ == "__main__":
    print(json.dumps(run_if_due()))
