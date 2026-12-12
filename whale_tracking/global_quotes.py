"""Quote-only catalog probe. Never calls a data endpoint or writes to Neon."""
import argparse,json,re
from datetime import datetime,timezone
from urllib.parse import urlencode
from urllib.error import HTTPError,URLError
from .hyperdash_client import BASE,transport,BudgetError,accepted_price_version,request_spec,ROUTES
from .neon_store import NeonStore
from .universe_plan import inventory,build
from pathlib import Path
from .hyperdash_equity import DAY,MARIA
# Candidate templates, not verified until quote returns matching route.
SPECS=[
 ("official_cts","/v1/accounts/{address}/copy-score",{},10),
 ("completed_trades","/v1/accounts/{address}/trades",{"limit":12},9),
 ("pnl90d","/v1/accounts/{address}/pnl90d",{},8),
 ("pnl_calendar","/v1/accounts/{address}/pnl-calendar",{"limit":8},8),
 ("open_orders","/v1/accounts/{address}/open-orders",{"all_dexes":"true"},7),
 ("risk","/v1/accounts/{address}/risk",{},7),
 ("order_history","/v1/accounts/{address}/orders",{},5),
 ("l1_updateLeverage","/v1/accounts/{address}/actions",{"limit":10,"action_type":"updateLeverage"},5),
 ("l1_updateIsolatedMargin","/v1/accounts/{address}/actions",{"limit":10,"action_type":"updateIsolatedMargin"},4),
 ("account_portfolio","/v1/accounts/{address}/portfolio",{"all_dexes":"true"},6),
 ("market_catalog","/v1/markets/catalog",{},3),
 ("equity_history","/v1/accounts/{address}/account-value",{"limit":24},2),
]
def specifications(end):
    out=[]
    for ep,path,params,weight in SPECS:
        params=dict(params)
        if ep in ("completed_trades","l1_updateLeverage","l1_updateIsolatedMargin"):
            params.update(start_time=end-7*DAY,end_time=end-1)
        if ep=="equity_history":params.update(start_time=end-2*DAY,end_time=end-DAY-1)
        if ep=="pnl_calendar":
            day=lambda ms:datetime.fromtimestamp(ms/1000,timezone.utc).date().isoformat()
            params.update({"from":day(end-8*DAY),"to":day(end-DAY)})
        out.append(dict(endpoint=ep,route="GET "+path,params=params,weight=weight))
    return out
def probe(spec,fetch=transport):
    route=spec["route"];params=spec["params"]
    if not re.fullmatch(r"GET /v1/[a-zA-Z0-9_/{}/-]+",route) or any(k in ("route","path","method") for k in params):raise ValueError("Invalid catalog probe")
    target=BASE+"/v1/quote?"+urlencode({"route":route,**params})
    try:
        raw=fetch(target,max_credits=0)
        if not isinstance(raw,dict):raise BudgetError("Invalid quote")
        q=raw.get("data",raw)
        if not isinstance(q,dict) or q.get("route")!=route or not accepted_price_version(route,q.get("price_version")):raise BudgetError("Route or price version mismatch")
        cost=q.get("max_credits")
        if isinstance(cost,str) and re.fullmatch(r"[0-9]+",cost):cost=int(cost)
        if type(cost) is not int or cost<0:raise BudgetError("Invalid quote cost")
        if "limit" in params and q.get("limit")!=params["limit"]:raise BudgetError("Quote limit mismatch")
        return dict(spec,status="QUOTED",max_credits=cost,quote=q)
    except HTTPError as e:
        return dict(spec,status="HTTP_ERROR",http_status=e.code,error_body=e.read(4096).decode("utf-8",errors="replace"),max_credits=None)
    except (URLError,ValueError,BudgetError,TimeoutError) as e:
        return dict(spec,status="UNVERIFIED",error=str(e),quote_response=raw if "raw" in locals() else None,max_credits=None)
def classify_receipt(spec,ledger):
    ep=spec["endpoint"]
    route={"risk":"discipline_risk","l1_updateLeverage":"l1_actions","l1_updateIsolatedMargin":"l1_actions"}.get(ep,ep)
    if route not in ROUTES:return None
    _,digest=request_spec(route,None if ep=="market_catalog" else MARIA,spec["params"])
    matches=[r for r in ledger if r.get("endpoint")==route and r.get("hash")==digest]
    if not matches:return None
    if len(matches)==1 and matches[0].get("status")=="success" and matches[0].get("actual") is not None and matches[0].get("estimate") is not None and 0<=matches[0]["actual"]<=matches[0]["estimate"]:
        return "RECEIPT_EXISTS_REPLAY_ONLY"
    return "RECONCILIATION_REQUIRED"

def optimize(quotes,budget):
    if type(budget) is not int or budget<0:raise ValueError("Invalid budget")
    # Maximize explicitly assigned validation value, break ties by lower cost.
    states={0:(0,())}
    for i,q in enumerate(quotes):
        c=q.get("max_credits")
        if q.get("status")!="QUOTED" or type(c) is not int or c<0:continue
        for spent,(score,ids) in list(states.items()):
            n=spent+c
            if n<=budget and (n not in states or score+q["weight"]>states[n][0]):
                states[n]=(score+q["weight"],ids+(i,))
    spent,(score,ids)=max(states.items(),key=lambda x:(x[1][0],-x[0]))
    return dict(selected=[quotes[i]["endpoint"] for i in ids],max_credits=spent,remaining=budget-spent,utility=score,authorized=False)
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--quote",action="store_true",help="Only free quote endpoint, never data")
    p.add_argument("--budget",type=int)
    a=p.parse_args(argv)
    s=NeonStore()
    try:
        with s.db.transaction():
            s.db.execute("SET TRANSACTION READ ONLY")
            inv=inventory(s)
        cfg=json.loads(Path("config/hyperdash_enrichment.json").read_text(encoding="utf-8"))
        plan=build(inv,cfg,cfg["max_requests_per_run"])
        budget=int(plan["remaining_budget"])
        if a.budget is not None:
            if a.budget<0:p.error("Budget must be nonnegative")
            budget=min(budget,a.budget)
        specs=specifications(inv["end_ms"])
        rows=[]
        calls=0
        for x in specs:
            status=classify_receipt(x,inv.get("ledger",[]))
            if status:rows.append(dict(x,status=status,max_credits=0));continue
            rows.append(probe(x) if a.quote else dict(x,status="NOT_QUOTED",max_credits=None))
            calls+=int(a.quote)
        result=dict(wallet=MARIA,snapshot_id=inv["snapshot_id"],remaining_budget=budget,quotes=rows,
            optimization=optimize(rows,budget),quote_requests=calls,data_requests=0,
            authorized_requests=0,universe_candidates=plan["total_candidates"],unresolved_ledger=plan["unresolved_ledger"],
            note="Existing receipts excluded from paid optimization, not proof of normalized coverage. Catalog quote acceptance is not response schema verification. One page only; no acquisitions authorized.")
        print(json.dumps(result,indent=2))
    finally:s.close()
if __name__=="__main__":main()
