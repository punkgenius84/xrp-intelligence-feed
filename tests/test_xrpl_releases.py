from datetime import datetime, timedelta, timezone

from discovery.dispatch import load_discovery_sources
from discovery.http import HttpResponse
from discovery.xrpl_releases import RELEASES_SOURCE_ID, XRPLReleasesDiscovery

SOURCE = next(s for s in load_discovery_sources() if s["source_id"] == RELEASES_SOURCE_ID)
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def entry(tag, updated, notes):
    return (f"<entry><id>tag:github.com,2008:Repository/2724167/{tag}</id><updated>{updated}</updated>"
            f"<title>{tag}</title><content type=\"html\">{notes}</content></entry>")


# Shortened from the real feed, December 27, 2026.
CHANGELOG = ("&lt;h2&gt;What&#39;s Changed&lt;/h2&gt;&lt;ul&gt;&lt;li&gt;See &lt;a href=&quot;"
             "https://xrpl.org/blog/2026/xrpld-3.5.0&quot;&gt;our blog post&lt;/a&gt;.&lt;/li&gt;&lt;/ul&gt;"
             "&lt;h3&gt;Unfiltered Changes&lt;/h3&gt;&lt;ul&gt;&lt;li&gt;feat: Support key rotation in "
             "MPTokenIssuanceSet by &lt;a&gt;@yinyiqian1&lt;/a&gt; in #7915&lt;/li&gt;&lt;li&gt;ci: bump actions "
             "by @dependabot in #8180&lt;/li&gt;&lt;/ul&gt;")
EMERGENCY = ("&lt;p&gt;Version 3.4.1 of xrpld is now available. This emergency release is for "
             "security-sensitive issues.&lt;/p&gt;&lt;p&gt;See https://xrpl.org/blog/2026/vulnerabilitydisclosurereport&lt;/p&gt;")


def collect(*entries, now=NOW):
    feed = f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{"".join(entries)}</feed>'.encode()

    class Http:
        def get(self, url, **_):
            return HttpResponse(200, {}, feed, url)
    return XRPLReleasesDiscovery(SOURCE, http=Http(), now=lambda: now).collect({})


def test_finished_version_posts_with_the_blog_link():
    result = collect(entry("3.5.0", "2026-12-04T22:22:15Z", CHANGELOG),
                     entry("3.5.1-rc1", "2026-12-04T22:22:15Z", CHANGELOG),
                     entry("3.6.0-b2", "2026-12-04T22:22:15Z", CHANGELOG),
                     entry("3.5.0-custom-7", "2026-12-04T15:05:37Z", CHANGELOG))
    (item,) = result.candidates
    assert result.status == "success" and item.title == "XRP Ledger server software xrpld 3.5.0 released"
    assert item.url == "https://xrpl.org/blog/2026/xrpld-3.5.0"
    assert "Changes include: Support key rotation in MPTokenIssuanceSet." in item.summary
    assert "need a validator vote" in item.summary and "upgrade promptly" not in item.summary


def test_emergency_release_says_so_and_links_the_release_page():
    (item,) = collect(entry("3.4.1", "2026-12-04T00:04:48Z", EMERGENCY)).candidates
    assert "upgrade promptly" in item.summary and "validator vote" not in item.summary
    assert item.url == "https://github.com/XRPLF/xrpld/releases/tag/3.4.1"


def test_old_releases_are_not_news_and_a_broken_feed_fails():
    result = collect(entry("3.5.0", "2026-12-04T22:22:15Z", CHANGELOG), now=NOW + timedelta(days=20))
    assert result.status == "success" and not result.candidates
    assert collect().status == "failed"
    assert collect("<entry>").status == "failed"
