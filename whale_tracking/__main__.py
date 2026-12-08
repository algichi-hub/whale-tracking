import argparse
import csv
import json
from pathlib import Path
from .advanced import analyze
from .core import Store,address,collect,reconstruct,metrics,fill_diagnostics

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",default="config/screening.json")
    p.add_argument("--db",default="data/cache.sqlite")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("plan")
    i=sub.add_parser("import-screen"); i.add_argument("path")
    c=sub.add_parser("collect"); c.add_argument("--file"); c.add_argument("--allow-network",action="store_true")
    r=sub.add_parser("report"); r.add_argument("--out",default="reports")
    v=sub.add_parser("advanced"); v.add_argument("--out",default="reports")
    a=p.parse_args()
    cfg=json.loads(Path(a.config).read_text(encoding="utf-8"))
    if a.cmd=="plan":
        print(json.dumps({"tool":"trader_screener","arguments":cfg["query"],"execute":False,"credit_cost":"unknown"},indent=2)); return
    s=Store(a.db)
    if a.cmd=="import-screen":
        raw=json.loads(Path(a.path).read_text(encoding="utf-8-sig"))
        rows=raw if isinstance(raw,list) else raw.get("data",raw.get("rows"))
        if not isinstance(rows,list): raise ValueError("Expected array of screener rows")
        wallets=[address(row.get("address",row.get("wallet"))) for row in rows]
        for w in wallets: s.add(w)
        s.put("screen:"+str(__import__("time").time_ns()),raw)
        print("Imported",len(set(wallets)))
    elif a.cmd=="collect":
        if a.file:
            for line in Path(a.file).read_text(encoding="utf-8-sig").splitlines():
                if line.strip() and not line.startswith("#"): s.add(line.strip())
        failures=0
        for w in s.wallets():
            try: collect(s,w,cfg["days"],a.allow_network); print(w,"OK")
            except Exception as e: failures+=1; print(w,"ERROR",str(e))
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
