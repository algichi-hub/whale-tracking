"""Read-only local plan; no Hyperdash network calls."""
import argparse
import json
from pathlib import Path
from .hyperdash_client import plan
from .neon_store import NeonStore

def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("--max-requests",type=int)
    args=parser.parse_args(argv)
    cfg=json.loads(Path("config/hyperdash_enrichment.json").read_text(encoding="utf-8"))
    store=NeonStore()
    try:
        # One read. Favorites and protected accounts form the deep-analysis tier.
        addresses=[r[0] for r in store.db.execute("""SELECT address FROM whale.wallets
          WHERE EXISTS(SELECT 1 FROM whale.pipeline_settings WHERE key='analysis_favorites'
                       AND (value->'addresses') ? wallets.address)
          UNION SELECT address FROM whale.active_wallets WHERE protected ORDER BY address""")]
    finally:
        store.close()
    result=plan(cfg["endpoints"],addresses,cfg["estimates"],
                cfg["max_requests_per_run"] if args.max_requests is None else args.max_requests)
    result["scope"]="favorites_and_protected"
    result["wallet_count"]=len(addresses)
    result["paid_enabled"]=cfg["enabled"]
    print(json.dumps(result,indent=2))
if __name__=="__main__": main()
