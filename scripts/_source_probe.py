import re, sys, requests
UAS = {
 "bot": "XRPIntelligenceFeed/0.4 (+official RSS reader)",
 "bot_contact": "XRPIntelligenceFeed/0.4 (+https://github.com/punkgenius84/xrp-intelligence-feed)",
}
URLS = [
 "https://www.fdic.gov/news/press-releases",
 "https://www.fdic.gov/news/press-releases/2026",
 "https://www.fdic.gov/news/press-releases/rss.xml",
 "https://www.fdic.gov/rss.xml",
 "https://www.fdic.gov/news/rss.xml",
 "https://www.fdic.gov/about/rss-feeds",
 "https://www.bnm.gov.my/press-release-2026",
 "https://www.bnm.gov.my/en/pr",
 "https://www.bnm.gov.my/press-releases",
 "https://www.bnm.gov.my/news-publications",
 "https://www.bankofcanada.ca/content_type/press-releases/feed/",
 "https://www.bankofcanada.ca/feed/",
 "https://www.bankofcanada.ca/press/press-releases/",
 "https://www.bankofcanada.ca/content_type/press-releases/",
 "https://gazette.gc.ca/rss/p1-eng.xml",
]
for url in URLS:
  for name, ua in UAS.items():
    try:
      r = requests.get(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, timeout=20)
      t = r.text
      items = len(re.findall(r"<item[ >]|<entry[ >]", t))
      links = sorted(set(re.findall(r'href="([^"]*(?:press-release|/-/|/news/press-releases/20\d\d/|/20\d\d/\d\d/)[^"]*)"', t)))[:8]
      print(f"## {url} [{name}] -> {r.status_code} final={r.url} ct={r.headers.get('content-type')} bytes={len(r.content)} items={items} server={r.headers.get('server')}")
      print("   links:", links)
      if items or 'gazette' in url:
        print("   head:", re.sub(r"\s+"," ",t[:1800]))
      elif r.status_code != 200:
        print("   body:", re.sub(r"\s+"," ",t[:300]))
    except Exception as e:
      print(f"## {url} [{name}] EXC {type(e).__name__}: {e}")
    if 'bankofcanada' not in url: break
