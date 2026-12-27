"""Temporary: run the patent watch over whole real issues from a runner. Removed before merge."""
import json, re, sys, time
sys.path.insert(0, ".")
from datetime import datetime, timezone
from discovery import patent_gazette as pg
src = next(s for s in json.load(open("config/discovery_sources.json"))["sources"] if s["source_id"] == pg.PATENT_SOURCE_ID)
issue, now = sys.argv[1], datetime.fromisoformat(sys.argv[1] + "T20:00:00+00:00")
from datetime import date, timedelta
state = {"sources": {pg.PATENT_SOURCE_ID: {"pagination": {"patent_gazette": {"issue": (date.fromisoformat(issue) - timedelta(days=7)).isoformat(), "last": 1, "complete": True}}}}}
stats = {"n": 0, "noclaim": 0, "noowner": 0, "chain": 0, "family": 0}; shown = {}
orig = pg.parse_patent_record
def spy(page):
    r = orig(page); stats["n"] += 1
    stats["noclaim"] += not r["claim"]; stats["noowner"] += not r["owner"]; stats["family"] += bool(r["family"])
    stats["chain"] += bool(re.search(r"(?i)blockchain|cryptocurr|distributed ledger", r["claim"]))
    if re.search(r"(?i)ripple|\bxrp", page): print("MENTION", r["number"], r["owner"], [m.group(0) for m in re.finditer(r"(?is).{50}(?:ripple|\bxrp).{50}", page)][:3])
    k = r["family"] or ("prov" if "rovisional" in page else "none")
    if k not in shown and (r["family"] or k == "prov"):
        shown[k] = 1; print("FAMILY", k, r["number"], r["owner"], r["filed"], r["family_since"], re.findall(r"(?s)<td[^>]*table_data[^>]*>(?:(?!</td>).)*(?:ontinuation|ivision|rovisional)(?:(?!</td>).)*</td>", page)[:1])
    return r
pg.parse_patent_record = spy
t0 = time.time()
while time.time() - t0 < 420:
    r = pg.PatentGazetteDiscovery(src, now=lambda: now).collect(state)
    print(r.status, r.errors[:3])
    for c in r.candidates: print("  POST:", c.title, "\n   ", c.summary, "\n   ", c.url, c.source_native_metadata)
    if not r.pagination: break
    state["sources"][pg.PATENT_SOURCE_ID]["pagination"] = r.pagination
    if r.pagination["patent_gazette"]["complete"]: break
print(stats, round(time.time() - t0), "s")
r = pg.PatentGazetteDiscovery(src, now=lambda: now).collect(state); print("again:", r.status, r.errors)
