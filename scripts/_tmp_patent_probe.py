"""Temporary: read-only look at the patent gazette's structure from a runner. Removed before merge."""
import re, time, requests
from urllib.parse import urljoin
UA = {"User-Agent": "XRPIntelligenceFeed/0.3"}
def get(url, show=0):
    r = requests.get(url, headers=UA, timeout=30); time.sleep(0.3)
    print(f"\n##### {r.status_code} {len(r.content)} etag={r.headers.get('etag')} lm={r.headers.get('last-modified')} {r.url}")
    if show: print(r.text[:show])
    return r.text if r.ok else ""
def links(base, t): return list(dict.fromkeys(urljoin(base, x) for x in re.findall(r'(?:href|src|HREF|SRC)="([^"#]+)', t)))
seen = {}
queue = ["https://patentsgazette.uspto.gov/week48/OG/issue_home.html"]
n = 0
while queue and n < 14:
    u = queue.pop(0)
    if u in seen: continue
    n += 1
    t = get(u, 2500 if n < 9 else 800); seen[u] = t
    ls = [x for x in links(u, t) if "/week48/" in x and x.endswith((".html", ".htm")) and "/html/" not in x]
    print("LINKS", len(ls), ls[:25], "...", ls[-5:])
    queue += [x for x in ls if x not in seen and x not in queue]
allv = " ".join(seen.values())
print("G06Q-ish", re.findall(r'[^"\s<>]*G06Q[^"\s<>]*', allv)[:20])
rec = set(x for u, t in seen.items() for x in links(u, t) if "/html/" in x)
print("records", len(rec), sorted(rec)[:5])
