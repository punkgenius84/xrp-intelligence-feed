"""Patent watch: newly granted US patents whose claims name XRP, the XRP Ledger, Ripple or RLUSD.

Source: the USPTO Official Gazette for Patents (patentsgazette.uspto.gov), the patent
office's own weekly list of granted patents. It comes out every Tuesday, needs no
account or key, and prints each patent's owner, dates, related filings and one claim
(normally claim 1). The claims are the part of a patent that gives legal protection, so
a name found there means more than a name in a list of examples in the description.

What this can't see: pending applications, claims the gazette doesn't print, and the
description. The full-text sites that hold those need a USPTO account (since June and
December 2026) or refuse this bot. Posts therefore only ever say what was read.

How a week is read: /week<NN>/OG/classification.html lists every patent by CPC class.
The patents in the configured classes (payments, finance, cryptography, network
security, databases) are read a batch per run, in number order, and the last number
read is kept in discovery state, so one issue takes a few hours and is then left alone
until the next Tuesday. The directory for a week is reused every year, so the page's own
issue date must match before anything is read.
"""
from __future__ import annotations

from datetime import date, datetime, time as day_time, timedelta, timezone
from html.parser import HTMLParser
import re
import time
from typing import Any, Callable

from discovery.base import DiscoveryResult
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate

PATENT_SOURCE_ID = "uspto-patent-gazette"
PATENT_METHOD = "uspto_patent_gazette_html"
PATENT_GAZETTE_URL = "https://patentsgazette.uspto.gov/"
PROGRESS_KEY = "patent_gazette"
_CPC_GROUP = re.compile(r"^[A-H]\d{2}[A-Z](?:_\d{1,4})?$")
# The Tuesday issue goes up around 9 AM Eastern; don't ask before then.
_ISSUE_HOUR_UTC = 13
# An issue still missing this long after its Tuesday is a problem, not a late upload.
_OVERDUE = timedelta(days=2)

# --- which words count -------------------------------------------------------------------

# Unambiguous names.
_LEDGER = re.compile(r"\bXRP\s+[Ll]edger\b|\bXRPL\b")
_RLUSD = re.compile(r"\bRLUSD\b|\bRipple\s+USD\b")
_XRP = re.compile(r"\bXRP\b(?!\s+[Ll]edger\b)")
# "ripple" is an ordinary engineering word (ripple voltage, ripple-carry adder), so only the
# capitalized name counts, and not when an engineering word follows it.
_RIPPLE = re.compile(
    r"\bRippleNet\b|\bRipple\b(?!\s+USD\b)(?![\s-]+(?:voltages?|currents?|effects?|noise|carry|"
    r"counters?|adders?|filters?|factors?|content|frequenc(?:y|ies)|control|reduction|amplitude|"
    r"component|cancell?ation|suppression|rejection|torque|waveforms?|patterns?|signals?|"
    r"injection|through)\b)")
# XRP and Ripple also need a money-or-ledger word in the same claim or title.
_CONTEXT = re.compile(
    r"block\s?chain|distributed ledger|\bledger\b|crypto|digital (?:currenc|asset|coin|token|wallet)|"
    r"virtual currenc|math[- ]based currenc|\bbitcoin\b|\bethereum\b|\btokens?\b|\bstablecoins?\b|"
    r"\bcurrenc(?:y|ies)\b", re.IGNORECASE)
_OTHER_COINS = (
    ("Bitcoin", r"\bbitcoin\b|\bBTC\b"), ("Ethereum", r"\bethereum\b|\bETH\b|\bEther\b"),
    ("Litecoin", r"\blitecoin\b"), ("Solana", r"\bsolana\b"), ("Stellar", r"\bStellar\b"),
    ("Cardano", r"\bcardano\b"), ("Dogecoin", r"\bdogecoin\b"), ("Tether", r"\bTether\b|\bUSDT\b"),
    ("USDC", r"\bUSDC\b|\bUSD Coin\b"), ("Hyperledger", r"\bhyperledger\b"),
)
_RIPPLE_OWNER = re.compile(r"^Ripple(?:\s+Labs)?\b", re.IGNORECASE)


def names_in(text: str, context: str = "") -> list[str]:
    """Display names found in one piece of patent text, strongest first."""
    text = text or ""
    found = []
    if _LEDGER.search(text):
        found.append("the XRP Ledger")
    if _RLUSD.search(text):
        found.append("RLUSD")
    if _CONTEXT.search(f"{text} {context}"):
        if _XRP.search(text):
            found.append("XRP")
        if _RIPPLE.search(text):
            found.append("Ripple")
    return found


def other_coins_in(text: str) -> list[str]:
    return [name for name, pattern in _OTHER_COINS
            if re.search(pattern, text or "", 0 if name in {"Stellar"} else re.IGNORECASE)]


# --- reading the pages -------------------------------------------------------------------

def issue_url(issue: date) -> str:
    # Issue week = the nth Tuesday of the year.
    week = (issue.timetuple().tm_yday - 1) // 7 + 1
    return f"{PATENT_GAZETTE_URL}week{week:02d}/OG/"


def parse_issue_index(page: str) -> dict[str, Any]:
    """{issue, folder, groups: {"G06Q_20": ["12818334", ...]}} from classification.html."""
    def variable(name: str) -> str:
        match = re.search(rf'\bvar\s+{name}\s*=\s*"([^"]*)"', page or "")
        return match.group(1) if match else ""

    raw = variable("IssueDate")
    try:
        issue = datetime.strptime(raw, "%Y%m%d").date()
    except ValueError:
        issue = None
    folder = variable("strHtmlFolder").strip("/")
    groups: dict[str, list[str]] = {}
    for part in variable("patentCpcSubgroup1ListString").split(";"):
        key, _, numbers = part.partition("/")
        values = [n for n in numbers.split(",") if re.fullmatch(r"\d{7,9}", n)]
        if key and values:
            groups[key] = values
    return {"issue": issue, "folder": folder if re.fullmatch(r"html/\d+-\d+", folder) else "",
            "groups": groups}


def select_patents(groups: dict[str, list[str]], classes: list[str]) -> list[str]:
    wanted = set(classes)
    picked = {number for key, numbers in groups.items()
              if key in wanted or key.split("_")[0] in wanted for number in numbers}
    return sorted(picked, key=int)


class _RecordParser(HTMLParser):
    """Header cells and the printed claim, kept apart."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: list[str] = []
        self.claim: list[str] = []
        self._cell: list[str] | None = None
        self._claim_depth = 0
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self._skip += 1
        css = dict(attrs).get("class") or ""
        if self._claim_depth:
            if tag == "div":
                self._claim_depth += 1
                self.claim.append(" ")
        elif tag == "div" and "claim_text_root" in css:
            self._claim_depth = 1
        elif tag == "td" and "table_data" in css:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
        if self._claim_depth and tag == "div":
            self._claim_depth -= 1
            self.claim.append(" ")
        elif tag == "td" and self._cell is not None:
            self.cells.append("".join(self._cell))
            self._cell = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._claim_depth:
            self.claim.append(data)
        elif self._cell is not None:
            self._cell.append(data)


_MONTHS = {name: index for index, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_FILED = re.compile(r"\bfiled on\s+([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2}),\s+(\d{4})", re.IGNORECASE)


def _dates(text: str) -> list[date]:
    found = []
    for month, day, year in _FILED.findall(text):
        try:
            found.append(date(int(year), _MONTHS[month.casefold()], int(day)))
        except (KeyError, ValueError):
            continue
    return found


def _squash(value: str) -> str:
    return " ".join((value or "").split())


def parse_patent_record(page: str) -> dict[str, Any]:
    parser = _RecordParser()
    parser.feed(page or "")
    cells = [cell for cell in parser.cells if cell.strip("\xa0 \n\t")]
    record: dict[str, Any] = {"number": "", "title": "", "owner": "", "filed": None,
                              "family": "", "family_since": None,
                              "claim": _squash("".join(parser.claim))}
    for index, cell in enumerate(cells):
        text = _squash(cell)
        if not record["number"] and re.match(r"^US [\d,]+ [A-Z]\d$", text):
            record["number"] = text
            if index + 1 < len(cells):
                record["title"] = _squash(cells[index + 1])
        elif not record["owner"] and text.startswith("Assigned to "):
            # "Assigned to  Wells Fargo Bank, N.A.,  San Francisco, CA (US)": two spaces
            # after a comma separate the name from the city.
            raw = cell.replace("\xa0", " ").strip()[len("Assigned to"):].strip()
            record["owner"] = _squash(re.split(r",\s{2,}", raw, maxsplit=1)[0])[:120]
        elif record["filed"] is None and re.match(r"^Filed on .*Appl\. No\.", text):
            own = _dates(text)
            record["filed"] = own[0] if own else None
        elif not record["family"]:
            match = re.search(r"\b(continuation[- ]in[- ]part|continuation|division(?:al)?)\b"
                              r"(?= of (?:application|abandoned|international))", text, re.IGNORECASE)
            if match:
                kind = match.group(1).casefold()
                # A provisional, or the international (PCT) filing this one came from, is the
                # same invention's first step and not an older US patent filing.
                parents = re.split(r"\bprovisional\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
                own_step = re.sub(r"application No\.\s*PCT/\S+\s*filed on [^;.]*?\.?\s*\d{1,2},\s+\d{4}",
                                  "", parents, flags=re.IGNORECASE)
                if not re.search(r"\bapplication No\.", own_step, re.IGNORECASE):
                    continue
                record["family"] = ("in-part" if "part" in kind
                                    else "division" if kind.startswith("div") else "continuation")
                earlier = _dates(own_step)
                record["family_since"] = min(earlier) if earlier else None
    return record


# --- wording -----------------------------------------------------------------------------

def _day(value: date) -> str:
    return f"{value.strftime('%b')} {value.day}, {value.year}"


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def family_sentence(record: dict[str, Any]) -> str:
    since = record["family_since"]
    if record["family"] in {"continuation", "division"}:
        when = f" that goes back to at least {since.year}" if since else ""
        return f"Not a new invention: it's another filing in a patent family{when}."
    if record["family"] == "in-part":
        when = f" from {since.year}" if since else ""
        return f"It adds new material to an older patent family{when}."
    return "No older US filing is listed, so it reads as a new invention."


def describe_patent(record: dict[str, Any], granted: date) -> tuple[str, str, str] | None:
    """(headline, summary, where) for a patent worth posting, or None."""
    claim, title = record["claim"], record["title"]
    in_claim = names_in(claim, title)
    in_title = names_in(title, claim)
    ripple_owned = bool(_RIPPLE_OWNER.match(record["owner"]))
    if not (in_claim or in_title or ripple_owned):
        return None
    owner = record["owner"] or "An unassigned inventor"
    claim_label = re.match(r"(\d{1,3})\s*\.", claim)
    claim_name = f"claim {claim_label.group(1)}" if claim_label else "the claim the gazette prints"
    if in_claim:
        coins = other_coins_in(claim)
        names = _join(in_claim)
        if coins:
            where = "claims-list"
            headline = f"{owner} granted a US patent that lists {names} as one option in its claims"
            finding = (f"IN THE CLAIMS, as one option: {claim_name} names {names} alongside "
                       f"{_join(coins[:3])}.")
        else:
            where = "claims"
            headline = f"{owner} granted a US patent that names {names} in its claims"
            finding = f"IN THE CLAIMS: {claim_name} names {names}, and claims are what a patent protects."
    elif in_title:
        where = "title"
        headline = f"{owner} granted a US patent with {_join(in_title)} in its title"
        finding = (f"In the title only: {claim_name} doesn't name it." if claim
                   else "In the title. The gazette page had no claim to check.")
    else:
        where = "owner"
        headline = f"{owner} granted a US patent: {title}"
        finding = ("Ripple owns it, but " + (f"{claim_name} doesn't name XRP or the XRP Ledger."
                   if claim else "the gazette page had no claim to check."))
    summary = f"{finding} {record['number']}, granted {_day(granted)}. {family_sentence(record)}"
    summary += " A patent is not a product or a partnership."
    if where != "owner":
        summary += f" Title: {title}."  # last: Discord shows about 360 characters
    return headline[:280], summary, where


# --- the source --------------------------------------------------------------------------

def validate_patent_gazette_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method",
                "source_url", "enabled", "lookback_days", "classes", "max_pages_per_run",
                "max_items"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"Patent gazette source must have exactly {sorted(required)}")
    for key in ("source_id", "name", "category", "discovery_method", "source_url"):
        if not isinstance(source[key], str) or not source[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if source["source_id"] != PATENT_SOURCE_ID:
        raise ValueError(f"source_id must be {PATENT_SOURCE_ID!r}")
    if source["discovery_method"] != PATENT_METHOD:
        raise ValueError(f"discovery_method must be {PATENT_METHOD!r}")
    if source["source_url"] != PATENT_GAZETTE_URL:
        raise ValueError("source_url must be the USPTO patent gazette")
    if type(source["authority_tier"]) is not int or source["authority_tier"] != 1:
        raise ValueError("Patent gazette authority_tier must be 1")
    if type(source["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    for key, low, high in (("lookback_days", 7, 56), ("max_pages_per_run", 1, 120),
                           ("max_items", 1, 20)):
        if type(source[key]) is not int or not low <= source[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    classes = source["classes"]
    if (not isinstance(classes, list) or not 1 <= len(classes) <= 30
            or any(not isinstance(code, str) or not _CPC_GROUP.fullmatch(code) for code in classes)
            or len(set(classes)) != len(classes)):
        raise ValueError("classes must be 1 to 30 distinct CPC codes such as G06Q or H04L_9")
    return source


def latest_issue(now: datetime) -> date:
    """The newest Tuesday whose gazette should be up."""
    current = now.astimezone(timezone.utc)
    day = current.date() - timedelta(days=(current.weekday() - 1) % 7)
    if day == current.date() and current.hour < _ISSUE_HOUR_UTC:
        day -= timedelta(days=7)
    return day


class PatentGazetteDiscovery:
    source_id = PATENT_SOURCE_ID
    discovery_method = PATENT_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 sleep: Callable[[float], None] = time.sleep, out: Callable[[str], None] = print):
        self.source = validate_patent_gazette_source(source)
        self.http = http or BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.3")
        self.now = now
        self.sleep = sleep
        self.out = out

    def _result(self, status: str, fetched_at: datetime, **kwargs: Any) -> DiscoveryResult:
        return DiscoveryResult(self.source_id, self.discovery_method, status,
                               fetched_at=fetched_at, **kwargs)

    def _next_issue(self, state: dict[str, Any], now: datetime) -> tuple[date | None, int]:
        """(issue to read, last patent number already read in it); None when up to date."""
        stored = ((state.get("sources") or {}).get(self.source_id) or {}).get("pagination") or {}
        progress = stored.get(PROGRESS_KEY) if isinstance(stored, dict) else None
        newest = latest_issue(now)
        try:
            issue = date.fromisoformat(progress["issue"])
            last = int(progress["last"])
            complete = progress["complete"] is True
        except (TypeError, KeyError, ValueError):
            return newest, 0  # first run: start with the current issue
        if complete:
            issue, last = issue + timedelta(days=7), 0
        oldest = newest - timedelta(days=(self.source["lookback_days"] // 7 - 1) * 7)
        if issue < oldest:  # a long outage: don't dig up old grants as news
            issue, last = oldest, 0
        return (issue, last) if issue <= newest else (None, 0)

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return self._result("not_configured", fetched_at)
        issue, last = self._next_issue(source_state if isinstance(source_state, dict) else {},
                                       fetched_at)
        if issue is None:
            return self._result("empty", fetched_at)  # this week's issue is already read

        base = issue_url(issue)
        html_types = ("text/html", "application/xhtml+xml")
        overdue = fetched_at - datetime.combine(issue, day_time(), timezone.utc) > _OVERDUE
        try:
            response = self.http.get(base + "classification.html", expected_content_types=html_types)
        except DiscoveryHttpError as exc:
            if exc.status_code == 404 and not overdue:
                return self._result("empty", fetched_at)
            detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
            return self._result("failed", fetched_at,
                                errors=[f"Patent gazette {issue}: {exc.kind}{detail}"])
        index = parse_issue_index(response.content.decode("utf-8", errors="replace"))
        if index["issue"] != issue:
            if index["issue"] is not None and not overdue:
                return self._result("empty", fetched_at)  # still last year's copy
            return self._result("failed", fetched_at, errors=[
                f"Patent gazette {issue}: page shows issue {index['issue'] or 'unknown'}"])
        numbers = select_patents(index["groups"], self.source["classes"])
        if not numbers or not index["folder"]:
            return self._result("failed", fetched_at, errors=[
                f"Patent gazette {issue}: no patents found in the class list (page layout changed?)"])

        batch = [n for n in numbers if int(n) > last][: self.source["max_pages_per_run"]]
        errors: list[str] = []
        candidates: list[DiscoveryCandidate] = []
        read = claims_read = 0
        for position, number in enumerate(batch):
            if position:
                self.sleep(0.2)
            url = f"{base}{index['folder']}/US{number}-{issue:%Y%m%d}.html"
            try:
                page = self.http.get(url, expected_content_types=html_types)
            except DiscoveryHttpError as exc:
                if exc.status_code == 404:  # listed but not published: nothing to wait for
                    errors.append(f"Patent gazette: US {number} has no page")
                    last = int(number)
                    continue
                detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
                errors.append(f"Patent gazette US {number}: {exc.kind}{detail}")
                break  # the next run resumes at this patent
            record = parse_patent_record(page.content.decode("utf-8", errors="replace"))
            read += 1
            claims_read += bool(record["claim"] and record["number"])
            if len(candidates) >= self.source["max_items"]:
                break
            last = int(number)
            found = describe_patent(record, issue)
            if found:
                candidates.append(self._candidate(record, number, url, base, issue, fetched_at, found))
        if read and not claims_read:
            # Never move past patents whose claims couldn't be read.
            return self._result("failed", fetched_at, errors=[
                f"Patent gazette {issue}: no claims found on {read} patent pages (layout changed?)"])
        if batch and not read and len(errors) == len(batch) and last == int(batch[-1]) and len(batch) > 5:
            return self._result("failed", fetched_at, errors=[
                f"Patent gazette {issue}: none of {len(batch)} patent pages exist (address changed?)"])
        done = sum(int(n) <= last for n in numbers)
        self.out(f"Patent watch: {issue} issue, {done} of {len(numbers)} patents read, "
                 f"{len(candidates)} naming XRP or Ripple this run")
        status = ("failed" if errors and not read else "partial" if errors
                  else "success" if candidates else "empty")
        return self._result(status, fetched_at, candidates=candidates, errors=errors[:10],
                            pagination={PROGRESS_KEY: {"issue": issue.isoformat(), "last": last,
                                                       "complete": last >= int(numbers[-1])}})

    def _candidate(self, record: dict[str, Any], number: str, url: str, base: str, issue: date,
                   fetched_at: datetime, found: tuple[str, str, str]) -> DiscoveryCandidate:
        headline, summary, where = found
        return DiscoveryCandidate(
            title=headline, url=url, source=self.source["name"],
            # Dated when found: an issue takes a few hours to read, and after an outage it can
            # be days old. The grant date is in the post, and lookback_days bounds the age.
            published_at=fetched_at, summary=summary, source_type="discovery",
            source_id=self.source_id, authority_tier=1, category=self.source["category"],
            source_native_id=number, candidate_id=f"{self.source_id}:{number}",
            discovery_method=self.discovery_method, source_url=base + "classification.html",
            primary_url=url, provenance=[base + "classification.html", url],
            document_type="US Patent Grant", collected_at=fetched_at,
            source_native_metadata={
                "patent_number": record["number"], "owner": record["owner"],
                "grant_date": issue.isoformat(), "named_in": where,
                "application_filed": record["filed"].isoformat() if record["filed"] else "",
                "family": record["family"] or "none listed",
                "family_since": record["family_since"].isoformat() if record["family_since"] else "",
            },
        )
