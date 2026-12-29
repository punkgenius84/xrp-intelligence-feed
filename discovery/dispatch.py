from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from discovery.courtlistener_dockets import CourtListenerRecapDiscovery, validate_courtlistener_source
from discovery.frbservices_press import FRBServicesPressDiscovery, validate_frbservices_source
from discovery.sec_fulltext import SECEdgarFullTextDiscovery, validate_sec_fulltext_source
from discovery.xrpl_amendments import XRPLAmendmentsDiscovery, validate_xrpl_amendments_source
from discovery.base import DiscoveryResult, DiscoveryStrategy
from discovery.bny_rss import BNYRSSDiscovery, validate_bny_source
from discovery.bis_media_releases import BISMediaReleasesDiscovery, validate_bis_source
from discovery.cftc_rss import CFTCRSSDiscovery, validate_cftc_source
from discovery.cftc_events import CFTCEventsDiscovery, validate_cftc_events_source
from discovery.cftc_product_filings import (CFTCProductFilingsDiscovery,
                                           validate_cftc_products_source)
from discovery.patent_gazette import PatentGazetteDiscovery, validate_patent_gazette_source
from discovery.fed_master_account import FedAccountRequestsDiscovery, validate_fed_account_source
from discovery.nydfs import NYDFSDiscovery, validate_nydfs_source
from discovery.xrpl_network import XRPLNetworkDiscovery, validate_xrpl_network_source
from discovery.xrpl_releases import XRPLReleasesDiscovery, validate_xrpl_releases_source
from discovery.xrpl_supply import XRPLSupplyDiscovery, validate_xrpl_supply_source
from discovery.institutional_press import InstitutionalPressDiscovery, validate_institutional_source
from discovery.federal_register import (FederalRegisterDiscovery,
                                         validate_federal_register_source)
from discovery.federal_reserve_rss import FederalReserveRSSDiscovery, validate_federal_reserve_source
from discovery.fdic_press_releases import FDICPressReleasesDiscovery, validate_fdic_source
from discovery.fincen_press_releases import (FinCENPressReleasesDiscovery,
                                              validate_fincen_source)
from discovery.treasury_press_releases import (TreasuryPressReleasesDiscovery,
                                                validate_treasury_source)
from discovery.ofac_recent_actions import (OFACRecentActionsDiscovery,
                                           validate_ofac_source)
from discovery.occ_issuances import OCCYearlyIssuancesDiscovery, validate_occ_source
from discovery.sec_edgar import SECEdgarDiscovery, validate_sec_source
from discovery.sec_press_releases import SECPressReleasesRSSDiscovery, validate_sec_press_source
from discovery.doj_news_api import DOJNewsAPIDiscovery, validate_doj_source
from discovery.ecb_rss import ECBRSSDiscovery, validate_ecb_source
from discovery.bank_of_canada_rss import BankOfCanadaRSSDiscovery, validate_bank_of_canada_source
from discovery.canada_gazette_rss import CanadaGazetteRSSDiscovery, validate_canada_gazette_source
from discovery.bank_of_england_rss import BankOfEnglandRSSDiscovery, validate_bank_of_england_source
from discovery.ripple_press_center import RipplePressCenterDiscovery, validate_ripple_source
from discovery.xrpl_blog import XRPLBlogDiscovery, validate_xrpl_source
from discovery.white_house_actions import WhiteHouseActionsDiscovery, validate_white_house_source
from discovery.google_news_fund_access import FundAccessDiscovery, validate_fund_access_source
from discovery.google_news_official_rss import GoogleNewsOfficialRSSDiscovery, validate_google_news_source
from discovery.sgpc_api import SGPCMediaReleasesDiscovery, validate_sgpc_source


class DiscoveryRegistryError(ValueError):
    """Raised when discovery source configuration is invalid."""


class DiscoveryDispatchError(ValueError):
    """Raised when a configured discovery strategy has no implementation."""


def validate_discovery_sources(payload: object) -> list[dict[str, Any]]:
    if (not isinstance(payload, dict) or set(payload) != {"schema_version", "sources"}
            or payload.get("schema_version") != 1 or not isinstance(payload.get("sources"), list)):
        raise DiscoveryRegistryError("Discovery registry must contain schema_version 1 and a sources list")
    result = []
    seen: set[str] = set()
    for index, source in enumerate(payload["sources"]):
        label = f"sources[{index}]"
        if not isinstance(source, dict):
            raise DiscoveryRegistryError(f"{label} must be an object")
        method = source.get("discovery_method")
        validator = {
            "institutional_press_html": validate_institutional_source,
            "bny_rss": validate_bny_source,
            "ecb_rss": validate_ecb_source,
            "bank_of_canada_rss": validate_bank_of_canada_source,
            "canada_gazette_rss": validate_canada_gazette_source,
            "bank_of_england_rss": validate_bank_of_england_source,
            "sec_submissions": validate_sec_source,
            "sec_press_releases_rss": validate_sec_press_source,
            "federal_register_api": validate_federal_register_source,
            "federal_reserve_rss": validate_federal_reserve_source,
            "bis_media_releases": validate_bis_source,
            "ofac_recent_actions_html": validate_ofac_source,
            "cftc_rss": validate_cftc_source,
            "cftc_events_html": validate_cftc_events_source,
            "cftc_product_filings_html": validate_cftc_products_source,
            "uspto_patent_gazette_html": validate_patent_gazette_source,
            "fed_account_requests_csv": validate_fed_account_source,
            "nydfs_pages_html": validate_nydfs_source,
            "xrpl_network_rpc": validate_xrpl_network_source,
            "xrpl_releases_atom": validate_xrpl_releases_source,
            "xrpl_supply_rpc": validate_xrpl_supply_source,
            "fincen_press_releases": validate_fincen_source,
            "fdic_press_releases": validate_fdic_source,
            "treasury_press_releases": validate_treasury_source,
            "occ_yearly_issuances": validate_occ_source,
            "white_house_actions_html": validate_white_house_source,
            "doj_press_releases_api": validate_doj_source,
            "ripple_press_center_html": validate_ripple_source,
            "xrpl_blog_html": validate_xrpl_source,
            "google_news_official_rss": validate_google_news_source,
            "google_news_fund_access": validate_fund_access_source,
            "sgpc_media_releases_api": validate_sgpc_source,
            "sec_edgar_fulltext": validate_sec_fulltext_source,
            "xrpl_amendments_rpc": validate_xrpl_amendments_source,
            "courtlistener_recap_search": validate_courtlistener_source,
            "frbservices_press_html": validate_frbservices_source,
        }.get(method)
        if validator is None:
            raise DiscoveryRegistryError(f"{label}: unsupported discovery_method {method!r}")
        try:
            validator(source)
        except ValueError as exc:
            raise DiscoveryRegistryError(f"{label}: {exc}") from exc
        source_id = source["source_id"]
        if source_id in seen:
            raise DiscoveryRegistryError(f"duplicate discovery source_id: {source_id}")
        seen.add(source_id)
        result.append(source)
    return result


def load_discovery_sources(path: str | Path = "config/discovery_sources.json") -> list[dict[str, Any]]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DiscoveryRegistryError(f"Cannot load discovery registry {path}: {exc}") from exc
    return validate_discovery_sources(payload)


def create_strategy(source: dict[str, Any], **kwargs: Any) -> DiscoveryStrategy:
    method = source.get("discovery_method")
    if method == "institutional_press_html":
        return InstitutionalPressDiscovery(source, **kwargs)
    if method == "bny_rss":
        return BNYRSSDiscovery(source, **kwargs)
    if method == "ecb_rss":
        return ECBRSSDiscovery(source, **kwargs)
    if method == "bank_of_canada_rss":
        return BankOfCanadaRSSDiscovery(source, **kwargs)
    if method == "canada_gazette_rss":
        return CanadaGazetteRSSDiscovery(source, **kwargs)
    if method == "bank_of_england_rss":
        return BankOfEnglandRSSDiscovery(source, **kwargs)
    if method == "sec_submissions":
        return SECEdgarDiscovery(source, **kwargs)
    if method == "sec_press_releases_rss":
        return SECPressReleasesRSSDiscovery(source, **kwargs)
    if method == "federal_register_api":
        return FederalRegisterDiscovery(source, **kwargs)
    if method == "federal_reserve_rss":
        return FederalReserveRSSDiscovery(source, **kwargs)
    if method == "bis_media_releases":
        return BISMediaReleasesDiscovery(source, **kwargs)
    if method == "ofac_recent_actions_html":
        return OFACRecentActionsDiscovery(source, **kwargs)
    if method == "cftc_rss":
        return CFTCRSSDiscovery(source, **kwargs)
    if method == "cftc_events_html":
        return CFTCEventsDiscovery(source, **kwargs)
    if method == "cftc_product_filings_html":
        return CFTCProductFilingsDiscovery(source, **kwargs)
    if method == "uspto_patent_gazette_html":
        return PatentGazetteDiscovery(source, **kwargs)
    if method == "fed_account_requests_csv":
        return FedAccountRequestsDiscovery(source, **kwargs)
    if method == "nydfs_pages_html":
        return NYDFSDiscovery(source, **kwargs)
    if method == "xrpl_network_rpc":
        return XRPLNetworkDiscovery(source, **kwargs)
    if method == "xrpl_releases_atom":
        return XRPLReleasesDiscovery(source, **kwargs)
    if method == "xrpl_supply_rpc":
        return XRPLSupplyDiscovery(source, **kwargs)
    if method == "fincen_press_releases":
        return FinCENPressReleasesDiscovery(source, **kwargs)
    if method == "fdic_press_releases":
        return FDICPressReleasesDiscovery(source, **kwargs)
    if method == "treasury_press_releases":
        return TreasuryPressReleasesDiscovery(source, **kwargs)
    if method == "occ_yearly_issuances":
        return OCCYearlyIssuancesDiscovery(source, **kwargs)
    if method == "white_house_actions_html":
        return WhiteHouseActionsDiscovery(source, **kwargs)
    if method == "doj_press_releases_api":
        return DOJNewsAPIDiscovery(source, **kwargs)
    if method == "ripple_press_center_html":
        return RipplePressCenterDiscovery(source, **kwargs)
    if method == "xrpl_blog_html":
        return XRPLBlogDiscovery(source, **kwargs)
    if method == "google_news_official_rss":
        return GoogleNewsOfficialRSSDiscovery(source, **kwargs)
    if method == "google_news_fund_access":
        return FundAccessDiscovery(source, **kwargs)
    if method == "sgpc_media_releases_api":
        return SGPCMediaReleasesDiscovery(source, **kwargs)
    if method == "sec_edgar_fulltext":
        return SECEdgarFullTextDiscovery(source, **kwargs)
    if method == "xrpl_amendments_rpc":
        return XRPLAmendmentsDiscovery(source, **kwargs)
    if method == "courtlistener_recap_search":
        return CourtListenerRecapDiscovery(source, **kwargs)
    if method == "frbservices_press_html":
        return FRBServicesPressDiscovery(source, **kwargs)
    raise DiscoveryDispatchError(
        f"Unsupported discovery_method {method!r} for {source.get('source_id', 'unknown source')}"
    )


def collect_source(source: dict[str, Any], state: dict[str, Any] | None = None,
                   **kwargs: Any) -> DiscoveryResult:
    return create_strategy(source, **kwargs).collect(state)
