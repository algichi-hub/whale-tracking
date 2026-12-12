"""Atomic publication of evaluated wallets using the separate analytics credential."""
import os
import json
import hashlib
from .neon_store import NeonStore

def persist_results(report,resilience=None):
    dsn=os.environ.get("WHALE_ANALYTICS_DATABASE_URL") or os.environ.get("DATABASE_ANALYTICS_URL")
    if not dsn: raise RuntimeError("WHALE_ANALYTICS_DATABASE_URL is required")
    # Configuration changes cannot silently replace a different model's result.
    version="v2-"+hashlib.sha256(json.dumps([report["configuration"],report["classification_configuration"]],sort_keys=True).encode()).hexdigest()[:20]
    store=NeonStore(dsn,resilience=resilience)
    try:
        with store.db.transaction():
            for row in report["wallets"]:
                if row["status"]=="NO_DATA": raise ValueError("Missing wallet data; snapshot not published")
                for scoped,kpi in zip(row["scoped_metrics"],row["sizing_metrics"],strict=True):
                    days,scope=scoped["window_days"],scoped["scope"]
                    if (days,scope)!=(kpi["window_days"],kpi["scope"]): raise ValueError("Scope mismatch")
                    payload=dict(scoped=scoped,sizing=kpi)
                    if days==90 and scope=="native":
                        payload["legacy"]={k:v for k,v in row.items() if k not in ("scoped_metrics","sizing_metrics")}
                    store.save_evaluation(row["wallet"],row["snapshot_end_ms"],days,scope,report["profile"],version,payload)
    finally:
        store.close()
