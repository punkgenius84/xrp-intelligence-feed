import sys; sys.path.insert(0, ".")
from discovery.dispatch import load_discovery_sources
from discovery.fdic_press_releases import FDICPressReleasesDiscovery as FDIC
from discovery.bank_of_canada_rss import BankOfCanadaRSSDiscovery as BOC
from discovery.canada_gazette_rss import CanadaGazetteRSSDiscovery as CG
from discovery.institutional_press import InstitutionalPressDiscovery as IP
src = {r["source_id"]: r for r in load_discovery_sources()}
def show(name, r):
    print(f"## {name}: status={r.status} candidates={len(r.candidates)} errors={r.errors[:3]}")
    for c in r.candidates[:6]:
        print("   ", c.published_at.date() if c.published_at else None, "|", c.title[:100], "|", c.url)
show("bank-of-canada", BOC(src["bank-of-canada-press-releases"]).collect())
show("canada-gazette", CG(src["canada-gazette-part-i"]).collect())
show("bnm", IP(src["bnm-press-releases"]).collect())
st = {"sources": {"fdic-press-releases": {"pagination": {"fdic_press_releases": {
    "boundary_id": "2026/fdic-publishes-july-enforcement-actions", "deep_page_hint": 50, "frontier_status": "active"}}}}}
r = FDIC(src["fdic-press-releases"]).collect(st); show("fdic (live state, hint 50)", r); print("   progress:", r.pagination.get("fdic_press_releases"))
