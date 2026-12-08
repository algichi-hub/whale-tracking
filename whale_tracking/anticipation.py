"""Offline forward-return study of distinct directional position openings."""
from statistics import mean, median
from .core import ordered_fills
from .expansions import expansion_events

from .market_data import HOUR, load
HORIZONS=(1,2,4,8,12,24,48,72,168,336)

def entries(fills, coin):
    result=[]; seen=set()
    for asset,f in ordered_fills(fills):
        if asset!=coin or f is None: continue
        old=float(f["startPosition"]); q=float(f["sz"])*(1 if f["side"]=="B" else -1)
        new=old+q
        if not new or not (old==0 or old*new<0): continue
        key=(f.get("oid",f["tid"]),1 if new>0 else -1)
        if key in seen: continue
        seen.add(key)
        result.append(dict(time=int(f["time"]),side=key[1],price=float(f["px"])))
    return result

def summarize(samples):
    returns=[s["net_bps"] for s in samples]
    gains=sum(x for x in returns if x>0)
    losses=-sum(x for x in returns if x<0)
    paired=[s["return_bps"]-s["control_bps"] for s in samples if s["control_bps"] is not None]
    return dict(n=len(samples),win_rate=sum(x>0 for x in returns)/len(returns) if returns else None,
        gross_directional_hit_rate=sum(s["return_bps"]>0 for s in samples)/len(samples) if samples else None,
        mean_net_bps=mean(returns) if returns else None,median_net_bps=median(returns) if returns else None,
        profit_factor=gains/losses if losses else None,paired_n=len(paired),
        mean_excess_bps=mean(paired) if paired else None,
        mean_mfe_bps=mean(s["mfe_bps"] for s in samples) if samples else None,
        mean_mae_bps=mean(s["mae_bps"] for s in samples) if samples else None)

def forward_study(events,candles,horizons=HORIZONS,delay_hours=0,cost_bps=19):
    """Use the next full hourly candle open, never the signal candle's OHLC.
    Delay zero means rounding up to the next hourly boundary, not instant copying.
    """
    if delay_hours<0 or cost_bps<0: raise ValueError("Nonnegative delay and cost required")
    out={}
    def window(t,h,side):
        bars=[candles.get(t+i*HOUR) for i in range(h)]
        if not bars or any(b is None for b in bars): return None
        px=bars[0]["o"]
        signed=lambda x:side*(x/px-1)*10000
        favorable=[max(signed(b["h"]),signed(b["l"])) for b in bars]
        adverse=[min(signed(b["h"]),signed(b["l"])) for b in bars]
        return dict(entry_price=px,exit_price=bars[-1]["c"],return_bps=signed(bars[-1]["c"]),
            mfe_bps=max(0,max(favorable)),mae_bps=min(0,min(adverse)),
            mfe_bar=1+favorable.index(max(favorable)))
    for h in horizons:
        samples=[]; until=-1; missing=overlap=0
        for e in sorted(events,key=lambda e:e["time"]):
            t=((e["time"]+HOUR-1)//HOUR+delay_hours)*HOUR
            end=t+h*HOUR
            if t<until: overlap+=1; continue
            w=window(t,h,e["side"])
            if w is None: missing+=1; continue
            # Nonoverlapping historical same-weekday/hour controls.
            shift=max(1,(h+167)//168)*168*HOUR
            controls=[window(t-shift,h,e["side"])]
            c=[x["return_bps"] for x in controls if x is not None]
            samples.append(dict(entry=e["time"],side=e["side"],execution=t,signal=e,
                delay_minutes=(t-e["time"])/60000,**w,
                net_bps=w["return_bps"]-cost_bps,control_bps=mean(c) if c else None))
            until=end
        out[str(h)]=dict(**summarize(samples),missing=missing,overlap_excluded=overlap,
            long=summarize([s for s in samples if s["side"]==1]),
            short=summarize([s for s in samples if s["side"]==-1]),samples=samples)
    return out

def report(store,wallets=None,cost_bps=19,delays=(0,1,2,4),min_add_pct=25,min_add_usd=100000):
    candles=load(store)
    if not candles: raise RuntimeError("No cached BTC 1h candles. Run market-data --allow-network first.")
    rows=[]
    for w in store.wallets() if wallets is None else wallets:
        raw=store.get("wallet:"+w)
        if raw is None:
            rows.append(dict(wallet=w,status="NO_WALLET_CACHE")); continue
        e=entries(raw["fills"],"BTC")
        adds=expansion_events(raw["fills"],min_pct=min_add_pct,min_usd=min_add_usd)
        rows.append(dict(wallet=w,observed_entries=len(e),observed_expansions=len(adds),expansions=adds,
            expansion_study_by_extra_delay_hours={str(d):forward_study(adds,candles,delay_hours=d,cost_bps=cost_bps) for d in delays},
            coverage_verified=False,
            client_fill_cap_reached=len(raw["fills"])>=10000,entries=e,
            study_by_extra_delay_hours={str(d):forward_study(e,candles,delay_hours=d,cost_bps=cost_bps) for d in delays}))
    return dict(coin="BTC",interval="1h",source="Hyperliquid perpetual",cost_bps=cost_bps,
        expansion_config=dict(min_pct=min_add_pct,min_usd=min_add_usd,confirmation="hour_end"),
        cached_candles=len(candles),first_candle=min(candles),last_candle=max(candles),
        limitations=["Descriptive event study, not proof of prediction or insider information.",
            "Entry uses next hourly open plus extra delay; funding and slippage excluded.",
            "Missing candles are excluded, not interpolated. MFE and MAE do not imply intrabar ordering.",
            "Historical same-side controls are not matched for volatility; no significance test.",
            "Wallet histories unverified; selecting best horizon retrospectively risks overfitting.",
            "Expansion signals are confirmed at hour end. Separate opening and expansion studies may overlap; repeated additions to one position are correlated.",
            "Exposure thresholds are exploratory, not optimized. Adverse flag uses reconstructed entry basis only when known."],wallets=rows)
