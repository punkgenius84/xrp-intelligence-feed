"""Ripple's request for a Federal Reserve account, read from the Fed's own public list.

The Fed's Master Account and Services Database lists every institution that asked for
access to Reserve Bank services since December 2022, with a status: Pending, Approved,
Rejected or Withdrawn. Ripple's request is listed under its New York trust company,
"STANDARD CUSTODY & TRUST CO. LLC" (submitted March 18, 2025), not under "Ripple".

An alert goes out when a Ripple entry changes status, tier or name, when a new one
appears, or when one is gone for a day. The first run only stores what it sees.

What this can't see: the Fed updates the list quarterly, so a decision can be weeks old
here (Ripple or the press will usually be first). The list doesn't say whether a request
is for the institution's own master account or for access through another bank's account.
A request filed under a name without "Ripple" or "Standard Custody" isn't recognized.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import re
from typing import Any, Callable

from discovery.base import DiscoveryResult
from discovery.change_events import (alert_url, check_source, live_events, never_raise, new_event,
                                     parse_time, stored_progress, to_candidate)
from discovery.http import BoundedHttpClient, DiscoveryHttpError

FED_ACCOUNT_SOURCE_ID = "fed-master-account-requests"
FED_ACCOUNT_METHOD = "fed_account_requests_csv"
FED_ACCOUNT_PAGE = ("https://www.federalreserve.gov/paymentsystems/"
                    "master-account-and-services-database-access-requests.htm")
FED_ACCOUNT_CSV = ("https://www.federalreserve.gov/paymentsystems/"
                   "account-and-access-disclosure/requestor-data.csv")
FED_ACCOUNT_KEY = "fed_account_requests"
DOCUMENT_TYPE = "Fed account request"
_NAMES = re.compile(r"\bripple\b|\bstandard custody\b", re.IGNORECASE)
_COLUMNS = {"name": "Institution Name", "submitted": "Date Submitted", "status": "Action",
            "action_date": "Action Date", "tier": "Access Request Tier (Initial)",
            "district": "Reserve Bank District"}
_STATUSES = {"pending", "approved", "rejected", "withdrawn"}
# The list had 187 entries in December 2026 and only grows; far fewer means a broken file.
_MIN_ROWS = 100
# The Fed once dropped approved entries by mistake (December 2024 to March 2025).
_GONE_AFTER = timedelta(hours=24)


def validate_fed_account_source(source: object) -> dict[str, Any]:
    return check_source(source, source_id=FED_ACCOUNT_SOURCE_ID, method=FED_ACCOUNT_METHOD,
                        url=FED_ACCOUNT_PAGE)


def parse_requests(content: bytes) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig", errors="replace")))
    missing = set(_COLUMNS.values()) - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"columns missing: {', '.join(sorted(missing))}")
    rows = [{key: " ".join(str(row.get(column) or "").split()) for key, column in _COLUMNS.items()}
            for row in reader]
    if len(rows) < _MIN_ROWS:
        raise ValueError(f"only {len(rows)} entries")
    return rows


def _day(value: str) -> str:
    try:
        parsed = datetime.strptime(value, "%m/%d/%Y")
    except ValueError:
        return value or "an unstated date"
    return f"{parsed.strftime('%b')} {parsed.day}, {parsed.year}"


def _who(name: str) -> str:
    return name if "ripple" in name.casefold() else f"{name} (Ripple's New York trust company)"


def _facts(row: dict[str, str]) -> str:
    where = f", {row['district']} Fed" if row["district"] else ""
    return (f"The request was submitted {_day(row['submitted'])} ({row['tier'] or 'no tier'}{where}). "
            "The Fed updates this list quarterly, so a change can be weeks old, and the list doesn't "
            "say whether a request is for a master account or for access through another bank. "
            "This is about Ripple's banking access and RLUSD, not XRP itself.")


class FedAccountRequestsDiscovery:
    source_id = FED_ACCOUNT_SOURCE_ID
    discovery_method = FED_ACCOUNT_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 out: Callable[[str], None] = print):
        self.source = validate_fed_account_source(source)
        self.http = http or BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.5")
        self.now = now
        self.out = out

    def _event(self, kind: str, title: str, lead: str, row: dict[str, str], now: datetime) -> dict:
        native_id = f"{kind}-{row['submitted'].replace('/', '-')}-{now:%Y%m%d}"
        return new_event(native_id, title, f"{lead} {_facts(row)}",
                         alert_url(FED_ACCOUNT_PAGE, native_id), now, DOCUMENT_TYPE)

    def _compare(self, old: dict[str, dict], rows: list[dict[str, str]], now: datetime
                 ) -> tuple[list[dict], dict[str, dict]]:
        events: list[dict] = []
        known: dict[str, dict] = {}
        for row in rows:
            # Submission dates don't change, names do (a renamed company keeps its request).
            key = row["submitted"]
            if key in known:
                key = f"{row['submitted']}|{row['name']}"
            before = old.get(key)
            known[key] = dict(row)
            status = row["status"].casefold()
            when = f", dated {_day(row['action_date'])}" if row["action_date"] else ""
            if before is None:
                events.append(self._event(
                    "new", f"Federal Reserve account request list adds a Ripple entry, marked {status}",
                    f"The Federal Reserve's public list of account access requests now includes "
                    f"{_who(row['name'])}, marked {row['status']}{when}.", row, now))
            elif before.get("status") != row["status"]:
                events.append(self._event(
                    f"status-{status}",
                    f"Federal Reserve list now shows Ripple's account request as {status}",
                    f"The Federal Reserve's public list of account access requests now shows "
                    f"{_who(row['name'])} as {row['status']}{when}. It was {before.get('status')} before.",
                    row, now))
            elif before.get("tier") != row["tier"]:
                events.append(self._event(
                    "tier", f"Federal Reserve list moves Ripple's account request "
                    f"from {before.get('tier') or 'no tier'} to {row['tier'] or 'no tier'}",
                    f"The Federal Reserve's public list of account access requests changed the review "
                    f"tier of {_who(row['name'])}. The status is still {row['status']}. Tier 3 gets the "
                    "strictest review and Tier 1 the lightest.", row, now))
            elif before.get("name") != row["name"]:
                events.append(self._event(
                    "name", "Federal Reserve list renames the Ripple trust company behind its "
                    "account request",
                    f"The Federal Reserve's public list of account access requests now lists "
                    f"{before.get('name')} as {row['name']}. The status is still {row['status']}.",
                    row, now))
        for key, before in old.items():
            if key in known:
                continue
            since = parse_time(before.get("missing_since")) or now
            if now - since < _GONE_AFTER:
                known[key] = {**before, "missing_since": since.isoformat()}
                continue
            events.append(self._event(
                "gone", "Federal Reserve list no longer shows Ripple's account request",
                f"{_who(before.get('name', ''))} was {before.get('status')} on the Federal Reserve's public "
                "list of account access requests and has been missing for a day. The Fed gives no "
                "reason, and it has dropped entries by mistake before, so this isn't a decision.",
                before, now))
        return events, known

    @never_raise
    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        now = self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        def result(status: str, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(self.source_id, self.discovery_method, status, fetched_at=now, **kwargs)

        if not self.source["enabled"]:
            return result("not_configured")
        try:
            rows = parse_requests(self.http.get(FED_ACCOUNT_CSV).content)
        except DiscoveryHttpError as exc:
            detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
            return result("failed", errors=[f"Fed account list: {exc.kind}{detail}"])
        except (ValueError, csv.Error) as exc:
            return result("failed", errors=[f"Fed account list: unreadable file ({exc})"])
        ripple = [row for row in rows if _NAMES.search(row["name"])]
        unknown = {row["status"] for row in ripple if row["status"].casefold() not in _STATUSES}
        if unknown:
            return result("failed", errors=[f"Fed account list: unknown status {sorted(unknown)}"])
        self.out("Fed account list: " + (f"{len(rows)} requests; " + "; ".join(
            f"{r['name']} {r['status']} {r['action_date'] or r['submitted']} {r['tier']}" for r in ripple)
            if ripple else f"{len(rows)} requests, none for Ripple"))

        stored = stored_progress(source_state, self.source_id, FED_ACCOUNT_KEY)
        old = stored.get("entries")
        if isinstance(old, dict):
            events, known = self._compare(old, ripple, now)
        else:  # first run: today's status isn't news
            events, known = [], self._compare({}, ripple, now)[1]
        live = live_events(stored.get("events"), events, now)
        return result("success", candidates=[
            to_candidate(event, self.source, now, source_url=FED_ACCOUNT_CSV) for event in live],
            pagination={FED_ACCOUNT_KEY: {"entries": known, "events": live}})
