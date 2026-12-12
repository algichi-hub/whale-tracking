"""Read-only Maria CTS pilot; optional local import only, no premium HTTP route assumed."""
import argparse,json,os
from pathlib import Path
from .neon_store import NeonStore,connect_verified
from .hyperdash_equity import MARIA
from .hyperdash_cts import parse,save,latest,compare
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--score-file",type=Path)
    p.add_argument("--import-score",action="store_true")
    a=p.parse_args(argv)
    if a.import_score and not a.score_file:p.error("Score file required")
    s=NeonStore()
    try:
        if not s.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise RuntimeError("Snapshot active")
        if not s.db.execute("SELECT to_regclass('whale.official_copy_scores') IS NOT NULL").fetchone()[0]:raise RuntimeError("Migration 013 required")
        dsn=os.environ.get("WHALE_ANALYTICS_DATABASE_URL") or os.environ.get("DATABASE_ANALYTICS_URL")
        if not dsn:raise RuntimeError("WHALE_ANALYTICS_DATABASE_URL is required")
        with connect_verified(dsn,autocommit=True) as analytics:
            if analytics.execute("SELECT current_user").fetchone()[0] not in ("whale_analytics","whale_reader"):
                raise RuntimeError("Expected analytics or reader role")
            row=analytics.execute("""SELECT w.alias,e.window_end_ms,e.model_version,e.result->'legacy'->'copy_trade_score'
            FROM whale.evaluation_results e JOIN whale.wallets w USING(wallet_id)
            WHERE w.address=%s AND e.window_days=90 AND e.scope='native' AND e.profile='copytrade'
            ORDER BY e.window_end_ms DESC,e.evaluated_at DESC LIMIT 1""",(MARIA,)).fetchone()
        if not row or row[0]!="María" or not row[3]:raise RuntimeError("Verified pilot wallet and published local CTS required")
        alias,end,version,local=row
        policy=s.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
        result=dict(wallet=MARIA,alias=alias,snapshot_end_ms=end,model_version=version,network_calls=0,
            paid_enabled=bool(policy and policy[0]),monthly_cap=policy[1] if policy else None,imported=False,
            acquisition="Blocked pending verified HTTP contract")
        official=latest(s,MARIA)
        if a.score_file:
            candidate=parse(json.loads(a.score_file.read_text(encoding="utf-8")),MARIA)
            if a.import_score:
                if candidate is not None and candidate["raw"].get("address",candidate["raw"].get("wallet")) is None:raise ValueError("Offline import requires explicit wallet identity")
                result["imported"]=save(s,candidate)
            result["file_comparison"]=compare(local,candidate,end)
        result["comparison"]=compare(local,official,end)
        result["official"]=official
        result["local"]=local
        print(json.dumps(result,indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
