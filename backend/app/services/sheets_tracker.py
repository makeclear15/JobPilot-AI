"""Google Sheets 5-tab tracker adapter (with caching, graceful rate-limit handling, and mock mode)."""

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SPREADSHEET_NAME = "JobPilot AI - Job Application Tracker"

TABS_SCHEMA: Dict[str, List[str]] = {
    "Job Opportunities": [
        "Job ID",
        "Company",
        "Job Title",
        "Job Description",
        "Job Location",
        "Experience Required",
        "Salary Range",
        "Job Source",
        "Source URL",
        "Posted Date",
        "Match Score",
        "Confidence Score",
        "AI Explanation",
        "Eligibility Status",
        "Job Processing Status",
        "Created Date",
    ],
    "HR Contacts": [
        "Job ID",
        "Company",
        "Recruiter Name",
        "HR Email",
        "Verification Status",
        "Evidence URL",
        "Research Date",
        "Contact ID",
        "Company Website",
        "Company Domain",
        "HR Designation",
        "LinkedIn Profile",
        "Contact Source",
        "Contact Confidence",
        "Last Verified Date",
        "Outreach Status",
    ],
    "Email Approvals": [
        "Job ID",
        "Recipient",
        "Email Subject",
        "Email Body",
        "Approval Status",
        "Approval Timestamp",
        "Approval Expiry",
        "Gmail Message ID",
        "Sent Timestamp",
    ],
    "Application Tracking": [
        "Company",
        "Job Title",
        "Job Source",
        "Application Date",
        "Email Status",
        "Application Status",
        "Interview Status",
        "Follow-up Date",
        "Recruiter Response",
        "Notes",
    ],
    "Automation Logs": [
        "Execution ID",
        "Workflow Name",
        "Start Time",
        "End Time",
        "Execution Status",
        "Error Details",
        "Retry Count",
        "Workflow Version",
    ],
}


def _col_letter(col_idx: int) -> str:
    res = ""
    while col_idx > 0:
        col_idx, rem = divmod(col_idx - 1, 26)
        res = chr(65 + rem) + res
    return res


def _normalize_key(values: List[Any]) -> Tuple[str, ...]:
    return tuple(str(v if v is not None else "").strip().lower() for v in values)


class GoogleSheetsTracker:
    """Syncs JobPilot AI records to Google Sheets or an in-memory mock when unconfigured."""

    def __init__(self, credentials_path: str = "", sheet_id: str = "") -> None:
        self.credentials_path = credentials_path
        self.sheet_id = sheet_id
        self.is_live = bool(credentials_path and sheet_id)
        self.mock_tabs: Dict[str, List[List[Any]]] = {
            tab: [cols] for tab, cols in TABS_SCHEMA.items()
        }
        self._spreadsheet = None
        self._worksheets: Dict[str, Any] = {}
        self._tabs_initialized = False
        self._row_index_cache: Dict[Tuple[str, Tuple[str, ...]], Dict[Tuple[str, ...], int]] = {}
        self._tab_row_counts: Dict[str, int] = {}
        self._lock = threading.RLock()
        self._retry_base_delay = 0.5

    def _get_spreadsheet(self):
        if self._spreadsheet is None:
            import gspread  # type: ignore

            gc = gspread.service_account(filename=self.credentials_path)
            self._spreadsheet = gc.open_by_key(self.sheet_id)
        return self._spreadsheet

    def _is_rate_limit_error(self, exc: Exception) -> bool:
        msg = str(exc)
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (429, 500, 502, 503, 504):
            return True
        return any(token in msg for token in ("429", "Quota exceeded", "RATE_LIMIT_EXCEEDED", "Read requests", "Write requests"))

    def _with_rate_limit_retry(self, fn: Callable[[], Any], max_retries: int = 3) -> Any:
        for attempt in range(max_retries + 1):
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001
                if attempt < max_retries and self._is_rate_limit_error(exc):
                    delay = min(8.0, self._retry_base_delay * (2 ** attempt))
                    time.sleep(delay)
                    continue
                raise

    def ensure_tabs_initialized(self) -> Dict[str, Any]:
        """Create any missing tabs and header rows once per process."""
        if not self.is_live:
            return {"mode": "mock", "tabs": list(TABS_SCHEMA.keys())}
        with self._lock:
            if self._tabs_initialized:
                return {"mode": "live", "cached": True, "total_tabs": len(TABS_SCHEMA)}

            sh = self._with_rate_limit_retry(self._get_spreadsheet)
            existing = {ws.title: ws for ws in self._with_rate_limit_retry(sh.worksheets)}
            created: List[str] = []

            for tab_name, headers in TABS_SCHEMA.items():
                if tab_name not in existing:
                    ws = self._with_rate_limit_retry(
                        lambda t=tab_name, h=headers: sh.add_worksheet(title=t, rows=1000, cols=len(h))
                    )
                    self._with_rate_limit_retry(lambda w=ws, h=headers: w.append_row(h))
                    existing[tab_name] = ws
                    created.append(tab_name)
                else:
                    ws = existing[tab_name]
                    if not self._with_rate_limit_retry(lambda w=ws: w.row_values(1)):
                        self._with_rate_limit_retry(lambda w=ws, h=headers: w.append_row(h))

            self._worksheets = existing
            self._tabs_initialized = True
            return {"mode": "live", "created_tabs": created, "total_tabs": len(TABS_SCHEMA)}

    def _get_worksheet(self, tab_name: str):
        ws = self._worksheets.get(tab_name)
        if ws is None:
            ws = self._with_rate_limit_retry(lambda: self._get_spreadsheet().worksheet(tab_name))
            self._worksheets[tab_name] = ws
        return ws

    def _key_indices(self, tab_name: str, key_columns: List[str]) -> List[int]:
        headers = TABS_SCHEMA[tab_name]
        return [headers.index(col) for col in key_columns]

    def _extract_key(self, row: List[Any], key_indices: List[int]) -> Tuple[str, ...]:
        values = [row[idx] if idx < len(row) else "" for idx in key_indices]
        return _normalize_key(values)

    def _get_or_build_cache(
        self, tab_name: str, key_columns: List[str], ws: Optional[Any] = None
    ) -> Dict[Tuple[str, ...], int]:
        cache_key = (tab_name, tuple(key_columns))
        if cache_key in self._row_index_cache:
            return self._row_index_cache[cache_key]

        key_indices = self._key_indices(tab_name, key_columns)
        index_map: Dict[Tuple[str, ...], int] = {}

        if not self.is_live:
            rows = self.mock_tabs[tab_name]
            for row_num in range(2, len(rows) + 1):
                k = self._extract_key(rows[row_num - 1], key_indices)
                if any(k) and k not in index_map:
                    index_map[k] = row_num
            self._tab_row_counts[tab_name] = max(len(rows), 1)
        else:
            all_values = self._with_rate_limit_retry(ws.get_all_values)
            for row_num in range(2, len(all_values) + 1):
                k = self._extract_key(all_values[row_num - 1], key_indices)
                if any(k) and k not in index_map:
                    index_map[k] = row_num
            self._tab_row_counts[tab_name] = max(len(all_values), 1)

        self._row_index_cache[cache_key] = index_map
        return index_map

    def _update_live_row(self, ws: Any, range_name: str, row: List[Any]) -> None:
        try:
            ws.update(range_name=range_name, values=[list(row)], value_input_option="USER_ENTERED")
        except TypeError:
            ws.update(range_name, [list(row)])

    def upsert_row_by_key(
        self, tab_name: str, key_columns: List[str], row: List[Any]
    ) -> Dict[str, Any]:
        """Insert or update a row in-place by composite key without creating duplicates."""
        if tab_name not in TABS_SCHEMA:
            raise ValueError(f"Unknown tab: {tab_name}")

        key_indices = self._key_indices(tab_name, key_columns)
        key_tuple = self._extract_key(row, key_indices)

        with self._lock:
            if not self.is_live:
                cache = self._get_or_build_cache(tab_name, key_columns)
                if any(key_tuple) and key_tuple in cache:
                    row_num = cache[key_tuple]
                    self.mock_tabs[tab_name][row_num - 1] = list(row)
                    return {
                        "mode": "mock",
                        "action": "updated",
                        "tab": tab_name,
                        "row": row_num,
                        "rows": len(self.mock_tabs[tab_name]) - 1,
                    }
                self.mock_tabs[tab_name].append(list(row))
                row_num = len(self.mock_tabs[tab_name])
                if any(key_tuple):
                    cache[key_tuple] = row_num
                self._tab_row_counts[tab_name] = row_num
                return {
                    "mode": "mock",
                    "action": "inserted",
                    "tab": tab_name,
                    "row": row_num,
                    "rows": len(self.mock_tabs[tab_name]) - 1,
                }

            try:
                self.ensure_tabs_initialized()
                ws = self._get_worksheet(tab_name)
                cache = self._get_or_build_cache(tab_name, key_columns, ws=ws)
                if any(key_tuple) and key_tuple in cache:
                    row_num = cache[key_tuple]
                    end_col = _col_letter(len(TABS_SCHEMA[tab_name]))
                    range_name = f"A{row_num}:{end_col}{row_num}"
                    self._with_rate_limit_retry(lambda: self._update_live_row(ws, range_name, row))
                    return {"mode": "live", "action": "updated", "tab": tab_name, "row": row_num}

                self._with_rate_limit_retry(
                    lambda: ws.append_row(list(row), value_input_option="USER_ENTERED")
                )
                row_num = self._tab_row_counts.get(tab_name, 1) + 1
                self._tab_row_counts[tab_name] = row_num
                if any(key_tuple):
                    cache[key_tuple] = row_num
                return {"mode": "live", "action": "inserted", "tab": tab_name, "row": row_num}
            except Exception as exc:  # noqa: BLE001
                logger.warning("Google Sheets upsert skipped for %s due to error: %s", tab_name, exc)
                return {"mode": "live_deferred", "tab": tab_name, "error": str(exc)}

    def upsert_job_opportunity(self, record: Dict[str, Any]) -> Dict[str, Any]:
        row = [
            record.get("job_id", ""),
            record.get("company", ""),
            record.get("job_title", ""),
            (record.get("job_description") or "")[:500],
            record.get("job_location") or "",
            record.get("experience_required") or "",
            record.get("salary_range") or "",
            record.get("job_source", ""),
            record.get("source_url", ""),
            record.get("posted_date") or "",
            record.get("match_score") if record.get("match_score") is not None else "",
            record.get("confidence_score") if record.get("confidence_score") is not None else "",
            record.get("ai_explanation") or "",
            record.get("eligibility_status", ""),
            record.get("job_processing_status", ""),
            record.get("created_date") or "",
        ]
        return self.upsert_row_by_key("Job Opportunities", ["Job ID"], row)

    def append_job_opportunity(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Backwards-compatible alias that performs duplicate-safe upsert by Job ID."""
        return self.upsert_job_opportunity(record)

    def upsert_hr_contact(self, record: Dict[str, Any]) -> Dict[str, Any]:
        row = [
            record.get("job_id", ""),
            record.get("company", ""),
            record.get("recruiter_name") or "",
            record.get("hr_email") or "",
            record.get("verification_status", ""),
            record.get("evidence_url") or "",
            record.get("research_date") or "",
            record.get("contact_id") or "",
            record.get("company_website") or "",
            record.get("company_domain") or "",
            record.get("hr_designation") or "",
            record.get("linkedin_profile") or "",
            record.get("contact_source") or "",
            record.get("contact_confidence") if record.get("contact_confidence") is not None else "",
            record.get("last_verified_date") or "",
            record.get("outreach_status") or "Not Contacted",
        ]
        return self.upsert_row_by_key("HR Contacts", ["Job ID"], row)

    def upsert_email_approval(self, record: Dict[str, Any]) -> Dict[str, Any]:
        row = [
            record.get("job_id", ""),
            record.get("recipient", ""),
            record.get("email_subject") or record.get("subject") or "",
            (record.get("email_body") or record.get("body") or "")[:1000],
            record.get("approval_status", ""),
            record.get("approval_timestamp") or "",
            record.get("approval_expiry") or "",
            record.get("gmail_message_id") or "",
            record.get("sent_timestamp") or "",
        ]
        return self.upsert_row_by_key("Email Approvals", ["Job ID"], row)

    def upsert_application_tracking(self, record: Dict[str, Any]) -> Dict[str, Any]:
        row = [
            record.get("company", ""),
            record.get("job_title", ""),
            record.get("job_source", ""),
            record.get("application_date") or "",
            record.get("email_status", ""),
            record.get("application_status", ""),
            record.get("interview_status") or "Pending",
            record.get("follow_up_date") or "",
            record.get("recruiter_response") or "",
            record.get("notes") or "",
        ]
        return self.upsert_row_by_key("Application Tracking", ["Company", "Job Title"], row)

    def append_automation_log(self, record: Dict[str, Any]) -> Dict[str, Any]:
        row = [
            record.get("execution_id", ""),
            record.get("workflow_name", ""),
            record.get("start_time") or "",
            record.get("end_time") or "",
            record.get("execution_status", ""),
            record.get("error_details") or "",
            record.get("retry_count") if record.get("retry_count") is not None else 0,
            record.get("workflow_version") or "1.0",
        ]
        return self.upsert_row_by_key("Automation Logs", ["Execution ID"], row)
