"""One-wallet recovery, separate from bulk approval. No implicit paid retries."""
import base64,json,time,math
from urllib.parse import urlsplit,parse_qsl
from urllib.error import URLError
from .hyperdash_client import request_spec,quote,PaidClient,BudgetError,Incomplete
from .full_quote_diagnostics import error_details
from .full_enrichment_checks import guard_history,record
from .four_contracts import receipt
from .durable_pages import continuation
from . import hyperdash_equity as eq

HOUR=3600000
def cursor_expiry(cursor,now_ms):
    # Observed opaque token contains an untrusted x timestamp. Advisory only.
    try:
        part=cursor.split(".",1)[0]
        obj=json.loads(base64.urlsafe_b64decode(part+"="*(-len(part)%4)))
        x=obj.get("x")
        if type(x) is int and 10**12<=x<10**13:
            return {"status":"POSSIBLY_EXPIRED" if x<=now_ms else "UNVERIFIED","hint_ms":x}
    except (ValueError,TypeError,AttributeError):pass
    return {"status":"UNKNOWN"}

def checked_quote(url,quoter=quote):
    # Never strip cursor from a quote or assume an initial-page price applies.
    q=dict(parse_qsl(urlsplit(url).query))
    try:return quoter(url)
    except URLError as exc:
        details=error_details(exc)
        details["phase"]="continuation_quote" if "cursor" in q else "initial_quote"
        details["parameters"]={k:("[REDACTED]" if k=="cursor" else v) for k,v in q.items()}
        if "cursor" in q:details["cursor_hint"]=cursor_expiry(q["cursor"],int(time.time()*1000))
        raise Incomplete(json.dumps(details,default=str)) from None

def schema_preflight(store,equity=True):
    required={"pipeline_runs":"SELECT","api_policy":"SELECT","api_requests":"SELECT,INSERT,UPDATE",
              "full_enrichment_checks":"SELECT,INSERT","enrichment_jobs":"SELECT,INSERT","enrichment_job_events":"SELECT,INSERT"}
    if equity:required["portfolio_history"]="SELECT,INSERT"
    for table,privs in required.items():
        name="whale."+table
        row=store.db.execute("SELECT to_regclass(%s)",(name,)).fetchone()
        if not row or row[0] is None:raise BudgetError("Missing "+name+"; apply migrations 004-017 manually")
        for priv in privs.split(","):
            if not store.db.execute("SELECT has_table_privilege(current_user,%s,%s)",(name,priv)).fetchone()[0]:
                raise BudgetError("Missing "+priv+" on "+name)

def audit(rows,start,end,gap_ms=2*HOUR):
    times=sorted({t for t,v in rows})
    if any(t<start or t>end for t in times):raise ValueError("Observation outside window")
    gaps=[]
    if not times:gaps.append((start,end,"empty"))
    else:
        if times[0]-start>gap_ms:gaps.append((start,times[0]-1,"leading"))
        for a,b in zip(times,times[1:]):
            if b-a>gap_ms:gaps.append((a+1,b-1,"internal"))
        if end-times[-1]>gap_ms:gaps.append((times[-1]+1,end,"trailing"))
    return dict(samples=len(times),first_ms=times[0] if times else None,last_ms=times[-1] if times else None,
                ranges=[dict(start_time=a,end_time=b,kind=k,limit=max(5,math.ceil((b-a+1)/HOUR*1.5))) for a,b,k in gaps],
                status="GAPS_DETECTED" if gaps else "UNVERIFIED",coverage_verified=False)

def retained(store,wallet,start,end):
    rows={}; evidence=[]
    sql="""SELECT id,params,response,credits_actual,credits_estimated FROM whale.api_requests
      WHERE provider='hyperdash' AND endpoint='equity_history' AND status='success'
      AND params->>'address'=%s ORDER BY id"""
    for rid,params,payload,actual,ceiling in store.db.execute(sql,(wallet,)):
        if actual is None or ceiling is None or not 0<=actual<=ceiling:raise BudgetError("Unreconciled retained receipt")
        if not isinstance(payload,dict):raise ValueError("Unknown retained envelope")
        meta=payload.get("meta") or {}
        if meta.get("address")!=wallet or meta.get("sample") is not False:raise ValueError("Unverified retained wallet or sample")
        lo,hi=meta.get("start_time"),meta.get("end_time")
        if type(lo) is not int or type(hi) is not int:raise ValueError("Unverified retained range")
        if hi<start or lo>end:continue
        parsed=eq.parse_page(payload,lo,hi)
        for t,v in parsed:
            if start<=t<=end:
                if t in rows and rows[t]!=v:raise ValueError("Conflicting retained observation")
                rows[t]=v
        cursor=continuation(payload)
        evidence.append(dict(id=rid,rows=len(parsed),terminal=cursor is None,cursor_hint=cursor_expiry(cursor,int(time.time()*1000)) if cursor else None))
    return sorted(rows.items()),evidence

def recover(store,sid,*,depth=88,quote_only=False,execute=False,monthly_cap=None,recovery_cap=0):
    from .full_enrichment import eligible,consumed
    if type(depth) is not int or not 1<=depth<=90:raise ValueError("Invalid depth")
    if execute and quote_only:raise ValueError("Separate quote and execution")
    schema_preflight(store)
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise BudgetError("Snapshot active")
    row=store.db.execute("SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode='snapshot' AND status='completed'",(sid,)).fetchone()
    if not row:raise ValueError("Completed snapshot required")
    wallets=eligible(row[0])
    if not wallets:raise ValueError("No admitted wallet")
    wallet=wallets[0];end=int(row[0]["window_end_ms"])-1;start=end+1-depth*eq.DAY
    rows,evidence=retained(store,wallet,start,end)
    if not rows:raise BudgetError("No retained observations; recovery is not initial acquisition")
    report=audit(rows,start,end)
    plan=[]
    used=consumed(store)
    policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
    if execute and (not policy or not policy[0] or type(monthly_cap) is not int or not used<monthly_cap<=policy[1] or type(recovery_cap) is not int or recovery_cap<=0):
        raise BudgetError("Explicit positive recovery and monthly ceilings required")
    for item in report["ranges"]:
        q={k:item[k] for k in ("start_time","end_time","limit")}
        url,h=request_spec("equity_history",wallet,q)
        previous=receipt(store,"equity_history",h)
        x=dict(dataset="equity_history",hash=h,params=q,kind=item["kind"],replay=previous is not None,ceiling=0 if previous else None)
        if not previous and (quote_only or execute):
            try:
                guard_history("equity_history",q,int(time.time()*1000))
                x["ceiling"]=checked_quote(url)
            except (Incomplete,BudgetError,ValueError) as exc:x["error"]=str(exc)
        plan.append(x)
    results=[]
    if execute:
        if any(x["ceiling"] is None for x in plan):raise BudgetError("Unquoted recovery range")
        total=sum(x["ceiling"] for x in plan)
        if total>recovery_cap or used+total>monthly_cap:raise BudgetError("Recovery ceiling exceeded")
        known=dict(eq.load(store,wallet,start,end))
        if any(t in known and known[t]!=v for t,v in rows):raise ValueError("Conflicting normalized observation")
        eq.save(store,wallet,rows)
        spent_ceiling=0
        def quoter(url):
            from .full_enrichment_checks import guard_url
            guard_url(url,int(time.time()*1000))
            maximum=checked_quote(url)
            if consumed(store)+maximum>monthly_cap:raise BudgetError("Monthly ceiling")
            return maximum
        client=PaidClient(store,approved=True,max_requests=max(1,len(plan)),max_pages=1,quoter=quoter)
        for x in plan:
            q=x["params"]
            details=dict(address=wallet,params=q,status="REQUESTED",coverage_verified=False,approved=False)
            record(store,sid,x,"coverage",details)
            try:
                prior=receipt(store,"equity_history",x["hash"])
                if prior is None:
                    client.page("equity_history",wallet,q,estimate=max(1,x["ceiling"]))
                    if client.halted:raise BudgetError("Unreconciled recovery charge")
                    prior=receipt(store,"equity_history",x["hash"])
                if prior is None:raise BudgetError("Missing recovery receipt")
                payload=prior[2]
                meta=payload.get("meta",{}) if isinstance(payload,dict) else {}
                if meta.get("address")!=wallet or meta.get("sample") is not False:raise ValueError("Unverified recovery response")
                values=eq.parse_page(payload,q["start_time"],q["end_time"])
                known=dict(eq.load(store,wallet,q["start_time"],q["end_time"]))
                if any(t in known and known[t]!=v for t,v in values):raise ValueError("Conflicting normalized observation")
                eq.save(store,wallet,values)
                details.update(status="PARTIAL" if continuation(payload) else ("PARSED" if values else "EMPTY_UNCERTIFIED"),rows=len(values),ledger_id=prior[0])
            except (Incomplete,URLError,ValueError,BudgetError) as exc:
                details.update(status="INTERRUPTED",error=error_details(exc))
                record(store,sid,x,"coverage",details);results.append(details)
                break
            record(store,sid,x,"coverage",details);results.append(details)
        rows,evidence=retained(store,wallet,start,end)
        report=audit(rows,start,end)
    return dict(snapshot_id=sid,wallet=wallet,eligible_count=len(wallets),audit=report,receipts=evidence,plan=plan,results=results,monthly_used_before=used,monthly_used_after=consumed(store),approved_kpis=False,bulk_approved=False)
