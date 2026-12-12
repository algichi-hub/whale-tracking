"""Hyperdash closed-cycle enrichment. Provider cycles are separate from fill-derived metrics."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from .neon_store import stamp
from .core import reconstruct
from .hyperdash_equity import DAY
SOURCE="hyperdash"
DATASET="completed_trades"
def number(value):
    if value is None: return None
    if isinstance(value,bool): raise ValueError("Invalid numeric field")
    try: v=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError) as exc: raise ValueError('Invalid numeric field') from exc
    if not v.is_finite(): raise ValueError("Nonfinite trade field")
    return v
def pick(row,*keys):
    for k in keys:
        if row.get(k) is not None: return row[k]
    return None
def timestamp(v):
    d=number(v)
    if d is None or d!=d.to_integral_value() or d<0: raise ValueError("Invalid trade timestamp")
    return int(d)
def parse_page(payload,start,end):
    rows=payload
    if isinstance(rows,dict):
        if rows.get("truncated") or (isinstance(rows.get("meta"),dict) and rows["meta"].get("truncated")):
            raise ValueError("Truncated trade response")
        rows=rows.get("data",rows.get("rows"))
        if isinstance(rows,dict): rows=rows.get("rows")
    if not isinstance(rows,list): raise ValueError("Unknown trades envelope")
    out={}
    for r in rows:
        if not isinstance(r,dict): raise ValueError("Invalid trade row")
        market=pick(r,"coin","market")
        side=str(pick(r,"side","direction")).lower()
        opened=timestamp(pick(r,"open_time","opened_at","entry_time"))
        closed=timestamp(pick(r,"close_time","closed_at","exit_time"))
        if not isinstance(market,str) or not market.strip() or side not in ("long","short") or not opened<=closed or not start<=closed<=end:
            raise ValueError("Invalid trade identity or bounds")
        entry=number(pick(r,"entry_px","entry_price"))
        exit=number(pick(r,"exit_px","exit_price"))
        size=number(pick(r,"size","sz"))
        nominal=number(pick(r,"notional","notional_usd"))
        if nominal is None and entry is not None and size is not None: nominal=abs(size)*entry
        if any(v is not None and v<=0 for v in (entry,exit)) or nominal is not None and nominal<0:
            raise ValueError("Invalid trade price/notional")
        # Never infer net PnL from unsigned fees or missing funding.
        net=number(pick(r,"net_pnl","net_pnl_usd"))
        fees=number(pick(r,"fees","fee_usd"))
        funding=number(pick(r,"funding_pnl","funding_usd"))
        trade_id=pick(r,"trade_id","id")
        identity=str(trade_id) if trade_id is not None else hashlib.sha256(json.dumps([market,side,opened,closed],separators=(",",":")).encode()).hexdigest()
        row=dict(trade_id=identity,market=market,side=side,open=opened,close=closed,entry=entry,exit=exit,notional=nominal,net=net,fees=fees,funding=funding,raw=r)
        if not identity: raise ValueError("Empty trade identity")
        if identity in out and out[identity]!=row: raise ValueError("Conflicting trade identity")
        out[identity]=row
    return sorted(out.values(),key=lambda x:(x["close"],x["trade_id"]))
def checkpoint(store,wallet):
    r=store.db.execute("""SELECT details FROM whale.sync_checkpoints
        WHERE address=%s AND source=%s AND dataset=%s""",(wallet,SOURCE,DATASET)).fetchone()
    return r[0] if r else {}
def next_range(previous,start,end):
    if end<start or end-start>90*DAY: raise ValueError("Invalid trade window")
    # Only terminal, successful pagination advances coverage, including empty windows.
    if previous.get("start",end)<=start and previous.get("end",0)>=end: return None
    if previous.get("start",end)<=start<=previous.get("end",0)<end:
        return max(start,previous["end"]-DAY),end
    return start,end
def save(store,wallet,rows):
    with store.db.transaction(),store.db.cursor() as cur:
        cur.executemany("""INSERT INTO whale.trades(address,source,trade_id,market,side,opened_at,closed_at,entry_price,exit_price,notional_usd,net_pnl_usd,fee_usd,funding_usd,raw)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(address,source,trade_id) DO NOTHING""",
            [(wallet,SOURCE,r["trade_id"],r["market"],r["side"],stamp(r["open"]),stamp(r["close"]),r["entry"],r["exit"],r["notional"],r["net"],r["fees"],r["funding"],store.json(r["raw"])) for r in rows])
def acquire(store,client,wallet,start,end,estimate):
    from .durable_pages import adapter_pages
    prior=checkpoint(store,wallet)
    target=next_range(prior,start,end)
    if target is None: return {"complete":True,"pages":0,"http_requests":0}
    a,b=target
    pages=0
    initial_requests=client.requests
    for payload in adapter_pages(store,client,DATASET,wallet,DATASET,{"start":a,"end":b},{"start_time":a,"end_time":b,"limit":500},estimate=estimate,ttl_seconds=7*DAY//1000):
        save(store,wallet,parse_page(payload,a,b))
        pages+=1
    if not pages: raise ValueError("No terminal page received")
    # Page-limit or transport failure above leaves coverage unchanged.
    details={"start":min(start,prior.get("start",start)) if a!=start else start,"end":end}
    store.db.execute("""INSERT INTO whale.sync_checkpoints(address,source,dataset,cursor_at,details)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(address,source,dataset) DO UPDATE SET
        cursor_at=excluded.cursor_at,details=excluded.details,updated_at=now()""",(wallet,SOURCE,DATASET,stamp(end),store.json(details)))
    return {"complete":True,"pages":pages,"http_requests":client.requests-initial_requests}
def load(store,wallet,start,end):
    return [dict(market=m,side=s,open=int(o.timestamp()*1000),close=int(c.timestamp()*1000),net=n,funding=f)
        for m,s,o,c,n,f in store.db.execute("""SELECT market,side,opened_at,closed_at,net_pnl_usd,funding_usd FROM whale.trades
        WHERE address=%s AND source=%s AND closed_at BETWEEN %s AND %s ORDER BY closed_at""",(wallet,SOURCE,stamp(start),stamp(end)))]
def compare(raw,provider,start,end):
    def perp(f):
        c=f["coin"];return not c.startswith(("@","#")) and "/" not in c
    local,_,uncertain=reconstruct(raw["fills"],perp)
    def key(m,s,o,c): return (m,s,o,c)
    from collections import defaultdict
    left=defaultdict(list); right=defaultdict(list)
    for t in local:
        if start<=t["open"]<=t["close"]<=end:
            left[key(t["coin"],"long" if t["side"]>0 else "short",t["open"],t["close"])].append(t)
    eligible=[t for t in provider if not t["market"].startswith(("@","#")) and "/" not in t["market"] and start<=t["open"]<=t["close"]<=end]
    for t in eligible:
        right[key(t["market"],t["side"],t["open"],t["close"])].append(t)
    ambiguous={k for k in left.keys()|right.keys() if len(left.get(k,[]))>1 or len(right.get(k,[]))>1}
    local={k:v[0] for k,v in left.items() if k not in ambiguous}
    remote={k:v[0] for k,v in right.items() if k not in ambiguous}
    shared=local.keys() & remote.keys()
    differences=[float(remote[k]["net"]-remote[k]["funding"])-local[k]["pnl"] for k in shared if remote[k]["net"] is not None and remote[k]["funding"] is not None and all(f.get("feeToken","USDC")=="USDC" for f in raw["fills"] if f["coin"]==k[0] and k[2]<=int(f["time"])<=k[3])]
    return dict(local_cycles=sum(map(len,left.values())),provider_cycles=len(provider),provider_in_window=len(eligible),exact_matches=len(shared),
        ambiguous_keys=len(ambiguous),provider_opened_before_window=sum(t["open"]<start<=t["close"]<=end for t in provider),
        local_only=len(local.keys()-remote.keys()),provider_only=len(remote.keys()-local.keys()),uncertain_local=uncertain,
        comparable_pnl=len(differences),mean_abs_pnl_difference=sum(map(abs,differences))/len(differences) if differences else None,
        note="Exact timestamps only; PnL comparison removes known funding; no replacement of local KPI")
