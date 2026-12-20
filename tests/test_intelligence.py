from intelligence.deduplication import deduplicate
from intelligence.configuration import (ConfigurationError, validate_thresholds,
                                        validate_word_groups)
from intelligence.entities import detect_entities
from intelligence.llm.enrichment import analyze_item
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from main import normalize_item
from models import NewsItem
from datetime import datetime, timezone
import re
import pytest


def test_entity_detection_uses_alias_boundaries_and_title_summary():
    item = NewsItem("Ripple announces RLUSD on XRP Ledger", "https://example.com/a",
                    "Example", summary="Ripple USD is available.")
    assert detect_entities(item) == ["XRP", "RLUSD", "Ripple"]
    false_positive = NewsItem("Xrpnation and Secured Network", "https://example.com/b", "Example")
    assert detect_entities(false_positive) == []


def test_source_quality_classification_is_authority_based():
    item = NewsItem("Official release", "https://example.com", "Agency", authority_tier=1)
    assert classify_source_quality(item) == "primary"
    item.authority_tier = 2
    assert classify_source_quality(item) == "high_signal"
    item.authority_tier = 3
    assert classify_source_quality(item) == "discovery"


def test_relevance_score_has_explainable_reasons():
    item = NewsItem("Ripple and XRP settlement update", "https://example.com/a", "Agency",
                    summary="RLUSD and Ripple Payments move forward.", authority_tier=1,
                    detected_entities=["XRP", "Ripple", "RLUSD"])
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score == 59
    assert reasons == [
        "high keyword(s) XRP, Ripple, RLUSD (+15)",
        "medium keyword(s) settlement, payments (+7)",
        "context keyword(s) Ripple Payments (+4)",
        "primary source authority for relevant topic (+20)",
        "3 detected entities alongside direct XRP/Ripple signal (+8)",
        "title keyword(s) XRP, Ripple, settlement (+5)",
    ]
    assert "source_quality:primary" in item.score_signals


def test_primary_regulatory_tokenization_action_can_clear_gate_without_direct_xrp_signal():
    item = NewsItem("SEC adopts tokenized securities pilot", "https://example.com/a", "SEC",
                    authority_tier=1, detected_entities=["SEC", "Tokenization"])
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score >= 30, f"official regulatory tokenization action should clear gate: {score}, {reasons}"
    assert "regulatory_tokenization_action" in item.relevance_categories
    assert "direct_xrp_xrpl" not in item.relevance_categories


def test_regulatory_action_requires_digital_asset_or_payment_context():
    broad = NewsItem("SEC announces new reporting rule for market infrastructure",
                     "https://example.com/b", "SEC", authority_tier=1,
                     detected_entities=["SEC"])
    relevant = NewsItem("SEC announces enforcement action involving crypto asset custody",
                        "https://example.com/r", "SEC", authority_tier=1,
                        detected_entities=["SEC"])
    classify_source_quality(broad)
    classify_source_quality(relevant)
    broad_score, _ = score_relevance(broad)
    relevant_score, reasons = score_relevance(relevant)
    assert broad_score == 0
    assert relevant_score > broad_score
    assert "relevant_regulatory_digital_asset_payments" in relevant.relevance_categories
    assert sum(int(match) for reason in reasons
               for match in re.findall(r"\(\+(\d+)\)", reason)) == relevant_score


@pytest.mark.parametrize(
    "title, entity",
    [
        ("OCC authorizes national banks to provide digital asset custody services", "OCC"),
        ("SEC withdraws proposed crypto custody guidance", "SEC"),
        ("CFTC grants relief for digital asset derivatives reporting", "CFTC"),
        ("OCC clarifies rules for stablecoin reserve custody", "OCC"),
        ("SEC suspends digital asset custody rule", "SEC"),
        ("Treasury implements crypto sanctions framework", "Treasury"),
        ("OCC reinstates bank guidance for digital assets", "OCC"),
    ],
)
def test_regulatory_decision_verbs_surface_digital_asset_actions(title, entity):
    item = NewsItem(
        title, "https://example.com/regulatory-action", entity,
        authority_tier=1, detected_entities=[entity],
    )
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score >= 30, f"material regulatory digital-asset action should clear gate: {score}, {reasons}"
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories


@pytest.mark.parametrize(
    "title, entity",
    [
        ("SEC may vacate a digital asset custody requirement", "SEC"),
        ("OCC may permit digital asset custody services", "OCC"),
        ("CFTC could grant relief for digital asset derivatives", "CFTC"),
        ("SEC is withdrawing crypto custody requirements", "SEC"),
        ("OCC is clarifying stablecoin reserve custody requirements", "OCC"),
        ("Treasury may enact digital asset market-structure legislation", "Treasury"),
    ],
)
def test_base_and_gerund_regulatory_verbs_surface_material_actions(title, entity):
    item = NewsItem(
        title, "https://example.com/regulatory-verb-variant", entity,
        authority_tier=1, detected_entities=[entity],
    )
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score >= 30, f"regulatory action verb variant should clear gate: {score}, {reasons}"
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories


def test_regulatory_decision_verb_does_not_make_unrelated_action_relevant():
    item = NewsItem(
        "OCC authorizes banks to expand small-business lending",
        "https://example.com/unrelated", "OCC",
        authority_tier=1, detected_entities=["OCC"],
    )
    classify_source_quality(item)
    score, _ = score_relevance(item)
    assert score == 0
    assert "relevant_regulatory_digital_asset_payments" not in item.relevance_categories

def test_ripple_payment_network_signal_is_distinguished():
    item = NewsItem("Ripple Payments expands cross-border settlement",
                    "https://example.com/p", "Ripple", detected_entities=["Ripple", "Payments"])
    score, _ = score_relevance(item)
    assert score > 0
    assert "ripple_payments_network" in item.relevance_categories


def test_syndicated_headline_is_not_independent_confirmation():
    first = NewsItem("Ripple announces major XRP Ledger payment settlement launch",
                     "https://one.example/story", "One", source_id="one")
    copy = NewsItem("Ripple announces major XRP Ledger payment settlement launch",
                    "https://two.example/story", "Two", source_id="two")
    fresh, seen = deduplicate([first, copy])
    assert fresh == [first]
    assert first.duplicate_sources == ["two"]
    assert first.duplicate_urls == ["https://two.example/story"]
    assert first.event_fingerprint in seen


def test_normalized_copy_dedupes_against_saved_event_state():
    item = NewsItem("Ripple announces major XRP Ledger payment settlement launch",
                    "https://another.example/story", "Another")
    fresh, _ = deduplicate([item], {item.event_fingerprint})
    assert fresh == []


def test_near_headline_deduplication_preserves_provenance_within_event_day():
    stamp = datetime(2026, 9, 23, 12, tzinfo=timezone.utc)
    first = NewsItem("Ripple announces major XRP Ledger payment settlement launch",
                     "https://one.example/story", "One", source_id="one", published_at=stamp)
    copy = NewsItem("Ripple announces major XRP Ledger payment settlement launched",
                    "https://two.example/story", "Two", source_id="two", published_at=stamp)
    fresh, _ = deduplicate([first, copy])
    assert fresh == [first]
    assert first.duplicate_sources == ["two"]


def test_recurring_exact_headline_on_another_day_is_a_new_event():
    title = "Ripple announces major XRP Ledger payment settlement launch"
    first = NewsItem(title, "https://one.example/day1", "One",
                     published_at=datetime(2026, 9, 22, 12, tzinfo=timezone.utc))
    second = NewsItem(title, "https://two.example/day2", "Two",
                      published_at=datetime(2026, 9, 23, 12, tzinfo=timezone.utc))
    fresh, _ = deduplicate([first, second])
    assert fresh == [first, second]


def test_missing_required_config_field_has_clear_error(tmp_path):
    config = tmp_path / "keywords.json"
    config.write_text('{"high": [], "medium": []}', encoding="utf-8")
    item = NewsItem("Ordinary news", "https://example.com", "Example")
    with pytest.raises(ConfigurationError, match="missing required fields: context"):
        score_relevance(item, keywords_path=config)


def test_entity_and_threshold_validation_report_required_fields(tmp_path):
    with pytest.raises(ConfigurationError, match="entities configuration missing required fields: finance"):
        validate_word_groups({"assets": {"XRP": ["XRP"]}, "companies": {"Ripple": ["Ripple"]},
                              "regulators": {"SEC": ["SEC"]}, "government": {"Treasury": ["Treasury"]}},
                             ("assets", "companies", "regulators", "government", "finance"), "entities")
    with pytest.raises(ConfigurationError, match="thresholds.weights missing required fields"):
        validate_thresholds({"publish_score": 35, "weights": {"high_keyword": 15}})



def test_normalization_removes_source_name_suffix():
    item = NewsItem("Ripple files update — U.S. Securities and Exchange Commission",
                    "https://example.com/a", "U.S. Securities and Exchange Commission")
    normalize_item(item)
    assert item.title == "Ripple files update"


def test_intelligence_publish_gate_defaults_off(monkeypatch):
    from intelligence.configuration import load_intelligence_config
    monkeypatch.delenv("INTELLIGENCE_ENABLED", raising=False)
    monkeypatch.delenv("INTELLIGENCE_PUBLISH", raising=False)
    config = load_intelligence_config()
    assert config.enabled is False
    assert config.publish_enabled is False


def test_intelligence_publish_gate_is_independent(monkeypatch):
    from intelligence.configuration import load_intelligence_config
    monkeypatch.setenv("INTELLIGENCE_ENABLED", "true")
    monkeypatch.setenv("INTELLIGENCE_PUBLISH", "false")
    config = load_intelligence_config()
    assert config.enabled is True
    assert config.publish_enabled is False


def test_event_metadata_grounding_rejects_unsupported_xrp_reference():
    from intelligence.llm.base import LLMError, LLMResponse
    source = NewsItem(
        title="Bank announces tokenization partnership",
        url="https://example.test/tokenization",
        source="Example",
        source_id="example",
        summary="The bank announced a tokenization partnership for institutional settlement.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"partnership","event_summary":"The bank will use XRP for settlement",'
                '"significance":"This directly expands XRP utility.",'
                '"entities":["XRP"],'
                '"claims":[{"text":"The bank announced a tokenization partnership.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    with pytest.raises(LLMError, match="unsupported xrp reference"):
        analyze_item(source, Provider())


def test_event_metadata_grounding_accepts_xrpl_alias_from_xrp_ledger():
    from intelligence.llm.base import LLMResponse
    source = NewsItem(
        title="Ripple expands payments on XRP Ledger",
        url="https://example.test/xrpl",
        source="Example",
        source_id="example",
        summary="Ripple announced expanded payments on the XRP Ledger.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"partnership","event_summary":"Ripple expands payments on XRPL",'
                '"significance":"The move expands XRPL payment utility.",'
                '"entities":["Ripple","XRPL"],'
                '"claims":[{"text":"Ripple announced expanded payments on the XRP Ledger.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    assert analyze_item(source, Provider()).entities == ["Ripple", "XRPL"]


def test_institutional_rollout_verbs_surface_tokenized_deposit_developments():
    item = NewsItem(
        "J.P. Morgan rolls out tokenized deposit platform",
        "https://example.com/a",
        "J.P. Morgan",
        summary="The bank deploys a new tokenized deposit service.",
        authority_tier=1,
        detected_entities=["J.P. Morgan"],
    )
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score >= 30, f"concrete institutional tokenized-deposit rollout should clear gate: {score}, {reasons}"
    assert "institutional_tokenization_action" in item.relevance_categories

    unrelated = NewsItem(
        "J.P. Morgan unveils employee wellness program",
        "https://example.com/b",
        "J.P. Morgan",
        authority_tier=1,
        detected_entities=["J.P. Morgan"],
    )
    classify_source_quality(unrelated)
    unrelated_score, _ = score_relevance(unrelated)
    assert unrelated_score == 0
    assert "institutional_tokenization_action" not in unrelated.relevance_categories


def test_tether_investigative_payment_headline_clears_gate_without_xrp():
    item = NewsItem(
        "Sen. Blumenthal seeks answers from Tether over payments to firm founded by ex-White House crypto adviser",
        "https://example.com/tether-inquiry",
        "The Block",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert "Tether" in item.detected_entities
    assert "crypto_ecosystem_action" in item.relevance_categories
    assert score >= 30, f"material crypto oversight investigation should clear gate: {score}, {reasons}"
    assert "direct_xrp_xrpl" not in item.relevance_categories


def test_non_xrp_protocol_upgrade_surfaces_as_crypto_ecosystem_action():
    item = NewsItem(
        "Ethereum announces blockchain protocol upgrade",
        "https://example.com/ethereum-upgrade",
        "Example Crypto News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert "Ethereum" in item.detected_entities
    assert "crypto_ecosystem_action" in item.relevance_categories
    assert score >= 30, f"concrete non-XRP protocol development should clear gate: {score}, {reasons}"



def test_material_exchange_security_incident_clears_gate_without_xrp():
    item = NewsItem(
        "CoinDCX denies hack, blames broken clean up job for $16 million outflow",
        "https://example.com/coindcx-security-incident",
        "CoinDesk",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert "CoinDCX" in item.detected_entities
    assert "crypto_ecosystem_action" in item.relevance_categories
    assert score >= 30, f"material crypto exchange security incident should clear gate: {score}, {reasons}"
    assert "direct_xrp_xrpl" not in item.relevance_categories


def test_crypto_exchange_name_and_unrelated_denial_do_not_clear_gate():
    item = NewsItem(
        "CoinDCX denies rumors about an office relocation",
        "https://example.com/coindcx-office",
        "Example News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)
    assert "CoinDCX" in item.detected_entities
    assert "crypto_ecosystem_action" not in item.relevance_categories
    assert score < 30


def test_crypto_entity_alone_does_not_make_unrelated_corporate_news_relevant():
    item = NewsItem(
        "Tether announces employee wellness program",
        "https://example.com/tether-wellness",
        "Example News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)
    assert "Tether" in item.detected_entities
    assert "crypto_ecosystem_action" not in item.relevance_categories
    assert score == 0


def test_generic_crypto_commentary_without_concrete_action_does_not_clear_gate():
    item = NewsItem(
        "Bitcoin and Ethereum remain topics of market commentary",
        "https://example.com/crypto-commentary",
        "Example News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)
    assert "crypto_ecosystem_action" not in item.relevance_categories
    assert score < 30


def test_crypto_market_commentary_is_not_mislabeled_as_concrete_ecosystem_action():
    item = NewsItem(
        "Circle defends USDC economics as stablecoin rivals court its partners with bigger cut",
        "https://example.com/circle-market-commentary",
        "Example Crypto News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score_relevance(item)
    assert "Circle" in item.detected_entities
    assert "crypto_ecosystem_action" not in item.relevance_categories


def test_tokenized_equities_on_solananetwork_are_relevant_crypto_development():
    item = NewsItem(
        "Securitize shares slide 38% since it put Apple and Nvidia stock on Solana",
        "https://example.com/tokenized-equities-solana",
        "DL News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert "Solana" in item.detected_entities
    assert "crypto_ecosystem_action" in item.relevance_categories
    assert score >= 30, f"tokenized securities on a tracked network should clear gate: {score}, {reasons}"


def test_crypto_entity_stock_plan_without_onchain_context_is_not_relevant():
    item = NewsItem(
        "Ethereum announces employee stock options program",
        "https://example.com/employee-stock-options",
        "Example News",
        authority_tier=2,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)
    assert "Ethereum" in item.detected_entities
    assert "crypto_ecosystem_action" not in item.relevance_categories
    assert score < 30



def test_claim_anchor_tokenizer_keeps_b2b_as_one_identifier():
    from intelligence.llm.enrichment import _claim_anchor_tokens

    anchors = _claim_anchor_tokens("J.P. Morgan Payments delivers a full-suite B2B experience")

    assert "b2b" in anchors
    assert "2b" not in anchors


def test_b2b_claim_can_repair_title_evidence_without_weakening_grounding():
    from intelligence.llm.base import LLMResponse

    source = NewsItem(
        title="J.P. Morgan Payments delivers a full-suite B2B payment experience",
        url="https://example.test/jpm-b2b",
        source="J.P. Morgan",
        source_id="jpmorgan-payments-newsroom",
        summary="Clients can access a supplier payment experience across Virtual Card, Premium ACH, ACH and Check.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"announcement",'
                '"event_summary":"J.P. Morgan Payments delivers a full-suite B2B payment experience.",'
                '"significance":"The announcement describes a supplier payment capability.",'
                '"entities":["J.P. Morgan"],'
                '"claims":[{"text":"J.P. Morgan Payments delivers a full-suite B2B payment experience.",'
                '"certainty":"high","evidence":["source summary"]}]}',
                model="test-model",
            )

    analysis = analyze_item(source, Provider())

    assert analysis.claims[0].evidence == ["source summary", "source title"]


def test_analyze_item_retries_with_targeted_grounding_feedback():
    from intelligence.llm.base import LLMResponse

    source = NewsItem(
        title="Ripple announces an institutional payments partnership",
        url="https://example.test/ripple-partnership",
        source="Official Example",
        source_id="official-example",
        summary="Ripple announced an institutional payments partnership.",
        published_at=datetime.now(timezone.utc),
    )
    prompts = []

    class Provider:
        def __init__(self):
            self.responses = [
                '{"event_type":"partnership","event_summary":"Ripple announced a partnership.",'
                '"significance":"The source describes an institutional relationship.",'
                '"entities":["Ripple"],"claims":[]}',
                '{"event_type":"partnership","event_summary":"Ripple announced a partnership.",'
                '"significance":"The source describes an institutional relationship.",'
                '"entities":["Ripple"],"claims":[{"text":"Ripple announced a $5 billion partnership.",'
                '"certainty":"high","evidence":["source summary"]}]}',
                '{"event_type":"partnership","event_summary":"Ripple announced an institutional payments partnership.",'
                '"significance":"The relationship may expand institutional payment capabilities.",'
                '"entities":["Ripple"],"claims":[{"text":"Ripple announced an institutional payments partnership.",'
                '"certainty":"high","evidence":["source summary"]}]}',
            ]

        def generate(self, **kwargs):
            prompts.append(kwargs["user"])
            return LLMResponse(self.responses.pop(0), model="test-model")

    analysis = analyze_item(source, Provider())

    assert len(analysis.claims) == 1
    assert len(prompts) == 3
    assert "SINGLE-SOURCE OUTPUT CONTRACT" in prompts[0]
    assert "omitted the required reported-fact claims" in prompts[1]
    assert "unsupported evidence anchor" in prompts[2]
    assert "Do not relax the evidence rules" in prompts[2]


def test_claim_anchor_tokenizer_keeps_amendment_names_as_one_identifier():
    # Dec 2026: "fixCleanup3_5_0" was split so the "3" (after a letter) could never be found
    # in the source, and both XRPL amendment milestones were rejected and never posted.
    from intelligence.llm.enrichment import _claim_anchor_tokens, _contains_anchor

    claim = "XRP Ledger amendment fixCleanup3_5_0 voting support passes 65% of trusted validators."
    anchors = _claim_anchor_tokens(claim)

    assert "fixcleanup3_5_0" in anchors
    assert "3" not in anchors and "5" not in anchors
    assert "65%" in anchors
    source = ("On-ledger amendment voting for fixCleanup3_5_0: 25 of 35 trusted validators (71%) "
              "currently vote yes. Voting support passes 65% of trusted validators.")
    assert all(_contains_anchor(source, anchor) for anchor in anchors if anchor not in {"xrp", "ledger"})


def test_identifier_anchor_still_fails_when_the_source_names_another_amendment():
    from intelligence.llm.enrichment import _claim_anchor_tokens, _contains_anchor

    anchors = _claim_anchor_tokens("Validators back fixCleanup3_6_0 for activation.")
    assert "fixcleanup3_6_0" in anchors
    assert not _contains_anchor("Voting for fixCleanup3_5_0 continues.", "fixcleanup3_6_0")


def test_standalone_figures_are_still_anchors():
    from intelligence.llm.enrichment import _claim_anchor_tokens

    anchors = _claim_anchor_tokens("Ripple moved $450 million and 3 validators voted; ratio 2.5")
    assert {"$450", "3", "2.5"} <= anchors
