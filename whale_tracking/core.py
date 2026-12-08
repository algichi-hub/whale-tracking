import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from collections import defaultdict

def address(value):
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
        raise ValueError("Invalid public wallet address")
    return value.lower()

class Store:
    def __init__(self, path="data/cache.sqlite"):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, ts INTEGER, payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS wallets (address TEXT PRIMARY KEY)")
    def put(self, key, payload):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)", (key,int(time.time()),json.dumps(payload)))
    def get(self, key, max_age=None):
        row=self.db.execute("SELECT ts,payload FROM cache WHERE key=?", (key,)).fetchone()
        return json.loads(row[1]) if row and (max_age is None or time.time()-row[0]<=max_age) else None
    def add(self, wallet):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO wallets VALUES (?)",(address(wallet),))
    def wallets(self):
        return [r[0] for r in self.db.execute("SELECT address FROM wallets ORDER BY address")]

def free_request(store, payload, allow_network=False, ttl=3600):
    key="hl:"+json.dumps(payload,sort_keys=True)
    cached=store.get(key,ttl)
    if cached is not None:
        return cached
    if not allow_network:
        raise RuntimeError("Cache miss: network disabled")
    req=Request("https://api.hyperliquid.xyz/info",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
    with urlopen(req,timeout=30) as response:
        result=json.load(response)
    store.put(key,result)
    time.sleep(0.5)
    return result

def collect(store,wallet,days=90,allow_network=False):
    wallet=address(wallet)
    end=int(time.time()//3600*3600000)
    start=end-days*86400000
    portfolio=free_request(store,{"type":"portfolio","user":wallet},allow_network)
    state=free_request(store,{"type":"clearinghouseState","user":wallet},allow_network)
    fills=[]; cursor=start; complete=True
    while cursor<=end:
        page=free_request(store,{"type":"userFillsByTime","user":wallet,"startTime":cursor,"endTime":end,"aggregateByTime":False},allow_network)
        if not isinstance(page,list): raise ValueError("Unexpected fills response")
        if not page: break
        fills.extend(page)
        if len(page)<2000: break
        latest=max(int(f["time"]) for f in page)
        # A saturated timestamp may omit fills; mark uncertain rather than claim coverage.
        complete=False
        if latest<cursor or len(fills)>=10000: break
        cursor=latest+1
    unique={(f["coin"],f["tid"]):f for f in fills}
    result={"start":start,"end":end,"portfolio":portfolio,"state":state,"fills":sorted(unique.values(),key=lambda f:(int(f["time"]),int(f["tid"]))),"coverage_verified":False,"pagination_uncertain":not complete}
    # Free API rolling retention means even an unsaturated result cannot prove full history.
    store.put("wallet:"+wallet,result); store.add(wallet)
    return result

def reconstruct(fills):
    books={}; trades=[]; adds=[]; uncertain=0
    for f in sorted(fills,key=lambda x:(int(x["time"]),int(x["tid"]))):
        coin=f["coin"]
        if coin.startswith(("@","#")) or "/" in coin or ":" in coin: continue
        old=float(f["startPosition"]); q=float(f["sz"])*(1 if f["side"]=="B" else -1)
        px=float(f["px"]); fee=float(f.get("fee",0)); pnl=float(f.get("closedPnl",0)); t=int(f["time"])
        new=old+q; eps=1e-8
        b=books.get(coin)
        if abs(old)<eps:
            b={"coin":coin,"side":1 if q>0 else -1,"entry":px,"open":t,"pnl":0.0,"size":0.0,"known":True}
        elif b is None or abs(b["size"]-old)>eps:
            b={"coin":coin,"side":1 if old>0 else -1,"entry":None,"open":None,"pnl":0.0,"size":old,"known":False}
            uncertain+=1
        if old*q>=0:
            if abs(old)>eps and b["entry"] is not None:
                adverse=(px-b["entry"])*b["side"]<0
                adds.append({"coin":coin,"time":t,"adverse":adverse,"increase":abs(q/old)})
                b["entry"]=(abs(old)*b["entry"]+abs(q)*px)/abs(new)
            b["pnl"]-=fee
        else:
            closing=min(abs(old),abs(q))
            b["pnl"]+=pnl-fee*closing/abs(q)
            if abs(new)<eps or old*new<0:
                if b["known"]:
                    trades.append({"coin":coin,"side":b["side"],"open":b["open"],"close":t,"pnl":b["pnl"]})
                if old*new<0:
                    b={"coin":coin,"side":1 if new>0 else -1,"entry":px,"open":t,"pnl":-fee*(1-closing/abs(q)),"known":True}
        b["size"]=new
        if abs(new)<eps: books.pop(coin,None)
        else: books[coin]=b
    return trades,adds,uncertain

def metrics(trades,adds,config,coverage_verified=False):
    values=[t["pnl"] for t in trades]
    wins=sorted((x for x in values if x>0),reverse=True)
    gains=sum(wins); losses=-sum(x for x in values if x<0)
    n=len(values)
    dates={datetime.fromtimestamp(t["close"]/1000,timezone.utc).date() for t in trades}
    weeks={d.isocalendar()[:2] for d in dates}
    pf=gains/losses if losses else None
    trimmed=(gains-sum(wins[:3]))/losses if losses else None
    win=len(wins)/n if n else None
    best=wins[0]/gains if gains else None
    top5=sum(wins[:5])/gains if gains else None
    checks={"trade_count":config["min_trades"]<=n<=config["max_trades"],"active_days":len(dates)>=config["min_active_days"],"active_weeks":len(weeks)>=config["min_active_weeks"],"win_rate":win is not None and win>=config["min_win_rate"],"profit_factor":pf is not None and pf>=config["min_profit_factor"],"concentration":best is not None and best<=config["max_best_share"] and top5<=config["max_top5_share"],"trimmed_pf":trimmed is not None and trimmed>=config["min_trimmed_pf"]}
    return {"trades":n,"net_pnl_ex_funding":sum(values),"win_rate":win,"profit_factor":pf,"trimmed_pf":trimmed,"best_share":best,"top5_share":top5,"active_close_days":len(dates),"active_close_weeks":len(weeks),"adverse_adds":sum(a["adverse"] for a in adds),"adds":len(adds),"coverage_verified":coverage_verified,"checks":checks,"status":"REVIEW_REQUIRED" if not coverage_verified or all(checks.values()) else "LOW_PRIORITY"}
