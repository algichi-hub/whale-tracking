"""Stable flat tables for future Streamlit use, without UI dependencies."""
import csv
from pathlib import Path

def tables(report):
    wallets=[]; labels=[]; checks=[]; studies=[]; simulations=[]; signals=[]; cts=[]; audits=[]; blocks=[]
    for row in report["wallets"]:
        w=row["wallet"]; base=dict(wallet=w,profile=report["profile"])
        score=row.get("copy_trade_score",{})
        m={k:v for k,v in row.get("metrics",{}).items() if isinstance(v,(str,int,float,bool)) or v is None}
        dimensions=row.get("classification",{}).get("dimensions",{})
        wallets.append(dict(**base,status=row["status"],snapshot_end_ms=row.get("snapshot_end_ms"),
            coverage_verified=row.get("coverage_verified"),cts=score.get("score"),
            cts_observed=score.get("observed_only_score"),cts_low=score.get("lower_bound"),
            cts_high=score.get("upper_bound"),cts_coverage=score.get("coverage_pct"),cts_verified_coverage=score.get("verified_coverage_pct"),
            cts_provisional_points=score.get("provisional_points"),cts_status=score.get("status"),**m,
            **{"label_"+k:v["label"] for k,v in dimensions.items()}))
        audit=row.get("metrics",{}).get("portfolio_audit",{})
        if audit:
            audits.append(dict(**base,**row.get("fill_audit",{}),portfolio_source=audit["source"],portfolio_first_sample=audit["first_sample"],portfolio_last_sample=audit["last_sample"],portfolio_end_lag_hours=audit["end_lag_hours"]))
            for i,b in enumerate(audit["blocks"]): blocks.append(dict(**base,block=i+1,quality="ESTIMATED" if b else "UNKNOWN",**(b or {})))
        for k,v in score.get("details",{}).items():
            cts.append(dict(**base,metric=k,**{a:b for a,b in v.items() if a!="normalization"},
                normalization_zero=v["normalization"][0],normalization_full=v["normalization"][1]))
        for k,v in dimensions.items(): labels.append(dict(**base,dimension=k,**v))
        for k,v in row.get("admission",{}).get("checks",{}).items(): checks.append(dict(**base,filter=k,**v))
        for kind,s in row.get("anticipation",{}).items():
            for split in ("train","holdout"):
                studies.append(dict(**base,kind=kind,split=split,horizon_hours=s["horizon_hours"],**s[split]))
        for kind,s in row.get("simulations",{}).items():
            simulations.append(dict(**base,kind=kind,initial=s["initial"],final=s["final"],pnl=s["pnl"],
                return_pct=100*s["pnl"]/s["initial"],drawdown=s["closed_equity_drawdown"],trades=len(s["trades"]),
                wins=sum(t["pnl"]>0 for t in s["trades"]),liquidations=s["liquidations"]))
        for s in row.get("conviction",[]):
            e=s["signal"]
            signals.append(dict(**base,time=e["time"],kind=e.get("kind"),side=e["side"],price=e.get("price"),
                added_notional_usd=e.get("added_notional_usd"),increase_pct=e.get("increase_pct"),
                window_hours=e.get("window_hours"),score=s["score"],observed_only_score=s["observed_only_score"],
                lower_bound=s["lower_bound"],upper_bound=s["upper_bound"],coverage_pct=s["coverage_pct"]))
    return dict(wallets=wallets,labels=labels,admission=checks,anticipation=studies,simulations=simulations,signals=signals,cts_components=cts,coverage=audits,portfolio_blocks=blocks)

def export_tables(report,directory):
    directory=Path(directory); directory.mkdir(parents=True,exist_ok=True)
    for name,rows in tables(report).items():
        fields=list(dict.fromkeys(k for row in rows for k in row)) or ["wallet","profile"]
        with (directory/(name+".csv")).open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=fields,delimiter=";")
            writer.writeheader(); writer.writerows(rows)
