"""RLUSD supply and Ripple's XRP escrow, read from the ledgers. Only unusual moves post.

RLUSD. Two supplies are read: what the issuer owes on the XRP Ledger, and the token's total
supply on Ethereum, where most of it lives. RLUSD on other chains is a bridged copy of
those tokens and isn't counted. Each figure needs two independent servers that agree. A
post goes out when
  * the combined supply reaches a new high at a round ``total_step_musd`` (every $500M),
  * the XRP Ledger's own supply reaches a new high at a round ``xrpl_step_musd`` (every $250M),
  * the combined supply falls ``drop_percent`` or more within a week.
Replayed over 2026 that makes 7 posts. The XRP Ledger figure alone can swing 10 to 25% in a
day while the combined one barely moves, and the combined one dipped 12 to 13% around
April 1 and July 1 and recovered, so neither of those is posted.

Escrow. On the 1st, 1 billion XRP unlocks. In every month of 2026 Ripple put 700 million
back and kept 300 million. That routine is not posted. Once a month, from day
``escrow_day`` on (re-locking can take days), the total still locked is compared with the
month before, and a post goes out when
  * Ripple kept more than ``kept_high_mxrp`` or less than ``kept_low_mxrp``, or
  * the total falls below a multiple of ``escrow_step_mxrp`` (every 5 billion).

What this can't see: escrows in accounts that XRPScan's public list doesn't label as
Ripple's, what Ripple does with the XRP it keeps, and RLUSD reserves.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import requests

from discovery.base import DiscoveryResult
from discovery.change_events import (alert_url, check_int, check_source, live_events, never_raise,
                                     new_event, parse_time, stored_progress, to_candidate, utc)
from discovery.xrpl_rpc import RIPPLE_EPOCH, RpcError, USER_AGENT, post_json, validate_servers, xrpl_call

SUPPLY_SOURCE_ID = "xrpl-supply"
SUPPLY_METHOD = "xrpl_supply_rpc"
SUPPLY_PAGE = "https://livenet.xrpl.org/"
SUPPLY_KEY = "xrpl_supply"
RLUSD_ISSUER = "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"
RLUSD_CURRENCY = "524C555344000000000000000000000000000000"
RLUSD_ETHEREUM = "0x8292Bb45bf1Ee4d140127049757C2E0fF06317eD"
RLUSD_PAGE = f"https://livenet.xrpl.org/token/{RLUSD_CURRENCY}.{RLUSD_ISSUER}"
ACCOUNT_LABELS_URL = "https://api.xrpscan.com/api/v1/names/well-known"
_RLUSD_EVERY = timedelta(hours=6)
_ESCROW_RETRY = timedelta(hours=6)
_AGREE = 0.005  # two servers may be a few seconds apart
_MIN_LABELED = 20
_MIN_ESCROW = 1_000_000_000


def validate_xrpl_supply_source(source: object) -> dict[str, Any]:
    source = check_source(source, source_id=SUPPLY_SOURCE_ID, method=SUPPLY_METHOD, url=SUPPLY_PAGE,
                          extra=("servers", "ethereum_servers", "total_step_musd", "xrpl_step_musd",
                                 "xrpl_high_musd", "drop_percent", "escrow_day", "kept_low_mxrp",
                                 "kept_high_mxrp", "escrow_step_mxrp"))
    validate_servers(source["servers"])
    validate_servers(source["ethereum_servers"])
    for key, low, high in (("total_step_musd", 50, 5000), ("xrpl_step_musd", 50, 5000),
                           ("xrpl_high_musd", 0, 1_000_000), ("drop_percent", 5, 50),
                           ("escrow_day", 5, 25), ("kept_low_mxrp", 0, 1000),
                           ("kept_high_mxrp", 0, 1000), ("escrow_step_mxrp", 500, 10_000)):
        check_int(source, key, low, high)
    if source["kept_low_mxrp"] >= source["kept_high_mxrp"]:
        raise ValueError("kept_low_mxrp must be below kept_high_mxrp")
    return source


def _dollars(value: float) -> str:
    if value >= 1e9:
        return f"${value / 1e9:.2f}".rstrip("0").rstrip(".") + " billion"
    return f"${value / 1e6:.0f} million"


def _xrp(value: float) -> str:
    if value >= 1e9:
        return f"{value / 1e9:.2f}".rstrip("0").rstrip(".") + " billion XRP"
    return f"{value / 1e6:.0f} million XRP"


def _month_name(month: str) -> str:
    return datetime.strptime(month, "%Y-%m").strftime("%B")


def _next_month(month: str) -> str:
    year, number = map(int, month.split("-"))
    return f"{year + number // 12}-{number % 12 + 1:02d}"


class XRPLSupplyDiscovery:
    source_id = SUPPLY_SOURCE_ID
    discovery_method = SUPPLY_METHOD

    def __init__(self, source: dict[str, Any], *, session: Any | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 out: Callable[[str], None] = print):
        self.source = validate_xrpl_supply_source(source)
        self.session = session or requests
        self.now = now
        self.out = out

    # --- RLUSD ---------------------------------------------------------------------------

    def _agreed(self, label: str, servers: list[dict[str, str]],
                read: Callable[[str], float]) -> float:
        """The first figure that a second operator matches."""
        seen: dict[str, float] = {}
        problems = []
        for server in servers:
            if server["operator"] in seen:
                continue
            try:
                value = read(server["url"])
            except (RpcError, TypeError, KeyError, ValueError) as exc:
                problems.append(f"{server['operator']}: {str(exc)[:40] or exc.__class__.__name__}")
                continue
            if any(abs(value - other) <= _AGREE * max(value, other) for other in seen.values()):
                return value
            seen[server["operator"]] = value
        raise RpcError(f"{label}: no two servers agree ({'; '.join(problems) or 'figures differ'})")

    def _read_xrpl(self, url: str) -> float:
        result = xrpl_call(self.session, url, "gateway_balances",
                           {"account": RLUSD_ISSUER, "ledger_index": "validated"}, timeout=30.0)
        value = float(result["obligations"][RLUSD_CURRENCY])
        if value <= 0:
            raise ValueError("no supply")
        return value

    def _read_ethereum(self, url: str) -> float:
        answer = post_json(self.session, url, {
            "jsonrpc": "2.0", "id": 1, "method": "eth_call",
            "params": [{"to": RLUSD_ETHEREUM, "data": "0x18160ddd"}, "latest"]})  # totalSupply()
        value = int(answer["result"], 16) / 1e18
        if value <= 0:
            raise ValueError("no supply")
        return value

    def _rlusd(self, stored: dict[str, Any], now: datetime) -> tuple[dict[str, Any], list[dict]]:
        checked = parse_time(stored.get("checked"))
        if checked is not None and now - checked < _RLUSD_EVERY:
            return stored, []
        xrpl = self._agreed("RLUSD on the XRP Ledger", self.source["servers"], self._read_xrpl)
        ethereum = self._agreed("RLUSD on Ethereum", self.source["ethereum_servers"], self._read_ethereum)
        total = xrpl + ethereum
        self.out(f"RLUSD supply: XRP Ledger {_dollars(xrpl)}, Ethereum {_dollars(ethereum)}")
        split = (f"{_dollars(xrpl)} is on the XRP Ledger ({100 * xrpl / total:.0f}%) and "
                 f"{_dollars(ethereum)} on Ethereum.")
        week = [r for r in stored.get("readings") or []
                if isinstance(r, list) and len(r) == 2 and (parse_time(r[0]) or utc(now)) >= now - timedelta(days=7)]
        events: list[dict] = []
        if checked is None:  # first run: learn today's level silently
            high_total, high_xrpl = total, max(xrpl, self.source["xrpl_high_musd"] * 1e6)
        else:
            high_total, high_xrpl = float(stored["high_total"]), float(stored["high_xrpl"])
            for name, value, high, step, page_id in (
                    ("total", total, high_total, self.source["total_step_musd"] * 1e6, "rlusd-total"),
                    ("xrpl", xrpl, high_xrpl, self.source["xrpl_step_musd"] * 1e6, "rlusd-xrpl")):
                if value // step <= high // step:
                    continue
                mark = value // step * step
                native_id = f"{page_id}-{mark / 1e6:.0f}M"
                title = (f"RLUSD supply passes {_dollars(mark)} for the first time" if name == "total"
                         else f"RLUSD issued on the XRP Ledger passes {_dollars(mark)} for the first time")
                events.append(new_event(
                    native_id, title,
                    f"{_dollars(total)} of Ripple's RLUSD stablecoin now exists on the XRP Ledger and "
                    f"Ethereum combined, read from both chains. {split} RLUSD on the XRP Ledger pays "
                    "small XRP transaction fees, but a bigger RLUSD supply doesn't mean anyone bought XRP.",
                    alert_url(RLUSD_PAGE, native_id), now, "RLUSD supply"))
            peak = max((float(r[1]) for r in week), default=total)
            if total <= peak * (1 - self.source["drop_percent"] / 100):
                native_id = f"rlusd-drop-{now:%Y%m%d}"
                events.append(new_event(
                    native_id,
                    f"RLUSD supply drops {100 * (1 - total / peak):.0f}% within a week to {_dollars(total)}",
                    f"The combined supply of Ripple's RLUSD stablecoin on the XRP Ledger and Ethereum "
                    f"fell from {_dollars(peak)} to {_dollars(total)}, read from both chains. {split} "
                    "Supply falls when holders cash RLUSD in for dollars. Dips at the end of a quarter "
                    "have reversed within days before.",
                    alert_url(RLUSD_PAGE, native_id), now, "RLUSD supply"))
                week = []  # measure the next drop from here
        return {"checked": utc(now).isoformat(), "high_total": max(high_total, total),
                "high_xrpl": max(high_xrpl, xrpl),
                "readings": [*week, [utc(now).isoformat(), round(total)]]}, events

    # --- escrow --------------------------------------------------------------------------

    def _ripple_accounts(self) -> list[str]:
        try:
            response = self.session.get(ACCOUNT_LABELS_URL, timeout=30, headers={"User-Agent": USER_AGENT})
            rows = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            raise RpcError(f"account labels: {exc.__class__.__name__}") from exc
        accounts = sorted({str(row.get("account")) for row in rows or [] if isinstance(row, dict)
                           and str(row.get("name", "")).strip().casefold() == "ripple"
                           and str(row.get("account", "")).startswith("r")})
        if len(accounts) < _MIN_LABELED:
            raise RpcError(f"account labels: only {len(accounts)} Ripple accounts listed")
        return accounts

    def _account_escrows(self, account: str) -> list[tuple[int, int]]:
        """(XRP, unlock time) of every XRP escrow this account set up."""
        problem: RpcError | None = None
        for server in self.source["servers"]:
            found: list[tuple[int, int]] = []
            params: dict[str, Any] = {"account": account, "type": "escrow",
                                      "ledger_index": "validated", "limit": 400}
            try:
                while True:
                    result = xrpl_call(self.session, server["url"], "account_objects", params)
                    for entry in result["account_objects"]:
                        # Token escrows have an object as the amount; the receiving account lists
                        # the same escrow again, so count it only for the account that made it.
                        if entry.get("Account") == account and isinstance(entry.get("Amount"), str):
                            found.append((int(entry["Amount"]) // 1_000_000,
                                          int(entry.get("FinishAfter", 0)) + RIPPLE_EPOCH))
                    if not result.get("marker"):
                        return found
                    params = {**params, "marker": result["marker"]}
            except RpcError as exc:
                if str(exc) == "actNotFound":
                    return []
                problem = exc
            except (KeyError, TypeError, ValueError):
                problem = RpcError("unexpected answer")
        raise RpcError(f"escrow of {account}: {problem}")

    def _escrow(self, stored: dict[str, Any], now: datetime) -> tuple[dict[str, Any], list[dict]]:
        month = f"{now:%Y-%m}"
        tried = parse_time(stored.get("tried"))
        if (now.day < self.source["escrow_day"] or stored.get("month") == month
                or (tried is not None and now - tried < _ESCROW_RETRY)):
            return stored, []
        waiting = {**stored, "tried": utc(now).isoformat()}
        try:
            escrows = [e for account in self._ripple_accounts() for e in self._account_escrows(account)]
        except RpcError as exc:
            raise _EscrowError(str(exc), waiting) from exc
        total = sum(amount for amount, _ in escrows)
        if total < _MIN_ESCROW:
            raise _EscrowError(f"escrow: only {total} XRP found", waiting)
        if any(unlock <= now.timestamp() for _, unlock in escrows) and now.day < 25:
            self.out("Ripple escrow: this month's release isn't finished yet; checking again later")
            return waiting, []
        self.out(f"Ripple escrow: {_xrp(total)} locked in {len(escrows)} escrows")
        fresh = {"month": month, "total": total}
        if type(stored.get("total")) is not int or _next_month(str(stored.get("month"))) != month:
            return fresh, []  # first run, or a month was missed: nothing to compare with
        events: list[dict] = []
        kept = stored["total"] - total
        name = _month_name(month)
        note = ("Usually 1 billion XRP unlocks on the 1st, and in every month of 2026 Ripple put 700 "
                "million back and kept 300 million. Counted on the ledger in the accounts XRPScan "
                "labels as Ripple's. Unlocked XRP isn't the same as sold XRP.")
        totals = f"{_xrp(total)} is still locked, against {_xrp(stored['total'])} a month earlier."
        unusual = None
        if kept < 0:
            unusual = f"Ripple's locked XRP grew by {_xrp(-kept)} in {name} instead of shrinking"
        elif kept < self.source["kept_low_mxrp"] * 1e6:
            unusual = f"Ripple kept only {_xrp(kept)} from {name}'s escrow unlock, less than usual"
        elif kept > self.source["kept_high_mxrp"] * 1e6:
            unusual = f"Ripple kept {_xrp(kept)} from {name}'s escrow unlock, more than usual"
        page = f"{SUPPLY_PAGE}accounts/"
        if unusual:
            native_id = f"escrow-kept-{month}"
            events.append(new_event(native_id, unusual, f"{totals} {note}",
                                    alert_url(page + "rDdXiA3M4mYTQ4cFpWkVXfc2UaAXCFWeCK", native_id),
                                    now, "XRP escrow"))
        step = self.source["escrow_step_mxrp"] * 1_000_000
        if -(-total // step) < -(-stored["total"] // step):
            mark = -(-total // step) * step
            native_id = f"escrow-below-{mark // 1_000_000}M"
            events.append(new_event(native_id, f"Ripple's escrow falls below {_xrp(mark)} for the first time",
                                    f"{totals} {note}",
                                    alert_url(page + "rDdXiA3M4mYTQ4cFpWkVXfc2UaAXCFWeCK", native_id),
                                    now, "XRP escrow"))
        return fresh, events

    # --- run -----------------------------------------------------------------------------

    @never_raise
    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        now = self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        def result(status: str, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(self.source_id, self.discovery_method, status, fetched_at=now, **kwargs)

        if not self.source["enabled"]:
            return result("not_configured")
        stored = stored_progress(source_state, self.source_id, SUPPLY_KEY)
        progress = {key: stored.get(key) if isinstance(stored.get(key), dict) else {}
                    for key in ("rlusd", "escrow")}
        events: list[dict] = []
        errors: list[str] = []
        try:
            progress["rlusd"], found = self._rlusd(progress["rlusd"], now)
            events += found
        except RpcError as exc:
            errors.append(f"XRPL supply: {exc}")
        try:
            progress["escrow"], found = self._escrow(progress["escrow"], now)
            events += found
        except _EscrowError as exc:
            progress["escrow"] = exc.progress
            errors.append(f"XRPL supply: {exc}")
        live = live_events(stored.get("events"), events, now)
        # "partial" keeps what was learned; "failed" would drop the other half's progress.
        return result("partial" if errors else "success", errors=errors, candidates=[
            to_candidate(event, self.source, now, source_url=SUPPLY_PAGE) for event in live],
            pagination={SUPPLY_KEY: {**progress, "events": live}})


class _EscrowError(RpcError):
    def __init__(self, message: str, progress: dict[str, Any]):
        super().__init__(message)
        self.progress = progress
