from datetime import datetime, timezone

from intelligence.deduplication import deduplicate
from models import NewsItem

WHEN = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def news(title, url, source, source_id):
    return NewsItem(title=title, url=url, source=source, source_id=source_id, summary="",
                    published_at=WHEN, collected_at=WHEN)


def test_publisher_feed_copy_and_google_news_copy_collapse_and_direct_link_wins():
    direct = news("Ripple CEO says firm moving faster to make XRP quantum-safe",
                  "https://www.theblock.co/news/ripple-quantum", "The Block", "theblock-rss")
    google = news("Ripple CEO says firm moving faster to make XRP quantum-safe - The Block",
                  "https://news.google.com/rss/articles/CBMiXYZ", "The Block", "theblock-google-news-discovery")
    domain = news("Ripple CEO says firm moving faster to make XRP quantum-safe - theblock.co",
                  "https://news.google.com/rss/articles/CBMiABC", "The Block", "other-discovery")
    fresh, _ = deduplicate([direct, google, domain])
    assert fresh == [direct]
    assert direct.url.startswith("https://www.theblock.co/")
    assert set(direct.duplicate_sources) == {"theblock-google-news-discovery", "other-discovery"}


def test_different_headlines_with_suffixes_stay_separate():
    a = news("Ripple partners with Yapi Kredi on institutional custody - Cointelegraph",
             "https://news.google.com/a", "Cointelegraph", "g1")
    b = news("Ripple's lending plan moves closer to tapping XRP Ledger stablecoins - Cointelegraph",
             "https://news.google.com/b", "Cointelegraph", "g2")
    fresh, _ = deduplicate([a, b])
    assert len(fresh) == 2


def test_parallel_rss_collection_keeps_order_and_isolates_failures(monkeypatch, tmp_path):
    import main
    from collectors.rss import CollectionReport, FeedCollectionError

    class FakeCollector:
        def __init__(self, source):
            self.source = source
            self.last_report = CollectionReport(source["source_id"], source["name"], "not_started")

        def collect(self):
            if self.source["source_id"] == "down":
                raise FeedCollectionError("down: request timed out", status="timeout")
            self.last_report = CollectionReport(self.source["source_id"], self.source["name"], "ok", 1)
            return [news(f"Headline number one from {self.source['source_id']} about XRP payments",
                         f"https://{self.source['source_id']}.test/a", self.source["name"], self.source["source_id"])]

    monkeypatch.setattr(main, "RSSCollector", FakeCollector)
    sources = [{"source_id": sid, "name": sid, "collection_type": "rss"} for sid in ("first", "down", "third")]
    captured = {}

    def stop_after_collection(items, *args, **kwargs):
        captured["ids"] = [item.source_id for item in items]
        raise SystemExit

    monkeypatch.setattr(main, "deduplicate", stop_after_collection)
    try:
        main.run_pipeline(sources=sources, state=main.JsonState(tmp_path / "seen.json"))
    except SystemExit:
        pass
    assert captured["ids"][:2] == ["first", "third"]


def test_story_seen_via_google_news_in_an_earlier_run_is_not_reposted_from_publisher_feed():
    google = news("BlackRock opens tokenized money market fund for Hong Kong investors - cointelegraph.com",
                  "https://news.google.com/rss/articles/CBMiQQQ", "Cointelegraph", "cointelegraph-google-news")
    _, seen = deduplicate([google])  # run 1 (old state written by the Google path)
    direct = news("BlackRock opens tokenized money market fund for Hong Kong investors",
                  "https://cointelegraph.com/news/blackrock-hk-fund?utm_source=rss_feed", "Cointelegraph", "cointelegraph-rss")
    fresh, _ = deduplicate([direct], seen)  # run 2: official feed copy
    assert fresh == []


def test_story_seen_via_publisher_feed_first_is_not_reposted_from_google_later():
    direct = news("DBS and Kinexys launch 24/7 tokenized deposit interoperability",
                  "https://www.coindesk.com/business/dbs-kinexys", "CoinDesk", "coindesk-rss")
    _, seen = deduplicate([direct])
    google = news("DBS and Kinexys launch 24/7 tokenized deposit interoperability - CoinDesk",
                  "https://news.google.com/rss/articles/CBMiRRR", "CoinDesk", "coindesk-google-news")
    fresh, _ = deduplicate([google], seen)
    assert fresh == []


def test_state_written_before_this_change_still_blocks_reposts():
    # Old code stored only the suffixed headline key + url/title fingerprint.
    for title_suffix, source, url in [(" - cointelegraph.com", "Cointelegraph", "https://cointelegraph.com/news/x"),
                                      (" - CoinDesk", "CoinDesk", "https://www.coindesk.com/x"),
                                      (" - The Block", "The Block", "https://www.theblock.co/post/x")]:
        base = "Ripple's lending plan moves closer to tapping XRP Ledger's stablecoins"
        google = news(base + title_suffix, "https://news.google.com/rss/articles/CBMiOLD", source, "g")
        old_state = {google.fingerprint, google.event_fingerprint}
        direct = news(base, url, source, "direct-rss")
        fresh, _ = deduplicate([direct], old_state)
        assert fresh == [], title_suffix
