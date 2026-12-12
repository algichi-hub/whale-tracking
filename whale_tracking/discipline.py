"""Conservative discipline evidence. Never infer absence of SL from missing data."""
from collections import defaultdict
from decimal import Decimal as D
from hashlib import sha256
import json
from .core import address,ordered_fills
from .sizing_metrics import perp
from .hyperdash_pnl import num
from .neon_store import stamp
from .hyperdash_client import ROUTES,BudgetError,Incomplete
from .market_catalog import time_ms
DATASETS=("open_orders","order_history","risk")
def parse(payload,wallet,dataset):
    wallet=address(wallet)
    if dataset not in DATASETS:raise ValueError("Invalid dataset")
    if not isinstance(payload,dict):raise ValueError("Unknown evidence envelope")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict):raise ValueError("Invalid meta")
    rows=payload.get("data",payload.get("rows"))
    if isinstance(rows,dict):rows=rows.get("rows")
    if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):raise ValueError("Invalid evidence rows")
    for r in [meta,*rows]:
        w=r.get("address",r.get("wallet"))
        if w is not None and address(w)!=wallet:raise ValueError("Wrong wallet")
    if payload.get("next_cursor") or meta.get("next_cursor"):raise Incomplete("Unexpected pagination; evidence not complete")
    t=meta.get("snapshot_time",meta.get("sweep_time",meta.get("time",meta.get("input_at") if dataset=="risk" else None)))
    t=time_ms(t) if t is not None else None
    complete=not (payload.get("truncated") or meta.get("truncated"))
    # History cap and current snapshots cannot prove full historical coverage.
    if dataset=="order_history":complete=False
    digest=sha256(json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    return dict(wallet=wallet,dataset=dataset,digest=digest,time=t,complete=complete,rows=rows,meta=meta,payload=payload)
def save(store,e):
    with store.db.transaction():
        return store.db.execute("""INSERT INTO whale.discipline_evidence(address,source,dataset,digest,provider_at,complete,payload)
            VALUES (%s,'hyperdash',%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING digest""",
            (e["wallet"],e["dataset"],e["digest"],stamp(e["time"]) if e["time"] is not None else None,e["complete"],store.json(e["payload"]))).fetchone() is not None
def acquire(store,client,wallet,dataset,estimate):
    if dataset not in DATASETS:raise ValueError("Invalid dataset")
    route="discipline_"+dataset
    if route not in ROUTES:raise BudgetError("Unverified HTTP contract")
    before=client.requests
    payload=client.page(route,wallet,{"all_dexes":"true"} if dataset=="open_orders" else {},estimate=estimate,ttl_seconds=60 if dataset!="order_history" else 3600)
    return dict(inserted=save(store,parse(payload,wallet,dataset)),http_requests=client.requests-before)
def latest(store,wallet,dataset):
    r=store.db.execute("""SELECT payload,complete FROM whale.discipline_evidence WHERE address=%s AND source='hyperdash' AND dataset=%s
        ORDER BY observed_at DESC,digest DESC LIMIT 1""",(wallet,dataset)).fetchone()
    if not r:return None
    result=parse(r[0],wallet,dataset)
    result["complete"]=result["complete"] and r[1]
    return result
def protection(positions,evidence,position_time,max_age_ms=60000):
    """Compare only contemporaneous observations; coverage is observed not guaranteed execution."""
    result=[]
    for p in positions:
        coin=p["coin"]; size=num(p["size"]); mark=num(p.get("mark"))
        if size is None or size==0 or not perp(coin):continue
        row=dict(coin=coin,status="UNKNOWN",sl_count=0,tp_count=0,sl_size=None,tp_size=None)
        result.append(row)
        if not evidence or evidence["time"] is None or position_time is None or abs(evidence["time"]-position_time)>max_age_ms or mark is None or mark<=0:continue
        # Explicit dex coverage is required before claiming that protection was absent.
        dex=coin.split(":",1)[0] if ":" in coin else ""
        dexes=evidence["meta"].get("dexes",[])
        covered=evidence["complete"] and isinstance(dexes,list) and dex in dexes
        unknown=False;seen=set();totals={"sl":D(0),"tp":D(0)}
        for o in evidence["rows"]:
            if o.get("coin",o.get("market"))!=coin:continue
            kind=o.get("tpsl",o.get("trigger_type"))
            if kind not in ("sl","tp"):
                if o.get("isTrigger") is True or o.get("trigger_px") is not None:unknown=True
                continue
            oid=o.get("oid",o.get("order_id"))
            if oid is None or str(oid) in seen:unknown=True;continue
            seen.add(str(oid))
            side=o.get("side")
            px=num(o.get("triggerPx",o.get("trigger_px")))
            qty=num(o.get("sz",o.get("size")))
            if side not in ("A","B") or type(o.get("reduceOnly",o.get("reduce_only"))) is not bool or px is None or qty is None or qty<=0:unknown=True;continue
            if not o.get("reduceOnly",o.get("reduce_only")) or side!=("A" if size>0 else "B"):continue
            correct=(px<mark if size>0 else px>mark) if kind=="sl" else (px>mark if size>0 else px<mark)
            if not correct:unknown=True;continue
            row[kind+"_count"]+=1;totals[kind]+=qty
        for k in ("sl","tp"):
            if row[k+"_count"]:row[k+"_size"]=float(totals[k])
        row["status"]="SL_OBSERVED" if row["sl_count"] else "NO_SL_OBSERVED" if covered and not unknown else "UNKNOWN"
        row["sl_nominal_coverage"]=float(min(totals["sl"]/abs(size),1)) if row["sl_count"] else None
        row["complete_dex_coverage"]=covered
    return result
def order_history(evidence):
    if not evidence:return dict(status="UNKNOWN",counts={})
    seen=set();counts=defaultdict(int)
    for r in evidence["rows"]:
        oid=r.get("oid",r.get("order_id"));status=r.get("status")
        t=r.get("statusTimestamp",r.get("time"))
        coin=r.get("coin",r.get("market"))
        if oid is None or t is None or not isinstance(status,str) or not isinstance(coin,str):continue
        k=(coin,str(oid),str(t),status)
        if k not in seen:counts[status]+=1;seen.add(k)
    return dict(status="OBSERVED_PARTIAL",counts=dict(counts),unique_updates=len(seen))
def risk(evidence):
    if not evidence or not evidence["rows"]:return dict(status="UNKNOWN")
    m=evidence["meta"]
    move=num(m.get("btc_move"))
    return dict(status="OBSERVED",provider_time=evidence["time"],positions=len(evidence["rows"]),
        btc_move=float(move) if move is not None and m.get("btc_projection") is True else None,
        btc_projection=m.get("btc_projection") is True,books=m.get("books"),method="Statistical BTC projection, not exact liquidation price")
def discipline(fills,start,end,min_adds=2,min_growth=1.5):
    """Repeated adverse additions of increasing order size, not proof of martingale."""
    if min_adds<2 or min_growth<=1:raise ValueError("Invalid pattern thresholds")
    books={};events=[];sequences=[];ambiguous=0
    for coin,f in ordered_fills([f for f in fills if int(f["time"])<=end],lambda f:perp(f["coin"])):
        if f is None:books.pop(coin,None);ambiguous+=1;continue
        old=D(f["startPosition"]);q=D(f["sz"])*(1 if f["side"]=="B" else -1);new=old+q;px=D(f["px"]);t=int(f["time"]);oid=f.get("oid")
        b=books.get(coin)
        if old==0 or old*new<0:
            seq=[];sequences.append(seq)
            books[coin]=dict(size=new,entry=px,opening=oid,orders={},sequence=seq) if new else None
            continue
        if not b or b["size"]!=old:
            books.pop(coin,None);ambiguous+=1;continue
        if old*q>0:
            if oid is None:
                b["sequence"]=[];sequences.append(b["sequence"]);ambiguous+=1
            elif oid!=b["opening"]:
                if oid not in b["orders"]:
                    rec=dict(coin=coin,time=t,oid=oid,size=abs(q),adverse=(px-b["entry"])*old<0)
                    b["orders"][oid]=rec
                    if t>=start:events.append(rec)
                    b["sequence"].append(rec)
                else:b["orders"][oid]["size"]+=abs(q)
            b["entry"]=(abs(old)*b["entry"]+abs(q)*px)/abs(new)
        else:
            b["sequence"]=[];sequences.append(b["sequence"])
        b["size"]=new
        if not new:books.pop(coin,None)
    patterns=[]
    for seq in sequences:
        streak=[]
        for r in seq:
            if r["time"]<start or not r["adverse"]:
                streak=[];continue
            if streak and r["size"]<streak[-1]["size"]*D(str(min_growth)):streak=[]
            streak.append(r)
            if len(streak)==min_adds:patterns.append(dict(coin=r["coin"],first_ms=streak[0]["time"],last_ms=r["time"],orders=min_adds))
    adverse=[r for r in events if r["adverse"]]
    return dict(additions=len(events),adverse_additions=len(adverse),adverse_ratio=len(adverse)/len(events) if events else None,
        ambiguous_transitions=ambiguous,patterns=patterns,pattern_status="PATTERN_OBSERVED" if patterns else "NO_PATTERN_IN_OBSERVED_FILLS" if events else "UNKNOWN",quality="ESTIMATED")
