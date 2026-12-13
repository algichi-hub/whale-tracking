"""Offline AV2 consolidation and validation; no provider calls."""
import argparse
import json

TERMINAL = {"COMPLETE_WITH_GAPS","ACQUISITION_EXHAUSTED","DATA_QUALITY_ERROR","EMPTY_UNCERTIFIED","PARSED","NO_PERP_POSITIONS_RETURNED","NO_RISK_ROWS_RETURNED"}

def validate(a, simulations, expected):
    errors=[]
    n=int(expected)
    for key in ("wallets","distinct_wallets","unique_aliases","terminal_wallets","equity_wallets"):
        if int(a[key]) != n: errors.append(key)
    if int(a["inherited"])+int(a["new_wallets"])!=n: errors.append("partition")
    if int(a["approved_wallets"])!=0: errors.append("unexpected approval")
    if int(simulations["n"])!=n*6 or int(simulations["invalid"])!=0: errors.append("simulations")
    return errors

def run(store, manifest_id, assign=False):
    db=store.db
    with db.transaction():
        row=db.execute("SELECT details->>'wallet_count' FROM whale.pipeline_runs WHERE id=%s AND mode='differential_enrichment' AND status='completed'",(manifest_id,)).fetchone()
        if not row: raise ValueError("Unknown manifest")
        assigned=db.execute("SELECT whale.av2_assign_aliases(%s)",(manifest_id,)).fetchone()[0] if assign else 0
        cur=db.execute("SELECT * FROM whale.av2_audit WHERE manifest_id=%s",(manifest_id,))
        a=dict(zip([x.name for x in cur.description],cur.fetchone()))
        cur=db.execute("""SELECT count(*) n,count(*) FILTER(WHERE final_capital<0 OR realized_drawdown<0 OR realized_drawdown>1 OR coverage_certified) invalid FROM whale.av2_simulations WHERE manifest_id=%s""",(manifest_id,))
        sim=dict(zip([x.name for x in cur.description],cur.fetchone()))
        errors=validate(a,sim,row[0])
        if errors: raise ValueError("AV2 integrity failure: "+", ".join(errors))
        coverage=list(db.execute("SELECT dataset,status,count(*) FROM whale.av2_coverage WHERE manifest_id=%s GROUP BY 1,2 ORDER BY 1,2",(manifest_id,)))
        return dict(audit=a,simulations=sim,assigned=assigned,coverage=coverage,approved_for_copytrade=False)

def main(argv=None):
    from .neon_store import NeonStore
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest-id",required=True,type=int)
    p.add_argument("--assign-aliases",action="store_true")
    a=p.parse_args(argv)
    s=NeonStore()
    try: print(json.dumps(run(s,a.manifest_id,a.assign_aliases),indent=2,default=str))
    finally: s.close()

if __name__=="__main__": main()
