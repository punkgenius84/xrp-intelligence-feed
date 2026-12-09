from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


EVENT_TYPES = {
    "announcement", "partnership", "regulatory_action", "enforcement", "filing",
    "legislation", "policy_change", "product_launch", "institutional_adoption",
    "funding", "acquisition", "litigation", "executive_action", "other",
}


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    claim_type: str = "reported_fact"
    certainty: str = "unknown"
    evidence: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class IntelligenceAnalysis:
    event_type: str = "other"
    event_summary: str = ""
    significance: str = ""
    entities: list[str] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    # Forward-looking analyst output. Always labeled inference, never a reported fact.
    xrp_angle: str = ""
    next_moves: list[str] = field(default_factory=list)
    storyline: str = ""
    resolves: list[dict] = field(default_factory=list)
    source_url: str = ""
    model: str = ""


def _fit(text: str, max_length: int) -> str:
    """Shorten model text on a word boundary with an ellipsis instead of mid-word."""
    text = text.strip()
    if len(text) <= max_length:
        return text
    cut = text[: max_length - 1]
    space = cut.rfind(" ")
    if space >= max_length * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:|-") + "\u2026"


def _strings(value: Any, *, max_items: int = 12, max_length: int = 500) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value[:max_items]:
        if isinstance(item, str) and item.strip():
            result.append(_fit(item, max_length))
    return result


def _analysis_text(value: Any, field_name: str, *, max_length: int = 1000) -> str:
    """Normalize model prose without ever exposing Python container reprs."""
    if isinstance(value, str):
        return _fit(value, max_length)
    if isinstance(value, list):
        parts = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if len(parts) != len(value):
            raise ValueError(f"LLM {field_name} list must contain only non-empty strings")
        return _fit(" ".join(parts), max_length)
    if value is None:
        return ""
    raise ValueError(f"LLM {field_name} must be a string or a list of strings")


def _optional_text(value: Any, *, max_length: int) -> str:
    """Lenient: a malformed optional forecast field is dropped, never fatal."""
    if isinstance(value, str):
        return _fit(value, max_length)
    if isinstance(value, list):
        return _fit(" ".join(item.strip() for item in value if isinstance(item, str) and item.strip()), max_length)
    return ""


def _resolutions(value: Any) -> list[dict]:
    """Lenient: verdicts on earlier forecasts; malformed rows are dropped, never fatal."""
    rows = []
    for row in value if isinstance(value, list) else []:
        if isinstance(row, dict) and isinstance(row.get("forecast_id"), str):
            rows.append({
                "forecast_id": row["forecast_id"].strip()[:20],
                "outcome": str(row.get("outcome", "")).strip().casefold()[:12],
                "reason": " ".join(str(row.get("reason", "")).split())[:300],
            })
    return rows[:6]


def parse_analysis(raw: str, *, source_url: str, model: str = "", allowed_evidence: set[str] | None = None) -> IntelligenceAnalysis:
    """Parse and strictly bound LLM JSON. Unrecognized fields are ignored."""
    import json

    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("LLM output is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("LLM output must be a JSON object")

    event_type = value.get("event_type", "other")
    if event_type not in EVENT_TYPES:
        event_type = "other"
    claims: list[Claim] = []
    raw_claims = value.get("claims", [])
    if not isinstance(raw_claims, list) or not raw_claims:
        raise ValueError("LLM output must contain at least one grounded claim")
    for raw_claim in raw_claims[:12]:
        if not isinstance(raw_claim, dict):
            continue
        text = raw_claim.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        claim_type = raw_claim.get("claim_type", "reported_fact")
        certainty = raw_claim.get("certainty", "unknown")
        if not isinstance(claim_type, str):
            claim_type = "reported_fact"
        if not isinstance(certainty, str):
            certainty = "unknown"
        evidence = _strings(
            raw_claim.get("evidence"),
            max_items=4,
            max_length=300,
        )
        if not evidence:
            raise ValueError("LLM claim is missing an evidence reference")
        if allowed_evidence is not None:
            invalid = [reference for reference in evidence if reference not in allowed_evidence]
            if invalid:
                allowed = ", ".join(repr(label) for label in sorted(allowed_evidence))
                rejected = ", ".join(repr(label) for label in invalid)
                raise ValueError(
                    "LLM output contains unsupported evidence reference(s): "
                    f"{rejected}; allowed labels: {allowed}"
                )
        claims.append(Claim(
            text=text.strip()[:500],
            claim_type=claim_type.strip()[:80],
            certainty=certainty.strip()[:80],
            evidence=evidence,
        ))
    if not claims:
        raise ValueError("LLM output must contain at least one grounded claim")

    return IntelligenceAnalysis(
        event_type=event_type,
        event_summary=_analysis_text(value.get("event_summary", ""), "event_summary"),
        significance=_analysis_text(value.get("significance", ""), "significance"),
        entities=_strings(value.get("entities"), max_items=20, max_length=120),
        claims=claims,
        conflicts=_strings(value.get("conflicts"), max_items=12, max_length=500),
        uncertainties=_strings(value.get("uncertainties"), max_items=12, max_length=400),
        xrp_angle=_optional_text(value.get("xrp_angle"), max_length=600),
        next_moves=_strings(value.get("next_moves"), max_items=4, max_length=300),
        storyline=_optional_text(value.get("storyline"), max_length=80),
        resolves=_resolutions(value.get("resolves")),
        source_url=source_url,
        model=model,
    )
