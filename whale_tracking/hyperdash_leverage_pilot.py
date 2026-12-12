"""Read-only Maria leverage pilot; explicit execution is required for premium calls."""
import argparse,json
from .neon_store import NeonStore
from .hyperdash_equity import MARIA,DAY
from .hyperdash_client import PaidClient,Incomplete
from .hyperdash_leverage import EARLIEST,TYPES,range_for,acquire_actions,parse_positions,save_positions,load_positions,distribution,merge_margins
from .sizing_metrics import sizing
from pathlib import Path
import time
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    p.add_argument("--estimated-credits",type=int)
    p.add_argument("--max-requests",type=int,default=1)
    p.add_argument("--dataset",choices=(*TYPES,"portfolio"),default="updateLeverage")
    a=p.parse_args(argv)
    if not 1<=a.max_requests<=5: p.error("Pilot limit 1..5")
    if a.execute and not (a.estimated_credits and a.estimated_credits>0): p.error("Explicit credit cap required")
    s=NeonStore()
    try:
        if not s.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]: raise RuntimeError("Snapshot active")
        row=s.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
        if not row or row[0]!="María": raise RuntimeError("Pilot wallet not verified")
        raw=s.get("wallet:"+MARIA)
        if not raw: raise RuntimeError("Missing local snapshot")
        end=raw["end"]; start=end-90*DAY
        policy=s.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
        result=dict(wallet=MARIA,alias=row[0],dataset=a.dataset,start_ms=start,end_ms=end,provider_history_start_ms=EARLIEST,
            executed=False,max_requests=a.max_requests,paid_enabled=bool(policy and policy[0]),monthly_cap=policy[1] if policy else None)
        if a.execute:
            if not s.db.execute("SELECT has_table_privilege(current_user,'whale.leverage_actions','INSERT') AND has_table_privilege(current_user,'whale.position_leverage_observations','INSERT')").fetchone()[0]: raise RuntimeError("Leverage schema or grants required")
            c=PaidClient(s,approved=True,max_requests=a.max_requests,max_pages=a.max_requests)
            if a.dataset=="portfolio":
                # Live snapshot only; never backdate it to the historical evaluation window.
                for payload in c.pages("account_portfolio",MARIA,{"all_dexes":"true"},estimate=a.estimated_credits,ttl_seconds=60):
                    rows=parse_positions(payload)
                    if any(r["time"]>int(time.time()*1000)+60000 for r in rows): raise ValueError("Future observation")
                    save_positions(s,MARIA,rows)
                result["http_requests"]=c.requests
            else: result["acquisition"]=acquire_actions(s,c,MARIA,start,end,a.dataset,a.estimated_credits)
            result["executed"]=True
        positions=load_positions(s,MARIA,start,end)
        result["position_distribution"]=distribution(positions)
        result["current_local_state"]=[dict(coin=x["position"].get("coin"),leverage=x["position"].get("leverage"),margin_usd=x["position"].get("marginUsed")) for x in raw.get("state",{}).get("assetPositions",[])]
        result["local_margin_samples"]=len(raw.get("historical_position_margins",[]))
        result["premium_margin_samples"]=sum(r["margin_usd"] is not None for r in positions)
        result["actions"]=[dict(kind=k,accepted=ok,count=n) for k,ok,n in s.db.execute("SELECT action_type,accepted,count(*) FROM whale.leverage_actions WHERE address=%s AND observed_at BETWEEN %s AND %s GROUP BY action_type,accepted",(MARIA,__import__("whale_tracking.neon_store",fromlist=["stamp"]).stamp(start),__import__("whale_tracking.neon_store",fromlist=["stamp"]).stamp(end)))]
        cfg=json.loads(Path("config/evaluation.json").read_text(encoding="utf-8"))
        base=sizing(raw,**cfg.get("sizing",{}))
        exp=sizing(dict(raw,historical_position_margins=merge_margins(raw.get("historical_position_margins",[]),positions)),**cfg.get("sizing",{}))
        result["rmp_comparison"]=[dict(days=x["window_days"],scope=x["scope"],baseline=x["RMP"],experimental=y["RMP"]) for x,y in zip(base,exp)]
        result["scope_approval_required"]=True
        print(json.dumps(result,indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
