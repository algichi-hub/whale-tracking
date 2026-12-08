"""Conservative hourly fixed-horizon signal replication, not full wallet mirroring."""
from .market_data import HOUR

def simulate(events,candles,cfg):
    cash=cfg["capital"]; peak=cash; dd=0; until=-1; trades=[]; skipped={}
    def skip(reason): skipped[reason]=skipped.get(reason,0)+1
    for e in sorted(events,key=lambda e:e["time"]):
        t=((e["time"]+HOUR-1)//HOUR+cfg["delay_hours"])*HOUR
        if t<until: skip("overlap"); continue
        h=cfg["horizon_hours"]; bars=[candles.get(t+i*HOUR) for i in range(h)]
        if any(b is None for b in bars): skip("missing_candles"); continue
        margin=cash*cfg["allocation"]; notional=margin*cfg["leverage"]
        if notional<cfg["min_order"]: skip("minimum_order"); continue
        side=e["side"]; px=bars[0]["o"]; fee=notional*(cfg["cost_bps"]+2*cfg["slippage_bps"])/10000
        # Simplified isolated margin, fixed maintenance rate, adverse funding assumption.
        liq=max(0,(1/cfg["leverage"]-cfg["maintenance_margin"])-fee/notional)
        stop=cfg["stop_pct"]/100; take=cfg["take_pct"]/100
        ret=0; reason="horizon"; liquidation=False
        for i,b in enumerate(bars,1):
            funding=cfg["funding_bps_8h"]*i/8/10000
            threshold=max(0,liq-funding)
            signed=lambda p:side*(p/px-1)
            lo=min(signed(b["l"]),signed(b["h"])); hi=max(signed(b["l"]),signed(b["h"]))
            op=signed(b["o"])
            # Adverse-first convention when both barriers touched in one candle.
            if lo<=-threshold and (threshold<=stop or op<=-threshold):
                ret=-threshold; reason="liquidation"; liquidation=True; break
            if lo<=-stop:
                ret=min(-stop,op); reason="stop"; break
            if hi>=take:
                ret=take; reason="take"; break
            ret=signed(b["c"])
        pnl=-margin if liquidation else max(-margin,notional*(ret-funding)-fee)
        cash+=pnl; peak=max(peak,cash); dd=max(dd,(peak-cash)/peak)
        until=t+i*HOUR
        trades.append(dict(time=t,side=side,exit_time=until,reason=reason,pnl=pnl,equity=cash,notional=notional))
    return dict(initial=cfg["capital"],final=cash,pnl=cash-cfg["capital"],closed_equity_drawdown=dd,
        trades=trades,skipped=skipped,liquidations=sum(t["reason"]=="liquidation" for t in trades),
        limitations=["Signal replication only, not proportional wallet mirroring.","Fixed assumed fees, funding and slippage; no exchange-specific liquidation model.","Hourly OHLC adverse-first barrier convention; drawdown measured at closed trades only."])
