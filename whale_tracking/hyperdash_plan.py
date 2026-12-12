"""Manual global plan; read-only repeatable database snapshot and no HTTP."""
import argparse,json
from pathlib import Path
from .neon_store import NeonStore
from .universe_plan import inventory,build
def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--max-requests",type=int)
    a=p.parse_args(argv)
    cfg=json.loads(Path("config/hyperdash_enrichment.json").read_text(encoding="utf-8"))
    s=NeonStore()
    try:
        with s.db.transaction():
            s.db.execute("SET TRANSACTION READ ONLY")
            data=inventory(s)
        result=build(data,cfg,cfg["max_requests_per_run"] if a.max_requests is None else a.max_requests)
        print(json.dumps(result,indent=2,ensure_ascii=True))
    finally:s.close()
if __name__=="__main__":main()
