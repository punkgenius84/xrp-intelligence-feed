"""Temporary: read-only look at patent pages from a runner. Removed before merge."""
import re, requests
UA = {"User-Agent": "XRPIntelligenceFeed/0.3"}
def get(url):
    try:
        r = requests.get(url, headers=UA, timeout=30)
        print(f"\n##### {r.status_code} {len(r.content)} {r.headers.get('content-type')} {r.url}")
        return r.text if r.ok else (print(r.text[:300]) or "")
    except Exception as e:
        print("\n##### ERR", url, repr(e)[:200]); return ""
for u in ("https://patents.google.com/robots.txt", "https://patentsgazette.uspto.gov/robots.txt"):
    print(get(u)[:1500])
root = get("https://patentsgazette.uspto.gov/week51/")
print(root[:5000])
links = sorted(set(re.findall(r'(?:href|src)="([^"]+)"', root)))
print(links[:80])
rec = get("https://patentsgazette.uspto.gov/week13/OG/html/1533-1/US12265969-20250401.html")
print(rec[:6000])
for pn in ("US20260406236A1", "US20260187622A1", "US12818334B1", "US20250232311A1"):
    t = get(f"https://patents.google.com/patent/{pn}/en")
    if not t: continue
    i = t.find('itemprop="claims"'); j = t.find('itemprop="description"')
    print("claims@", i, "description@", j)
    for m in re.finditer(r'<meta name="(DC\.[^"]+|citation_[^"]+)"[^>]*content="([^"]{0,200})"', t): print(m.group(1), m.group(2)) if "relation" not in m.group(1) else None
    for name, seg in (("claims", t[i:] if i > j else t[i:j]), ("description", t[j:i] if i > j else t[j:])):
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", seg))
        hits = [txt[max(0,m.start()-110):m.end()+110] for m in re.finditer(r"\b(XRP|XRPL|RLUSD|Ripple|ripple)\b", txt)]
        print(name, len(txt), "hits", len(hits)); [print("   ", h) for h in hits[:6]]
        if name == "claims": print(txt[:1500])
    print(t[i-200:i+1200])
