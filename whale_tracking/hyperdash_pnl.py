"""Daily provider PnL, separate scopes, explicit flow reconciliation."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from .hyperdash_equity import DAY
CALENDAR="account_calendar"
PERP="perp_trading"
SOURCE="hyperdash"
def num(v):
    if v is None: return None
    if isinstance(v,bool): raise ValueError("Invalid monetary value")
    try: x=Decimal(str(v))
    except (InvalidOperation,ValueError,TypeError) as e: raise ValueError("Invalid monetary value") from e
    if not x.is_finite(): raise ValueError("Nonfinite monetary value")
    return x
def pick(r,*keys):
    for k in keys:
        if r.get(k) is not None: return r[k]
    return None
def parse(payload,scope,start,end):
    if scope not in (CALENDAR,PERP): raise ValueError("Invalid scope")
    if not isinstance(payload,dict): raise ValueError("Unknown PnL envelope")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict) or meta.get("truncated") or payload.get("truncated"): raise ValueError("Truncated or invalid response")
    rows=payload.get("data",payload.get("rows"))
    if isinstance(rows,dict): rows=rows.get("rows")
    if not isinstance(rows,list): raise ValueError("Unknown PnL rows")
    out={}
    for r in rows:
        d=date.fromisoformat(str(pick(r,"day","date")))
        if not start<=d<=end: raise ValueError("Day outside requested range")
        pnl=num(pick(r,"pnl","pnl_usd","daily_pnl"))
        if pnl is None: raise ValueError("Missing daily PnL")
        eq=num(pick(r,"account_value","equity_usd","account_value_usd")) if scope==CALENDAR else None
        flow=num(pick(r,"net_flows","net_transfers_usd","net_flow")) if scope==CALENDAR else None
        if eq is not None and eq<0: raise ValueError("Negative equity")
        item=dict(day=d,pnl=pnl,equity=eq,flow=flow,raw=r)
        if d in out and out[d]!=item: raise ValueError("Conflicting daily rows")
        out[d]=item
    return sorted(out.values(),key=lambda r:r["day"])
def dates(start,end):
    if end<start: return []
    return [start+timedelta(days=i) for i in range((end-start).days+1)]
def missing(rows,start,end):
    have={r["day"] for r in rows}
    return [d for d in dates(start,end) if d not in have]
def load(store,wallet,scope,start,end):
    return [dict(day=d,equity=e,pnl=p,flow=f,raw=r) for d,e,p,f,r in store.db.execute(
        """SELECT day,equity_usd,pnl_usd,net_transfers_usd,raw FROM whale.daily_metrics
        WHERE address=%s AND source=%s AND scope=%s AND day BETWEEN %s AND %s ORDER BY day""",
        (wallet,SOURCE,scope,start,end))]
def save(store,wallet,scope,rows):
    # Preserve prior observations and source provenance; report revisions, never silently overwrite.
    with store.db.transaction(),store.db.cursor() as cur:
        cur.executemany("""INSERT INTO whale.daily_metrics(address,day,source,scope,equity_usd,pnl_usd,net_transfers_usd,observed_at,raw)
        VALUES (%s,%s,%s,%s,%s,%s,%s,now(),%s)
        ON CONFLICT(address,day,source,scope) DO NOTHING""",
        [(wallet,r["day"],SOURCE,scope,r["equity"],r["pnl"],r["flow"],store.json(r["raw"])) for r in rows])
def evaluate_window(rows,start,end):
    """Daily sampled drawdown using previous equity and explicit external flows.
    Require prior day equity, contiguous dates and accounting identity.
    """
    by={r["day"]:r for r in rows}
    needed=dates(start-timedelta(days=1),end)
    gaps=[d.isoformat() for d in needed if d not in by]
    result=dict(pnl=None,drawdown=None,missing_days=gaps,flow_mismatches=[],quality="UNKNOWN")
    if gaps: return result
    idx=peak=Decimal(1); dd=Decimal(0); total=Decimal(0)
    for d in needed[1:]:
        prev=by[d-timedelta(days=1)]["equity"]
        r=by[d]; e,p,f=r["equity"],r["pnl"],r["flow"]
        if any(v is None for v in (prev,e,p,f)) or prev<=0 or e<=0:
            return result
        tolerance=max(Decimal("0.02"),abs(e)*Decimal("0.000001"))
        if abs(e-prev-p-f)>tolerance:
            result["flow_mismatches"].append(d.isoformat())
            return result
        factor=1+p/prev
        if factor<=0: return result
        idx*=factor; peak=max(peak,idx); dd=max(dd,1-idx/peak); total+=p
    result.update(pnl=float(total),drawdown=float(dd),quality="ESTIMATED",
        method="daily chain-linked returns; flows treated at end of interval; not intraday drawdown")
    return result
def acquire(store,client,wallet,scope,start,end,estimate):
    from .durable_pages import adapter_pages,pending_query
    before=load(store,wallet,scope,start,end)
    gaps=missing(before,start,end)
    target={"start":start.isoformat(),"end":end.isoformat()}
    pinned=pending_query(store,client,"pnl_calendar",wallet,scope,target) if scope==CALENDAR else None
    if not gaps and not pinned: return dict(new_days=0,complete=True,http_requests=0,revisions=0)
    if scope!=CALENDAR: raise ValueError("Perp PnL HTTP route pending provider verification")
    endpoint="pnl_calendar"
    params=pinned or {"from":min(gaps).isoformat(),"to":max(gaps).isoformat()}
    initial=client.requests; revisions=0; pages=0
    known={r["day"]:r for r in before}
    for payload in adapter_pages(store,client,endpoint,wallet,scope,target,params,estimate=estimate,ttl_seconds=86400):
        # Rolling perp endpoint may contain dates outside the requested window.
        lo=date.fromisoformat(params["from"])
        hi=date.fromisoformat(params["to"])
        parsed=parse(payload,scope,lo,hi)
        selected=[r for r in parsed if start<=r["day"]<=end]
        for r in selected:
            old=known.get(r["day"])
            if old and any(old[k]!=r[k] for k in ("pnl","equity","flow")): revisions+=1
        save(store,wallet,scope,selected); pages+=1
    if not pages: raise ValueError("No terminal page")
    after=load(store,wallet,scope,start,end)
    remaining=missing(after,start,end)
    return dict(new_days=len(after)-len(before),complete=not remaining,
        missing_days=[d.isoformat() for d in remaining],http_requests=client.requests-initial,revisions=revisions)
def summary(rows,start,end):
    by={r["day"]:r for r in rows}
    required=dates(start,end)
    if not required or any(d not in by or by[d]["pnl"] is None for d in required): return None
    return float(sum(by[d]["pnl"] for d in required))

def approved_metrics(raw):
    """Only explicit scope approval can feed existing provisional CTS risk metrics."""
    if not raw.get("hyperdash_pnl_approved"): return {},None
    end=datetime.fromtimestamp(raw["end"]/1000,timezone.utc).date()-timedelta(days=1)
    rows=raw.get("hyperdash_pnl_calendar",[])
    results={days:evaluate_window(rows,end-timedelta(days=days-1),end) for days in (30,90)}
    # Account-calendar scope is not identical to native/perp trading PnL.
    # Integrate only drawdown, and keep it estimated; never replace trading PnL.
    metrics={f"drawdown_{d}d":r["drawdown"] for d,r in results.items() if r["drawdown"] is not None}
    return metrics,{"source":SOURCE,"scope":CALENDAR,"windows":results,"quality":"ESTIMATED"}
