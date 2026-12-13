"""Pinned equity acquisition by exact time ranges, never by paid cursor retries."""
import time,math
from urllib.error import URLError
from .hyperdash_client import PaidClient,BudgetError,Incomplete,request_spec
from .four_contracts import receipt
from .full_enrichment_checks import guard_history,record,pilot_ok
from .full_quote_diagnostics import error_details
from .equity_recovery import retained,audit,subtract_ranges,checked_quote,schema_preflight,dataset_used,select_wallets,HOUR
from . import hyperdash_equity as eq
from .equity_quote import split_range,QuoteCache
from .equity_quality import quality,persist,normalized_rows

def initial_query(start,end):
    return dict(start_time=start,end_time=end,limit=max(1,math.ceil((end-start+1)/HOUR)))

def inspect(rows,evidence,start,end):
    """Terminal ranges plus observed prefixes of nonterminal pages establish scan scope.
    Internal gaps remain candidates unless a terminal query covers them."""
    terminal=[];prefix=[];unknown=False
    for e in evidence:
        if not e["exact_range"]:continue
        lo=max(start,e["start_time"]);hi=min(end,e["end_time"])
        if lo>hi:continue
        if e["terminal"]:terminal.append((lo,hi))
        elif e.get("last_ms") is not None:
            prefix.append((lo,min(hi,e["last_ms"])))
        else:unknown=True
    report=audit(rows,start,end)
    missing=subtract_ranges(start,end,terminal+prefix)
    for gap in report["ranges"]:
        missing.extend(subtract_ranges(gap["start_time"],gap["end_time"],terminal))
    merged=[]
    for lo,hi in sorted(missing):
        if merged and lo<=merged[-1][1]+1:merged[-1]=(merged[-1][0],max(hi,merged[-1][1]))
        else:merged.append((lo,hi))
    # Do not retry an identical or overlapping unresolved empty nonterminal page.
    if unknown:status="BLOCKED_NONTERMINAL_EMPTY"
    elif merged:status="PARTIAL" if evidence else "NOT_STARTED"
    elif not rows:status="EMPTY_UNCERTIFIED"
    elif report["ranges"]:status="COMPLETE_WITH_GAPS"
    else:status="ACQUISITION_EXHAUSTED"
    malformed=any(e.get("malformed_count",0) for e in evidence)
    if malformed:status="DATA_QUALITY_ERROR"
    exhausted=not merged and not unknown and not malformed
    return dict(report,status=status,acquisition_exhausted=exhausted,pending_ranges=merged,coverage_verified=False)

def next_queries(report,start,end,segment):
    if report["status"] in ("BLOCKED_NONTERMINAL_EMPTY","DATA_QUALITY_ERROR"):return []
    out=[]
    first,last=report["first_ms"],report["last_ms"]
    def priority(interval):
        a,b=interval
        return (0 if last is not None and a>last else 1 if first is not None and b<first else 2,a)
    for a,b in sorted(report["pending_ranges"],key=priority):
        out.extend(split_range(a,b,segment*eq.DAY,report["status"]!="NOT_STARTED"))
    return out

def snapshot(store,w,start,end):
    rows,evidence=retained(store,w,start,end)
    return rows,evidence,inspect(rows,evidence,start,end)

def save_rows(store,w,rows,start,end):
    known=dict(eq.load(store,w,start,end))
    if any(t in known and known[t]!=v for t,v in rows):raise ValueError("Conflicting normalized equity")
    eq.save(store,w,normalized_rows(rows))

def batch(store,sid,*,depth=88,segment=90,execute=False,quote_only=False,monthly_cap=None,dataset_cap=None,batch_cap=0,batch_size=1,wallets=None,max_pages=5,reprocess=False):
    from .full_enrichment import consumed
    from .differential_enrichment import load_context
    if sum(map(bool,(execute,quote_only,reprocess)))>1:raise ValueError("Separate quote, execution and offline reprocessing")
    if type(depth) is not int or not 1<=depth<=90 or type(segment) is not int or not 1<=segment<=90 or type(max_pages) is not int or not 1<=max_pages<=20:raise ValueError("Invalid bounds")
    if batch_size not in (1,5,10,50):raise ValueError("Batch size must be 1, 5, 10 or 50")
    schema_preflight(store)
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise BudgetError("Snapshot active")
    try:
        row=store.db.execute("SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode IN ('snapshot','differential_enrichment') AND status='completed'",(sid,)).fetchone()
        if not row:raise ValueError("Completed snapshot required")
        admitted,pilot_sid,pilot_wallets=load_context(store,sid,row[0],depth);end=int(row[0]["window_end_ms"])-1;start=end+1-depth*eq.DAY
        if not admitted:raise ValueError("No admitted wallets")
        used=consumed(store);ds_before=dataset_used(store)
        if execute:
            policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
            if not policy or not policy[0] or type(monthly_cap) is not int or not used<=monthly_cap<=policy[1] or type(dataset_cap) is not int or dataset_cap<ds_before or type(batch_cap) is not int or batch_cap<=0:
                raise BudgetError("Explicit monthly, dataset and batch ceilings required")
            _,h=request_spec("equity_history",pilot_wallets[0],initial_query(start,end))
            if not pilot_ok(store,pilot_sid,dict(dataset="equity_history",hash=h,address=pilot_wallets[0])):
                raise BudgetError("Validated original equity pilot required")
        pool=select_wallets(admitted,wallets,batch_size) if wallets else admitted
        reports=[];active=[];pending=[]
        quotes=QuoteCache()
        for w in pool:
            rows,ev,report=snapshot(store,w,start,end)
            if reprocess or execute:
                if ev:
                    _,checkpoint=request_spec("equity_history",w,initial_query(start,end))
                    save_rows(store,w,rows,start,end)
                    persist(store,sid,w,checkpoint,ev,report)
            if reprocess or report["acquisition_exhausted"] or report["status"] in ("DATA_QUALITY_ERROR","BLOCKED_NONTERMINAL_EMPTY"):
                reports.append(summary(w,report,ev,[],0))
            else:pending.append((w,report))
        active=[w for w,r in sorted(pending,key=lambda item: (item[1]["status"]!="PARTIAL",item[0]))[:batch_size]]
        # Preflight the first wave across all selected wallets before spending.
        plans={}
        def plan(w,report,ev):
            result=[]
            for q in next_queries(report,start,end,segment)[:max_pages]:
                url,h=request_spec("equity_history",w,q)
                if receipt(store,"equity_history",h) is not None:raise Incomplete("Retained range made no progress; manual review")
                x=dict(params=q,hash=h,ceiling=None)
                if execute or quote_only:
                    try:
                        guard_history("equity_history",q,int(time.time()*1000))
                        x["ceiling"]=checked_quote(url,quotes)
                    except (URLError,Incomplete,ValueError,BudgetError) as exc:x["error"]=error_details(exc)
                result.append(x)
            return result
        for w in active:
            _,ev,r=snapshot(store,w,start,end);plans[w]=plan(w,r,ev)
        ceilings=[x["ceiling"] for p in plans.values() for x in p[:max_pages]]
        first_max=None if any(c is None for c in ceilings) else sum(ceilings)
        def allowed(maximum):
            if consumed(store)+maximum>monthly_cap or dataset_used(store)+maximum>dataset_cap or consumed(store)-used+maximum>batch_cap:
                raise BudgetError("Cumulative batch, dataset or monthly ceiling")
        if execute:
            if first_max is None:raise BudgetError("Unquoted first wave")
            allowed(first_max)
        halted=False
        for w in active:
            rows,ev,r=snapshot(store,w,start,end);initial_ids={e["id"] for e in ev};actions=[];p=plans[w]
            if execute and not halted:
                _,checkpoint=request_spec("equity_history",w,initial_query(start,end))
                try:
                    save_rows(store,w,rows,start,end)
                    for _ in range(max_pages):
                        if r["acquisition_exhausted"] or not p:break
                        x=p[0];q=x["params"];url,_=request_spec("equity_history",w,q)
                        guard_history("equity_history",q,int(time.time()*1000))
                        maximum=x["ceiling"]
                        if maximum is None:raise BudgetError("Unquoted recovery")
                        allowed(maximum)
                        def recheck(target):
                            guard_history("equity_history",q,int(time.time()*1000))
                            cap=checked_quote(target,lambda u:quotes(u,fresh=True));allowed(cap)
                            if cap>maximum:raise BudgetError("Quote increased")
                            return cap
                        record(store,sid,dict(dataset="equity_history",hash=x["hash"]),"coverage",dict(address=w,params=q,status="REQUESTED",coverage_verified=False))
                        client=PaidClient(store,approved=True,max_requests=1,max_pages=1,quoter=recheck)
                        client.page("equity_history",w,q,estimate=max(1,maximum))
                        if client.halted:raise BudgetError("Unreconciled charge")
                        prior=receipt(store,"equity_history",x["hash"])
                        if prior is None:raise BudgetError("Missing durable receipt")
                        rows,ev,r=snapshot(store,w,start,end)
                        if not any(e["id"]==prior[0] and e["exact_range"] for e in ev):raise ValueError("Receipt range mismatch")
                        save_rows(store,w,rows,start,end)
                        persist(store,sid,w,checkpoint,ev,r)
                        actions.append(dict(ledger_id=prior[0],credits_actual=prior[3],credits_estimated=prior[4],params=q))
                        record(store,sid,dict(dataset="equity_history",hash=checkpoint),"coverage",dict(address=w,status=r["status"],receipt_ids=[e["id"] for e in ev],coverage_verified=False))
                        p=plan(w,r,ev) if not r["acquisition_exhausted"] else []
                except (BudgetError,Incomplete,URLError,ValueError,TypeError,KeyError) as exc:
                    halted=True
                    actions.append(dict(status="INTERRUPTED",error=error_details(exc)))
                    record(store,sid,dict(dataset="equity_history",hash=checkpoint),"coverage",dict(address=w,status="INTERRUPTED",error=error_details(exc),coverage_verified=False))
            reports.append(summary(w,r,ev,actions,sum(e["credits_actual"] for e in ev if e["id"] not in initial_ids),p))
        return dict(snapshot_id=sid,dataset="equity_history",eligible_count=len(admitted),selected_count=len(active),skipped_exhausted=sum(r["audit"]["acquisition_exhausted"] and not r["actions"] for r in reports),reprocess_only=reprocess,receipt_credit_total=sum(r["credits_actual"] for r in reports),unattributed_run_credits=consumed(store)-used-sum(r["new_credits"] for r in reports),first_wave_max=first_max,wallet_reports=reports,monthly_used_before=used,monthly_used_after=consumed(store),dataset_used_before=ds_before,dataset_used_after=dataset_used(store),halted=halted,quote_stats=quotes.stats(),common_gaps=common_gaps(reports),approved_kpis=False,coverage_verified=False)
    finally:store.db.execute("SELECT pg_advisory_unlock(426091)")

def summary(w,report,ev,actions,new,plan=None):
    return dict(wallet=w,audit=report,quality=quality(ev),receipt_ids=[e["id"] for e in ev],credits_actual=sum(e["credits_actual"] for e in ev),credits_estimated=sum(e["credits_estimated"] for e in ev),new_credits=new,actions=actions,plan=plan or [])

def common_gaps(reports):
    """Exact overlap of internal gaps in at least two distinct wallets.
    Descriptive evidence only; never suppresses a paid range."""
    events={}
    for r in reports:
        w=r["wallet"]
        for g in r["audit"]["ranges"]:
            if g["kind"]!="internal":continue
            events.setdefault(g["start_time"],[]).append((w,1))
            events.setdefault(g["end_time"]+1,[]).append((w,-1))
    active={};out=[];previous=None
    for t,changes in sorted(events.items()):
        if previous is not None and t>previous and len(active)>=2:
            out.append(dict(start_time=previous,end_time=t-1,wallet_count=len(active),wallets=sorted(active)))
        for w,delta in changes:
            active[w]=active.get(w,0)+delta
            if not active[w]:del active[w]
        previous=t
    return out

def compact(result):
    from collections import Counter
    reports=result["wallet_reports"]
    return dict({k:v for k,v in result.items() if k not in ("wallet_reports","common_gaps")},
        status_counts=dict(Counter(r["audit"]["status"] for r in reports)),
        known_plan_max=sum(x["ceiling"] or 0 for r in reports for x in r["plan"]),
        unquoted_count=sum(x["ceiling"] is None for r in reports for x in r["plan"]),
        wallet_reports=[dict(wallet=r["wallet"],status=r["audit"]["status"],samples=r["audit"]["samples"],
            pending_ranges=len(r["audit"]["pending_ranges"]),quality={k:v for k,v in r["quality"].items() if k!="issues"},credits_actual=r["credits_actual"],new_credits=r["new_credits"],
            errors=[x["error"] for x in r["plan"]+r["actions"] if "error" in x]) for r in reports],
        common_gaps=[{k:v for k,v in g.items() if k!="wallets"} for g in result["common_gaps"]])
