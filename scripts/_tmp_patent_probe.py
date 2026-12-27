"""Temporary: check the real Wells Fargo grant in this family. Removed before merge."""
import sys; sys.path.insert(0, ".")
from datetime import date
from discovery import patent_gazette as pg
from discovery.http import BoundedHttpClient
http = BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.3")
for d in (date(2026, 8, 25), date(2026, 9, 1), date(2026, 9, 8)):
    idx = pg.parse_issue_index(http.get(pg.issue_url(d) + "classification.html").content.decode())
    print(d, idx["issue"], [k for k, v in idx["groups"].items() if "12725135" in v])
    for n in ("12725135",):
        if any(n in v for v in idx["groups"].values()):
            r = pg.parse_patent_record(http.get(f"{pg.issue_url(d)}{idx['folder']}/US{n}-{d:%Y%m%d}.html").content.decode())
            print(r); print("VERDICT", pg.describe_patent(r, d))
