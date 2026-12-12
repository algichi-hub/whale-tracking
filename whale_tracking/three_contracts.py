"""Pinned second-round validation. No automatic continuation, refresh or retry."""
import argparse,json
from .neon_store import NeonStore,stamp
from .hyperdash_equity import MARIA
from .hyperdash_client import PaidClient,request_spec,BudgetError,Incomplete
from .four_contracts import receipt,shape,START,END
from . import hyperdash_leverage as lev
CAP=120
RESERVE=262
SPECS={
 "l1_updateLeverage":("l1_actions",{"action_type":"updateLeverage","start_time":START,"end_time":END,"limit":10},20,10),
 "l1_updateIsolatedMargin":("l1_actions",{"action_type":"updateIsolatedMargin","start_time":START,"end_time":END,"limit":10},20,10),
 "account_portfolio":("account_portfolio",{"all_dexes":"true"},80,1000),
}
def persist(store,name,payload,write):
    if name=="account_portfolio":
        rows=lev.parse_positions(payload,MARIA)
        with store.db.transaction():
            for r in rows:
                old=store.db.execute("""SELECT signed_size,margin_mode,leverage,margin_usd,notional_usd FROM whale.position_leverage_observations
                    WHERE address=%s AND source=%s AND observed_at=%s AND market=%s""",(MARIA,r["source"],stamp(r["time"]),r["coin"])).fetchone()
                expected=(r["size"],r["mode"],r["leverage"],r["margin_usd"],r["notional"])
                if old is not None and tuple(old)!=expected:raise ValueError("Conflicting position observation")
            if write:lev.save_positions(store,MARIA,rows)
        return dict(positions=len(rows),observations=rows,distribution=lev.distribution(rows),coverage_verified=False)
    kind=name.removeprefix("l1_")
    rows=lev.parse_actions(payload,START,END,kind)
    with store.db.transaction(),store.db.cursor() as cur:
        known=dict(store.db.execute("""SELECT event_id,raw FROM whale.leverage_actions WHERE address=%s AND source='hyperdash' AND event_id=ANY(%s)""",(MARIA,[r["id"] for r in rows])).fetchall())
        if any(r["id"] in known and known[r["id"]]!=r["raw"] for r in rows):raise ValueError("Conflicting action identity")
        if write:
            cur.executemany("""INSERT INTO whale.leverage_actions(address,source,event_id,observed_at,action_type,market,asset_id,margin_mode,leverage,margin_delta_raw,accepted,raw)
              VALUES (%s,'hyperdash',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
              [(MARIA,r["id"],stamp(r["time"]),r["kind"],r["market"],r["asset"],r["mode"],r["leverage"],r["delta"],r["accepted"],store.json(r["raw"])) for r in rows])
    return dict(rows=len(rows),new_rows=sum(r["id"] not in known for r in rows) if write else 0,accepted=sum(r["accepted"] is True for r in rows),coverage_verified=False)
def run(store,selected,execute=False):
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise RuntimeError("Snapshot active")
    alias=store.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
    if not alias or alias[0]!="María":raise RuntimeError("Pilot wallet not verified")
    if len(set(selected))!=len(selected) or any(n not in SPECS for n in selected):raise ValueError("Invalid selection")
    policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
    used=store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0) FROM whale.api_requests WHERE provider='hyperdash' AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0]
    available=max(0,min(382,int(policy[1] or 0)-int(used))) if policy else 0
    receipts={};spent=0
    for name,(route,params,cap,limit) in SPECS.items():
        _,h=request_spec(route,MARIA,params)
        prior=receipt(store,route,h)
        if prior and (prior[3]>cap or prior[4]>cap):raise BudgetError("Receipt exceeds ceiling")
        receipts[name]=(h,prior)
        if prior:spent+=prior[3]
    needed=sum(SPECS[n][2] for n in selected if receipts[n][1] is None)
    if execute and needed and (not policy or not policy[0] or needed>max(0,available-RESERVE) or spent+needed>CAP):raise BudgetError("Round cap or reserved balance would be exceeded")
    results=[]
    for name in selected:
        route,params,cap,limit=SPECS[name]
        h,prior=receipts[name]
        result=dict(endpoint=name,params=params,request_hash=h,ceiling=cap,network_calls=0)
        if prior is None and not execute:
            results.append(dict(result,mode="plan"));continue
        if prior is None:
            client=PaidClient(store,approved=True,max_requests=1,max_pages=1)
            client.page(route,MARIA,params,estimate=cap)
            if client.halted:raise BudgetError("Ambiguous charge; receipt retained")
            prior=receipt(store,route,h)
            if prior is None:raise BudgetError("Missing receipt")
            result.update(mode="acquisition",network_calls=client.requests)
        else:result["mode"]="durable_replay"
        if prior[3]>cap or prior[4]>cap:raise BudgetError("Receipt exceeds ceiling")
        result.update(ledger_id=prior[0],credits_actual=prior[3],credits_reserved=prior[4],ledger_status=prior[1])
        try:
            rows=shape(prior[2],limit)
            if isinstance(prior[2],dict) and prior[2].get("has_more"):raise Incomplete("Nonterminal receipt")
            result.update(rows_received=len(rows),details=persist(store,name,prior[2],execute),status="PARSED")
        except (ValueError,TypeError,KeyError,AttributeError,Incomplete) as exc:
            result.update(status="RAW_RETAINED_SCHEMA_PENDING",error=str(exc),payload_preview=str(prior[2])[:4000])
        results.append(result)
    return dict(round_cap=CAP,reserve=RESERVE,remaining_before=available,planned_new_max=needed,results=results,scope_approved=False)
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    p.add_argument("--dataset",choices=tuple(SPECS)+("all",),default="all")
    a=p.parse_args(argv)
    s=NeonStore()
    try:print(json.dumps(run(s,list(SPECS) if a.dataset=="all" else [a.dataset],a.execute),indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
