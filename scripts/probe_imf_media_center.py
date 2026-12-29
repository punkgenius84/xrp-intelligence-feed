import sys,os,json,subprocess; sys.path.insert(0,os.getcwd())
from datetime import datetime,timezone,timedelta
from urllib.parse import quote
import main
from discovery.dispatch import create_strategy
from discovery.normalization import normalize_candidate
from discovery import google_news_fund_access as g
from collectors.rss import RSSCollector
from sources.registry import load_registry
D={s["source_id"]:s for s in json.load(open("config/discovery_sources.json"))["sources"]}
def show(items):
    main._score_observed_relevance(items,30)
    for i in items[:40]: print("   ",i.relevance_score,str(i.published_at)[:10],i.source,"|",i.title[:120],"|",(i.score_signals or [''])[0])
for sid in ("franklin-templeton-google-news-discovery","grayscale-google-news-discovery","21shares-google-news-discovery","bitwise-us-google-news-discovery","bitwise-eu-google-news-discovery","xrp-fund-access-search"):
    r=create_strategy(D[sid]).collect({}); print("##",sid,r.status,len(r.candidates),r.errors); show([normalize_candidate(c) for c in r.candidates])
g.validate_fund_access_source=lambda s:s
for q in ('XRP ETF (Fidelity OR Schwab OR Vanguard OR Merrill OR "Morgan Stanley" OR Robinhood OR "Wells Fargo" OR UBS OR JPMorgan) when:400d','XRP ETF Vanguard after:2025-11-28 before:2025-12-06','XRP ETF brokerage access after:2025-11-10 before:2026-02-01','XRP ETF (Fidelity OR Schwab OR Merrill) site:businesswire.com when:400d'):
    s={**D["xrp-fund-access-search"],"lookback_days":420,"source_url":"https://news.google.com/rss/search?q="+quote(q)+"&hl=en-US&gl=US&ceid=US:en"}
    r=g.FundAccessDiscovery(s).collect({}); print("## replay",q,r.status,len(r.candidates),r.errors); show([normalize_candidate(c) for c in r.candidates])
for s in load_registry():
    if s["source_id"] in("canary-etfs-rss","canary-capital-rss","rex-shares-rss"):
        c=RSSCollector(s); i=c.collect(); print("##",s["source_id"],c.last_report.status,len(i)); show(i)
p=subprocess.run([sys.executable,"-m","pytest","-q","-p","no:cacheprovider"],capture_output=True,text=True); print("## TESTS",p.stdout[-1500:])
