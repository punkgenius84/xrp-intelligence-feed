from datetime import datetime, timedelta, timezone

import pytest

from discovery.dispatch import load_discovery_sources
from discovery.http import DiscoveryHttpError, HttpResponse
from discovery.normalization import normalize_candidate
from discovery.nydfs import LETTERS, NEWSROOM, NYDFS_KEY, NYDFS_SOURCE_ID, ORDERS, NYDFSDiscovery
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality

SOURCE = next(s for s in load_discovery_sources() if s["source_id"] == NYDFS_SOURCE_ID)
NOW = datetime(2026, 11, 13, 15, tzinfo=timezone.utc)
PR = "/reports_and_publications/press_releases/"


# Markup copied from the live pages on December 27, 2026.
def card(slug, title, stamp):
    return (f'<h3 class="listing-view__card-headline"><span class="field field--name-title"><a href="{PR}{slug}" '
            f'hreflang="en">{title}</a></span></h3><div class="listing-view__card-date results-date">'
            f'<span class="results-date-day"><time datetime="{stamp}" class="datetime">x</time></span></div>'
            f'<a class="listing-view__card-cta links inline" href="{PR}{slug}"> Learn More </a>')


def row(day, cell, category):
    return f"<tr><td>{day}</td><td>{cell}</td><td>{category}</td></tr>"


def letter(day, slug, title, category):
    return row(day, f'<a href=" /industry_guidance/industry_letters/{slug}" target="_blank">{title}</a>', category)


def order(day, slug, company, category="Banks and Trusts"):
    return row(day, f'&nbsp; Department of Financial Services Issues <a href="/industry-guidance/enforcement-discipline/'
                    f'{slug}">Consent Order to {company}</a>', category)


def release(*paragraphs):
    return "<html><main>" + "".join(f"<p>{p}</p>" for p in paragraphs) + "</main></html>"


FILLER = "The Department supervises insurers, banks and other companies doing business in New York State. " * 4
AD_TITLE = "New York State Department of Financial Services Issues New Guidance Regarding Virtual Currency Advertising"
INSURANCE = card("pr20261110", "Governor Hochul Cuts Car Insurance Hikes", "2026-11-10T09:00:00-05:00")
ADS = card("pr20261112", AD_TITLE, "2026-11-12T09:25:12-05:00")
OLD_LETTER = letter("2026-11-04", "il20261104", "Virtual Currency Notice From Last Week", "Virtual Currency")
CRYPTOGRAPHY = letter("2026-11-11", "il20261111", "Cybersecurity Advisory: Transitioning to Post-Quantum Cryptography", "Cybersecurity")
OTHER_ORDER = order("2026-11-10", "ea1", "Rocket Mortgage, LLC")


class Http:
    def __init__(self, news=INSURANCE, letters=OLD_LETTER + CRYPTOGRAPHY, orders=OTHER_ORDER, pages=None):
        self.pages = {NEWSROOM: news, LETTERS: letters, ORDERS: orders,
                      "https://www.dfs.ny.gov" + PR + "pr20261110": release(FILLER), **(pages or {})}
        self.calls = []

    def get(self, url, **_):
        self.calls.append(url)
        if url not in self.pages:
            raise DiscoveryHttpError("no", kind="http_error", status_code=404)
        return HttpResponse(200, {}, self.pages[url].encode(), url)


def run(http, state=None, now=NOW):
    result = NYDFSDiscovery(SOURCE, http=http, now=lambda: now).collect(state)
    return result, {"sources": {NYDFS_SOURCE_ID: {"pagination": result.pagination}}}


def score(candidate):
    item = normalize_candidate(candidate)
    detect_entities(item)
    classify_source_quality(item)
    return score_relevance(item)[0]


def test_insurance_mortgage_cryptography_and_old_items_are_ignored_and_pages_read_once():
    http = Http()
    result, state = run(http)
    assert result.status == "success" and not result.candidates and len(http.calls) == 4
    run(again := Http(), state)
    assert again.calls == [NEWSROOM, LETTERS, ORDERS]


def test_release_wins_over_the_letter_it_announces():
    body = release(AD_TITLE, "Acting Superintendent Kaitlin Asrow today issued guidance for virtual currency entities. " * 4)
    http = Http(news=ADS + INSURANCE, letters=letter(
        "2026-11-12", "il20261110", "Guidance for Virtual Currency Businesses on Advertising and Marketing", "Virtual Currency"),
        pages={"https://www.dfs.ny.gov" + PR + "pr20261112": body})
    result, state = run(http)
    (item,) = result.candidates
    assert item.title == AD_TITLE and item.url.endswith("/pr20261112")
    assert item.published_at == datetime(2026, 11, 12, 14, 25, 12, tzinfo=timezone.utc)
    assert "Acting Superintendent Kaitlin Asrow today issued guidance" in item.summary and score(item) >= 30
    # The text is remembered, so the next run lists the same item without opening it again.
    result, _ = run(later := Http(news=ADS + INSURANCE), state, NOW + timedelta(minutes=30))
    assert [c.summary for c in result.candidates][0].startswith("Press release from") and len(later.calls) == 3


def test_release_about_crypto_only_in_its_text_is_found():
    text = "The company let customers trade virtual currency. Its virtual currency license required stablecoin reserves. " * 3
    http = Http(news=card("pr20261112", "DFS Secures $50 Million Settlement With a Trust Company", "2026-11-12T09:00:00-05:00"),
                pages={"https://www.dfs.ny.gov" + PR + "pr20261112": release(text)})
    (item,) = run(http)[0].candidates
    assert "Settlement" in item.title and score(item) >= 30


def test_letters_and_orders_post_on_their_own():
    result, _ = run(Http(letters=letter("2026-11-11", "il2", "Guidance on the Issuance of U.S. Dollar-Backed Stablecoins", "Virtual Currency"),
                         orders=OTHER_ORDER + order("2026-11-11", "ea2", "Paxos Trust Company, LLC")))
    titles = sorted(c.title for c in result.candidates)
    assert titles == [
        "New York State Department of Financial Services Issues Consent Order to Paxos Trust Company, LLC",
        "New York State Department of Financial Services issues letter: Guidance on the Issuance of U.S. Dollar-Backed Stablecoins"]
    assert all(score(c) >= 30 for c in result.candidates)


def test_unread_release_is_tried_again():
    http = Http(news=card("pr20261112", "DFS Announces a Settlement", "2026-11-12T09:00:00-05:00"))
    result, state = run(http)
    assert result.status == "partial" and not result.candidates and state["sources"][NYDFS_SOURCE_ID]["pagination"][NYDFS_KEY] == {"verdicts": {}}
    http.pages["https://www.dfs.ny.gov" + PR + "pr20261112"] = release("Virtual currency, stablecoin and blockchain rules. " * 10)
    assert run(http, state)[0].candidates


@pytest.mark.parametrize("news, status", [("<html>new design</html>", "partial"), (None, "partial")])
def test_changed_or_missing_page_is_reported(news, status):
    http = Http()
    if news is None:
        del http.pages[NEWSROOM]
    else:
        http.pages[NEWSROOM] = news
    result, _ = run(http)
    assert result.status == status and "Newsroom" in result.errors[0]
    http.pages = {}
    assert run(http)[0].status == "failed"


def test_links_to_other_sites_are_ignored():
    http = Http(letters=row("2026-11-12", '<a href="https://evil.example/il">Virtual Currency Notice</a>', "Virtual Currency"))
    assert not run(http)[0].candidates
