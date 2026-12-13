from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import re
import unicodedata

MAX_HISTORY_ENTRIES = 2_000
MAX_SIGNATURE_ENTRIES = 12_000  # publisher-day keys add up to 56 per headline; 72-hour window only
RETENTION_DAYS = 35
SIGNATURE_RETENTION_HOURS = 72
SCHEMA_VERSION = 2
_GENERIC_TITLES = {"read more", "click here", "learn more", "home", "article", "news"}


class IntelligenceDeliveryHistoryError(RuntimeError):
    """Raised when intelligence delivery history cannot be trusted."""


def _stamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _parse_stamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("posted_at must be a timestamp string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def event_signature_keys(event: object) -> set[str]:
    """Create conservative exact-title and exact-summary fingerprints.

    Publisher-specific suffixes can make the same story's source titles differ
    across official feeds and aggregators. The normalized event summary supplies
    a second exact-content key for that case; no fuzzy or similarity matching is
    used, and short/generic summaries are ignored.
    """
    signatures: set[str] = set()
    for evidence in getattr(event, "evidence", []) or []:
        title = getattr(evidence, "title", "")
        if not isinstance(title, str):
            continue
        normalized = unicodedata.normalize("NFKC", title).casefold()
        normalized = re.sub(r"https?://\S+", " ", normalized)
        normalized = " ".join(re.findall(r"[\w]+", normalized))
        words = normalized.split()
        if len(words) < 5 or normalized in _GENERIC_TITLES:
            continue
        signatures.add(hashlib.sha256(normalized.encode("utf-8")).hexdigest())

    summary = getattr(event, "summary", "")
    if isinstance(summary, str):
        normalized_summary = unicodedata.normalize("NFKC", summary).casefold()
        normalized_summary = re.sub(r"https?://\S+", " ", normalized_summary)
        normalized_summary = " ".join(re.findall(r"[\w]+", normalized_summary))
        if len(normalized_summary.split()) >= 10:
            summary_key = "event-summary:" + normalized_summary
            signatures.add(hashlib.sha256(summary_key.encode("utf-8")).hexdigest())

    signatures.update(story_signature_keys(event))
    return signatures


# Acronyms too common to identify one story on their own.
_COMMON_ACRONYMS = {
    "SEC", "CFTC", "OCC", "FDIC", "DOJ", "FBI", "IMF", "BIS", "ECB", "FED", "NYSE", "ETF", "ETP",
    "ETFS", "USD", "USDC", "USDT", "XRP", "XRPL", "BTC", "ETH", "SOL", "ADA", "CEO", "CFO", "CTO",
    "AML", "KYC", "API", "NFT", "DEX", "CEX", "DAO", "RWA", "CBDC", "GDP", "CPI", "FOMC", "FX",
    "UK", "EU", "UAE", "USA", "US", "NEW", "THE", "AND", "FOR", "ACH", "OTC", "IPO", "AI", "DEFI",
    "RLUSD", "MAS", "BNY", "DBS", "JPM", "HKMA", "FINRA", "IRS", "AMM", "LLC", "INC", "LTD",
}
_MONEY = re.compile(
    r"\$\s?(\d+(?:[.,]\d+)?)\s*(billion|bn|million|mn|m|b)\b", re.IGNORECASE,
)
_KNOWN_ENTITY_NAMES: set[str] | None = None


def _known_entity_names() -> set[str]:
    """Lower-cased tracked entity names/aliases from config/entities.json (cached)."""
    global _KNOWN_ENTITY_NAMES
    if _KNOWN_ENTITY_NAMES is None:
        names: set[str] = set()
        try:
            payload = json.loads(Path("config/entities.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        for group in payload.values() if isinstance(payload, dict) else []:
            if isinstance(group, dict):
                for name, aliases in group.items():
                    for value in [name, *(aliases if isinstance(aliases, list) else [])]:
                        if isinstance(value, str) and len(value) >= 3:
                            names.add(value.casefold())
        _KNOWN_ENTITY_NAMES = names
    return _KNOWN_ENTITY_NAMES


def story_signature_keys(event: object) -> set[str]:
    """Story-level keys that catch one development published under different wording.

    Example: DOJ posted the same $1.1B Binance forfeiture at two URLs with different
    titles. Keys (only compared inside the 72-hour signature window):
      * money amount (2 significant figures) + a tracked entity named in the text
      * an uncommon ALL-CAPS name (e.g. MEXC) + the event type
    """
    texts = [str(getattr(event, "summary", "") or "")]
    titles = [str(getattr(evidence, "title", "") or "") for evidence in getattr(event, "evidence", []) or []]
    texts.extend(titles)
    blob = " ".join(texts)
    lowered = blob.casefold()
    keys: set[str] = set()

    amounts = set()
    for number, unit in _MONEY.findall(blob):
        try:
            value = float(number.replace(",", ""))
        except ValueError:
            continue
        value *= 1e9 if unit.casefold() in {"billion", "bn", "b"} else 1e6
        if value >= 1e6:
            amounts.add(f"{value:.1e}")
    entities = {
        name for name in _known_entity_names()
        if re.search(r"(?<![\w])" + re.escape(name) + r"(?![\w])", lowered)
    }
    for amount in amounts:
        for entity in entities:
            keys.add("story-amount:" + amount + "|" + entity)

    event_type = str(getattr(event, "event_type", "") or "")
    for title in titles:
        for token in re.findall(r"\b[A-Z]{3,6}\b", title):
            if token not in _COMMON_ACRONYMS:
                keys.add("story-name:" + token + "|" + event_type)

    keys.update(publisher_day_keys(getattr(event, "evidence", []) or []))
    return {hashlib.sha256(key.encode("utf-8")).hexdigest() for key in keys}


# Words too common in crypto/finance headlines to tell two stories apart.
_COMMON_HEADLINE_WORDS = {
    "crypto", "cryptocurrency", "cryptocurrencies", "bitcoin", "ethereum", "stablecoin", "stablecoins",
    "market", "markets", "report", "reports", "update", "updates", "launch", "launches", "launched",
    "announce", "announces", "announced", "according", "should", "would", "could", "becomes", "become",
    "another", "amid", "following", "despite", "billion", "million", "investors", "investor", "traders",
    "trading", "prices", "price", "rally", "surges", "plunges", "former", "people", "company", "companies",
    "exchange", "exchanges", "digital", "assets", "asset", "token", "tokens", "network", "platform",
    "global", "first", "second", "latest", "official", "officials", "industry", "business", "financial",
    "finance", "federal", "states", "united", "government", "senate", "senator", "congress", "house",
}
_MAX_HEADLINE_STEMS = 8


def _headline_stems(title: str) -> list[str]:
    words = re.findall(r"[a-z]+", unicodedata.normalize("NFKC", title).casefold())
    stems: list[str] = []
    for word in words:
        if len(word) < 6 or word in _COMMON_HEADLINE_WORDS:
            continue
        stem = word[:6]
        if stem not in stems:
            stems.append(stem)
    return stems[:_MAX_HEADLINE_STEMS]


def publisher_day_keys(evidence: list[object]) -> set[str]:
    """One news outlet, one day, three shared distinctive headline words: the same article.

    Google News sometimes shows a publisher's SEO headline ("Lummis Says CLARITY Act Could
    Guide SEC, CFTC Regulation") while the publisher's own feed shows another ("Lummis says
    US regulators could use stalled CLARITY Act as regulatory blueprint"). Same outlet, same
    day, and both headlines share "lummis", "clarity" and "regula(tors/tion)", so the write-up
    is posted once. Different outlets never match on this key. Primary sources (regulators,
    central banks, companies' own releases) are skipped: they often publish several related
    but distinct documents on one day, and each deserves its own post.
    """
    keys: set[str] = set()
    for item in evidence:
        if str(getattr(item, "source_quality", "") or "").casefold() == "primary":
            continue
        publisher = " ".join(str(getattr(item, "source", "") or "").casefold().split())
        day = str(getattr(item, "published_at", "") or "")[:10]
        if not publisher or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        stems = sorted(_headline_stems(str(getattr(item, "title", "") or "")))
        for trio in combinations(stems, 3):
            keys.add(f"story-publisher-day:{publisher}|{day}|" + "|".join(trio))
    return keys


class JsonIntelligenceDeliveryHistory:
    """Durable event-ID and conservative cross-ID duplicate history."""

    def __init__(self, path: str | Path = "state/intelligence_delivery_history.json"):
        self.path = Path(path)

    def _load_records(self) -> list[dict]:
        try:
            content = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError) as exc:
            raise IntelligenceDeliveryHistoryError(
                f"Cannot read intelligence delivery history: {exc}"
            ) from exc
        try:
            value = json.loads(content)
        except json.JSONDecodeError as exc:
            raise IntelligenceDeliveryHistoryError(
                f"Intelligence delivery history contains malformed JSON: {exc}"
            ) from exc
        if not isinstance(value, dict) or value.get("schema_version") not in {1, SCHEMA_VERSION} or not isinstance(value.get("items"), list):
            raise IntelligenceDeliveryHistoryError(
                "Intelligence delivery history has an unsupported shape or schema"
            )
        allowed_top = {"schema_version", "items"}
        if value.get("schema_version") == SCHEMA_VERSION:
            allowed_top.add("event_signatures")
            if not isinstance(value.get("event_signatures", []), list):
                raise IntelligenceDeliveryHistoryError("event_signatures must be a list")
        if set(value) != allowed_top:
            raise IntelligenceDeliveryHistoryError("Intelligence delivery history has an unexpected shape")
        records: list[dict] = []
        try:
            for item in value["items"]:
                if not isinstance(item, dict) or set(item) != {"event_id", "posted_at"}:
                    raise ValueError("history item has an unexpected shape")
                event_id = item["event_id"]
                if not isinstance(event_id, str) or not event_id.strip():
                    raise ValueError("event_id must be a non-empty string")
                records.append({"event_id": event_id, "posted_at": _stamp(_parse_stamp(item["posted_at"]))})
            signatures = value.get("event_signatures", [])
            for item in signatures:
                if not isinstance(item, dict) or set(item) != {"fingerprint", "posted_at"}:
                    raise ValueError("event signature has an unexpected shape")
                fingerprint = item["fingerprint"]
                if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
                    raise ValueError("event signature fingerprint is invalid")
                records.append({"fingerprint": fingerprint, "posted_at": _stamp(_parse_stamp(item["posted_at"]))})
        except (TypeError, ValueError) as exc:
            raise IntelligenceDeliveryHistoryError(
                f"Intelligence delivery history contains an invalid item: {exc}"
            ) from exc
        return records

    def load(self, *, now: datetime | None = None) -> set[str]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = current.astimezone(timezone.utc) - timedelta(days=RETENTION_DAYS)
        return {
            item["event_id"] for item in self._load_records()
            if "event_id" in item and _parse_stamp(item["posted_at"]) >= cutoff
        }

    def recent_event_ids(self, *, hours: float = 48, now: datetime | None = None) -> set[str]:
        """Event IDs posted within the last `hours`."""
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = current.astimezone(timezone.utc) - timedelta(hours=hours)
        return {
            item["event_id"] for item in self._load_records()
            if "event_id" in item and _parse_stamp(item["posted_at"]) >= cutoff
        }

    def has_duplicate_event(self, event: object, *, now: datetime | None = None) -> bool:
        signatures = event_signature_keys(event)
        if not signatures:
            return False
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = current.astimezone(timezone.utc) - timedelta(hours=SIGNATURE_RETENTION_HOURS)
        known = {
            item["fingerprint"] for item in self._load_records()
            if "fingerprint" in item and _parse_stamp(item["posted_at"]) >= cutoff
        }
        return bool(signatures & known)

    def record(self, event_ids: set[str], *, posted_at: datetime | None = None) -> None:
        self._write(event_ids, set(), posted_at=posted_at)

    def record_events(self, events: list[object], *, posted_at: datetime | None = None) -> None:
        event_ids = set()
        fingerprints: set[str] = set()
        for event in events:
            event_id = getattr(event, "event_id", None)
            if isinstance(event_id, str) and event_id.strip():
                event_ids.add(event_id)
            fingerprints.update(event_signature_keys(event))
        self._write(event_ids, fingerprints, posted_at=posted_at)

    def _write(self, event_ids: set[str], fingerprints: set[str], *, posted_at: datetime | None) -> None:
        if not event_ids and not fingerprints:
            return
        now = posted_at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        cutoff = now - timedelta(days=RETENTION_DAYS)
        signature_cutoff = now - timedelta(hours=SIGNATURE_RETENTION_HOURS)
        records = self._load_records()
        current_ids = {
            item["event_id"]: item for item in records
            if "event_id" in item and _parse_stamp(item["posted_at"]) >= cutoff
        }
        current_signatures = {
            item["fingerprint"]: item for item in records
            if "fingerprint" in item and _parse_stamp(item["posted_at"]) >= signature_cutoff
        }
        for event_id in event_ids:
            if not isinstance(event_id, str) or not event_id.strip():
                raise IntelligenceDeliveryHistoryError("event_id must be a non-empty string")
            current_ids.setdefault(event_id, {"event_id": event_id, "posted_at": _stamp(now)})
        for fingerprint in fingerprints:
            current_signatures.setdefault(fingerprint, {"fingerprint": fingerprint, "posted_at": _stamp(now)})
        ordered_ids = sorted(current_ids.values(), key=lambda item: (item["posted_at"], item["event_id"]))[-MAX_HISTORY_ENTRIES:]
        ordered_signatures = sorted(current_signatures.values(), key=lambda item: (item["posted_at"], item["fingerprint"]))[-MAX_SIGNATURE_ENTRIES:]
        payload = {"schema_version": SCHEMA_VERSION, "items": ordered_ids, "event_signatures": ordered_signatures}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError as exc:
            raise IntelligenceDeliveryHistoryError(
                f"Cannot save intelligence delivery history: {exc}"
            ) from exc
