"""Temporary probe: save raw responses of failing sources for offline fixing."""
import datetime, os, requests
os.makedirs("probe_out", exist_ok=True)
today = datetime.date.today()
start = today - datetime.timedelta(days=29)
urls = {
    "ofac_p0.html": f"https://ofac.treasury.gov/recent-actions?ra-start-date={start}&ra-end-date={today}&page=0",
    "ofac_plain.html": "https://ofac.treasury.gov/recent-actions",
    "fed_speeches.xml": "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml",
    "blockworks.xml": "https://blockworks.com/feed",
    "pymnts.xml": "https://www.pymnts.com/feed/",
}
for name, url in urls.items():
    try:
        r = requests.get(url, headers={"User-Agent": "XRPIntelligenceFeed/0.3"}, timeout=30)
        open(f"probe_out/{name}", "wb").write(r.content)
        print(name, r.status_code, r.headers.get("content-type"), len(r.content))
    except Exception as exc:
        print(name, "ERROR", exc)
import base64, gzip
for name in ("ofac_p0.html", "fed_speeches.xml"):
    data = open(f"probe_out/{name}", "rb").read()
    blob = base64.b64encode(gzip.compress(data)).decode()
    print(f"BEGIN {name}")
    for i in range(0, len(blob), 4000):
        print("B64:" + blob[i:i + 4000])
    print(f"END {name}")
