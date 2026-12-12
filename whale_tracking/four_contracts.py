"""Four explicitly bounded one-page validation pilots. Never auto-page or retry."""
import argparse,json
from .neon_store import NeonStore
from .hyperdash_equity import MARIA
from .hyperdash_client import PaidClient,request_spec,BudgetError,Incomplete
from . import hyperdash_cts as cts,market_catalog as catalog,discipline,hyperdash_trades as trades
END=1797065999999
START=1796461200000
SPECS={
 "official_cts":("official_cts",MARIA,{},20,1),
 "market_catalog":("market_catalog",None,{},5,5000),
 "risk":("discipline_risk",MARIA,{},10,1000),
 "completed_trades":("completed_trades",MARIA,{"start_time":START,"end_time":END,"limit":12},93,12),
}
CAP=128
def receipt(store,route,digest):
    rows=store.db.execute("""SELECT id,status,response,credits_actual,credits_estimated
        FROM whale.api_requests WHERE provider='hyperdash' AND endpoint=%s AND request_hash=%s ORDER BY id""",(route,digest)).fetchall()
    if len(rows)>1:raise BudgetError("Multiple receipts for pilot identity; reconcile manually")
    if not rows:return None
    r=rows[0]
    if r[1]!="success" or r[2] is None or r[3] is None or r[4] is None or not 0<=r[3]<=r[4]:
        raise BudgetError("Unreconciled receipt; automatic resend forbidden")
    return r
def shape(payload,limit):
    if isinstance(payload,list):rows=payload;meta={}
    elif isinstance(payload,dict):
        meta=payload.get("meta") or {}
        if not isinstance(meta,dict):raise ValueError("Invalid metadata")
        rows=payload.get("data",payload.get("rows"))
        if isinstance(rows,dict):
            if rows.get("next_cursor") or rows.get("truncated"):raise Incomplete("Nested continuation; raw receipt retained")
            rows=rows.get("rows")
        if payload.get("next_cursor") or meta.get("next_cursor") or payload.get("truncated") or meta.get("truncated"):
            raise Incomplete("Nonterminal page; raw receipt retained, no automatic continuation")
    else:raise ValueError("Unknown envelope")
    if not isinstance(rows,list) or len(rows)>limit or any(not isinstance(r,dict) for r in rows):raise ValueError("Unexpected rows")
    return rows
def persist(store,name,payload,write):
    if name=="official_cts":
        row=cts.parse(payload,MARIA)
        return dict(available=row is not None,score=row["score"] if row else None,as_of=row["as_of"] if row else None,inserted=cts.save(store,row) if write else False)
    if name=="market_catalog":
        rows=catalog.parse(payload)
        if not rows:raise ValueError("Empty catalog")
        return dict(rows=len(rows),inserted=catalog.publish(store,rows) if write else False)
    if name=="risk":
        e=discipline.parse(payload,MARIA,"risk")
        result=discipline.risk(e)
        result["inserted"]=discipline.save(store,e) if write else False
        return result
    rows=trades.parse_page(payload,START,END)
    # Conflict check and writes share the transaction; no silent overwrite.
    with store.db.transaction():
        known=dict(store.db.execute("""SELECT trade_id,raw FROM whale.trades WHERE address=%s AND source='hyperdash' AND trade_id=ANY(%s)""",(MARIA,[r["trade_id"] for r in rows])).fetchall())
        if any(r["trade_id"] in known and known[r["trade_id"]]!=r["raw"] for r in rows):raise ValueError("Conflicting trade identity; receipt retained")
        if write:trades.save(store,MARIA,rows)
    return dict(rows=len(rows),new_rows=sum(r["trade_id"] not in known for r in rows) if write else 0,window_scanned="terminal_page_only",coverage_verified=False)
def run(store,selected,execute=False):
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise RuntimeError("Snapshot active")
    alias=store.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
    if not alias or alias[0]!="María":raise RuntimeError("Pilot wallet not verified")
    if len(set(selected))!=len(selected) or any(n not in SPECS for n in selected):raise ValueError("Invalid selection")
    policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
    used=store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0) FROM whale.api_requests WHERE provider='hyperdash' AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0]
    available=max(0,min(466,int(policy[1] or 0)-int(used))) if policy else 0
    # Reserve 338 credits of the authorized monthly ceiling. Never spend them in this round.
    allowance=max(0,available-338)
    receipts={};spent=0
    for name,(route,wallet,params,cap,limit) in SPECS.items():
        _,h=request_spec(route,wallet,params)
        prior=receipt(store,route,h)
        if prior and (prior[3]>cap or prior[4]>cap):raise BudgetError("Receipt exceeds pilot ceiling")
        receipts[name]=(h,prior)
        if prior:spent+=prior[3]
    needed=sum(SPECS[n][3] for n in selected if receipts[n][1] is None)
    if execute and needed and (not policy or not policy[0] or needed>allowance or spent+needed>CAP):raise BudgetError("Round cap or reserved monthly balance would be exceeded")
    results=[]
    for name in selected:
        route,wallet,params,cap,limit=SPECS[name]
        h,prior=receipts[name]
        result=dict(endpoint=name,request_hash=h,ceiling=cap,params=params,network_calls=0)
        if prior is None and not execute:
            results.append(dict(result,mode="plan"));continue
        if prior is None:
            client=PaidClient(store,approved=True,max_requests=1,max_pages=1)
            client.page(route,wallet,params,estimate=cap)
            if client.halted:raise BudgetError("Ambiguous charge; receipt retained")
            prior=receipt(store,route,h)
            if not prior:raise BudgetError("Missing durable receipt")
            result.update(mode="acquisition",network_calls=client.requests)
        else:result["mode"]="durable_replay"
        if prior[3]>cap or prior[4]>cap:raise BudgetError("Receipt exceeds pilot ceiling")
        result.update(ledger_id=prior[0],credits_actual=prior[3],credits_reserved=prior[4],ledger_status=prior[1])
        try:
            rows=shape(prior[2],limit)
            result.update(rows_received=len(rows),details=persist(store,name,prior[2],execute),status="PARSED")
        except (ValueError,TypeError,KeyError,AttributeError,Incomplete) as exc:
            result.update(status="RAW_RETAINED_SCHEMA_PENDING",error=str(exc),payload_preview=prior[2] if name=="official_cts" else str(prior[2])[:4000])
        results.append(result)
    return dict(round_cap=CAP,reserve=338,remaining_before=available,planned_new_max=needed,results=results,scope_approved=False)
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    p.add_argument("--dataset",choices=tuple(SPECS)+("all",),default="all")
    a=p.parse_args(argv)
    s=NeonStore()
    try:print(json.dumps(run(s,list(SPECS) if a.dataset=="all" else [a.dataset],a.execute),indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
