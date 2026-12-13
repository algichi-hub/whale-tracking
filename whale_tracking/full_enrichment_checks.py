"""Conservative admission to bulk acquisition; independent of KPI approval."""
import json
from hashlib import sha256
from datetime import datetime,timezone
DAY=86400000
def historical_coverage(dataset,q,end,depth=88):
    from .full_quote_diagnostics import HISTORICAL
    if dataset not in HISTORICAL and not dataset.startswith("l1_"):return None
    if dataset=="pnl_calendar":
        target=end//DAY*DAY-(depth+1)*DAY
        start=int(datetime.fromisoformat(q["from"]).replace(tzinfo=timezone.utc).timestamp()*1000)
        stop=int(datetime.fromisoformat(q["to"]).replace(tzinfo=timezone.utc).timestamp()*1000)+DAY
        target_end=end//DAY*DAY
    else:
        target=end-depth*DAY;target_end=end
        start=q["start_time"];stop=q["end_time"]+1
    return dict(target_start_ms=target,target_end_ms=target_end,requested_start_ms=start,requested_end_ms=stop,
        outside_request_ms=[[a,b] for a,b in ((target,start),(stop,target_end)) if a<b],
        coverage_verified=False,approved=False,quality="REQUEST_SCOPE_ONLY",target_depth_days=depth)
def guard_history(dataset,q,now_ms):
    from .full_quote_diagnostics import HISTORICAL
    if dataset not in HISTORICAL and not dataset.startswith("l1_"):return
    start=int(datetime.fromisoformat(q["from"]).replace(tzinfo=timezone.utc).timestamp()*1000) if dataset=="pnl_calendar" else q["start_time"]
    if start<now_ms-90*DAY+3600000:
        raise ValueError("Pinned range approaches or exceeds rolling history limit; no automatic shift")
def summarize(plan):
    groups={}
    for x in plan:
        g=groups.setdefault(x["dataset"],dict(requests=0,replay=0,unquoted=0,new_max=0,errors=[]))
        g["requests"]+=1
        if x["replay"]:g["replay"]+=1
        elif x["ceiling"] is None:g["unquoted"]+=1
        else:g["new_max"]+=x["ceiling"]
        e=x.get("quote_error")
        if e and e not in g["errors"]:g["errors"].append(e)
    return groups
def record(store,sid,x,kind,details):
    digest=sha256(json.dumps(details,sort_keys=True,separators=(",",":"),default=str).encode()).hexdigest()
    store.db.execute("""INSERT INTO whale.full_enrichment_checks(snapshot_id,dataset,request_hash,check_kind,details,digest)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (sid,x["dataset"],x["hash"],kind,store.json(details),digest))
def pilot_ok(store,sid,x):
    return bool(store.db.execute("""SELECT EXISTS(SELECT 1 FROM whale.full_enrichment_checks
        WHERE snapshot_id=%s AND dataset=%s AND request_hash=%s AND check_kind='pilot'
        AND ((details->>'status'='PARSED' AND details->>'contract_version'='1') OR
        (dataset='equity_history' AND details->>'status'='RECOVERY_PARSED' AND details->>'contract_version'='2'
         AND details->>'acquisition_exhausted'='true' AND details->>'address'=%s)))""",(sid,x["dataset"],x["hash"],x.get("address"))).fetchone()[0])
def pilot_candidates(plan):
    # One deterministic admitted wallet per dataset, all its requested segments.
    chosen={}
    for x in plan:chosen.setdefault(x["dataset"],x["address"])
    return [x for x in plan if x["address"]==chosen[x["dataset"]]]

def response_rows(payload):
    rows=payload if isinstance(payload,list) else payload.get("data",payload.get("rows"))
    if isinstance(rows,dict):rows=rows.get("rows",rows.get("data"))
    if not isinstance(rows,list):raise ValueError("Unverified row envelope")
    return rows

def guard_url(url,now_ms):
    from urllib.parse import urlsplit,parse_qsl
    p=urlsplit(url)
    q=dict(parse_qsl(p.query))
    if "start_time" in q:guard_history("equity_history",{"start_time":int(q["start_time"])},now_ms)
    if "from" in q:guard_history("pnl_calendar",q,now_ms)
