"""Temporary: read-only look at the patent gazette's structure from a runner. Removed before merge."""
import re, time, requests
from urllib.parse import urljoin
UA = {"User-Agent": "XRPIntelligenceFeed/0.3"}
B = "https://patentsgazette.uspto.gov/week48/OG/"
def get(url, a=0, b=0):
    r = requests.get(url, headers=UA, timeout=30); time.sleep(0.3)
    print(f"\n##### {r.status_code} {len(r.content)} {r.url}")
    if b: print(r.text[a:b])
    return r.text if r.ok else ""
def links(base, t): return list(dict.fromkeys(urljoin(base, x) for x in re.findall(r'(?i)(?:href|src)="([^"#]+)', t)))
c = get(B + "classification.html")
for m in re.finditer(r'(?m)^\s*(?:var|function)[^\n]{0,90}', c): print(m.group(0).strip()[:90])
i = c.find("function"); print(c[i:i+6000])
p = get(B + "patent.html"); i = p.find("function"); print(p[i:i+2500])
g = get(B + "classification/cpcClassGroup_G06.html", 0, 1800)
ls = links(B + "classification/cpcClassGroup_G06.html", g); print(len(ls), ls[:12], ls[-6:])
sub = [x for x in ls if "G06Q" in x][:1]
if sub:
    s = get(sub[0], 0, 2500); l2 = links(sub[0], s); print(len(l2), l2[:10], l2[-3:])
print(get(B + "html/1553-1/US12818334-20261201.html"))
