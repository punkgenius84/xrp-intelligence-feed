"""Scratch probe: the Visa and Stanford patent in the Dec 22, 2026 gazette. Never merged."""
import json, re, sys, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discovery.patent_gazette import *
from discovery.patent_gazette import issue_url, parse_issue_index, select_patents, parse_patent_record, describe_patent
UA = {"User-Agent": "XRPIntelligenceFeed/0.3"}
def get(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=25) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e: return e.code, ""
    except Exception as e: return repr(e)[:80], ""
issue = date(2026, 12, 22); base = issue_url(issue)
s, page = get(base + "classification.html"); ix = parse_issue_index(page)
src = next(x for x in json.load(open("config/discovery_sources.json"))["sources"] if x["source_id"] == "uspto-patent-gazette")
nums = select_patents(ix["groups"], src["classes"]); print("PROBE", s, ix["issue"], len(nums))
def one(n):
    st, p = get(f"{base}{ix['folder']}/US{n}-20261222.html")
    return n, st, p
hits = []
with ThreadPoolExecutor(4) as ex:
    for n, st, p in ex.map(one, nums):
        if st != 200: print("PROBE miss", n, st)
        if "confidential and anonymous" in p.lower() or ("Visa" in p and "Stanford" in p):
            r = parse_patent_record(p); hits.append(n)
            print("PROBE HIT", n, r["number"], r["title"], "|", r["owner"], "|", r["family"], r["family_since"], "| ripple in page:", bool(re.search("ripple", p, re.I)))
            print("PROBE describe", describe_patent(r, issue)); print("PROBE claim", r["claim"][:1500])
for n in hits:
    for u in (f"https://patents.google.com/patent/US{n}B2/en", f"https://patents.google.com/patent/US{n}B1/en", f"https://www.freepatentsonline.com/{n}.html", f"https://patents.justia.com/patent/{n}"):
        st, p = get(u); print("PROBE full", u, st, len(p), "ripple", [p[max(0,m.start()-100):m.end()+160].replace("\n"," ") for m in re.finditer("Ripple", p)][:4])
