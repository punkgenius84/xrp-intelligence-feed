"""Forecast scorecard: keep the bot honest about its "next probable move" calls.

Every published forecast line is stored as an open call. When later news arrives, the
analyst is shown the open calls that relate to it and may mark one confirmed or killed,
but only when the new source clearly shows the call's own "Confirms if" / "Kills it if"
signal. That happens inside the analysis call the bot already makes, so grading costs no
extra AI quota. Calls nobody resolves within EXPIRY_DAYS expire as unresolved.

State lives in intelligence state under "forecasts" and is bounded.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re
from typing import Any, Iterable

EXPIRY_DAYS = 45
MAX_FORECASTS = 600
CONTEXT_LIMIT = 6
LIKELIHOODS = ("Likely", "Possible", "Long shot")
_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "into", "will", "its", "their", "are",
    "has", "have", "been", "more", "new", "crypto", "after", "over", "under", "about", "than",
    "could", "would", "may", "might", "other", "such", "which", "while", "announce", "announces",
    "likely", "possible", "long", "shot", "confirms", "kills", "if",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_move(text: str) -> dict[str, str]:
    """'Likely: X | Confirms if: Y | Kills it if: Z' -> parts (lenient)."""
    parts = [part.strip() for part in str(text).split("|")]
    head = parts[0] if parts else ""
    likelihood, call = "Possible", head
    match = re.match(r"^\s*(likely|possible|long[\s-]*shot)\s*:\s*(.+)$", head, re.IGNORECASE)
    if match:
        word = match.group(1).casefold().replace("-", " ")
        likelihood = "Long shot" if word.startswith("long") else word.capitalize()
        call = match.group(2).strip()
    confirm = kill = ""
    for part in parts[1:]:
        lowered = part.casefold()
        if lowered.startswith("confirms if"):
            confirm = part.split(":", 1)[-1].strip()
        elif lowered.startswith("kills it if") or lowered.startswith("kills if"):
            kill = part.split(":", 1)[-1].strip()
    return {"likelihood": likelihood, "call": call, "confirm": confirm, "kill": kill}


_MONTHS = {name: index for index, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"), start=1)}
_DEADLINE = re.compile(
    r"\b(?:by|before|in|during|through|until)\s+(?:the\s+)?(?:(end|year-end|late|mid|early|first half|"
    r"second half|q[1-4]|h[12]|" + "|".join(_MONTHS) + r")(?:\s+of)?[\s\-\u2010-\u2015]+)?(20\d\d)\b",
    re.IGNORECASE)


def _period_end(period: str | None, year: int) -> datetime:
    """The last moment of the named period ("mid-2026" -> June 30, 2026)."""
    key = (period or "").casefold()
    if key in _MONTHS:
        month = _MONTHS[key]
    elif key in {"q1"}:
        month = 3
    elif key in {"q2", "h1", "mid", "early", "first half"}:
        month = 6
    elif key in {"q3"}:
        month = 9
    else:  # q4, h2, end, year-end, late, second half, or a bare year
        month = 12
    first_of_next = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=timezone.utc)
    return first_of_next - timedelta(seconds=1)


def stale_move(move: str, *, now: datetime | None = None) -> bool:
    """True when a call's own deadline ("... by mid-2026") has already passed."""
    current = now or _now()
    call = parse_move(move)["call"]
    deadlines = [_period_end(m.group(1), int(m.group(2))) for m in _DEADLINE.finditer(call)]
    return bool(deadlines) and max(deadlines) < current


def drop_stale_moves(moves: Iterable[str], *, now: datetime | None = None) -> list[str]:
    return [move for move in moves if not stale_move(move, now=now)]


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", str(text).casefold()) if len(t) > 2 and t not in _STOP}


def record_forecasts(state: dict, *, event_id: str, moves: Iterable[str], entities: Iterable[str],
                     made_at: str | None = None) -> list[str]:
    """Store an event's forecast lines as open calls. Returns the new forecast ids."""
    forecasts = state.setdefault("forecasts", {})
    made = made_at or _now().isoformat()
    ids = []
    for move in moves:
        parsed = parse_move(move)
        if not parsed["call"]:
            continue
        forecast_id = "fc-" + sha256(f"{event_id}|{parsed['call']}".encode()).hexdigest()[:10]
        if forecast_id not in forecasts:
            forecasts[forecast_id] = {
                **parsed, "event_id": event_id, "made_at": made, "status": "open",
                "entities": sorted({str(e) for e in entities if str(e).strip()})[:8],
                "resolved_at": "", "resolved_by": "", "reason": "",
            }
        ids.append(forecast_id)
    _prune(forecasts)
    return ids


def backfill_forecasts(state: dict) -> int:
    """One-time seed: grade calls made before the scorecard existed.

    Runs only while the state has no "forecasts" key, then leaves one behind (even if
    empty) so it never runs again. Superseded events are skipped because a newer
    analysis replaced their calls.
    """
    if not isinstance(state, dict) or "forecasts" in state:
        return 0
    state["forecasts"] = {}
    events = state.get("events")
    added = 0
    if isinstance(events, dict):
        for event_id, event in events.items():
            if not isinstance(event, dict) or event.get("status") == "superseded":
                continue
            moves = event.get("next_moves") or []
            if not isinstance(moves, list) or not moves:
                continue
            added += len(record_forecasts(
                state, event_id=str(event_id), moves=[str(m) for m in moves],
                entities=event.get("entities") or [], made_at=event.get("updated_at") or None,
            ))
    return added


def expire_forecasts(state: dict, *, now: datetime | None = None) -> int:
    now = now or _now()
    expired = 0
    for record in (state.get("forecasts") or {}).values():
        made = _parse_time(record.get("made_at"))
        if record.get("status") == "open" and made and now - made > timedelta(days=EXPIRY_DAYS):
            record["status"] = "expired"
            record["resolved_at"] = now.isoformat()
            expired += 1
    return expired


def open_forecast_context(state: dict | None, text: str, *, exclude_event: str = "",
                          now: datetime | None = None) -> tuple[str, list[str]]:
    """Prompt block of open calls related to this story, plus the ids offered."""
    if not isinstance(state, dict) or not state.get("forecasts"):
        return "", []
    now = now or _now()
    story = _tokens(text)
    lowered = str(text).casefold()
    scored = []
    for forecast_id, record in state["forecasts"].items():
        if record.get("status") != "open" or record.get("event_id") == exclude_event:
            continue
        made = _parse_time(record.get("made_at"))
        if not made or now - made < timedelta(hours=6):
            continue  # a call can't be settled by the news that produced it
        entity_hits = sum(1 for e in record.get("entities", []) if e and e.casefold() in lowered)
        overlap = len(story & _tokens(" ".join([record.get("call", ""), record.get("confirm", ""),
                                                 record.get("kill", "")])))
        score = 3 * entity_hits + overlap
        if entity_hits and overlap >= 2:
            scored.append((score, forecast_id, record))
    scored.sort(key=lambda row: -row[0])
    picked = scored[:CONTEXT_LIMIT]
    if not picked:
        return "", []
    lines = ["OPEN FORECASTS (earlier calls by this feed; resolve one ONLY if this source clearly shows its signal):"]
    for _, forecast_id, record in picked:
        lines.append(
            f'- [{forecast_id}] ({record["likelihood"]}, made {str(record["made_at"])[:10]}) {record["call"]}'
            f' | Confirms if: {record.get("confirm") or "n/a"} | Kills it if: {record.get("kill") or "n/a"}'
        )
    return "\n".join(lines), [row[1] for row in picked]


def apply_resolutions(state: dict, resolutions: Iterable[dict], *, offered: Iterable[str], event_id: str,
                      now: datetime | None = None) -> list[dict]:
    """Apply the analyst's verdicts for offered, still-open forecasts. Returns applied rows."""
    now = now or _now()
    offered_ids = set(offered)
    forecasts = state.get("forecasts") or {}
    applied = []
    for row in resolutions:
        forecast_id = str(row.get("forecast_id", "")).strip()
        outcome = str(row.get("outcome", "")).strip().casefold()
        record = forecasts.get(forecast_id)
        if (forecast_id not in offered_ids or not record or record.get("status") != "open"
                or outcome not in {"confirmed", "killed"}):
            continue
        record.update(status=outcome, resolved_at=now.isoformat(), resolved_by=event_id,
                      reason=" ".join(str(row.get("reason", "")).split())[:300])
        applied.append({"forecast_id": forecast_id, **record})
    return applied


def resolution_lines(applied: Iterable[dict]) -> list[str]:
    lines = []
    for row in applied:
        made = _parse_time(row.get("made_at"))
        day = made.strftime("%b %-d") if made else "earlier"
        mark = "✅ Confirms" if row["status"] == "confirmed" else "❌ Kills"
        lines.append(f"{mark} our {day} call ({row['likelihood']}): {row['call']}")
    return lines


def scorecard(state: dict | None) -> dict[str, Any]:
    """Hit rates by likelihood over all resolved calls."""
    records = list(((state or {}).get("forecasts") or {}).values())
    by = {name: Counter() for name in LIKELIHOODS}
    for record in records:
        by.setdefault(record.get("likelihood", "Possible"), Counter())[record.get("status", "open")] += 1
    return {"by_likelihood": by, "total": len(records),
            "open": sum(1 for r in records if r.get("status") == "open")}


def format_scorecard(state: dict | None) -> list[str]:
    card = scorecard(state)
    if not card["total"]:
        return []
    lines = ["**Forecast scorecard (all-time):**"]
    for name in LIKELIHOODS:
        counts = card["by_likelihood"].get(name) or Counter()
        decided = counts["confirmed"] + counts["killed"] + counts["expired"]
        if not decided and not counts["open"]:
            continue
        rate = f"{100 * counts['confirmed'] / decided:.0f}% hit" if decided else "no results yet"
        lines.append(f"• {name}: {counts['confirmed']} confirmed, {counts['killed']} killed, "
                     f"{counts['expired']} expired, {counts['open']} open ({rate})")
    lines.append("Hit rate counts expired calls as misses. A 'Likely' call should land well over half the time.")
    return lines


def _prune(forecasts: dict) -> None:
    if len(forecasts) <= MAX_FORECASTS:
        return
    removable = sorted(
        (item for item in forecasts.items() if item[1].get("status") != "open"),
        key=lambda item: str(item[1].get("resolved_at") or item[1].get("made_at")),
    )
    for forecast_id, _ in removable[: len(forecasts) - MAX_FORECASTS]:
        forecasts.pop(forecast_id, None)
