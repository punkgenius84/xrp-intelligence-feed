"""Is the XRP Ledger closing ledgers? Two checks, both built to never cry wolf.

Stopped right now: the newest validated ledger anyone has is at least ``stall_minutes`` old,
servers from at least 3 separate operators answered, and a second look 45 seconds later
finds no newer ledger. A server that is down, slow or behind counts as no answer; it can
never make the network look stopped, because the newest ledger from any server wins. With
fewer operators answering nothing is claimed either way.

Stopped since the last run: every ledger carries its closing time, so a stop leaves a gap
in the ledger itself. If fewer ledgers closed than the elapsed time allows, the largest gap
between two neighboring ledgers is located by halving, and it counts only if it is at least
``gap_minutes`` long and two operators report the same two closing times. Checked against
February 4, 2025: it finds ledger 93927174 to 93927175, 64 minutes.

What this can't see: slow or expensive transactions while ledgers still close, a single
exchange or wallet being down, and stops shorter than ``gap_minutes``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
from typing import Any, Callable

import requests

from discovery.base import DiscoveryResult
from discovery.change_events import (check_int, check_source, live_events, never_raise, new_event,
                                     stored_progress, to_candidate)
from discovery.xrpl_rpc import RIPPLE_EPOCH, RpcError, validate_servers, xrpl_call

NETWORK_SOURCE_ID = "xrpl-network-status"
NETWORK_METHOD = "xrpl_network_rpc"
NETWORK_PAGE = "https://livenet.xrpl.org/"
NETWORK_KEY = "xrpl_network"
DOCUMENT_TYPE = "XRPL network status"
_MIN_OPERATORS = 3
_RECHECK_SECONDS = 45
_SECONDS_PER_LEDGER = 3.9  # 3.87 measured over 200,000 ledgers in December 2026
_MAX_LOOKBACK = timedelta(days=3)


def validate_xrpl_network_source(source: object) -> dict[str, Any]:
    source = check_source(source, source_id=NETWORK_SOURCE_ID, method=NETWORK_METHOD,
                          url=NETWORK_PAGE, extra=("servers", "stall_minutes", "gap_minutes"))
    validate_servers(source["servers"], low=3)
    if len({s["operator"] for s in source["servers"]}) < _MIN_OPERATORS:
        raise ValueError(f"servers must come from at least {_MIN_OPERATORS} operators")
    check_int(source, "stall_minutes", 10, 120)
    check_int(source, "gap_minutes", 5, 120)
    return source


def ledger_url(index: int) -> str:
    return f"{NETWORK_PAGE}ledgers/{index}"


def _clock(epoch: int) -> str:
    stamp = datetime.fromtimestamp(epoch, timezone.utc)
    return f"{stamp:%H:%M} UTC on {stamp.strftime('%b')} {stamp.day}"


class XRPLNetworkDiscovery:
    source_id = NETWORK_SOURCE_ID
    discovery_method = NETWORK_METHOD

    def __init__(self, source: dict[str, Any], *, session: Any | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 sleep: Callable[[float], None] = time.sleep, out: Callable[[str], None] = print):
        self.source = validate_xrpl_network_source(source)
        self.session = session or requests
        self.now = now
        self.sleep = sleep
        self.out = out

    def _ledger(self, url: str, index: int | str) -> tuple[int, int]:
        """(index, closing time as a Unix time) of one validated ledger."""
        result = xrpl_call(self.session, url, "ledger", {"ledger_index": index}, timeout=10.0)
        ledger = result.get("ledger")
        try:
            number, closed = int(ledger["ledger_index"]), int(ledger["close_time"]) + RIPPLE_EPOCH
        except (TypeError, KeyError, ValueError) as exc:
            raise RpcError("ledger without index or close time") from exc
        if result.get("validated") is False or (index != "validated" and number != index):
            raise RpcError("not the validated ledger asked for")
        return number, closed

    def _newest(self) -> tuple[dict[str, tuple[int, int]], list[str]]:
        """Newest validated ledger per operator, and what went wrong elsewhere."""
        newest: dict[str, tuple[int, int]] = {}
        errors = []
        for server in self.source["servers"]:
            try:
                read = self._ledger(server["url"], "validated")
            except RpcError as exc:
                errors.append(f"{server['url']}: {exc}")
                continue
            newest[server["operator"]] = max(read, newest.get(server["operator"], (0, 0)))
        return newest, errors

    def _close_time(self, index: int, cache: dict[int, int]) -> int:
        if index not in cache:
            for server in self.source["servers"]:
                try:
                    cache[index] = self._ledger(server["url"], index)[1]
                    break
                except RpcError:
                    continue
            else:
                raise RpcError(f"no server returned ledger {index}")
        return cache[index]

    def _largest_gap(self, low: int, high: int) -> tuple[int, int, int]:
        """(ledger before the gap, its closing time, the next ledger's closing time)."""
        cache: dict[int, int] = {}
        while high - low > 1:
            middle = (low + high) // 2
            at_low, at_middle, at_high = (self._close_time(i, cache) for i in (low, middle, high))
            before = (at_middle - at_low) - (middle - low) * _SECONDS_PER_LEDGER
            after = (at_high - at_middle) - (high - middle) * _SECONDS_PER_LEDGER
            low, high = (low, middle) if before >= after else (middle, high)
        return low, self._close_time(low, cache), self._close_time(high, cache)

    def _confirmed(self, index: int, start: int, end: int) -> bool:
        """Two operators report the same closing times on both sides of the gap."""
        agree = set()
        for server in self.source["servers"]:
            try:
                if (self._ledger(server["url"], index)[1] == start
                        and self._ledger(server["url"], index + 1)[1] == end):
                    agree.add(server["operator"])
            except RpcError:
                continue
        return len(agree) >= 2

    @never_raise
    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        now = self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        def result(status: str, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(self.source_id, self.discovery_method, status, fetched_at=now, **kwargs)

        if not self.source["enabled"]:
            return result("not_configured")
        stored = stored_progress(source_state, self.source_id, NETWORK_KEY)
        reads, errors = self._newest()
        if not reads:
            # Servers not answering says nothing about the network.
            return result("failed", errors=[f"XRPL network: no server answered ({'; '.join(errors)[:200]})"])
        index, closed = max(reads.values())
        age = now.timestamp() - closed
        problems: list[str] = []
        events: list[dict[str, str]] = []
        halted = False

        if age >= self.source["stall_minutes"] * 60:
            if len(reads) < _MIN_OPERATORS:
                problems.append(f"XRPL network: newest ledger is {age / 60:.0f} minutes old, but only "
                                f"{len(reads)} operator(s) answered; not judged")
            else:
                self.sleep(_RECHECK_SECONDS)
                again, _ = self._newest()
                latest = max(again.values(), default=(0, 0))
                if len(again) >= _MIN_OPERATORS and latest[0] == index:
                    halted = True
                    minutes = int((age + _RECHECK_SECONDS) // 60)
                    events.append(new_event(
                        f"halt:{index}",
                        f"XRP Ledger has stopped closing ledgers: nothing new for {minutes} minutes",
                        f"The newest validated ledger is #{index:,}, closed at {_clock(closed)}. Public "
                        f"servers run by {len(again)} separate operators ({', '.join(sorted(again))}) "
                        f"all have nothing newer, and a second check {_RECHECK_SECONDS} seconds later "
                        "found no new ledger. One normally closes about every 4 seconds. XRP payments "
                        "can't settle until it starts again. Balances aren't changed by a stop. This "
                        "check doesn't show the cause.", ledger_url(index), now, DOCUMENT_TYPE))
                elif latest[0] > index:
                    index, closed = latest

        last_index, last_closed = stored.get("index"), stored.get("closed")
        keep_last = False
        if type(last_index) is int and type(last_closed) is int and index > last_index \
                and closed - last_closed <= _MAX_LOOKBACK.total_seconds():
            missing = (closed - last_closed) - (index - last_index) * _SECONDS_PER_LEDGER
            if missing >= self.source["gap_minutes"] * 60:
                try:
                    before, start, end = self._largest_gap(last_index, index)
                    if end - start >= self.source["gap_minutes"] * 60:
                        if self._confirmed(before, start, end):
                            minutes = round((end - start) / 60)
                            events.append(new_event(
                                f"gap:{before}",
                                f"XRP Ledger is running again after stopping for {minutes} minutes",
                                f"No ledger closed between #{before:,} at {_clock(start)} and "
                                f"#{before + 1:,} at {_clock(end)}. One normally closes about every 4 "
                                "seconds. The gap is recorded in the ledger's own closing times, "
                                "matched on servers from two operators. XRP payments couldn't settle "
                                "during it. This check doesn't show the cause.",
                                ledger_url(before + 1), now, DOCUMENT_TYPE))
                        else:
                            keep_last = True
                            problems.append(f"XRPL network: gap after ledger {before} not confirmed by "
                                            "a second operator yet")
                except RpcError as exc:
                    keep_last = True  # look at the same stretch again next run
                    problems.append(f"XRPL network: gap search stopped ({exc})")

        if not halted:
            self.out(f"XRPL network: ledger {index}, {max(0, age):.0f}s old, "
                     f"{len(reads)} operator(s) answered")
        else:
            self.out(f"XRPL network: STOPPED at ledger {index}, {age / 60:.0f} minutes old")
        if keep_last or (type(last_index) is int and index < last_index):
            index, closed = last_index, last_closed
        old = stored.get("events")
        over = [] if halted else [e["id"] for e in old or [] if isinstance(e, dict)
                                  and str(e.get("id", "")).startswith("halt:")]
        live = live_events(old, events, now, drop=over)
        return result("partial" if problems else "success", errors=problems, candidates=[
            to_candidate(event, self.source, now, source_url=NETWORK_PAGE) for event in live],
            pagination={NETWORK_KEY: {"index": index, "closed": closed, "events": live}})
