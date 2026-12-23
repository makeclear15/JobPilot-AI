"""Unit tests for PostgresStore using mocked psycopg connections."""

import json
import psycopg
import pytest

from app.db.postgres_store import PostgresStore


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 1
        self._one = None
        self._all = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=()):
        self.conn.executed.append((sql.strip(), params))
        if self.conn.fail_next_execute:
            exc = self.conn.fail_next_execute.pop(0)
            raise exc
        if self.conn.query_handler:
            res = self.conn.query_handler(sql, params)
            if isinstance(res, dict) and ("one" in res or "all" in res or "rowcount" in res):
                self._one = res.get("one")
                self._all = res.get("all", [])
                self.rowcount = res.get("rowcount", 1)
            else:
                self._one = res
                self._all = res if isinstance(res, list) else []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _FakeConnection:
    def __init__(self, query_handler=None, fail_next_execute=None):
        self.closed = False
        self.committed = 0
        self.rolled_back = 0
        self.executed = []
        self.query_handler = query_handler
        self.fail_next_execute = list(fail_next_execute or [])

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True


def test_postgres_store_init_ping_and_close(monkeypatch):
    def handler(sql, params):
        if "COUNT(*) AS cnt FROM company_watchlist" in sql:
            return {"one": {"cnt": 0}}
        if "SELECT 1 AS ok" in sql:
            return {"one": {"ok": 1}}
        return {}

    conns = []

    def fake_connect(*args, **kwargs):
        c = _FakeConnection(query_handler=handler)
        conns.append(c)
        return c

    monkeypatch.setattr("app.db.postgres_store.psycopg.connect", fake_connect)

    store = PostgresStore("postgresql://user:pass@localhost/db")
    assert len(conns) == 1
    assert conns[0].committed == 1
    # Seeded 5 default watchlist companies + DDL statements
    assert any("INSERT INTO company_watchlist" in sql for sql, _ in conns[0].executed)
    assert store.ping() is True

    store.close()
    assert conns[0].closed is True


def test_postgres_store_reconnect_and_rollback(monkeypatch):
    def init_handler(sql, params):
        if "COUNT(*) AS cnt FROM company_watchlist" in sql:
            return {"one": {"cnt": 1}}
        if "SELECT fingerprint FROM job_opportunities" in sql:
            return {"all": [{"fingerprint": "fp-1"}, {"fingerprint": "fp-2"}]}
        return {}

    conn1 = _FakeConnection(query_handler=init_handler)
    conn2 = _FakeConnection(query_handler=init_handler)
    pool = iter([conn1, conn2])

    monkeypatch.setattr("app.db.postgres_store.psycopg.connect", lambda *a, **kw: next(pool))

    store = PostgresStore("postgresql://user:pass@localhost/db")
    # Simulate stale connection error on first _run attempt, succeeding on reconnect (conn2)
    conn1.fail_next_execute.append(psycopg.OperationalError("connection lost"))

    fps = store.get_seen_fingerprints()
    assert fps == {"fp-1", "fp-2"}
    assert conn1.closed is True

    # Non-operational error triggers rollback and re-raises
    conn2.fail_next_execute.append(RuntimeError("syntax error"))
    with pytest.raises(RuntimeError, match="syntax error"):
        store.get_seen_fingerprints()
    assert conn2.rolled_back == 1


def test_postgres_store_upsert_job_and_quiz_topics(monkeypatch):
    existing_row = {
        "job_id": "JOB-100",
        "additional_sources_json": json.dumps([]),
        "source_url": "https://example.com/1",
    }

    def handler(sql, params):
        if "COUNT(*) AS cnt FROM company_watchlist" in sql:
            return {"one": {"cnt": 1}}
        if "SELECT * FROM job_opportunities WHERE fingerprint" in sql:
            if params[0] == "fp-existing":
                return {"one": existing_row}
            return {"one": None}
        if "COUNT(*) AS cnt FROM automatic_quiz_topics" in sql:
            return {"one": {"cnt": 1}}
        if "SELECT id, topic, created_at FROM automatic_quiz_topics ORDER BY id" in sql:
            return {"all": [{"id": 1, "topic": ".NET", "created_at": "2026-12-23T00:00:00Z"}]}
        if "SELECT id, topic, created_at FROM automatic_quiz_topics WHERE LOWER(topic)" in sql:
            return {"one": {"id": 2, "topic": "C#", "created_at": "2026-12-23T00:00:00Z"}}
        if "SELECT id, topic, created_at FROM automatic_quiz_topics WHERE id" in sql:
            return {"one": {"id": 2, "topic": "C# 12", "created_at": "2026-12-23T00:00:00Z"}}
        if "DELETE FROM automatic_quiz_topics" in sql:
            return {"rowcount": 1}
        return {}

    conn = _FakeConnection(query_handler=handler)
    monkeypatch.setattr("app.db.postgres_store.psycopg.connect", lambda *a, **kw: conn)

    store = PostgresStore("postgresql://user:pass@localhost/db")

    # Insert new job
    ins = store.upsert_job_opportunity(
        {
            "job_id": "JOB-NEW",
            "fingerprint": "fp-new",
            "cross_portal_key": "cpk-new",
            "company": "Acme",
            "job_title": ".NET Dev",
            "job_description": "C# ASP.NET Core",
            "job_source": "LinkedIn",
            "source_url": "https://linkedin.com/jobs/1",
            "eligibility_status": "ELIGIBLE",
            "job_processing_status": "SCORED",
        }
    )
    assert ins["action"] == "inserted"
    assert ins["job_id"] == "JOB-NEW"

    # Merge existing job with additional source
    merged = store.upsert_job_opportunity(
        {
            "job_id": "JOB-DUP",
            "fingerprint": "fp-existing",
            "cross_portal_key": "cpk-existing",
            "company": "Acme",
            "job_title": ".NET Dev",
            "job_description": "C# ASP.NET Core",
            "job_source": "Indeed",
            "source_url": "https://indeed.com/jobs/1",
            "eligibility_status": "ELIGIBLE",
            "job_processing_status": "SCORED",
        }
    )
    assert merged == {"action": "merged", "job_id": "JOB-100", "sources_count": 2}

    # Quiz topic CRUD & validation
    topics = store.list_quiz_topics("automatic")
    assert topics[0]["topic"] == ".NET"

    with pytest.raises(ValueError, match="Unsupported quiz topic list type"):
        store.list_quiz_topics("invalid_type")

    with pytest.raises(ValueError, match="Topic cannot be empty"):
        store.add_quiz_topic("automatic", "   ")

    added = store.add_quiz_topic("automatic", "C#")
    assert added["topic"] == "C#"

    updated = store.update_quiz_topic("automatic", 2, "C# 12")
    assert updated["topic"] == "C# 12"

    assert store.delete_quiz_topic("automatic", 2) is True


def test_postgres_store_full_crud_methods(monkeypatch):
    approval_state = {"status": "PENDING"}

    def handler(sql, params):
        if "SET approval_status = 'APPROVED'" in sql:
            approval_state["status"] = "APPROVED"
        if "COUNT(*) AS cnt FROM company_watchlist" in sql:
            return {"one": {"cnt": 1}}
        if "COUNT(*) AS cnt FROM automatic_quiz_topics" in sql:
            return {"one": {"cnt": 1}}
        if "SELECT * FROM job_opportunities ORDER BY" in sql:
            return {"all": [{"job_id": "J1", "company": "Acme"}]}
        if "SELECT * FROM job_opportunities WHERE job_id" in sql:
            return {"one": {"job_id": "J1", "company": "Acme"}}
        if "SELECT * FROM job_opportunities WHERE fingerprint" in sql:
            return {"one": {"job_id": "J1"}}
        if "SELECT * FROM hr_contacts WHERE job_id" in sql:
            return {"one": {"contact_id": "C1", "job_id": "J1", "hr_email": "hr@acme.com"}}
        if "SELECT * FROM hr_contacts WHERE" in sql:
            return {"one": {"id": 1, "contact_id": "C1", "hr_email": "hr@acme.com"}}
        if "SELECT * FROM hr_contacts ORDER BY" in sql:
            return {"all": [{"contact_id": "C1"}]}
        if "SELECT * FROM email_approvals WHERE job_id" in sql:
            return {
                "one": {
                    "job_id": "J1",
                    "recipient": "hr@acme.com",
                    "email_subject": "Subj",
                    "email_body": "Body",
                    "approval_status": approval_state["status"],
                    "content_hash": "abc",
                    "gmail_message_id": None,
                }
            }
        if "SELECT * FROM email_approvals ORDER BY" in sql:
            return {"all": [{"job_id": "J1", "approval_status": "PENDING"}]}
        if "SELECT * FROM company_watchlist WHERE" in sql:
            return {"one": {"id": 1, "company_name": "Zoho", "ats_type": "greenhouse", "board_slug": "zoho"}}
        if "SELECT * FROM company_watchlist ORDER BY" in sql:
            return {"all": [{"company": "Zoho"}]}
        if "SELECT COALESCE(SUM(credits_used), 0) AS total" in sql:
            return {"one": {"total": 2}}
        if "SELECT * FROM application_tracking ORDER BY" in sql:
            return {"all": [{"company": "Acme", "job_title": ".NET Dev"}]}
        if "SELECT * FROM automation_logs ORDER BY" in sql:
            return {"all": [{"execution_id": "EXE-1"}]}
        if "SELECT profile_json FROM candidate_profile" in sql:
            return {"one": {"profile_json": json.dumps({"full_name": "Dinesh Palani"})}}
        if "SELECT 1 AS ok FROM quiz_history" in sql:
            return {"one": {"ok": 1}}
        if "SELECT question_text FROM quiz_history" in sql:
            return {"all": [{"question_text": "What is CLR?"}]}
        return {"rowcount": 1}

    conn = _FakeConnection(query_handler=handler)
    monkeypatch.setattr("app.db.postgres_store.psycopg.connect", lambda *a, **kw: conn)
    store = PostgresStore("postgresql://user:pass@localhost/db")

    assert len(store.list_jobs()) == 1
    assert store.get_job("J1")["job_id"] == "J1"
    assert store.get_job_opportunity("J1")["job_id"] == "J1"
    assert store.find_existing_job("fp", "cpk")["job_id"] == "J1"
    assert store.get_hr_contact("J1")["contact_id"] == "C1"
    assert store.mark_job_viewed("J1")["status"] == "ok"
    assert store.update_job_action("J1", "Waiting for Approval")["status"] == "ok"
    assert store.update_apply_status("J1", "Applied")["status"] == "ok"

    draft = store.save_email_draft("J1", "hr@acme.com", "Subj", "Body")
    assert draft["status"] == "PENDING"
    assert store.approve_email("J1")["status"] == "APPROVED"
    assert store.get_email_approval("J1")["job_id"] == "J1"
    assert store.mark_email_sent("J1", "gmail-1") is True
    assert store.reject_email("J1")["status"] == "REJECTED"
    store.mark_email_send_failed("J1", "503")
    assert len(store.list_email_approvals()) == 1

    store.save_hr_contact(
        {
            "contact_id": "C1",
            "job_id": "J1",
            "company": "Acme",
            "hr_email": "hr@acme.com",
            "verification_status": "Verified",
        }
    )
    assert store.get_cached_hr_by_domain_or_company("acme.com", "Acme")["contact_id"] == "C1"
    assert store.update_hr_contact("C1", {"verification_status": "Verified"})["contact_id"] == "C1"
    assert len(store.list_hr_contacts()) == 1

    assert store.list_watchlist()[0]["company"] == "Zoho"
    store.add_watchlist_item("Zoho", "greenhouse", "zoho")
    assert store.delete_watchlist_item("Zoho") is True

    store.record_api_usage("snov", "domain_search", 1)
    assert store.get_api_usage_counts("snov") == {"daily": 2, "monthly": 2}

    store.upsert_application_tracking({"job_id": "J1", "company": "Acme", "job_title": ".NET Dev"})
    assert len(store.list_application_tracking()) == 1

    store.log_automation_run("EXE-1", "Discovery", "2026-12-23T00:00:00Z", "2026-12-23T00:01:00Z", "OK")
    assert len(store.list_automation_logs()) == 1

    store.save_profile({"full_name": "Dinesh Palani"})
    assert store.load_profile()["full_name"] == "Dinesh Palani"

    assert store.has_quiz_batch_sent("2026-12-23_10:30") is True
    assert store.get_recent_quiz_questions() == ["What is CLR?"]
    store.record_quiz_question("2026-12-23_10:30", ".NET", "Beginner", "What is CLR?", "gemini")
