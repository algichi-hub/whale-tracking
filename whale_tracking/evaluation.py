"""Integrated offline evaluation; no paid or free network requests."""
from .eligibility import validate,metrics,admission,copy_score
from .anticipation import entries
from .expansions import expansion_events
from .conviction import cumulative,conviction
from .predictive import matched_study
from .simulation import simulate
from .market_data import load

def evaluate(store,cfg,profile="copytrade"):
    validate(cfg)
    rules=cfg["profiles"][profile]; candles=load(store); rows=[]
    for wallet in store.wallets():
        raw=store.get("wallet:"+wallet)
        if raw is None:
            rows.append(dict(wallet=wallet,status="NO_DATA")); continue
        m,verified=metrics(raw)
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
        rows.append(dict(wallet=wallet,status=gate["status"],admission=gate,metrics=m,
            copy_trade_score=copy_score(m,cfg),anticipation=studies,conviction=signals,simulations=simulations,
            coverage_verified=verified))
    rows.sort(key=lambda r:(r["status"]!="ELIGIBLE",-(r.get("copy_trade_score",{}).get("lower_bound") or 0)))
    return dict(profile=profile,configuration=cfg,cached_candles=len(candles),wallets=rows,
        limitations=["Research prototype; no trading or network activity.",
        "Unknown risk metrics block eligibility; partial scores are not final ranks.",
        "Conviction equity and cross-wallet confirmation unavailable; historical anticipation not injected to avoid lookahead.",
        "Simulation is fixed-horizon signal replication, not full copy trading."])
