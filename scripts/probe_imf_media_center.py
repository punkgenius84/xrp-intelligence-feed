import re, requests, json
UA={"User-Agent":"XRPIntelligenceFeed/0.4 (+bounded Google News RSS discovery)"}
def btn(b): return re.findall(r'<a class="button[^"]*" href="([^"]*)"[^>]*>\s*<span class="button_label">([^<]*)</span>',b)
for u in ("https://canaryetfs.com/","https://canaryetfs.com/xrpc/","https://canaryetfs.com/research-education/"):
    r=requests.get(u,headers=UA,timeout=20); b=r.text
    print("@@",u,r.status_code,{k:v for k,v in r.headers.items() if k.lower() in("last-modified","etag","cache-control","age")})
    print("  mod",re.findall(r'(?:dateModified|modified_time)[^0-9]{1,20}([0-9T:+-]{10,25})',b)[:4])
    for h,l in btn(b): print("   ",l,"->",h[:90])
    i=b.find('digital.fidelity.com'); t=re.sub(r'\s+',' ',re.sub(r'<[^>]+>',' ',b[max(0,i-9000):i+4000])); print("  CTX",t[:1200])
b=requests.get("https://canaryetfs.com/page-sitemap.xml",headers=UA,timeout=20).text
print(re.findall(r'<loc>([^<]*(?:xrpc|brok|invest|buy|avail)[^<]*)</loc>\s*<lastmod>([^<]*)',b))
print(re.findall(r'<sitemap>.*?<loc>([^<]*)</loc>\s*<lastmod>([^<]*)',requests.get("https://canaryetfs.com/sitemap_index.xml",headers=UA,timeout=20).text,re.S))
for p in ("canaryetfs.com/xrpc/","canaryetfs.com/"):
    try:
        r=requests.get("https://web.archive.org/cdx/search/cdx",params={"url":p,"output":"json","from":"20261101","filter":"statuscode:200","collapse":"digest","limit":"-6"},timeout=25)
        rows=r.json()[1:]; print("WB",p,[x[1] for x in rows])
        for x in rows[-4:]:
            t=requests.get(f"https://web.archive.org/web/{x[1]}id_/https://{p}",timeout=25).text
            print("   ",x[1],"fidelity",len(re.findall('fidelity',t,re.I)),"brokers",sorted({l for h,l in btn(t)}))
    except Exception as e: print("WB",p,type(e).__name__,str(e)[:100])
for u in ("https://www.franklintempleton.com/investments/options/exchange-traded-funds/products/41786/SINGLCLASS/franklin-xrp-etf/XRPZ","https://bitwiseinvestments.com/","https://xrpetf.com/","https://www.21shares.com/en-us/product/toxr"):
    try:
        r=requests.get(u,headers=UA,timeout=20); print("@@",u,r.status_code,len(r.text),"fid",len(re.findall('fidelity',r.text,re.I)),[l for h,l in btn(r.text)][:20])
    except Exception as e: print("@@",u,type(e).__name__)
