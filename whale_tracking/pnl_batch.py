"""Pinned calendar acquisition; no automatic reduction, no KPI certification."""
from datetime import date,datetime,timedelta,timezone
from collections import Counter
import time
from urllib.error import URLError
from . import hyperdash_pnl as pnl
from .hyperdash_client import PaidClient,BudgetError,Incomplete,request_spec
from .four_contracts import receipt
from .durable_pages import continuation
from .equity_quote import QuoteCache
from .equity_recovery import checked_quote,schema_preflight,select_wallets
from .full_enrichment_checks import guard_history,record,pilot_ok
from .trades_batch import budget_check,quote_diagnostic
DAY=86400000
DS="pnl_calendar"

def window(end,depth,now):
    if type(depth) is not int or not 1<=depth<=90:raise ValueError("Invalid depth")
    midnight=end//DAY*DAY
    last=datetime.fromtimestamp(midnight/1000,timezone.utc).date()-timedelta(days=1)
    first=last-timedelta(days=depth-1)
    baseline=first-timedelta(days=1)
    threshold=now-90*DAY+3600000
    earliest=date(1970,1,1)+timedelta(days=(threshold+DAY-1)//DAY)
    max_depth=max(0,min(90,(last-earliest).days))
    return dict(target_start=first.isoformat(),target_end=last.isoformat(),baseline=baseline.isoformat(),
        query={"from":baseline.isoformat(),"to":last.isoformat()},requested_depth=depth,
        maximum_admissible_depth=max_depth,earliest_admissible_day=earliest.isoformat(),
        outside_access=[d.isoformat() for d in pnl.dates(baseline,last) if d<earliest],
        baseline_accessible=baseline>=earliest,automatic_shift=False)

def inspect_page(payload,w,q,rid):
    if not isinstance(payload,dict):raise ValueError("Unknown PnL envelope")
    meta=payload.get("meta")
    if not isinstance(meta,dict) or meta.get("sample") is not False or meta.get("address")!=w:raise ValueError("Unverified calendar receipt identity")
    # Provider may use from/to or start_date/end_date; if present they must agree.
    for keys,target in ((("from","start_date"),q["from"]),(("to","end_date"),q["to"])):
        for k in keys:
            if k in meta and meta[k]!=target:raise ValueError("Calendar metadata range mismatch")
    lo,hi=date.fromisoformat(q["from"]),date.fromisoformat(q["to"])
    cursor=continuation(payload)
    rows=payload.get("data",payload.get("rows"))
    if isinstance(rows,dict):rows=rows.get("rows")
    if not isinstance(rows,list):raise ValueError("Unknown calendar rows")
    accepted={};issues=[];duplicates=0
    for i,r in enumerate(rows,1):
        try:
            if not isinstance(r,dict):raise ValueError("Invalid row")
            parsed=pnl.parse({"data":[r]},pnl.CALENDAR,lo,hi)[0]
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            issues.append(dict(receipt_id=rid,row_number=i,reason=str(exc),raw=r));continue
        d=parsed["day"]
        if d in accepted:
            if any(accepted[d][k]!=parsed[k] for k in ("pnl","equity","flow")):raise ValueError("Conflicting calendar day")
            duplicates+=1
        else:accepted[d]=parsed
    return accepted,issues,duplicates,len(rows),cursor

def scan(store,w,q):
    current=dict(q);seen=set();rows={};issues=[];duplicates=0;receipts=[];pending=None
    for _ in range(1000):
        _,h=request_spec(DS,w,current)
        if h in seen:raise Incomplete("Repeated calendar cursor")
        seen.add(h)
        r=receipt(store,DS,h)
        if r is None:
            pending=current;break
        accepted,bad,dup,count,cursor=inspect_page(r[2],w,q,r[0])
        receipts.append(dict(id=r[0],actual=r[3],estimated=r[4],raw_rows=count))
        issues.extend(bad);duplicates+=dup
        for d,row in accepted.items():
            if d in rows:
                if any(rows[d][k]!=row[k] for k in ("pnl","equity","flow")):raise ValueError("Conflicting retained calendar day")
                duplicates+=1
            else:rows[d]=row
        if cursor is None:break
        current={"cursor":cursor}
    else:raise Incomplete("Calendar page safety bound")
    lo,hi=date.fromisoformat(q["from"]),date.fromisoformat(q["to"])
    missing=[d.isoformat() for d in pnl.dates(lo,hi) if d not in rows]
    return dict(rows=rows,issues=issues,duplicates=duplicates,receipts=receipts,pending=pending,missing=missing,
        status="PARTIAL" if pending and receipts else "NOT_STARTED" if pending else "DATA_QUALITY_ERROR" if issues else "COMPLETE_WITH_GAPS" if missing else "ACQUISITION_EXHAUSTED")

def audit(s,q):
    lo,hi=date.fromisoformat(q["from"]),date.fromisoformat(q["to"])
    rows=s["rows"];mismatch=[];unverifiable=[]
    from decimal import Decimal
    for d in pnl.dates(lo+timedelta(days=1),hi):
        a,b=rows.get(d-timedelta(days=1)),rows.get(d)
        if not a or not b or any(x is None for x in (a["equity"],b["equity"],b["pnl"],b["flow"])):
            unverifiable.append(d.isoformat());continue
        residual=b["equity"]-a["equity"]-b["pnl"]-b["flow"]
        tolerance=max(Decimal("0.02"),abs(b["equity"])*Decimal("0.000001"))
        if abs(residual)>tolerance:mismatch.append(dict(day=d.isoformat(),residual=str(residual)))
    raw=sum(r["raw_rows"] for r in s["receipts"])
    return dict(raw_rows=raw,accepted_days=len(rows),duplicate_rows=s["duplicates"],quarantined_rows=len(s["issues"]),
        row_reconciliation=raw-len(rows)-s["duplicates"]-len(s["issues"]),missing_days=s["missing"],
        baseline_present=lo in rows,fields={k:sum(r[k] is not None for r in rows.values()) for k in ("pnl","equity","flow")},
        flow_mismatches=mismatch,unverifiable_days=unverifiable,terminal_scope=s["pending"] is None,
        approved_kpis=False,coverage_verified=False)

def normalize(store,w,s,q):
    lo,hi=date.fromisoformat(q["from"]),date.fromisoformat(q["to"])
    with store.db.transaction():
        known={r["day"]:r for r in pnl.load(store,w,pnl.CALENDAR,lo,hi)}
        if any(d in known and any(r[k]!=known[d][k] for k in ("pnl","equity","flow")) for d,r in s["rows"].items()):raise ValueError("Conflicting stored PnL revision")
        if s["rows"]:pnl.save(store,w,pnl.CALENDAR,list(s["rows"].values()))

def dataset_used(store):
    return int(store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0)
       FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='pnl_calendar'
       AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0])

def batch(store,sid,*,depth=87,execute=False,quote_only=False,reprocess=False,monthly_cap=None,dataset_cap=None,batch_cap=0,batch_size=1,wallets=None,max_pages=5):
    from .full_enrichment import consumed
    from .differential_enrichment import load_context
    if sum(map(bool,(execute,quote_only,reprocess)))>1 or batch_size not in (1,5,10,50) or not 1<=max_pages<=20:raise ValueError("Invalid calendar batch mode")
    schema_preflight(store,equity=False)
    for priv in ("SELECT","INSERT"):
        if not store.db.execute("SELECT has_table_privilege(current_user,'whale.daily_metrics',%s)",(priv,)).fetchone()[0]:raise BudgetError("Missing daily metrics permission")
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise BudgetError("Snapshot active")
    try:
        row=store.db.execute("SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode IN ('snapshot','differential_enrichment') AND status='completed'",(sid,)).fetchone()
        if not row:raise ValueError("Completed snapshot required")
        admitted,pilot_sid,pilot_wallets=load_context(store,sid,row[0],depth,"pnl_calendar")
        if not admitted:raise ValueError("No admitted wallets")
        scope=window(int(row[0]["window_end_ms"]),depth,int(time.time()*1000));q=scope["query"]
        pool=select_wallets(admitted,wallets,batch_size) if wallets else admitted
        used=consumed(store);ds=dataset_used(store);cache=QuoteCache()
        if execute:
            policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
            if not policy or not policy[0] or type(monthly_cap) is not int or not used<=monthly_cap<=policy[1] or type(dataset_cap) is not int or dataset_cap<ds or type(batch_cap) is not int or batch_cap<=0:raise BudgetError("Explicit calendar ceilings required")
            _,h=request_spec(DS,pilot_wallets[0],q)
            if not pilot_ok(store,pilot_sid,dict(dataset=DS,hash=h,address=pilot_wallets[0])):raise BudgetError("Validated calendar pilot required for this exact window")
        def allowed(cap):budget_check(consumed(store),dataset_used(store),used,cap,monthly_cap,dataset_cap,batch_cap)
        def checkpoint(w,s):
            normalize(store,w,s,q)
            _,h=request_spec(DS,w,q)
            record(store,sid,dict(dataset=DS,hash=h),"coverage",dict(address=w,status=s["status"],window=scope,receipt_ids=[r["id"] for r in s["receipts"]],issues=s["issues"],**audit(s,q)))
        def plan(w,s):
            if s["pending"] is None:return None
            params=s["pending"]
            x=dict(ceiling=None,phase="continuation" if "cursor" in params else "initial")
            if execute or quote_only:
                try:
                    guard_history(DS,q,int(time.time()*1000))
                    x["ceiling"]=checked_quote(request_spec(DS,w,params)[0],cache)
                except (ValueError,Incomplete,URLError,BudgetError) as exc:x["diagnostic"]=quote_diagnostic(exc,params)
            return x
        states={w:scan(store,w,q) for w in pool}
        if execute or reprocess:
            for w,s in states.items():checkpoint(w,s)
        candidates=[w for w,s in states.items() if s["pending"] is not None and not s["issues"]]
        active=[] if reprocess else sorted(candidates,key=lambda w:(not bool(states[w]["receipts"]),w))[:batch_size]
        plans={w:plan(w,states[w]) for w in active}
        first=None if any(x["ceiling"] is None for x in plans.values()) else sum(x["ceiling"] for x in plans.values())
        initial={w:{r["id"] for r in s["receipts"]} for w,s in states.items()}
        halted=False;errors={}
        if execute and first is None:halted=True
        if execute and not halted:allowed(first)
        for w in active:
            if not execute or halted:continue
            try:
                for _ in range(max_pages):
                    s=states[w]
                    if s["pending"] is None or s["issues"]:break
                    x=plans[w];cap=x["ceiling"]
                    if cap is None:raise Incomplete("Unquoted calendar continuation")
                    guard_history(DS,q,int(time.time()*1000));allowed(cap)
                    params=s["pending"];_,h=request_spec(DS,w,params)
                    if receipt(store,DS,h) is not None:raise BudgetError("Unexpected retained receipt; rescan")
                    def fresh(url):
                        guard_history(DS,q,int(time.time()*1000))
                        maximum=checked_quote(url,lambda u:cache(u,fresh=True));allowed(maximum)
                        if maximum>cap:raise BudgetError("Calendar quote increased")
                        return maximum
                    client=PaidClient(store,approved=True,max_requests=1,max_pages=1,quoter=fresh)
                    client.page(DS,w,params,estimate=max(1,cap))
                    if client.halted or receipt(store,DS,h) is None:raise BudgetError("Unreconciled calendar charge")
                    states[w]=scan(store,w,q);checkpoint(w,states[w])
                    plans[w]=plan(w,states[w]) if not states[w]["issues"] else None
            except (BudgetError,Incomplete,URLError,ValueError,TypeError,KeyError) as exc:
                halted=True;errors[w]=str(exc)
        reports=[]
        for w,s in states.items():
            reports.append(dict(wallet=w,status=s["status"],receipt_ids=[r["id"] for r in s["receipts"]],credits_actual=sum(r["actual"] for r in s["receipts"]),new_credits=sum(r["actual"] for r in s["receipts"] if r["id"] not in initial[w]),issues=s["issues"],plan=plans.get(w),error=errors.get(w),**audit(s,q)))
        after=consumed(store)
        return dict(snapshot_id=sid,dataset=DS,eligible_count=len(admitted),selected_count=len(active),window=scope,first_wave_max=first,monthly_used_before=used,monthly_used_after=after,dataset_used_before=ds,dataset_used_after=dataset_used(store),unattributed_run_credits=after-used-sum(r["new_credits"] for r in reports),halted=halted,quote_stats=cache.stats(),status_counts=dict(Counter(r["status"] for r in reports)),wallet_reports=reports,approved_kpis=False,coverage_verified=False)
    finally:store.db.execute("SELECT pg_advisory_unlock(426091)")

def compact(r):
    return dict(r,wallet_reports=[dict({k:v for k,v in x.items() if k not in ("issues",)},issue_reasons=dict(Counter(i["reason"] for i in x["issues"]))) for x in r["wallet_reports"]])
