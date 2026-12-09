"""Regressions from the 2026-12-09 feed review: chopped source links, leaked event IDs,
mid-word cuts, cross-outlet repeats, routine noise."""

from datetime import datetime, timezone
from types import SimpleNamespace

from discord.intelligence import MAX_INTELLIGENCE_MESSAGE_LENGTH, format_intelligence_event
from intelligence.events import IntelligenceEvent
from intelligence.evidence import Evidence
from intelligence.llm.schemas import Claim
from intelligence.llm.schemas import _fit
from intelligence.story_similarity import StoryMatcher


def _event(event_id, summary, title, *, event_type="regulatory_action", when="2026-12-08T12:00:00+00:00",
           url=None, **extra):
    return IntelligenceEvent(
        event_id=event_id,
        event_type=event_type,
        summary=summary,
        significance=extra.pop("significance", ""),
        entities=extra.pop("entities", []),
        claims=extra.pop("claims", []),
        evidence=[Evidence(source_id="outlet", source="Outlet", title=title,
                           url=url or f"https://example.com/{event_id}",
                           published_at=when, source_quality="secondary")],
        **extra,
    )


def _dict(event):
    return {"event_id": event.event_id, "event_type": event.event_type, "summary": event.summary,
            "evidence": [{"title": e.title, "url": e.url, "published_at": e.published_at}
                         for e in event.evidence]}


def test_long_post_never_chops_the_source_link():
    url = "https://cryptoslate.com/one-crypto-wallet-pulled-nearly-1-billion-out-of-aave-and-its-destination-offers-a-clue-why/"
    moves = [f"Possible: Aave governance proposes adjustment number {n} to USDC interest rate curves "
             "or reserve parameters to stem further liquidity drain | Confirms if: a formal governance "
             "proposal on Ethereum USDC pool parameters is submitted | Kills it if: risk managers keep "
             "existing rate formulas unchanged" for n in range(3)]
    event = _event("evt-aave", "A single crypto wallet withdrew nearly $1 billion from Aave. " * 3,
                   "One crypto wallet pulled nearly $1 billion out of Aave", url=url,
                   significance="Whale redemptions narrow borrowing capacity and spike utilization. " * 9,
                   xrp_angle="No direct XRP/Ripple angle.", next_moves=moves,
                   claims=[Claim(text=f"Claim number {n} about the Aave withdrawal and Sky's weekly intake.",
                                 certainty="high") for n in range(4)],
                   entities=["Aave", "Ethereum", "Sky", "USDC"])
    message = format_intelligence_event(event)
    assert len(message) <= MAX_INTELLIGENCE_MESSAGE_LENGTH
    assert message.rstrip().endswith(url)


def test_internal_event_ids_are_stripped_from_posts():
    event = _event("evt-cftc", "CFTC Chair Michael Selig announced plans to finalize crypto rules.",
                   "CFTC Chair Selig signals more crypto regulation ahead",
                   significance="This follows the de-risking seen in late 2026 (evt-aa93a89b7e2ec3984889fc4f).",
                   xrp_angle="The CFTC oversees XRP futures on CME (evt-aa93a89b7e2ec3984889fc4f), so rules matter.")
    message = format_intelligence_event(event)
    assert "evt-aa93" not in message
    assert "late 2026." in message and "on CME, so rules matter." in message


def test_analysis_post_names_its_story():
    event = _event("evt-dbs", "DBS launched the Physical Gold Token.",
                   "DBS launches tokenized physical gold from as little as 1 gram", event_type="product_launch")
    first_line = format_intelligence_event(event).splitlines()[0]
    assert first_line == "**Product Launch:** DBS launches tokenized physical gold from as little as 1 gram"


def test_model_text_is_trimmed_on_a_word_boundary():
    move = ("Possible: Solana validator operators reallocate infrastructure away from Latitude.sh hosting | "
            "Confirms if: telemetry shows fewer validators on Latitude.sh | Kills it if: Megaport completes an "
            "independent forensic audit confirming full containment with zero losses")
    clipped = _fit(move, 230)
    assert clipped.endswith("…") and len(clipped) <= 230
    assert not clipped[:-1].endswith(" ze") and clipped[:-1].split()[-1].isalpha()
    assert _fit("short text", 230) == "short text"


def test_same_story_from_other_outlets_is_matched_but_follow_ups_are_not():
    posted = _event("evt-sec-1", "The SEC proposed amendments to broker-dealer financial responsibility rules, "
                    "adding net-capital and customer-protection requirements for tokenized securities and "
                    "non-security crypto assets.",
                    "SEC Proposes Amendments to Broker-Dealer Financial Responsibility Requirements for Crypto Assets")
    repeat = _event("evt-sec-2", "The US SEC proposed changes to broker-dealer rules for crypto assets.",
                    "US SEC proposes changes to broker-dealer rules for crypto assets - Reuters",
                    when="2026-12-08T18:00:00+00:00")
    payward_a = _event("evt-pay-1", "Payward, the parent company of Kraken, received conditional approval from "
                       "the Office of the Comptroller of the Currency to charter Payward National Trust Company.",
                       "Kraken Parent Payward Secures Conditional Nod to Launch National Trust Bank")
    payward_b = _event("evt-pay-2", "Payward, the parent company of Kraken, received conditional approval from "
                       "the OCC to charter a digital assets-focused national trust bank.",
                       "Payward secure conditional approval for national trust bank charter",
                       when="2026-12-09T08:00:00+00:00")
    other = _event("evt-cftc", "CFTC Chair Michael Selig announced plans to finalize existing crypto "
                   "regulations and protect software developers.",
                   "CFTC Chair Selig signals more crypto regulation ahead")
    later = _event("evt-pay-late", payward_b.summary,
                   "Payward secure conditional approval for national trust bank charter",
                   when="2026-12-20T08:00:00+00:00")
    corpus = [_dict(e) for e in (posted, repeat, payward_a, payward_b, other, later)]
    matcher = StoryMatcher(corpus)
    matcher.add_posted(_dict(posted))
    matcher.add_posted(_dict(payward_a))
    assert matcher.match(repeat) is not None
    assert matcher.match(payward_b) is not None
    assert matcher.match(other) is None
    assert matcher.match(later) is None  # outside the 48-hour window: a new development


def test_event_without_links_never_shadows_a_valid_report():
    broken = _event("evt-broken", "Payward, the parent company of Kraken, received conditional approval "
                    "from the OCC to charter a national trust bank.", "Payward charter")
    broken.evidence = []
    valid = _event("evt-valid", broken.summary, "Payward secure conditional approval for national trust bank charter")
    matcher = StoryMatcher([_dict(valid)])
    matcher.add_posted(broken)
    assert matcher.match(valid) is None


def test_routine_reads_without_xrp_angle_are_skipped(tmp_path, monkeypatch):
    import main
    from storage.intelligence_delivery_history import JsonIntelligenceDeliveryHistory
    from storage.intelligence_outbox import JsonIntelligenceOutboxState
    from storage.intelligence_quarantine import JsonIntelligenceQuarantineState

    monkeypatch.setattr(main, "JsonIntelligenceDeliveryHistory",
                        lambda: JsonIntelligenceDeliveryHistory(tmp_path / "history.json"))
    routine = _event("evt-etf", "The Block updated a market data page tracking daily spot Bitcoin ETF assets.",
                     "Spot Bitcoin ETF Assets Data", event_type="other",
                     significance="Routine: an ongoing data tracker with no new totals.",
                     xrp_angle="No direct XRP/Ripple angle.",
                     when=datetime.now(timezone.utc).isoformat())
    routine_xrp = _event("evt-jmwh", "CryptoSlate analyzed JMWH token transfers on the XRP Ledger.",
                         "An electricity token logged $2.3 billion across 91 transfers", event_type="announcement",
                         significance="Routine: on-chain transfer volumes for an XRPL token.",
                         xrp_angle="Examines XRP Ledger fee burning for JMWH movements.",
                         when=datetime.now(timezone.utc).isoformat())
    store = JsonIntelligenceOutboxState(tmp_path / "intelligence_outbox.json")
    store.enqueue([routine, routine_xrp])
    sent = []

    class FakeWebhook:
        def __init__(self, url):
            pass

        def send(self, message):
            sent.append(message)

    monkeypatch.setattr(main, "DiscordWebhook", FakeWebhook)
    settings = SimpleNamespace(dry_run=False, webhook_url="https://discord.com/api/webhooks/t/x", max_posts=5)
    assert main.publish_intelligence_events(
        [], settings, publish_enabled=True, outbox_store=store, story_events={},
        quarantine_store=JsonIntelligenceQuarantineState(tmp_path / "quarantine.json")) == 1
    assert len(sent) == 1 and "JMWH" in sent[0]
    assert store.load() == []


def test_fednow_rail_changes_clear_the_publish_threshold_but_fed_speeches_do_not():
    """Missed live: the Dec 1 Reg J rule scored 32 only via 'payments'; FRFS's Dec 4
    cross-border release and the Federal Register notice scored 0."""
    from models import NewsItem
    from intelligence.entities import detect_entities
    from intelligence.relevance import score_relevance

    def score(title, summary):
        item = NewsItem(title=title, url="https://www.frbservices.org/x", source="Official",
                        published_at=datetime(2026, 12, 4, tzinfo=timezone.utc), summary=summary,
                        source_id="s", authority_tier=1, category="central_bank", source_quality="primary")
        detect_entities(item)
        return score_relevance(item)[0]

    assert score("FedNow® Service enables cross border transaction capabilities",
                 "Federal Reserve Financial Services (operator of the FedNow and Fedwire payment services) "
                 "press release, 2026-12-04: FedNow® Service enables cross border transaction capabilities") >= 30
    assert score("Collection of Checks and Other Items by Federal Reserve Banks and Funds Transfers Through the "
                 "Fedwire Funds Service and the FedNow Service; Regulation J",
                 "Federal Register RULE from the Federal Reserve System. The Board is publishing final amendments "
                 "to subpart C of Regulation J.") >= 30
    assert score("Fed governor speech on labor markets and inflation outlook",
                 "Remarks on the economic outlook and monetary policy.") < 30


def test_market_structure_bill_catalysts_outrank_commentary():
    """A cloture filing or deal on CLARITY must clear the bar comfortably, not at 32."""
    from models import NewsItem
    from intelligence.entities import detect_entities
    from intelligence.relevance import score_relevance

    def score(title, summary):
        item = NewsItem(title=title, url="https://www.theblock.co/x", source="The Block",
                        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc), summary=summary,
                        source_id="theblock-rss", authority_tier=2, category="news", source_quality="secondary")
        detect_entities(item)
        return score_relevance(item)[0]

    catalysts = [
        ("Thune files cloture on CLARITY Act, setting up second Senate vote",
         "Senate Majority Leader John Thune filed cloture on the motion to proceed to H.R. 3633."),
        ("Senate Democrats and Republicans reach ethics deal on crypto market structure bill",
         "Negotiators reached a deal on ethics language for the CLARITY Act in the lame-duck session."),
        ("Senate votes to advance CLARITY Act in second cloture vote",
         "The Senate voted 61-38 to invoke cloture on the crypto market structure bill."),
        ("CLARITY Act dies as Congress adjourns", "The bill expired at the end of the 119th Congress."),
    ]
    for title, summary in catalysts:
        assert score(title, summary) >= 50, title
    commentary = score("TD Cowen says crypto slump puts no pressure on Congress to pass CLARITY Act",
                       "Analysts discussed the outlook for crypto legislation in Congress.")
    assert 30 <= commentary < 50
