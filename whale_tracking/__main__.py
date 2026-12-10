import argparse
import os
import csv
import json
from pathlib import Path
from .advanced import analyze
from .evaluation import evaluate
from .presentation import export_tables
from .market_data import sync
from .anticipation import report as anticipation_report
from .core import Store,address,collect,reconstruct,metrics,fill_diagnostics

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",default="config/screening.json")
    p.add_argument("--backend",choices=["sqlite","postgres"],default=os.environ.get("STORAGE_BACKEND","sqlite"))
    p.add_argument("--db",default="data/cache.sqlite")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("plan")
    i=sub.add_parser("import-screen"); i.add_argument("path")
    c=sub.add_parser("collect"); c.add_argument("--file"); c.add_argument("--allow-network",action="store_true")
    r=sub.add_parser("report"); r.add_argument("--out",default="reports")
    v=sub.add_parser("advanced"); v.add_argument("--out",default="reports")
    md=sub.add_parser("market-data"); md.add_argument("--coin",choices=["BTC"],default="BTC"); md.add_argument("--interval",choices=["1h"],default="1h"); md.add_argument("--days",type=int,default=120); md.add_argument("--allow-network",action="store_true")
    ant=sub.add_parser("anticipation"); ant.add_argument("--wallet",action="append"); ant.add_argument("--cost-bps",type=float,default=19); ant.add_argument("--out",default="reports/anticipation.json")
    ant.add_argument("--min-add-pct",type=float,default=25); ant.add_argument("--min-add-usd",type=float,default=100000)
    ev=sub.add_parser("evaluate"); ev.add_argument("--profile",default="copytrade",choices=["copytrade","swing_btc","selective"]); ev.add_argument("--evaluation-config",default="config/evaluation.json"); ev.add_argument("--out",default="reports/evaluation.json")
    ev.add_argument("--wallet",action="append"); ev.add_argument("--classification-config",default="config/classification.json"); ev.add_argument("--tables-dir")
    c.add_argument("--wallet",action="append"); c.add_argument("--only-new",action="store_true")
    c.add_argument("--full-refresh",action="store_true")
    c.add_argument("--overlap-hours",type=int,default=None)
    a=p.parse_args()
    cfg=json.loads(Path(a.config).read_text(encoding="utf-8"))
    if a.cmd=="plan":
        print(json.dumps({"tool":"trader_screener","arguments":cfg["query"],"execute":False,"credit_cost":"unknown"},indent=2)); return
    if a.backend=="postgres":
        from .neon_store import NeonStore
        s=NeonStore(network=cfg.get("network"))
        if a.cmd=="import-screen": p.error("Use a validated ranking import for PostgreSQL")
    else:
        s=Store(a.db,network=cfg.get("network"))
    if a.cmd=="evaluate":
        ec=json.loads(Path(a.evaluation_config).read_text(encoding="utf-8"))
        cc=json.loads(Path(a.classification_config).read_text(encoding="utf-8"))
        result=evaluate(s,ec,a.profile,cc,a.wallet)
        if a.backend=="postgres":
            from .persist_results import persist_results
            persist_results(result)
        dest=Path(a.out); dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_text(json.dumps(result,indent=2,allow_nan=False),encoding="utf-8")
        export_tables(result,Path(a.tables_dir) if a.tables_dir else dest.parent/(dest.stem+"_tables"))
        print("Evaluation written",dest); return
    if a.cmd=="market-data":
        print(json.dumps(sync(s,a.days,a.allow_network),indent=2)); return
    if a.cmd=="anticipation":
        if a.cost_bps<0: p.error("cost-bps must be nonnegative")
        wallets=[address(w) for w in a.wallet] if a.wallet else None
        if not (a.min_add_pct>0 and a.min_add_usd>0): p.error("Expansion thresholds must be positive")
        result=anticipation_report(s,wallets,a.cost_bps,min_add_pct=a.min_add_pct,min_add_usd=a.min_add_usd)
        dest=Path(a.out); dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_text(json.dumps(result,indent=2),encoding="utf-8")
        print("Report written",dest); return
    if a.cmd=="import-screen":
        raw=json.loads(Path(a.path).read_text(encoding="utf-8-sig"))
        rows=raw if isinstance(raw,list) else raw.get("data",raw.get("rows"))
        if not isinstance(rows,list): raise ValueError("Expected array of screener rows")
        wallets=[address(row.get("address",row.get("wallet"))) for row in rows]
        for w in wallets: s.add(w)
        s.put("screen:"+str(__import__("time").time_ns()),raw)
        print("Imported",len(set(wallets)))
    elif a.cmd=="collect":
        selected=[address(w) for w in (a.wallet or [])]
        if a.file:
            for line in Path(a.file).read_text(encoding="utf-8-sig").splitlines():
                if line.strip() and not line.strip().startswith("#"): selected.append(address(line.strip()))
        for w in selected: s.add(w)
        failures=0; targets=sorted(set(selected)) if (a.file or a.wallet) else s.wallets()
        for i,w in enumerate(targets,1):
            if a.only_new and s.get("wallet:"+w) is not None: print(w,"CACHED"); continue
            try:
                result=collect(s,w,cfg["days"],a.allow_network,full_refresh=a.full_refresh,overlap_hours=a.overlap_hours if a.overlap_hours is not None else cfg.get("overlap_hours",24))
                print(f"[{i}/{len(targets)}]",w,"OK",result["fill_audit"]["mode"],"fills",len(result["fills"]),flush=True)
            except Exception as e: failures+=1; print(w,"ERROR",str(e))
        print("Network attempts:",s.limiter.requests,"Retries:",s.limiter.retry_count,"Wait seconds:",round(s.limiter.wait_seconds,1),"Failed wallets:",failures)
        if failures: raise SystemExit(1)
    elif a.cmd=="advanced":
        out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
        rows=[]
        for w in s.wallets():
            raw=s.get("wallet:"+w)
            if raw is not None: rows.append({"wallet":w,**analyze(raw)})
        (out/"advanced.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
        print("Advanced report written",len(rows))
    else:
        out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
        rows=[]
        for w in s.wallets():
            raw=s.get("wallet:"+w)
            if raw is None: rows.append({"wallet":w,"status":"NO_DATA"}); continue
            trades,adds,uncertain=reconstruct(raw["fills"])
            m=metrics(trades,adds,cfg,raw["coverage_verified"])
            rows.append({"wallet":w,**m,**fill_diagnostics(raw),"unknown_openings":uncertain})
        (out/"ranking.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
        fields=sorted({k for row in rows for k in row if k!="checks"})
        with (out/"ranking.csv").open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=fields,delimiter=";",extrasaction="ignore")
            writer.writeheader()
            for row in rows: writer.writerow({k:str(v).replace(".",",") if isinstance(v,float) else v for k,v in row.items()})
        print("Report written",len(rows))

if __name__=="__main__": main()
