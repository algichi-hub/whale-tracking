"""Maria-only daily PnL pilot; no paid calls unless explicitly authorized."""
import argparse
import json
from datetime import datetime,timezone,timedelta
from .neon_store import NeonStore
from .hyperdash_equity import MARIA
from .hyperdash_client import PaidClient
from .hyperdash_pnl import CALENDAR,PERP,load,missing,acquire,evaluate_window,summary
from .portfolio_history import portfolio_window
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    p.add_argument("--estimated-credits",type=int)
    p.add_argument("--max-requests",type=int,default=1)
    args=p.parse_args(argv)
    if not 1<=args.max_requests<=5: p.error("Pilot cap must be 1..5")
    if args.execute and not (args.estimated_credits and args.estimated_credits>0): p.error("Explicit credit cap required")
    s=NeonStore()
    try:
        if not s.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]: raise RuntimeError("Snapshot active")
        row=s.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
        if not row or row[0]!="María": raise RuntimeError("Pilot wallet not verified")
        raw=s.get("wallet:"+MARIA)
        if not raw: raise RuntimeError("Missing snapshot")
        end=datetime.fromtimestamp(raw["end"]/1000,timezone.utc).date()-timedelta(days=1)
        start=end-timedelta(days=89); baseline=start-timedelta(days=1)
        old,audit=portfolio_window(raw)
        policy=s.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
        result=dict(wallet=MARIA,alias=row[0],start=start,end=end,prior_equity_day=baseline,
            executed=False,max_requests=args.max_requests,baseline=old,baseline_audit=audit,
            paid_enabled=bool(policy and policy[0]),monthly_cap=policy[1] if policy else None)
        if args.execute:
            if not s.db.execute("SELECT has_table_privilege(current_user,'whale.daily_metrics','INSERT')").fetchone()[0]:
                raise RuntimeError("Daily metrics grant required")
            client=PaidClient(s,approved=True,max_requests=args.max_requests,max_pages=args.max_requests)
            result["acquisition"]=acquire(s,client,MARIA,CALENDAR,baseline,end,args.estimated_credits)
            result["executed"]=True
        calendar=load(s,MARIA,CALENDAR,baseline,end)
        perp=load(s,MARIA,PERP,start,end)
        result["calendar_days"]=len(calendar)
        result["missing_calendar_days"]=len(missing(calendar,baseline,end))
        result["experimental_90d"]=evaluate_window(calendar,start,end)
        result["experimental_30d"]=evaluate_window(calendar,end-timedelta(days=29),end)
        result["perp_pnl_90d"]=summary(perp,start,end)
        result["scope_approval_required"]=True
        print(json.dumps(result,indent=2,default=str))
    finally: s.close()
if __name__=="__main__": main()
