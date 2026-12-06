from scripts.run_watchdog import assess


def test_quiet_when_runs_are_fast():
    assert assess(run_seconds=6 * 60, queue_seconds=2, waiting_runs=0) == []


def test_warns_on_long_run_queue_wait_and_backlog():
    warnings = assess(run_seconds=13 * 60, queue_seconds=5 * 60, waiting_runs=1)
    assert len(warnings) == 3
    assert "13.0 min" in warnings[0]
    assert "waited 5.0 min" in warnings[1]
    assert "1 more run(s)" in warnings[2]


def test_unknown_queue_time_does_not_warn():
    assert assess(run_seconds=60, queue_seconds=None, waiting_runs=0) == []
