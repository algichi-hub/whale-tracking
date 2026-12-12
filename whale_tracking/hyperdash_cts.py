"""Official CTS evidence, never a replacement for the local scoring model."""
from datetime import datetime,timezone
from hashlib import sha256
from math import isfinite
import re
import json
from .neon_store import stamp
from .core import address
from .hyperdash_client import ROUTES,BudgetError,Incomplete
SOURCE="hyperdash"
DAY=86400000
def score_value(v):
    if isinstance(v,bool) or v is None: raise ValueError("Invalid score")
    try: x=float(v)
    except (ValueError,TypeError,OverflowError) as e: raise ValueError("Invalid score") from e
    if not isfinite(x) or not 0<=x<=100: raise ValueError("Score outside 0..100")
    return x
def asof_ms(v, *, allow_day=False):
    if v is None:return None
    if type(v) is int and v>0:return v
    if isinstance(v,str):
        if allow_day and re.fullmatch(r"\d{4}-\d{2}-\d{2}",v):
            return int(datetime.fromisoformat(v).replace(tzinfo=timezone.utc).timestamp()*1000)
        d=datetime.fromisoformat(v.replace("Z","+00:00"))
        if d.tzinfo is not None:return int(d.timestamp()*1000)
    raise ValueError("Invalid as_of timestamp")
def parse(payload,wallet):
    wallet=address(wallet)
    meta={}
    if isinstance(payload,list): rows=payload
    elif isinstance(payload,dict):
        meta=payload.get("meta") or {}
        if not isinstance(meta,dict) or meta.get("truncated") or payload.get("truncated"): raise ValueError("Truncated or invalid score response")
        if meta.get("sample") is True:raise ValueError("Sample is not official evidence")
        if payload.get("has_more") or payload.get("next_cursor") or meta.get("next_cursor"): raise Incomplete("Unexpected CTS pagination")
        rows=payload.get("data",payload.get("rows"))
        if isinstance(rows,dict):rows=rows.get("rows")
    else: raise ValueError("Unknown score envelope")
    mw=meta.get("address",meta.get("wallet"))
    if mw is not None and address(mw)!=wallet:raise ValueError("Wrong wallet metadata")
    if not isinstance(rows,list) or len(rows)>1:raise ValueError("Expected zero or one score row")
    if not rows:return None
    r=rows[0]
    if not isinstance(r,dict):raise ValueError("Invalid score row")
    w=r.get("address",r.get("wallet"))
    if w is not None and address(w)!=wallet:raise ValueError("Wrong wallet")
    days=r.get("window_days",90)
    if type(days) is not int or days!=90:raise ValueError("Unexpected score window")
    score=score_value(r.get("score",r.get("copy_score")))
    components=r.get("components",r.get("factors"))
    inputs=r.get("inputs",{})
    flat=components is None and "copy_score" in r
    if flat:
        keys=("skill","quality","activity","consistency","replicability","gate","pnl_factor","drawdown_factor","volatility_factor")
        if not all(k in r for k in ("quality","consistency","replicability")):raise ValueError("Unknown flat score schema")
        components={k:r[k] for k in keys if k in r}
        for v in components.values():
            if isinstance(v,bool) or not isfinite(float(v)):raise ValueError("Invalid factor")
        inputs={k:v for k,v in r.items() if k not in keys and k not in ("copy_score","as_of","address","wallet")}
        inputs["as_of_precision"]="day" if isinstance(r.get("as_of"),str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}",r["as_of"]) else "timestamp"
    if not isinstance(components,dict) or not components or not isinstance(inputs,dict):raise ValueError("Unknown score component schema")
    t=asof_ms(r.get("as_of"),allow_day=flat)
    # Canonical row identity preserves revisions and avoids repeated observations of identical data.
    digest=sha256(json.dumps(r,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    return dict(wallet=wallet,digest=digest,score=score,components=components,inputs=inputs,as_of=t,raw=r)
def save(store,row):
    if row is None:return False
    with store.db.transaction():
        result=store.db.execute("""INSERT INTO whale.official_copy_scores(address,source,digest,as_of,window_days,score,components,inputs,raw)
            VALUES (%s,%s,%s,%s,90,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING digest""",
            (row["wallet"],SOURCE,row["digest"],stamp(row["as_of"]) if row["as_of"] is not None else None,row["score"],store.json(row["components"]),store.json(row["inputs"]),store.json(row["raw"]))).fetchone()
        return result is not None
def acquire(store,client,wallet,estimate):
    # Fail closed until the HTTP endpoint contract is verified.
    if "official_cts" not in ROUTES:raise BudgetError("Official CTS HTTP route not verified")
    before=client.requests
    payload=client.page("official_cts",wallet,{},estimate=estimate,ttl_seconds=DAY//1000)
    row=parse(payload,wallet)
    return dict(inserted=save(store,row),available=row is not None,http_requests=client.requests-before)
def latest(store,wallet):
    row=store.db.execute("""SELECT score,as_of,observed_at,components,inputs,digest FROM whale.official_copy_scores
        WHERE address=%s AND source=%s ORDER BY as_of DESC NULLS LAST,observed_at DESC LIMIT 1""",(wallet,SOURCE)).fetchone()
    if not row:return None
    v,t,o,c,i,d=row
    return dict(score=float(v),as_of=int(t.timestamp()*1000) if t else None,observed_at=int(o.timestamp()*1000),components=c,inputs=i,digest=d)
def compare(local,official,end):
    result=dict(local_score=local.get("score"),local_provisional=local.get("provisional_points"),
        local_coverage=local.get("coverage_pct"),local_verified_coverage=local.get("verified_coverage_pct"),
        local_bounds=[local.get("lower_bound"),local.get("upper_bound")],official_score=None,
        delta=None,status="NO_OFFICIAL_DATA",reasons=[],comparable_components={})
    if official is None:return result
    result["official_score"]=official["score"]
    result["official_as_of"]=official.get("as_of")
    t=official.get("as_of")
    day_precision=official.get("inputs",{}).get("as_of_precision")=="day"
    if day_precision:result["reasons"].append("provider_cutoff_day_precision")
    if t is None:result["reasons"].append("provider_cutoff_unknown")
    elif t!=end:result["reasons"].append("different_window_cutoffs")
    if local.get("score") is None or local.get("status")!="COMPLETE" or local.get("verified_coverage_pct")!=100:
        result["reasons"].append("local_score_provisional")
    # Provider and local model definitions differ even with equal dates and coverage.
    result["reasons"].append("different_model_weights_and_scope")
    if not day_precision and t==end and local.get("score") is not None and local.get("status")=="COMPLETE" and local.get("verified_coverage_pct")==100:
        result["delta"]=official["score"]-local["score"]
        result["status"]="DESCRIPTIVE_ONLY"
    else:result["status"]="NOT_COMPARABLE"
    for k in sorted(set(local.get("components",{})) & set(official.get("components",{}))):
        result["comparable_components"][k]={"local":local["components"][k],"official":official["components"][k],"equivalence_verified":False}
    return result
