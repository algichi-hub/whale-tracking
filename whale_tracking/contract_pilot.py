"""Pinned, one-page paid contract pilot; replays durable ledger without HTTP."""
import argparse,json
from .neon_store import NeonStore
from .hyperdash_equity import MARIA,HOUR,DAY,load,save,parse_page,missing_ranges
from .hyperdash_client import PaidClient,request_spec,BudgetError,Incomplete
# Fixed cutoff from snapshot 7, deliberately never recomputed on retry.
END=1797066000000
START=END-DAY
PARAMS={"start_time":START,"end_time":END-1,"limit":24}
CEILING=34
def run(store,execute=False):
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise RuntimeError("Snapshot active")
    alias=store.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
    if not alias or alias[0]!="María":raise RuntimeError("Pilot wallet not verified")
    _,digest=request_spec("equity_history",MARIA,PARAMS)
    query="""SELECT status,response,credits_actual,credits_estimated,id FROM whale.api_requests
        WHERE provider='hyperdash' AND endpoint='equity_history' AND request_hash=%s ORDER BY id DESC LIMIT 1"""
    prior=store.db.execute(query,(digest,)).fetchone()
    before=load(store,MARIA,START,END-1)
    result=dict(alias=alias[0],wallet=MARIA,params=PARAMS,request_hash=digest,credit_ceiling=CEILING,network_calls=0,
        existing_samples=len(before),ledger_status=prior[0] if prior else None)
    if prior and (prior[0]!="success" or prior[1] is None or prior[2] is None or prior[3] is None or prior[2]>prior[3]):
        raise BudgetError("Prior request needs manual reconciliation; no retry")
    if prior:
        payload=prior[1];result["mode"]="durable_replay"
    elif execute:
        client=PaidClient(store,approved=True,max_requests=1,max_pages=1)
        payload=client.page("equity_history",MARIA,PARAMS,estimate=CEILING)
        result["network_calls"]=client.requests;result["mode"]="acquisition"
        if client.halted:raise BudgetError("Unreconciled charge; raw response retained")
        prior=store.db.execute(query,(digest,)).fetchone()
        if not prior or prior[0]!="success" or prior[2] is None or prior[3] is None or prior[2]>prior[3]:raise BudgetError("Ledger reconciliation failed")
    else:
        result.update(mode="plan",missing_ranges=missing_ranges([t for t,v in before],START,END))
        return result
    meta=payload.get("meta") or {} if isinstance(payload,dict) else {}
    if isinstance(payload,dict) and (payload.get("truncated") or meta.get("truncated") or payload.get("next_cursor") or meta.get("next_cursor")):
        raise Incomplete("Nonterminal equity page; raw response retained")
    rows=parse_page(payload,START,END-1)
    if len(rows)>24:raise ValueError("Unexpected row count")
    known=dict(before)
    if any(t in known and known[t]!=v for t,v in rows):raise ValueError("Conflicting historical observation; no overwrite")
    if execute:save(store,MARIA,rows)
    after=load(store,MARIA,START,END-1)
    missing=missing_ranges([t for t,v in after],START,END)
    result.update(ledger_status=prior[0],ledger_id=prior[4],credits_actual=prior[2],credits_reserved=prior[3],rows=len(rows),
        stored_samples=len(after),new_samples=len(after)-len(before),missing_ranges=missing,complete=not missing,
        preview=[{"time":t,"equity_usd":str(v)} for t,v in rows[:3]],scope_approved=False)
    return result
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    args=p.parse_args(argv)
    s=NeonStore()
    try:print(json.dumps(run(s,args.execute),indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
