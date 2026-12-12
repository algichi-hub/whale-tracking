import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from collections import defaultdict
from .network import RateLimiter,request_json

def address(value):
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
        raise ValueError("Invalid public wallet address")
    return value.lower()

class Store:
    def __init__(self, path="data/cache.sqlite", network=None):
        self.limiter=RateLimiter(**(network or {}))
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
    result=request_json(payload,store.limiter,opener=urlopen)
    store.put(key,result)
    return result

def collect(store,wallet,days=90,allow_network=False,full_refresh=False,overlap_hours=24,end_ms=None,prepared=None):
    wallet=address(wallet)
    if not 1<=overlap_hours<=168: raise ValueError("overlap_hours must be 1..168")
    end=int(time.time()//3600*3600000) if end_ms is None else int(end_ms)
    start=end-days*86400000
    previous=store.get("wallet:"+wallet)
    old_fills=previous.get("fills",[]) if previous else []
    archive_key="fills_archive:"+wallet
    archive={json.dumps(f,sort_keys=True):f for f in (store.get(archive_key) or [])+old_fills}
    store.put(archive_key,list(archive.values()))
    checkpoint_key="collect_checkpoint:"+wallet
    saved=store.get(checkpoint_key)
    mode="full"
    query_start=start
    # Only use a completed prior sweep as incremental baseline; legacy snapshots get one full sweep.
    prior=previous.get("fill_audit",{}) if previous else {}
    if not full_refresh and previous and prior.get("sweep_finished") and previous["end"]<=end and previous["start"]<=start:
        query_start=max(start,previous["end"]-overlap_hours*3600000)
        mode="incremental"
    if not full_refresh and saved and saved["start"]==start and saved["end"]==end:
        cursor=saved["cursor"]; query_start=saved["query_start"]; mode=saved["mode"]
        fresh={json.dumps(f,sort_keys=True):f for f in saved["fills"]}; pages=saved["pages"]
    else:
        cursor=query_start; fresh={}; pages=0
    complete=True; saturated=pages>0; capped=False; boundary_gap=False
    portfolio=free_request(store,{"type":"portfolio","user":wallet},allow_network)
    state=free_request(store,{"type":"clearinghouseState","user":wallet},allow_network)
    if prepared is not None:
        if prepared["status"]!="COMPATIBLE": raise ValueError("Invalid prepared acquisition")
        fresh={json.dumps(f,sort_keys=True):f for f in prepared["fills"]}
        archive.update(fresh)
        store.put(archive_key,list(archive.values()))
        pages=prepared["pages"]; complete=prepared["sweep_finished"]
        saturated=False; capped=False; boundary_gap=False; mode="prefilter"; query_start=start
        cursor=end+1
    while cursor<=end:
        page=free_request(store,{"type":"userFillsByTime","user":wallet,"startTime":cursor,"endTime":end,"aggregateByTime":False},allow_network)
        if not isinstance(page,list): raise ValueError("Unexpected fills response")
        if any(not cursor<=int(f["time"])<=end for f in page): raise ValueError("Fill outside requested range")
        pages+=1
        for f in page:
            k=json.dumps(f,sort_keys=True); fresh[k]=f; archive[k]=f
        # Persist every page before advancing; interrupted runs retain all obtained executions.
        store.put(archive_key,list(archive.values()))
        if len(page)<2000: break
        saturated=True
        if len(fresh)>=10000: capped=True; complete=False; break
        latest=max(int(f["time"]) for f in page)
        if latest<=cursor: complete=False; boundary_gap=True; break
        cursor=latest
        store.put(checkpoint_key,dict(start=start,end=end,cursor=cursor,query_start=query_start,mode=mode,fills=list(fresh.values()),pages=pages))
    retained=sorted((f for f in archive.values() if start<=int(f["time"])<=end),key=lambda f:int(f["time"]))
    times=[int(f["time"]) for f in retained]
    old={json.dumps(f,sort_keys=True) for f in old_fills}
    audit=dict(pages=pages,downloaded_unique=len(fresh),retained=len(retained),archive_count=len(archive),
        previous_overlap=len(old & fresh.keys()),saturated_page=saturated,client_cap_reached=capped,
        boundary_gap=boundary_gap,first_fill_ms=min(times,default=None),last_fill_ms=max(times,default=None),
        requested_start_ms=start,requested_end_ms=end,query_start_ms=query_start,mode=mode,
        sweep_finished=complete,retention_limit_possible=capped or len(fresh)>=10000 or (mode=="incremental" and prior.get("retention_limit_possible",False)))
    result={"start":start,"end":end,"portfolio":portfolio,"state":state,"fills":retained,"coverage_verified":False,"pagination_uncertain":not complete,"fill_audit":audit}
    if hasattr(store,"capture_margins"):
        store.capture_margins(wallet,state,retained,allow_network=allow_network)
        result["historical_position_margins"]=store.margin_history(wallet,start,end)
    store.put("wallet:"+wallet,result); store.add(wallet)
    store.put(checkpoint_key,None)
    return result

def native_fill(f):
    coin=f["coin"]
    return not coin.startswith(("@","#")) and "/" not in coin and ":" not in coin

def ordered_fills(fills, predicate=native_fill):
    """Recover execution order from position transitions, not opaque trade IDs.
    A None fill marks an ambiguous group; never invent its order.
    """
    from itertools import groupby
    from decimal import Decimal
    previous={}
    def start(f): return Decimal(f["startPosition"])
    def end(f): return start(f)+Decimal(f["sz"])*(1 if f["side"]=="B" else -1)
    key=lambda f:(int(f["time"]),f["coin"])
    for (_,coin),group in groupby(sorted(filter(predicate,fills),key=key),key=key):
        pending=list(group); sequence=[]; pos=previous.get(coin)
        while pending:
            matches=[f for f in pending if start(f)==pos]
            if not matches:
                ends={end(f) for f in pending}
                matches=[f for f in pending if start(f) not in ends]
            if len(matches)!=1:
                break
            f=matches[0]; pending.remove(f); sequence.append(f); pos=end(f)
        if pending:
            previous.pop(coin,None)
            yield coin,None
        else:
            previous[coin]=pos
            for f in sequence: yield coin,f

def reconstruct(fills, predicate=native_fill):
    from decimal import Decimal as D
    books={}; trades=[]; adds=[]; uncertain=0
    for coin,f in ordered_fills(fills,predicate):
        if f is None:
            books.pop(coin,None); uncertain+=1; continue
        old=D(f["startPosition"]); q=D(f["sz"])*(1 if f["side"]=="B" else -1)
        px=D(f["px"]); fee=D(f.get("fee","0")); pnl=D(f.get("closedPnl","0")); t=int(f["time"])
        new=old+q; b=books.get(coin)
        oid=f.get("oid",f["tid"])
        if old==0:
            if b is not None: uncertain+=1
            b={"side":1 if q>0 else -1,"entry":px,"open":t,"pnl":D(0),"size":D(0),"known":True,"orders":{oid:None}}
        elif b is None or b["size"]!=old:
            b={"side":1 if old>0 else -1,"entry":None,"open":None,"pnl":D(0),"size":old,"known":False,"orders":{}}
            uncertain+=1
        if old*q>=0:
            if old!=0 and b["entry"] is not None:
                if oid not in b["orders"]:
                    event={"coin":coin,"time":t,"oid":oid,"adverse":False,"increase":0.0}
                    b["orders"][oid]=[event,b["entry"],abs(old),D(0),D(0)]
                    adds.append(event)
                record=b["orders"][oid]
                if record is not None:
                    record[3]+=abs(q); record[4]+=abs(q)*px
                    record[0]["increase"]=float(record[3]/record[2])
                    record[0]["adverse"]=(record[4]/record[3]-record[1])*b["side"]<0
                b["entry"]=(abs(old)*b["entry"]+abs(q)*px)/abs(new)
            b["pnl"]-=fee
        else:
            closing=min(abs(old),abs(q))
            b["pnl"]+=pnl-fee*closing/abs(q)
            if new==0 or old*new<0:
                if b["known"]:
                    trades.append({"coin":coin,"side":b["side"],"open":b["open"],"close":t,"pnl":float(b["pnl"])})
                if old*new<0:
                    b={"side":1 if new>0 else -1,"entry":px,"open":t,"pnl":-fee*(1-closing/abs(q)),"known":True,"orders":{oid:None}}
        b["size"]=new
        if new==0: books.pop(coin,None)
        else: books[coin]=b
    return trades,adds,uncertain

def fill_diagnostics(raw):
    fills=[f for f in raw["fills"] if native_fill(f)]
    stamp=lambda t:datetime.fromtimestamp(t/1000,timezone.utc).isoformat()
    first=min((int(f["time"]) for f in fills),default=None)
    last=max((int(f["time"]) for f in fills),default=None)
    return {"raw_fills":len(raw["fills"]),"native_fills":len(fills),
            "unique_native_orders":len({(f["coin"],f.get("oid",f["tid"])) for f in fills}),
            "active_fill_days":len({int(f["time"])//86400000 for f in fills}),
            "first_native_fill_utc":stamp(first) if first is not None else None,
            "last_native_fill_utc":stamp(last) if last is not None else None,
            "days_since_last_fill_at_collection":round((raw["end"]-last)/86400000,2) if last is not None else None,
            "pagination_uncertain":raw.get("pagination_uncertain",True),
            "client_fill_cap_reached":raw.get("fill_audit",{}).get("client_cap_reached",len(raw["fills"])>=10000),
            "fill_pnl_ex_funding":sum(float(f["closedPnl"])-float(f.get("fee",0)) for f in fills) if all(f.get("feeToken","USDC")=="USDC" for f in fills) else None}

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
    checks={"trade_count":config["min_trades"]<=n<=config["max_trades"],"active_days":len(dates)>=config["min_active_days"],"active_weeks":len(weeks)>=config["min_active_weeks"],"profit_factor":pf is not None and pf>=config["min_profit_factor"],"concentration":best is not None and best<=config["max_best_share"] and top5<=config["max_top5_share"],"trimmed_pf":trimmed is not None and trimmed>=config["min_trimmed_pf"]}
    return {"trades":n,"net_pnl_ex_funding":sum(values),"win_rate":win,"profit_factor":pf,"trimmed_pf":trimmed,"best_share":best,"top5_share":top5,"active_close_days":len(dates),"active_close_weeks":len(weeks),"adverse_adds":sum(a["adverse"] for a in adds),"adds":len(adds),"coverage_verified":coverage_verified,"checks":checks,"status":"REVIEW_REQUIRED" if not coverage_verified or all(checks.values()) else "LOW_PRIORITY"}
