"""Unit tests for the dedicated JobPilot Quiz Telegram bot."""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app import main as app_main
from app.db.sqlite_store import SQLiteStore
from app.models.profile import DEFAULT_PROFILE
from app.services.quiz_bot import (
    QuizQuestion,
    TELEGRAM_MAX_EXPLANATION_LEN,
    TELEGRAM_MAX_OPTION_LEN,
    TELEGRAM_MAX_QUESTION_LEN,
    get_due_batch_keys,
    handle_quiz_webhook_update,
    normalize_quiz_question,
    run_quiz_batch,
    send_quiz_poll,
)


def test_normalize_quiz_question_enforces_telegram_limits_and_uniqueness():
    raw = QuizQuestion(
        topic="ASP.NET Core",
        difficulty="EXPERT",
        question="Q" * 350,
        options=["Same", "Same", "B" * 150, ""],
        correct_option_id=0,
        explanation="E" * 260,
    )
    norm = normalize_quiz_question(raw)
    assert len(norm.question) <= TELEGRAM_MAX_QUESTION_LEN
    assert len(norm.explanation) <= TELEGRAM_MAX_EXPLANATION_LEN
    assert len(norm.options) == 4
    assert all(1 <= len(opt) <= TELEGRAM_MAX_OPTION_LEN for opt in norm.options)
    assert len({o.lower() for o in norm.options}) == 4
    assert norm.difficulty == "medium"
    assert 0 <= norm.correct_option_id <= 3


def test_due_batch_keys_ist_and_deduplication():
    store = SQLiteStore(":memory:")
    # 05:05 UTC == 10:35 IST -> only 10:30 batch due
    now_morning = datetime(2026, 12, 20, 5, 5, tzinfo=timezone.utc)
    assert get_due_batch_keys(store, "10:30,13:30,16:30", now_utc=now_morning) == ["2026-12-20_10:30"]

    # Record 10:30 batch -> no longer due
    store.record_quiz_question("2026-12-20_10:30", "C#", "easy", "What is CLR?", "scheduled")
    assert get_due_batch_keys(store, "10:30,13:30,16:30", now_utc=now_morning) == []

    # 11:30 UTC == 17:00 IST -> 13:30 and 16:30 due (catch-up), 10:30 skipped
    now_evening = datetime(2026, 12, 20, 11, 30, tzinfo=timezone.utc)
    assert get_due_batch_keys(store, "10:30,13:30,16:30", now_utc=now_evening) == [
        "2026-12-20_13:30",
        "2026-12-20_16:30",
    ]
    store.close()


def test_run_quiz_batch_custom_llm_and_dedupe():
    store = SQLiteStore(":memory:")
    mock_payload = json.dumps(
        {
            "questions": [
                {
                    "topic": ".NET",
                    "difficulty": "easy",
                    "question": "What does IEnumerable<T> represent?",
                    "options": ["Forward-only sequence", "SQL table", "Thread pool", "HTTP header"],
                    "correct_option_id": 0,
                    "explanation": "IEnumerable<T> enables forward iteration over a collection.",
                },
                {
                    "topic": "Angular",
                    "difficulty": "medium",
                    "question": "Which decorator defines an Angular component?",
                    "options": ["@Component", "@Injectable", "@Directive", "@Pipe"],
                    "correct_option_id": 0,
                    "explanation": "@Component attaches template, styles, and selector metadata.",
                },
                {
                    "topic": "SQL Server",
                    "difficulty": "hard",
                    "question": "What does NOLOCK risk during reads?",
                    "options": ["Dirty reads", "Index rebuild", "Deadlock loop", "Schema drop"],
                    "correct_option_id": 0,
                    "explanation": "NOLOCK reads uncommitted data which may later be rolled back.",
                },
            ]
        }
    )

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"ok": True}

    with patch("app.services.quiz_bot.request_with_retry", return_value=mock_resp) as mock_http:
        res = run_quiz_batch(
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            chat_id="12345",
            batch_size=3,
            source="scheduled",
            batch_key="2026-12-20_10:30",
            deliver_live=True,
            llm_callable=lambda _p: mock_payload,
        )
        assert res["status"] == "sent"
        assert res["sent_count"] == 3
        assert res["mode"] == "custom_llm"
        assert store.has_quiz_batch_sent("2026-12-20_10:30") is True
        assert len(store.get_recent_quiz_questions(limit=10)) == 3
        # 3 sendPoll calls + 1 footer sendMessage call
        assert mock_http.call_count == 4
        first_poll = mock_http.call_args_list[0].kwargs["json"]
        assert first_poll["type"] == "quiz"
        assert len(first_poll["options"]) == 4

        # Second call for same scheduled batch must skip
        res_dup = run_quiz_batch(
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            chat_id="12345",
            batch_size=3,
            source="scheduled",
            batch_key="2026-12-20_10:30",
            deliver_live=True,
            llm_callable=lambda _p: mock_payload,
        )
        assert res_dup["status"] == "already_sent"
        assert res_dup["sent_count"] == 0
    store.close()


def test_fallback_bank_used_when_llm_fails():
    store = SQLiteStore(":memory:")

    def _boom(_prompt: str) -> str:
        raise RuntimeError("LLM unavailable")

    res = run_quiz_batch(
        store,
        DEFAULT_PROFILE,
        bot_token="",
        chat_id="",
        batch_size=3,
        source="on_demand",
        deliver_live=False,
        llm_callable=_boom,
    )
    assert res["status"] == "sent"
    assert res["mode"] == "fallback_bank"
    assert res["sent_count"] == 3
    store.close()


def test_send_quiz_poll_payload():
    q = QuizQuestion(
        topic="Angular",
        difficulty="easy",
        question="What is Angular CLI command to generate a service?",
        options=["ng generate service", "ng make svc", "npm init service", "ng new svc"],
        correct_option_id=0,
        explanation="ng g s creates a service scaffold.",
    )
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"ok": True}
    with patch("app.services.quiz_bot.request_with_retry", return_value=mock_resp) as mock_http:
        assert send_quiz_poll("tok", "999", q, index=1, total=3) is True
        body = mock_http.call_args.kwargs["json"]
        assert body["chat_id"] == "999"
        assert body["type"] == "quiz"
        assert body["is_anonymous"] is False
        assert body["correct_option_id"] == 0
        assert body["explanation"] == "ng g s creates a service scaffold."
        assert body["question"].startswith("[1/3 • Angular • Easy]\nWhat is Angular CLI")


def test_handle_quiz_webhook_update_auth_and_commands():
    store = SQLiteStore(":memory:")
    # Unauthorized chat ignored
    res_unauth = handle_quiz_webhook_update(
        {"message": {"chat": {"id": 9999}, "text": "/quiz"}},
        store,
        DEFAULT_PROFILE,
        bot_token="tok",
        allowed_chat_id="12345",
        deliver_live=False,
    )
    assert res_unauth["status"] == "ignored"
    assert res_unauth["reason"] == "unauthorized_chat"

    # Authorized /quiz triggers 3 questions
    res_cmd = handle_quiz_webhook_update(
        {"message": {"chat": {"id": 12345}, "text": "/quiz"}},
        store,
        DEFAULT_PROFILE,
        bot_token="tok",
        allowed_chat_id="12345",
        deliver_live=False,
    )
    assert res_cmd["status"] == "sent"
    assert res_cmd["sent_count"] == 3

    # Authorized quiz:next callback triggers 3 more questions
    res_cb = handle_quiz_webhook_update(
        {"callback_query": {"id": "cb1", "data": "quiz:next", "message": {"chat": {"id": 12345}}}},
        store,
        DEFAULT_PROFILE,
        bot_token="tok",
        allowed_chat_id="12345",
        deliver_live=False,
    )
    assert res_cb["status"] == "sent"
    assert res_cb["sent_count"] == 3
    store.close()


def test_webhook_endpoint_secret_validation():
    client = TestClient(app_main.app)
    orig_secret = app_main.settings.quiz_webhook_secret
    orig_token = app_main.settings.quiz_bot_token
    orig_chat = app_main.settings.telegram_chat_id
    try:
        app_main.settings.quiz_webhook_secret = "my-secret"
        app_main.settings.quiz_bot_token = ""
        app_main.settings.telegram_chat_id = "12345"

        r_bad = client.post(
            "/webhooks/quiz-telegram",
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            json={"message": {"chat": {"id": 12345}, "text": "/quiz"}},
        )
        assert r_bad.status_code == 403

        r_ok = client.post(
            "/webhooks/quiz-telegram",
            headers={"X-Telegram-Bot-Api-Secret-Token": "my-secret"},
            json={"message": {"chat": {"id": 99999}, "text": "/quiz"}},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["ok"] is True
        assert r_ok.json()["status"] == "ignored"
    finally:
        app_main.settings.quiz_webhook_secret = orig_secret
        app_main.settings.quiz_bot_token = orig_token
        app_main.settings.telegram_chat_id = orig_chat


def test_run_quiz_batch_with_topic_override():
    store = SQLiteStore(":memory:")
    captured_prompts = []

    def _capture(prompt: str) -> str:
        captured_prompts.append(prompt)
        return json.dumps(
            {
                "questions": [
                    {
                        "topic": "Angular",
                        "difficulty": "easy",
                        "question": f"Angular question {i}?",
                        "options": ["Right", "Wrong 1", "Wrong 2", "Wrong 3"],
                        "correct_option_id": 0,
                        "explanation": "Explanation text.",
                    }
                    for i in range(1, 4)
                ]
            }
        )

    res = run_quiz_batch(
        store,
        DEFAULT_PROFILE,
        bot_token="",
        chat_id="",
        batch_size=3,
        source="on_demand",
        topic="Angular",
        deliver_live=False,
        llm_callable=_capture,
    )
    assert res["status"] == "sent"
    assert res["topic"] == "Angular"
    assert res["sent_count"] == 3
    assert len(captured_prompts) == 1
    assert captured_prompts[0].count('topic="Angular"') == 3
    store.close()


def test_quiz_topic_tables_crud_and_seeding():
    store = SQLiteStore(":memory:")
    auto_initial = store.list_quiz_topics("automatic")
    assert len(auto_initial) >= 10
    assert any(t["topic"] == ".NET" for t in auto_initial)
    assert any(t["topic"] == "Angular" for t in auto_initial)

    assert store.list_quiz_topics("custom") == []

    added = store.add_quiz_topic("custom", "System Design")
    assert added["topic"] == "System Design"
    assert len(store.list_quiz_topics("custom")) == 1

    updated = store.update_quiz_topic("custom", added["id"], "Microservices")
    assert updated is not None and updated["topic"] == "Microservices"

    assert store.delete_quiz_topic("custom", added["id"]) is True
    assert store.list_quiz_topics("custom") == []

    # Invalid list type raises ValueError
    try:
        store.list_quiz_topics("unknown")
        assert False, "Expected ValueError"
    except ValueError:
        pass
    store.close()


def test_interview_pattern_prompt_allows_repeated_questions():
    store = SQLiteStore(":memory:")
    store.record_quiz_question(None, "C#", "medium", "What is CLR?", "on_demand")
    captured_prompts = []

    def _capture(prompt: str) -> str:
        captured_prompts.append(prompt)
        return json.dumps(
            {
                "questions": [
                    {
                        "topic": "C#",
                        "difficulty": "medium",
                        "question": "What is CLR?",
                        "options": ["Common Language Runtime", "CSS Layout Rule", "Cache Lock Ring", "Core Loop Runner"],
                        "correct_option_id": 0,
                        "explanation": "CLR manages .NET code execution, memory, and type safety.",
                    }
                ]
            }
        )

    res = run_quiz_batch(
        store,
        DEFAULT_PROFILE,
        bot_token="",
        chat_id="",
        batch_size=1,
        source="on_demand",
        deliver_live=False,
        llm_callable=_capture,
    )
    assert res["status"] == "sent"
    assert res["sent_count"] == 1
    assert len(captured_prompts) == 1
    assert "interview" in captured_prompts[0].lower()
    assert "Do NOT repeat" not in captured_prompts[0]
    store.close()


def test_study_note_sent_before_quiz_polls_and_in_fallback():
    store = SQLiteStore(":memory:")
    payload_with_note = json.dumps(
        {
            "study_note": "• ASP.NET Core: Scoped lifetime creates one instance per HTTP request.\n• C#: await yields control without blocking the thread.",
            "questions": [
                {
                    "topic": "ASP.NET Core",
                    "difficulty": "easy",
                    "question": "Which DI lifetime creates one instance per HTTP request?",
                    "options": ["Scoped", "Singleton", "Transient", "Static"],
                    "correct_option_id": 0,
                    "explanation": "AddScoped creates one instance per HTTP request.",
                },
                {
                    "topic": "C#",
                    "difficulty": "medium",
                    "question": "Which keyword yields an async method without blocking?",
                    "options": ["await", "lock", "yield", "volatile"],
                    "correct_option_id": 0,
                    "explanation": "await suspends execution asynchronously.",
                },
                {
                    "topic": "SQL Server",
                    "difficulty": "medium",
                    "question": "How many clustered indexes can a SQL Server table have?",
                    "options": ["Only 1", "Up to 5", "Up to 999", "Unlimited"],
                    "correct_option_id": 0,
                    "explanation": "Only one clustered index defines physical row order.",
                },
            ],
        }
    )

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"ok": True}

    with patch("app.services.quiz_bot.request_with_retry", return_value=mock_resp) as mock_http:
        res = run_quiz_batch(
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            chat_id="12345",
            batch_size=3,
            source="scheduled",
            batch_key="2026-12-24_10:30",
            deliver_live=True,
            llm_callable=lambda _p: payload_with_note,
        )
        assert res["status"] == "note_sent"
        assert res["sent_count"] == 0
        assert res["pending_count"] == 3
        assert res["batch_token"]
        assert "Scoped lifetime" in res["study_note"]
        assert store.has_quiz_batch_sent("2026-12-24_10:30") is True

        # Only 1 sendMessage (study note + Start 3-Question Test button) was sent initially
        assert mock_http.call_count == 1
        note_body = mock_http.call_args_list[0].kwargs["json"]
        assert "Quick Concept Note" in note_body["text"]
        btn = note_body["reply_markup"]["inline_keyboard"][0][0]
        assert btn["text"] == "📝 Start 3-Question Test"
        assert btn["callback_data"] == f"quiz:start:{res['batch_token']}"

        # User taps 'Start 3-Question Test' -> sends 3 polls + 1 footer (4 calls, total 5)
        res_start = handle_quiz_webhook_update(
            {"callback_query": {"id": "cb-start", "data": btn["callback_data"], "message": {"chat": {"id": 12345}}}},
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            allowed_chat_id="12345",
            deliver_live=True,
        )
        assert res_start["status"] == "sent"
        assert res_start["sent_count"] == 3
        # 1 note + 1 answerCallbackQuery + 3 sendPoll + 1 footer = 6
        assert mock_http.call_count == 6

        # Double-tapping the same Start button does not resend polls
        res_dup = handle_quiz_webhook_update(
            {"callback_query": {"id": "cb-start2", "data": btn["callback_data"], "message": {"chat": {"id": 12345}}}},
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            allowed_chat_id="12345",
            deliver_live=True,
        )
        assert res_dup["status"] == "already_started"
        assert res_dup["sent_count"] == 0

    # Single-topic-per-batch check: all 3 slots share one topic when no topic_override is passed
    from app.services.quiz_bot import pick_topics_and_difficulties

    pairs = pick_topics_and_difficulties(["C#", "Angular", "SQL Server"], batch_size=3)
    assert len(pairs) == 3
    assert len({t for t, _d in pairs}) == 1

    # Fallback mode also builds a brief study_note matching the questions
    res_fb = run_quiz_batch(
        store,
        DEFAULT_PROFILE,
        bot_token="",
        chat_id="",
        batch_size=3,
        source="on_demand",
        deliver_live=False,
        llm_callable=lambda _p: (_ for _ in ()).throw(RuntimeError("down")),
    )
    assert res_fb["mode"] == "fallback_bank"
    assert res_fb["study_note"].startswith("• ")
    store.close()
