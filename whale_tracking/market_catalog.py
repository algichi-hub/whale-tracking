"""Immutable market taxonomy. Never infer numeric L1 IDs from symbols or sorting."""
from collections import defaultdict
from datetime import datetime,timezone
from hashlib import sha256
import json,re
from .neon_store import stamp
from .sizing_metrics import perp
from .advanced import stats

CLASSES={"crypto","stocks","indices","commodities","fx"}
SECTORS={"majors","memes","alts","stocks","indices","commodities","fx"}
CATEGORIES={"btc","eth_majors","hype","memes","equities","indices","commodities","fx","other"}
SOURCE="hyperdash"
def venue(market):
    if market.startswith("#"): return "outcome"
    if market.startswith("@") or "/" in market: return "spot"
    return "hip3" if ":" in market else "native"
def market_name(v):
    if not isinstance(v,str) or not re.fullmatch(r"[A-Za-z0-9:_/@.\-]{1,40}",v): raise ValueError("Invalid market")
    return v
def time_ms(v):
    if type(v) is int and v>0: return v
    if isinstance(v,str):
        d=datetime.fromisoformat(v.replace("Z","+00:00"))
        if d.tzinfo is not None: return int(d.timestamp()*1000)
    raise ValueError("Missing or invalid provider timestamp")
def enum(v,allowed):
    if v in (None,""): return None
    if v not in allowed: raise ValueError("Unknown taxonomy value: "+str(v))
    return v
def parse(payload):
    if isinstance(payload,list): rows=payload
    elif isinstance(payload,dict):
        meta=payload.get("meta") or {}
        if payload.get("truncated") or meta.get("truncated"): raise ValueError("Truncated catalog")
        rows=payload.get("data",payload.get("rows"))
        if isinstance(rows,dict): rows=rows.get("rows")
    else: raise ValueError("Unknown catalog envelope")
    if not isinstance(rows,list): raise ValueError("Unknown catalog rows")
    out={}
    for r in rows:
        m=market_name(r.get("coin",r.get("market")))
        if not perp(m): raise ValueError("Non-perp in perp catalog")
        t=time_ms(r.get("updated_at"))
        item=dict(market=m,time=t,asset_class=enum(r.get("asset_class"),CLASSES),sector=enum(r.get("sector"),SECTORS),
            category=enum(r.get("category"),CATEGORIES),display_name=r.get("display_name"),raw=r)
        k=(m,t)
        if k in out and out[k]!=item: raise ValueError("Conflicting taxonomy row")
        out[k]=item
    return list(out.values())
def digest(rows):
    return sha256(json.dumps(sorted(rows,key=lambda r:(r["market"],r["time"])),sort_keys=True,separators=(",",":")).encode()).hexdigest()
def publish(store,rows):
    if not rows: raise ValueError("Empty catalog cannot be published")
    key=digest(rows)
    with store.db.transaction(),store.db.cursor() as cur:
        cur.execute("INSERT INTO whale.market_catalog_runs(source,digest,row_count) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING digest",(SOURCE,key,len(rows)))
        if cur.fetchone() is None: return False
        cur.execute("SELECT market,effective_at,raw FROM whale.market_taxonomy WHERE source=%s AND market=ANY(%s)",(SOURCE,sorted({r["market"] for r in rows})))
        previous={(m,int(t.timestamp()*1000)):raw for m,t,raw in cur.fetchall()}
        if any((r["market"],r["time"]) in previous and previous[(r["market"],r["time"])]!=r["raw"] for r in rows):
            raise ValueError("Conflicting persisted taxonomy revision")
        cur.executemany("""INSERT INTO whale.market_taxonomy(source,market,effective_at,asset_class,sector,category,display_name,raw)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            [(SOURCE,r["market"],stamp(r["time"]),r["asset_class"],r["sector"],r["category"],r["display_name"],store.json(r["raw"])) for r in rows])
    return True
def acquire(store,client,estimate):
    # Stage all pages before publication: interrupted scans never mark a partial catalog complete.
    from .durable_pages import adapter_pages
    items={}; initial=client.requests
    for payload in adapter_pages(store,client,"market_catalog",None,"market_catalog",{}, {},estimate=estimate,ttl_seconds=86400):
        for r in parse(payload):
            k=(r["market"],r["time"])
            if k in items and items[k]!=r: raise ValueError("Conflicting catalog pages")
            items[k]=r
    rows=list(items.values())
    return dict(rows=len(rows),published=publish(store,rows),http_requests=client.requests-initial)
def parse_mapping(rows,observed_ms):
    t=time_ms(observed_ms); out={}
    for r in rows:
        m=market_name(r.get("market",r.get("coin")))
        a=r.get("asset_id")
        if type(a) is not int or a<0 or not perp(m): raise ValueError("Invalid explicit asset mapping")
        if a in out and out[a]["market"]!=m: raise ValueError("Ambiguous ID within mapping")
        out[a]=dict(asset_id=a,market=m,time=t,raw=r)
    return list(out.values())
def save_mapping(store,rows,source):
    if source not in ("hyperliquid","hyperdash"): raise ValueError("Invalid mapping source")
    with store.db.transaction(),store.db.cursor() as cur:
        cur.executemany("""INSERT INTO whale.market_asset_ids(source,asset_id,market,observed_at,raw)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            [(source,r["asset_id"],r["market"],stamp(r["time"]),store.json(r["raw"])) for r in rows])
def resolve(asset_id,observed_ms,mappings,explicit=None):
    if explicit is not None: return market_name(explicit)
    # No future observations; only unanimous historical evidence.
    names={r["market"] for r in mappings if r["asset_id"]==asset_id and r["time"]<=observed_ms}
    return next(iter(names)) if len(names)==1 else None
def load(store,end):
    return {m:dict(asset_class=a,sector=s,category=c,display_name=n,time=int(t.timestamp()*1000))
        for m,a,s,c,n,t in store.db.execute("""SELECT DISTINCT ON (market) market,asset_class,sector,category,display_name,effective_at
        FROM whale.market_taxonomy WHERE source='hyperdash' AND effective_at<=%s ORDER BY market,effective_at DESC""",(stamp(end),))}
def classified_stats(orders,catalog,asof):
    groups={k:defaultdict(list) for k in ("asset_class","sector","category","venue")}
    for o in orders:
        m=o["coin"]; row=catalog.get(m,{})
        if row.get("time",0)>asof: row={}
        for k in ("asset_class","sector","category"): groups[k][row.get(k) or "unmapped"].append(o)
        groups["venue"][venue(m)].append(o)
    return {k:{name:stats(os) for name,os in sorted(v.items())} for k,v in groups.items()}

def load_mappings(store,end):
    return [dict(asset_id=a,market=m,time=int(t.timestamp()*1000)) for a,m,t in store.db.execute(
        "SELECT asset_id,market,observed_at FROM whale.market_asset_ids WHERE observed_at<=%s",(stamp(end),))]
def resolve_actions(store,wallet,start,end):
    mappings=load_mappings(store,end)
    return [dict(event_id=i,asset_id=a,market=resolve(a,int(t.timestamp()*1000),mappings,m),accepted=ok)
        for i,a,m,t,ok in store.db.execute("""SELECT event_id,asset_id,market,observed_at,accepted FROM whale.leverage_actions
        WHERE address=%s AND observed_at BETWEEN %s AND %s ORDER BY observed_at,event_id""",(wallet,stamp(start),stamp(end)))]
