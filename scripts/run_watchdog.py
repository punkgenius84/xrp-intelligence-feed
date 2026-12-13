"""Warn when feed runs get long enough to collide with the 15-minute timer.

Runs never execute at the same time (the workflow's concurrency group queues them), but a
slow run makes the next one wait, and GitHub cancels extra waiting runs. That means late
news, so this flags a run that is long, waited in line, or is holding up another run: as a
GitHub warning on the run page, and in Discord only if DISCORD_OPS_WEBHOOK_URL (a private ops
channel) is set. It never posts to the public news channel. Never fails the job.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import sys
import time

import requests

WARN_RUN_MINUTES = float(os.environ.get("WARN_RUN_MINUTES", "12"))
WARN_QUEUE_MINUTES = float(os.environ.get("WARN_QUEUE_MINUTES", "3"))


def assess(run_seconds: float, queue_seconds: float | None, waiting_runs: int) -> list[str]:
    warnings = []
    if run_seconds >= WARN_RUN_MINUTES * 60:
        warnings.append(
            f"this run took {run_seconds / 60:.1f} min; the timer fires every 15 min, so runs are close to backing up"
        )
    if queue_seconds is not None and queue_seconds >= WARN_QUEUE_MINUTES * 60:
        warnings.append(f"this run waited {queue_seconds / 60:.1f} min in line behind the previous run before starting")
    if waiting_runs:
        warnings.append(f"{waiting_runs} more run(s) were already waiting behind this one when it finished")
    return warnings


def _parse(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


def main() -> int:
    started = float(os.environ.get("RUN_STARTED_EPOCH") or time.time())
    run_seconds = time.time() - started
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    queue_seconds = None
    waiting_runs = 0
    try:
        run = requests.get(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}", headers=headers, timeout=15).json()
        created, run_started = _parse(run.get("created_at")), _parse(run.get("run_started_at"))
        if created and run_started:
            queue_seconds = (run_started - created).total_seconds()
        workflow_id = run.get("workflow_id")
        if workflow_id:
            for status in ("queued", "pending", "waiting"):
                listing = requests.get(
                    f"https://api.github.com/repos/{repo}/actions/workflows/{workflow_id}/runs",
                    params={"status": status, "per_page": 20}, headers=headers, timeout=15,
                ).json()
                waiting_runs += sum(1 for item in listing.get("workflow_runs", []) if str(item.get("id")) != run_id)
    except (requests.RequestException, ValueError) as exc:
        print(f"Run watchdog: could not read run timing from GitHub ({exc.__class__.__name__})")

    queue_note = "unknown" if queue_seconds is None else f"{queue_seconds:.0f}s"
    print(f"Run watchdog: run={run_seconds / 60:.1f} min queue_wait={queue_note} waiting_runs={waiting_runs}")
    warnings = assess(run_seconds, queue_seconds, waiting_runs)
    if not warnings:
        return 0
    message = "⚠️ **Feed timing warning:** " + "; ".join(warnings) + "."
    print(message)
    # GitHub shows this on the run's summary page; members never see it.
    print("::warning title=Feed timing::" + "; ".join(warnings))
    # Only an ops/admin channel gets it. It used to go to the public news channel, where
    # members saw "1 more run(s) were already waiting..." between stories.
    webhook = os.environ.get("DISCORD_OPS_WEBHOOK_URL", "").strip()
    if webhook.startswith("https://"):
        try:
            requests.post(webhook, json={"content": message, "allowed_mentions": {"parse": []}}, timeout=15)
        except requests.RequestException as exc:
            print(f"Run watchdog: Discord warning failed ({exc.__class__.__name__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
