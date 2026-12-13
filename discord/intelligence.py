from __future__ import annotations

import re

from intelligence.events import IntelligenceEvent
from discord.titles import display_headline

MAX_INTELLIGENCE_MESSAGE_LENGTH = 2_000
MAX_CLAIMS = 4
MAX_EVIDENCE = 4
MAX_CONFLICTS = 3
MAX_UNCERTAINTIES = 3
MAX_SIGNIFICANCE_LENGTH = 700
MAX_NEXT_MOVES = 3


_EVENT_ID_REF = re.compile(r"\s*[\(\[]?\b(?:see\s+)?evt-[0-9a-f]{8,}\b[\)\]]?", re.IGNORECASE)


def _clean(value: str, limit: int) -> str:
    # The model sometimes cites stored event IDs ("(evt-aa93...)"); readers can't use them.
    text = " ".join(_EVENT_ID_REF.sub("", str(value)).split())
    text = re.sub(r"\s+([,.;:)])", r"\1", text)
    for character in ("\\", "*", "_", "~", "`", "|", ">"):
        text = text.replace(character, "\\" + character)
    text = text.replace("@", "@\u200b")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _clean_sentences(value: str, limit: int) -> str:
    """Escape like _clean, but end on a full sentence (or word) when shortening."""
    escaped = _clean(value, 10**6)
    if len(escaped) <= limit:
        return escaped
    cut = escaped[: limit - 1]
    sentence_end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if sentence_end >= limit * 0.5:
        return cut[: sentence_end + 1]
    word_end = cut.rfind(" ")
    return (cut[:word_end] if word_end > 0 else cut).rstrip(",;:") + "…"


def _strip_tracking(url: str) -> str:
    """Drop utm_* and similar tracking parameters from links shown in Discord."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    if not parts.query:
        return url
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.casefold().startswith(("utm_", "mc_", "fbclid", "gclid", "ref_src"))]
    return urlunsplit(parts._replace(query=urlencode(kept)))


def _comparable(value: str) -> str:
    return "".join(ch for ch in str(value).casefold() if ch.isalnum())


def _sources(event: IntelligenceEvent) -> list[str]:
    values = {
        evidence.source.strip()
        for evidence in event.evidence
        if evidence.source.strip()
    }
    return sorted(values, key=str.casefold)


def format_intelligence_event(
    event: IntelligenceEvent,
    *,
    status: str = "reported",
    superseded_by: list[str] | None = None,
) -> str:
    """Render an intelligence event for Discord without adding interpretation."""
    significance = event.significance
    if isinstance(significance, list):
        significance = " ".join(
            " ".join(value.split()) for value in significance
            if isinstance(value, str) and value.strip()
        )
    if not isinstance(significance, str):
        significance = ""

    # Build every section, then fit them into Discord's 2,000-character limit by
    # priority. Required parts (headline, summary, sources with links) always fit; the
    # analysis is trimmed at a sentence boundary instead of being chopped mid-word.
    sections: dict[str, list[str]] = {}
    kind = _clean(event.event_type.replace('_', ' ').title(), 70)
    headline = next((_clean(display_headline(e.title, e.source), 150) for e in event.evidence
                     if str(e.title or "").strip()), "")
    # Name the story on the analysis itself so it pairs with its headline post even
    # when several posts land together.
    sections["header"] = [f"**{kind}:** {headline}" if headline else f"**{kind}**"]
    sections["summary"] = [_clean(event.summary, 420)]
    significance_label = (
        "Strategic read-through" if event.event_type == "partnership" else "Why it matters"
    )
    if status.strip().casefold() != "reported":
        sections["status"] = [f"**Status:** {_clean(status, 32)}"]
    if superseded_by:
        sections["updated_by"] = ["**Updated by:** " + _clean(", ".join(superseded_by[:3]), 140)]

    source_lines: list[str] = []
    if event.evidence:
        source_lines.append("**Sources:**")
        for evidence in event.evidence[:MAX_EVIDENCE]:
            label = _clean(display_headline(evidence.title, evidence.source), 90) or _clean(evidence.source, 80)
            quality = str(evidence.source_quality or "").strip().casefold()
            source_kind = {"primary": "Primary source", "secondary": "Independent reporting"}.get(quality, "Source")
            published = str(evidence.published_at or "").strip()[:10]
            metadata = f"{source_kind} · {label}" + (f" · {published}" if published else "")
            source_lines.append(f"• {metadata}")
            url = _strip_tracking(str(evidence.url or "").strip())
            if url.startswith("https://") and not any(char.isspace() for char in url):
                source_lines.append(f"  {url}")
    sections["sources"] = source_lines

    def size(parts: dict[str, list[str]]) -> int:
        return len("\n".join(line for block in parts.values() for line in block))

    def remaining() -> int:
        return MAX_INTELLIGENCE_MESSAGE_LENGTH - size(sections) - 1  # newline joining the next block

    # If even the required parts overflow (many long URLs), drop extra sources first.
    while size(sections) > MAX_INTELLIGENCE_MESSAGE_LENGTH and len(sections["sources"]) > 3:
        sections["sources"] = sections["sources"][:-2]

    def add_prose(key: str, label: str, text: str, cap: int, floor: int = 160) -> None:
        text = " ".join(str(text).split())
        if not text:
            return
        prefix = f"**{label}:** "
        room = min(cap, remaining() - len(prefix))
        if room < min(floor, len(text)):
            return
        sections[key] = [prefix + _clean_sentences(text, room)]

    if event.storyline.strip() and event.storyline_recap.strip():
        line = (f"**Storyline:** {_clean(event.storyline, 80)}: "
                f"{_clean_sentences(event.storyline_recap, 300)}")
        if len(line) <= remaining():
            sections["storyline"] = [line]
    if event.forecast_resolutions:
        scored = [f"• {_clean_sentences(line, 260)}" for line in event.forecast_resolutions[:2]]
        block = ["**Scorecard:**", *scored]
        if sum(len(line) + 1 for line in block) <= remaining():
            sections["scorecard"] = block
    add_prose("significance", significance_label, significance, MAX_SIGNIFICANCE_LENGTH)
    add_prose("xrp", "XRP angle", event.xrp_angle, 420, floor=120)

    if event.next_moves:
        header = "**Next probable moves (analyst forecast, not fact):**"
        moves: list[str] = []
        used = 0  # header + lines already accepted (each with its joining newline)
        for move in event.next_moves[:MAX_NEXT_MOVES]:
            line = f"• {_clean_sentences(move, 360)}"
            needed = len(line) + 1 + (0 if moves else len(header) + 1)
            if needed > remaining() - used:
                break
            moves.append(line)
            used += needed
        if moves:
            sections["moves"] = [header, *moves]

    def add_list(key: str, header: str, values: list[str], limit: int, width: int) -> None:
        picked: list[str] = []
        used = 0
        for value in values[:limit]:
            line = f"• {value if value.startswith('*') else _clean(value, width)}"
            needed = len(line) + 1 + (0 if picked else len(header) + 1)
            if needed > remaining() - used:
                break
            picked.append(line)
            used += needed
        if picked:
            sections[key] = [header, *picked]

    summary_key = _comparable(event.summary)
    claim_values = []
    for claim in event.claims:
        if _comparable(claim.text) == summary_key:
            continue  # don't repeat the headline back as an "update"
        certainty_value = str(claim.certainty or "").strip().casefold()
        claim_text = _clean(claim.text, 240)
        claim_values.append(
            f"*{_clean(certainty_value, 20)}* — {claim_text}"
            if certainty_value and certainty_value != "unknown" else claim_text
        )
    add_list("claims", "**Grounded updates:**", claim_values, MAX_CLAIMS, 240)
    add_list("conflicts", "**Conflicting reports:**", list(event.conflicts), MAX_CONFLICTS, 220)
    add_list("unclear", "**Still unclear:**", list(event.uncertainties), MAX_UNCERTAINTIES, 220)

    if event.entities:
        entities = sorted({value.strip() for value in event.entities if value.strip()}, key=str.casefold)
        line = "**Key entities:** " + _clean(", ".join(entities[:6]), 180)
        if entities and len(line) <= remaining():
            sections["entities"] = [line]

    order = ("header", "summary", "storyline", "scorecard", "significance", "xrp", "moves", "status", "entities",
             "claims", "conflicts", "unclear", "sources", "updated_by")
    def render() -> str:
        return "\n".join(line for key in order for line in sections.get(key, []))

    message = render()
    # Safety net: a hard cut would land in the Sources block and break its links,
    # so shed whole low-priority sections first.
    for key in ("entities", "unclear", "conflicts", "claims", "storyline", "updated_by", "scorecard", "moves"):
        if len(message) <= MAX_INTELLIGENCE_MESSAGE_LENGTH:
            break
        sections.pop(key, None)
        message = render()
    return message[:MAX_INTELLIGENCE_MESSAGE_LENGTH]
