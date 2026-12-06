import sys; sys.path.insert(0, ".")
from discovery.dispatch import load_discovery_sources
from discovery.fdic_press_releases import FDICPressReleasesDiscovery as FDIC
src = {r["source_id"]: r for r in load_discovery_sources()}
st = {"sources": {"fdic-press-releases": {"pagination": {"fdic_press_releases": {
    "boundary_id": "2026/fdic-publishes-july-enforcement-actions", "deep_page_hint": 50, "frontier_status": "active"}}}}}
r = FDIC(src["fdic-press-releases"]).collect(st)
print(f"## fdic: status={r.status} candidates={len(r.candidates)} errors={r.errors}")
for c in r.candidates[:8]: print("   ", repr(c.title[:110]))
