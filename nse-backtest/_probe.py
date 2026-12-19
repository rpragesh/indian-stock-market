import json, urllib.request, urllib.parse
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
def get(u): return urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=30).read()
def chart(t):
    try:
        d=json.loads(get("https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1mo&range=max"%urllib.parse.quote(t)))["chart"]["result"][0]
        ts=d.get("timestamp") or []
        import datetime as dt
        print("CHART",t,len(ts), dt.date.fromtimestamp(ts[0]) if ts else None, d["meta"].get("longName") or d["meta"].get("shortName"))
    except Exception as e: print("CHART",t,"ERR",str(e)[:80])
for q in ["NIFTY200 QUALTY30","NIFTY200QUALITY30","NIFTY ALPHALOWVOL","nifty alpha low-volatility","NIFTY200MOMENTM30","NIFTY100 EQL WGT","nifty100 equal weight","nifty100 low volatility 30","nifty100 quality 30","nifty dividend opportunities 50","nifty alpha 50","nifty200 alpha 30","nifty midcap150 quality 50"]:
    try:
        r=json.loads(get("https://query2.finance.yahoo.com/v1/finance/search?q="+urllib.parse.quote(q)+"&quotesCount=10"))["quotes"]
        print("SEARCH",q,[(x.get("symbol"),x.get("shortname")) for x in r if x.get("quoteType") in ("INDEX","ETF","EQUITY")])
    except Exception as e: print("SEARCH",q,"ERR",e)
for t in ["^NSEI","^NSMIDCP","NV20.NS","NIFTYMIDCAP150.NS","^CNX100","^CNX200","NIFTY100_QUALTY30.NS","NIFTY200_QUALTY30.NS","NIFTY_ALPHALOWVOL.NS","NIFTY200MOMENTM30.NS","NIFTY100_EQL_WGT.NS","NIFTY100_LOWVOL30.NS","NIFTY_ALPHA_50.NS","QUALITY30.NS","LOWVOLIETF.NS","ALPL30IETF.NS","MOM30IETF.NS","NV20BEES.NS","NV20IETF.NS","JUNIORBEES.NS","NIFTYBEES.NS","MOMENTUM.NS","HDFCMOMENT.NS","EQUAL100.NS"]:
    chart(t)
for q in ["alpha low volatility","momentum 30","quality 30","value 20","low volatility 30","equal weight"]:
    try:
        r=json.loads(get("https://api.mfapi.in/mf/search?q="+urllib.parse.quote(q)))
        r=[x for x in r if "Direct" in x["schemeName"] and "Growth" in x["schemeName"] or "ETF" in x["schemeName"]][:6]
        for x in r:
            d=json.loads(get("https://api.mfapi.in/mf/%s"%x["schemeCode"]))["data"]
            print("MF",x["schemeCode"],x["schemeName"][:70],d[-1]["date"] if d else None,len(d))
    except Exception as e: print("MF",q,"ERR",e)
