"""Integrated offline evaluation; no paid or free network requests."""
from .eligibility import validate,metrics,admission,copy_score
from .anticipation import entries
from .expansions import expansion_events
from .conviction import cumulative,conviction
from .predictive import matched_study
from .simulation import simulate
from .market_data import load
from .classification import classify,order_features,validate_classification
from pathlib import Path
import json
from .core import address,fill_diagnostics
from .scoped_metrics import scoped_metrics
from .sizing_metrics import sizing

def evaluate(store,cfg,profile="copytrade",classification_cfg=None,wallets=None):
    validate(cfg)
    if classification_cfg is None:
        classification_cfg=json.loads(Path("config/classification.json").read_text(encoding="utf-8"))
    validate_classification(classification_cfg)
    rules=cfg["profiles"][profile]; candles=load(store); rows=[]
    for wallet in store.wallets() if wallets is None else sorted(set(map(address,wallets))):
        raw=store.get("wallet:"+wallet)
        if raw is None:
            rows.append(dict(wallet=wallet,status="NO_DATA")); continue
        if hasattr(store,"market_catalog"):
            raw=dict(raw,market_catalog=store.market_catalog(raw["end"]))
        m,verified=metrics(raw)
        m.update(order_features(raw))
        gate=admission(m,rules,verified)
        opens=[dict(e,kind="opening") for e in entries(raw["fills"],"BTC")]
        c=cfg["conviction"]
        adds=expansion_events(raw["fills"],min_pct=c["min_pct"],min_usd=c["min_usd"])
        cum=cumulative(raw["fills"],c)
        groups={"opening":opens,"expansion":adds,"cumulative":cum}
        studies={k:matched_study(v,candles,cfg["anticipation"],cfg["simulation"]["cost_bps"]) for k,v in groups.items()}
        # Historical conviction must not use a score fitted to later events.
        signals=conviction(opens+adds+cum,c)
        # Separate simulations avoid counting the same signal twice.
        simulations={k:simulate(v,candles,cfg["simulation"]) for k,v in groups.items()}
        # Signal simulation is not proportional copying; keep replication CTS components unknown.
        m["replication_return"]=None; m["replication_execution"]=None
        score=copy_score(m,cfg,verified=verified)
        labels=classify(m,score,studies,classification_cfg,verified)
        rows.append(dict(wallet=wallet,status=gate["status"],admission=gate,metrics=m,
            snapshot_end_ms=raw["end"],fill_audit={**fill_diagnostics(raw),**raw.get("fill_audit",{})},classification=labels,copy_trade_score=score,anticipation=studies,conviction=signals,simulations=simulations,
            coverage_verified=verified, scoped_metrics=scoped_metrics(raw), sizing_metrics=sizing(raw,**cfg.get("sizing",{}))))
    rows.sort(key=lambda r:({"ELIGIBLE":0,"REVIEW_REQUIRED":1,"NOT_ELIGIBLE":2,"NO_DATA":3}.get(r["status"],4),-(r.get("copy_trade_score",{}).get("lower_bound") or 0),r["wallet"]))
    return dict(schema_version=4,profile=profile,configuration=cfg,classification_configuration=classification_cfg,cached_candles=len(candles),wallets=rows,
        limitations=["Research prototype; no trading or network activity.",
        "Unknown risk metrics block eligibility; partial scores are not final ranks.",
        "Conviction equity and cross-wallet confirmation unavailable; historical anticipation not injected to avoid lookahead.",
        "Simulation is fixed-horizon signal replication, not full copy trading."])
