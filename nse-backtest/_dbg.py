import json,time,urllib.request
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
p2=int(time.time()); p1=p2-6*366*86400
for types in ["annualNetIncome,annualTotalRevenue,annualStockholdersEquity,annualOperatingCashFlow,annualTotalDebt,annualDilutedEPS,annualFreeCashFlow","annualTotalRevenue","annualDilutedEPS","annualOperatingRevenue,annualBasicEPS,trailingDilutedEPS,trailingTotalRevenue"]:
    u="https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/TITAN.NS?type=%s&period1=%d&period2=%d"%(types,p1,p2)
    r=json.loads(urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=30).read())["timeseries"]["result"]
    for b in r:
        t=b["meta"]["type"][0]; v=b.get(t)
        print(types[:30], t, None if v is None else [(x or {}).get("asOfDate") for x in v], json.dumps(v[-1] if v else None)[:200])
