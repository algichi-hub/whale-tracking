"""Pinned multipage ledger replay. New paid pages require a separately approved client.
The ledger is the durable journal; no TTL, checkpoint mutation or automatic retries.
"""
from .hyperdash_client import request_spec,BudgetError,Incomplete
from .four_contracts import receipt

def continuation(payload):
    if isinstance(payload,list):return None
    if not isinstance(payload,dict):raise Incomplete("Invalid page")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict):raise Incomplete("Invalid metadata")
    if meta.get("sample") or payload.get("truncated") or meta.get("truncated"):raise Incomplete("Sample or truncated page")
    nested=payload.get("data") if isinstance(payload.get("data"),dict) else {}
    cursors=[x for x in (payload.get("next_cursor"),meta.get("next_cursor"),nested.get("next_cursor")) if x is not None]
    if any(not isinstance(x,str) or not x for x in cursors) or len(set(cursors))>1:raise Incomplete("Invalid cursor")
    cursor=cursors[0] if cursors else None
    if (payload.get("has_more") or meta.get("has_more") or nested.get("has_more")) and not cursor:raise Incomplete("Continuation missing")
    if cursor and (payload.get("has_more") is False or meta.get("has_more") is False):raise Incomplete("Contradictory continuation")
    return cursor

def replay(store,endpoint,wallet,params,*,client=None,estimate=None,max_new=0,max_total=10000):
    """Yield (payload, receipt id); callers must persist idempotently before next().
    Replaying the same immutable initial query walks the same cursor chain.
    Cursor replaces time range; retain other filters. A missing page is never fetched by default.
    """
    if type(max_new) is not int or max_new<0 or type(max_total) is not int or max_total<1:raise ValueError("Invalid page bounds")
    initial=dict(params)
    if "cursor" in initial:raise ValueError("Initial range required")
    if endpoint not in ("equity_history","completed_trades","l1_actions","pnl_calendar","market_catalog"):raise ValueError("Unverified pagination contract")
    query=initial.copy();seen=set();new=0
    for _ in range(max_total):
        _,h=request_spec(endpoint,wallet,query)
        if h in seen:raise Incomplete("Repeated cursor")
        seen.add(h)
        row=receipt(store,endpoint,h)
        if row is None:
            if client is None or new>=max_new:raise Incomplete("Next page missing; resume with pinned initial query")
            if not client.approved or client.halted:raise BudgetError("New page not authorized")
            client.page(endpoint,wallet,query,estimate=estimate)
            new+=1
            if client.halted:raise BudgetError("Ambiguous page charge")
            row=receipt(store,endpoint,h)
            if row is None:raise BudgetError("Missing durable receipt")
        cursor=continuation(row[2])
        yield row[2],row[0]
        if cursor is None:return
        query={k:v for k,v in initial.items() if k not in ("start_time","end_time","from","to")}
        query["cursor"]=cursor
    raise Incomplete("Total page safety bound reached")

# Each job's identity includes the original target, not the recalculated missing range.
import json
from hashlib import sha256
from contextlib import contextmanager

def identity(endpoint,wallet,dataset,target):
    return sha256(json.dumps([endpoint,wallet,dataset,target],sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

@contextmanager
def job_lock(store,job_id):
    # A session lock spans reservations and HTTP; never hold an outer DB transaction during HTTP.
    key=int(job_id[:16],16)-(1<<63)
    store.db.execute("SELECT pg_advisory_lock(%s::bigint)",(key,))
    try:yield
    finally:store.db.execute("SELECT pg_advisory_unlock(%s::bigint)",(key,))

def open_job(store,endpoint,wallet,dataset,target,query,estimate,credit_cap):
    jid=identity(endpoint,wallet,dataset,target)
    if type(estimate) is not int or type(credit_cap) is not int or not 0<estimate<=credit_cap:
        raise BudgetError("Explicit job ceiling required")
    store.db.execute("""INSERT INTO whale.enrichment_jobs(job_id,endpoint,address,dataset,target,initial_query,credit_cap,page_ceiling)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (jid,endpoint,wallet,dataset,store.json(target),store.json(query),credit_cap,estimate))
    saved=store.db.execute("SELECT initial_query,credit_cap,page_ceiling FROM whale.enrichment_jobs WHERE job_id=%s",(jid,)).fetchone()
    if not saved:raise BudgetError("Missing job identity")
    if saved[1]!=credit_cap or saved[2]!=estimate:raise BudgetError("Cannot change a pinned job budget")
    return jid,saved[0]

def event(store,jid,key,rid,details):
    store.db.execute("""INSERT INTO whale.enrichment_job_events(job_id,event_key,ledger_id,details)
        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(jid,key,rid,store.json(details)))

def job_pages(store,client,endpoint,wallet,dataset,target,query,estimate,*,credit_cap=None):
    """Caller must consume to terminal and persist each yielded page before advancing.
    Existing ledger receipts count against the job's fixed lifetime ceiling.
    """
    cap=credit_cap if credit_cap is not None else estimate*client.max_pages
    jid=identity(endpoint,wallet,dataset,target)
    with job_lock(store,jid):
        jid,initial=open_job(store,endpoint,wallet,dataset,target,query,estimate,cap)
        query=dict(initial); seen=set(); spent=0; new=0
        for index in range(10000):
            _,h=request_spec(endpoint,wallet,query)
            if h in seen:raise Incomplete("Repeated cursor")
            seen.add(h)
            row=receipt(store,endpoint,h)
            if row is None:
                if new>=client.max_pages or not client.approved or client.halted:raise Incomplete("Page unavailable within current authorization")
                if spent+estimate>cap:raise BudgetError("Cumulative job ceiling")
                client.page(endpoint,wallet,query,estimate=estimate)
                new+=1
                if client.halted:raise BudgetError("Unreconciled charge")
                row=receipt(store,endpoint,h)
                if row is None:raise BudgetError("Missing receipt")
            if row[3]>estimate or row[4]>estimate:raise BudgetError("Receipt exceeds page ceiling")
            spent+=row[3]
            if spent>cap:raise BudgetError("Cumulative job ceiling")
            payload=row[2]
            cursor=continuation(payload)
            if isinstance(payload,dict):
                meta=payload.get("meta") or {}
                if wallet and meta.get("address") is not None and meta["address"].lower()!=wallet.lower():raise ValueError("Wrong page wallet")
            yield payload
            # Acknowledgment only after caller successfully persists page.
            event(store,jid,"page:"+h,row[0],{"index":index,"credits":row[3],"next_cursor":cursor})
            if cursor is None:
                event(store,jid,"terminal",row[0],{"pages":index+1,"credits":spent,"coverage_verified":False})
                return
            query={k:v for k,v in initial.items() if k not in ("start_time","end_time","from","to")}
            query["cursor"]=cursor
        raise Incomplete("Total page safety bound")

def adapter_pages(store,client,endpoint,wallet,dataset,target,query,estimate,ttl_seconds=86400):
    """Production PaidClient always takes durable path; injectable legacy test clients retain protocol."""
    from .hyperdash_client import PaidClient
    if isinstance(client,PaidClient):
        return job_pages(store,client,endpoint,wallet,dataset,target,query,estimate)
    return client.pages(endpoint,wallet,query,estimate=estimate,ttl_seconds=ttl_seconds)

def pending_query(store,client,endpoint,wallet,dataset,target):
    from .hyperdash_client import PaidClient
    if not isinstance(client,PaidClient):return None
    row=store.db.execute("SELECT initial_query FROM whale.enrichment_jobs WHERE job_id=%s",
        (identity(endpoint,wallet,dataset,target),)).fetchone()
    return row[0] if row else None
