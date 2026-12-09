import re, requests
UA = "XRPIntelligenceFeed/0.4 (+https://github.com/punkgenius84/xrp-intelligence-feed)"
for u in ["https://www.frbservices.org/news/press-releases", "https://www.frbservices.org/news/press-releases/2026",
          "https://www.frbservices.org/rss", "https://www.frbservices.org/news/rss", "https://www.frbservices.org/feed",
          "https://www.frbservices.org/news/press-releases/feed"]:
    try:
        r = requests.get(u, headers={"User-Agent": UA}, timeout=25)
        t = r.text
        items = len(re.findall(r"<item[ >]|<entry[ >]", t))
        links = sorted(set(re.findall(r'href="([^"]*/news/press-releases/[^"#?]+)"', t)))[:12]
        print(f"## {u} -> {r.status_code} final={r.url} ct={r.headers.get('content-type')} bytes={len(r.content)} items={items}")
        print("   links:", links)
        i = t.find("fednow-enables-cross-border")
        if i > 0: print("   SNIP:", re.sub(r"\s+", " ", t[max(0, i-700):i+500]))
    except Exception as e:
        print(f"## {u} EXC {type(e).__name__}: {e}")
