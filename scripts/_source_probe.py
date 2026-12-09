import sys; sys.path.insert(0, ".")
from discovery.dispatch import load_discovery_sources, collect_source
src = {r["source_id"]: r for r in load_discovery_sources()}
r = collect_source(src["frbservices-press-releases"], {})
print(f"## frbservices: status={r.status} candidates={len(r.candidates)} errors={r.errors[:3]}")
for c in r.candidates: print("   ", c.published_at.date(), "|", c.title[:110], "|", c.url)
