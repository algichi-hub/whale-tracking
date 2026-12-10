"""Offline analysis of cached native perpetual fills and portfolio snapshots."""
from collections import defaultdict
from datetime import datetime, timezone
from math import sqrt
from statistics import median

DAY = 86400000

def utc(t):
    return datetime.fromtimestamp(t/1000, timezone.utc).isoformat()

def close_orders(fills, include_hip3=False):
    orders = {}
    for f in fills:
        coin=f['coin']
        if coin.startswith(('@','#')) or '/' in coin or (':' in coin and not include_hip3):
            continue
        old=float(f['startPosition']); q=float(f['sz'])*(1 if f['side']=='B' else -1)
        if old*q>=0 or not q: continue
        if f.get('feeToken','USDC')!='USDC':
            raise ValueError('Non-USDC fee in native perp fill')
        size=min(abs(old),abs(q)); t=int(f['time'])
        key=(coin,f.get('oid',f['tid']),1 if old>0 else -1)
        o=orders.setdefault(key,dict(coin=coin,side=key[2],first=t,last=t,pnl=0.,notional=0.,fees=0.,fills=0))
        fee=float(f.get('fee',0))*size/abs(q)
        o['first']=min(t,o['first']); o['last']=max(t,o['last'])
        o['pnl']+=float(f['closedPnl'])-fee; o['fees']+=fee
        o['notional']+=size*float(f['px']); o['fills']+=1
    return sorted(orders.values(),key=lambda o:o['last'])

def stats(orders):
    p=[o['pnl'] for o in orders]; n=len(p); w=sorted((x for x in p if x>0),reverse=True); l=[-x for x in p if x<0]; g=sum(w); loss=sum(l)
    rate=len(w)/n if n else None; z=1.96
    low=(rate+z*z/(2*n)-z*sqrt(rate*(1-rate)/n+z*z/(4*n*n)))/(1+z*z/n) if n else None
    aw=g/len(w) if w else None; al=loss/len(l) if l else None
    notional=sum(o['notional'] for o in orders)
    return dict(n=n,wins=len(w),losses=len(l),flat=n-len(w)-len(l),win_rate=rate,wilson95_low=low,pnl=sum(p),profit_factor=g/loss if loss else None,avg_win=aw,avg_loss=al,payoff=aw/al if aw is not None and al else None,break_even_win_rate=al/(aw+al) if aw and al else None,expectancy=sum(p)/n if n else None,best_share=w[0]/g if g else None,top3_share=sum(w[:3])/g if g else None,pnl_without_best=sum(p)-sum(w[:1]),pnl_without_top3=sum(p)-sum(w[:3]),net_bps=sum(p)/notional*10000 if notional else None,median_close_notional=median(o['notional'] for o in orders) if n else None)

def portfolio_metrics(raw):
    result={}
    for name in ('allTime','perpAllTime','perpMonth','month'):
        x=dict(raw['portfolio']).get(name,{})
        eq={int(t):float(v) for t,v in x.get('accountValueHistory',[])}; pn={int(t):float(v) for t,v in x.get('pnlHistory',[])}
        points=sorted((t,eq[t],pn[t]) for t in eq.keys()&pn.keys())
        if name.endswith('AllTime') or name=='allTime': points=[p for p in points if p[0]>=raw['start']]
        if len(points)<2: continue
        peak=points[0][2]; dd=0.; positive=negative=0; flow=0.
        for a,b in zip(points,points[1:]):
            peak=max(peak,b[2]); dd=max(dd,peak-b[2]); delta=b[2]-a[2]
            positive+=delta>0; negative+=delta<0; flow+=b[1]-a[1]-delta
        result[name]=dict(first=utc(points[0][0]),last=utc(points[-1][0]),samples=len(points),pnl_change=points[-1][2]-points[0][2],equity_first=points[0][1],equity_last=points[-1][1],pnl_drawdown_usd=dd,implied_net_flow=flow,positive_intervals=positive,negative_intervals=negative)
    return result

def analyze(raw):
    orders=close_orders(raw['fills']); out=stats(orders)
    out['by_asset']={c:stats([o for o in orders if o['coin']==c]) for c in sorted({o['coin'] for o in orders})}
    out['by_side']={s:stats([o for o in orders if o['side']==v]) for s,v in [('long',1),('short',-1)]}
    out['blocks']=[dict(start=utc(raw['start']+i*30*DAY),**stats([o for o in orders if raw['start']+i*30*DAY<=o['last']<raw['start']+(i+1)*30*DAY])) for i in range(3)]
    out['portfolio']=portfolio_metrics(raw)
    state=raw['state']; m=state['marginSummary']; eq=float(m['accountValue']); ntl=float(m['totalNtlPos'])
    out['snapshot']=dict(perp_equity=eq,notional=ntl,exposure_multiple=ntl/eq if eq>0 else None,positions=[dict(coin=p['position']['coin'],size=float(p['position']['szi']),unrealized_pnl=float(p['position']['unrealizedPnl'])) for p in state['assetPositions']])
    out['coverage_verified']=False; out['client_cap']=len(raw['fills'])>=10000
    out['close_orders']=orders
    out['limitations']=['Closing order PnL includes closing fees only; excludes opening fees and funding. Orders are not independent trades.','Portfolio PnL drawdown in dollars is sampled and not percentage equity drawdown.','No independent price series or event timestamps: predictive ability not tested.','Public API history coverage unverified; blocks can be incomplete.']
    return out
