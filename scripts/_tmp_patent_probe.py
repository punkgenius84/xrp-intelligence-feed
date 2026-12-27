"""Temporary: count gazette patents by class from a runner. Removed before merge."""
import re, time, collections, requests
UA = {"User-Agent": "XRPIntelligenceFeed/0.3"}
def get(url):
    r = requests.get(url, headers=UA, timeout=30); time.sleep(0.25); return r.text if r.ok else ""
for wk in (51, 48):
    c = get(f"https://patentsgazette.uspto.gov/week{wk}/OG/classification.html")
    print("ISSUE", wk, re.search(r'IssueDate="(\d+)"', c).group(1), re.search(r'strHtmlFolder="([^"]+)"', c).group(1))
    s = re.search(r'patentCpcSubgroup1ListString="([^"]*)"', c).group(1)
    n = {}
    for part in s.split(";"):
        if "/" in part:
            k, v = part.split("/", 1); n[k] = v.split(",")
    print(s[:300]); print("total", len({x for v in n.values() for x in v}), "entries", sum(map(len, n.values())))
    print({k: len(v) for k, v in n.items() if re.match(r"(G06Q|H04L|G06F|G07F|G07G)_", k)})
    print("bofa in", [k for k, v in n.items() if "12818334" in v])
    # which first claims mention blockchain words, by class (sample of the likely classes)
    if wk == 51:
        folder = re.search(r'strHtmlFolder="([^"]+)"', c).group(1); hit = collections.Counter(); names = []
        t0 = time.time()
        for k in ("G06Q_20", "G06Q_40", "H04L_9", "G06Q_30", "G06F_21", "G06F_16"):
            for p in n.get(k, [])[:60]:
                if time.time() - t0 > 75: break
                t = get(f"https://patentsgazette.uspto.gov/week{wk}/OG/html/{folder}/US{p}-20261222.html")
                hit[k, "read" if t else "missing"] += 1
                if re.search(r"(?i)blockchain|cryptocurrenc|distributed ledger", t): hit[k, "chain"] += 1
                if re.search(r"\b(XRP|XRPL|RLUSD|Ripple)\b|\bripple\b", t): names.append((k, p, re.search(r"(?i).{60}ripple.{40}|.{60}XRP.{40}", t)))
                m = re.search(r"This application.{0,700}", t)
                if m and hit["rel"] < 4: hit["rel"] += 1; print("REL", re.sub(r"<[^>]+>", "", m.group(0))[:600])
        print(hit, names)
