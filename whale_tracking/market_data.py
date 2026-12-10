"""Hourly BTC perpetual candles, cached incrementally in local SQLite."""
import json
import time
from math import isfinite
from urllib.request import Request, urlopen
from .network import RateLimiter,request_json

HOUR=3600000
DAY=24*HOUR
SOURCE="hyperliquid:BTC:1h"

def init(store):
    store.db.execute("CREATE TABLE IF NOT EXISTS market_candles (source TEXT NOT NULL, open_time INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(source,open_time))")

def load(store,start=None,end=None):
    now=int(time.time()*1000)//HOUR*HOUR
    start=0 if start is None else start
    end=now if end is None else min(end,now)
    if hasattr(store,'load_candles'): return store.load_candles(start,end)
    init(store)
    return {t:json.loads(p) for t,p in store.db.execute("SELECT open_time,payload FROM market_candles WHERE source=? AND open_time>=? AND open_time<? ORDER BY open_time",(SOURCE,start,end))}

def validate(row):
    t=int(row["t"])
    if t%HOUR or row.get("s","BTC")!="BTC" or row.get("i","1h")!="1h":
        raise ValueError("Unexpected candle identity")
    if int(row.get("T",t+HOUR-1)) not in (t+HOUR-1,t+HOUR):
        raise ValueError("Unexpected candle end")
    p={k:float(row[k]) for k in ("o","h","l","c","v")}
    if not all(isfinite(x) for x in p.values()) or min(p[k] for k in ("o","h","l","c"))<=0 or p["v"]<0 or p["l"]>min(p["o"],p["c"]) or p["h"]<max(p["o"],p["c"]):
        raise ValueError("Invalid OHLCV")
    return t,p

def ranges(missing,limit=1000):
    if not missing: return
    a=b=missing[0]
    for t in missing[1:]:
        if t!=b+HOUR or (t-a)//HOUR>=limit:
            yield a,b+HOUR
            a=t
        b=t
    yield a,b+HOUR

def request(start,end,limiter=None):
    payload={"type":"candleSnapshot","req":{"coin":"BTC","interval":"1h","startTime":start,"endTime":end-1}}
    return request_json(payload,limiter or RateLimiter(),opener=urlopen)

def sync(store,days=120,allow_network=False,now=None):
    if not 1<=days<=200: raise ValueError("days must be 1..200")
    end=int(time.time()*1000 if now is None else now)//HOUR*HOUR
    start=end-days*DAY
    cached=load(store,start,end)
    missing=[t for t in range(start,end,HOUR) if t not in cached]
    calls=0
    if allow_network:
        for a,b in ranges(missing):
            rows=request(a,b,store.limiter); calls+=1
            if not isinstance(rows,list): raise ValueError("Unexpected candle response")
            valid={}
            for row in rows:
                t,p=validate(row)
                if a<=t<b and t<end: valid[t]=p
            if hasattr(store,"save_candles"):
                store.save_candles(valid)
            else:
                with store.db:
                    store.db.executemany("INSERT OR REPLACE INTO market_candles VALUES (?,?,?)",[(SOURCE,t,json.dumps(p)) for t,p in valid.items()])
            cached.update(valid)
    return {"source":SOURCE,"start_ms":start,"end_ms":end,"expected":days*24,"available":len(cached),"missing":days*24-len(cached),"network_calls":calls}
