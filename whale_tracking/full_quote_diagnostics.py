"""Zero-credit diagnostics. Segmentation is explicit, never a way around entitlement."""
from datetime import datetime,timezone,date,timedelta
from urllib.error import HTTPError,URLError
import os,json
from .hyperdash_client import quote,request_spec,BudgetError
DAY=86400000
PROBE_DEPTHS=(1,7,14,30,60,88,90)
DEPTHS=tuple(range(1,91))
HISTORICAL=("equity_history","completed_trades","pnl_calendar")
def error_details(exc):
    out={"message":str(exc)}
    if isinstance(exc,HTTPError):
        out["http_status"]=exc.code
        try:
            body=exc.read(16385)
            out["body_truncated"]=len(body)>16384
            body=body[:16384].decode("utf-8","replace")
            key=os.environ.get("HYPERDASH_API_KEY")
            if key:body=body.replace(key,"[REDACTED]")
            out["body"]=body
            try:out["json"]=json.loads(body)
            except ValueError:pass
        except Exception:out["body_unavailable"]=True
        for name in ("X-Request-Id","Retry-After","Content-Type"):
            value=exc.headers.get(name) if exc.headers else None
            if value:out[name]=value
    return out
def probe(route,wallet,params,quoter=quote):
    try:return {"ceiling":quoter(request_spec(route,wallet,params)[0]),"error":None}
    except (BudgetError,ValueError,URLError,TimeoutError) as exc:
        return {"ceiling":None,"error":error_details(exc)}
def history_params(dataset,start,end):
    if end<=start:raise ValueError("Empty historical segment")
    if dataset=="pnl_calendar":
        return {"from":datetime.fromtimestamp(start/1000,timezone.utc).date().isoformat(),
                "to":datetime.fromtimestamp((end-1)/1000,timezone.utc).date().isoformat()}
    return {"start_time":start,"end_time":end-1,"limit":(end-start+3599999)//3600000 if dataset=="equity_history" else 100}
def intervals(dataset,end,depth=90,segment=90):
    if depth not in DEPTHS or segment not in DEPTHS:raise ValueError("Unsupported depth")
    if dataset not in HISTORICAL:raise ValueError("Unsupported history")
    if dataset=="pnl_calendar":
        end=end//DAY*DAY
        start=end-(depth+1)*DAY
    else:start=end-depth*DAY
    # Fixed disjoint half-open windows, oldest first; no sliding retry.
    while start<end:
        stop=min(end,start+segment*DAY)
        yield history_params(dataset,start,stop)
        start=stop
def diagnostics(wallet,end,quoter=quote):
    results=[]
    for ds in HISTORICAL:
        for depth in PROBE_DEPTHS:
            q=list(intervals(ds,end,depth,90))[0]
            # For PnL the extra baseline is included in this single diagnostic request.
            if ds=="pnl_calendar":
                q=history_params(ds,end//DAY*DAY-(depth+1)*DAY,end//DAY*DAY)
            results.append(dict(dataset=ds,depth_days=depth,position="recent",params=q,**probe(ds,wallet,q,quoter)))
        # Oldest week isolates lookback entitlement vs maximum request span.
        if ds=="pnl_calendar":old=end//DAY*DAY-91*DAY
        else:old=end-90*DAY
        q=history_params(ds,old,old+7*DAY)
        results.append(dict(dataset=ds,depth_days=7,position="oldest",params=q,**probe(ds,wallet,q,quoter)))
    return results
