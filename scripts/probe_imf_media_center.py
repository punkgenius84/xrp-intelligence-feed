import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit
import feedparser, requests
UA={"User-Agent":"XRPIntelligenceFeed/0.4 (+bounded Google News RSS discovery)"}
def txt(b): return re.sub(r'\s+',' ',re.sub(r'<[^>]+>',' ',re.sub(r'(?s)<(script|style).*?</\1>',' ',b)))
for u in ("https://canaryetfs.com/","https://canaryetfs.com/xrpc/","https://canaryetfs.com/research-education/","https://canary.capital/category/press/","https://canaryetfs.com/category/press/"):
    b=requests.get(u,headers=UA,timeout=20).text
    print("@@",u,len(b))
    for m in list(re.finditer('fidelity',b,re.I))[:8]: print("   F:",re.sub(r'\s+',' ',b[max(0,m.start()-200):m.end()+120]))
    if 'press' in u: print("   ",txt(b)[:1500])
for u in ("https://canaryetfs.com/feed/","https://canary.capital/feed/","https://www.rexshares.com/feed/","https://www.21shares.com/en-us/insights/rss.xml","https://www.21shares.com/en-eu/insights/rss.xml","https://canaryetfs.com/feed/?s=XRP","https://canaryetfs.com/category/press/feed/","https://canary.capital/category/press/feed/","https://ospreyfunds.io/feed/","https://www.ospreyfunds.io/feed/","https://investors.franklintempleton.com/rss/news-releases.xml","https://investors.franklintempleton.com/rss/pressrelease.aspx","https://www.globenewswire.com/RssFeed/organization/21Shares","https://bitwiseinvestments.com/feed","https://grayscale.com/feed","https://research.grayscale.com/rss.xml"):
    try:
        r=requests.get(u,headers=UA,timeout=15); f=feedparser.parse(r.content)
        print("@@",u,r.status_code,r.headers.get('content-type'),len(r.content),"entries",len(f.entries))
        for e in f.entries[:12]: print("    ",e.get('published','')[5:16],"|",e.title[:100],"|",e.get('link','')[:90],"| xrp" if re.search('xrp|ripple',str(e),re.I) else "", "| SUM:",txt(e.get('summary',''))[:110])
    except Exception as x: print("@@",u,type(x).__name__)
def gn(q):
    u=f"https://news.google.com/rss/search?q={quote(q)}&hl=en-US&gl=US&ceid=US:en"
    f=feedparser.parse(requests.get(u,headers=UA,timeout=20).content)
    return [(e.get("published_parsed"),e.get("published","")[5:16],e.title,(e.get("source") or {}).get("href","")) for e in f.entries]
Q=['XRP ETF Fidelity when:7d','XRP ETF Schwab when:7d','XRP ETF (Fidelity OR Schwab OR Vanguard OR Merrill) when:7d','XRP ETF (Fidelity OR Schwab OR Vanguard OR Merrill OR "Morgan Stanley" OR Robinhood OR "Wells Fargo" OR UBS OR JPMorgan) when:7d',
 '"XRP ETF" (available OR access OR clients OR platform OR brokerage) when:7d','(XRPC OR XRPZ OR GXRP OR TOXR OR XRPR) when:7d','intitle:XRP intitle:ETF when:7d',
 'XRP ETF (Fidelity OR Schwab OR Vanguard OR Merrill OR "Morgan Stanley" OR Robinhood) when:365d']
with ThreadPoolExecutor(4) as ex: res=list(zip(Q,ex.map(gn,Q)))
for q,rows in res:
    ds=sorted((r[0] for r in rows if r[0]),reverse=False)
    print("\n##",q,"n=",len(rows),"oldest",ds[0][:3] if ds else None)
    for _,d,t,h in rows[:60]: print("  ",d,"|",t[:140],"|",urlsplit(h).hostname)
