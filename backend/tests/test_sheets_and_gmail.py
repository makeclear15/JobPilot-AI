"""Unit tests for GoogleSheetsTracker, gmail_service attachment/draft/send helpers, and config secret materialization."""

import base64
from email.message import EmailMessage
from types import SimpleNamespace

from app.core.config import Settings, get_settings, materialize_secret_files
from app.services.gmail_service import (
    _attach_pdf_files,
    _normalize_attachment_paths,
    create_gmail_draft,
    send_gmail_message,
)
from app.services.sheets_tracker import GoogleSheetsTracker, TABS_SCHEMA, _col_letter, _normalize_key


def test_sheets_helpers_and_mock_mode():
    assert _col_letter(1) == "A"
    assert _col_letter(27) == "AA"
    assert _normalize_key([" Acme ", None, "Dev"]) == ("acme", "", "dev")

    tracker = GoogleSheetsTracker()
    assert tracker.is_live is False
    init_res = tracker.ensure_tabs_initialized()
    assert init_res["mode"] == "mock"
    assert set(init_res["tabs"]) == set(TABS_SCHEMA.keys())

    job_rec = {"job_id": "J1", "company": "Acme", "job_title": ".NET Dev"}
    assert tracker.upsert_job_opportunity(job_rec)["action"] == "inserted"
    assert tracker.upsert_job_opportunity({**job_rec, "job_title": "Senior .NET"})["action"] == "updated"
    assert tracker.append_job_opportunity({"job_id": "J2", "company": "Beta"})["action"] == "inserted"

    hr_rec = {"job_id": "J1", "company": "Acme", "hr_email": "hr@acme.com", "verification_status": "Verified"}
    assert tracker.upsert_hr_contact(hr_rec)["action"] == "inserted"

    app_rec = {"job_id": "J1", "recipient": "hr@acme.com", "approval_status": "APPROVED"}
    assert tracker.upsert_email_approval(app_rec)["action"] == "inserted"

    track_rec = {"company": "Acme", "job_title": ".NET Dev", "application_status": "Applied"}
    assert tracker.upsert_application_tracking(track_rec)["action"] == "inserted"
    assert tracker.upsert_application_tracking({**track_rec, "application_status": "Interview"})["action"] == "updated"

    log_rec = {"execution_id": "EXE-1", "workflow_name": "Discovery", "execution_status": "SUCCESS"}
    assert tracker.append_automation_log(log_rec)["mode"] == "mock"


def test_sheets_rate_limit_retry_and_live_upsert(monkeypatch):
    tracker = GoogleSheetsTracker(credentials_path="creds.json", sheet_id="sheet-123")
    tracker._retry_base_delay = 0.0
    monkeypatch.setattr("app.services.sheets_tracker.time.sleep", lambda s: None)

    assert tracker._is_rate_limit_error(RuntimeError("429 Quota exceeded")) is True
    assert tracker._is_rate_limit_error(RuntimeError("400 Bad Request")) is False

    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise RuntimeError("RATE_LIMIT_EXCEEDED")
        return "ok"

    assert tracker._with_rate_limit_retry(flaky, max_retries=2) == "ok"
    assert attempts["n"] == 2

    class _FakeWS:
        def __init__(self, title, rows):
            self.title = title
            self._rows = [list(r) for r in rows]
            self.updates = []

        def get_all_values(self):
            return [list(r) for r in self._rows]

        def row_values(self, idx):
            return list(self._rows[idx - 1]) if 1 <= idx <= len(self._rows) else []

        def append_row(self, row, **kwargs):
            self._rows.append(list(row))

        def update(self, rng, values, **kwargs):
            self.updates.append((rng, values))

    class _FakeSpreadsheet:
        def __init__(self):
            self._ws = {
                name: _FakeWS(name, [cols])
                for name, cols in TABS_SCHEMA.items()
            }

        def worksheets(self):
            return list(self._ws.values())

        def worksheet(self, name):
            return self._ws[name]

        def add_worksheet(self, title, rows=1000, cols=10):
            ws = _FakeWS(title, [])
            self._ws[title] = ws
            return ws

    fake_sh = _FakeSpreadsheet()
    tracker._spreadsheet = fake_sh
    init_res = tracker.ensure_tabs_initialized()
    assert init_res["mode"] == "live"
    assert tracker.upsert_job_opportunity({"job_id": "J10", "company": "Acme"})["action"] == "inserted"
    assert tracker.upsert_job_opportunity({"job_id": "J10", "company": "Acme Updated"})["action"] == "updated"
    assert len(fake_sh.worksheet("Job Opportunities").updates) == 1


def test_gmail_attachments_draft_and_send(tmp_path, monkeypatch):
    resume = tmp_path / "Dinesh_Resume.pdf"
    cover = tmp_path / "Cover_Letter_Acme_J1.pdf"
    resume.write_bytes(b"%PDF-1.4 resume")
    cover.write_bytes(b"%PDF-1.4 cover")

    # Normalize supports JSON list, pipe-delimited, and deduplication
    norm_json = _normalize_attachment_paths(f'["{resume.as_posix()}", "{cover.as_posix()}", "{resume.as_posix()}"]')
    assert len(norm_json) == 2
    norm_pipe = _normalize_attachment_paths(f"{resume}|{cover}")
    assert len(norm_pipe) == 2

    msg = EmailMessage()
    attached = _attach_pdf_files(msg, [str(resume), str(cover)])
    assert len(attached) == 2
    filenames = [part.get_filename() for part in msg.iter_attachments()]
    assert filenames == ["Dinesh_Resume.pdf", "Dinesh_Cover_letter.pdf"]

    created_bodies = []
    sent_bodies = []

    class _FakeExec:
        def __init__(self, res):
            self._res = res

        def execute(self):
            return self._res

    fake_service = SimpleNamespace(
        users=lambda: SimpleNamespace(
            drafts=lambda: SimpleNamespace(
                create=lambda userId, body: (created_bodies.append(body) or _FakeExec({"id": "draft-1"}))
            ),
            messages=lambda: SimpleNamespace(
                send=lambda userId, body: (sent_bodies.append(body) or _FakeExec({"id": "msg-1"}))
            ),
        )
    )
    monkeypatch.setattr("app.services.gmail_service.load_gmail_service", lambda creds: fake_service)

    assert create_gmail_draft("creds.json", "hr@acme.com", "Subj", "Body", attachment_paths=[str(resume)]) == "draft-1"
    assert send_gmail_message("creds.json", "hr@acme.com", "Subj", "Body", attachment_paths=[str(cover)]) == "msg-1"
    assert len(created_bodies) == 1 and "raw" in created_bodies[0]["message"]
    assert len(sent_bodies) == 1 and "raw" in sent_bodies[0]


def test_config_materialize_secret_files_and_get_settings(tmp_path):
    oauth_target = tmp_path / "oauth.json"
    token_target = tmp_path / "gmail-token.json"
    sheets_target = tmp_path / "sheets.json"

    oauth_b64 = base64.b64encode(b'{"installed":{}}').decode("ascii")
    sheets_b64 = base64.b64encode(b'{"type":"service_account"}').decode("ascii")

    # Pre-existing file must not be overwritten
    oauth_target.write_text('{"existing":true}', encoding="utf-8")

    s = Settings(
        gmail_oauth_b64=oauth_b64,
        gmail_credentials_path=str(oauth_target),
        google_sheets_key_b64=sheets_b64,
        google_sheets_credentials_path=str(sheets_target),
    )
    materialize_secret_files(s)

    assert oauth_target.read_text(encoding="utf-8") == '{"existing":true}'
    assert sheets_target.read_text(encoding="utf-8") == '{"type":"service_account"}'
    assert not token_target.exists()
    assert get_settings().app_name == "JobPilot AI"


def test_gmail_invalid_grant_raises_auth_error_and_does_not_lock_approval(tmp_path, monkeypatch):
    from google.auth.exceptions import RefreshError
    from app.db.sqlite_store import SQLiteStore
    from app.services.gmail_service import (
        GmailAuthError,
        check_gmail_auth_status,
        load_gmail_service,
        send_approved_email,
    )

    creds_file = tmp_path / "gmail-oauth.json"
    creds_file.write_text('{"installed":{}}', encoding="utf-8")
    token_file = tmp_path / "gmail-token.json"

    # Missing token returns not_configured and raises GmailAuthError
    missing_status = check_gmail_auth_status(str(creds_file), str(token_file))
    assert missing_status["connected"] is False
    assert missing_status["status"] == "not_configured"

    token_file.write_text(
        '{"token":"old","refresh_token":"revoked","token_uri":"https://oauth2.googleapis.com/token","client_id":"cid","client_secret":"sec"}',
        encoding="utf-8",
    )

    class _ExpiredCreds:
        expired = True
        valid = False
        refresh_token = "revoked"
        expiry = None

        def refresh(self, request):
            raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(
        "google.oauth2.credentials.Credentials.from_authorized_user_file",
        lambda path, scopes: _ExpiredCreds(),
    )

    status = check_gmail_auth_status(str(creds_file), str(token_file))
    assert status["connected"] is False
    assert status["status"] == "expired_or_revoked"
    assert "invalid_grant" in status["message"]

    try:
        load_gmail_service(str(creds_file), str(token_file))
        raise AssertionError("Expected GmailAuthError")
    except GmailAuthError as exc:
        assert "invalid_grant" in str(exc)

    store = SQLiteStore(":memory:")
    store.save_email_draft("JOB-AUTH1", "hr@acme.com", "Subject", "Body")
    store.approve_email("JOB-AUTH1")

    def failing_auth(*args):
        raise GmailAuthError("Gmail OAuth token has expired or been revoked (invalid_grant).")

    res = send_approved_email(store, "JOB-AUTH1", dry_run=False, gmail_send_fn=failing_auth)
    assert res["status"] == "send_failed"
    assert res["error_code"] == "gmail_auth_required"
    # Auth failure before send must NOT lock into SEND_FAILED_LOCKED
    assert store.get_email_approval("JOB-AUTH1")["approval_status"] == "APPROVED"

    # Once re-authorized, retrying send succeeds cleanly
    res_ok = send_approved_email(store, "JOB-AUTH1", dry_run=False, gmail_send_fn=lambda *a: "msg-after-reauth")
    assert res_ok["status"] == "sent"
    assert res_ok["gmail_message_id"] == "msg-after-reauth"
    store.close()


def test_gmail_status_and_test_send_auth_error_endpoints(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main as app_main
    from app.services.gmail_service import GmailAuthError

    monkeypatch.setattr("app.main.settings.dry_run_emails", False)
    monkeypatch.setattr("app.main.settings.gmail_credentials_path", str(tmp_path / "gmail-oauth.json"))
    monkeypatch.setattr(
        "app.main.check_gmail_auth_status",
        lambda creds: {"connected": False, "status": "expired_or_revoked", "message": "Token expired"},
    )

    def raise_auth(*args, **kwargs):
        raise GmailAuthError("Gmail OAuth token expired (invalid_grant).")

    monkeypatch.setattr("app.main.send_gmail_message", raise_auth)

    client = TestClient(app_main.app)
    status_resp = client.get("/api/gmail/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "expired_or_revoked"

    send_resp = client.post("/api/gmail/test-send")
    assert send_resp.status_code == 401
    assert "invalid_grant" in send_resp.json()["detail"]


def test_auth_gmail_script_resolves_oauth_path(tmp_path, monkeypatch):
    from scripts import auth_gmail

    oauth_file = tmp_path / "custom-oauth.json"
    oauth_file.write_text('{"installed":{}}', encoding="utf-8")
    assert auth_gmail._resolve_oauth_credentials_path(str(oauth_file)) == oauth_file

    empty_cwd = tmp_path / "empty"
    empty_cwd.mkdir()
    fake_backend = tmp_path / "repo" / "backend"
    fake_backend.mkdir(parents=True)
    root_oauth = tmp_path / "repo" / "gmail-oauth.json"
    root_oauth.write_text('{"installed":{}}', encoding="utf-8")
    monkeypatch.setattr(auth_gmail, "BACKEND_DIR", fake_backend)
    monkeypatch.chdir(empty_cwd)
    assert auth_gmail._resolve_oauth_credentials_path("") == root_oauth
