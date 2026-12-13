"""Incremental closed-cycle acquisition. Receipt replay is independent of TTL.
Terminal query evidence, not trade frequency, determines scanned scope.
"""
import json,time
from collections import Counter
from urllib.error import URLError
from .hyperdash_client import PaidClient,BudgetError,Incomplete,request_spec
from .four_contracts import receipt
from .durable_pages import continuation
from .equity_quote import QuoteCache
from .equity_recovery import schema_preflight,checked_quote,select_wallets,subtract_ranges
from .full_enrichment_checks import guard_history,record,pilot_ok
from . import hyperdash_trades as tr

DATASET="completed_trades"
def query(lo,hi):return dict(start_time=lo,end_time=hi,limit=100)
def split(q):
    lo,hi=q["start_time"],q["end_time"]
    if lo>=hi:raise Incomplete("Cannot subdivide a single millisecond")
    mid=(lo+hi)//2
    return query(lo,mid),query(mid+1,hi)

def analyze(payload,w,q,rid):
    if not isinstance(payload,dict):raise ValueError("Unverified trade envelope")
    meta=payload.get("meta")
    if not isinstance(meta,dict) or meta.get("address")!=w or meta.get("sample") is not False or meta.get("start_time")!=q["start_time"] or meta.get("end_time")!=q["end_time"]:
        raise ValueError("Trade receipt identity or range mismatch")
    cursor=continuation(payload)
    raw=payload.get("data",payload.get("rows"))
    if isinstance(raw,dict):raw=raw.get("rows")
    if not isinstance(raw,list) or len(raw)>q["limit"]:raise ValueError("Invalid trade page size")
    rows={};issues=[];duplicates=0
    for i,item in enumerate(raw,1):
        try:r=tr.parse_page([item],q["start_time"],q["end_time"])[0]
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            issues.append(dict(receipt_id=rid,row_number=i,reason=str(exc),raw=item));continue
        k=r["trade_id"]
        if k in rows:
            if rows[k]!=r:raise ValueError("Conflicting trade identity")
            duplicates+=1
        rows[k]=r
    return dict(rows=rows,issues=issues,duplicates=duplicates,raw_count=len(raw),cursor=cursor)

def scan(store,w,root):
    """Walk exact retained queries and cursor chains; fallback children only if recorded.
    The original raw receipt is never fetched again, even after cache expiry.
    """
    rows={};issues=[];seen=set();receipts=[];terminal=[];pending=[];duplicates=0
    def visit(q):
        nonlocal duplicates
        current=dict(q)
        while True:
            _,h=request_spec(DATASET,w,current)
            if h in seen:raise Incomplete("Repeated cursor or range")
            seen.add(h)
            if len(seen)>10000:raise Incomplete("Receipt safety bound")
            prior=receipt(store,DATASET,h)
            if prior is None:
                pending.append(dict(root=q,params=current,hash=h));return
            a=analyze(prior[2],w,q,prior[0])
            receipts.append(dict(id=prior[0],actual=prior[3],estimated=prior[4],raw_count=a["raw_count"]))
            issues.extend(a["issues"]);duplicates+=a["duplicates"]
            for k,r in a["rows"].items():
                if k in rows:
                    if rows[k]!=r:raise ValueError("Conflicting retained trade")
                    duplicates+=1
                rows[k]=r
            if a["cursor"] is None:
                terminal.append((q["start_time"],q["end_time"]));return
            # A persisted split decision is reconstructed from exact child receipts.
            if q["start_time"]<q["end_time"]:
                children=split(q)
                if any(receipt(store,DATASET,request_spec(DATASET,w,c)[1]) is not None for c in children):
                    for c in children:visit(c)
                    return
            current=dict(limit=q["limit"],cursor=a["cursor"])
    visit(root)
    missing=subtract_ranges(root["start_time"],root["end_time"],terminal)
    status="DATA_QUALITY_ERROR" if issues else ("PARTIAL" if missing and receipts else "NOT_STARTED" if missing else "ACQUISITION_EXHAUSTED" if rows else "EMPTY_UNCERTIFIED")
    return dict(rows=rows,issues=issues,duplicates=duplicates,receipts=receipts,pending=pending,missing=missing,status=status)

def normalize(store,w,rows):
    values=list(rows.values())
    with store.db.transaction():
        known=dict(store.db.execute("""SELECT trade_id,raw FROM whale.trades WHERE address=%s AND source='hyperdash' AND trade_id=ANY(%s)""",(w,list(rows))).fetchall())
        if any(k in known and known[k]!=r["raw"] for k,r in rows.items()):raise ValueError("Conflicting normalized trade")
        if values:tr.save(store,w,values)
    return len(rows)-len(known)

def dataset_used(store):
    return int(store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0)
       FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='completed_trades'
       AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0])

def report(w,s,new=0,errors=None,plan=None):
    rows=list(s["rows"].values())
    return dict(wallet=w,status=s["status"],trades=len(rows),duplicate_rows=s["duplicates"],
       raw_rows=sum(e["raw_count"] for e in s["receipts"]),quarantined_rows=len(s["issues"]),
       receipt_ids=[e["id"] for e in s["receipts"]],credits_actual=sum(e["actual"] for e in s["receipts"]),
       credits_estimated=sum(e["estimated"] for e in s["receipts"]),new_credits=new,
       pending_ranges=s["missing"],terminal_scope=not s["missing"],coverage_verified=False,approved_kpis=False,
       fields={k:sum(r[k] is not None for r in rows) for k in ("net","fees","funding")},
       markets=dict(Counter(r["market"] for r in rows)),issues=s["issues"],errors=errors or [],plan=plan or [])

def batch(store,sid,*,depth=88,execute=False,quote_only=False,reprocess=False,monthly_cap=None,dataset_cap=None,batch_cap=0,batch_size=1,wallets=None,max_pages=5,allow_split=False):
    from .full_enrichment import eligible,consumed
    if sum(map(bool,(execute,quote_only,reprocess)))>1:raise ValueError("Separate execution, quote and replay")
    if batch_size not in (1,5,10,50) or not 1<=depth<=90 or not 1<=max_pages<=20:raise ValueError("Invalid bounds")
    schema_preflight(store,equity=False)
    for priv in ("SELECT","INSERT"):
        if not store.db.execute("SELECT has_table_privilege(current_user,'whale.trades',%s)",(priv,)).fetchone()[0]:raise BudgetError("Missing trades permission")
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise BudgetError("Snapshot active")
    try:
        row=store.db.execute("SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode='snapshot' AND status='completed'",(sid,)).fetchone()
        if not row:raise ValueError("Completed snapshot required")
        admitted=eligible(row[0]);end=int(row[0]["window_end_ms"]);root=query(end-depth*86400000,end-1)
        if not admitted:raise ValueError("No admitted wallets")
        pool=select_wallets(admitted,wallets,batch_size) if wallets else admitted
        used=consumed(store);ds=dataset_used(store);cache=QuoteCache()
        if execute:
            policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
            if not policy or not policy[0] or type(monthly_cap) is not int or not used<=monthly_cap<=policy[1] or type(dataset_cap) is not int or dataset_cap<ds or type(batch_cap) is not int or batch_cap<=0:raise BudgetError("Explicit dataset, batch and monthly ceilings required")
            _,h=request_spec(DATASET,admitted[0],root)
            if not pilot_ok(store,sid,dict(dataset=DATASET,hash=h,address=admitted[0])):raise BudgetError("Validated trade pilot required")
        def allowed(cap):
            if consumed(store)+cap>monthly_cap or dataset_used(store)+cap>dataset_cap or consumed(store)-used+cap>batch_cap:raise BudgetError("Cumulative trade budget exceeded")
        def checkpoint(w,s):
            normalize(store,w,s["rows"])
            _,h=request_spec(DATASET,w,root)
            record(store,sid,dict(dataset=DATASET,hash=h),"coverage",dict(address=w,status=s["status"],receipt_ids=[e["id"] for e in s["receipts"]],issues=s["issues"],approved=False,coverage_verified=False))
        def quoted(w,s):
            out=[]
            for x in s["pending"]:
                x=dict(x,ceiling=None)
                if execute or quote_only:
                    try:
                        guard_history(DATASET,x["root"],int(time.time()*1000))
                        x["ceiling"]=checked_quote(request_spec(DATASET,w,x["params"])[0],cache)
                    except (Incomplete,URLError) as exc:
                        # Only an explicit cursor HTTP 400 permits a split; never infer from a 403/503.
                        try:details=json.loads(str(exc))
                        except (ValueError,TypeError):details={}
                        if allow_split and "cursor" in x["params"] and details.get("http_status")==400 and x["root"]["start_time"]<x["root"]["end_time"]:
                            for q in split(x["root"]):
                                url,h=request_spec(DATASET,w,q)
                                if receipt(store,DATASET,h) is not None:raise Incomplete("Unexpected existing fallback receipt")
                                guard_history(DATASET,q,int(time.time()*1000))
                                out.append(dict(root=q,params=q,hash=h,ceiling=checked_quote(url,cache),fallback=True))
                            continue
                        x["error"]=str(exc)
                out.append(x)
            return out
        states={w:scan(store,w,root) for w in pool}
        if execute or reprocess:
            for w,s in states.items():
                if s["receipts"]:checkpoint(w,s)
        candidates=[w for w,s in states.items() if s["status"] in ("PARTIAL","NOT_STARTED")]
        active=[] if reprocess else sorted(candidates,key=lambda w:(states[w]["status"]!="PARTIAL",w))[:batch_size]
        plans={w:quoted(w,states[w]) for w in active}
        ceilings=[x["ceiling"] for p in plans.values() for x in p]
        first=None if any(c is None for c in ceilings) else sum(ceilings)
        if execute:
            if first is None:raise BudgetError("Unquoted first wave")
            allowed(first)
        initial={w:{e["id"] for e in s["receipts"]} for w,s in states.items()}
        errors={};halted=False
        for w in active:
            if not execute or halted:continue
            try:
                for _ in range(max_pages):
                    p=plans[w]
                    if not p or states[w]["status"] not in ("PARTIAL","NOT_STARTED"):break
                    x=p[0];cap=x["ceiling"];q=x["params"]
                    if cap is None:raise BudgetError("Unquoted trade page")
                    guard_history(DATASET,x["root"],int(time.time()*1000));allowed(cap)
                    if receipt(store,DATASET,x["hash"]) is not None:raise BudgetError("Unexpected retained page; rescan")
                    def fresh(url):
                        guard_history(DATASET,x["root"],int(time.time()*1000))
                        v=checked_quote(url,lambda u:cache(u,fresh=True));allowed(v)
                        if v>cap:raise BudgetError("Trade quote increased")
                        return v
                    client=PaidClient(store,approved=True,max_requests=1,max_pages=1,quoter=fresh)
                    client.page(DATASET,w,q,estimate=max(1,cap))
                    if client.halted:raise BudgetError("Unreconciled trade charge")
                    if receipt(store,DATASET,x["hash"]) is None:raise BudgetError("Missing trade receipt")
                    states[w]=scan(store,w,root)
                    checkpoint(w,states[w])
                    plans[w]=quoted(w,states[w]) if states[w]["status"] in ("PARTIAL","NOT_STARTED") else []
            except (BudgetError,Incomplete,URLError,ValueError,TypeError,KeyError) as exc:
                halted=True;errors[w]=[str(exc)]
        reports=[report(w,s,sum(e["actual"] for e in s["receipts"] if e["id"] not in initial[w]),errors.get(w),plans.get(w)) for w,s in states.items()]
        return dict(snapshot_id=sid,dataset=DATASET,eligible_count=len(admitted),selected_count=len(active),first_wave_max=first,
             monthly_used_before=used,monthly_used_after=consumed(store),dataset_used_before=ds,dataset_used_after=dataset_used(store),
             unattributed_run_credits=consumed(store)-used-sum(r["new_credits"] for r in reports),halted=halted,
             quote_stats=cache.stats(),status_counts=dict(Counter(r["status"] for r in reports)),
             unquoted_count=sum(x["ceiling"] is None for r in reports for x in r["plan"]),wallet_reports=reports,approved_kpis=False,coverage_verified=False)
    finally:store.db.execute("SELECT pg_advisory_unlock(426091)")

def compact(result):
    return dict(result,wallet_reports=[dict({k:v for k,v in r.items() if k not in ("issues","plan")},pending_ranges=len(r["pending_ranges"])) for r in result["wallet_reports"]])
