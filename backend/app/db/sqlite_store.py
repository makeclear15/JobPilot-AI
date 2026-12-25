"""Built-in SQLite persistence store (zero external DB server required)."""

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

VALID_JOB_ACTIONS = {"New", "Viewed", "Waiting for Approval", "Mail Sent"}
VALID_APPLY_STATUSES = {"Not Applied", "Apply button clicked", "Applied", "Rejected"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_approval_content_hash(recipient: str, subject: str, body: str, attachment: str = "") -> str:
    """Hash approval payload so any edit invalidates prior approval."""
    payload = f"{recipient.strip().lower()}|{subject.strip()}|{body.strip()}|{attachment.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SQLiteStore:
    """Lightweight SQLite store mirroring the 5 JobPilot AI tracker entities."""

    def __init__(self, db_path: str = "jobpilot.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._init_schema()

    def _ensure_column(self, cur: sqlite3.Cursor, table: str, column: str, definition: str) -> None:
        cols = {row["name"] for row in cur.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS job_opportunities (
                job_id TEXT PRIMARY KEY,
                fingerprint TEXT UNIQUE NOT NULL,
                cross_portal_key TEXT NOT NULL,
                company TEXT NOT NULL,
                job_title TEXT NOT NULL,
                job_description TEXT NOT NULL,
                job_location TEXT,
                experience_required TEXT,
                salary_range TEXT,
                job_source TEXT NOT NULL,
                source_url TEXT NOT NULL,
                additional_sources_json TEXT DEFAULT '[]',
                posted_date TEXT,
                match_score REAL,
                confidence_score REAL,
                ai_explanation TEXT,
                eligibility_status TEXT NOT NULL,
                job_processing_status TEXT NOT NULL,
                created_date TEXT NOT NULL,
                action_performed TEXT NOT NULL DEFAULT 'New',
                apply_status TEXT NOT NULL DEFAULT 'Not Applied'
            );

            CREATE TABLE IF NOT EXISTS hr_contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                company TEXT NOT NULL,
                recruiter_name TEXT,
                hr_email TEXT,
                verification_status TEXT NOT NULL,
                evidence_url TEXT,
                research_date TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS email_approvals (
                job_id TEXT PRIMARY KEY,
                recipient TEXT NOT NULL,
                email_subject TEXT NOT NULL,
                email_body TEXT NOT NULL,
                attachment_version TEXT DEFAULT '',
                content_hash TEXT NOT NULL,
                approval_status TEXT NOT NULL,
                approval_timestamp TEXT,
                approval_expiry TEXT,
                gmail_message_id TEXT,
                sent_timestamp TEXT,
                created_at TEXT,
                cover_letter_text TEXT DEFAULT '',
                cover_letter_path TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS application_tracking (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT UNIQUE NOT NULL,
                company TEXT NOT NULL,
                job_title TEXT NOT NULL,
                job_source TEXT NOT NULL,
                application_date TEXT,
                email_status TEXT NOT NULL,
                application_status TEXT NOT NULL,
                interview_status TEXT DEFAULT 'Pending',
                follow_up_date TEXT,
                recruiter_response TEXT,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS automation_logs (
                execution_id TEXT PRIMARY KEY,
                workflow_name TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT,
                execution_status TEXT NOT NULL,
                error_details TEXT,
                retry_count INTEGER DEFAULT 0,
                workflow_version TEXT DEFAULT '1.0'
            );

            CREATE TABLE IF NOT EXISTS candidate_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                profile_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS company_watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_name TEXT NOT NULL,
                ats_type TEXT NOT NULL,
                board_slug TEXT NOT NULL,
                company_domain TEXT DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                UNIQUE(ats_type, board_slug)
            );

            CREATE TABLE IF NOT EXISTS api_usage_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                credits_used INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS quiz_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_key TEXT,
                topic TEXT NOT NULL,
                difficulty TEXT NOT NULL,
                question_hash TEXT NOT NULL,
                question_text TEXT NOT NULL,
                source TEXT NOT NULL,
                sent_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_quiz_history_batch_key ON quiz_history(batch_key);

            CREATE TABLE IF NOT EXISTS custom_quiz_topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS automatic_quiz_topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_quiz_batches (
                token TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS quiz_roadmap_progress (
                track TEXT PRIMARY KEY,
                current_step_index INTEGER NOT NULL DEFAULT 0,
                mode TEXT NOT NULL DEFAULT 'roadmap',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notified_hr_replies (
                reply_message_id TEXT PRIMARY KEY,
                job_id TEXT,
                hr_email TEXT,
                summary TEXT,
                notified_at TEXT NOT NULL
            );
            """
        )
        # Safe ALTER TABLE migrations for pre-existing databases
        self._ensure_column(cur, "job_opportunities", "action_performed", "TEXT NOT NULL DEFAULT 'New'")
        self._ensure_column(cur, "job_opportunities", "apply_status", "TEXT NOT NULL DEFAULT 'Not Applied'")
        self._ensure_column(cur, "email_approvals", "created_at", "TEXT")
        self._ensure_column(cur, "email_approvals", "cover_letter_text", "TEXT DEFAULT ''")
        self._ensure_column(cur, "email_approvals", "cover_letter_path", "TEXT DEFAULT ''")
        for col_name, col_def in (
            ("contact_id", "TEXT"),
            ("company_id", "TEXT"),
            ("company_website", "TEXT"),
            ("company_domain", "TEXT"),
            ("hr_designation", "TEXT"),
            ("linkedin_profile", "TEXT"),
            ("contact_source", "TEXT"),
            ("contact_confidence", "REAL DEFAULT 0.0"),
            ("last_verified_date", "TEXT"),
            ("outreach_status", "TEXT DEFAULT 'Not Contacted'"),
        ):
            self._ensure_column(cur, "hr_contacts", col_name, col_def)
        self._seed_default_watchlist(cur)
        self._conn.commit()

    def _seed_default_watchlist(self, cur: sqlite3.Cursor) -> None:
        count = cur.execute("SELECT COUNT(*) FROM company_watchlist").fetchone()[0]
        if count > 0:
            return
        now_iso = _utc_now_iso()
        starters = [
            ("GitLab", "greenhouse", "gitlab", "gitlab.com"),
            ("Canonical", "greenhouse", "canonical", "canonical.com"),
            ("Atlassian", "lever", "atlassian", "atlassian.com"),
            ("Postman", "greenhouse", "postman", "postman.com"),
            ("Razorpay", "greenhouse", "razorpay", "razorpay.com"),
        ]
        for cname, ats, slug, dom in starters:
            cur.execute(
                "INSERT OR IGNORE INTO company_watchlist (company_name, ats_type, board_slug, company_domain, enabled, created_at) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (cname, ats, slug, dom, now_iso),
            )

    def get_seen_fingerprints(self) -> Set[str]:
        rows = self._conn.execute("SELECT fingerprint FROM job_opportunities").fetchall()
        return {r["fingerprint"] for r in rows}

    def upsert_job_opportunity(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Insert a new job or merge additional source URLs if cross_portal_key already exists."""
        existing = self._conn.execute(
            "SELECT * FROM job_opportunities WHERE fingerprint = ? OR cross_portal_key = ?",
            (record["fingerprint"], record["cross_portal_key"]),
        ).fetchone()

        if existing:
            sources = json.loads(existing["additional_sources_json"] or "[]")
            new_source = {"job_source": record["job_source"], "source_url": record["source_url"]}
            if new_source["source_url"] != existing["source_url"] and new_source not in sources:
                sources.append(new_source)
                self._conn.execute(
                    "UPDATE job_opportunities SET additional_sources_json = ? WHERE job_id = ?",
                    (json.dumps(sources), existing["job_id"]),
                )
                self._conn.commit()
            return {"action": "merged", "job_id": existing["job_id"], "sources_count": 1 + len(sources)}

        self._conn.execute(
            """
            INSERT INTO job_opportunities (
                job_id, fingerprint, cross_portal_key, company, job_title, job_description,
                job_location, experience_required, salary_range, job_source, source_url,
                additional_sources_json, posted_date, match_score, confidence_score,
                ai_explanation, eligibility_status, job_processing_status, created_date,
                action_performed, apply_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["job_id"],
                record["fingerprint"],
                record["cross_portal_key"],
                record["company"],
                record["job_title"],
                record["job_description"],
                record.get("job_location"),
                record.get("experience_required"),
                record.get("salary_range"),
                record["job_source"],
                record["source_url"],
                json.dumps([]),
                record.get("posted_date"),
                record.get("match_score"),
                record.get("confidence_score"),
                record.get("ai_explanation"),
                record["eligibility_status"],
                record["job_processing_status"],
                record.get("created_date") or _utc_now_iso(),
                record.get("action_performed") or "New",
                record.get("apply_status") or "Not Applied",
            ),
        )
        self._conn.commit()
        return {"action": "inserted", "job_id": record["job_id"], "sources_count": 1}

    def list_jobs(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM job_opportunities ORDER BY created_date DESC, rowid DESC").fetchall()
        return [dict(r) for r in rows]

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM job_opportunities WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def find_existing_job(self, fingerprint: str, cross_portal_key: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM job_opportunities WHERE fingerprint = ? OR cross_portal_key = ?",
            (fingerprint, cross_portal_key),
        ).fetchone()
        return dict(row) if row else None

    def get_job_opportunity(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self.get_job(job_id)

    def get_hr_contact(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM hr_contacts WHERE job_id = ? ORDER BY research_date DESC, id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        return dict(row) if row else None

    def mark_job_viewed(self, job_id: str) -> Dict[str, Any]:
        row = self.get_job(job_id)
        if not row:
            return {"status": "not_found", "job_id": job_id}
        current = row.get("action_performed") or "New"
        if current in ("New", ""):
            self._conn.execute(
                "UPDATE job_opportunities SET action_performed = 'Viewed' WHERE job_id = ?",
                (job_id,),
            )
            self._conn.commit()
            current = "Viewed"
        return {"status": "ok", "job_id": job_id, "action_performed": current}

    def update_job_action(self, job_id: str, action: str) -> Dict[str, Any]:
        if action not in VALID_JOB_ACTIONS:
            raise ValueError(f"Invalid action_performed: {action!r}. Must be one of {sorted(VALID_JOB_ACTIONS)}")
        row = self.get_job(job_id)
        if not row:
            return {"status": "not_found", "job_id": job_id}
        self._conn.execute(
            "UPDATE job_opportunities SET action_performed = ? WHERE job_id = ?",
            (action, job_id),
        )
        self._conn.commit()
        return {"status": "ok", "job_id": job_id, "action_performed": action}

    def update_apply_status(self, job_id: str, status: str) -> Dict[str, Any]:
        if status not in VALID_APPLY_STATUSES:
            raise ValueError(f"Invalid apply_status: {status!r}. Must be one of {sorted(VALID_APPLY_STATUSES)}")
        row = self.get_job(job_id)
        if not row:
            return {"status": "not_found", "job_id": job_id}
        self._conn.execute(
            "UPDATE job_opportunities SET apply_status = ? WHERE job_id = ?",
            (status, job_id),
        )
        self._conn.commit()
        return {"status": "ok", "job_id": job_id, "apply_status": status}

    def save_email_draft(
        self,
        job_id: str,
        recipient: str,
        subject: str,
        body: str,
        attachment_version: str = "",
        approval_expiry: Optional[str] = None,
        cover_letter_text: str = "",
        cover_letter_path: str = "",
    ) -> Dict[str, Any]:
        """Create or update an email draft; editing content resets approval_status to PENDING."""
        new_hash = compute_approval_content_hash(recipient, subject, body, attachment_version)
        existing = self._conn.execute("SELECT * FROM email_approvals WHERE job_id = ?", (job_id,)).fetchone()
        if existing and existing["gmail_message_id"]:
            return {"status": "already_sent", "gmail_message_id": existing["gmail_message_id"]}

        now_iso = _utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO email_approvals (
                job_id, recipient, email_subject, email_body, attachment_version,
                content_hash, approval_status, approval_expiry, created_at,
                cover_letter_text, cover_letter_path
            ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                recipient = excluded.recipient,
                email_subject = excluded.email_subject,
                email_body = excluded.email_body,
                attachment_version = excluded.attachment_version,
                content_hash = excluded.content_hash,
                created_at = COALESCE(email_approvals.created_at, excluded.created_at),
                cover_letter_text = CASE
                    WHEN excluded.cover_letter_text != '' THEN excluded.cover_letter_text
                    ELSE email_approvals.cover_letter_text
                END,
                cover_letter_path = CASE
                    WHEN excluded.cover_letter_path != '' THEN excluded.cover_letter_path
                    ELSE email_approvals.cover_letter_path
                END,
                approval_status = CASE
                    WHEN email_approvals.content_hash != excluded.content_hash THEN 'PENDING'
                    ELSE email_approvals.approval_status
                END,
                approval_timestamp = CASE
                    WHEN email_approvals.content_hash != excluded.content_hash THEN NULL
                    ELSE email_approvals.approval_timestamp
                END
            """,
            (
                job_id,
                recipient,
                subject,
                body,
                attachment_version,
                new_hash,
                approval_expiry,
                now_iso,
                cover_letter_text,
                cover_letter_path,
            ),
        )
        self._conn.execute(
            "UPDATE job_opportunities SET action_performed = 'Waiting for Approval' "
            "WHERE job_id = ? AND action_performed != 'Mail Sent'",
            (job_id,),
        )
        self._conn.commit()
        return {"status": "PENDING", "content_hash": new_hash}

    def approve_email(self, job_id: str) -> Dict[str, Any]:
        row = self._conn.execute("SELECT * FROM email_approvals WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return {"status": "not_found"}
        if row["gmail_message_id"]:
            return {"status": "already_sent", "gmail_message_id": row["gmail_message_id"]}
        self._conn.execute(
            "UPDATE email_approvals SET approval_status = 'APPROVED', approval_timestamp = ? WHERE job_id = ?",
            (_utc_now_iso(), job_id),
        )
        self._conn.commit()
        return {"status": "APPROVED", "content_hash": row["content_hash"]}

    def get_email_approval(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM email_approvals WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def mark_email_sent(self, job_id: str, gmail_message_id: str) -> bool:
        row = self._conn.execute("SELECT * FROM email_approvals WHERE job_id = ?", (job_id,)).fetchone()
        if not row or row["approval_status"] != "APPROVED" or row["gmail_message_id"]:
            return False
        self._conn.execute(
            "UPDATE email_approvals SET gmail_message_id = ?, sent_timestamp = ? WHERE job_id = ?",
            (gmail_message_id, _utc_now_iso(), job_id),
        )
        self._conn.execute(
            "UPDATE job_opportunities SET action_performed = 'Mail Sent' WHERE job_id = ?",
            (job_id,),
        )
        self._conn.commit()
        return True

    def reject_email(self, job_id: str) -> Dict[str, Any]:
        row = self._conn.execute("SELECT * FROM email_approvals WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return {"status": "not_found"}
        self._conn.execute(
            "UPDATE email_approvals SET approval_status = 'REJECTED', approval_timestamp = ? WHERE job_id = ?",
            (_utc_now_iso(), job_id),
        )
        self._conn.commit()
        return {"status": "REJECTED"}

    def mark_email_send_failed(self, job_id: str, error_detail: str) -> None:
        self._conn.execute(
            "UPDATE email_approvals SET approval_status = 'SEND_FAILED_LOCKED' WHERE job_id = ?",
            (job_id,),
        )
        self._conn.commit()

    def list_email_approvals(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM email_approvals "
            "ORDER BY COALESCE(created_at, sent_timestamp, approval_timestamp, '') DESC, rowid DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def save_hr_contact(self, contact: Dict[str, Any]) -> None:
        contact_id = contact.get("contact_id") or f"HR-{contact['job_id']}"
        existing = self._conn.execute("SELECT id FROM hr_contacts WHERE job_id = ?", (contact["job_id"],)).fetchone()
        if existing:
            self._conn.execute(
                """
                UPDATE hr_contacts SET
                    contact_id = ?, company_id = ?, company = ?, company_website = ?, company_domain = ?,
                    recruiter_name = ?, hr_designation = ?, hr_email = ?, linkedin_profile = ?,
                    contact_source = ?, verification_status = ?, contact_confidence = ?,
                    evidence_url = ?, research_date = ?, last_verified_date = ?, outreach_status = ?
                WHERE id = ?
                """,
                (
                    contact_id,
                    contact.get("company_id"),
                    contact["company"],
                    contact.get("company_website"),
                    contact.get("company_domain"),
                    contact.get("recruiter_name"),
                    contact.get("hr_designation"),
                    contact.get("hr_email"),
                    contact.get("linkedin_profile"),
                    contact.get("contact_source"),
                    contact["verification_status"],
                    contact.get("contact_confidence", 0.0),
                    contact.get("evidence_url"),
                    contact.get("research_date") or _utc_now_iso(),
                    contact.get("last_verified_date"),
                    contact.get("outreach_status") or "Not Contacted",
                    existing["id"],
                ),
            )
        else:
            self._conn.execute(
                """
                INSERT INTO hr_contacts (
                    contact_id, job_id, company_id, company, company_website, company_domain,
                    recruiter_name, hr_designation, hr_email, linkedin_profile, contact_source,
                    verification_status, contact_confidence, evidence_url, research_date,
                    last_verified_date, outreach_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact_id,
                    contact["job_id"],
                    contact.get("company_id"),
                    contact["company"],
                    contact.get("company_website"),
                    contact.get("company_domain"),
                    contact.get("recruiter_name"),
                    contact.get("hr_designation"),
                    contact.get("hr_email"),
                    contact.get("linkedin_profile"),
                    contact.get("contact_source"),
                    contact["verification_status"],
                    contact.get("contact_confidence", 0.0),
                    contact.get("evidence_url"),
                    contact.get("research_date") or _utc_now_iso(),
                    contact.get("last_verified_date"),
                    contact.get("outreach_status") or "Not Contacted",
                ),
            )
        self._conn.commit()

    def get_cached_hr_by_domain_or_company(self, company_domain: str = "", company_name: str = "") -> Optional[Dict[str, Any]]:
        if company_domain:
            row = self._conn.execute(
                "SELECT * FROM hr_contacts WHERE lower(company_domain) = ? AND hr_email IS NOT NULL AND verification_status = 'Verified' ORDER BY id DESC LIMIT 1",
                (company_domain.strip().lower(),),
            ).fetchone()
            if row:
                return dict(row)
        if company_name:
            row = self._conn.execute(
                "SELECT * FROM hr_contacts WHERE lower(company) = ? AND hr_email IS NOT NULL AND verification_status = 'Verified' ORDER BY id DESC LIMIT 1",
                (company_name.strip().lower(),),
            ).fetchone()
            if row:
                return dict(row)
        return None

    def update_hr_contact(self, contact_id_or_job_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM hr_contacts WHERE contact_id = ? OR job_id = ? ORDER BY id DESC LIMIT 1",
            (contact_id_or_job_id, contact_id_or_job_id),
        ).fetchone()
        if not row:
            return None
        allowed = (
            "recruiter_name", "hr_designation", "hr_email", "linkedin_profile",
            "company_website", "company_domain", "verification_status", "contact_source",
            "contact_confidence", "last_verified_date", "outreach_status",
        )
        sets = []
        vals = []
        for k in allowed:
            if k in updates and updates[k] is not None:
                sets.append(f"{k} = ?")
                vals.append(updates[k])
        if sets:
            vals.append(row["id"])
            self._conn.execute(f"UPDATE hr_contacts SET {', '.join(sets)} WHERE id = ?", tuple(vals))
            self._conn.commit()
        updated = self._conn.execute("SELECT * FROM hr_contacts WHERE id = ?", (row["id"],)).fetchone()
        return dict(updated) if updated else None

    def list_watchlist(self, only_enabled: bool = False) -> List[Dict[str, Any]]:
        q = "SELECT * FROM company_watchlist"
        if only_enabled:
            q += " WHERE enabled = 1"
        q += " ORDER BY id ASC"
        return [dict(r) for r in self._conn.execute(q).fetchall()]

    def add_watchlist_item(self, company_name: str, ats_type: str, board_slug: str, company_domain: str = "") -> Dict[str, Any]:
        now_iso = _utc_now_iso()
        self._conn.execute(
            "INSERT OR REPLACE INTO company_watchlist (company_name, ats_type, board_slug, company_domain, enabled, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            (company_name.strip(), ats_type.strip().lower(), board_slug.strip(), company_domain.strip(), now_iso),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM company_watchlist WHERE ats_type = ? AND board_slug = ?",
            (ats_type.strip().lower(), board_slug.strip()),
        ).fetchone()
        return dict(row)

    def delete_watchlist_item(self, item_id: int) -> bool:
        cnt = self._conn.execute("DELETE FROM company_watchlist WHERE id = ?", (item_id,)).rowcount
        self._conn.commit()
        return cnt > 0

    def record_api_usage(self, provider: str, endpoint: str, credits_used: int = 1) -> None:
        self._conn.execute(
            "INSERT INTO api_usage_log (provider, endpoint, credits_used, created_at) VALUES (?, ?, ?, ?)",
            (provider, endpoint, credits_used, _utc_now_iso()),
        )
        self._conn.commit()

    def get_api_usage_counts(self, provider: str) -> Dict[str, int]:
        now = datetime.now(timezone.utc)
        day_prefix = now.strftime("%Y-%m-%d")
        month_prefix = now.strftime("%Y-%m")
        daily = self._conn.execute(
            "SELECT COALESCE(SUM(credits_used), 0) FROM api_usage_log WHERE provider = ? AND created_at LIKE ?",
            (provider, f"{day_prefix}%"),
        ).fetchone()[0]
        monthly = self._conn.execute(
            "SELECT COALESCE(SUM(credits_used), 0) FROM api_usage_log WHERE provider = ? AND created_at LIKE ?",
            (provider, f"{month_prefix}%"),
        ).fetchone()[0]
        return {"daily": int(daily), "monthly": int(monthly)}

    def list_hr_contacts(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM hr_contacts ORDER BY research_date DESC, id DESC").fetchall()
        return [dict(r) for r in rows]

    def upsert_application_tracking(self, record: Dict[str, Any]) -> Dict[str, Any]:
        app_date = record.get("application_date") or _utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO application_tracking (
                job_id, company, job_title, job_source, application_date,
                email_status, application_status, interview_status,
                follow_up_date, recruiter_response, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                company = excluded.company,
                job_title = excluded.job_title,
                job_source = excluded.job_source,
                application_date = COALESCE(excluded.application_date, application_tracking.application_date),
                email_status = excluded.email_status,
                application_status = excluded.application_status,
                interview_status = COALESCE(excluded.interview_status, application_tracking.interview_status),
                follow_up_date = COALESCE(excluded.follow_up_date, application_tracking.follow_up_date),
                recruiter_response = COALESCE(excluded.recruiter_response, application_tracking.recruiter_response),
                notes = COALESCE(excluded.notes, application_tracking.notes)
            """,
            (
                record["job_id"],
                record["company"],
                record["job_title"],
                record.get("job_source", ""),
                app_date,
                record.get("email_status", "Not Sent"),
                record.get("application_status", "Applied"),
                record.get("interview_status") or "Pending",
                record.get("follow_up_date"),
                record.get("recruiter_response"),
                record.get("notes"),
            ),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM application_tracking WHERE job_id = ?", (record["job_id"],)
        ).fetchone()
        return dict(row) if row else record

    def list_application_tracking(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM application_tracking ORDER BY COALESCE(application_date, '') DESC, id DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def log_automation_run(
        self,
        execution_id: str,
        workflow_name: str,
        start_time: str,
        end_time: str,
        execution_status: str,
        error_details: str = "",
        retry_count: int = 0,
        workflow_version: str = "1.0",
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO automation_logs (
                execution_id, workflow_name, start_time, end_time,
                execution_status, error_details, retry_count, workflow_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (execution_id, workflow_name, start_time, end_time, execution_status, error_details, retry_count, workflow_version),
        )
        self._conn.commit()

    def list_automation_logs(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM automation_logs ORDER BY start_time DESC, rowid DESC").fetchall()
        return [dict(r) for r in rows]

    def save_profile(self, profile_dict: Dict[str, Any]) -> Dict[str, Any]:
        payload = json.dumps(profile_dict)
        now_iso = _utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO candidate_profile (id, profile_json, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                profile_json = excluded.profile_json,
                updated_at = excluded.updated_at
            """,
            (payload, now_iso),
        )
        self._conn.commit()
        return profile_dict

    def load_profile(self) -> Optional[Dict[str, Any]]:
        row = self._conn.execute("SELECT profile_json FROM candidate_profile WHERE id = 1").fetchone()
        if not row:
            return None
        return json.loads(row["profile_json"])

    def has_quiz_batch_sent(self, batch_key: str) -> bool:
        """Return True if at least one question for this scheduled batch_key was already recorded."""
        if not batch_key:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM quiz_history WHERE batch_key = ? LIMIT 1",
            (batch_key,),
        ).fetchone()
        return row is not None

    def get_recent_quiz_questions(self, limit: int = 40) -> List[str]:
        """Return most recent question texts so the quiz generator avoids repeats."""
        rows = self._conn.execute(
            "SELECT question_text FROM quiz_history ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [str(r["question_text"]) for r in rows]

    def record_quiz_question(
        self,
        batch_key: Optional[str],
        topic: str,
        difficulty: str,
        question_text: str,
        source: str,
    ) -> None:
        """Persist a sent quiz question for deduplication and repeat avoidance."""
        norm = " ".join((question_text or "").lower().split())
        q_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        self._conn.execute(
            """
            INSERT INTO quiz_history (batch_key, topic, difficulty, question_hash, question_text, source, sent_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (batch_key, topic, difficulty, q_hash, question_text, source, _utc_now_iso()),
        )
        self._conn.commit()

    def save_pending_quiz_batch(self, token: str, payload: Dict[str, Any]) -> None:
        """Persist a generated quiz batch until the user taps Start 3-Question Test."""
        self._conn.execute(
            """
            INSERT OR REPLACE INTO pending_quiz_batches (token, payload_json, created_at)
            VALUES (?, ?, ?)
            """,
            (token, json.dumps(payload), _utc_now_iso()),
        )
        self._conn.commit()

    def pop_pending_quiz_batch(self, token: str) -> Optional[Dict[str, Any]]:
        """Atomically fetch and remove a pending quiz batch so double-taps cannot resend it."""
        row = self._conn.execute(
            "SELECT payload_json FROM pending_quiz_batches WHERE token = ?",
            (token,),
        ).fetchone()
        if not row:
            return None
        self._conn.execute("DELETE FROM pending_quiz_batches WHERE token = ?", (token,))
        self._conn.commit()
        return json.loads(str(row["payload_json"]))

    def get_quiz_roadmap_state(self, track: str = "C#") -> Dict[str, Any]:
        """Return persisted roadmap step index and mode ('roadmap' or 'random') for a track."""
        row = self._conn.execute(
            "SELECT track, current_step_index, mode, updated_at FROM quiz_roadmap_progress WHERE track = ?",
            (track,),
        ).fetchone()
        if not row:
            return {"track": track, "current_step_index": 0, "mode": "roadmap", "updated_at": ""}
        return {
            "track": str(row["track"]),
            "current_step_index": int(row["current_step_index"]),
            "mode": str(row["mode"] or "roadmap"),
            "updated_at": str(row["updated_at"] or ""),
        }

    def set_quiz_roadmap_state(
        self,
        track: str = "C#",
        current_step_index: Optional[int] = None,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upsert roadmap step index and/or mode for a track."""
        cur = self.get_quiz_roadmap_state(track)
        next_idx = max(0, int(current_step_index)) if current_step_index is not None else cur["current_step_index"]
        next_mode = mode if mode in ("roadmap", "random") else cur["mode"]
        now = _utc_now_iso()
        self._conn.execute(
            """
            INSERT OR REPLACE INTO quiz_roadmap_progress (track, current_step_index, mode, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (track, next_idx, next_mode, now),
        )
        self._conn.commit()
        return {"track": track, "current_step_index": next_idx, "mode": next_mode, "updated_at": now}

    def check_hr_role_send_cooldown(
        self,
        hr_email: str,
        role_title: str,
        source_url: str,
        cooldown_days: int = 5,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Enforce 5-day cooldown and distinct-URL rule per (hr_email, normalized role)."""
        email_norm = (hr_email or "").strip().lower()
        role_norm = " ".join((role_title or "").lower().split())
        url_norm = (source_url or "").strip().lower()
        if not email_norm:
            return {"allowed": False, "reason": "Missing HR email."}

        rows = self._conn.execute(
            """
            SELECT ea.sent_timestamp, jo.job_title, jo.source_url
            FROM email_approvals ea
            JOIN job_opportunities jo ON jo.job_id = ea.job_id
            WHERE LOWER(ea.recipient) = ?
              AND ea.gmail_message_id IS NOT NULL
              AND ea.gmail_message_id != ''
              AND ea.sent_timestamp IS NOT NULL
            ORDER BY ea.sent_timestamp DESC
            """,
            (email_norm,),
        ).fetchall()

        now_dt = now_utc or datetime.now(timezone.utc)
        for r in rows:
            prev_role = " ".join(str(r["job_title"] or "").lower().split())
            if prev_role != role_norm:
                continue
            prev_sent_raw = str(r["sent_timestamp"] or "")
            try:
                prev_dt = datetime.fromisoformat(prev_sent_raw.replace("Z", "+00:00"))
                if prev_dt.tzinfo is None:
                    prev_dt = prev_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                prev_dt = now_dt
            days_since = (now_dt - prev_dt).total_seconds() / 86400.0
            if days_since < cooldown_days:
                return {
                    "allowed": False,
                    "reason": f"Cooldown active ({days_since:.1f}d < {cooldown_days}d) for {email_norm} / {role_title}",
                }
            prev_url = str(r["source_url"] or "").strip().lower()
            if url_norm and prev_url and url_norm == prev_url:
                return {
                    "allowed": False,
                    "reason": f"Same job posting URL already emailed for {email_norm} / {role_title}",
                }
        return {"allowed": True, "reason": "ok"}

    def list_sent_hr_outreach(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Return recent sent emails joined with company and role for reply monitoring."""
        rows = self._conn.execute(
            """
            SELECT ea.job_id, ea.recipient, ea.gmail_message_id, ea.sent_timestamp,
                   jo.company, jo.job_title
            FROM email_approvals ea
            JOIN job_opportunities jo ON jo.job_id = ea.job_id
            WHERE ea.gmail_message_id IS NOT NULL
              AND ea.gmail_message_id != ''
            ORDER BY ea.sent_timestamp DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    def has_hr_reply_notified(self, reply_message_id: str) -> bool:
        if not reply_message_id:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM notified_hr_replies WHERE reply_message_id = ? LIMIT 1",
            (reply_message_id,),
        ).fetchone()
        return row is not None

    def record_hr_reply_notified(self, reply_message_id: str, job_id: str, hr_email: str, summary: str) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO notified_hr_replies (reply_message_id, job_id, hr_email, summary, notified_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (reply_message_id, job_id, hr_email, summary, _utc_now_iso()),
        )
        if job_id:
            self._conn.execute(
                "UPDATE application_tracking SET email_status = 'REPLIED', application_status = 'HR Replied' WHERE job_id = ?",
                (job_id,),
            )
        self._conn.commit()

    _QUIZ_TOPIC_TABLES = {
        "custom": "custom_quiz_topics",
        "automatic": "automatic_quiz_topics",
    }

    _DEFAULT_AUTOMATIC_QUIZ_TOPICS = [
        ".NET",
        "C#",
        "ASP.NET Core",
        "ASP.NET Web API",
        ".NET MAUI",
        "Angular",
        "SQL Server",
        "Entity Framework",
        "REST APIs",
        "JavaScript",
        "Azure DevOps",
        "Git",
    ]

    def _resolve_quiz_topic_table(self, list_type: str) -> str:
        tbl = self._QUIZ_TOPIC_TABLES.get((list_type or "").strip().lower())
        if not tbl:
            raise ValueError(f"Unsupported quiz topic list type: {list_type}")
        return tbl

    def _ensure_default_automatic_quiz_topics(self) -> None:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM automatic_quiz_topics").fetchone()
        if row and row["cnt"] > 0:
            return
        now_iso = _utc_now_iso()
        for t in self._DEFAULT_AUTOMATIC_QUIZ_TOPICS:
            self._conn.execute(
                "INSERT OR IGNORE INTO automatic_quiz_topics (topic, created_at) VALUES (?, ?)",
                (t, now_iso),
            )
        self._conn.commit()

    def list_quiz_topics(self, list_type: str) -> List[Dict[str, Any]]:
        tbl = self._resolve_quiz_topic_table(list_type)
        if tbl == "automatic_quiz_topics":
            self._ensure_default_automatic_quiz_topics()
        rows = self._conn.execute(f"SELECT id, topic, created_at FROM {tbl} ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def add_quiz_topic(self, list_type: str, topic: str) -> Dict[str, Any]:
        tbl = self._resolve_quiz_topic_table(list_type)
        clean = (topic or "").strip()
        if not clean:
            raise ValueError("Topic cannot be empty.")
        now_iso = _utc_now_iso()
        self._conn.execute(
            f"INSERT OR IGNORE INTO {tbl} (topic, created_at) VALUES (?, ?)",
            (clean, now_iso),
        )
        self._conn.commit()
        row = self._conn.execute(
            f"SELECT id, topic, created_at FROM {tbl} WHERE LOWER(topic) = LOWER(?) LIMIT 1",
            (clean,),
        ).fetchone()
        return dict(row) if row else {"id": None, "topic": clean, "created_at": now_iso}

    def update_quiz_topic(self, list_type: str, item_id: int, topic: str) -> Optional[Dict[str, Any]]:
        tbl = self._resolve_quiz_topic_table(list_type)
        clean = (topic or "").strip()
        if not clean:
            raise ValueError("Topic cannot be empty.")
        self._conn.execute(f"UPDATE {tbl} SET topic = ? WHERE id = ?", (clean, int(item_id)))
        self._conn.commit()
        row = self._conn.execute(
            f"SELECT id, topic, created_at FROM {tbl} WHERE id = ?",
            (int(item_id),),
        ).fetchone()
        return dict(row) if row else None

    def delete_quiz_topic(self, list_type: str, item_id: int) -> bool:
        tbl = self._resolve_quiz_topic_table(list_type)
        cur = self._conn.execute(f"DELETE FROM {tbl} WHERE id = ?", (int(item_id),))
        self._conn.commit()
        return cur.rowcount > 0

    def ping(self) -> bool:
        """Lightweight connectivity check for /ready endpoint."""
        row = self._conn.execute("SELECT 1").fetchone()
        return bool(row and row[0] == 1)

    def close(self) -> None:
        self._conn.close()
