import re, requests
from urllib.parse import quote
for q in ["site:frbservices.org/news/press-releases", "site:frbservices.org", "FedNow site:frbservices.org", "site:frbservices.org/news"]:
    u = "https://news.google.com/rss/search?q=" + quote(q) + "&hl=en-US&gl=US&ceid=US:en"
    r = requests.get(u, timeout=25, headers={"User-Agent": "XRPIntelligenceFeed/0.4 (+https://github.com/punkgenius84/xrp-intelligence-feed)"})
    items = re.findall(r"<item>(.*?)</item>", r.text, re.S)
    print(f"## {q!r} -> {r.status_code} items={len(items)}")
    for it in items[:6]:
        t = re.search(r"<title>(.*?)</title>", it, re.S); d = re.search(r"<pubDate>(.*?)</pubDate>", it); s = re.search(r'<source url="([^"]+)">', it)
        print("   ", d.group(1) if d else "", "|", (t.group(1) if t else "")[:100], "|", s.group(1) if s else "")
