import re, requests
UA = "XRPIntelligenceFeed/0.3"
t = requests.get("https://www.fdic.gov/news/press-releases", headers={"User-Agent": UA}, timeout=25).text
for m in list(re.finditer(r'href="/news/press-releases/2026/[^"]+"', t))[:3]:
    print("SNIP:", re.sub(r"\s+", " ", t[max(0, m.start()-900):m.end()+700]))
    print("-----")
