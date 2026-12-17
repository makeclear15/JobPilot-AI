"""Unit tests for the 4-hour catch-up scheduler."""

from datetime import datetime, timedelta, timezone

from scripts.run_4h_scheduler import record_last_run, run_if_due, should_run_now


def test_scheduler_skips_before_4h_and_runs_after_4h(tmp_path):
    state_file = tmp_path / "last_run.json"
    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    # First run ever -> due
    assert should_run_now(state_file, t0) is True
    r1 = run_if_due(state_file, now=t0, runner_fn=lambda: {"run_id": "RUN-1"})
    assert r1["status"] == "ran"

    # 2 hours later -> skip
    t_2h = t0 + timedelta(hours=2)
    assert should_run_now(state_file, t_2h) is False
    r2 = run_if_due(state_file, now=t_2h, runner_fn=lambda: {"run_id": "RUN-2"})
    assert r2["status"] == "skipped"

    # 5 hours later (e.g., laptop turned off and turned back on) -> runs immediately
    t_5h = t0 + timedelta(hours=5)
    assert should_run_now(state_file, t_5h) is True
    r3 = run_if_due(state_file, now=t_5h, runner_fn=lambda: {"run_id": "RUN-3"})
    assert r3["status"] == "ran"
    assert r3["run_id"] == "RUN-3"
