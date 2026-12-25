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


def test_quiz_prompt_enforces_single_concept_plain_language():
    from app.services.quiz_bot import _build_quiz_prompt

    prompt = _build_quiz_prompt(
        [("REST APIs", "easy"), ("REST APIs", "medium"), ("REST APIs", "hard")],
        recent_questions=[],
    )
    assert "ONLY ONE single specific concept" in prompt
    assert "What is it?:" in prompt
    assert "Why is it used?:" in prompt
    assert "Simple example:" in prompt
    assert "Remember:" in prompt
    assert "simple, human-readable" in prompt
    assert "ALL based strictly on that SAME single concept" in prompt
    assert "do NOT mix multiple concepts" in prompt


def test_quiz_roadmap_helpers_and_store_progress():
    from app.services.quiz_roadmap import (
        get_next_step_index,
        get_roadmap_steps,
        get_step_context,
        get_step_index_by_id,
    )

    steps = get_roadmap_steps("C#")
    assert len(steps) >= 15
    assert steps[0].step_id == "cs-01"
    assert "C#" in steps[0].concept
    assert "Framework" in steps[1].concept

    assert get_step_index_by_id("cs-02", "C#") == 1
    assert get_step_index_by_id("missing", "C#") is None

    ctx = get_step_context(1, "C#")
    assert ctx["previous"].step_id == "cs-01"
    assert ctx["current"].step_id == "cs-02"
    assert ctx["next"].step_id == "cs-03"
    assert get_next_step_index(len(steps) - 1, "C#") == 0

    store = SQLiteStore(":memory:")
    init_state = store.get_quiz_roadmap_state("C#")
    assert init_state["current_step_index"] == 0
    assert init_state["mode"] == "roadmap"

    updated = store.set_quiz_roadmap_state("C#", current_step_index=3, mode="random")
    assert updated["current_step_index"] == 3
    assert updated["mode"] == "random"
    assert store.get_quiz_roadmap_state("C#")["current_step_index"] == 3
    store.close()


def test_roadmap_flow_explain_more_repeat_and_next_step():
    store = SQLiteStore(":memory:")
    captured_prompts: list[str] = []

    def _fake_llm(prompt: str) -> str:
        captured_prompts.append(prompt)
        if "Simple analogy" in prompt:
            return "• Simple analogy: C# is the language you speak; .NET is the kitchen that cooks it.\n• Remember: Use .NET 8+ for all new apps."
        return json.dumps(
            {
                "study_note": "• Concept: What is C# & .NET?\n• What is it?: C# is the language and .NET is the platform.",
                "questions": [
                    {
                        "topic": "C#",
                        "difficulty": "easy",
                        "question": "What role does .NET play compared to C#?",
                        "options": ["Runtime and base libraries", "Only a CSS framework", "A SQL database", "A browser engine"],
                        "correct_option_id": 0,
                        "explanation": ".NET provides the runtime (CLR) and base class libraries.",
                    },
                    {
                        "topic": "C#",
                        "difficulty": "medium",
                        "question": "Which modern .NET version is cross-platform?",
                        "options": [".NET 8", ".NET Framework 4.8", "VB6", "Classic ASP"],
                        "correct_option_id": 0,
                        "explanation": ".NET Core / .NET 8+ runs on Windows, Linux, and macOS.",
                    },
                    {
                        "topic": "C#",
                        "difficulty": "hard",
                        "question": "Where is C# most commonly used today?",
                        "options": ["Web APIs, cloud & desktop apps", "Only iOS SwiftUI", "BIOS firmware", "CSS styling"],
                        "correct_option_id": 0,
                        "explanation": "C# powers ASP.NET Core APIs, cloud services, and desktop/mobile apps.",
                    },
                ],
            }
        )

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"ok": True}

    with patch("app.services.quiz_bot.request_with_retry", return_value=mock_resp) as mock_http:
        # 1. Initial batch -> Step 1 (cs-01) with Start + Explain More buttons
        res1 = run_quiz_batch(
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            chat_id="12345",
            batch_size=3,
            source="on_demand",
            deliver_live=True,
            llm_callable=_fake_llm,
        )
        assert res1["status"] == "note_sent"
        assert res1["step_id"] == "cs-01"
        note_body = mock_http.call_args_list[0].kwargs["json"]
        kb = note_body["reply_markup"]["inline_keyboard"]
        assert kb[0][0]["callback_data"] == f"quiz:start:{res1['batch_token']}"
        assert kb[1][0]["text"] == "📖 Explain More"
        explain_cb = kb[1][0]["callback_data"]
        assert explain_cb == f"quiz:explain:cs-01:{res1['batch_token']}"

        # 2. Tap Explain More before starting test
        res_exp = handle_quiz_webhook_update(
            {"callback_query": {"id": "cb-exp", "data": explain_cb, "message": {"chat": {"id": 12345}}}},
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            allowed_chat_id="12345",
            deliver_live=True,
            llm_callable=_fake_llm,
        )
        assert res_exp["status"] == "explained"
        assert res_exp["step_id"] == "cs-01"
        exp_msg = mock_http.call_args_list[-1].kwargs["json"]
        assert "Deeper Look" in exp_msg["text"]
        assert exp_msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"quiz:start:{res1['batch_token']}"

        # 3. Start the 3-question test -> footer has Next Step, Repeat, Explain More
        res_start = handle_quiz_webhook_update(
            {"callback_query": {"id": "cb-start", "data": kb[0][0]["callback_data"], "message": {"chat": {"id": 12345}}}},
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            allowed_chat_id="12345",
            deliver_live=True,
        )
        assert res_start["status"] == "sent"
        assert res_start["sent_count"] == 3
        footer_msg = mock_http.call_args_list[-1].kwargs["json"]
        footer_kb = footer_msg["reply_markup"]["inline_keyboard"]
        assert footer_kb[0][0]["callback_data"] == "quiz:next_step:C#:cs-02"
        assert "Next Step:" in footer_kb[0][0]["text"]
        assert footer_kb[1][0]["callback_data"] == "quiz:repeat:cs-01"
        assert footer_kb[1][1]["callback_data"] == "quiz:explain:cs-01"

        # 4. Tap Next Step -> advances to cs-02 and includes Recap link in prompt
        res_next = handle_quiz_webhook_update(
            {"callback_query": {"id": "cb-next", "data": "quiz:next_step:C#:cs-02", "message": {"chat": {"id": 12345}}}},
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            allowed_chat_id="12345",
            deliver_live=True,
            llm_callable=_fake_llm,
        )
        assert res_next["status"] == "note_sent"
        assert res_next["step_id"] == "cs-02"
        assert store.get_quiz_roadmap_state("C#")["current_step_index"] == 1
        assert "Recap link:" in captured_prompts[-1]
        assert "What is C# & .NET?" in captured_prompts[-1]

        # 5. Tap Repeat -> stays on cs-02
        res_rep = handle_quiz_webhook_update(
            {"callback_query": {"id": "cb-rep", "data": "quiz:repeat:cs-02", "message": {"chat": {"id": 12345}}}},
            store,
            DEFAULT_PROFILE,
            bot_token="fake-token",
            allowed_chat_id="12345",
            deliver_live=True,
            llm_callable=_fake_llm,
        )
        assert res_rep["status"] == "note_sent"
        assert res_rep["step_id"] == "cs-02"

    store.close()


def test_normalize_study_note_splits_inline_bullets_and_indents_sections():
    from app.services.quiz_bot import _normalize_study_note

    collapsed = (
        '• Concept: What is C# & .NET? • What is it?: C# is a programming language, '
        '.NET is a runtime and framework that runs C# code. • Why is it used?: It lets '
        'developers build web, desktop, mobile, cloud, and game apps quickly. • Simple '
        'example: Console.WriteLine("Hello"); • Remember: C# + .NET = fast, versatile app building.'
    )
    formatted = _normalize_study_note(collapsed)
    expected = (
        "• Concept:\n"
        "  What is C# & .NET?\n\n"
        "• What is it?:\n"
        "  C# is a programming language, .NET is a runtime and framework that runs C# code.\n\n"
        "• Why is it used?:\n"
        "  It lets developers build web, desktop, mobile, cloud, and game apps quickly.\n\n"
        "• Simple example:\n"
        '  Console.WriteLine("Hello");\n\n'
        "• Remember:\n"
        "  C# + .NET = fast, versatile app building."
    )
    assert formatted == expected

    dash_input = "- Simple analogy: Think of it like a power outlet.\n* Plain point without colon"
    assert _normalize_study_note(dash_input) == (
        "• Simple analogy:\n  Think of it like a power outlet.\n\n• Plain point without colon"
    )
