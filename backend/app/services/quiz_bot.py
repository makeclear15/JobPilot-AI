"""Dedicated JobPilot Quiz Telegram bot service (native quiz polls + IST scheduler)."""

import json
import random
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from app.core.http_retry import request_with_retry
from app.core.logging import get_logger, log_error
from app.models.profile import CandidateProfile, DEFAULT_PROFILE
from app.services.quiz_roadmap import (
    get_next_step_index,
    get_step_context,
    get_step_index_by_id,
)

logger = get_logger("services.quiz_bot")

IST_OFFSET = timedelta(hours=5, minutes=30)
IST_TZ = timezone(IST_OFFSET, name="IST")

TELEGRAM_MAX_QUESTION_LEN = 300
TELEGRAM_MAX_OPTION_LEN = 100
TELEGRAM_MAX_EXPLANATION_LEN = 200
TELEGRAM_MAX_STUDY_NOTE_LEN = 1200

DIFFICULTY_ROTATION = ("easy", "medium", "hard")

_FALLBACK_BANK: List[Dict[str, Any]] = [
    {
        "topic": "ASP.NET Core",
        "difficulty": "easy",
        "question": "Which DI lifetime creates one instance per HTTP request in ASP.NET Core?",
        "options": ["Scoped", "Singleton", "Transient", "Static"],
        "correct_option_id": 0,
        "explanation": "AddScoped creates a single service instance per HTTP client request and disposes it when the request ends.",
    },
    {
        "topic": "C#",
        "difficulty": "medium",
        "question": "In C#, which keyword yields an async method without blocking?",
        "options": ["await", "lock", "yield", "volatile"],
        "correct_option_id": 0,
        "explanation": "await suspends method execution asynchronously and frees the thread until the awaited Task completes.",
    },
    {
        "topic": "Angular",
        "difficulty": "medium",
        "question": "Which RxJS operator cancels the prior inner observable on new values?",
        "options": ["switchMap", "mergeMap", "concatMap", "tap"],
        "correct_option_id": 0,
        "explanation": "switchMap unsubscribes from any prior inner observable on each new emission, ideal for typeahead search.",
    },
    {
        "topic": "SQL Server",
        "difficulty": "medium",
        "question": "How many clustered indexes can a SQL Server table have?",
        "options": ["Only 1", "Up to 5", "Up to 999", "Unlimited"],
        "correct_option_id": 0,
        "explanation": "A table can have only one clustered index because it defines the physical sort order of the data rows.",
    },
    {
        "topic": "Entity Framework",
        "difficulty": "easy",
        "question": "Which EF Core method skips change tracking for faster reads?",
        "options": ["AsNoTracking()", "Include()", "Find()", "Attach()"],
        "correct_option_id": 0,
        "explanation": "AsNoTracking() tells EF Core not to snapshot entities in the ChangeTracker, reducing memory and CPU overhead.",
    },
    {
        "topic": "REST APIs",
        "difficulty": "easy",
        "question": "Which HTTP status code fits a POST that creates a resource?",
        "options": ["201 Created", "200 OK", "204 No Content", "304 Not Modified"],
        "correct_option_id": 0,
        "explanation": "201 Created indicates success and that a new resource has been created, typically with a Location header.",
    },
    {
        "topic": "Angular",
        "difficulty": "hard",
        "question": "With ChangeDetectionStrategy.OnPush, when does Angular re-check?",
        "options": [
            "New @Input reference or async pipe emit",
            "Every setTimeout tick globally",
            "Any object property mutation inside parent",
            "Only on full browser reload",
        ],
        "correct_option_id": 0,
        "explanation": "OnPush triggers checks on new Input references, events inside the component, async pipe emissions, or manual markForCheck().",
    },
    {
        "topic": ".NET",
        "difficulty": "hard",
        "question": "Why reuse HttpClient or use IHttpClientFactory over 'using new'?",
        "options": [
            "Avoids socket exhaustion & handles DNS refresh",
            "HttpClient is not supported in .NET 8+",
            "It disables TLS encryption",
            "It prevents JSON deserialization",
        ],
        "correct_option_id": 0,
        "explanation": "Disposing HttpClient repeatedly leaves sockets in TIME_WAIT; IHttpClientFactory pools handlers and refreshes DNS safely.",
    },
    {
        "topic": "Git",
        "difficulty": "easy",
        "question": "Which Git command safely undoes a commit without rewriting history?",
        "options": ["git revert", "git reset --hard", "git rebase -i", "git push --force"],
        "correct_option_id": 0,
        "explanation": "git revert appends a new inverse commit, keeping shared branch history intact.",
    },
]


class QuizQuestion(BaseModel):
    topic: str = Field(..., min_length=1)
    difficulty: str = Field(default="medium")
    question: str = Field(..., min_length=5)
    options: List[str] = Field(..., min_length=4, max_length=4)
    correct_option_id: int = Field(..., ge=0, le=3)
    explanation: str = Field(default="")


class QuizBatchPayload(BaseModel):
    study_note: str = Field(default="")
    questions: List[QuizQuestion] = Field(..., min_length=1)


def _normalize_study_note(text: str) -> str:
    """Clean, split inline bullets, indent, and bound the study note for Telegram reading."""
    raw = (text or "").strip()
    if not raw:
        return ""

    # Split inline '•' bullets onto separate lines (LLMs often collapse bullets into one paragraph).
    raw = re.sub(r"\s*•\s+", "\n• ", raw)

    blocks: List[str] = []
    for raw_line in raw.splitlines():
        cleaned = " ".join(raw_line.split()).strip()
        if not cleaned:
            continue
        if cleaned.startswith(("- ", "* ")):
            cleaned = "• " + cleaned[2:].strip()

        # Format '• Label: body' as a bullet header followed by an indented body line.
        m = re.match(r"^•\s*([^:\n/\"'()]{2,32}:)\s+(.+)$", cleaned)
        if m:
            label, body = m.group(1).strip(), m.group(2).strip()
            blocks.append(f"• {label}\n  {body}")
        else:
            blocks.append(cleaned)

    joined = "\n\n".join(blocks).strip()
    if len(joined) <= TELEGRAM_MAX_STUDY_NOTE_LEN:
        return joined
    return joined[: TELEGRAM_MAX_STUDY_NOTE_LEN - 1].rstrip() + "…"


def _truncate(text: str, max_len: int) -> str:
    clean = " ".join((text or "").split()).strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def normalize_quiz_question(q: QuizQuestion) -> QuizQuestion:
    """Enforce Telegram sendPoll character limits and ensure 4 unique non-empty options."""
    topic = (q.topic or "General").strip()
    difficulty = (q.difficulty or "medium").strip().lower()
    if difficulty not in DIFFICULTY_ROTATION:
        difficulty = "medium"

    question_text = _truncate(q.question, TELEGRAM_MAX_QUESTION_LEN)
    explanation = _truncate(q.explanation, TELEGRAM_MAX_EXPLANATION_LEN)

    raw_opts = [_truncate(opt, TELEGRAM_MAX_OPTION_LEN) or f"Option {i + 1}" for i, opt in enumerate(q.options[:4])]
    while len(raw_opts) < 4:
        raw_opts.append(f"None of the above ({len(raw_opts) + 1})")

    # Guarantee option uniqueness for Telegram sendPoll
    seen = set()
    unique_opts: List[str] = []
    for idx, opt in enumerate(raw_opts):
        candidate = opt
        if candidate.lower() in seen:
            suffix = f" ({idx + 1})"
            candidate = _truncate(candidate, TELEGRAM_MAX_OPTION_LEN - len(suffix)) + suffix
        seen.add(candidate.lower())
        unique_opts.append(candidate)

    correct_idx = max(0, min(3, int(q.correct_option_id)))
    return QuizQuestion(
        topic=topic,
        difficulty=difficulty,
        question=question_text,
        options=unique_opts,
        correct_option_id=correct_idx,
        explanation=explanation,
    )


def shuffle_question_options(q: QuizQuestion, rng: Optional[random.Random] = None) -> QuizQuestion:
    """Shuffle options so the correct answer is not always at index 0."""
    r = rng or random
    indexed = list(enumerate(q.options))
    r.shuffle(indexed)
    new_opts = [opt for _, opt in indexed]
    new_correct = next(i for i, (orig_i, _) in enumerate(indexed) if orig_i == q.correct_option_id)
    return q.model_copy(update={"options": new_opts, "correct_option_id": new_correct})


def pick_topics_and_difficulties(
    skills: List[str],
    batch_size: int = 3,
    rng: Optional[random.Random] = None,
    topic_override: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Select one topic for the entire batch paired with rotated difficulty."""
    r = rng or random
    count = max(1, int(batch_size))
    diffs = list(DIFFICULTY_ROTATION)
    r.shuffle(diffs)
    forced = (topic_override or "").strip()
    if forced:
        return [(forced, diffs[i % len(diffs)]) for i in range(count)]

    pool = [s.strip() for s in (skills or []) if s and s.strip()]
    if not pool:
        pool = list(DEFAULT_PROFILE.core_skills)
    chosen_topic = r.choice(pool)
    return [(chosen_topic, diffs[i % len(diffs)]) for i in range(count)]


def _build_quiz_prompt(
    pairs: List[Tuple[str, str]],
    recent_questions: Optional[List[str]] = None,
    roadmap_ctx: Optional[Dict[str, Any]] = None,
) -> str:
    """Build a single-concept, plain-language micro-lesson prompt + aligned MCQs."""
    _ = recent_questions  # Repeated high-frequency interview questions are intentionally allowed.
    topics_block = "\n".join(
        f"- Question {i + 1}: topic=\"{topic}\", difficulty=\"{diff}\""
        for i, (topic, diff) in enumerate(pairs)
    )

    if roadmap_ctx and roadmap_ctx.get("current"):
        cur = roadmap_ctx["current"]
        prev = roadmap_ctx.get("previous")
        idx = int(roadmap_ctx.get("index", 0)) + 1
        total = int(roadmap_ctx.get("total", 1))
        recap_rule = (
            f"• Recap link: <1 plain sentence connecting previous step \"{prev.concept}\" to today's step \"{cur.concept}\">\n"
            if prev
            else ""
        )
        return (
            f"You are teaching Step {idx}/{total} ({cur.stage}) of a beginner-to-advanced {cur.track} study roadmap.\n"
            f"Exact concept for this batch: \"{cur.concept}\"\n"
            f"Focus hint: {cur.summary_hint}\n"
            "Step 1: Write a clear, simple, human-readable `study_note` explaining ONLY this ONE concept "
            "in plain everyday English (avoid heavy jargon; explain it so anyone can grasp it on the first read).\n"
            "Structure `study_note` with short '• ' bullet lines:\n"
            f"{recap_rule}"
            f"• Concept: {cur.concept}\n"
            "• What is it?: <1-2 simple sentences explaining it clearly>\n"
            "• Why is it used?: <1-2 simple sentences on the real problem it solves>\n"
            "• Simple example: <1 short, relatable real-life or C# code example>\n"
            "• Remember: <1 crisp takeaway line>\n"
            "Keep `study_note` plain text and <= 900 chars so it reads easily on mobile.\n"
            f"Step 2: Generate EXACTLY one technical interview MCQ per slot below, ALL based strictly on \"{cur.concept}\" "
            "(test different angles: what it is, why/when it matters, and a practical scenario). "
            "Do NOT mix multiple concepts or jump ahead to later topics.\n"
            "Slots:\n"
            f"{topics_block}\n\n"
            "Strict rules:\n"
            "1. Return ONLY valid JSON with keys \"study_note\" (string) and \"questions\" (array of objects).\n"
            "2. `study_note` must teach ONLY this single roadmap concept in simple, human-readable language (<= 900 chars).\n"
            "3. ALL questions must test this exact same single concept.\n"
            "4. Each question object must have: topic (string), difficulty (easy|medium|hard), "
            "question (string, SHORT 1-line interview question: ideally <= 80 chars, STRICT MAX 100 chars), "
            "options (array of EXACTLY 4 distinct strings, each MAX 90 chars), "
            "correct_option_id (integer 0, 1, 2, or 3), "
            "explanation (string, simple and human-readable, MAX 180 chars).\n"
            "5. Exactly 1 option is the best interview answer and 3 are realistic wrong distractors.\n"
            "6. Keep both `study_note` and every question simple, clear, and easy to scan on mobile.\n"
        )

    batch_topic = pairs[0][0] if pairs else "Software Engineering"
    return (
        f"You are preparing a quick, easy-to-understand micro-lesson inside \"{batch_topic}\" "
        "for a software engineer with 2-4 years of experience.\n"
        f"Step 1: Pick ONLY ONE single specific concept within \"{batch_topic}\" "
        "(for example, inside \"REST APIs\" pick just \"Idempotency\" — do NOT mix multiple concepts like "
        "Idempotency, Statelessness, and Richardson Maturity Level in the same note).\n"
        "Step 2: Write a clear, simple, human-readable `study_note` explaining ONLY that ONE concept "
        "in plain everyday English (avoid heavy jargon; explain it so anyone can grasp it on the first read).\n"
        "Structure `study_note` with short '• ' bullet lines:\n"
        "• Concept: <Name of the single concept>\n"
        "• What is it?: <1-2 simple sentences explaining it clearly>\n"
        "• Why is it used?: <1-2 simple sentences on the real problem it solves>\n"
        "• Simple example: <1 short, relatable real-life or API/code example>\n"
        "• Remember: <1 crisp takeaway line>\n"
        "Keep `study_note` plain text and <= 900 chars so it reads easily on mobile.\n"
        "Step 3: Generate EXACTLY one technical interview MCQ per slot below, ALL based strictly on that "
        "SAME single concept taught in `study_note` (test different angles: what it is, why/when it matters, "
        "and a practical scenario). Do NOT introduce unrelated concepts in the questions.\n"
        "Repeating classic or high-frequency interview questions from earlier sessions is completely fine.\n"
        "Slots:\n"
        f"{topics_block}\n\n"
        "Strict rules:\n"
        "1. Return ONLY valid JSON with keys \"study_note\" (string) and \"questions\" (array of objects).\n"
        "2. `study_note` must teach ONLY ONE concept in simple, human-readable language (<= 900 chars).\n"
        "3. ALL questions must test that exact same single concept.\n"
        "4. Each question object must have: topic (string), difficulty (easy|medium|hard), "
        "question (string, SHORT 1-line interview question: ideally <= 80 chars, STRICT MAX 100 chars), "
        "options (array of EXACTLY 4 distinct strings, each MAX 90 chars), "
        "correct_option_id (integer 0, 1, 2, or 3), "
        "explanation (string, simple and human-readable, MAX 180 chars).\n"
        "5. Exactly 1 option is the best interview answer and 3 are realistic wrong distractors.\n"
        "6. Keep both `study_note` and every question simple, clear, and easy to scan on mobile.\n"
    )


def _call_groq_quiz(api_key: str, model: str, prompt: str) -> str:
    schema_hint = json.dumps(QuizBatchPayload.model_json_schema())
    resp = request_with_retry(
        "POST",
        "https://api.groq.com/openai/v1/chat/completions",
        max_attempts=2,
        headers={"Authorization": f"Bearer {api_key.strip()}", "Content-Type": "application/json"},
        json={
            "model": model or "openai/gpt-oss-20b",
            "response_format": {"type": "json_object"},
            "temperature": 0.7,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a senior .NET & Angular technical interviewer. "
                        f"Return ONLY valid JSON matching this schema: {schema_hint}"
                    ),
                },
                {"role": "user", "content": prompt},
            ],
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def _call_gemini_quiz(api_key: str, model: str, prompt: str) -> str:
    from google import genai  # type: ignore

    client = genai.Client(api_key=api_key)
    interaction = client.interactions.create(
        model=model,
        input=prompt,
        store=False,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": QuizBatchPayload.model_json_schema(),
        },
    )
    return interaction.output_text or ""


def _parse_quiz_batch(raw_text: str, expected_count: int) -> Tuple[str, List[QuizQuestion]]:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    parsed = QuizBatchPayload.model_validate(json.loads(cleaned))
    note = _normalize_study_note(parsed.study_note)
    questions = [normalize_quiz_question(q) for q in parsed.questions[:expected_count]]
    return note, questions


def _fallback_questions(
    count: int,
    recent_questions: Optional[List[str]] = None,
    rng: Optional[random.Random] = None,
    topic_override: Optional[str] = None,
) -> Tuple[str, List[QuizQuestion]]:
    _ = recent_questions  # Repeated interview questions are allowed.
    r = rng or random
    forced = (topic_override or "").strip().lower()
    base_pool = list(_FALLBACK_BANK)
    if not forced:
        chosen_topic = r.choice(sorted({item["topic"] for item in base_pool}))
        forced = chosen_topic.lower()
    matched = [item for item in base_pool if forced in item["topic"].lower() or forced in item["question"].lower()]
    if matched:
        base_pool = matched + [item for item in base_pool if item not in matched]
    chosen = r.sample(base_pool, min(count, len(base_pool)))
    questions = [shuffle_question_options(normalize_quiz_question(QuizQuestion(**item)), r) for item in chosen]
    bullets = [f"• {q.topic}: {q.explanation}" for q in questions if q.explanation]
    note = _normalize_study_note("\n".join(bullets))
    return note, questions


def generate_quiz_batch(
    skills: List[str],
    batch_size: int = 3,
    recent_questions: Optional[List[str]] = None,
    groq_api_key: str = "",
    groq_model: str = "openai/gpt-oss-20b",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    llm_callable: Optional[Callable[[str], str]] = None,
    rng: Optional[random.Random] = None,
    topic: Optional[str] = None,
    roadmap_ctx: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[QuizQuestion], str]:
    """Generate a brief concept `study_note` + `batch_size` aligned interview MCQs."""
    recent = recent_questions or []
    effective_topic = topic
    if roadmap_ctx and roadmap_ctx.get("current") and not effective_topic:
        effective_topic = roadmap_ctx["current"].concept
    pairs = pick_topics_and_difficulties(skills, batch_size=batch_size, rng=rng, topic_override=effective_topic)
    prompt = _build_quiz_prompt(pairs, recent, roadmap_ctx=roadmap_ctx)

    if llm_callable is not None:
        try:
            note, qs = _parse_quiz_batch(llm_callable(prompt), batch_size)
            if qs:
                return note, [shuffle_question_options(q, rng) for q in qs], "custom_llm"
        except Exception as exc:
            log_error(logger, "quiz_custom_llm", exc, warn_only=True)

    if groq_api_key.strip():
        try:
            raw = _call_groq_quiz(groq_api_key, groq_model, prompt)
            note, qs = _parse_quiz_batch(raw, batch_size)
            if qs:
                return note, [shuffle_question_options(q, rng) for q in qs], "groq"
        except Exception as exc:
            log_error(logger, "quiz_groq_generate", exc, warn_only=True)

    if gemini_api_key.strip():
        try:
            raw = _call_gemini_quiz(gemini_api_key, gemini_model, prompt)
            note, qs = _parse_quiz_batch(raw, batch_size)
            if qs:
                return note, [shuffle_question_options(q, rng) for q in qs], "gemini"
        except Exception as exc:
            log_error(logger, "quiz_gemini_generate", exc, warn_only=True)

    note, qs = _fallback_questions(batch_size, recent, rng=rng, topic_override=topic)
    return note, qs, "fallback_bank"


def generate_quiz_questions(
    skills: List[str],
    batch_size: int = 3,
    recent_questions: Optional[List[str]] = None,
    groq_api_key: str = "",
    groq_model: str = "openai/gpt-oss-20b",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    llm_callable: Optional[Callable[[str], str]] = None,
    rng: Optional[random.Random] = None,
    topic: Optional[str] = None,
) -> Tuple[List[QuizQuestion], str]:
    """Generate `batch_size` interview MCQs via Groq -> Gemini -> built-in fallback."""
    _note, qs, mode = generate_quiz_batch(
        skills=skills,
        batch_size=batch_size,
        recent_questions=recent_questions,
        groq_api_key=groq_api_key,
        groq_model=groq_model,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        llm_callable=llm_callable,
        rng=rng,
        topic=topic,
    )
    return qs, mode


def parse_batch_times_ist(raw: str) -> List[Tuple[int, int]]:
    """Parse comma-separated HH:MM strings (e.g. '10:30,13:30,16:30') into (hour, minute) tuples."""
    slots: List[Tuple[int, int]] = []
    for part in (raw or "").split(","):
        token = part.strip()
        if not token or ":" not in token:
            continue
        hh, mm = token.split(":", 1)
        if hh.isdigit() and mm.isdigit():
            h, m = int(hh), int(mm)
            if 0 <= h <= 23 and 0 <= m <= 59:
                slots.append((h, m))
    return sorted(set(slots))


def get_due_batch_keys(
    store: Any,
    batch_times_ist: str = "10:30,13:30,16:30",
    now_utc: Optional[datetime] = None,
) -> List[str]:
    """Return today's IST batch keys (YYYY-MM-DD_HH:MM) that are due and not yet sent."""
    current_utc = now_utc or datetime.now(timezone.utc)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=timezone.utc)
    now_ist = current_utc.astimezone(IST_TZ)
    date_str = now_ist.strftime("%Y-%m-%d")

    due: List[str] = []
    for hour, minute in parse_batch_times_ist(batch_times_ist):
        if (now_ist.hour, now_ist.minute) >= (hour, minute):
            key = f"{date_str}_{hour:02d}:{minute:02d}"
            if not store.has_quiz_batch_sent(key):
                due.append(key)
    return due


def send_quiz_study_note(
    bot_token: str,
    chat_id: str,
    study_note: str,
    topic: Optional[str] = None,
    batch_token: Optional[str] = None,
    explain_callback: Optional[str] = None,
) -> bool:
    """Send a brief pre-quiz concept note with 'Start 3-Question Test' and optional 'Explain More' buttons."""
    clean = _normalize_study_note(study_note)
    if not clean:
        return False
    header = f"📚 Quick Concept Note — {topic}" if topic else "📚 Quick Concept Note"
    payload: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "text": f"{header}\n\n{clean}",
    }
    keyboard: List[List[Dict[str, str]]] = []
    if batch_token:
        keyboard.append([{"text": "📝 Start 3-Question Test", "callback_data": f"quiz:start:{batch_token}"}])
    if explain_callback:
        keyboard.append([{"text": "📖 Explain More", "callback_data": explain_callback}])
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    resp = request_with_retry(
        "POST",
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        max_attempts=2,
        json=payload,
        timeout=10,
    )
    if resp.status_code != 200:
        logger.warning("op=quiz_send_study_note | status=%d | body=%s", resp.status_code, resp.text[:200])
        return False
    return bool(resp.json().get("ok", False))


def send_quiz_poll(
    bot_token: str,
    chat_id: str,
    question: QuizQuestion,
    index: int = 1,
    total: int = 3,
) -> bool:
    """Send a native Telegram quiz poll (radio buttons, instant answer reveal + explanation)."""
    q = normalize_quiz_question(question)
    header = f"[{index}/{total} • {q.topic} • {q.difficulty.title()}]"
    body = _truncate(q.question, max(20, TELEGRAM_MAX_QUESTION_LEN - len(header) - 1))
    full_q = f"{header}\n{body}"
    payload: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "question": full_q,
        "options": q.options,
        "type": "quiz",
        "is_anonymous": False,
        "correct_option_id": q.correct_option_id,
    }
    if q.explanation:
        payload["explanation"] = q.explanation

    resp = request_with_retry(
        "POST",
        f"https://api.telegram.org/bot{bot_token}/sendPoll",
        max_attempts=2,
        json=payload,
        timeout=15,
    )
    if resp.status_code != 200:
        logger.warning("op=quiz_send_poll | status=%d | body=%s", resp.status_code, resp.text[:200])
        return False
    return bool(resp.json().get("ok", False))


def send_quiz_footer(
    bot_token: str,
    chat_id: str,
    label: str = "Batch complete",
    *,
    step_id: Optional[str] = None,
    track: Optional[str] = None,
    next_step_id: Optional[str] = None,
    next_concept: Optional[str] = None,
) -> bool:
    """Send a compact footer with roadmap navigation ('Next Step', 'Repeat', 'Explain More') or random 'Next 3'."""
    if step_id and track:
        target_next = next_step_id or "cs-01"
        next_label = f"➡️ Next Step: {_truncate(next_concept, 28)}" if next_concept else f"🔄 Restart {track} Roadmap"
        keyboard = [
            [{"text": next_label, "callback_data": f"quiz:next_step:{track}:{target_next}"}],
            [
                {"text": "🔁 Repeat This Concept", "callback_data": f"quiz:repeat:{step_id}"},
                {"text": "📖 Explain More", "callback_data": f"quiz:explain:{step_id}"},
            ],
        ]
        text = f"🎯 {label}. Choose what to do next:"
    else:
        keyboard = [[{"text": "🎯 Next 3 Questions", "callback_data": "quiz:next"}]]
        text = f"🎯 {label}. Tap below anytime for 3 more random interview questions:"

    payload = {
        "chat_id": str(chat_id),
        "text": text,
        "reply_markup": {"inline_keyboard": keyboard},
    }
    resp = request_with_retry(
        "POST",
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        max_attempts=2,
        json=payload,
        timeout=10,
    )
    return resp.status_code == 200 and bool(resp.json().get("ok", False))


def generate_concept_deep_dive(
    concept: str,
    summary_hint: str = "",
    *,
    groq_api_key: str = "",
    groq_model: str = "openai/gpt-oss-20b",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    llm_callable: Optional[Callable[[str], str]] = None,
) -> str:
    """Generate a simple, human-readable deeper explanation with a short code/API example."""
    prompt = (
        f"Explain the software engineering concept \"{concept}\" in simple, plain, human-readable English "
        "for someone preparing for a 2-4 year developer interview.\n"
        f"{('Context: ' + summary_hint) if summary_hint else ''}\n"
        "Use short '• ' bullet points:\n"
        "• Simple analogy: <1 everyday analogy>\n"
        "• How it works in code: <2-4 short lines or a tiny C#/API snippet>\n"
        "• Common mistake to avoid: <1-2 plain sentences>\n"
        "• Interview follow-up: <1 common question interviewers ask next + short answer>\n"
        "Keep it plain text (no markdown code fences or **bold**), <= 1100 chars, super easy to read on mobile."
    )
    raw = ""
    if llm_callable is not None:
        try:
            raw = llm_callable(prompt)
        except Exception as exc:
            log_error(logger, "quiz_explain_custom", exc, warn_only=True)
    if not raw and groq_api_key.strip():
        try:
            resp = request_with_retry(
                "POST",
                "https://api.groq.com/openai/v1/chat/completions",
                max_attempts=2,
                headers={"Authorization": f"Bearer {groq_api_key.strip()}", "Content-Type": "application/json"},
                json={
                    "model": groq_model or "openai/gpt-oss-20b",
                    "temperature": 0.5,
                    "messages": [
                        {"role": "system", "content": "You are a patient, plain-speaking senior .NET mentor."},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=20,
            )
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
        except Exception as exc:
            log_error(logger, "quiz_explain_groq", exc, warn_only=True)
    if not raw and gemini_api_key.strip():
        try:
            from google import genai  # type: ignore

            client = genai.Client(api_key=gemini_api_key)
            interaction = client.interactions.create(model=gemini_model, input=prompt, store=False)
            raw = interaction.output_text or ""
        except Exception as exc:
            log_error(logger, "quiz_explain_gemini", exc, warn_only=True)

    if raw and raw.strip():
        return _normalize_study_note(raw)
    hint_line = summary_hint or f"{concept} is a core interview topic — focus on what problem it solves and when to use it."
    return _normalize_study_note(
        f"• Simple breakdown: {hint_line}\n"
        f"• Interview tip: Explain the 'why' first, then give one concrete C#/.NET example from your project."
    )


def send_quiz_deep_dive(
    bot_token: str,
    chat_id: str,
    concept: str,
    explanation_text: str,
    *,
    step_id: Optional[str] = None,
    track: Optional[str] = None,
    next_step_id: Optional[str] = None,
    next_concept: Optional[str] = None,
    batch_token: Optional[str] = None,
) -> bool:
    """Send the 'Explain More' follow-up message with quick action buttons below it."""
    clean = _normalize_study_note(explanation_text)
    if not clean:
        return False
    keyboard: List[List[Dict[str, str]]] = []
    if batch_token:
        keyboard.append([{"text": "📝 Start 3-Question Test", "callback_data": f"quiz:start:{batch_token}"}])
    elif step_id and track:
        target_next = next_step_id or "cs-01"
        next_label = f"➡️ Next Step: {_truncate(next_concept, 28)}" if next_concept else f"🔄 Restart {track} Roadmap"
        keyboard.append([{"text": next_label, "callback_data": f"quiz:next_step:{track}:{target_next}"}])
        keyboard.append([{"text": "🔁 Repeat This Concept", "callback_data": f"quiz:repeat:{step_id}"}])

    payload: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "text": f"📖 Deeper Look — {concept}\n\n{clean}",
    }
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    resp = request_with_retry(
        "POST",
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        max_attempts=2,
        json=payload,
        timeout=10,
    )
    return resp.status_code == 200 and bool(resp.json().get("ok", False))


def _answer_callback_query(bot_token: str, callback_query_id: str, text: str = "Generating 3 questions...") -> None:
    try:
        request_with_retry(
            "POST",
            f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery",
            max_attempts=1,
            json={"callback_query_id": callback_query_id, "text": text},
            timeout=10,
        )
    except Exception as exc:
        log_error(logger, "quiz_answer_callback", exc, warn_only=True)


def run_quiz_batch(
    store: Any,
    profile: CandidateProfile,
    *,
    bot_token: str,
    chat_id: str,
    batch_size: int = 3,
    source: str = "on_demand",
    batch_key: Optional[str] = None,
    topic: Optional[str] = None,
    list_type: Optional[str] = None,
    track: str = "C#",
    step_id_override: Optional[str] = None,
    groq_api_key: str = "",
    groq_model: str = "openai/gpt-oss-20b",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    deliver_live: bool = True,
    llm_callable: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """Generate, deliver, and record one batch of quiz polls (roadmap-aware when no topic override is given)."""
    if source == "scheduled" and batch_key and store.has_quiz_batch_sent(batch_key):
        return {"status": "already_sent", "batch_key": batch_key, "sent_count": 0}

    clean_topic = (topic or "").strip() or None
    roadmap_ctx: Optional[Dict[str, Any]] = None
    if not clean_topic and hasattr(store, "get_quiz_roadmap_state"):
        rm_state = store.get_quiz_roadmap_state(track)
        if step_id_override or rm_state.get("mode", "roadmap") == "roadmap":
            step_idx = rm_state.get("current_step_index", 0)
            if step_id_override:
                found_idx = get_step_index_by_id(step_id_override, track)
                if found_idx is not None:
                    step_idx = found_idx
                    store.set_quiz_roadmap_state(track, current_step_index=step_idx)
            roadmap_ctx = get_step_context(step_idx, track)

    skills_pool = list(profile.core_skills)
    if not clean_topic and not roadmap_ctx and hasattr(store, "list_quiz_topics"):
        target_list = list_type or ("automatic" if source == "scheduled" else "automatic")
        try:
            rows = store.list_quiz_topics(target_list)
            extracted = [str(r.get("topic") or "").strip() for r in rows if str(r.get("topic") or "").strip()]
            if extracted:
                skills_pool = extracted
            elif target_list == "custom":
                auto_rows = store.list_quiz_topics("automatic")
                auto_ext = [str(r.get("topic") or "").strip() for r in auto_rows if str(r.get("topic") or "").strip()]
                if auto_ext:
                    skills_pool = auto_ext
        except Exception as exc:
            log_error(logger, "quiz_load_topics", exc, warn_only=True)

    recent = store.get_recent_quiz_questions(limit=40)
    study_note, questions, mode = generate_quiz_batch(
        skills_pool,
        batch_size=batch_size,
        recent_questions=recent,
        groq_api_key=groq_api_key,
        groq_model=groq_model,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        llm_callable=llm_callable,
        topic=clean_topic,
        roadmap_ctx=roadmap_ctx,
    )

    cur_step = roadmap_ctx["current"] if roadmap_ctx else None
    next_step = roadmap_ctx["next"] if roadmap_ctx else None
    batch_topic = clean_topic or (cur_step.concept if cur_step else (questions[0].topic if questions else None))
    note_header_topic = (
        f"Step {roadmap_ctx['index'] + 1}/{roadmap_ctx['total']} • {cur_step.concept}"
        if roadmap_ctx and cur_step
        else batch_topic
    )

    # Advance pointer automatically after scheduled batches so the next scheduled slot progresses
    if roadmap_ctx and source == "scheduled" and hasattr(store, "set_quiz_roadmap_state"):
        store.set_quiz_roadmap_state(track, current_step_index=get_next_step_index(roadmap_ctx["index"], track))

    if deliver_live and bot_token and chat_id and study_note and hasattr(store, "save_pending_quiz_batch"):
        batch_token = uuid.uuid4().hex[:12]
        store.save_pending_quiz_batch(
            batch_token,
            {
                "topic": batch_topic,
                "source": source,
                "batch_key": batch_key,
                "step_id": cur_step.step_id if cur_step else None,
                "track": cur_step.track if cur_step else None,
                "next_step_id": next_step.step_id if next_step else None,
                "next_concept": next_step.concept if next_step else None,
                "questions": [q.model_dump() for q in questions],
            },
        )
        explain_cb = f"quiz:explain:{cur_step.step_id}:{batch_token}" if cur_step else None
        note_sent = send_quiz_study_note(
            bot_token,
            chat_id,
            study_note,
            topic=note_header_topic,
            batch_token=batch_token,
            explain_callback=explain_cb,
        )
        if note_sent and batch_key:
            store.record_quiz_question(
                batch_key=batch_key,
                topic=batch_topic or "General",
                difficulty="note",
                question_text=f"[Study Note] {batch_topic or 'General'}",
                source=source,
            )
        return {
            "status": "note_sent" if note_sent else "failed",
            "source": source,
            "batch_key": batch_key,
            "batch_token": batch_token,
            "topic": batch_topic,
            "step_id": cur_step.step_id if cur_step else None,
            "next_concept": next_step.concept if next_step else None,
            "mode": mode,
            "study_note": study_note,
            "requested_count": len(questions),
            "sent_count": 0,
            "pending_count": len(questions) if note_sent else 0,
        }

    sent_count = 0
    total = len(questions)
    for idx, q in enumerate(questions, start=1):
        delivered = True
        if deliver_live:
            if not bot_token or not chat_id:
                delivered = False
            else:
                delivered = send_quiz_poll(bot_token, chat_id, q, index=idx, total=total)
        if delivered:
            store.record_quiz_question(
                batch_key=batch_key,
                topic=q.topic,
                difficulty=q.difficulty,
                question_text=q.question,
                source=source,
            )
            sent_count += 1

    if deliver_live and sent_count > 0 and bot_token and chat_id:
        if source == "scheduled" and batch_key and "_" in batch_key:
            lbl = f"Scheduled quiz ({batch_key.split('_', 1)[1]} IST)"
        elif batch_topic:
            lbl = f"On-demand quiz ({batch_topic}) ready"
        else:
            lbl = "On-demand quiz ready"
        send_quiz_footer(
            bot_token,
            chat_id,
            label=lbl,
            step_id=cur_step.step_id if cur_step else None,
            track=cur_step.track if cur_step else None,
            next_step_id=next_step.step_id if next_step else None,
            next_concept=next_step.concept if next_step else None,
        )

    return {
        "status": "sent" if sent_count > 0 else "failed",
        "source": source,
        "batch_key": batch_key,
        "topic": batch_topic,
        "step_id": cur_step.step_id if cur_step else None,
        "next_concept": next_step.concept if next_step else None,
        "mode": mode,
        "study_note": study_note,
        "requested_count": total,
        "sent_count": sent_count,
    }


def deliver_pending_quiz_batch(
    store: Any,
    *,
    token: str,
    bot_token: str,
    chat_id: str,
    deliver_live: bool = True,
) -> Dict[str, Any]:
    """Deliver the 3 pending quiz polls after the user taps 'Start 3-Question Test'."""
    pending = store.pop_pending_quiz_batch(token) if hasattr(store, "pop_pending_quiz_batch") else None
    if not pending:
        return {"status": "already_started", "sent_count": 0}

    raw_qs = pending.get("questions") or []
    questions = [normalize_quiz_question(QuizQuestion(**item)) for item in raw_qs]
    batch_topic = pending.get("topic")
    source = str(pending.get("source") or "on_demand")
    batch_key = pending.get("batch_key")

    sent_count = 0
    total = len(questions)
    for idx, q in enumerate(questions, start=1):
        delivered = True
        if deliver_live:
            if not bot_token or not chat_id:
                delivered = False
            else:
                delivered = send_quiz_poll(bot_token, chat_id, q, index=idx, total=total)
        if delivered:
            store.record_quiz_question(
                batch_key=batch_key,
                topic=q.topic,
                difficulty=q.difficulty,
                question_text=q.question,
                source=source,
            )
            sent_count += 1

    if deliver_live and sent_count > 0 and bot_token and chat_id:
        if source == "scheduled" and batch_key and "_" in batch_key:
            lbl = f"Scheduled quiz ({batch_key.split('_', 1)[1]} IST)"
        elif batch_topic:
            lbl = f"Quiz ({batch_topic}) complete"
        else:
            lbl = "Batch complete"
        send_quiz_footer(
            bot_token,
            chat_id,
            label=lbl,
            step_id=pending.get("step_id"),
            track=pending.get("track"),
            next_step_id=pending.get("next_step_id"),
            next_concept=pending.get("next_concept"),
        )

    return {
        "status": "sent" if sent_count > 0 else "failed",
        "source": source,
        "batch_key": batch_key,
        "topic": batch_topic,
        "requested_count": total,
        "sent_count": sent_count,
    }


def handle_quiz_webhook_update(
    update: Dict[str, Any],
    store: Any,
    profile: CandidateProfile,
    *,
    bot_token: str,
    allowed_chat_id: str,
    batch_size: int = 3,
    groq_api_key: str = "",
    groq_model: str = "openai/gpt-oss-20b",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    deliver_live: bool = True,
    llm_callable: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """Handle incoming Telegram webhook update for /quiz, /start, or 'quiz:next' button."""
    if not isinstance(update, dict):
        return {"status": "ignored", "reason": "invalid_payload"}

    msg = update.get("message")
    if msg:
        from_chat = str(msg.get("chat", {}).get("id", ""))
        if not allowed_chat_id or from_chat != str(allowed_chat_id):
            return {"status": "ignored", "reason": "unauthorized_chat"}
        text = str(msg.get("text") or "").strip().lower()
        cmd = text.split()[0].split("@")[0] if text else ""
        if cmd in ("/quiz", "/start"):
            return run_quiz_batch(
                store,
                profile,
                bot_token=bot_token,
                chat_id=from_chat,
                batch_size=batch_size,
                source="on_demand",
                batch_key=None,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
                deliver_live=deliver_live,
                llm_callable=llm_callable,
            )
        return {"status": "ignored", "reason": "unsupported_command"}

    cq = update.get("callback_query")
    if cq:
        from_chat = str(cq.get("message", {}).get("chat", {}).get("id", ""))
        if not allowed_chat_id or from_chat != str(allowed_chat_id):
            return {"status": "ignored", "reason": "unauthorized_chat"}
        data = str(cq.get("data") or "")
        if data.startswith("quiz:start:"):
            token = data.split("quiz:start:", 1)[1].strip()
            if deliver_live and bot_token and cq.get("id"):
                _answer_callback_query(bot_token, str(cq["id"]), text="Starting your 3-question test...")
            return deliver_pending_quiz_batch(
                store,
                token=token,
                bot_token=bot_token,
                chat_id=from_chat,
                deliver_live=deliver_live,
            )
        if data.startswith("quiz:explain:"):
            parts = data.split(":")
            step_id = parts[2].strip() if len(parts) > 2 else ""
            batch_token = parts[3].strip() if len(parts) > 3 else None
            idx = get_step_index_by_id(step_id, "C#")
            ctx = get_step_context(idx if idx is not None else 0, "C#")
            cur_step = ctx["current"]
            next_step = ctx["next"]
            if deliver_live and bot_token and cq.get("id"):
                _answer_callback_query(bot_token, str(cq["id"]), text=f"Explaining {cur_step.concept}...")
            deep_text = generate_concept_deep_dive(
                cur_step.concept,
                cur_step.summary_hint,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
                llm_callable=llm_callable,
            )
            sent = False
            if deliver_live and bot_token:
                sent = send_quiz_deep_dive(
                    bot_token,
                    from_chat,
                    cur_step.concept,
                    deep_text,
                    step_id=cur_step.step_id,
                    track=cur_step.track,
                    next_step_id=next_step.step_id if next_step else None,
                    next_concept=next_step.concept if next_step else None,
                    batch_token=batch_token,
                )
            return {
                "status": "explained" if (sent or not deliver_live) else "failed",
                "step_id": cur_step.step_id,
                "concept": cur_step.concept,
                "explanation": deep_text,
            }
        if data.startswith("quiz:repeat:"):
            step_id = data.split("quiz:repeat:", 1)[1].strip()
            if deliver_live and bot_token and cq.get("id"):
                _answer_callback_query(bot_token, str(cq["id"]), text="Repeating concept with 3 fresh questions...")
            return run_quiz_batch(
                store,
                profile,
                bot_token=bot_token,
                chat_id=from_chat,
                batch_size=batch_size,
                source="on_demand",
                batch_key=None,
                step_id_override=step_id,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
                deliver_live=deliver_live,
                llm_callable=llm_callable,
            )
        if data.startswith("quiz:next_step:"):
            parts = data.split(":")
            track = parts[2].strip() if len(parts) > 2 else "C#"
            target_step_id = parts[3].strip() if len(parts) > 3 else None
            if not target_step_id and hasattr(store, "get_quiz_roadmap_state"):
                cur_idx = store.get_quiz_roadmap_state(track).get("current_step_index", 0)
                next_idx = get_next_step_index(cur_idx, track)
                target_step_id = get_step_context(next_idx, track)["current"].step_id
            if deliver_live and bot_token and cq.get("id"):
                _answer_callback_query(bot_token, str(cq["id"]), text="Loading next roadmap step...")
            return run_quiz_batch(
                store,
                profile,
                bot_token=bot_token,
                chat_id=from_chat,
                batch_size=batch_size,
                source="on_demand",
                batch_key=None,
                track=track,
                step_id_override=target_step_id,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
                deliver_live=deliver_live,
                llm_callable=llm_callable,
            )
        if data == "quiz:next":
            if hasattr(store, "get_quiz_roadmap_state") and store.get_quiz_roadmap_state("C#").get("mode", "roadmap") == "roadmap":
                cur_idx = store.get_quiz_roadmap_state("C#").get("current_step_index", 0)
                store.set_quiz_roadmap_state("C#", current_step_index=get_next_step_index(cur_idx, "C#"))
            if deliver_live and bot_token and cq.get("id"):
                _answer_callback_query(bot_token, str(cq["id"]))
            return run_quiz_batch(
                store,
                profile,
                bot_token=bot_token,
                chat_id=from_chat,
                batch_size=batch_size,
                source="on_demand",
                batch_key=None,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
                deliver_live=deliver_live,
                llm_callable=llm_callable,
            )
        return {"status": "ignored", "reason": "unsupported_callback"}

    return {"status": "ignored", "reason": "no_actionable_update"}


def register_quiz_webhook(bot_token: str, webhook_url: str, secret_token: str = "") -> Dict[str, Any]:
    """Call Telegram setWebhook so mobile /quiz messages hit our Render endpoint."""
    payload: Dict[str, Any] = {
        "url": webhook_url.strip(),
        "allowed_updates": ["message", "callback_query"],
    }
    if secret_token.strip():
        payload["secret_token"] = secret_token.strip()
    resp = request_with_retry(
        "POST",
        f"https://api.telegram.org/bot{bot_token}/setWebhook",
        max_attempts=2,
        json=payload,
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()
