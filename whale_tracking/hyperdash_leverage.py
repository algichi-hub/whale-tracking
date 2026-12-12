"""Evidence-based leverage history. Configuration actions are not executed positions."""
from collections import Counter,defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from .neon_store import stamp
from .hyperdash_pnl import num
from .hyperdash_equity import DAY
from .sizing_metrics import perp
from datetime import datetime,timezone
EARLIEST=int(datetime(2026,11,5,20,40,tzinfo=timezone.utc).timestamp()*1000)
SOURCE="hyperdash"
TYPES=("updateLeverage","updateIsolatedMargin")
def timestamp(v):
    x=num(v)
    if x is None or x!=x.to_integral_value() or x<0: raise ValueError("Invalid timestamp")
    return int(x)
def positive_int(v):
    x=timestamp(v)
    if x<1: raise ValueError("Invalid leverage")
    return x
def envelope(payload):
    if not isinstance(payload,dict): raise ValueError("Unknown response envelope")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict) or meta.get("truncated") or payload.get("truncated"): raise ValueError("Truncated response")
    rows=payload.get("data",payload.get("rows"))
    if isinstance(rows,dict): rows=rows.get("rows")
    if not isinstance(rows,list): raise ValueError("Unknown rows")
    return rows,meta
def parse_actions(payload,start,end,kind):
    rows,_=envelope(payload)
    out={}
    for r in rows:
        a=r.get("action")
        if not isinstance(a,dict) or a.get("type")!=kind: raise ValueError("Unexpected action")
        t=timestamp(r.get("time",r.get("timestamp")))
        if not start<=t<=end: raise ValueError("Action outside window")
        asset=timestamp(a["asset"]) if a.get("asset") is not None else None
        market=r.get("coin",r.get("market"))
        if market is not None and (not isinstance(market,str) or not market or not perp(market)): raise ValueError("Invalid market")
        response=r.get("response")
        status=response.get("status") if isinstance(response,dict) else None
        accepted=True if status=="ok" else False if status in ("err","error") else None
        mode=None; leverage=None; delta=None
        if kind=="updateLeverage":
            if type(a.get("isCross")) is not bool: raise ValueError("Unknown margin mode")
            mode="cross" if a["isCross"] else "isolated"
            leverage=positive_int(a.get("leverage"))
        else: delta=num(a.get("ntli"))
        # Explicit action identifier preferred; content hash avoids counting identical replays.
        eid=r.get("id",r.get("hash"))
        eid=str(eid)+":"+str(r.get("action_index",0)) if eid is not None else sha256(json.dumps(r,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        item=dict(id=eid,time=t,kind=kind,market=market,asset=asset,mode=mode,leverage=leverage,delta=delta,accepted=accepted,raw=r)
        if eid in out and out[eid]!=item: raise ValueError("Conflicting action identity")
        out[eid]=item
    return sorted(out.values(),key=lambda x:(x["time"],x["id"]))
def parse_positions(payload, wallet=None):
    rows,meta=envelope(payload)
    if meta.get("sample") is True:raise ValueError("Sample is not portfolio evidence")
    if payload.get("has_more") or payload.get("next_cursor") or meta.get("next_cursor"):raise ValueError("Nonterminal portfolio")
    if wallet is not None and meta.get("address") is not None:
        from .core import address
        if address(meta["address"])!=address(wallet):raise ValueError("Wrong portfolio wallet")
    t=timestamp(meta.get("snapshot_time",meta.get("time",meta.get("as_of"))))
    out={}
    for r in rows:
        if r.get("kind")=="spot": continue
        if r.get("kind")!="perp": raise ValueError("Unknown portfolio row")
        market=r.get("market",r.get("coin"))
        if not isinstance(market,str) or not market or not perp(market): raise ValueError("Invalid market")
        size=num(r.get("signed_size",r.get("szi",r.get("size"))))
        if size is None: raise ValueError("Missing position size")
        if size==0: continue
        lev=r.get("leverage")
        mode=r.get("margin_mode",r.get("leverage_type"))
        if isinstance(lev,dict): mode=lev.get("type",mode);lev=lev.get("value")
        if mode not in (None,"cross","isolated"): raise ValueError("Invalid margin mode")
        leverage=positive_int(lev) if lev is not None else None
        margin=num(r.get("margin_usd",r.get("margin_used")))
        nominal=num(r.get("notional_usd",r.get("notional",r.get("value"))))
        if any(v is not None and v<0 for v in (margin,nominal)): raise ValueError("Negative margin/notional")
        item=dict(time=t,coin=market,size=size,mode=mode,leverage=leverage,margin_usd=margin,notional=nominal,source=SOURCE)
        if market in out and out[market]!=item: raise ValueError("Conflicting position")
        out[market]=item
    return list(out.values())
def range_for(prior,start,end):
    start=max(start,EARLIEST)
    if end<start: return None
    if end-start>90*DAY: raise ValueError("Range exceeds 90 days")
    if prior and prior.get("start",end)<=start and prior.get("end",0)>=end: return None
    if prior and prior.get("start",end)<=start<=prior.get("end",0)<end:
        start=max(start,prior["end"]-DAY)
    return start,end
def acquire_actions(store,client,wallet,start,end,kind,estimate):
    from .durable_pages import adapter_pages
    if kind not in TYPES: raise ValueError("Unsupported action")
    dataset="l1_"+kind
    row=store.db.execute("SELECT details FROM whale.sync_checkpoints WHERE address=%s AND source=%s AND dataset=%s",(wallet,SOURCE,dataset)).fetchone()
    prior=row[0] if row else {}
    target=range_for(prior,start,end)
    if target is None: return dict(pages=0,http_requests=0)
    a,b=target; pages=0; initial=client.requests
    for payload in adapter_pages(store,client,"l1_actions",wallet,dataset,{"start":a,"end":b},{"action_type":kind,"start_time":a,"end_time":b,"limit":1000},estimate=estimate,ttl_seconds=DAY//1000):
        rows=parse_actions(payload,a,b,kind)
        with store.db.transaction(),store.db.cursor() as cur:
            cur.executemany("""INSERT INTO whale.leverage_actions(address,source,event_id,observed_at,action_type,market,asset_id,margin_mode,leverage,margin_delta_raw,accepted,raw)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
              [(wallet,SOURCE,r["id"],stamp(r["time"]),r["kind"],r["market"],r["asset"],r["mode"],r["leverage"],r["delta"],r["accepted"],store.json(r["raw"])) for r in rows])
        pages+=1
    if not pages: raise ValueError("No terminal page")
    details={"start":min(a,prior.get("start",a)),"end":b}
    store.db.execute("""INSERT INTO whale.sync_checkpoints(address,source,dataset,cursor_at,details) VALUES (%s,%s,%s,%s,%s)
        ON CONFLICT(address,source,dataset) DO UPDATE SET cursor_at=excluded.cursor_at,details=excluded.details,updated_at=now()""",(wallet,SOURCE,dataset,stamp(b),store.json(details)))
    return dict(pages=pages,http_requests=client.requests-initial)
def save_positions(store,wallet,rows):
    with store.db.transaction(),store.db.cursor() as cur:
        cur.executemany("""INSERT INTO whale.position_leverage_observations(address,source,observed_at,market,signed_size,margin_mode,leverage,margin_usd,notional_usd)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            [(wallet,r["source"],stamp(r["time"]),r["coin"],r["size"],r["mode"],r["leverage"],r["margin_usd"],r["notional"]) for r in rows])
def load_positions(store,wallet,start,end):
    return [dict(source=s,time=int(t.timestamp()*1000),coin=c,size=z,mode=m,leverage=l,margin_usd=v,notional=n)
        for s,t,c,z,m,l,v,n in store.db.execute("""SELECT source,observed_at,market,signed_size,margin_mode,leverage,margin_usd,notional_usd
        FROM whale.position_leverage_observations WHERE address=%s AND observed_at BETWEEN %s AND %s ORDER BY observed_at,market""",(wallet,stamp(start),stamp(end)))]
def distribution(rows):
    groups=defaultdict(list)
    for r in rows: groups[r["coin"]].append(r);groups["all_perps"].append(r)
    result={}
    for market,rs in groups.items():
        # Count unique position observations, not fills or configuration changes.
        seen={}; conflicts=set()
        for r in rs:
            k=(r["time"],r["coin"])
            v=(r["mode"],r["leverage"])
            if k in seen and seen[k]!=v: conflicts.add(k)
            seen[k]=v
        counts=Counter(v[1] for k,v in seen.items() if k not in conflicts and v[1] is not None)
        modes=Counter(v[0] for k,v in seen.items() if k not in conflicts and v[0] is not None)
        result[market]=dict(observations=len(seen),known_leverage=sum(counts.values()),leverage_counts=dict(counts),margin_modes=dict(modes),
            modes=sorted(k for k,v in counts.items() if v==max(counts.values(),default=0)),conflicting_observations=len(conflicts))
    return result
def merge_margins(existing,premium):
    out={(r["time"],r["coin"]):r for r in existing}
    for r in premium:
        if r["margin_usd"] is not None:
            out.setdefault((r["time"],r["coin"]),dict(time=r["time"],coin=r["coin"],margin_usd=float(r["margin_usd"])))
    return list(out.values())
