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
from .equity_quote import split_range,QuoteCache
from .equity_quality import analyze,quality,normalized_rows,persist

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
        assessment=analyze(payload,lo,hi,rid)
        parsed=assessment['observed']
        for t,v in parsed:
            if start<=t<=end:
                if t in rows and rows[t]!=v:raise ValueError("Conflicting retained observation")
                rows[t]=v
        cursor=continuation(payload)
        query=params.get("query",{}) if isinstance(params,dict) else {}
        exact_range=query.get("start_time")==lo and query.get("end_time")==hi and "cursor" not in query
        evidence.append(dict(id=rid,rows=len(parsed),raw_count=assessment['raw_count'],accepted_count=assessment['accepted_count'],issues=assessment['issues'],malformed_count=assessment['malformed_count'],terminal=cursor is None,start_time=lo,end_time=hi,exact_range=exact_range,last_ms=parsed[-1][0] if parsed else None,credits_actual=actual,credits_estimated=ceiling,savings=ceiling-actual,cursor_hint=cursor_expiry(cursor,int(time.time()*1000)) if cursor else None))
    return sorted(rows.items()),evidence

def recover(store,sid,*,depth=88,quote_only=False,execute=False,monthly_cap=None,recovery_cap=0,wallets=None,batch_size=1,dataset_cap=None,validate_only=False):
    from .full_enrichment import eligible,consumed
    if type(depth) is not int or not 1<=depth<=90:raise ValueError("Invalid depth")
    if sum(map(bool,(execute,quote_only,validate_only)))>1:raise ValueError("Separate quote, validation and execution")
    schema_preflight(store)
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise BudgetError("Snapshot active")
    row=store.db.execute("SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode='snapshot' AND status='completed'",(sid,)).fetchone()
    if not row:raise ValueError("Completed snapshot required")
    admitted=eligible(row[0])
    chosen=select_wallets(admitted,wallets,batch_size)
    end=int(row[0]["window_end_ms"])-1;start=end+1-depth*eq.DAY
    used=consumed(store)
    if execute and (type(dataset_cap) is not int or dataset_cap<=0 or type(recovery_cap) is not int or recovery_cap<=0):
        raise BudgetError("Explicit dataset and batch recovery ceilings required")
    # Quote entire batch before any paid request; single lock covers all wallets.
    reports=[recover_wallet(store,sid,w,end,start,quote_only=quote_only or execute) for w in chosen]
    if validate_only:
        if any(not r["audit"]["acquisition_exhausted"] for r in reports):raise BudgetError("Recovery evidence incomplete; no pilot attestation")
        for w,r in zip(chosen,reports):
            rows,evidence=retained(store,w,start,end)
            known=dict(eq.load(store,w,start,end))
            if any(t not in known or known[t]!=v for t,v in rows):raise ValueError("Retained observations not normalized")
            r["pilot_attested"]=attest_recovery(store,sid,w,start,end,r["audit"],evidence)
            if not r["pilot_attested"]:raise BudgetError("Original pilot identity not found")
    if execute:
        policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
        if not policy or not policy[0] or type(monthly_cap) is not int or not used<monthly_cap<=policy[1]:
            raise BudgetError("Explicit cumulative monthly ceiling required")
        ceilings=[x["ceiling"] for r in reports for x in r["plan"]]
        if any(c is None for c in ceilings):raise BudgetError("Unquoted batch")
        total=sum(ceilings)
        if total>recovery_cap or used+total>monthly_cap or dataset_used(store)+total>dataset_cap:
            raise BudgetError("Batch or dataset ceiling exceeded")
        remaining=recovery_cap
        completed=[]
        for w in chosen:
            before=consumed(store)
            r=recover_wallet(store,sid,w,end,start,execute=True,monthly_cap=monthly_cap,recovery_cap=remaining,dataset_cap=dataset_cap)
            completed.append(r)
            remaining-=consumed(store)-before
            if any(x["status"]=="INTERRUPTED" for x in r["results"]):break
        reports=completed
    common=dict(snapshot_id=sid,eligible_count=len(admitted),monthly_used_before=used,monthly_used_after=consumed(store),dataset_used=dataset_used(store),approved_kpis=False,bulk_approved=False)
    if len(chosen)==1 and reports:return dict(reports[0],**common)
    return dict(common,wallet_reports=reports,selected_count=len(chosen),processed_count=len(reports))

def recover_wallet(store,sid,wallet,end,start,*,quote_only=False,execute=False,monthly_cap=None,recovery_cap=0,dataset_cap=None):
    from .full_enrichment import consumed
    rows,evidence=retained(store,wallet,start,end)
    if not rows:raise BudgetError("No retained observations; recovery is not initial acquisition")
    report=classify_audit(audit(rows,start,end),evidence,start,end)
    if quality(evidence)['quarantined_rows']:raise BudgetError('Use equity batch offline reprocessing for quarantined receipts')
    plan=[]
    used=consumed(store)
    policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
    if execute and (not policy or not policy[0] or type(monthly_cap) is not int or not used<monthly_cap<=policy[1] or type(recovery_cap) is not int or recovery_cap<0):
        raise BudgetError("Explicit recovery and monthly ceilings required")
    quotes=QuoteCache()
    items=sorted(report["pending_ranges"],key=lambda x: ({"trailing":0,"leading":1}.get(x["kind"],2),x["start_time"]))
    queries=[(item,q) for item in items for q in split_range(item["start_time"],item["end_time"],90*eq.DAY,True)]
    for item,q in queries:
        url,h=request_spec("equity_history",wallet,q)
        previous=receipt(store,"equity_history",h)
        x=dict(dataset="equity_history",hash=h,params=q,kind=item["kind"],replay=previous is not None,ceiling=0 if previous else None)
        if not previous and (quote_only or execute):
            try:
                guard_history("equity_history",q,int(time.time()*1000))
                x["ceiling"]=checked_quote(url,quotes)
            except (Incomplete,BudgetError,ValueError) as exc:x["error"]=str(exc)
        plan.append(x)
    results=[]
    pilot_attested=False
    if execute:
        if any(x["ceiling"] is None for x in plan):raise BudgetError("Unquoted recovery range")
        total=sum(x["ceiling"] for x in plan)
        if total>recovery_cap or used+total>monthly_cap or dataset_used(store)+total>dataset_cap:raise BudgetError("Recovery ceiling exceeded")
        known=dict(eq.load(store,wallet,start,end))
        if any(t in known and known[t]!=v for t,v in rows):raise ValueError("Conflicting normalized observation")
        eq.save(store,wallet,rows)
        def quoter(url):
            from .full_enrichment_checks import guard_url
            guard_url(url,int(time.time()*1000))
            maximum=checked_quote(url,lambda u:quotes(u,fresh=True))
            if consumed(store)+maximum>monthly_cap or dataset_used(store)+maximum>dataset_cap:raise BudgetError("Monthly or dataset ceiling")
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
                details.update(status="PARTIAL" if continuation(payload) else ("PARSED" if values else "GAPS_PROVIDER_EMPTY"),rows=len(values),ledger_id=prior[0],credits_actual=prior[3],credits_estimated=prior[4],savings=prior[4]-prior[3])
            except (Incomplete,URLError,ValueError,BudgetError) as exc:
                details.update(status="INTERRUPTED",error=error_details(exc))
                record(store,sid,x,"coverage",details);results.append(details)
                break
            record(store,sid,x,"coverage",details);results.append(details)
        rows,evidence=retained(store,wallet,start,end)
        report=classify_audit(audit(rows,start,end),evidence,start,end)
        if not any(x["status"]=="INTERRUPTED" for x in results):
            pilot_attested=attest_recovery(store,sid,wallet,start,end,report,evidence)
    return dict(wallet=wallet,pilot_attested=pilot_attested,audit=report,receipts=evidence,plan=plan,results=results,receipt_credits=dict(actual=sum(x["credits_actual"] for x in evidence),estimated=sum(x["credits_estimated"] for x in evidence)))

def select_wallets(admitted,requested,batch_size):
    if type(batch_size) is not int or not 1<=batch_size<=50:raise ValueError("Invalid batch size")
    chosen=list(requested) if requested else admitted[:batch_size]
    if not chosen or len(chosen)>batch_size or len(set(chosen))!=len(chosen) or not set(chosen)<=set(admitted):
        raise ValueError("Wallet selection must be unique and admitted, within batch size")
    return chosen

def dataset_used(store):
    return int(store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0)
        FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='equity_history'
        AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0])

def subtract_ranges(lo,hi,covered):
    pending=[(lo,hi)]
    for a,b in sorted(covered):
        nxt=[]
        for l,h in pending:
            if b<l or a>h:nxt.append((l,h));continue
            if l<a:nxt.append((l,a-1))
            if b<h:nxt.append((b+1,h))
        pending=nxt
    return pending

def classify_audit(report,evidence,start,end):
    # Terminal exact-range receipts prove the provider answered that query,
    # not that the source has continuous observations.
    terminal=[(x["start_time"],x["end_time"]) for x in evidence if x["terminal"] and x["exact_range"]]
    pending=[];documented=[]
    for gap in report["ranges"]:
        lo,hi=gap["start_time"],gap["end_time"]
        left=subtract_ranges(lo,hi,terminal)
        for a,b in left:
            pending.append(dict(start_time=a,end_time=b,kind=gap["kind"],limit=max(5,math.ceil((b-a+1)/HOUR*1.5))))
        if not left:documented.append(dict(gap,status="GAPS_PROVIDER_EMPTY",receipt_ids=[x["id"] for x in evidence if x["terminal"] and x["exact_range"] and x["start_time"]<=hi and x["end_time"]>=lo]))
    # A nonterminal initial page can be superseded only by exact terminal
    # coverage of its suffix. Hourly boundary tolerance is NOT source certification.
    last=report["last_ms"]
    suffix_ok=last is not None and (end-last<=2*HOUR) and any(x["terminal"] and x["exact_range"] and x["end_time"]>=end for x in evidence)
    # Every nonterminal exact-range page must have its remaining suffix covered.
    unfinished=[x for x in evidence if not x["terminal"] and x["exact_range"]]
    chains_ok=all(x.get("last_ms") is not None and not subtract_ranges(x["last_ms"]+1,x["end_time"],terminal) for x in unfinished if x.get("last_ms")!=x["end_time"])
    exhausted=bool(report["samples"] and not pending and suffix_ok and chains_ok)
    return dict(report,pending_ranges=pending,documented_gaps=documented,acquisition_exhausted=exhausted,
                status=("COMPLETE_WITH_GAPS" if report["ranges"] else "UNVERIFIED") if exhausted else ("GAPS_DETECTED" if pending else "UNVERIFIED"))

def attest_recovery(store,sid,wallet,start,end,report,evidence):
    if not report["acquisition_exhausted"] or quality(evidence)['quarantined_rows']:return False
    # Only the exact original unsegmented pilot identity can be attested.
    q={"start_time":start,"end_time":end,"limit":(end-start+1)//HOUR}
    _,h=request_spec("equity_history",wallet,q)
    original=receipt(store,"equity_history",h)
    if original is None or not any(x["id"]==original[0] and x["exact_range"] and x["rows"]>0 for x in evidence):return False
    record(store,sid,dict(dataset="equity_history",hash=h),"pilot",dict(status="RECOVERY_PARSED",contract_version="2",address=wallet,acquisition_exhausted=True,
        coverage_status=report["status"],receipt_ids=[x["id"] for x in evidence],approved=False,coverage_verified=False))
    return True
