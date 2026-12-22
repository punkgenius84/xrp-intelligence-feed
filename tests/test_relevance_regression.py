"""Regression fixtures for relevance scoring of high-value institutional events.

These cases protect the deterministic relevance gate from drifting toward either
generic finance noise or missing clearly Ripple/XRPL-related institutional news.
They do not authorize publishing or replace freshness/evidence checks.
"""
from datetime import datetime, timezone

import pytest

from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from models import NewsItem


STAMP = datetime(2026, 10, 15, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("title", "summary", "url"),
    [
        (
            "OCC Advances U.S. Digital Asset Leadership with Final Rule to Implement GENIUS Act",
            "The Office of the Comptroller of the Currency announced a final rule implementing the GENIUS Act. The rule establishes requirements for permitted payment stablecoin issuers and certain custody activities under OCC jurisdiction, and takes effect January 18, 2027.",
            "https://www.occ.gov/news-issuances/news-releases/2026/nr-occ-2026-92.html",
        ),
        (
            "DriveWealth and Ripple Partner to Bring Institutional Digital Asset Infrastructure to Global Investing",
            "The partnership includes RLUSD stablecoin settlement on the XRP Ledger, Ripple Payments for cross-border acceptance, digital-asset custody, and exploratory equity-financing work.",
            "https://ripple.com/ripple-press/drivewealth-and-ripple-partner-to-bring-institutional-digital-asset-infrastructure-to-global-investing/",
        ),
        (
            "Cross River Embeds Ripple USD Stablecoin on the XRP Ledger into its Core Banking Infrastructure",
            "Cross River announced an integration with Ripple to support RLUSD payments through its core banking platform and API, including real-time settlement and cross-border transactions.",
            "https://www.crossriver.com/newsroom/cross-river-embeds-ripple-usd-stablecoin-on-the-xrp-ledger-into-its-core-banking-infrastructure-expanding-faster-payment-capabilities-for-businesses",
        ),
        (
            "CSD BR and Ripple Use the XRP Ledger Blockchain to Expand Brazil's Financial Market Infrastructure",
            "The first phase uses XRPL to mirror tokenized investment-fund share ownership records. CSD BR's existing systems remain the official source of record for registration, deposit, and settlement.",
            "https://ripple.com/ripple-press/csdbr-and-ripple-use-the-xrpl-blockchain-to-expand-brazils-financial-market-infrastructure/",
        ),
        (
            "Standard Chartered launches RLUSD custody and joins planned collateral integration with Ripple and LMAX Group",
            "Standard Chartered's institutional custody support for RLUSD on XRPL is live. A separate collateral integration with Ripple and LMAX Group is planned.",
            "https://www.sc.com/en/press-release/standard-chartered-launches-rlusd-custody-and-joins-planned-collateral-integration-with-ripple-and-lmax-group/",
        ),
    ],
)
def test_primary_institutional_xrpl_developments_clear_relevance_gate(title, summary, url):
    item = NewsItem(
        title=title,
        summary=summary,
        url=url,
        source="Official announcement",
        source_id="relevance-regression",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert score >= 30, f"expected relevant event to clear gate; score={score}, reasons={reasons}"
    assert reasons
    assert item.relevance_categories
    assert set(item.relevance_categories) & {
        "direct_xrp_xrpl",
        "direct_ripple",
        "rlusd_stablecoin",
        "relevant_regulatory_digital_asset_payments",
    }


@pytest.mark.parametrize(
    ("title", "summary", "source"),
    [
        (
            "OCC Announces Enforcement Actions Against Former Bank Officers",
            "The Office of the Comptroller of the Currency announced enforcement actions involving former bank officers. The release focuses on individual misconduct and compliance obligations.",
            "Office of the Comptroller of the Currency",
        ),
        (
            "Justice Department Announces Charges in Money Laundering Case",
            "The Department of Justice announced charges against individuals accused of laundering proceeds through shell companies and bank accounts.",
            "U.S. Department of Justice",
        ),
        (
            "Treasury Announces New Financial Reporting Rule",
            "The Treasury Department announced a financial reporting rule for covered institutions, including compliance deadlines and reporting obligations.",
            "U.S. Treasury",
        ),
    ],
)
def test_generic_enforcement_or_incidental_context_does_not_clear_relevance_gate(title, summary, source):
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://example.test/official-announcement",
        source=source,
        source_id="relevance-negative-control",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert score < 30, f"generic/incidentally matched item unexpectedly cleared gate: {score}, {reasons}"


def test_observed_relevance_audit_scores_candidates_before_seen_filtering(capsys):
    import main

    direct = NewsItem(
        title="Ripple announces institutional payments integration",
        summary="Ripple announced a new payments integration for institutional customers.",
        url="https://example.test/ripple-payments",
        source="Official Ripple",
        source_id="ripple-press-center",
        authority_tier=1,
        published_at=STAMP,
    )
    generic = NewsItem(
        title="Regional bank updates office hours",
        summary="The bank announced changes to branch opening hours and customer service.",
        url="https://example.test/branch-hours",
        source="Regional bank",
        source_id="generic-bank",
        authority_tier=1,
        published_at=STAMP,
    )

    main._score_observed_relevance([direct, generic], publish_score=30)

    output = capsys.readouterr().out
    assert "observed=2" in output
    assert "score>=30=1" in output
    assert "Ripple announces institutional payments integration" in output
    assert "Relevance audit qualifying candidates by source" in output
    assert direct.relevance_score >= 30
    assert generic.relevance_score < 30


@pytest.mark.parametrize(
    ("title", "summary", "expected_entity"),
    [
        (
            "ECB Announces Stablecoin Settlement Framework",
            "The European Central Bank announced a new framework for stablecoin settlement and digital asset payments.",
            "ECB",
        ),
        (
            "Bank of Canada Proposes Digital Asset Payment Guidance",
            "The Bank of Canada proposed guidance for stablecoin issuers and digital asset payment services.",
            "Bank of Canada",
        ),
    ],
)
def test_central_bank_digital_asset_actions_clear_relevance_gate(title, summary, expected_entity):
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://example.test/central-bank-digital-assets",
        source="Official central bank announcement",
        source_id="central-bank-relevance-regression",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert expected_entity in item.detected_entities
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories
    assert score >= 30, f"expected central-bank digital-asset action to clear gate; score={score}, reasons={reasons}"


@pytest.mark.parametrize(
    ("title", "summary", "expected_entity", "expected_category"),
    [
        (
            "Visa Announces Tokenization Platform for Financial Institutions",
            "Visa announced a tokenization platform to support financial-market infrastructure.",
            "Visa",
            "institutional_tokenization_action",
        ),
        (
            "ECB Announces Stablecoins Framework for Digital Assets",
            "The European Central Bank announced guidance for stablecoins and digital assets.",
            "ECB",
            "relevant_regulatory_digital_asset_payments",
        ),
    ],
)
def test_official_tokenization_and_plural_asset_actions_clear_gate(
    title, summary, expected_entity, expected_category
):
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://example.test/official-digital-asset-action",
        source="Official announcement",
        source_id="official-digital-asset-regression",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert expected_entity in item.detected_entities
    assert expected_category in item.relevance_categories
    assert score >= 30, f"expected official digital-asset action to clear gate; score={score}, reasons={reasons}"


@pytest.mark.parametrize(
    ("title", "summary", "should_clear"),
    [
        (
            "SEC Form 8-K filing: Circle Internet Group, Inc.",
            "Circle Internet Group, Inc. filed SEC Form 8-K. Filing items: 1.01 Entry into a Material Definitive Agreement. Exhibit EX-99.1: Stablecoin settlement partnership announcement.",
            True,
        ),
        (
            "SEC Form 8-K filing: Circle Internet Group, Inc.",
            "Circle Internet Group, Inc. filed SEC Form 8-K. Filing items: Risk Factors. Exhibit EX-99.1: General corporate risk factors discussing stablecoin market volatility and liquidity conditions.",
            False,
        ),
    ],
)
def test_sec_filing_context_requires_a_concrete_digital_asset_action(title, summary, should_clear):
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://www.sec.gov/Archives/edgar/data/1876042/000187604226000246/0001876042-26-000246-index.htm",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-edgar-submissions",
        authority_tier=1,
        category="regulatory",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Circle" in item.detected_entities
    if should_clear:
        assert "institutional_digital_asset_payment" in item.relevance_categories
        assert score >= 30, f"actionable SEC filing context should clear gate: {score}, {reasons}"
    else:
        assert "institutional_digital_asset_payment" not in item.relevance_categories
        assert score < 30, f"generic risk-factor filing should stay below gate: {score}, {reasons}"


@pytest.mark.parametrize(
    ("title", "summary", "source", "source_id", "expected_entity", "expected_category"),
    [
        (
            "Federal Reserve announces modernization of its payment settlement network",
            "The Federal Reserve announced improvements to payment settlement infrastructure.",
            "Board of Governors of the Federal Reserve System",
            "federal-reserve-board-rss",
            "Federal Reserve",
            "relevant_regulatory_payment_action",
        ),
        (
            "U.S. Treasury launches a new cross-border payments platform",
            "The Treasury launched a new cross-border payments platform.",
            "U.S. Department of the Treasury",
            "treasury-press-releases",
            "Treasury",
            "government_payment_action",
        ),
    ],
)
def test_payment_only_public_sector_actions_do_not_claim_digital_asset_link(
    title, summary, source, source_id, expected_entity, expected_category
):
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://example.test/payment-modernization",
        source=source,
        source_id=source_id,
        source_quality="primary",
        authority_tier=1,
        category="government",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert expected_entity in item.detected_entities
    assert expected_category in item.relevance_categories
    assert "relevant_regulatory_digital_asset_payments" not in item.relevance_categories
    assert "government_digital_asset_action" not in item.relevance_categories
    assert score >= 30, f"important payment-system action should clear gate: {score}, {reasons}"


def test_swift_conventional_cross_border_payment_action_does_not_claim_digital_asset_link():
    item = NewsItem(
        title="Swift to launch AI-powered fraud defence for cross-border payments",
        summary="Swift is launching AI-powered fraud defence for cross-border payments.",
        url="https://news.google.com/rss/articles/example-swift-fraud-defence",
        source="Swift",
        source_id="swift-google-news-discovery",
        source_quality="primary",
        authority_tier=1,
        category="institutional",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Swift" in item.detected_entities
    assert "institutional_payment_action" in item.relevance_categories
    assert "institutional_digital_asset_payment" not in item.relevance_categories
    assert score >= 30, f"important payment-network action should clear gate: {score}, {reasons}"


def test_swift_blockchain_shared_ledger_mvp_milestone_clears_relevance_gate():
    item = NewsItem(
        title="Swift’s blockchain-based shared ledger progresses to MVP implementation",
        summary="Swift is progressing its blockchain-based shared ledger to MVP implementation for financial institutions.",
        url="https://www.swift.com/news-events/news/swifts-blockchain-based-shared-ledger-progresses-mvp-implementation",
        source="Swift",
        source_id="swift-google-news-discovery",
        source_quality="primary",
        authority_tier=1,
        category="institutional",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Swift" in item.detected_entities
    assert "institutional_digital_asset_payment" in item.relevance_categories
    assert score >= 30, f"concrete blockchain milestone should clear relevance gate: {score}, {reasons}"


def test_generic_tokenization_commentary_remains_below_relevance_gate():
    item = NewsItem(
        title="Market Research Highlights Tokenization Trends",
        summary="Industry forecasts discuss tokenization trends across financial markets.",
        url="https://example.test/tokenization-commentary",
        source="Market research",
        source_id="generic-tokenization-commentary",
        authority_tier=3,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "broad_tokenization" in item.relevance_categories
    assert score < 30, f"generic tokenization commentary unexpectedly cleared gate: {score}, {reasons}"


def test_canada_gazette_stablecoin_regulations_clear_relevance_gate():
    item = NewsItem(
        title="Stablecoin Regulations",
        summary="Canada Gazette Part I; Proposed Regulations — Finance, Dept. of — Stablecoin Act and Retail Payment Activities Act",
        url="https://gazette.gc.ca/rp-pr/p1/2026/2026-10-24/html/reg1-eng.html",
        source="Canada Gazette Part I",
        source_id="canada-gazette-part-i",
        authority_tier=1,
        category="regulatory",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Government of Canada" in item.detected_entities
    assert "Department of Finance Canada" in item.detected_entities
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories
    assert score >= 30, f"official stablecoin regulations should clear gate: {score}, {reasons}"


def test_bloom_central_bank_settlement_expansion_clears_relevance_gate():
    item = NewsItem(
        title="MAS, Bank Negara Malaysia and Bank of Thailand Partner with Industry to Advance Cross-Border Settlement in Digital Money through BLOOM",
        summary="The initiative includes Ripple and focuses on cross-border use of digital money, tokenized deposits and regulated stablecoins.",
        url="https://www.mas.gov.sg/news/media-releases/2026/mas-bnm-and-bot-partner-with-industry-to-advance-cross-border-settlement-in-digital-money",
        source="Monetary Authority of Singapore",
        source_id="mas-media-releases",
        authority_tier=1,
        category="regulatory",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Monetary Authority of Singapore" in item.detected_entities
    assert "Bank Negara Malaysia" in item.detected_entities
    assert "Bank of Thailand" in item.detected_entities
    assert "Ripple" in item.detected_entities
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories
    assert score >= 30, f"BLOOM settlement expansion should clear gate: {score}, {reasons}"


def test_bnm_tokenized_bond_launch_clears_relevance_gate():
    item = NewsItem(
        title="BNM launches SSDS+: Powering digital and tokenised bond and sukuk issuance",
        summary="Bank Negara Malaysia launched a digital securities issuance service supporting tokenised bonds and sukuk.",
        url="https://www.bnm.gov.my/-/ssds-plus",
        source="Bank Negara Malaysia",
        source_id="bnm-press-releases",
        authority_tier=1,
        category="regulatory",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Bank Negara Malaysia" in item.detected_entities
    assert "regulatory_tokenization_action" in item.relevance_categories
    assert score >= 30, f"central-bank tokenization launch should clear gate: {score}, {reasons}"



def test_xrpl_validator_bug_fix_update_clears_gate_for_secondary_media():
    item = NewsItem(
        title="XRP Ledger bug fix moved to November after validator support dipped for two hours",
        summary="The proposed amendment was delayed after validator support briefly fell below the required threshold.",
        url="https://news.google.com/rss/articles/example-xrpl-validator-bug-fix",
        source="CoinDesk",
        source_id="coindesk-xrpl-technical-google-news-discovery",
        authority_tier=2,
        category="technology",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "XRP" in item.detected_entities
    assert item.source_quality == "high_signal"
    assert "xrp_protocol_development" in item.relevance_categories
    assert score >= 30, f"significant XRPL protocol change should clear the gate: {score}, {reasons}"
    assert any("protocol/validator change" in reason for reason in reasons)


def test_xrp_price_opinion_does_not_receive_xrpl_protocol_bonus():
    item = NewsItem(
        title="XRP has failed to make holders rich like bitcoin and ether. Here's why",
        summary="A market commentary article compares historical returns and offers an opinion about XRP price performance.",
        url="https://news.google.com/rss/articles/example-xrp-opinion",
        source="CoinDesk",
        source_id="coindesk-xrpl-technical-google-news-discovery",
        authority_tier=2,
        category="technology",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "XRP" in item.detected_entities
    assert "xrp_protocol_development" not in item.relevance_categories
    assert score < 30, f"price commentary must not qualify as protocol news: {score}, {reasons}"



def test_franklin_templeton_fund_shares_on_xrpl_clear_gate_for_secondary_media():
    item = NewsItem(
        title="Franklin Templeton adds $150 million in fund shares to XRP Ledger, all in one wallet",
        summary="The report describes fund shares recorded on the XRP Ledger as tokenized investment-fund ownership.",
        url="https://news.google.com/rss/articles/example-franklin-templeton-xrpl-fund-shares",
        source="CoinDesk",
        source_id="coindesk-xrpl-technical-google-news-discovery",
        authority_tier=2,
        category="technology",
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "XRP" in item.detected_entities
    assert item.source_quality == "high_signal"
    assert "xrp_ledger_tokenization_development" in item.relevance_categories
    assert score >= 30, f"material XRPL fund-share tokenization should clear gate: {score}, {reasons}"
    assert any("tokenized fund/share development" in reason for reason in reasons)

def test_secondary_clarity_act_negotiation_coverage_clears_relevance_gate():
    item = NewsItem(
        title="Senate CLARITY Act negotiations resume as lawmakers debate digital asset market structure",
        summary="Bipartisan talks continue over a crypto market structure bill and proposed digital asset legislation.",
        url="https://example.test/clarity-act-negotiations",
        source="Reuters",
        source_id="reuters-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "legislative_digital_asset_action" in item.relevance_categories
    assert score >= 30, f"material CLARITY Act coverage should clear gate: {score}, {reasons}"


def test_secondary_institutional_partnership_coverage_clears_relevance_gate():
    item = NewsItem(
        title="Standard Chartered and Ripple partner to expand RLUSD custody and digital asset settlement",
        summary="The institutions announced a strategic partnership covering stablecoin custody, payments infrastructure, and settlement.",
        url="https://example.test/institutional-partnership",
        source="Reuters",
        source_id="reuters-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert {"Ripple", "Standard Chartered"} <= set(item.detected_entities)
    assert "institutional_digital_asset_payment" in item.relevance_categories
    assert "direct_ripple_institutional_action" in item.relevance_categories
    assert score >= 30, f"material institutional partnership should clear gate: {score}, {reasons}"


def test_secondary_crypto_institution_partnership_clears_relevance_gate():
    item = NewsItem(
        title="Circle and Visa partner to expand USDC stablecoin payments",
        summary="The partnership connects digital asset settlement with Visa's global payments infrastructure.",
        url="https://example.test/circle-visa-partnership",
        source="The Block",
        source_id="theblock-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert {"Circle", "Visa"} <= set(item.detected_entities)
    assert "institutional_digital_asset_payment" in item.relevance_categories
    assert score >= 30, f"material crypto-institution partnership should clear gate: {score}, {reasons}"

def test_election_shift_with_crypto_market_structure_context_is_relevant_policy_news():
    item = NewsItem(
        title="Will the Democratic sweep cloud crypto market structure?",
        summary="The U.S. midterm election outcome could reshape the path for the CLARITY Act and digital asset legislation.",
        url="https://example.test/crypto-market-structure-election",
        source="CoinDesk",
        source_id="coindesk-xrpl-technical-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "legislative_digital_asset_action" in item.relevance_categories
    assert score >= 30, f"election-driven crypto policy coverage should clear gate: {score}, {reasons}"

def test_secondary_payment_provider_crypto_transfer_halt_clears_relevance_gate():
    item = NewsItem(
        title="Nubank and Mercado Pago halt crypto transfers after provider disruption",
        summary="Both financial platforms temporarily suspended cryptocurrency transfers while their external service provider investigates an outage.",
        url="https://example.test/crypto-transfer-disruption",
        source="Reuters",
        source_id="reuters-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert {"Nubank", "Mercado Pago"} <= set(item.detected_entities)
    assert "institutional_digital_asset_payment" in item.relevance_categories
    assert score >= 30, f"material crypto payment disruption should clear gate: {score}, {reasons}"


def test_secondary_government_crypto_policy_shift_clears_relevance_gate():
    item = NewsItem(
        title="Trump administration moves closer to allowing crypto in 401(k) retirement plans",
        summary="The administration's policy change could expand access to digital assets in retirement accounts.",
        url="https://example.test/crypto-retirement-policy",
        source="The Block",
        source_id="theblock-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "Trump administration" in item.detected_entities
    assert "government_digital_asset_action" in item.relevance_categories
    assert score >= 30, f"material government crypto policy should clear gate: {score}, {reasons}"


def test_secondary_tokenized_stock_rejection_by_crypto_exchange_clears_gate():
    item = NewsItem(
        title="Apple and Meta reject OKX tokenized stock plans",
        summary="The proposal involved tokenized equities and digital-asset trading infrastructure.",
        url="https://example.test/tokenized-stock-plan",
        source="CoinDesk",
        source_id="coindesk-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "OKX" in item.detected_entities
    assert "crypto_ecosystem_action" in item.relevance_categories
    assert score >= 30, f"material tokenized-equity development should clear gate: {score}, {reasons}"

def test_secondary_government_action_against_crypto_exchange_clears_gate():
    item = NewsItem(
        title="Treasury cuts off MEXC Global over alleged illicit transactions",
        summary="The U.S. Treasury took action against the crypto exchange over transactions linked to sanctioned jurisdictions.",
        url="https://example.test/mexc-treasury-action",
        source="The Block",
        source_id="theblock-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert {"Treasury", "MEXC Global"} <= set(item.detected_entities)
    assert "government_digital_asset_action" in item.relevance_categories
    assert score >= 30, f"material crypto exchange enforcement should clear gate: {score}, {reasons}"

def test_exploratory_partnership_talks_are_early_relevance_signals():
    item = NewsItem(
        title="Ripple in talks with Standard Chartered over potential stablecoin partnership",
        summary="The discussions may explore custody, tokenized deposits, and cross-border payment infrastructure; no agreement has been announced.",
        url="https://example.test/potential-partnership-talks",
        source="The Block",
        source_id="theblock-google-news-discovery",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "direct_ripple_institutional_action" in item.relevance_categories
    assert score >= 30, f"credible exploratory partnership talks should clear gate: {score}, {reasons}"



@pytest.mark.parametrize(
    ("title", "summary", "expected_entities"),
    [
        (
            "JPMorgan software bug slows transactions, affecting payments involving other banks",
            "A technical outage delayed transactions and Zelle transfers involving JPMorgan Chase; other banks' own systems remained operational.",
            {"J.P. Morgan", "Zelle"},
        ),
        (
            "Lighter halts withdrawals after leaked trader API key triggers security incident",
            "The crypto exchange paused withdrawals after funds were drained in a security incident; the protocol says smart contracts were not compromised.",
            {"Lighter"},
        ),
        (
            "Fedwire Funds and National Settlement Service report degraded performance",
            "A Federal Reserve payment infrastructure disruption delayed settlement processing.",
            {"Federal Reserve", "Fedwire"},
        ),
    ],
)
def test_material_financial_infrastructure_disruptions_clear_relevance_gate(
    title, summary, expected_entities
):
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://example.test/financial-infrastructure-disruption",
        source="Reuters",
        source_id="reuters-financial-infrastructure-discovery",
        authority_tier=2,
        published_at=STAMP,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert expected_entities <= set(item.detected_entities)
    assert "financial_infrastructure_disruption" in item.relevance_categories
    assert score >= 30, f"material disruption should clear gate: {score}, {reasons}"


def test_generic_bank_website_outage_does_not_clear_relevance_gate():
    item = NewsItem(
        title="Regional bank website outage frustrates customers",
        summary="Customers reported difficulty viewing balances and accessing routine online banking services.",
        url="https://example.test/generic-bank-outage",
        source="Local News",
        source_id="local-news",
        authority_tier=2,
        published_at=STAMP,
    )
    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)
    assert "financial_infrastructure_disruption" not in item.relevance_categories
    assert score < 30



def test_occ_bank_charter_actions_clear_narrow_institutional_regulatory_gate():
    item = NewsItem(
        title="Comptroller Gould says OCC approved 28 charter applications",
        summary=(
            "The Office of the Comptroller of the Currency approved 28 charter "
            "applications, including national bank and trust bank charters."
        ),
        url="https://www.occ.gov/news-issuances/news-releases/example-charter-update.html",
        source="Office of the Comptroller of the Currency",
        source_id="occ-news-releases",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)

    assert "OCC" in item.detected_entities
    assert "institutional_bank_charter_action" in item.relevance_categories
    assert score >= 30, f"material OCC charter action should clear gate: {score}, {reasons}"


def test_generic_bank_news_does_not_clear_bank_charter_gate():
    item = NewsItem(
        title="OCC outlines bank supervision priorities and financial innovation",
        summary="The regulator discussed supervisory focus areas and responsible innovation.",
        url="https://www.occ.gov/news-issuances/news-releases/example-supervision.html",
        source="Office of the Comptroller of the Currency",
        source_id="occ-news-releases",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)

    assert "institutional_bank_charter_action" not in item.relevance_categories
    assert score < 30


def test_bank_charter_commentary_without_named_banking_regulator_stays_below_gate():
    item = NewsItem(
        title="Regional lender seeks a national bank charter",
        summary="The company submitted a charter application to expand its banking services.",
        url="https://example.test/regional-lender-charter",
        source="Regional Business News",
        source_id="regional-business-news",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    classify_source_quality(item)
    score, _ = score_relevance(item)

    assert "institutional_bank_charter_action" not in item.relevance_categories
    assert score < 30


# Run-710 regression fixtures: policy advocacy should not be missed, while
# generic securities references should not be mistaken for digital-asset subjects.
def test_genius_act_state_stablecoin_issuer_safe_harbor_request_clears_relevance_gate():
    item = NewsItem(
        title=(
            "Lummis, Gillibrand and colleagues urge Treasury to give state "
            "stablecoin issuers equal footing with federal issuers"
        ),
        summary=(
            "The senators ask Treasury to provide a safe harbor for state stablecoin "
            "issuers whose regulatory regimes are substantially similar to the federal "
            "framework as section 3 of the GENIUS Act takes effect."
        ),
        url="https://www.lummis.senate.gov/press-releases/state-stablecoin-issuer-safe-harbor/",
        source="Senator Cynthia Lummis",
        source_id="senator-lummis-press-releases",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, reasons = score_relevance(item)

    assert "Treasury" in item.detected_entities
    assert "government_digital_asset_action" in item.relevance_categories
    assert "legislative_digital_asset_action" in item.relevance_categories
    assert score >= 30, f"GENIUS Act stablecoin policy request should clear gate: {score}, {reasons}"


def test_nasdaq_digital_commodity_trust_listing_rule_clears_relevance_gate():
    item = NewsItem(
        title=(
            "SEC approves Nasdaq ISE criteria for options on Commodity-Based Trust "
            "Shares holding digital commodities"
        ),
        summary=(
            "The order approves listing criteria for options on Commodity-Based Trust "
            "Shares that hold one or more digital commodities."
        ),
        url="https://www.sec.gov/files/rules/sro/ise/2026/digital-commodity-trust-options.pdf",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-press-releases",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, reasons = score_relevance(item)

    assert "SEC" in item.detected_entities
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories
    assert score >= 30, f"digital-commodity trust listing rules should clear gate: {score}, {reasons}"


def test_incidental_digital_commodity_phrase_does_not_promote_ordinary_kpi_options():
    item = NewsItem(
        title="SEC approves NYSE American binary options on issuer key performance indicators",
        summary=(
            "The proposed change concerns binary options tied to issuer-reported key "
            "performance indicators. A passing background reference to digital commodities "
            "does not describe the subject of this filing."
        ),
        url="https://www.sec.gov/example/nyse-american-binary-kpi-options",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-press-releases",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, _ = score_relevance(item)

    assert "relevant_regulatory_digital_asset_payments" not in item.relevance_categories
    assert score < 30


def test_jpmorgan_conventional_b2b_payables_expansion_is_not_core_crypto_relevance():
    item = NewsItem(
        title=(
            "J.P. Morgan Payments delivers a full-suite B2B payment experience "
            "with expanded Strategic Payables capabilities"
        ),
        summary=(
            "Clients can access supplier payments through Virtual Card, Premium ACH, "
            "ACH and Check in a single payment file through an enterprise resource "
            "planning system and the Paymode supplier network."
        ),
        url="https://www.jpmorgan.com/payments/newsroom/strategic-payables-b2b-payments",
        source="J.P. Morgan",
        source_id="jpmorgan-payments-newsroom",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, _ = score_relevance(item)

    assert "institutional_payment_action" in item.relevance_categories
    assert score < 30


def test_incidental_digital_assets_phrase_does_not_promote_generic_securities_filing():
    item = NewsItem(
        title=(
            "Self-Regulatory Organizations; NYSE American LLC; Notice of Filing "
            "and Immediate Effectiveness of Proposed Change to Binary Options Rules"
        ),
        summary=(
            "The filing concerns binary options over issuer-reported key performance "
            "indicators. It uses the phrase digital assets once in a general background "
            "passage unrelated to the proposed rule change."
        ),
        url="https://example.test/nyse-american-binary-kpi-options",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-press-releases",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, reasons = score_relevance(item)

    assert "relevant_regulatory_digital_asset_payments" not in item.relevance_categories
    assert score < 30, f"incidental body-only digital-assets phrase qualified: {score}, {reasons}"


def test_specific_digital_asset_custody_guidance_remains_relevant():
    item = NewsItem(
        title="SEC Issues Digital Asset Custody Guidance for Broker-Dealers",
        summary=(
            "The SEC issued guidance for broker-dealers holding digital assets in custody."
        ),
        url="https://example.test/sec-digital-asset-custody",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-press-releases",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, reasons = score_relevance(item)

    assert "SEC" in item.detected_entities
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories
    assert score >= 30, f"specific custody guidance fell below the gate: {score}, {reasons}"


def test_explicit_digital_asset_headline_remains_relevant_without_body_expansion():
    item = NewsItem(
        title="SEC Issues New Digital Asset Guidance",
        summary="The Commission issued a new guidance statement.",
        url="https://example.test/sec-digital-asset-guidance",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-press-releases",
        source_quality="primary",
        authority_tier=1,
        published_at=STAMP,
    )

    detect_entities(item)
    score, reasons = score_relevance(item)

    assert "SEC" in item.detected_entities
    assert "relevant_regulatory_digital_asset_payments" in item.relevance_categories
    assert score >= 30, f"explicit digital-asset headline fell below gate: {score}, {reasons}"


def test_etf_price_flows_landing_page_without_facts_is_not_an_intelligence_event():
    item = NewsItem(
        title="iShares Bitcoin Premium Income ETF (BITA) Price, Flows & Assets",
        summary=(
            "Google News discovery; publisher attribution: The Block. "
            "iShares Bitcoin Premium Income ETF (BITA) Price, Flows & Assets The Block"
        ),
        url="https://example.test/the-block/bita-price-flows-assets",
        source="The Block",
        source_id="theblock-google-news-discovery",
        source_quality="secondary",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    score, reasons = score_relevance(item)

    assert score == 0
    assert item.relevance_categories == []
    assert "filter:non_event_etf_metrics_page" in item.score_signals
    assert "no reportable figures or new development" in reasons[0]


def test_etf_metrics_page_with_actual_reported_figures_is_not_blanket_filtered():
    item = NewsItem(
        title="Franklin Templeton XRP ETF (XRPZ) Price, Flows & Assets",
        summary=(
            "Google News discovery; publisher attribution: The Block. "
            "The fund reports $42 million in XRP holdings and $12 million of net inflows this week."
        ),
        url="https://example.test/the-block/xrpz-price-flows-assets",
        source="The Block",
        source_id="theblock-google-news-discovery",
        source_quality="secondary",
        authority_tier=2,
        published_at=STAMP,
    )

    detect_entities(item)
    score, _ = score_relevance(item)

    assert "filter:non_event_etf_metrics_page" not in item.score_signals
    assert score > 0


@pytest.mark.parametrize("title,summary", [
    ("Uphold’s new XRP yield product could leave users waiting days to recover their tokens",
     "The wait can depend on how quickly the vault frees assets and how quickly Flare’s system "
     "turns FXRP back into native XRP. Read the full story on CryptoSlate Understand the crypto stories that matter and what to watch next."),
    ("Flare is retiring two XRP payment routes at year-end. Which addresses change?",
     "Wallets using the old routes need to switch to the Core Vault and check the result of each "
     "request on Flare. Read the full story on CryptoSlate Understand the crypto stories that matter and what to watch next."),
])
def test_xrp_headline_development_from_secondary_media_clears_gate(title, summary):
    # Dec 2026: both scored 27 and were held back although they are concrete XRP developments.
    # Summaries are the live CryptoSlate RSS text, including its standard closing line.
    item = NewsItem(title=title, summary=summary, url="https://cryptoslate.com/example",
                    source="CryptoSlate", source_id="cryptoslate-rss", authority_tier=2,
                    category="media", published_at=STAMP)
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score >= 30, (score, reasons)
    assert "XRP/Ripple named in the headline (+5)" in reasons


@pytest.mark.parametrize("title", [
    "XRP price prediction: can XRP reach $1 by year-end?",
    "XRP jumps 8% as traders eye new highs",
    "Here's why XRP holders are frustrated this year",
])
def test_xrp_price_talk_gets_no_headline_bonus(title):
    item = NewsItem(title=title, summary="Traders discuss XRP price moves.", url="https://cryptoslate.com/p",
                    source="CryptoSlate", source_id="cryptoslate-rss", authority_tier=2,
                    category="media", published_at=STAMP)
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert "XRP/Ripple named in the headline (+5)" not in reasons
    assert score < 30


@pytest.mark.parametrize("title", [
    "XRP Futures - Contract Specs - CME Group",
    "Options on XRP futures - Quotes - CME Group",
    "Micro XRP Futures - Calendar - CME Group",
    "Bitcoin Friday Futures Margins - CME Group",
    "SOL - CME Group",
])
def test_cme_product_and_quote_pages_are_not_news(title):
    # Dec 2026: two of these (XRP futures specs, XRP options quotes) were posted as news.
    item = NewsItem(title=title, summary="Google News discovery; publisher attribution: cmegroup.com.",
                    url="https://news.google.com/rss/articles/example-cme", source="CME Group",
                    source_id="cme-google-news-discovery", authority_tier=1, category="markets",
                    published_at=STAMP)
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert score == 0
    assert "filter:cme_product_page" in item.score_signals


def test_cme_xrp_launch_announcement_still_scores():
    item = NewsItem(title="CME Group to Launch Spot-Quoted XRP Futures on March 1 - CME Group",
                    summary="CME Group will launch spot-quoted XRP futures, pending regulatory review.",
                    url="https://news.google.com/rss/articles/example-cme-launch", source="CME Group",
                    source_id="cme-google-news-discovery", authority_tier=1, category="markets",
                    published_at=STAMP)
    detect_entities(item)
    classify_source_quality(item)
    score, reasons = score_relevance(item)
    assert "filter:cme_product_page" not in item.score_signals
    assert score >= 30, (score, reasons)


def _scored(title, summary, source="Google News", source_id="relevance-regression"):
    item = NewsItem(title=title, summary=summary, url="https://example.com/a", source=source,
                    source_id=source_id, published_at=STAMP)
    detect_entities(item)
    classify_source_quality(item)
    return score_relevance(item)


def test_xrp_etp_launch_headline_clears_the_gate():
    # Bitwise's GXRP listing for Italian retail (Dec 2026) scored 25 because "ETP" was not a keyword.
    score, reasons = _scored(
        "Bitwise Targets January 11 Launch of XRP ETP for Italian Retail Investors",
        "Google News discovery; publisher attribution: Blockonomi. Bitwise Targets January 11 Launch of "
        "XRP ETP for Italian Retail Investors Blockonomi",
    )
    assert score >= 30, reasons


def test_plural_etfs_counts_like_etf():
    plural, _ = _scored("XRP ETFs log record December outflows", "Spot XRP ETFs saw outflows.")
    single, _ = _scored("XRP ETF logs record December outflows", "Spot XRP ETF saw outflows.")
    assert plural == single


def test_crypto_etp_story_without_xrp_still_scores_zero():
    # Generic crypto ETP news that never names XRP stays out, as before.
    score, _ = _scored("Bitwise lines up 10 crypto ETPs for Italy's retail market",
                       "Bitwise's planned listings coincide with Borsa Italiana's opening of crypto-linked "
                       "investment products to retail investors on Jan. 11.", source="Cointelegraph",
                       source_id="cointelegraph-rss")
    assert score == 0
