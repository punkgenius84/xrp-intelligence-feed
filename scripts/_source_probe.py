import re, requests
from html.parser import HTMLParser
UA = "XRPIntelligenceFeed/0.4 (+https://github.com/punkgenius84/xrp-intelligence-feed)"
def get(u): return requests.get(u, headers={"User-Agent": UA}, timeout=25)
class A(HTMLParser):
    def __init__(s): super().__init__(); s.rows=[]; s.cur=None; s.txt=[]
    def handle_starttag(s,t,a):
        if t=="a": s.cur=dict(a).get("href"); s.txt=[]
    def handle_data(s,d):
        if s.cur is not None: s.txt.append(d)
    def handle_endtag(s,t):
        if t=="a" and s.cur is not None:
            s.rows.append((s.cur," ".join(" ".join(s.txt).split())[:110])); s.cur=None
for u in ["https://www.bnm.gov.my/news-publications/all-news/?category=pressrelease&year=2026"]:
    r=get(u); print("##",u,r.status_code,len(r.text))
    p=A(); p.feed(r.text)
    for h,t in p.rows:
        if h and ("news" in h or "press" in h) and len(t)>15: print("  A", h[:140], "|", t)
    i=r.text.find("International Reserves")
    print("  SNIPPET:", re.sub(r"\s+"," ",r.text[max(0,i-1500):i+600]))
    for m in re.finditer(r'(api|ajax|json|fetch\()[^"\']{0,120}', r.text): print("  JS:", m.group(0)[:140])
r=get("https://gazette.gc.ca/rss/p1-eng.xml")
links=re.findall(r"<item>.*?<title>(.*?)</title>\s*<link>(.*?)</link>.*?<pubDate>(.*?)</pubDate>", r.text, re.S)
pat=re.compile(r"https://gazette\.gc\.ca/rp-pr/p1/(20\d{2})/(\d{4}-\d{2}-\d{2})/html/index-eng\.html")
print("## gazette items", len(links))
for t,l,d in links[:60]:
    if not pat.fullmatch(l.strip()): print("  BAD", l, "|", t[:90], "|", d)
