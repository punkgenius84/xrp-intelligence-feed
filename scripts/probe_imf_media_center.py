"""Scratch probe (never merge): which searches find XRP fund issuer and broker news."""
import re, sys, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit
import feedparser, requests
UA={"User-Agent":"XRPIntelligenceFeed/0.4 (+bounded Google News RSS discovery)"}
X="(XRP OR Ripple OR RLUSD OR XRPL)"
def gn(q):
    u=f"https://news.google.com/rss/search?q={quote(q)}&hl=en-US&gl=US&ceid=US:en"
    r=requests.get(u,headers=UA,timeout=20); f=feedparser.parse(r.content)
    return r.status_code,[(e.get("published","")[5:16],e.title,(e.get("source") or {}).get("href","")) for e in f.entries]
B='(Fidelity OR Schwab OR Vanguard OR Merrill OR "Morgan Stanley" OR "Wells Fargo" OR "JPMorgan" OR Robinhood OR "Charles Schwab" OR "E*TRADE" OR "Interactive Brokers" OR UBS OR "Edward Jones" OR "Raymond James" OR LPL OR SoFi OR Webull)'
Q=[]
for h in ("canaryetfs.com","canary.capital","franklintempleton.com","franklinresources.com","grayscale.com","21shares.com","rexshares.com","ospreyfunds.io","coinshares.com","wisdomtree.com","vaneck.com","volatilityshares.com","proshares.com","teucrium.com"):
    Q.append(f"site:{h} {X} when:90d"); Q.append(f"site:{h} when:30d")
for h in ("businesswire.com","globenewswire.com","prnewswire.com","chainwire.org","etf.com","etftrends.com"):
    Q.append(f'site:{h} "XRP" ETF when:90d'); Q.append(f"site:{h} {X} when:30d")
Q+= ['XRPC Fidelity when:7d','"Canary XRP ETF" when:30d','"XRP ETF" Fidelity when:14d',f'"XRP" (ETF OR ETFs OR ETP OR fund) {B} when:14d',
     f'intitle:XRP (ETF OR ETFs) {B} when:30d', f'(XRPC OR XRPZ OR GXRP OR TOXR OR XRPR OR "XRP ETF" OR "XRP ETFs") {B} (available OR access OR platform OR brokerage OR clients OR allows OR adds OR opens) when:30d']
with ThreadPoolExecutor(4) as ex: res=list(ex.map(lambda q:(q,)+gn(q),Q))
for q,s,rows in res:
    print(f"\n## {q} -> HTTP {s} n={len(rows)}")
    for d,t,h in rows[:12 if q.startswith('site') else 45]: print(f"  {d} | {t[:130]} | {urlsplit(h).hostname}")
for u in ("https://canaryetfs.com/feed/","https://canary.capital/feed/","https://canaryetfs.com/research-education/","https://canary.capital/","https://canaryetfs.com/","https://canaryetfs.com/xrpc/","https://canary.capital/news/","https://canaryetfs.com/sitemap.xml","https://canary.capital/sitemap.xml","https://www.grayscale.com/","https://www.grayscale.com/sitemap.xml","https://www.21shares.com/en-us/newsroom","https://www.21shares.com/sitemap.xml","https://www.rexshares.com/feed/","https://www.rexshares.com/news/","https://www.franklintempleton.com/press-releases","https://ospreyfunds.io/feed/"):
    try:
        r=requests.get(u,headers=UA,timeout=15); b=r.text
        print(f"\n@@ {u} -> {r.status_code} {r.url} {r.headers.get('content-type')} {len(b)} fidelity={len(re.findall('fidelity',b,re.I))}")
        print("  links:",sorted(set(re.findall(r'(?:href="|<loc>)([^"<]*(?:news|press|blog|insight|research|announce|post)[^"<]*)',b,re.I)))[:25])
        if 'xml' in (r.headers.get('content-type') or '') : print("  items:",[(e.get('published','')[:16],e.title[:80]) for e in feedparser.parse(r.content).entries[:8]])
    except Exception as e: print("\n@@",u,type(e).__name__)
