"""Single-wallet closed-trade pilot; default is offline comparison."""
import argparse
import json
from .neon_store import NeonStore
from .hyperdash_equity import MARIA,DAY
from .hyperdash_client import PaidClient
from .hyperdash_trades import checkpoint,next_range,acquire,load,compare
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--execute",action="store_true")
    p.add_argument("--estimated-credits",type=int)
    p.add_argument("--max-requests",type=int,default=1)
    a=p.parse_args(argv)
    if not 1<=a.max_requests<=5: p.error("Pilot max requests must be 1..5")
    if a.execute and not (a.estimated_credits and a.estimated_credits>0): p.error("Positive per-page cap required")
    s=NeonStore()
    try:
        if not s.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]: raise RuntimeError("Snapshot active")
        row=s.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
        if not row or row[0]!="María": raise RuntimeError("Pilot wallet not verified")
        raw=s.get("wallet:"+MARIA)
        if not raw: raise RuntimeError("Missing local snapshot")
        end=raw["end"]; start=end-90*DAY
        target=next_range(checkpoint(s,MARIA),start,end)
        result={"wallet":MARIA,"alias":row[0],"range":target,"max_requests":a.max_requests,"executed":False}
        if a.execute:
            if not s.db.execute("SELECT has_table_privilege(current_user,'whale.trades','INSERT')").fetchone()[0]:
                raise RuntimeError("Migration/grant required before any paid request")
            client=PaidClient(s,approved=True,max_requests=a.max_requests,max_pages=a.max_requests)
            result["acquisition"]=acquire(s,client,MARIA,start,end,a.estimated_credits)
            result["executed"]=True
        result["comparison"]=compare(raw,load(s,MARIA,start,end),start,end)
        result["coverage"]=checkpoint(s,MARIA)
        print(json.dumps(result,indent=2,default=str))
    finally: s.close()
if __name__=="__main__": main()
