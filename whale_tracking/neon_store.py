"""Normalized PostgreSQL backend. No local database and no duplicate raw fill blobs."""
import os
from datetime import datetime, timezone
from decimal import Decimal
from .core import address
from .network import RateLimiter

def connect_verified(dsn, resilience=None, **kwargs):
    from .resilience import policy
    p=policy(resilience)
    import certifi
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    ca=conninfo_to_dict(dsn).get("sslrootcert") or os.environ.get("PGSSLROOTCERT") or certifi.where()
    return psycopg.connect(dsn,sslmode="verify-full",sslrootcert=ca,connect_timeout=p["connect_timeout_seconds"],keepalives=p["keepalives"],keepalives_idle=p["keepalives_idle"],keepalives_interval=p["keepalives_interval"],keepalives_count=p["keepalives_count"],**kwargs)

def stamp(ms):
    return datetime.fromtimestamp(int(ms)/1000, timezone.utc)

def fill_record(wallet, f):
    if f.get("tid") is None or f.get("side") not in ("B","A"):
        raise ValueError("Invalid execution identity or side")
    return (address(wallet),"hyperliquid",f["coin"],str(f["tid"]),stamp(f["time"]),
        "buy" if f["side"]=="B" else "sell",Decimal(str(f["sz"])),Decimal(str(f["px"])),
        Decimal(str(f["startPosition"])),Decimal(str(f.get("closedPnl",0))),
        Decimal(str(f.get("fee",0))),str(f["oid"]) if f.get("oid") is not None else None,
        f.get("dir"),f.get("feeToken","USDC"))

def fill_dict(row):
    market,tid,t,side,sz,px,start,pnl,fee,oid,direction,token=row
    f=dict(coin=market,tid=int(tid),time=int(t.timestamp()*1000),side="B" if side=="buy" else "A",
        sz=str(sz),px=str(px),startPosition=str(start),closedPnl=str(pnl),fee=str(fee),
        feeToken=token or "USDC")
    if oid is not None: f["oid"]=int(oid)
    if direction is not None: f["dir"]=direction
    return f

class NeonStore:
    def __init__(self, dsn=None, network=None, resilience=None):
        from psycopg.types.json import Jsonb
        dsn=dsn or os.environ.get("WHALE_DATABASE_URL") or os.environ.get("DATABASE_URL")
        if not dsn: raise RuntimeError("WHALE_DATABASE_URL is required")
        self.db=connect_verified(dsn,resilience=resilience,autocommit=True)
        self.json=Jsonb
        self.limiter=RateLimiter(**(network or {}))
        self.cache={}
    def close(self):
        self.db.close()
    def add(self,wallet):
        self.db.execute("INSERT INTO whale.wallets(address) VALUES (%s) ON CONFLICT DO NOTHING",(address(wallet),))
    def wallets(self):
        return [r[0] for r in self.db.execute("SELECT address FROM whale.active_wallets ORDER BY address")]
    def _fills(self,wallet,start=None,end=None):
        sql="""SELECT market,fill_id,executed_at,side,size,price,start_position,closed_pnl_usd,fee_usd,order_id,direction,fee_token
            FROM whale.fills WHERE address=%s AND source='hyperliquid'"""
        args=[address(wallet)]
        if start is not None: sql+=" AND executed_at >= %s"; args.append(stamp(start))
        if end is not None: sql+=" AND executed_at <= %s"; args.append(stamp(end))
        return [fill_dict(r) for r in self.db.execute(sql+" ORDER BY executed_at,market,fill_id",args)]
    def _write_fills(self,wallet,fills):
        self.add(wallet)
        with self.db.cursor() as cur:
            cur.executemany("""INSERT INTO whale.fills(address,source,market,fill_id,executed_at,side,size,price,start_position,closed_pnl_usd,fee_usd,order_id,direction,fee_token)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(address,source,market,fill_id) DO NOTHING""",
                [fill_record(wallet,f) for f in fills])
    def order_evidence(self,wallet,start,end):
        rows=self.db.execute("""SELECT market,order_id,max(executed_at) FROM whale.fills
            WHERE address=%s AND source='hyperliquid' AND executed_at BETWEEN %s AND %s
              AND market NOT LIKE '@%%' AND market NOT LIKE '#%%' AND market NOT LIKE '%%/%%'
            GROUP BY market,order_id""",(address(wallet),stamp(start),stamp(end)))
        orders={}; unknown=None
        for market,oid,t in rows:
            ms=int(t.timestamp()*1000)
            if oid is None: unknown=ms if unknown is None else max(unknown,ms)
            else: orders[(market,str(oid))]=ms
        return orders,unknown

    def load_order_progress(self,wallet):
        row=self.db.execute("SELECT metadata->'prefilter_v3' FROM whale.collection_progress WHERE address=%s",(address(wallet),)).fetchone()
        return row[0] if row and row[0] else {}

    def save_order_progress(self,wallet,progress):
        with self.db.transaction():
            self.add(wallet)
            self.db.execute("""INSERT INTO whale.collection_progress(address,metadata)
                VALUES (%s,jsonb_build_object('prefilter_v3',%s::jsonb))
                ON CONFLICT(address) DO UPDATE SET
                metadata=whale.collection_progress.metadata || excluded.metadata,updated_at=now()""",
                (address(wallet),self.json(progress)))

    def load_prefilter_progress(self,wallet):
        row=self.db.execute("SELECT metadata->'prefilter_v2' FROM whale.collection_progress WHERE address=%s",(address(wallet),)).fetchone()
        return row[0] if row and row[0] else {}

    def save_prefilter_page(self,wallet,fills,progress):
        # Atomic: never advance the cursor without committing the corresponding fills.
        with self.db.transaction():
            self._write_fills(wallet,fills)
            self.db.execute("""INSERT INTO whale.collection_progress(address,metadata)
                VALUES (%s,jsonb_build_object('prefilter_v2',%s::jsonb))
                ON CONFLICT(address) DO UPDATE SET
                metadata=whale.collection_progress.metadata || excluded.metadata,updated_at=now()""",
                (address(wallet),self.json(progress)))

    def capture_margins(self,wallet,state,fills,allow_network=False):
        from .margin_history import observations
        from .core import free_request
        import time
        self.add(wallet)
        states=[("",state)]
        for dex in sorted({f["coin"].split(":",1)[0] for f in fills if ":" in f["coin"]}):
            states.append((dex,free_request(self,{"type":"clearinghouseState","user":wallet,"dex":dex},allow_network,ttl=0)))
        rows=[]
        for dex,s in states:
            # Use server observation time, never the rounded fill-window end.
            t=s.get("time")
            if t is None: continue
            for o in observations(s,t,dex):
                rows.append((address(wallet),stamp(o["time"]),o["coin"],o["margin_usd"]))
        with self.db.transaction(),self.db.cursor() as cur:
            cur.executemany("""INSERT INTO whale.position_margin_history(address,observed_at,market,margin_usd)
                VALUES (%s,%s,%s,%s) ON CONFLICT(address,observed_at,market) DO NOTHING""",rows)
    def margin_history(self,wallet,start,end):
        return [dict(time=int(t.timestamp()*1000),coin=c,margin_usd=float(m) if m is not None else None) for t,c,m in self.db.execute("""SELECT observed_at,market,margin_usd FROM whale.position_margin_history WHERE address=%s AND observed_at BETWEEN %s AND %s ORDER BY observed_at,market""",(address(wallet),stamp(start),stamp(end)))]
    def put(self,key,payload):
        import time
        if key.startswith("fills_archive:"):
            with self.db.transaction(): self._write_fills(key.split(":",1)[1],payload)
        elif key.startswith("wallet:"):
            w=key.split(":",1)[1]; meta={k:v for k,v in payload.items() if k not in ("fills","historical_position_margins")}
            with self.db.transaction():
                self._write_fills(w,payload["fills"])
                self.db.execute("""INSERT INTO whale.wallet_collection(address,window_start_ms,window_end_ms,metadata)
                    VALUES (%s,%s,%s,%s) ON CONFLICT(address) DO UPDATE SET
                    window_start_ms=excluded.window_start_ms,window_end_ms=excluded.window_end_ms,
                    metadata=excluded.metadata,updated_at=now()
                    WHERE excluded.window_end_ms>=whale.wallet_collection.window_end_ms""",
                    (w,payload["start"],payload["end"],self.json(meta)))
        elif key.startswith("collect_checkpoint:"):
            w=key.split(":",1)[1]
            with self.db.transaction():
                self.add(w)
                meta=dict(payload or {})
                if "fills" in meta:
                    fs=meta.pop("fills"); self._write_fills(w,fs)
                    meta["fill_ids"]=[[f["coin"],str(f["tid"])] for f in fs]
                self.db.execute("""INSERT INTO whale.collection_progress(address,metadata) VALUES (%s,%s)
                    ON CONFLICT(address) DO UPDATE SET metadata=excluded.metadata || (SELECT coalesce(jsonb_object_agg(key,value),'{}'::jsonb) FROM jsonb_each(whale.collection_progress.metadata) WHERE key IN ('prefilter_v2','prefilter_v3')),updated_at=now()""",(w,self.json(meta)))
        else:
            # API response cache is process-local; never store duplicate JSON in Neon.
            self.cache[key]=(time.time(),payload)
    def get(self,key,max_age=None):
        import time
        if key.startswith("fills_archive:"):
            return self._fills(key.split(":",1)[1])
        if key.startswith(("wallet:","wallet_meta:")):
            w=key.split(":",1)[1]
            row=self.db.execute("SELECT window_start_ms,window_end_ms,metadata FROM whale.wallet_collection WHERE address=%s",(w,)).fetchone()
            if row is None:return None
            if key.startswith("wallet_meta:"): return dict(row[2],start=row[0],end=row[1])
            from .hyperdash_equity import load, HOUR
            raw=dict(row[2],fills=self._fills(w,row[0],row[1]),historical_position_margins=self.margin_history(w,row[0],row[1]))
            approved=self.db.execute("""SELECT coalesce((value->'addresses') ? %s,false)
                FROM whale.pipeline_settings WHERE key='hyperdash_equity_approved'""",(w,)).fetchone()
            if approved and approved[0]:
                raw["hyperdash_equity_approved"]=True
                raw["hyperdash_equity"]=load(self,w,row[0]-2*HOUR,row[1])
            pnl_approved=self.db.execute("""SELECT coalesce((value->'addresses') ? %s,false)
                FROM whale.pipeline_settings WHERE key='hyperdash_pnl_approved'""",(w,)).fetchone()
            if pnl_approved and pnl_approved[0]:
                from .hyperdash_pnl import load as load_pnl,CALENDAR
                from datetime import timedelta
                end=stamp(row[1]).date()-timedelta(days=1)
                raw["hyperdash_pnl_approved"]=True
                raw["hyperdash_pnl_calendar"]=load_pnl(self,w,CALENDAR,end-timedelta(days=90),end)
            leverage_approved=self.db.execute("""SELECT coalesce((value->'addresses') ? %s,false)
                FROM whale.pipeline_settings WHERE key='hyperdash_margin_approved'""",(w,)).fetchone()
            if leverage_approved and leverage_approved[0]:
                from .hyperdash_leverage import load_positions,merge_margins
                raw["historical_position_margins"]=merge_margins(raw["historical_position_margins"],load_positions(self,w,row[0],row[1]))
            return raw
        if key.startswith("collect_checkpoint:"):
            w=key.split(":",1)[1]
            row=self.db.execute("SELECT metadata FROM whale.collection_progress WHERE address=%s",(w,)).fetchone()
            if not row or not row[0]:return None
            meta=dict(row[0]); meta.pop("prefilter_v2",None); meta.pop("prefilter_v3",None)
            if not meta:return None
            ids={tuple(x) for x in meta.pop("fill_ids",[])}
            meta["fills"]=[f for f in self._fills(w,meta["start"],meta["end"]) if (f["coin"],str(f["tid"])) in ids]
            return meta
        item=self.cache.get(key)
        return item[1] if item and (max_age is None or time.time()-item[0]<=max_age) else None
    def market_catalog(self,end):
        # One read per distinct evaluation cutoff, no provider calls.
        if not hasattr(self,"_taxonomy_cache"): self._taxonomy_cache={}
        if end not in self._taxonomy_cache:
            from .market_catalog import load
            exists=self.db.execute("SELECT to_regclass('whale.market_taxonomy') IS NOT NULL").fetchone()[0]
            self._taxonomy_cache[end]=load(self,end) if exists else {}
        return self._taxonomy_cache[end]
    def load_candles(self,start,end):
        rows=self.db.execute("""SELECT opened_at,open,high,low,close,volume FROM whale.market_candles
            WHERE source='hyperliquid' AND market='BTC' AND interval_seconds=3600 AND opened_at >= %s AND opened_at < %s ORDER BY opened_at""",(stamp(start),stamp(end)))
        return {int(t.timestamp()*1000):dict(zip("ohlcv",map(float,vals))) for t,*vals in rows}
    def save_candles(self,values):
        with self.db.transaction(),self.db.cursor() as cur:
            cur.executemany("""INSERT INTO whale.market_candles(source,market,interval_seconds,opened_at,open,high,low,close,volume)
                VALUES ('hyperliquid','BTC',3600,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(source,market,interval_seconds,opened_at) DO UPDATE SET
                open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,volume=excluded.volume""",
                [(stamp(t),*(p[k] for k in "ohlcv")) for t,p in values.items()])
    def save_evaluation(self,wallet,end,days,scope,profile,version,result):
        self.db.execute("""INSERT INTO whale.evaluation_results(wallet_id,window_end_ms,window_days,scope,profile,model_version,result)
            SELECT wallet_id,%s,%s,%s,%s,%s,%s FROM whale.wallets WHERE address=%s
            ON CONFLICT(wallet_id,window_end_ms,window_days,scope,profile,model_version) DO UPDATE SET
            result=excluded.result,evaluated_at=now()""",(end,days,scope,profile,version,self.json(result),address(wallet)))
