"""Postgres-only snapshot worker. Paid ranking refresh is opt-in."""
import argparse
import json
import os
import time
from pathlib import Path
from .neon_store import NeonStore
from .hyperdash_ranking import fetch, normalize
from .core import collect
from .order_prefilter import acquire as screen
from .market_data import sync
from .evaluation import evaluate
from .persist_results import persist_results
from .resilience import retry, policy
import sys

def config(name):
    return json.loads(Path("config",name+".json").read_text(encoding="utf-8"))

def ensure_ranking(s,a):
    db=s.db
    recent=db.execute("SELECT id FROM whale.screening_runs WHERE status='completed' AND criteria->>'group'='copytraders' AND created_at>=now()-interval '30 days' ORDER BY id DESC LIMIT 1").fetchone()
    if not recent:
        if a.ranking_file:
            rows=normalize(json.loads(a.ranking_file.read_text(encoding="utf-8-sig")))
        else:
            cached=db.execute("SELECT response FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='copytraders' AND status='success' AND requested_at>=now()-interval '30 days' AND response IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
            if cached:
                rows=normalize(cached[0])
            else:
                if not a.approve_ranking or not a.estimated_credits or a.estimated_credits<1:
                    raise RuntimeError("Ranking missing: supply file or explicit approval and estimated credits")
                policy=db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
                used=db.execute("SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0) FROM whale.api_requests WHERE provider='hyperdash' AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')").fetchone()[0]
                if not policy or not policy[0] or used+a.estimated_credits>policy[1]:
                    raise RuntimeError("Paid request blocked by database policy")
                if db.execute("SELECT EXISTS(SELECT 1 FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='copytraders' AND status='planned' AND approved_at IS NOT NULL)").fetchone()[0]:
                    raise RuntimeError("Unresolved paid request; reconcile before retry")
                request_id=db.execute("INSERT INTO whale.api_requests(provider,endpoint,request_hash,status,approved_at,credits_estimated) VALUES ('hyperdash','copytraders','copytraders:100','planned',now(),%s) RETURNING id",(a.estimated_credits,)).fetchone()[0]
                try:
                    rows=fetch(True, lambda credits: db.execute("UPDATE whale.api_requests SET credits_actual=%s WHERE id=%s",(credits,request_id)), max_credits=a.estimated_credits)
                    db.execute("UPDATE whale.api_requests SET status='success',response=%s WHERE id=%s",(s.json(rows),request_id))
                except Exception:
                    db.execute("UPDATE whale.api_requests SET status='error' WHERE id=%s",(request_id,))
                    raise
        db.execute("SELECT whale.publish_top100(%s)",(s.json(rows),))

def prefilter_config(args):
    cfg=config("prefilter")
    if not cfg["enabled"]: return cfg
    for d in (7,30,60,90):
        value=getattr(args,f"max_orders_{d}d",None)
        if value is not None: cfg["windows"][str(d)]["max_orders"]=value
    if args.min_orders_90d is not None: cfg["windows"]["90"]["min_orders"]=args.min_orders_90d
    if any(cfg["windows"][str(d)]["max_orders"]<1 for d in (7,30,60,90)) or not 0<=cfg["windows"]["90"]["min_orders"]<=cfg["windows"]["90"]["max_orders"]:
        raise ValueError("Invalid order thresholds")
    return cfg

def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--allow-network",action="store_true")
    p.add_argument("--approve-ranking",action="store_true")
    p.add_argument("--ranking-file",type=Path)
    p.add_argument("--pilot",action="store_true")
    p.add_argument("--strict-prefilter",action="store_true",help="Require compatible prefilter even for protected Top100 wallets")
    p.add_argument("--estimated-credits",type=int)
    for d in (7,30,60,90):
        p.add_argument(f"--max-orders-{d}d",type=int)
    p.add_argument("--min-orders-90d",type=int)
    a=p.parse_args(argv)
    try: prefilter=prefilter_config(a)
    except ValueError as exc: p.error(str(exc))
    if not a.allow_network:
        p.error("Explicit --allow-network required for acquisition")
    if a.strict_prefilter:
        if a.pilot or not prefilter["enabled"]:p.error("Strict full universe requires enabled prefilter and no pilot")
        prefilter["protected_wallets_exempt"]=False
    cfg=config("screening")
    recovery=policy(cfg.get("database_resilience"))
    end=int(time.time()//3600*3600000)
    # Paid ranking operations are not automatically replayed on uncertain outcomes.
    return retry(lambda: run_attempt(a,prefilter,cfg,end,recovery),recovery,allow=not a.approve_ranking)

def run_attempt(a,prefilter,cfg,end,recovery):
    s=NeonStore(network=cfg.get("network"),resilience=recovery)
    run=None
    locked=False
    try:
        db=s.db
        if not db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:
            raise RuntimeError("Another snapshot worker is active")
        locked=True
        if not db.execute("SELECT EXISTS(SELECT 1 FROM whale.schema_migrations WHERE version='010_outcome_settlements')").fetchone()[0]:
            raise RuntimeError("Migration 010 required")
        analytics=NeonStore(os.environ["WHALE_ANALYTICS_DATABASE_URL"],resilience=recovery)
        try:
            if analytics.db.execute("SELECT current_user").fetchone()[0]!="whale_analytics":
                raise RuntimeError("Incorrect analytics role")
        finally:
            analytics.close()
        if db.execute("SELECT current_user").fetchone()[0]!="whale_importer":
            raise RuntimeError("Incorrect importer role")
        # The session lock proves no other compliant worker is active.
        db.execute("""UPDATE whale.pipeline_runs SET status='failed',finished_at=now(),details=coalesce(details,'{}'::jsonb)||jsonb_build_object('failure_reason','abandoned_session') WHERE status='running' AND mode IN ('pilot','snapshot')""")
        run=db.execute("INSERT INTO whale.pipeline_runs(mode) VALUES (%s) RETURNING id",("pilot" if a.pilot else "snapshot",)).fetchone()[0]
        ensure_ranking(s,a)
        targets=[r[0] for r in db.execute("""
            SELECT a.address FROM whale.active_wallets a
            LEFT JOIN whale.screening_candidates c ON c.address=a.address
              AND c.run_id=(SELECT max(id) FROM whale.screening_runs
                            WHERE status='completed' AND criteria->>'group'='copytraders')
            ORDER BY a.protected DESC NULLS LAST,c.rank ASC NULLS LAST,a.address
        """)]
        if getattr(a,"strict_prefilter",False):
            targets=[r[0] for r in db.execute("""SELECT address FROM whale.screening_candidates WHERE run_id=(SELECT max(id) FROM whale.screening_runs WHERE status=\'completed\' AND criteria->>\'group\'=\'copytraders\') ORDER BY rank,address""")]
            if len(targets)!=100 or len(set(targets))!=100:raise RuntimeError("Strict enrichment requires exactly 100 unique ranking wallets")
        if a.pilot:
            protected_count=db.execute("SELECT count(*) FROM whale.active_wallets WHERE protected").fetchone()[0]
            targets=targets[:max(10,protected_count)]
        if len(targets)<(10 if a.pilot else 100):
            raise RuntimeError("Incomplete target universe")
        protected={r[0] for r in db.execute("SELECT address FROM whale.active_wallets WHERE protected")}
        accepted=[]; decisions={}
        def progress(i):
            db.execute("UPDATE whale.pipeline_runs SET details=%s WHERE id=%s",(s.json({"wallets_processed":i,"wallet_count":len(targets),"window_end_ms":end,"validated":False,"prefilter_config":prefilter,"prefilter":decisions}),run))
        for i,w in enumerate(targets,1):
            previous=s.get("wallet_meta:"+w)
            prepared=None
            if prefilter["enabled"] and not (prefilter["protected_wallets_exempt"] and w in protected):
                prepared=screen(s,w,end,prefilter,previous)
                decisions[w]={k:v for k,v in prepared.items() if k!="fills"}
                progress(i-1)
                if prepared["status"]!="COMPATIBLE":
                    print(f"{i}/{len(targets)} {w} {prepared['status']} {prepared['reason']}",flush=True)
                    progress(i)
                    continue
            else:
                decisions[w]={"status":"PROTECTED" if w in protected else "DISABLED"}
            if not previous or previous["end"]!=end or not previous.get("fill_audit",{}).get("sweep_finished"):
                collect(s,w,cfg["days"],True,overlap_hours=cfg.get("overlap_hours",24),end_ms=end,prepared=prepared)
            accepted.append(w)
            current=s.get("wallet_meta:"+w)
            if not current or current["end"]!=end:
                raise RuntimeError("Missing or inconsistent collection window")
            progress(i)
            print(f"{i}/{len(targets)} {w}",flush=True)
        if not accepted:
            db.execute("UPDATE whale.pipeline_runs SET status='completed',finished_at=now(),details=%s WHERE id=%s",(s.json({"validated":False,"wallet_count":len(targets),"accepted_count":0,"window_end_ms":end,"prefilter_config":prefilter,"prefilter":decisions,"strict_prefilter":getattr(a,"strict_prefilter",False),"pilot":a.pilot}),run))
            print("No eligible wallets",run)
            return
        market=sync(s,120,True,now=end)
        if market["missing"]:
            raise RuntimeError("Incomplete BTC candle data")
        report=evaluate(s,config("evaluation"),"copytrade",config("classification"),accepted)
        if len(report["wallets"])!=len(accepted) or any(r["status"]=="NO_DATA" for r in report["wallets"]):
            raise RuntimeError("Incomplete evaluation")
        db.execute("SELECT 1").fetchone()
        persist_results(report,resilience=recovery)
        db.execute("UPDATE whale.pipeline_runs SET status='completed',finished_at=now(),details=%s WHERE id=%s",(s.json({"validated":False,"wallet_count":len(targets),"accepted_count":len(accepted),"window_end_ms":end,"prefilter_config":prefilter,"prefilter":decisions,"strict_prefilter":getattr(a,"strict_prefilter",False),"pilot":a.pilot,"note":"Coverage not certified; purge prohibited"}),run))
        print("Snapshot evaluation saved",run)
    except BaseException as exc:
        if run is not None and locked:
            try:
                s.db.execute("UPDATE whale.pipeline_runs SET status='failed',finished_at=now(),details=coalesce(details,'{}'::jsonb)||jsonb_build_object('failure_reason',%s::text) WHERE id=%s AND status='running'",(type(exc).__name__,run))
            except Exception:
                try:
                    s.close()
                    recovery_store=NeonStore(network=cfg.get("network"),resilience=recovery)
                    try:
                        if recovery_store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:
                            recovery_store.db.execute("UPDATE whale.pipeline_runs SET status='failed',finished_at=now(),details=coalesce(details,'{}'::jsonb)||jsonb_build_object('failure_reason',%s::text) WHERE id=%s AND status='running'",(type(exc).__name__,run))
                    finally: recovery_store.close()
                except Exception:
                    print("Failure status could not be recorded; next locked attempt will reconcile it",file=sys.stderr)
        raise
    finally:
        s.close()

if __name__=="__main__":
    main()
