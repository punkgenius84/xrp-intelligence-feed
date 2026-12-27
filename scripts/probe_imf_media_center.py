"""Temporary live rehearsal on a scratch branch. Never merged."""
import json, sys, time, traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discovery.dispatch import load_discovery_sources, create_strategy
from discovery.normalization import normalize_candidate
from intelligence.entities import detect_entities
from intelligence.source_quality import classify_source_quality
from intelligence.relevance import score_relevance
S = {s["source_id"]: s for s in load_discovery_sources()}
NOW = datetime.now(timezone.utc)
def st(i, key, value): return {"sources": {i: {"pagination": {key: value}}}}
def go(label, i, state=None, **change):
    t = time.time()
    try:
        r = create_strategy({**S[i], **change}).collect(state or {})
    except Exception:
        print("CRASH", label, traceback.format_exc()[-800:]); return None
    print(f"\n=== {label}: {r.status} {len(r.candidates)} candidate(s) {time.time()-t:.1f}s errors={r.errors}")
    print("   state", json.dumps(r.pagination)[:700])
    for c in r.candidates:
        c = normalize_candidate(c); detect_entities(c); classify_source_quality(c); n, _ = score_relevance(c)
        print(f"   [{n}] {c.published_at:%Y-%m-%d %H:%M} {c.title}\n        {c.url}\n        {c.summary[:700]}")
    return r
F, N, R, X, Y = "fed-master-account-requests", "nydfs-crypto", "xrpl-server-releases", "xrpl-network-status", "xrpl-supply"
go("fed first run", F)
go("fed as if it was Withdrawn", F, st(F, "fed_account_requests", {"entries": {"3/18/2025": {"name": "STANDARD CUSTODY & TRUST CO. LLC", "submitted": "3/18/2025", "status": "Withdrawn", "action_date": "", "tier": "Tier 3", "district": "New York"}}, "events": []}))
go("nydfs first run", N); go("nydfs 30 days", N, lookback_days=30)
go("releases first run", R); go("releases 30 days", R, lookback_days=30)
r = go("network first run", X)
if r:
    p = r.pagination["xrpl_network"]
    go("network half an hour later", X, st(X, "xrpl_network", {"index": p["index"] - 460, "closed": p["closed"] - 1782, "events": []}))
    go("network, false gap in state", X, st(X, "xrpl_network", {"index": p["index"] - 20000, "closed": p["closed"] - 77400 - 900, "events": []}))
go("supply first run", Y)
old = (NOW - timedelta(days=1)).isoformat()
go("supply, November normal", Y, st(Y, "xrpl_supply", {"rlusd": {"checked": old, "high_total": 2.9e9, "high_xrpl": 1.247e9, "readings": [[old, 3.9e9]]}, "escrow": {"month": "2026-11", "total": 31_100_000_000}, "events": []}))
go("supply, November unusual", Y, st(Y, "xrpl_supply", {"rlusd": {"checked": NOW.isoformat()}, "escrow": {"month": "2026-11", "total": 31_700_000_000}, "events": []}))
go("federal register", "federal-register-api"); go("federal register 90 days", "federal-register-api", lookback_days=90, search_terms=S["federal-register-api"]["search_terms"][:1])
