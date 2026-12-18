"""Human approval workflow, Telegram summary/drill-down sender, and inline callback handler."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
from pydantic import BaseModel

from app.core.http_retry import request_with_retry
from app.core.logging import get_logger, log_error
from app.db.sqlite_store import SQLiteStore
from app.models.job import JobOpportunityInput, ScoringResult
from app.models.profile import CandidateProfile, DEFAULT_PROFILE
from app.services.email_generator import generate_application_email
from app.services.gmail_service import send_approved_email

logger = get_logger("services.approval_service")

APPROVAL_ACTIONS: List[str] = [
    "APPROVE AND SEND",
    "REJECT",
    "EDIT EMAIL",
    "VIEW JOB DETAILS",
    "SAVE FOR LATER",
]

_DEFAULT_RESUMES_DIR = Path(__file__).resolve().parents[2] / "resumes"


class TelegramApprovalCard(BaseModel):
    job_id: str
    message_text: str
    actions: List[str]
    delivery_mode: str
    delivered: bool = False


def build_approval_expiry_iso(hours: int = 24) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _has_valid_hr_contact(hr_contact: Optional[Dict[str, Any]]) -> bool:
    if not hr_contact:
        return False
    email = str(hr_contact.get("hr_email") or "").strip()
    verif = str(hr_contact.get("verification_status") or "").strip().upper()
    return bool(email) and verif not in ("UNAVAILABLE", "NOT_FOUND", "NONE")


def _coerce_profile(raw_profile: Any) -> CandidateProfile:
    if isinstance(raw_profile, CandidateProfile):
        return raw_profile
    if isinstance(raw_profile, dict):
        try:
            return CandidateProfile(**raw_profile)
        except Exception as exc:
            log_error(logger, "coerce_profile", exc, warn_only=True)
            return DEFAULT_PROFILE
    return DEFAULT_PROFILE


def _sync_sheets_safe(sheets_tracker: Any, method_name: str, record: Optional[Dict[str, Any]]) -> None:
    if sheets_tracker is None or not record:
        return
    fn = getattr(sheets_tracker, method_name, None)
    if callable(fn):
        try:
            fn(record)
        except Exception as exc:
            log_error(logger, f"sheets_sync:{method_name}", exc, context_id=str(record.get("job_id") or ""), warn_only=True)


def send_matching_jobs_summary(
    jobs: List[Dict[str, Any]],
    bot_token: str = "",
    chat_id: str = "",
    deliver_live: bool = False,
    run_id: str = "",
    header_note: str = "",
) -> Dict[str, Any]:
    """Send interactive Matching Jobs summary for newly discovered >7.0 jobs with numbered buttons."""
    matching = [j for j in jobs if float(j.get("match_score") or 0.0) > 7.0]
    title = f"Matching Jobs ({run_id})" if run_id else "Matching Jobs"
    lines: List[str] = [title]
    if header_note:
        lines.append(header_note)

    inline_keyboard: List[List[Dict[str, str]]] = []
    if not matching:
        lines.append("No new matching jobs scoring > 7.0 in this cycle.")
    else:
        lines.append("")
        for idx, job in enumerate(matching, start=1):
            role = str(job.get("job_title") or "Role").strip()
            company = str(job.get("company") or "Company").strip()
            score = job.get("match_score")
            jid = str(job.get("job_id") or "").strip()
            lines.append(f"{idx}. {role} - {company} ({score}/10)")
            btn_label = f"{idx}. {role} - {company}"[:60]
            inline_keyboard.append([{"text": btn_label, "callback_data": f"view_match:{idx}:{jid}"}])

    text = "\n".join(lines)
    delivered = False
    if deliver_live and bot_token and chat_id:
        payload: Dict[str, Any] = {"chat_id": chat_id, "text": text[:4000]}
        if inline_keyboard:
            payload["reply_markup"] = {"inline_keyboard": inline_keyboard}
        resp = httpx.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json=payload,
            timeout=10,
        )
        delivered = resp.status_code == 200 and resp.json().get("ok", False)

    return {
        "message_text": text,
        "inline_keyboard": inline_keyboard,
        "count": len(matching),
        "delivered": delivered,
    }


def build_match_detail_card(
    job_id: str,
    job_record: Dict[str, Any],
    hr_contact: Optional[Dict[str, Any]] = None,
    index: int = 1,
    bot_token: str = "",
    chat_id: str = "",
    deliver_live: bool = False,
) -> Dict[str, Any]:
    """Build (and optionally send) the `-> N.` detail card when a Matching Jobs button is clicked."""
    has_hr = _has_valid_hr_contact(hr_contact)
    title = job_record.get("job_title") or "Unspecified"
    score = job_record.get("match_score")
    company = job_record.get("company") or "Unspecified"
    explanation = job_record.get("ai_explanation") or "No explanation available."
    source_url = str(job_record.get("source_url") or "").strip()

    lines = [
        f"-> {index}.",
        f"Title: {title}",
        f"Score ({score}/10)",
        f"Company: {company}",
        f"AI Explanation: {explanation}",
    ]

    if has_hr:
        inline_keyboard = [
            [
                {"text": "Approve", "callback_data": f"match_approve:{job_id}"},
                {"text": "Reject", "callback_data": f"match_reject:{job_id}"},
            ]
        ]
    else:
        lines.append("No HR Contact")
        apply_btn: Dict[str, str] = (
            {"text": "Apply Link", "url": source_url}
            if source_url.startswith(("http://", "https://"))
            else {"text": "Apply Link", "callback_data": f"apply_link:{job_id}"}
        )
        inline_keyboard = [
            [
                apply_btn,
                {"text": "Reject", "callback_data": f"match_reject:{job_id}"},
            ]
        ]

    text = "\n".join(lines)
    delivered = False
    if deliver_live and bot_token and chat_id:
        resp = httpx.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text[:4000],
                "reply_markup": {"inline_keyboard": inline_keyboard},
            },
            timeout=10,
        )
        delivered = resp.status_code == 200 and resp.json().get("ok", False)

    return {
        "job_id": job_id,
        "index": index,
        "has_hr_contact": has_hr,
        "message_text": text,
        "inline_keyboard": inline_keyboard,
        "delivered": delivered,
    }


def build_telegram_approval_card(
    job_id: str,
    job_record: Dict[str, Any],
    hr_contact: Dict[str, Any],
    email_draft: Dict[str, Any],
    bot_token: str = "",
    chat_id: str = "",
    deliver_live: bool = False,
    cover_letter_pdf_path: str = "",
) -> TelegramApprovalCard:
    """Build (and optionally send) the human-approval notification card with inline buttons."""
    cover_line = (
        f"Cover Letter PDF: {Path(cover_letter_pdf_path).name}\n"
        if cover_letter_pdf_path
        else ""
    )
    text = (
        f"JobPilot AI Approval Request ({job_id})\n"
        f"Company: {job_record.get('company')}\n"
        f"Position: {job_record.get('job_title')}\n"
        f"Location: {job_record.get('job_location') or 'Unspecified'}\n"
        f"Experience: {job_record.get('experience_required') or 'Unspecified'}\n"
        f"Match Score: {job_record.get('match_score')}/10\n"
        f"AI Explanation: {job_record.get('ai_explanation')}\n"
        f"HR Contact: {hr_contact.get('hr_email')} ({hr_contact.get('verification_status')})\n"
        f"Job URL: {job_record.get('source_url')}\n"
        f"{cover_line}"
        f"Subject: {email_draft.get('email_subject')}\n\n"
        f"Email Preview:\n{email_draft.get('email_body')}"
    )
    mode = "live_ready" if (bot_token and chat_id) else "mock"
    delivered = False
    if deliver_live and bot_token and chat_id:
        resp = httpx.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text[:4000],
                "reply_markup": {
                    "inline_keyboard": [
                        [
                            {"text": "APPROVE AND SEND", "callback_data": f"approve:{job_id}"},
                            {"text": "REJECT", "callback_data": f"reject:{job_id}"},
                        ],
                        [
                            {"text": "EDIT EMAIL", "callback_data": f"edit:{job_id}"},
                            {"text": "SAVE FOR LATER", "callback_data": f"later:{job_id}"},
                        ],
                    ]
                },
            },
            timeout=10,
        )
        delivered = resp.status_code == 200 and resp.json().get("ok", False)
    return TelegramApprovalCard(
        job_id=job_id,
        message_text=text,
        actions=APPROVAL_ACTIONS,
        delivery_mode=mode,
        delivered=delivered,
    )


def handle_telegram_callback_data(
    store: SQLiteStore,
    callback_data: str,
    dry_run: bool = True,
    gmail_credentials_path: str = "",
    gmail_send_fn: Optional[Callable[[str, str, str, Any], str]] = None,
    bot_token: str = "",
    chat_id: str = "",
    deliver_live: bool = False,
    gemini_api_key: Optional[str] = None,
    gemini_model: str = "gemini-3.5-flash-lite",
    resume_pdf_path: str = "",
    sheets_tracker: Optional[Any] = None,
) -> Dict[str, Any]:
    """Process one inline button action (`view_match:`, `match_approve:`, `approve:`, `reject:`, etc.)."""
    if ":" not in callback_data:
        return {"status": "ignored", "reason": "Unknown callback format"}
    action, payload = callback_data.split(":", 1)

    if action == "view_match":
        index = 1
        job_id = payload
        if ":" in payload:
            maybe_idx, maybe_jid = payload.split(":", 1)
            if maybe_idx.isdigit():
                index = int(maybe_idx)
                job_id = maybe_jid

        job_rec = store.get_job_opportunity(job_id)
        if not job_rec:
            return {"action": "view_match", "job_id": job_id, "status": "not_found"}

        store.mark_job_viewed(job_id)
        updated_job = store.get_job_opportunity(job_id) or job_rec
        _sync_sheets_safe(sheets_tracker, "upsert_job_opportunity", updated_job)

        hr_contact = store.get_hr_contact(job_id)
        card = build_match_detail_card(
            job_id=job_id,
            job_record=updated_job,
            hr_contact=hr_contact,
            index=index,
            bot_token=bot_token,
            chat_id=chat_id,
            deliver_live=deliver_live,
        )
        return {"action": "view_match", "status": "detail_sent", **card}

    if action == "match_approve":
        job_id = payload
        job_rec = store.get_job_opportunity(job_id)
        if not job_rec:
            return {"action": "match_approve", "job_id": job_id, "status": "not_found"}

        hr_contact = store.get_hr_contact(job_id)
        if not _has_valid_hr_contact(hr_contact):
            return {
                "action": "match_approve",
                "job_id": job_id,
                "status": "no_hr_contact",
                "reason": "No HR contact available for email generation.",
            }

        profile = _coerce_profile(store.load_profile() if hasattr(store, "load_profile") else DEFAULT_PROFILE)
        job_input = JobOpportunityInput(
            company=str(job_rec.get("company") or ""),
            job_title=str(job_rec.get("job_title") or ""),
            job_description=str(job_rec.get("job_description") or ""),
            job_location=str(job_rec.get("job_location") or ""),
            experience_text=str(job_rec.get("experience_required") or ""),
            job_source=str(job_rec.get("job_source") or ""),
            source_url=str(job_rec.get("source_url") or ""),
        )
        scoring_input = ScoringResult(
            match_score=float(job_rec.get("match_score") or 0.0),
            confidence_score=float(job_rec.get("confidence_score") or 0.8),
            reasons_for_recommendation=[str(job_rec.get("ai_explanation") or "")],
            matching_skills=[],
            proceed_to_hr_research=True,
        )
        effective_key = os.getenv("GEMINI_API_KEY", "") if gemini_api_key is None else gemini_api_key
        draft = generate_application_email(
            job_id=job_id,
            job=job_input,
            scoring=scoring_input,
            recipient_email=str(hr_contact["hr_email"]),  # type: ignore[index]
            profile=profile,
            gemini_api_key=effective_key,
            gemini_model=gemini_model,
        )
        effective_resume = resume_pdf_path or str(_DEFAULT_RESUMES_DIR / draft.recommended_resume_version)
        store.save_email_draft(
            job_id=job_id,
            recipient=draft.recipient,
            subject=draft.subject,
            body=draft.body,
            attachment_version=effective_resume,
            approval_expiry=build_approval_expiry_iso(),
            cover_letter_text=draft.cover_letter,
            cover_letter_path=draft.cover_letter_pdf_path,
        )

        approval_rec = store.get_email_approval(job_id) or {
            "job_id": job_id,
            "recipient": draft.recipient,
            "email_subject": draft.subject,
            "email_body": draft.body,
            "attachment_version": effective_resume,
            "cover_letter_path": draft.cover_letter_pdf_path,
            "approval_status": "PENDING_APPROVAL",
        }
        _sync_sheets_safe(sheets_tracker, "upsert_email_approval", approval_rec)
        _sync_sheets_safe(sheets_tracker, "upsert_job_opportunity", store.get_job_opportunity(job_id))

        card = build_telegram_approval_card(
            job_id=job_id,
            job_record=job_rec,
            hr_contact=hr_contact,  # type: ignore[arg-type]
            email_draft=approval_rec,
            bot_token=bot_token,
            chat_id=chat_id,
            deliver_live=deliver_live,
            cover_letter_pdf_path=draft.cover_letter_pdf_path,
        )
        return {
            "action": "match_approve",
            "job_id": job_id,
            "status": "approval_card_sent",
            "subject": draft.subject,
            "cover_letter_pdf_path": draft.cover_letter_pdf_path,
            "delivered": card.delivered,
            "card": card.model_dump(),
        }

    if action == "approve":
        job_id = payload
        app_res = store.approve_email(job_id)
        if app_res.get("status") != "APPROVED":
            return {"action": "approve", "job_id": job_id, **app_res}

        attachment_list: Optional[List[str]] = None
        approval = store.get_email_approval(job_id) or {}
        cl_path = approval.get("cover_letter_path") or approval.get("cover_letter_pdf_path") or ""
        att_ver = approval.get("attachment_version") or ""
        if resume_pdf_path or cl_path:
            attachment_list = [p for p in [resume_pdf_path or att_ver, cl_path] if p]

        send_res = send_approved_email(
            store,
            job_id,
            dry_run=dry_run,
            gmail_send_fn=gmail_send_fn,
            credentials_path=gmail_credentials_path,
            attachment_paths=attachment_list,
        )
        if send_res.get("status") in ("sent", "dry_run_sent"):
            store.update_apply_status(job_id, "Applied")
            job_rec = store.get_job_opportunity(job_id)
            if job_rec:
                tracking_rec = {
                    "job_id": job_id,
                    "company": job_rec.get("company", ""),
                    "job_title": job_rec.get("job_title", ""),
                    "application_status": "MAIL_SENT" if not dry_run else "DRY_RUN_SENT",
                    "applied_date": datetime.now(timezone.utc).isoformat(),
                    "hr_contact_email": approval.get("recipient", ""),
                }
                store.upsert_application_tracking(tracking_rec)
                _sync_sheets_safe(sheets_tracker, "upsert_application_tracking", tracking_rec)
                _sync_sheets_safe(sheets_tracker, "upsert_job_opportunity", store.get_job_opportunity(job_id))
            _sync_sheets_safe(sheets_tracker, "upsert_email_approval", store.get_email_approval(job_id))

        return {"action": "approve", "job_id": job_id, **send_res}

    if action in ("reject", "match_reject"):
        job_id = payload
        existing_approval = store.get_email_approval(job_id)
        res = store.reject_email(job_id) if existing_approval else {"status": "REJECTED"}
        if store.get_job_opportunity(job_id):
            store.update_apply_status(job_id, "Rejected")
            _sync_sheets_safe(sheets_tracker, "upsert_job_opportunity", store.get_job_opportunity(job_id))
        if existing_approval:
            _sync_sheets_safe(sheets_tracker, "upsert_email_approval", store.get_email_approval(job_id))
        return {"action": action, "job_id": job_id, **res}

    if action == "apply_link":
        job_id = payload
        if store.get_job_opportunity(job_id):
            store.update_apply_status(job_id, "Apply button clicked")
            _sync_sheets_safe(sheets_tracker, "upsert_job_opportunity", store.get_job_opportunity(job_id))
        return {"action": "apply_link", "job_id": job_id, "status": "apply_clicked"}

    if action == "edit":
        return {
            "action": "edit",
            "job_id": payload,
            "status": "pending_edit",
            "message": f"Open Approval Center in http://localhost:5173/ to edit {payload}.",
        }

    if action == "later":
        return {"action": "later", "job_id": payload, "status": "saved_for_later"}

    return {"status": "ignored", "reason": f"Unsupported action: {action}"}


def poll_telegram_callbacks_once(
    store: SQLiteStore,
    bot_token: str,
    chat_id: str,
    offset: int = 0,
    dry_run: bool = True,
    gmail_credentials_path: str = "",
    gemini_api_key: Optional[str] = None,
    gemini_model: str = "gemini-3.5-flash-lite",
    resume_pdf_path: str = "",
    sheets_tracker: Optional[Any] = None,
) -> tuple[int, List[Dict[str, Any]]]:
    """Poll Telegram getUpdates once for inline button clicks from the authorized chat_id."""
    if not bot_token or not chat_id:
        return offset, []

    try:
        resp = request_with_retry(
            "GET",
            f"https://api.telegram.org/bot{bot_token}/getUpdates",
            max_attempts=2,
            params={"offset": offset, "timeout": 1, "allowed_updates": '["callback_query"]'},
            timeout=10,
        )
    except Exception as exc:  # noqa: BLE001
        log_error(logger, "telegram_get_updates", exc, warn_only=True)
        return offset, []
    if resp.status_code != 200:
        logger.warning("op=telegram_get_updates | status=%d", resp.status_code)
        return offset, []

    data = resp.json()
    results: List[Dict[str, Any]] = []
    next_offset = offset

    for upd in data.get("result", []):
        next_offset = max(next_offset, upd["update_id"] + 1)
        cq = upd.get("callback_query")
        if not cq:
            continue
        from_chat = str(cq.get("message", {}).get("chat", {}).get("id", ""))
        if from_chat != str(chat_id):
            continue

        outcome = handle_telegram_callback_data(
            store,
            cq.get("data", ""),
            dry_run=dry_run,
            gmail_credentials_path=gmail_credentials_path,
            bot_token=bot_token,
            chat_id=chat_id,
            deliver_live=True,
            gemini_api_key=gemini_api_key,
            gemini_model=gemini_model,
            resume_pdf_path=resume_pdf_path,
            sheets_tracker=sheets_tracker,
        )
        results.append(outcome)

        try:
            request_with_retry(
                "POST",
                f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery",
                max_attempts=2,
                json={"callback_query_id": cq["id"], "text": f"{outcome.get('action', 'done')}: {outcome.get('status')}"},
                timeout=10,
            )
        except Exception as exc:  # noqa: BLE001
            log_error(logger, "telegram_answer_callback", exc, context_id=str(outcome.get("job_id") or ""), warn_only=True)

        # Rich card actions already post their own interactive cards on success
        if outcome.get("status") not in ("detail_sent", "approval_card_sent"):
            try:
                request_with_retry(
                    "POST",
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    max_attempts=2,
                    json={
                        "chat_id": chat_id,
                        "text": f"JobPilot AI [{outcome.get('job_id')}]: {outcome.get('action')} -> {outcome.get('status')}",
                    },
                    timeout=10,
                )
            except Exception as exc:  # noqa: BLE001
                log_error(logger, "telegram_send_outcome", exc, context_id=str(outcome.get("job_id") or ""), warn_only=True)

    return next_offset, results
