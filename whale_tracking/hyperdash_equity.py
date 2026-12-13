"""Hourly Hyperdash account-value enrichment; never infer trading PnL from equity."""
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from .neon_store import stamp
from .hyperdash_client import Incomplete
HOUR=3600000
DAY=24*HOUR
SOURCE="hyperdash"
SCOPE="account_value"
MARIA="0x5661a070eb13c7c55ac3210b2447d4bea426cbf5"

def parse_page(payload,start,end,*,allow_signed=False):
    rows=payload
    if isinstance(rows,dict):
        rows=rows.get("data",rows.get("rows"))
        if isinstance(rows,dict): rows=rows.get("rows")
    if not isinstance(rows,list): raise ValueError("Unrecognized account value envelope")
    out={}
    for row in rows:
        if not isinstance(row,dict): raise ValueError("Invalid equity row")
        t=row.get("time",row.get("timestamp",row.get("snapshot_time",row.get("observed_at"))))
        v=row.get("account_value",row.get("account_value_usd",row.get("equity_usd")))
        if isinstance(t,bool) or t is None or isinstance(v,bool) or v is None:
            raise ValueError("Missing timestamp or account value")
        try:
            if isinstance(t,str) and not t.isdecimal():
                d=datetime.fromisoformat(t.replace("Z","+00:00"))
                if d.tzinfo is None: raise ValueError("Naive timestamp")
                t=int(d.timestamp()*1000)
            else:
                dt=Decimal(str(t))
                if not dt.is_finite() or dt!=dt.to_integral_value(): raise ValueError("Invalid timestamp")
                t=int(dt)
            v=Decimal(str(v))
        except (InvalidOperation,ValueError,TypeError,OverflowError) as exc:
            raise ValueError("Invalid equity observation") from exc
        if not start<=t<=end or not v.is_finite() or (v<0 and not allow_signed):
            raise ValueError("Equity observation outside requested range or invalid value")
        if t in out and out[t]!=v: raise ValueError("Conflicting duplicate timestamp")
        out[t]=v
    return sorted(out.items())

def missing_ranges(times,start,end,overlap=2*HOUR):
    """Hourly buckets, not exact clock alignment. Repair internal gaps first."""
    if start%HOUR or end%HOUR or end<=start: raise ValueError("Invalid hourly window")
    have={t//HOUR*HOUR for t in times if start<=t<end}
    missing=[t for t in range(start,end,HOUR) if t not in have]
    runs=[]
    for t in missing:
        if runs and t==runs[-1][1]+HOUR: runs[-1]=(runs[-1][0],t)
        else: runs.append((t,t))
    # Merge overlapping padded windows; avoid re-requesting a fully covered interval.
    out=[]
    for a,b in runs:
        a=max(start,a-overlap); b=min(end-1,b+HOUR-1)
        if out and a<=out[-1][1]+1: out[-1]=(out[-1][0],max(out[-1][1],b))
        else: out.append((a,b))
    return out

def load(store,wallet,start,end):
    return [(int(t.timestamp()*1000),v) for t,v in store.db.execute(
        """SELECT observed_at,equity_usd FROM whale.portfolio_history
        WHERE address=%s AND source=%s AND scope=%s AND observed_at BETWEEN %s AND %s
        ORDER BY observed_at""",(wallet,SOURCE,SCOPE,stamp(start),stamp(end)))]

def save(store,wallet,rows):
    # Preserve the first accepted observation; never overwrite historical data.
    with store.db.transaction(),store.db.cursor() as cur:
        cur.executemany("""INSERT INTO whale.portfolio_history(address,source,scope,observed_at,equity_usd)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(address,source,scope,observed_at) DO NOTHING""",
            [(wallet,SOURCE,SCOPE,stamp(t),v) for t,v in rows])

def acquire(store,client,wallet,start,end,estimate,*,max_ranges=1):
    from .durable_pages import adapter_pages,pending_query
    before=load(store,wallet,start,end)
    ranges=missing_ranges([t for t,v in before],start,end)
    from .hyperdash_client import PaidClient
    if isinstance(client,PaidClient):
        pending=store.db.execute("""SELECT initial_query FROM whale.enrichment_jobs j WHERE address=%s AND endpoint=\'equity_history\' AND NOT EXISTS (SELECT 1 FROM whale.enrichment_job_events e WHERE e.job_id=j.job_id AND e.event_key=\'terminal\') ORDER BY created_at""",(wallet,)).fetchall()
        pinned=[(q["start_time"],q["end_time"]) for (q,) in pending if start<=q["start_time"]<=q["end_time"]<end]
        if pinned:ranges=pinned
    calls=0
    for a,b in ranges[:max_ranges]:
        pages=adapter_pages(store,client,"equity_history",wallet,"equity_history",{"start":a,"end":b},{"start_time":a,"end_time":b,"limit":2500},
                           estimate=estimate,ttl_seconds=7*DAY//1000)
        # Each validated page persists before advancing. Cache retains raw pages.
        for payload in pages:
            rows=parse_page(payload,a,b)
            save(store,wallet,rows)
            calls+=1
    after=load(store,wallet,start,end)
    remaining=missing_ranges([t for t,v in after],start,end)
    return dict(wallet=wallet,previous_samples=len(before),samples=len(after),new_samples=len(after)-len(before),
                pages_processed=calls,http_requests=client.requests,remaining_ranges=remaining,
                complete=not remaining,positive_samples=sum(v is not None and v>0 for _,v in after),
                halted=client.halted,scope=SCOPE,source=SOURCE)
