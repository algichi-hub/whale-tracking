"""Supplementary market-scope statistics, without altering native CTS."""
from .core import reconstruct,native_fill
from .advanced import close_orders,stats
from .sizing_metrics import perp
from statistics import median
from .market_catalog import classified_stats
from .discipline import discipline
DAY=86400000

def scoped_metrics(raw):
    out=[]
    for days in (30,60,90):
        for scope in ("native","hip3","all_perps"):
            def include(f):
                c=f["coin"]
                return perp(c) and (scope=="all_perps" or (":" in c)==(scope=="hip3"))
            fs=[f for f in raw["fills"] if include(f) and raw["end"]-days*DAY<=int(f["time"])<=raw["end"]]
            # Non-USDC fees cannot be assumed to have dollar value.
            usable=[f for f in fs if f.get("feeToken","USDC")=="USDC"]
            orders=close_orders(usable,include_hip3=True)
            trades,adds,unknown=reconstruct(fs,include) if len(usable)==len(fs) else ([],[],None)
            st=stats(orders)
            out.append(dict(window_days=days,scope=scope,fill_count=len(fs),
                order_count=len({(f["coin"],f.get("oid",f["tid"])) for f in fs}),
                close_statistics=st if len(usable)==len(fs) else None,
                asset_statistics={c:stats([o for o in orders if o["coin"]==c]) for c in sorted({o["coin"] for o in orders})} if len(usable)==len(fs) else None,
                completed_cycles=len(trades) if unknown is not None else None,
                median_hold_hours=median((t["close"]-t["open"])/3600000 for t in trades) if trades else None,
                adverse_ratio=sum(a["adverse"] for a in adds)/len(adds) if adds else None,
                unknown_openings=unknown,non_usdc_fills=len(fs)-len(usable),
                coverage_verified=bool(raw.get("coverage_verified")) and raw["start"]<=raw["end"]-days*DAY,
                classified_statistics=classified_stats(orders,raw.get("market_catalog",{}),raw["end"]) if len(usable)==len(fs) else None,
                taxonomy_asof_ms=raw["end"],
                discipline=discipline([f for f in raw['fills'] if include(f)],raw['end']-days*DAY,raw['end']),
                predictive_scope="BTC only; existing models unchanged"))
    return out
