import sys; sys.path.insert(0, ".")
from discovery.dispatch import load_discovery_sources
from discovery.google_news_official_rss import GoogleNewsOfficialRSSDiscovery as G
src = {r["source_id"]: r for r in load_discovery_sources()}
r = G(src["frbservices-google-news-discovery"]).collect()
print(f"## frbservices: status={r.status} candidates={len(r.candidates)} errors={r.errors[:3]}")
for c in sorted(r.candidates, key=lambda c: c.published_at or 0, reverse=True)[:10]:
    print("   ", c.published_at.date() if c.published_at else None, "|", c.title[:110], "|", c.url[:80])
