import json, urllib.request, http.cookiejar, urllib.parse
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
def op():
    j=http.cookiejar.CookieJar(); o=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(j)); o.addheaders=[("User-Agent",UA),("Accept-Language","en-US,en;q=0.9")]; return o
def show(tag, f):
    try:
        r=f(); print("==",tag,"OK",len(r)); print(r[:600])
    except Exception as e: print("==",tag,"ERR",repr(e)[:300])
o=op()
show("ni home", lambda: o.open("https://www.niftyindices.com/reports/historical-data",timeout=30).read().decode()[:200])
for path in ["getTotalReturnIndexString","getHistoricaldatatabletoString"]:
    ci={"name":"NIFTY 50","startDate":"01-Jan-2024","endDate":"31-Jan-2024","indexName":"NIFTY 50"}
    for body in [json.dumps({"cinfo":json.dumps(ci).replace('"',"'")}), json.dumps({"cinfo":json.dumps(ci)})]:
        def f(path=path, body=body):
            req=urllib.request.Request("https://www.niftyindices.com/Backpage.aspx/"+path,data=body.encode(),method="POST",headers={"Content-Type":"application/json; charset=UTF-8","Accept":"application/json, text/javascript, */*; q=0.01","X-Requested-With":"XMLHttpRequest","Origin":"https://www.niftyindices.com","Referer":"https://www.niftyindices.com/reports/historical-data"})
            return o.open(req,timeout=30).read().decode("utf-8","replace")
        show("ni "+path, f)
n=op()
show("nse home", lambda: n.open("https://www.nseindia.com/",timeout=30).read().decode()[:100])
show("nse api", lambda: n.open(urllib.request.Request("https://www.nseindia.com/api/historicalOR/indicesHistory?indexType="+urllib.parse.quote("NIFTY200 QUALITY 30")+"&from=01-01-2024&to=31-01-2024",headers={"Referer":"https://www.nseindia.com/reports-indices-historical-index-data","Accept":"application/json"}),timeout=30).read().decode())
show("nse api2", lambda: n.open(urllib.request.Request("https://www.nseindia.com/api/historical/indicesHistory?indexType="+urllib.parse.quote("NIFTY200 QUALITY 30")+"&from=01-01-2024&to=31-01-2024",headers={"Referer":"https://www.nseindia.com/reports-indices-historical-index-data","Accept":"application/json"}),timeout=30).read().decode())
for q in ["nifty200 quality 30","nifty200 momentum 30","nifty alpha low volatility 30","nifty50 value 20","nifty midcap 150","nifty next 50"]:
    show("yahoo "+q, lambda q=q: json.dumps([(x.get("symbol"),x.get("shortname"),x.get("quoteType")) for x in json.loads(op().open("https://query2.finance.yahoo.com/v1/finance/search?q="+urllib.parse.quote(q)+"&quotesCount=10",timeout=30).read())["quotes"]]))
show("mfapi search", lambda: op().open("https://api.mfapi.in/mf/search?q=quality%2030",timeout=30).read().decode()[:800])
