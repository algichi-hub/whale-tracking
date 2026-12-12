"""Manual catalog audit and explicit offline mapping import; no network by default."""
import argparse,json
from pathlib import Path
from .neon_store import NeonStore
from .market_catalog import parse_mapping,save_mapping,load,resolve_actions
from .hyperdash_equity import MARIA
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--mapping-file",type=Path)
    p.add_argument("--import-mapping",action="store_true")
    a=p.parse_args(argv)
    if a.import_mapping and not a.mapping_file: p.error("Mapping file required")
    s=NeonStore()
    try:
        if not s.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]: raise RuntimeError("Snapshot active")
        if not s.db.execute("SELECT to_regclass('whale.market_taxonomy') IS NOT NULL").fetchone()[0]: raise RuntimeError("Migration 012 required")
        row=s.db.execute("SELECT window_start_ms,window_end_ms FROM whale.wallet_collection WHERE address=%s",(MARIA,)).fetchone()
        if not row: raise RuntimeError("Missing pilot snapshot")
        start,end=row
        result={"network_calls":0,"mapping_imported":False,"catalog_acquisition":"HTTP route pending verification"}
        if a.mapping_file:
            doc=json.loads(a.mapping_file.read_text(encoding="utf-8"))
            rows=parse_mapping(doc["rows"],doc["observed_ms"])
            if doc["source"] not in ("hyperliquid","hyperdash"): raise ValueError("Invalid source")
            result["mapping_file_rows"]=len(rows)
            if a.import_mapping:
                save_mapping(s,rows,doc["source"])
                result["mapping_imported"]=True
        catalog=load(s,end)
        markets=[(m,n) for m,n in s.db.execute("SELECT market,count(*) FROM whale.fills GROUP BY market ORDER BY market")]
        from .market_catalog import venue
        result.update(catalog_rows=len(catalog),markets=[dict(market=m,venue=venue(m),fills=n,classification=catalog.get(m)) for m,n in markets],
            maria_actions=resolve_actions(s,MARIA,start,end))
        print(json.dumps(result,indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
