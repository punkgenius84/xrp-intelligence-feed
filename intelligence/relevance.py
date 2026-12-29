import re
from pathlib import Path

from intelligence.configuration import (read_object, validate_keyword_groups,
                                        validate_thresholds)
from intelligence.fund_access import names_fund_access


def _contains(text: str, phrase: str) -> bool:
    return bool(phrase.strip()) and re.search(
        r"(?<!\w)" + re.escape(phrase.strip()) + r"(?!\w)", text, re.IGNORECASE
    ) is not None


def _classify(item, combined: str) -> list[str]:
    entities = set(item.detected_entities)
    categories = []
    direct = bool(entities & {"XRP", "Ripple"})
    if "XRP" in entities:
        categories.append("direct_xrp_xrpl")
    xrp_ledger_surface = "XRP" in entities and any(
        _contains(combined, phrase) for phrase in ("XRP Ledger", "XRPL")
    )
    protocol_change = any(_contains(combined, phrase) for phrase in (
        "validator", "amendment", "bug fix", "protocol upgrade", "protocol update",
        "network upgrade", "consensus", "ledger upgrade", "ledger bug",
    ))
    protocol_action = any(_contains(combined, phrase) for phrase in (
        "moved to", "delayed", "postponed", "deferred", "scheduled",
        "support dipped", "support dropped", "activated", "released", "fixed",
        "rolled out", "implemented", "passed", "rejected", "vote", "voting",
    ))
    if xrp_ledger_surface and protocol_change and protocol_action:
        categories.append("xrp_protocol_development")
    xrp_ledger_tokenization = any(_contains(combined, phrase) for phrase in (
        "fund shares", "tokenized fund", "tokenised fund", "tokenized shares",
        "tokenised shares", "tokenization", "tokenisation", "on-chain fund",
        "onchain fund", "real-world asset", "real world asset", "RWA",
    ))
    xrp_ledger_tokenization_action = any(_contains(combined, phrase) for phrase in (
        "adds", "added", "issues", "issued", "launches", "launched", "mints",
        "minted", "records", "recorded", "lists", "listed", "moves", "moved",
        "integrates", "integrated", "tokenizes", "tokenises",
    ))
    if xrp_ledger_surface and xrp_ledger_tokenization and xrp_ledger_tokenization_action:
        categories.append("xrp_ledger_tokenization_development")
    # XRP put to work in real financing (collateral, escrow-backed loans, invoice/receivable finance):
    # a concrete use, not price talk. Needs XRP plus a financing term plus a completed/launch action.
    xrp_finance_use = "XRP" in entities and any(_contains(combined, phrase) for phrase in (
        "collateral", "collateralized", "collateralised", "pledged", "invoice financing",
        "business financing", "working capital", "receivable", "receivables", "lending", "loan", "loans",
        "XRP-backed", "XRP backed",
    )) and any(_contains(combined, phrase) for phrase in (
        "completes", "completed", "pilot", "launches", "launched", "goes live", "went live",
        "uses", "used", "using", "finances", "financed", "announces", "announced", "first",
        "now accepts", "now accept", "accepts", "adds", "added", "expands", "expanded",
        "can now", "now available", "now eligible", "now supports",
    ))
    if xrp_finance_use:
        categories.append("xrp_real_world_finance")
    if "Ripple" in entities:
        categories.append("direct_ripple")
    if "RLUSD" in entities or _contains(combined, "Ripple USD"):
        categories.append("rlusd_stablecoin")
    elif _contains(combined, "stablecoin"):
        categories.append("stablecoin_development")
    if (any(_contains(combined, phrase) for phrase in ("Ripple Payments", "RippleNet"))
            or (_contains(combined, "ODL") and bool(entities & {"Ripple", "XRP"}))):
        categories.append("ripple_payments_network")

    regulatory = bool(entities & {"SEC", "CFTC", "Federal Reserve", "OCC", "FDIC", "Treasury", "OFAC", "FinCEN", "BIS", "ECB", "Bank of Canada", "Bank of England", "Monetary Authority of Singapore", "Bank Negara Malaysia", "Bank of Thailand", "Department of Finance Canada",
        "Financial Stability Board", "FATF", "IOSCO", "ESMA", "FCA", "HKMA", "NCUA", "DFSA", "NYDFS"})
    government = bool(entities & {"White House", "DOJ", "Treasury", "Government of Canada", "Trump administration"})
    institutional = bool(entities & {
        "Citi", "Circle", "Coinbase", "Mastercard", "Swift", "Visa", "DBS",
        "J.P. Morgan", "BNY", "International Monetary Fund", "BlackRock",
        "Standard Chartered", "Meritz Securities", "DriveWealth", "Cross River",
        "Franklin Templeton", "Fidelity", "Goldman Sachs", "SoFi", "Robinhood",
        "LMAX Group", "Securitize", "BitGo", "State Street", "Brevan Howard",
        "Kyobo Life Insurance", "Kbank", "Jeonbuk Bank", "CSD BR",
        "Nubank", "Mercado Pago", "Zeconomy", "Guggenheim",
        # Market infrastructure: exchanges, clearing and settlement (tokenized stocks, collateral).
        "Nasdaq", "DTCC", "NYSE", "Intercontinental Exchange", "CME Group", "The Clearing House",
        # US credit unions offering crypto-backed lending (XRP collateral announced as "coming soon").
        "Credit Union of Texas", "BankSocial",
        # Ripple's largest Japanese partner.
        "SBI Holdings",
    })
    partnership_action = any(_contains(combined, term) for term in (
        "partner to", "partners to", "partnered to", "partnered with",
        "collaborates with", "collaborated with", "joins forces with",
        "talks to partner", "talks about a partnership", "talks over a partnership",
        "discussing a partnership", "exploring a partnership",
    )) or any(re.search(pattern, combined) for pattern in (
        r"\bpartners?\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\bpartnered\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\b(?:strategic\s+)?partnership\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\bannounced?\s+partnership\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\bcollaborates?\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\b(?:in\s+)?talks\s+(?:with|to)\s+[A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+){0,3}\s+(?:over|about|on|for)\s+(?:a\s+)?(?:potential\s+|possible\s+|strategic\s+)?partnership",
        r"\b(?:discuss(?:es|ed|ing)?|explor(?:es|ed|ing)|consider(?:s|ed|ing))\s+(?:a\s+)?(?:potential\s+|possible\s+|strategic\s+)?partnership\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\b(?:potential|possible)\s+partnership\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\b(?:plans?|planned|planning)\s+to\s+partner\s+with\s+[A-Z][A-Za-z0-9&.-]+",
        r"\b(?:talks|discussions|negotiations)\s+(?:to\s+)?partner\s+with\s+[A-Z][A-Za-z0-9&.-]+",
    ))
    action = partnership_action or any(_contains(combined, term) for term in (
        "approves", "approved", "adopts", "adopted", "announces", "announced",
        "authorizes", "authorize", "authorizing", "authorized", "authorises", "authorise",
        "authorising", "authorised", "authorization", "authorisation",
        "permits", "permit", "permitting", "permitted",
        "withdraws", "withdraw", "withdrawing", "withdrew", "withdrawn", "withdrawal",
        "rescinds", "rescind", "rescinding", "rescinded",
        "extends", "extend", "extending", "extended",
        "clarifies", "clarify", "clarifying", "clarified",
        "grants", "grant", "granting", "granted",
        "denies", "deny", "denying", "denied",
        "vacates", "vacate", "vacating", "vacated",
        "reverses", "reverse", "reversing", "reversed",
        "repeals", "repeal", "repealing", "repealed",
        "suspends", "suspend", "suspending", "suspended",
        "halts", "halt", "halting", "halted",
        "walks back", "walk back", "walked back",
        "moves closer", "moving closer", "move closer",
        "cuts off", "cut off", "rejects", "rejected", "reject",
        "blocks", "block", "blocked", "bans", "ban", "banned",
        "stays", "stay", "staying", "stayed",
        "reinstates", "reinstate", "reinstating", "reinstated",
        "enacts", "enact", "enacting", "enacted",
        "implements", "implement", "implementing", "implemented",
        "postpones", "postpone", "postponing", "postponed",
        "terminates", "terminate", "terminating", "terminated",
        "seeks answers", "investigates", "investigation", "investigations", "probes", "probe",
        "subpoena", "subpoenas", "files suit", "filed suit", "sues", "charged", "charges",
        "alleges", "allegation", "inquiry", "inquiries",
        "urge", "urges", "urged", "calls on", "call on", "called on",
        "presses", "pressed",
        "report", "reports", "reported", "recommends", "recommended",
        "propose", "proposes", "proposed", "identified", "identifies", "issues", "issued", "publishes", "published", "regulation", "regulations", "pre-published", "prepublished", "consultation",
        "join", "targets 2030", "network buildout", "buildout target",
        "enforcement", "rulemaking", "proposed rule", "final rule", "guidance",
        "settlement", "licenses", "licensing", "sanctions", "charges",
        "launch", "launches", "launched", "launching", "expansion", "expands", "expanded", "expanding", "partnered", "joins", "joined", "join", "joining", "introduces", "introduced", "introducing", "opens", "opened", "opening", "targets", "targeted", "target",
        "collaborate", "collaboration", "connect", "connects", "connected", "connecting", "integrate", "integration",
        "roll out", "rolls out", "rolled out", "unveil", "unveils", "unveiled", "deploy", "deploys", "deployed",
        "go live", "goes live", "went live",
        "enables", "enabled", "finalizes", "finalized", "takes effect", "effective date",
        "designation", "designations", "designates", "removal", "removals", "delisting",
        "announcement", "announcements",
        "agreement", "agreements", "integration", "integrations", "issuance", "issuances",
        "progresses", "progressed", "progressing", "MVP implementation", "minimum viable product",
        "pilot", "pilots", "pilot program", "proof of concept", "proof-of-concept",
        "proposal", "proposals", "public hearing", "public comment", "request for comment", "requests comment",
    ))
    crypto_ecosystem_entities = {
        "Bitcoin", "Ethereum", "Solana", "Cardano", "Avalanche", "Polygon",
        "Tether", "Circle", "Binance", "Kraken", "Uniswap", "Aave",
        "Coinbase", "Chainlink", "CoinDCX", "MEXC Global", "Bitget", "OKX",
        "Lighter", "Kava",
    }
    # Generic "digital asset(s)" phrasing in the body is not sufficient by itself:
    # it can appear as incidental boilerplate in conventional securities notices.
    # Require a concrete asset, mechanism, service, or a headline that is explicitly
    # about digital assets. Keep the digital-commodity trust-share exception below.
    digital_asset_topic = any(_contains(combined, term) for term in (
        "cryptocurrency", "cryptocurrencies", "crypto asset", "crypto assets",
        "CBDC", "central bank digital currency", "central bank digital currencies",
        "crypto", "stablecoin", "stablecoins", "payment stablecoin",
        "virtual currency", "virtual asset", "digital money",
        "digital asset service provider", "digital asset custody",
        "digital assets custody", "digital asset payment", "digital asset payments",
        "digital asset settlement", "digital asset infrastructure",
        "digital asset exchange", "digital asset wallet", "digital asset trading",
        "genius act", "tokenized deposit", "tokenized deposits", "tokenised deposit",
        "tokenised deposits", "blockchain", "distributed ledger", "XRP", "XRPL",
        "Ripple", "RLUSD", "tokenization", "tokenisation", "tokenized", "tokenised",
        "real world asset", "real-world asset", "RWA",
        "crypto exchange", "crypto transfers", "tokenized stock", "tokenized stocks",
        "tokenised stock", "tokenised stocks", "tokenized securities",
        "tokenised securities", "CLARITY Act", "Digital Asset Market Clarity Act",
        "crypto market structure", "digital asset market structure",
        "crypto legislation",
    )) or bool(entities & {
        "XRP", "RLUSD", "Bitcoin", "Ethereum", "Solana", "Cardano",
        "Avalanche", "Polygon", "Binance", "Kraken", "Uniswap", "Aave",
        "CoinDCX", "MEXC Global", "Bitget", "OKX",
    })
    digital_asset_in_title = any(
        _contains(item.title, phrase) for phrase in ("digital asset", "digital assets")
    )
    # A bare mention of "digital commodities" in a long regulatory document is
    # not enough to make an unrelated securities filing crypto-relevant. Keep it
    # when the article title is about digital commodities, or when the supplied
    # text identifies commodity-based trust shares that actually hold them.
    digital_commodity_in_title = any(
        _contains(item.title, phrase) for phrase in ("digital commodity", "digital commodities")
    )
    commodity_trust_context = (
        _contains(combined, "commodity-based trust shares")
        and any(_contains(combined, phrase) for phrase in (
            "digital commodity", "digital commodities",
        ))
    )
    digital_asset_topic = (
        digital_asset_topic or digital_asset_in_title
        or digital_commodity_in_title or commodity_trust_context
    )
    legislative_topic = any(_contains(combined, phrase) for phrase in (
        "CLARITY Act", "Digital Asset Market Clarity Act",
        "crypto market structure", "digital asset market structure",
        "market structure legislation", "market structure bill",
        "digital asset bill", "crypto bill", "GENIUS Act",
        "Digital Commodity Intermediaries Act", "Responsible Financial Innovation Act", "FIT21",
    ))
    legislative_action = any(_contains(combined, term) for term in (
        "talks", "talk", "negotiations", "negotiation", "negotiates", "negotiated",
        "bipartisan", "compromise", "draft", "markup", "mark-up", "vote", "voting",
        "floor", "hearing", "committee", "stalled", "stalls", "blocked", "failed",
        "defeat", "defeated", "defeats", "rejected", "rejects", "rejection",
        "threatens", "threaten", "threatened", "delayed", "delays", "shelved",
        "advances", "advanced", "reintroduced", "released text", "release text",
        "proposal", "proposed", "discussions", "discussed", "progress",
        "urge", "urges", "urged", "calls on", "call on", "called on",
        "presses", "pressed",
        "election", "elections", "midterm", "midterms", "congressional",
        "congress", "senate", "house majority", "democratic sweep",
        "republican sweep", "party control", "control of congress",
        "control of the senate", "election results", "election outcome",
        "political shift", "political control",
    ))
    if legislative_topic and legislative_action:
        categories.append("legislative_digital_asset_action")
    # A concrete step that moves the market-structure bill toward or away from law
    # (cloture filing, floor vote, deal, passage, signature, expiry) is a catalyst, not
    # just coverage. Commentary that merely mentions the bill does not qualify.
    market_structure_bill = any(_contains(combined, phrase) for phrase in (
        "CLARITY Act", "Digital Asset Market Clarity Act", "H.R. 3633",
        "crypto market structure", "digital asset market structure",
        "market structure legislation", "market structure bill", "crypto bill",
    ))
    decisive_step = any(_contains(combined, term) for term in (
        "cloture", "motion to reconsider", "floor vote", "second vote", "revote",
        "passes", "passed", "pass the senate", "clears the senate", "cleared the senate",
        "advances", "advanced", "signs", "signed", "into law", "veto", "vetoed",
        "ethics deal", "reach a deal", "reached a deal", "strike a deal", "struck a deal",
        "agreement reached", "reach agreement", "reached agreement",
        "dies", "died", "expires", "expired", "lame-duck", "lame duck",
        "scheduled a vote", "schedules a vote", "sets up a vote", "setting up",
    ))
    if market_structure_bill and decisive_step:
        categories.append("legislative_catalyst")

    payment_topic = any(_contains(combined, term) for term in (
        "payment", "payments", "cross-border settlement", "settlement",
        # U.S. payment rails are named rather than described ("FedNow Service enables
        # cross border transaction capabilities", "Funds Transfers Through the Fedwire").
        "FedNow", "Fedwire", "instant payment", "real-time payment", "funds transfer",
        "funds transfers", "cross border transaction", "cross-border transaction",
    ))

    # Bank-chartering is relevant institutional-regulatory infrastructure only
    # when a recognized banking regulator is named and a concrete charter action
    # is described. This intentionally excludes generic bank/business news.
    bank_charter_topic = any(_contains(combined, term) for term in (
        "bank charter", "bank charters", "banking charter", "banking charters",
        "charter application", "charter applications", "charter applicant",
        "charter applicants", "national bank charter", "national bank charters",
        "trust bank charter", "national trust bank", "de novo bank",
    ))
    banking_authority_text = f"{combined} {getattr(item, 'source', '')}"
    banking_authority = bool(entities & {"OCC", "Federal Reserve", "FDIC"}) or any(
        _contains(banking_authority_text, authority) for authority in (
            "OCC", "Office of the Comptroller of the Currency",
            "Comptroller of the Currency", "Federal Reserve",
            "Federal Deposit Insurance Corporation", "FDIC",
        )
    )
    bank_charter_action = any(_contains(combined, term) for term in (
        "approves", "approved", "conditionally approves", "conditionally approved",
        "grants", "granted", "denies", "denied", "receives", "received",
        "files", "filed", "submits", "submitted", "withdraws", "withdrawn",
        "reviews", "reviewed", "seeks", "sought", "announces", "announced",
        "accepts", "accepted",
    ))
    if bank_charter_topic and banking_authority and bank_charter_action:
        categories.append("institutional_bank_charter_action")
    if regulatory and action and digital_asset_topic:
        categories.append("relevant_regulatory_digital_asset_payments")
    elif regulatory and action and payment_topic:
        categories.append("relevant_regulatory_payment_action")
    if government:
        categories.append("government")
    if government and action and digital_asset_topic:
        categories.append("government_digital_asset_action")
    elif government and action and payment_topic:
        categories.append("government_payment_action")
    if institutional and action and digital_asset_topic:
        categories.append("institutional_digital_asset_payment")
    elif institutional and action and payment_topic:
        # Preserve payment-network relevance without implying a digital-asset
        # link when the source only describes conventional payments.
        categories.append("institutional_payment_action")

    partnership_context = any(_contains(combined, term) for term in (
        "partner", "partnership", "collaboration", "integrat", "custody",
        "payments", "tokenization", "tokenisation", "settlement",
        "infrastructure", "prime brokerage", "reserve", "stablecoin",
    ))
    if direct and institutional and action and digital_asset_topic and partnership_context:
        categories.append("direct_ripple_institutional_action")

    # Broader ecosystem coverage is entity- and action-gated. A crypto company
    # name alone is not enough: require a concrete action plus digital-asset,
    # payment, protocol, custody, reserve, sanctions, or investigative context.
    crypto_ecosystem_entity = bool(entities & crypto_ecosystem_entities)
    ecosystem_context = any(_contains(combined, term) for term in (
        "crypto", "cryptocurrency", "digital asset", "stablecoin", "USDT", "USDC",
        "payments", "payment", "blockchain", "token", "tokenized", "tokenised",
        "protocol", "network upgrade", "validator", "custody", "reserve", "reserves",
        "sanctions", "money laundering", "market manipulation", "fraud",
        "investigation", "investigates", "probes", "probe", "seeks answers",
        "hack", "hacked", "exploit", "exploited", "breach", "breached",
        "outflow", "outflows", "stolen", "drained", "security incident",
        "cyberattack", "cyber attack",
        "subpoena", "files suit", "filed suit", "sues", "charged", "alleges",
    ))
    crypto_ecosystem_action_terms = (
        "seeks answers", "investigates", "investigation", "probes", "probe",
        "denies", "denied", "reports", "reported", "suffers", "suffered",
        "loses", "lost", "hacked", "exploited", "breached", "drained",
        "subpoena", "subpoenas", "files suit", "filed suit", "sues", "charged",
        "charges", "alleges", "allegation", "launches", "launched", "launch",
        "announces", "announced", "partnered", "rejects", "rejected", "reject",
        "blocks", "block", "blocked", "bans", "ban", "banned",
        "halts", "halted", "suspends", "suspended",
        "integrates", "integrated", "upgrades", "upgraded",
        "mints", "minted", "lists",
        "listed", "puts", "put", "places", "placed", "tokenizes", "tokenises", "issues",
        "issued", "expands", "expanded", "connects", "connected", "adds",
        "added", "opens", "opened", "releases", "released", "rolls out",
        "rolled out", "goes live", "went live", "implements", "implemented",
        "activates", "activated", "settles", "settled", "adopts", "adopted",
        "deploys", "deployed", "introduces", "introduced",
    )
    crypto_ecosystem_action = partnership_action or any(
        _contains(combined, term) for term in crypto_ecosystem_action_terms
    )
    # Securities language is only a crypto signal when the headline ties the
    # security to an on-chain/tokenized representation, not ordinary stock news.
    security_token_context = any(_contains(combined, term) for term in (
        "tokenized stock", "tokenised stock", "tokenized equity", "tokenised equity",
        "tokenized securities", "tokenised securities", "stock on", "stocks on",
        "equity on", "equities on", "shares on", "securities on",
        "on-chain stock", "onchain stock",
    ))
    if (crypto_ecosystem_entity and crypto_ecosystem_action
            and (ecosystem_context or security_token_context)):
        categories.append("crypto_ecosystem_action")

    # Material incidents affecting tracked financial infrastructure or crypto
    # venues qualify independently of partnership/tokenization announcement logic.
    disruption_terms = (
        "outage", "outages", "disruption", "disruptions", "transaction delays",
        "payment delays", "withdrawals suspended", "withdrawals halted",
        "withdrawal halt", "withdrawal freeze", "halted withdrawals",
        "paused withdrawals", "delayed withdrawals", "service interruption",
        "degraded performance", "funds drained", "security incident",
        "api key leak", "cyberattack", "cyber attack", "exploit", "hacked",
    )
    disruption = any(_contains(combined, term) for term in disruption_terms)
    operational_entities = entities & {
        "J.P. Morgan", "BNY", "Citi", "Bank of America", "Wells Fargo",
        "U.S. Bank", "Zelle", "Fedwire", "Federal Reserve", "Coinbase",
        "Binance", "Kraken", "OKX", "Bitget", "MEXC Global", "Lighter", "Kava",
    }
    if disruption and operational_entities:
        categories.append("financial_infrastructure_disruption")

    broad_tokenization = any(_contains(combined, term) for term in (
        "tokenization", "tokenisation", "tokenized", "tokenised",
        "real world asset", "real-world asset", "RWA", "digital commercial paper"))
    if broad_tokenization and not direct and "RLUSD" not in entities and not _contains(combined, "stablecoin"):
        categories.append("broad_tokenization")
    # Tokenization-only stories should qualify only when an identified regulator,
    # government body, or tracked institution takes a concrete action. Broad market
    # commentary remains context-only and cannot pass the relevance gate.
    if broad_tokenization and regulatory and action:
        categories.append("regulatory_tokenization_action")
    if broad_tokenization and government and action:
        categories.append("government_tokenization_action")
    if broad_tokenization and institutional and action:
        categories.append("institutional_tokenization_action")
    return categories


_HOMEPAGE_PHRASES = (
    "news and price data", "latest news", "breaking news", "price data",
    "news, prices", "news & prices", "live prices", "news today",
)
_PUBLISHER_PREFIX = re.compile(
    r"^(coindesk|cointelegraph|the block|blockworks|decrypt|dl news|reuters|bloomberg)\s*[:|]",
    re.IGNORECASE,
)


_CME_SUFFIX = re.compile(r"\s+[-\u2013]\s+CME Group\s*$", re.IGNORECASE)
_CME_SECTION = re.compile(
    r"(?:contract specs|quotes|calendar|margins|settlements|volume\s*(?:&|and)\s*open interest|"
    r"trading hours|exchange summary|overview|market data|price limits)\s*$",
    re.IGNORECASE,
)


def _is_cme_product_page(item) -> bool:
    """CME Group's product, spec, quote, calendar and margin pages (Google News lists them as
    articles). A real CME announcement, such as a new XRP futures launch, names an action."""
    title = str(getattr(item, "title", "") or "")
    url = str(getattr(item, "url", "") or "")
    if not (_CME_SUFFIX.search(title) or "cmegroup.com" in url.casefold()
            or str(getattr(item, "source", "")).casefold() == "cme group"):
        return False
    core = _CME_SUFFIX.sub("", title).strip(" -\u2013")
    if _CME_SECTION.search(core):
        return True
    if _HEADLINE_ACTION.search(core) or re.search(r"\b(?:to|will)\b", core, re.IGNORECASE):
        return False
    words = core.split()
    return (len(words) <= 10 and bool(re.search(r"\b(?:futures|options|index)\b", core, re.IGNORECASE))) \
        or bool(re.fullmatch(r"[A-Z0-9]{2,6}", core))


# Fund companies whose own sites are read for XRP fund news.
_FUND_COMPANY_SOURCE = re.compile(r"^(?:canary|bitwise|franklin-templeton|grayscale|21shares|rex-shares)-")
_FUND_COMPANY_TAIL = re.compile(
    r"\s+[-\u2013]\s+(?:Canary Capital|canaryetfs\.com|Bitwise(?: \w+)*|Franklin Templeton|"
    r"Grayscale(?: \w+)?|21shares|REX Shares)\s*$", re.IGNORECASE)
_XRP_FUND_TICKER = r"XRPC|XRPZ|GXRP|TOXR|XRPR"
_XRP_NAMED = re.compile(rf"\b(?:XRP|XRPL|Ripple|RLUSD|{_XRP_FUND_TICKER})\b", re.IGNORECASE)
_XRP_FUND_NAMED = re.compile(
    rf"\bXRP (?:Trust )?(?:Staking )?(?:ETF|ETP|fund)s?\b|\b(?:{_XRP_FUND_TICKER})\b", re.IGNORECASE)
_FUND_DOCUMENT = re.compile(
    r"\b(?:FAQs?|prospectus|fact ?sheet|10-?[KQ]|tax (?:reporting|information)|distributions?|"
    r"commentary|explained|explainer|primer|guide|101|deep dive|glossary)\b"
    r"|^(?:what|how|why|when|should|is|are|can)\b", re.IGNORECASE)
_FUND_PAGE_WORDS = frozenset(
    "xrp xrpc xrpz gxrp toxr xrpr etf etfs etp etps fund trust spot physical staking core the us "
    "canary capital bitwise franklin templeton grayscale 21shares 21 shares rex osprey ripple "
    "overview holdings performance price nav product".split())


def _is_fund_company_page(item) -> bool:
    """A fund company's product page, document, explainer, or anything there that isn't about an
    XRP fund. Google News lists those pages as articles, often with a fresh date."""
    if not _FUND_COMPANY_SOURCE.match(str(getattr(item, "source_id", "") or "")):
        return False
    core = _FUND_COMPANY_TAIL.sub("", str(item.title or "").strip())
    if not _XRP_NAMED.search(core) and not _XRP_FUND_NAMED.search(str(item.summary or "")):
        return True
    return bool(_FUND_DOCUMENT.search(core)) or set(
        re.findall(r"[a-z0-9]+", core.casefold())) <= _FUND_PAGE_WORDS


def _is_site_homepage_title(title: str) -> bool:
    """Google News sometimes surfaces a publisher's homepage as if it were a story,
    e.g. "CoinDesk: Bitcoin, Ethereum, XRP, Crypto News and Price Data - CoinDesk"."""
    headline = re.sub(r"\s+-\s+[^-]+$", "", title.strip())  # drop trailing " - Publisher"
    lowered = headline.casefold()
    return bool(_PUBLISHER_PREFIX.match(headline)) and any(p in lowered for p in _HOMEPAGE_PHRASES)



_ADMIN_PAPERWORK_TITLE = re.compile(
    r"(?:^\s*\d{3,5}/\d{2}\s*,)"                     # form codes such as "6930/02,"
    r"|\breporting forms?\b"
    r"|^\s*instructions for\b"
    r"|\bpaperwork reduction act\b"
    r"|\binformation collection\b"
    r"|\bOMB (?:control )?number\b",
    re.IGNORECASE,
)


def _is_administrative_paperwork_title(title: str) -> bool:
    return bool(_ADMIN_PAPERWORK_TITLE.search(title or ""))


# A concrete development named in the headline (a launch, a listing, a retirement, a filing),
# as opposed to price talk or opinion ("Here's why XRP failed to ...").
_HEADLINE_ACTION = re.compile(
    r"\b(?:new(?!\s+(?:all-time\s+|yearly\s+|monthly\s+)?(?:highs?|lows?|records?)\b)|launch(?:es|ed|ing)?|debut(?:s|ed)?|introduc(?:es|ed|ing)|unveil(?:s|ed)?|"
    r"roll(?:s|ed)? out|add(?:s|ed)|list(?:s|ed|ing)|delist(?:s|ed)?|integrat(?:es|ed|ion)|"
    r"partner(?:s|ed|ship)|acquir(?:es|ed)|retir(?:es|ed|ing)|end(?:s|ed|ing)|shut(?:s|ting)? down|"
    r"approv(?:es|ed|al)|fil(?:es|ed|ing)|activat(?:es|ed|ion)|upgrade[sd]?|goes live|went live|"
    r"opens?|expands?|expanded|enables?|enabled|issues?|issued|mints?|minted|burns?|burned)\b",
    re.IGNORECASE,
)


def score_relevance(item, keywords_path: str | Path = "config/keywords.json",
                    thresholds_path: str | Path = "config/thresholds.json") -> tuple[int, list[str]]:
    """Fixed, additive topical relevance; never a price or market-direction prediction."""
    keywords = validate_keyword_groups(read_object(keywords_path, "keywords"))
    thresholds = validate_thresholds(read_object(thresholds_path, "thresholds"))
    weights = thresholds["weights"]
    combined = f"{item.title} {item.summary}"

    # Google News discovery sometimes yields a The Block ETF landing-page title
    # ("Price, Flows & Assets") with no article facts or reported figures. It is
    # a data-page pointer, not an event announcement. Keep it out of the event
    # queue unless the supplied summary actually contains reportable metrics or
    # a concrete development.
    title_is_etf_metrics_page = (
        "price, flows & assets" in item.title.casefold()
        and any(_contains(item.title, kind) for kind in ("ETF", "ETP", "Trust"))
    )
    summary_is_discovery_stub = item.summary.casefold().lstrip().startswith(
        "google news discovery; publisher attribution:"
    )
    summary_has_reportable_metric = bool(re.search(
        r"(?:[$€£]\s*\d|\b\d+(?:[.,]\d+)?\s*(?:%|million|billion|thousand|m|b)\b)",
        item.summary,
        re.IGNORECASE,
    ))
    if (
        title_is_etf_metrics_page
        and summary_is_discovery_stub
        and not summary_has_reportable_metric
    ):
        item.relevance_score = 0
        item.score_reasons = [
            "non-event ETF metrics landing page has no reportable figures or new development"
        ]
        item.score_signals = ["filter:non_event_etf_metrics_page"]
        item.relevance_categories = []
        return 0, item.score_reasons
    if _is_administrative_paperwork_title(item.title):
        # Regulator forms, form instructions and Paperwork Reduction Act / information-collection
        # notices (e.g. FDIC Reporting Form PS-02) implement a rule already covered elsewhere;
        # they are filing paperwork, not a new development. The rule itself still scores normally.
        item.relevance_score = 0
        item.score_reasons = ["administrative paperwork (form, instructions or information-collection notice)"]
        item.score_signals = ["filter:administrative_paperwork"]
        item.relevance_categories = []
        return 0, item.score_reasons
    if _is_cme_product_page(item):
        item.relevance_score = 0
        item.score_reasons = ["CME Group product, quote or spec page, not an announcement"]
        item.score_signals = ["filter:cme_product_page"]
        item.relevance_categories = []
        return 0, item.score_reasons
    if _is_fund_company_page(item):
        item.relevance_score = 0
        item.score_reasons = ["fund company page that isn't XRP fund news"]
        item.score_signals = ["filter:fund_company_page"]
        item.relevance_categories = []
        return 0, item.score_reasons
    if _is_site_homepage_title(item.title):
        item.relevance_score = 0
        item.score_reasons = ["publisher homepage/section page, not an article"]
        item.score_signals = ["filter:site_homepage"]
        item.relevance_categories = []
        return 0, item.score_reasons
    categories = _classify(item, combined)
    direct = bool(set(item.detected_entities) & {"XRP", "Ripple", "RLUSD"})
    regulatory_relevance = bool(set(categories) & {
        "relevant_regulatory_digital_asset_payments", "relevant_regulatory_payment_action",
    })
    government_relevance = bool(set(categories) & {
        "government_digital_asset_action", "government_payment_action",
    })
    institutional_payment_rail_context = any(_contains(combined, term) for term in (
        "cross-border", "cross border", "settlement", "payment network",
        "payment networks", "payment infrastructure", "payment system",
        "payment systems", "real-time payments", "instant payments",
        "clearing", "correspondent banking", "fedwire", "swift",
    ))
    institutional_relevance = (
        "institutional_digital_asset_payment" in categories
        or (
            "institutional_payment_action" in categories
            and institutional_payment_rail_context
        )
        or "institutional_tokenization_action" in categories
    )
    topical = (
        direct or regulatory_relevance or government_relevance
        or institutional_relevance or "ripple_payments_network" in categories
        or "regulatory_tokenization_action" in categories
        or "government_tokenization_action" in categories
        or "xrp_protocol_development" in categories
        or "xrp_ledger_tokenization_development" in categories
        or "crypto_ecosystem_action" in categories
        or "legislative_digital_asset_action" in categories
        or "direct_ripple_institutional_action" in categories
        or "financial_infrastructure_disruption" in categories
        or "institutional_bank_charter_action" in categories
    )

    score = 0
    reasons: list[str] = []
    signals: list[str] = [f"category:{category}" for category in categories]
    groups = (("high", "high_keyword"), ("medium", "medium_keyword"),
              ("context", "context_keyword"))
    for group, weight_key in groups:
        hits = [term for term in keywords[group] if _contains(combined, term)]
        # High terms are meaningful only alongside a configured direct entity.
        # Bare regulatory acronyms never qualify an otherwise generic story.
        if group == "high" and not direct:
            hits = []
        if group == "medium":
            hits = [term for term in hits if term.casefold() not in {"sec", "cftc"}]
            if not topical:
                hits = []
        if group == "context" and not topical:
            hits = []
        if hits:
            points = weights[weight_key]
            score += points
            reasons.append(f"{group} keyword(s) {', '.join(hits)} (+{points})")
            signals.extend(f"keyword:{group}:{hit}" for hit in hits)

    if "legislative_catalyst" in categories:
        points = weights.get("legislative_catalyst_bonus", 20)
        score += points
        reasons.append(f"market-structure bill catalyst: vote, deal, passage or expiry (+{points})")
        signals.append("topic:legislative_catalyst")

    if "xrp_protocol_development" in categories:
        points = weights["technical_protocol_bonus"]
        score += points
        reasons.append(f"XRP Ledger protocol/validator change (+{points})")
        signals.append("topic:xrp_protocol_development")

    if "xrp_ledger_tokenization_development" in categories:
        points = weights["xrp_ledger_tokenization_bonus"]
        score += points
        reasons.append(f"XRP Ledger tokenized fund/share development (+{points})")
        signals.append("topic:xrp_ledger_tokenization_development")

    if "xrp_real_world_finance" in categories:
        points = weights["xrp_ledger_tokenization_bonus"]
        score += points
        reasons.append(f"XRP used in real-world financing (collateral, escrow, lending) (+{points})")
        signals.append("topic:xrp_real_world_finance")

    if direct and names_fund_access(item.title, str(getattr(item, "source", "") or "")):
        points = weights["xrp_ledger_tokenization_bonus"]
        score += points
        reasons.append(f"XRP fund access at a broker, bank or adviser (+{points})")
        signals.append("topic:xrp_fund_access")

    action_bonus_categories = {
        "crypto_ecosystem_action",
        "relevant_regulatory_digital_asset_payments",
        "government_digital_asset_action",
        "institutional_digital_asset_payment",
        "institutional_tokenization_action",
        "legislative_digital_asset_action",
        "direct_ripple_institutional_action",
        "financial_infrastructure_disruption",
        "institutional_bank_charter_action",
    }
    matched_action_categories = action_bonus_categories.intersection(categories)
    if matched_action_categories:
        points = weights["crypto_ecosystem_action_bonus"]
        score += points
        reasons.append(f"material digital-asset, institutional, policy, or infrastructure action (+{points})")
        signals.extend(f"topic:{category}" for category in sorted(matched_action_categories))

    if topical and item.source_quality == "primary":
        points = weights["primary_source_bonus"]
        score += points
        reasons.append(f"primary source authority for relevant topic (+{points})")
        signals.append("source_quality:primary")

    if institutional_relevance and item.source_quality == "primary":
        points = weights["institutional_source_bonus"]
        score += points
        reasons.append(f"institutional source relevance bonus (+{points})")
        signals.append("source_quality:institutional")

    if direct and len(item.detected_entities) > 1:
        points = weights["multiple_entity_bonus"]
        score += points
        reasons.append(f"{len(item.detected_entities)} detected entities alongside direct XRP/Ripple signal (+{points})")
        signals.extend(f"entity:{entity}" for entity in item.detected_entities)

    title_hits = [term for group, _ in groups for term in keywords[group]
                  if _contains(item.title, term)]
    title_hits = [term for term in title_hits if topical and (direct or term.casefold() not in {"sec", "cftc"})]
    if title_hits:
        title_hits = list(dict.fromkeys(title_hits))
        points = weights["title_match_bonus"]
        score += points
        reasons.append(f"title keyword(s) {', '.join(title_hits)} (+{points})")
        signals.extend(f"title:{term}" for term in title_hits)

    # The feed is about XRP: a story that names XRP, XRPL, Ripple or RLUSD in its headline
    # (and is about it, per entity detection) gets a small lift, so stories such as a new
    # XRP yield product or retired XRP payment routes that scored 27 clear the 30 bar.
    # Generic or opinion headlines that name XRP still need other signals to pass.
    headline_terms = [term for term in keywords["high"] if _contains(item.title, term)]
    if direct and headline_terms and _HEADLINE_ACTION.search(item.title):
        points = weights.get("direct_headline_bonus", 5)
        score += points
        reasons.append(f"XRP/Ripple named in the headline (+{points})")
        signals.append("title:direct_entity")

    item.relevance_score = min(100, score)
    item.score_reasons = reasons
    item.score_signals = signals
    item.relevance_categories = categories
    return item.relevance_score, reasons
