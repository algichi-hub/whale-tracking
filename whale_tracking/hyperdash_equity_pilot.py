"""Explicit, single-wallet premium equity pilot. Default is read-only planning."""
import argparse
import json
from pathlib import Path
from .neon_store import NeonStore
from .hyperdash_client import PaidClient
from .hyperdash_equity import MARIA,HOUR,DAY,load,missing_ranges,acquire
from .sizing_metrics import sizing

def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    p.add_argument("--estimated-credits",type=int)
    p.add_argument("--max-requests",type=int,default=1)
    args=p.parse_args(argv)
    if args.max_requests<1 or args.max_requests>5: p.error("Pilot request cap must be 1..5")
    if args.execute and (args.estimated_credits is None or args.estimated_credits<1):
        p.error("Execution requires a positive per-page credit estimate")
    cfg=json.loads(Path("config/evaluation.json").read_text(encoding="utf-8"))
    store=NeonStore()
    try:
        # Same lock as the ordinary snapshot. No parallel writer or concurrent ranking refresh.
        if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:
            raise RuntimeError("Another snapshot worker is active")
        row=store.db.execute("""SELECT w.alias,c.window_end_ms FROM whale.wallets w
            JOIN whale.wallet_collection c USING(address) WHERE w.address=%s""",(MARIA,)).fetchone()
        if not row or row[0]!="María": raise RuntimeError("Pilot wallet not verified")
        end=int(row[1])//HOUR*HOUR
        start=end-90*DAY
        before=load(store,MARIA,start,end)
        policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
        result=dict(wallet=MARIA,alias=row[0],start_ms=start,end_ms=end,existing_samples=len(before),
            missing_ranges=missing_ranges([t for t,v in before],start,end),
            max_requests=args.max_requests,estimate_per_page=args.estimated_credits,
            maximum_reserved_credits=args.max_requests*args.estimated_credits if args.estimated_credits else None,
            database_paid_enabled=bool(policy and policy[0]),monthly_cap=policy[1] if policy else None,
            executed=False)
        if args.execute:
            client=PaidClient(store,approved=True,max_requests=args.max_requests,max_pages=args.max_requests)
            result["acquisition"]=acquire(store,client,MARIA,start,end,args.estimated_credits)
            result["executed"]=True
        raw=store.get("wallet:"+MARIA)
        if raw:
            # Compare in memory only. Do not silently approve scope or rewrite published evaluations.
            legacy=sizing(dict(raw,hyperdash_equity_approved=False),**cfg.get("sizing",{}))
            candidate=sizing(dict(raw,hyperdash_equity_approved=True,hyperdash_equity=load(store,MARIA,start,end)),**cfg.get("sizing",{}))
            result["comparison"]=[dict(window_days=a["window_days"],scope=a["scope"],
                baseline=a,experimental=b) for a,b in zip(legacy,candidate)]
        result["scope_approval_required"]=True
        print(json.dumps(result,indent=2,default=str))
    finally: store.close()
if __name__=="__main__": main()
