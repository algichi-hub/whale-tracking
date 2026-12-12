"""Read-only premium shadow evaluation. Never publishes or authorizes metrics."""
import argparse,json,os
from pathlib import Path
from .neon_store import NeonStore,stamp,connect_verified
from .hyperdash_equity import load as equity_load,HOUR,DAY,missing_ranges
from .hyperdash_leverage import load_positions,merge_margins,distribution
from .sizing_metrics import sizing
from .hyperdash_cts import compare
from .hyperdash_trades import load as trade_load,compare as trade_compare
from .universe_plan import inventory,build

def shadow(raw,equity,positions,config):
    # Remove all approval flags from baseline; do not mutate caller's data.
    base=dict(raw,hyperdash_equity_approved=False,hyperdash_margin_approved=False,hyperdash_pnl_approved=False)
    end=base["end"]
    equity=[(t,v) for t,v in equity if t<=end]
    positions=[r for r in positions if base["start"]<=r["time"]<=end]
    candidate=dict(base,hyperdash_equity_approved=True,hyperdash_equity=equity,
        historical_position_margins=merge_margins(base.get("historical_position_margins",[]),positions))
    return dict(baseline=sizing(base,**config),experimental=sizing(candidate,**config),
        equity_samples=len(equity),position_samples=len(positions),leverage_distribution=distribution(positions),
        quality="EXPERIMENTAL",approved=False,coverage_verified=False,
        provenance={"RPP":"fill nominal / prior equity","ROP":"order nominal / prior equity","RMP":"observed margin / prior equity","CMR":"derived from ROP","POR":"derived from ROP",
        "equity":"Hyperdash prior <=2h; Hyperliquid fallback","margin":"local first, observed Hyperdash fallback; no future observations"})

def favorites_plan(inv,cfg):
    fav=[w for w in inv["wallets"] if w.get("favorite")]
    narrowed=dict(inv,wallets=fav)
    plan=build(narrowed,cfg,cfg["max_requests_per_run"])
    # Persisted page evidence is not interval completeness; do not refresh live receipts automatically.
    for item in plan["items"]:
        item["authorized"]=False
        if item.get("cache_available"):item["action"]="REPLAY_FIRST"
        elif not item["request_needed"]:item["action"]="REUSE"
        else:item["action"]="REVIEW_GAP"
    return plan

def local_scores(analytics,end):
    rows=analytics.execute("""SELECT DISTINCT ON (address) address,local_cts FROM whale.dashboard_kpis
        WHERE window_end_ms=%s AND window_days=90 AND scope='native' AND profile='copytrade'
        ORDER BY address,evaluated_at DESC,model_version DESC""",(end,)).fetchall()
    return dict(rows)

def report(store,analytics):
    inv=inventory(store)
    cfg=json.loads(Path("config/evaluation.json").read_text(encoding="utf-8"))
    ecfg=json.loads(Path("config/hyperdash_enrichment.json").read_text(encoding="utf-8"))
    plan=favorites_plan(inv,ecfg)
    end=inv["end_ms"]
    scores=local_scores(analytics,end)
    rows=[]
    for w in plan["wallets"]:
        a=w["address"]
        raw=store.get("wallet:"+a)
        if raw is None:
            rows.append(dict(alias=w.get("alias"),address=a,status="NO_DATA"));continue
        if raw["end"]!=end:
            rows.append(dict(alias=w.get("alias"),address=a,status="CUTOFF_MISMATCH"));continue
        # Explicitly reconstruct unapproved local margin baseline, even if settings already contain approvals.
        raw=dict(raw,historical_position_margins=store.margin_history(a,raw["start"],end))
        eq=equity_load(store,a,raw["start"]-2*HOUR,end)
        pos=load_positions(store,a,raw["start"],end)
        local=scores.get(a)
        official=store.db.execute("""SELECT score,as_of,components,inputs FROM whale.official_copy_scores WHERE address=%s AND source='hyperdash'
            AND as_of<=%s ORDER BY as_of DESC,observed_at DESC LIMIT 1""",(a,stamp(end))).fetchone()
        official=dict(score=float(official[0]),as_of=int(official[1].timestamp()*1000),components=official[2],inputs=official[3]) if official else None
        sizing_result=shadow(raw,eq,pos,cfg.get("sizing",{}))
        hi=end//HOUR*HOUR
        sizing_result["equity_missing_ranges_90d"]=missing_ranges([t for t,v in eq if v is not None and v>0],hi-90*DAY,hi)
        provider=trade_load(store,a,end-90*DAY,end)
        rows.append(dict(alias=w.get("alias"),address=a,status="EXPERIMENTAL",sizing=sizing_result,
            cts=compare(local or {},official,end),trades=trade_compare(raw,provider,end-90*DAY,end)))
    return dict(snapshot_id=inv["snapshot_id"],end_ms=end,approved=False,network_calls=0,wallets=rows,plan=plan)

def main():
    dsn=os.environ.get("WHALE_ANALYTICS_DATABASE_URL") or os.environ.get("DATABASE_ANALYTICS_URL")
    if not dsn:raise RuntimeError("WHALE_ANALYTICS_DATABASE_URL is required")
    s=NeonStore()
    try:
        with connect_verified(dsn,autocommit=True) as analytics:
            with s.db.transaction(),analytics.transaction():
                s.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                analytics.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                if analytics.execute("SELECT current_user").fetchone()[0] not in ("whale_analytics","whale_reader"):
                    raise RuntimeError("Expected analytics or reader role")
                result=report(s,analytics)
        print(json.dumps(result,indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
