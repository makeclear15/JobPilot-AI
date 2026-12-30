"""Safe Gmail sender & OAuth client with strict approval verification, dry-run mode, and failure locking."""

import base64
import json
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

from app.core.logging import get_logger, log_error
from app.db.sqlite_store import SQLiteStore

logger = get_logger("services.gmail_service")


class GmailAuthError(RuntimeError):
    """Raised when Gmail OAuth token is missing, expired, or revoked (requires re-authorization)."""


def _is_invalid_grant_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "invalid_grant" in text or "expired or revoked" in text

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.readonly",
]

_DEFAULT_RESUMES_DIR = Path(__file__).resolve().parents[2] / "resumes"


def _normalize_attachment_paths(
    attachment_path: Union[str, Sequence[str], None] = "",
    attachment_paths: Optional[Sequence[str]] = None,
) -> List[str]:
    """Normalize single path, delimited string, JSON list, or sequence into deduplicated file paths."""
    raw_items: List[str] = []

    def _collect(val: Any) -> None:
        if not val:
            return
        if isinstance(val, (list, tuple, set)):
            for item in val:
                _collect(item)
            return
        if isinstance(val, Path):
            raw_items.append(str(val))
            return
        s = str(val).strip()
        if not s:
            return
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    _collect(parsed)
                    return
            except Exception:
                pass
        for sep in ("|", ";"):
            if sep in s:
                for part in s.split(sep):
                    if part.strip():
                        raw_items.append(part.strip())
                return
        raw_items.append(s)

    if attachment_paths is not None:
        _collect(list(attachment_paths))
    _collect(attachment_path)

    deduped: List[str] = []
    seen = set()
    for item in raw_items:
        resolved = item
        p = Path(item)
        if not p.exists() and not p.is_absolute():
            candidate = _DEFAULT_RESUMES_DIR / p.name
            if candidate.exists():
                resolved = str(candidate)
        if resolved not in seen:
            seen.add(resolved)
            deduped.append(resolved)
    return deduped


def _attach_pdf_files(msg: EmailMessage, paths: Sequence[str]) -> List[str]:
    attached: List[str] = []
    for raw_path in paths:
        p = Path(raw_path)
        if p.exists() and p.is_file():
            data = p.read_bytes()
            out_name = "Dinesh_Cover_letter.pdf" if p.name.startswith("Cover_Letter_") else p.name
            msg.add_attachment(data, maintype="application", subtype="pdf", filename=out_name)
            attached.append(str(p))
    return attached


def _resolve_token_file(credentials_path: str, token_path: str = "gmail-token.json") -> Optional[Path]:
    """Locate an existing Gmail OAuth token file from explicit path or alongside credentials_path."""
    token_file = Path(token_path)
    if token_file.exists() and token_file.is_file():
        return token_file
    if credentials_path:
        alt_token = Path(credentials_path).parent / "gmail-token.json"
        if alt_token.exists() and alt_token.is_file():
            return alt_token
    return None


def _load_refreshed_credentials(credentials_path: str, token_path: str = "gmail-token.json"):
    """Load OAuth credentials and refresh access token if expired, raising GmailAuthError on invalid_grant."""
    from google.auth.exceptions import RefreshError  # type: ignore
    from google.auth.transport.requests import Request  # type: ignore
    from google.oauth2.credentials import Credentials  # type: ignore

    token_file = _resolve_token_file(credentials_path, token_path)
    if not token_file:
        raise GmailAuthError(
            "Gmail OAuth token not found. Run 'python backend/scripts/auth_gmail.py' locally "
            "to authorize in browser and update GMAIL_TOKEN_B64 on Render."
        )

    try:
        creds = Credentials.from_authorized_user_file(str(token_file), GMAIL_SCOPES)
    except Exception as exc:
        raise GmailAuthError(
            f"Gmail OAuth token file is unreadable ({exc}). Re-run 'python backend/scripts/auth_gmail.py'."
        ) from exc

    if creds.expired or not creds.valid:
        if not creds.refresh_token:
            raise GmailAuthError(
                "Gmail OAuth token has no refresh_token. Run 'python backend/scripts/auth_gmail.py' "
                "to re-authorize with offline access and update GMAIL_TOKEN_B64 on Render."
            )
        try:
            creds.refresh(Request())
            token_file.write_text(creds.to_json(), encoding="utf-8")
        except RefreshError as exc:
            raise GmailAuthError(
                "Gmail OAuth token has expired or been revoked (invalid_grant). "
                "Run 'python backend/scripts/auth_gmail.py' locally to re-authorize and update GMAIL_TOKEN_B64 on Render."
            ) from exc
        except Exception as exc:
            if _is_invalid_grant_error(exc):
                raise GmailAuthError(
                    "Gmail OAuth token has expired or been revoked (invalid_grant). "
                    "Run 'python backend/scripts/auth_gmail.py' locally to re-authorize and update GMAIL_TOKEN_B64 on Render."
                ) from exc
            raise
    return creds, token_file


def check_gmail_auth_status(credentials_path: str, token_path: str = "gmail-token.json") -> Dict[str, Any]:
    """Return non-throwing Gmail OAuth health status for diagnostics and UI indicators."""
    creds_configured = bool(credentials_path and Path(credentials_path).exists())
    token_file = _resolve_token_file(credentials_path, token_path)
    if not token_file:
        return {
            "connected": False,
            "status": "not_configured",
            "credentials_configured": creds_configured,
            "has_refresh_token": False,
            "message": "Gmail OAuth token not found. Run backend/scripts/auth_gmail.py to authorize.",
        }
    try:
        creds, resolved = _load_refreshed_credentials(credentials_path, token_path)
        return {
            "connected": True,
            "status": "ok",
            "credentials_configured": creds_configured,
            "has_refresh_token": bool(creds.refresh_token),
            "expiry": creds.expiry.isoformat() if creds.expiry else None,
            "token_path": str(resolved),
            "message": "Gmail OAuth token is valid.",
        }
    except GmailAuthError as exc:
        return {
            "connected": False,
            "status": "expired_or_revoked",
            "credentials_configured": creds_configured,
            "has_refresh_token": False,
            "token_path": str(token_file),
            "message": str(exc),
        }
    except Exception as exc:
        return {
            "connected": False,
            "status": "error",
            "credentials_configured": creds_configured,
            "has_refresh_token": False,
            "token_path": str(token_file),
            "message": str(exc),
        }


def load_gmail_service(credentials_path: str, token_path: str = "gmail-token.json"):
    """Load an authenticated Gmail API service from an existing OAuth token."""
    from googleapiclient.discovery import build  # type: ignore

    creds, _ = _load_refreshed_credentials(credentials_path, token_path)
    return build("gmail", "v1", credentials=creds)


def create_gmail_draft(
    credentials_path: str,
    recipient: str,
    subject: str,
    body: str,
    attachment_path: Union[str, Sequence[str]] = "",
    attachment_paths: Optional[Sequence[str]] = None,
) -> str:
    """Create a Gmail draft (safe; does not send) supporting one or more PDF attachments."""
    service = load_gmail_service(credentials_path)
    msg = EmailMessage()
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    resolved = _normalize_attachment_paths(attachment_path, attachment_paths)
    _attach_pdf_files(msg, resolved)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    created = service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
    return created["id"]


def send_gmail_message(
    credentials_path: str,
    recipient: str,
    subject: str,
    body: str,
    attachment_path: Union[str, Sequence[str]] = "",
    attachment_paths: Optional[Sequence[str]] = None,
) -> str:
    """Send an approved email via Gmail API supporting one or more PDF attachments."""
    service = load_gmail_service(credentials_path)
    msg = EmailMessage()
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    resolved = _normalize_attachment_paths(attachment_path, attachment_paths)
    _attach_pdf_files(msg, resolved)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    sent = service.users().messages().send(userId="me", body={"raw": raw}).execute()
    return sent["id"]


def send_approved_email(
    store: SQLiteStore,
    job_id: str,
    dry_run: bool = True,
    gmail_send_fn: Optional[Callable[[str, str, str, Any], str]] = None,
    credentials_path: str = "",
    attachment_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Send an email ONLY if explicitly APPROVED, not expired, and not already sent or failed-locked.
    Attaches both resume and cover letter PDFs when available, and locks on failure.
    """
    approval = store.get_email_approval(job_id)
    if not approval:
        return {"status": "blocked", "reason": "No email draft found for job."}

    status = approval["approval_status"]
    if status == "REJECTED":
        return {"status": "blocked", "reason": "Email was rejected by user."}
    if status == "SEND_FAILED_LOCKED":
        return {"status": "blocked", "reason": "Previous send failed; locked to prevent blind resending."}
    if status != "APPROVED":
        return {"status": "blocked", "reason": f"Explicit approval required (current status: {status})."}

    if approval.get("gmail_message_id"):
        return {"status": "blocked", "reason": "Email already sent; duplicate send prevented."}

    combined_attachments = _normalize_attachment_paths(
        [
            approval.get("attachment_version") or "",
            approval.get("cover_letter_path") or approval.get("cover_letter_pdf_path") or "",
        ],
        attachment_paths=attachment_paths,
    )

    if dry_run:
        msg_id = f"dryrun-{job_id}"
        store.mark_email_sent(job_id, msg_id)
        return {"status": "dry_run_sent", "gmail_message_id": msg_id, "attachments": combined_attachments}

    sender = gmail_send_fn
    if sender is None:
        if not credentials_path:
            return {"status": "blocked", "reason": "Live Gmail OAuth sender not configured."}
        sender = lambda to, subj, body, att: send_gmail_message(
            credentials_path,
            to,
            subj,
            body,
            attachment_paths=att if isinstance(att, (list, tuple)) else ([att] if att else []),
        )

    att_arg: Any
    if len(combined_attachments) > 1:
        att_arg = combined_attachments
    elif len(combined_attachments) == 1:
        att_arg = combined_attachments[0]
    else:
        att_arg = ""

    try:
        msg_id = sender(
            approval["recipient"],
            approval["email_subject"],
            approval["email_body"],
            att_arg,
        )
        store.mark_email_sent(job_id, msg_id)
        return {"status": "sent", "gmail_message_id": msg_id, "attachments": combined_attachments}
    except GmailAuthError as exc:
        # Auth failed before any Gmail send API request was made; keep approval unlocked for retry after re-auth.
        log_error(logger, "send_approved_email_auth", exc, context_id=job_id, warn_only=True)
        return {"status": "send_failed", "error_code": "gmail_auth_required", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001
        if _is_invalid_grant_error(exc):
            msg = (
                "Gmail OAuth token has expired or been revoked (invalid_grant). "
                "Run 'python backend/scripts/auth_gmail.py' locally to re-authorize and update GMAIL_TOKEN_B64 on Render."
            )
            log_error(logger, "send_approved_email_auth", exc, context_id=job_id, warn_only=True)
            return {"status": "send_failed", "error_code": "gmail_auth_required", "reason": msg}
        store.mark_email_send_failed(job_id, str(exc))
        return {"status": "send_failed", "reason": str(exc)}


def _extract_plain_text_from_payload(payload: Dict[str, Any]) -> str:
    """Recursively extract text/plain body from a Gmail message payload."""
    if not isinstance(payload, dict):
        return ""
    mime_type = str(payload.get("mimeType") or "").lower()
    body_data = (payload.get("body") or {}).get("data")
    if mime_type == "text/plain" and body_data:
        try:
            return base64.urlsafe_b64decode(body_data).decode("utf-8", errors="ignore")
        except Exception:
            return ""
    for part in payload.get("parts") or []:
        text = _extract_plain_text_from_payload(part)
        if text:
            return text
    return ""


def fetch_hr_replies(
    store: Any,
    credentials_path: str = "",
    max_results: int = 20,
    gmail_service_obj: Any = None,
) -> List[Dict[str, Any]]:
    """Check Gmail inbox for unnotified replies from HRs we previously emailed."""
    sent_rows = store.list_sent_hr_outreach(limit=100) if hasattr(store, "list_sent_hr_outreach") else []
    if not sent_rows:
        return []

    by_email: Dict[str, Dict[str, Any]] = {}
    for row in sent_rows:
        addr = str(row.get("recipient") or "").strip().lower()
        if addr and addr not in by_email:
            by_email[addr] = row
    if not by_email:
        return []

    service = gmail_service_obj
    if service is None:
        if not credentials_path:
            return []
        try:
            service = load_gmail_service(credentials_path)
        except Exception as exc:  # noqa: BLE001
            log_error(logger, "gmail_hr_reply_auth", exc, warn_only=True)
            return []

    try:
        listing = (
            service.users()
            .messages()
            .list(userId="me", q="in:inbox -from:me newer_than:7d", maxResults=max_results)
            .execute()
        )
    except Exception:
        return []

    replies: List[Dict[str, Any]] = []
    from email.utils import parseaddr

    for item in listing.get("messages") or []:
        msg_id = str(item.get("id") or "")
        if not msg_id:
            continue
        if hasattr(store, "has_hr_reply_notified") and store.has_hr_reply_notified(msg_id):
            continue
        try:
            full = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
        except Exception:
            continue
        payload = full.get("payload") or {}
        headers = {str(h.get("name") or "").lower(): str(h.get("value") or "") for h in (payload.get("headers") or [])}
        _, sender_email = parseaddr(headers.get("from", ""))
        sender_norm = sender_email.strip().lower()
        matched = by_email.get(sender_norm)
        if not matched:
            continue

        body_text = _extract_plain_text_from_payload(payload) or str(full.get("snippet") or "")
        replies.append(
            {
                "reply_message_id": msg_id,
                "job_id": str(matched.get("job_id") or ""),
                "hr_email": sender_norm,
                "company": str(matched.get("company") or "Unknown Company"),
                "role": str(matched.get("job_title") or "Unknown Role"),
                "reply_text": body_text.strip(),
            }
        )
    return replies
