"""Pinned differential FullEnrichment; existing receipts and original pilots are reused.

The manifest is not a completed financial evaluation. Only the new-wallet
partition may be acquired by this workflow. Historical windows are fixed.
"""
import argparse
import json
from collections import Counter
import re

MODE = "differential_enrichment"
DATASETS = ("equity_history", "completed_trades", "pnl_calendar", "account_portfolio", "risk")
TERMINAL = {
    "equity_history": {"COMPLETE_WITH_GAPS","ACQUISITION_EXHAUSTED","DATA_QUALITY_ERROR","EMPTY_UNCERTIFIED"},
    "completed_trades": {"ACQUISITION_EXHAUSTED","DATA_QUALITY_ERROR","EMPTY_UNCERTIFIED"},
    "pnl_calendar": {"COMPLETE_WITH_GAPS","ACQUISITION_EXHAUSTED","DATA_QUALITY_ERROR","EMPTY_UNCERTIFIED"},
    "account_portfolio": {"PARSED","NO_PERP_POSITIONS_RETURNED","DATA_QUALITY_ERROR"},
    "risk": {"PARSED","NO_RISK_ROWS_RETURNED","DATA_QUALITY_ERROR"},
}
VALID_ADMISSION = {"COMPATIBLE_BOTH","COMPATIBLE_ORDERS","COMPATIBLE_TRADES"}


def validate_manifest(d):
    if d.get("manifest_version") != 1 or d.get("historical_depth_days") != 88 or d.get("calendar_depth_days") != 87:
        raise ValueError("Unsupported differential manifest")
    if type(d.get("window_end_ms")) is not int or d["window_end_ms"] <= 0:
        raise ValueError("Invalid cutoff")
    for k in ("source_snapshot_id","prefilter_run_id","screening_run_id"):
        if type(d.get(k)) is not int or d[k] <= 0:
            raise ValueError("Invalid manifest provenance")
    old, new, members = d.get("source_wallets"), d.get("new_wallets"), d.get("members")
    if not isinstance(old,list) or not isinstance(new,list) or not isinstance(members,dict) or not old or not new:
        raise ValueError("Missing manifest partition")
    if any(not isinstance(w,str) or not re.fullmatch(r"0x[0-9a-f]{40}",w) for w in old+new):
        raise ValueError("Invalid manifest address")
    if len(set(old+new)) != len(old+new) or set(old+new) != set(members):
        raise ValueError("Overlapping or inconsistent manifest")
    if (len(old),len(new),len(members)) != (d.get("inherited_count"),d.get("new_count"),d.get("wallet_count")):
        raise ValueError("Manifest count mismatch")
    for w in old+new:
        m=members[w]
        if m.get("inherited") is not (w in old) or m.get("admission_status") not in VALID_ADMISSION:
            raise ValueError("Invalid member provenance")
        a,b=m.get("order_status")=="COMPATIBLE",m.get("trade_status")=="COMPATIBLE"
        expected="COMPATIBLE_BOTH" if a and b else "COMPATIBLE_ORDERS" if a else "COMPATIBLE_TRADES" if b else None
        if m["admission_status"]!=expected:
            raise ValueError("Invalid OR admission")
    return sorted(old),sorted(new)


def load_context(store,sid,details,depth=None,dataset=None):
    """For legacy snapshots keep the original admission and pilot contract.
    Differential batches target only new wallets, with pilot on source snapshot.
    """
    from .full_enrichment import eligible
    if "manifest_version" not in details:
        admitted=eligible(details)
        return admitted,sid,admitted
    old,new=validate_manifest(details)
    if depth is not None and depth != details["calendar_depth_days" if dataset=="pnl_calendar" else "historical_depth_days"]:
        raise ValueError("Differential history must match pinned source depth")
    row=store.db.execute("""SELECT details FROM whale.pipeline_runs
        WHERE id=%s AND mode='snapshot' AND status='completed'""",(details["source_snapshot_id"],)).fetchone()
    if not row or sorted(eligible(row[0])) != old or row[0]["window_end_ms"] != details["window_end_ms"]:
        raise ValueError("Source snapshot no longer matches pinned manifest")
    return new,details["source_snapshot_id"],old


def load_manifest(store,sid):
    row=store.db.execute("""SELECT details FROM whale.pipeline_runs
        WHERE id=%s AND mode=%s AND status='completed'""",(sid,MODE)).fetchone()
    if not row:
        raise ValueError("Explicit completed differential manifest required")
    d=row[0]
    new,_,old=load_context(store,sid,d)
    return d,old,new


def inventory(store,sid):
    d,old,new=load_manifest(store,sid)
    rows=store.db.execute("""SELECT DISTINCT ON(snapshot_id,dataset,details->>'address')
        snapshot_id,dataset,details->>'address',details->>'status'
        FROM whale.full_enrichment_checks WHERE snapshot_id=ANY(%s) AND check_kind='coverage'
        AND dataset=ANY(%s) ORDER BY snapshot_id,dataset,details->>'address',recorded_at DESC,digest DESC""",
        ([d["source_snapshot_id"],sid],list(DATASETS)))
    states={(i,ds,w):s for i,ds,w,s in rows}
    result={}
    for ds in DATASETS:
        inherited=Counter(states.get((d["source_snapshot_id"],ds,w),"NO_CHECKPOINT") for w in old)
        acquired=Counter(states.get((sid,ds,w),"NOT_STARTED") for w in new)
        result[ds]=dict(inherited_statuses=dict(inherited),new_statuses=dict(acquired),
            new_terminal=sum(n for s,n in acquired.items() if s in TERMINAL[ds]),
            coverage_verified=False)
    return dict(manifest_id=sid,source_snapshot_id=d["source_snapshot_id"],screening_run_id=d["screening_run_id"],
        wallet_count=len(old)+len(new),inherited_count=len(old),new_count=len(new),
        window_end_ms=d["window_end_ms"],historical_depth_days=d["historical_depth_days"],
        calendar_depth_days=d["calendar_depth_days"],datasets=result,approved_kpis=False,
        note="Inventory of acquisition checkpoints; gaps and stale live observations are not certified.")


def run(store,sid,*,dataset=None,quote_only=False,execute=False,reprocess=False,
        monthly_cap=None,dataset_cap=None,batch_cap=0,batch_size=10,max_pages=5,
        wallets=None,allow_split=False,max_age_seconds=3600):
    d,old,new=load_manifest(store,sid)
    if sum(map(bool,(quote_only,execute,reprocess)))>1:
        raise ValueError("Separate quote, acquisition and replay")
    if dataset is None:
        if quote_only or execute or reprocess or wallets:
            raise ValueError("Select exactly one dataset")
        return inventory(store,sid)
    if dataset not in DATASETS:
        raise ValueError("Unsupported differential dataset")
    if wallets is not None and (not wallets or len(set(wallets))!=len(wallets) or not set(wallets)<=set(new)):
        raise ValueError("Only newly admitted wallets may be acquired in differential mode")
    if execute and any(type(x) is not int or x<=0 for x in (monthly_cap,dataset_cap,batch_cap)):
        raise ValueError("Explicit monthly, dataset and batch ceilings required")
    if execute and dataset=="risk":
        # Risk needs retained portfolio evidence for the same target wallet.
        # Avoid claiming these snapshots are contemporaneous.
        from .hyperdash_client import request_spec
        from .four_contracts import receipt
        pool=wallets or new
        missing=[w for w in pool if receipt(store,"account_portfolio",request_spec("account_portfolio",w,{"all_dexes":"true"})[1]) is None]
        if missing:
            raise ValueError("Acquire portfolio first for all selected risk wallets")
    kwargs=dict(execute=execute,quote_only=quote_only,reprocess=reprocess,monthly_cap=monthly_cap,
        dataset_cap=dataset_cap,batch_cap=batch_cap,batch_size=batch_size,wallets=wallets)
    if dataset=="equity_history":
        from .equity_batch import batch,compact
        kwargs.update(depth=d["historical_depth_days"],max_pages=max_pages)
    elif dataset=="completed_trades":
        from .trades_batch import batch,compact
        kwargs.update(depth=d["historical_depth_days"],max_pages=max_pages,allow_split=allow_split)
    elif dataset=="pnl_calendar":
        from .pnl_batch import batch,compact
        kwargs.update(depth=d["calendar_depth_days"],max_pages=max_pages)
    elif dataset=="account_portfolio":
        from .portfolio_batch import batch,compact
        kwargs.update(max_age_seconds=max_age_seconds)
    else:
        from .risk_batch import batch,compact
        kwargs.update(max_age_seconds=max_age_seconds)
    result=batch(store,sid,**kwargs)
    return dict(compact(result),manifest_id=sid,total_universe=len(old)+len(new),
        inherited_count=len(old),new_count=len(new),pilot_source_snapshot=d["source_snapshot_id"])


def main(argv=None):
    from .neon_store import NeonStore
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest-id",required=True,type=int)
    p.add_argument("--dataset",choices=DATASETS)
    modes=p.add_mutually_exclusive_group()
    modes.add_argument("--quote",action="store_true")
    modes.add_argument("--execute",action="store_true")
    modes.add_argument("--reprocess",action="store_true")
    p.add_argument("--monthly-cap",type=int)
    p.add_argument("--dataset-cap",type=int)
    p.add_argument("--batch-cap",type=int,default=0)
    p.add_argument("--batch-size",type=int,choices=(1,5,10,50),default=10)
    p.add_argument("--max-pages",type=int,default=5)
    p.add_argument("--wallets",nargs="+")
    p.add_argument("--allow-trade-split",action="store_true")
    p.add_argument("--max-age-seconds",type=int,default=3600)
    a=p.parse_args(argv)
    s=NeonStore()
    try:
        if s.db.execute("SELECT current_user").fetchone()[0]!="whale_importer":
            raise RuntimeError("Incorrect importer role")
        print(json.dumps(run(s,a.manifest_id,dataset=a.dataset,quote_only=a.quote,execute=a.execute,
            reprocess=a.reprocess,monthly_cap=a.monthly_cap,dataset_cap=a.dataset_cap,batch_cap=a.batch_cap,
            batch_size=a.batch_size,max_pages=a.max_pages,wallets=a.wallets,allow_split=a.allow_trade_split,
            max_age_seconds=a.max_age_seconds),indent=2,default=str))
    finally:s.close()


if __name__=="__main__":
    main()
