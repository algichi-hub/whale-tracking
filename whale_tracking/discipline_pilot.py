"""Manual, no-network Maria discipline audit and optional explicit evidence import."""
import argparse,json
from pathlib import Path
from .neon_store import NeonStore
from .hyperdash_equity import MARIA,DAY
from .discipline import DATASETS,parse,save,latest,protection,order_history,risk,discipline
from .sizing_metrics import perp
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--dataset",choices=DATASETS,default="open_orders")
    p.add_argument("--evidence-file",type=Path)
    p.add_argument("--import-evidence",action="store_true")
    a=p.parse_args(argv)
    if a.import_evidence and not a.evidence_file:p.error("Evidence file required")
    s=NeonStore()
    try:
        if not s.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise RuntimeError("Snapshot active")
        if not s.db.execute("SELECT to_regclass('whale.discipline_evidence') IS NOT NULL").fetchone()[0]:raise RuntimeError("Migration 014 required")
        alias=s.db.execute("SELECT alias FROM whale.wallets WHERE address=%s",(MARIA,)).fetchone()
        if not alias or alias[0]!="María":raise RuntimeError("Pilot wallet not verified")
        raw=s.get("wallet:"+MARIA)
        if not raw:raise RuntimeError("Local snapshot required")
        evidence={k:latest(s,MARIA,k) for k in DATASETS}
        imported=False
        if a.evidence_file:
            doc=json.loads(a.evidence_file.read_text(encoding="utf-8"))
            candidate=parse(doc,MARIA,a.dataset)
            if a.import_evidence:
                if not any(r.get("address",r.get("wallet")) for r in [candidate["meta"],*candidate["rows"]]):raise ValueError("Explicit wallet identity required for import")
                imported=save(s,candidate)
            evidence[a.dataset]=candidate
        state=raw.get("state",{})
        positions=[]
        for item in state.get("assetPositions",[]):
            r=item["position"];size=float(r["szi"])
            if not size:continue
            mark=r.get("markPx")
            if mark is None and r.get("positionValue") is not None:mark=float(r["positionValue"])/abs(size)
            positions.append(dict(coin=r["coin"],size=size,mark=mark))
        end=raw["end"]
        result=dict(wallet=MARIA,alias=alias[0],executed=False,network_calls=0,imported=imported,position_time=state.get("time"),
            protection=protection(positions,evidence["open_orders"],state.get("time")),
            order_history=order_history(evidence["order_history"]),risk=risk(evidence["risk"]),
            historical_discipline={str(d):discipline(raw["fills"],end-d*DAY,end) for d in (30,60,90)},
            coverage_verified=bool(raw.get("coverage_verified")),hip3_protection="UNKNOWN: native state only; requires contemporaneous HIP-3 positions",
            acquisition="Blocked pending verified HTTP contracts",cts_weights_changed=False)
        policy=s.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
        result.update(paid_enabled=bool(policy and policy[0]),monthly_cap=policy[1] if policy else None)
        print(json.dumps(result,indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
