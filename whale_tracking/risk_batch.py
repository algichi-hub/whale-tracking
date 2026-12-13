"""Immutable live risk receipts. No inference of liquidation thresholds or account scope."""
from collections import Counter
from decimal import Decimal
import time
from urllib.error import URLError
from . import discipline,portfolio_batch as portfolio
from .hyperdash_pnl import num
from .hyperdash_client import PaidClient,BudgetError,Incomplete,request_spec
from .four_contracts import receipt
from .durable_pages import continuation
from .equity_quote import QuoteCache
from .equity_recovery import checked_quote,schema_preflight,select_wallets
from .full_enrichment_checks import record,pilot_ok
from .trades_batch import budget_check,quote_diagnostic
DS="discipline_risk"
Q={}
def inspect(payload,w,end,now,max_age_ms=3600000):
    e=discipline.parse(payload,w,"risk");m=e["meta"]
    if m.get("sample") is True or continuation(payload) or not e["complete"]:raise Incomplete("Nonterminal or sample risk evidence")
    t=e["time"]
    if t is not None and t>now+60000:raise ValueError("Future risk observation")
    issues=[]; valid=[]; seen=set();duplicates=0
    for i,r in enumerate(e["rows"],1):
        import json
        key=json.dumps(r,sort_keys=True,separators=(",",":"))
        if key in seen:duplicates+=1;continue
        seen.add(key)
        try:
            for k in ("margin_used","margin_usd","notional_usd","maintenance_margin","liquidation_price"):
                if r.get(k) is not None and (num(r[k]) is None or num(r[k])<0):raise ValueError("Invalid "+k)
        except (ValueError,TypeError,ArithmeticError) as exc:
            issues.append(dict(row_number=i,reason=str(exc),raw=r));continue
        valid.append(r)
    fields={}
    for k in ("account_value","account_value_usd","equity_usd","margin_used","margin_available","maintenance_margin","notional_usd"):
        if m.get(k) is not None:
            try:fields[k]=num(m[k])
            except (ValueError,TypeError,ArithmeticError):issues.append(dict(reason="Invalid metadata "+k))
    eq=[fields[k] for k in ("account_value","account_value_usd","equity_usd") if k in fields and fields[k] is not None]
    equity=eq[0] if eq and all(v==eq[0] for v in eq) else None
    if eq and equity is None:issues.append(dict(reason="Conflicting equity metadata"))
    if equity is not None and equity<0:issues.append(dict(reason="Negative equity"));equity=None
    for k in ("margin_used","maintenance_margin","notional_usd"):
        if fields.get(k) is not None and fields[k]<0:issues.append(dict(reason="Negative "+k));fields[k]=None
    markets=Counter();dexes=Counter()
    for r in valid:
        c=r.get("coin",r.get("market"));d=r.get("dex")
        if isinstance(c,str) and c:
            markets[c]+=1
            dexes[d if isinstance(d,str) and d else c.split(":",1)[0] if ":" in c else "unknown"]+=1
    projection=discipline.risk(dict(e,rows=valid))
    # Statistical BTC projection is not a liquidation price or a probability.
    return dict(evidence=e,issues=issues,observed_ms=t,snapshot_end_ms=end,
        freshness="UNKNOWN" if t is None else "STALE" if now-t>max_age_ms else "RECENT",
        snapshot_relation="UNKNOWN" if t is None else "AFTER_SNAPSHOT" if t>end else "AT_SNAPSHOT" if t==end else "BEFORE_SNAPSHOT",
        raw_rows=len(e["rows"]),valid_rows=len(valid),duplicates=duplicates,
        row_reconciliation=len(e["rows"])-len(valid)-duplicates-sum("row_number" in i for i in issues),
        fields=fields,account_equity=equity,equity_scope=m.get("equity_scope"),exposure_scope=m.get("exposure_scope"),
        effective_leverage_candidate=fields["notional_usd"]/equity if not issues and equity is not None and equity>0 and fields.get("notional_usd") is not None else None,
        margin_ratio_candidate=fields["margin_used"]/equity if not issues and equity is not None and equity>0 and fields.get("margin_used") is not None else None,
        projection=projection,markets=dict(markets),dex_counts=dict(dexes),
        identity_verified=m.get("address",m.get("wallet"))==w,
        approved_kpis=False,coverage_verified=False,
        status="DATA_QUALITY_ERROR" if issues else "PARSED" if valid else "NO_RISK_ROWS_RETURNED")

def compare(a,p,max_skew_ms=60000):
    if p is None:return dict(status="NO_PORTFOLIO")
    t=a["observed_ms"];pt=p["observed_ms"]
    if t is None or pt is None:return dict(status="UNKNOWN_TIME")
    skew=abs(t-pt)
    if skew>max_skew_ms:return dict(status="NON_CONTEMPORANEOUS",skew_ms=skew)
    e=a["account_equity"];pe=p["account_equity"]
    # Scope is not established by matching values, so differences remain diagnostic only.
    return dict(status="SCOPE_UNVERIFIED",skew_ms=skew,
        risk_equity=e,portfolio_equity=pe,equity_difference=e-pe if e is not None and pe is not None else None,
        portfolio_zero_with_positions=pe==0 and bool(p["rows"]),
        portfolio_margin_above_equity=p["margin_to_equity"] is not None and p["margin_to_equity"]>1,
        risk_dex_counts=a["dex_counts"],portfolio_dex_counts={k:v["positions"] for k,v in p["dex_exposure"].items()},
        approved=False)
def validate_retained_pilot(store,sid,admitted,end,now):
    """Empty primary pilot plus independently validated nonempty admitted receipt.
    No network; no change to global pilot policy or financial approval.
    """
    primary=admitted[0]
    _,h=request_spec(DS,primary,Q)
    x=dict(dataset="risk",hash=h,address=primary)
    if pilot_ok(store,sid,x):return True
    empty=store.db.execute("""SELECT EXISTS(SELECT 1 FROM whale.full_enrichment_checks
        WHERE snapshot_id=%s AND dataset='risk' AND request_hash=%s AND check_kind='pilot'
        AND details->>'status'='EMPTY_UNCERTIFIED' AND details->>'contract_version'='1')""",(sid,h)).fetchone()[0]
    if not empty:return False
    r=receipt(store,DS,h)
    if r is None:return False
    a=inspect(r[2],primary,end,now)
    if a["status"]!="NO_RISK_ROWS_RETURNED" or a["raw_rows"] or not a["identity_verified"] or a["observed_ms"] is None or a["issues"]:return False
    for w in admitted[1:]:
        _,other=request_spec(DS,w,Q)
        prior=receipt(store,DS,other)
        if prior is None:continue
        try:b=inspect(prior[2],w,end,now)
        except (ValueError,TypeError,KeyError,AttributeError,Incomplete):continue
        if b["status"]!="PARSED" or not b["identity_verified"] or b["observed_ms"] is None or not b["valid_rows"] or b["issues"] or b["row_reconciliation"]:continue
        record(store,sid,x,"pilot",dict(status="RISK_RETAINED_VALIDATED",contract_version="2",
            address=primary,empty_receipt_id=r[0],validation_address=w,validation_receipt_id=prior[0],
            validation_request_hash=other,valid_rows=b["valid_rows"],approved=False,coverage_verified=False))
        return True
    return False

def dataset_used(store):
    return int(store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0)
        FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='discipline_risk'
        AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0])

def batch(store,sid,*,execute=False,quote_only=False,reprocess=False,monthly_cap=None,dataset_cap=None,batch_cap=0,batch_size=1,wallets=None,max_age_seconds=3600):
    from .full_enrichment import consumed
    from .differential_enrichment import load_context
    if sum(map(bool,(execute,quote_only,reprocess)))>1 or batch_size not in (1,5,10,50) or not 1<=max_age_seconds<=86400:raise ValueError("Invalid risk mode")
    schema_preflight(store,equity=False)
    for priv in ("SELECT","INSERT"):
        if not store.db.execute("SELECT has_table_privilege(current_user,'whale.discipline_evidence',%s)",(priv,)).fetchone()[0]:raise BudgetError("Missing position permission")
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise BudgetError("Snapshot active")
    try:
        row=store.db.execute("SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode IN ('snapshot','differential_enrichment') AND status='completed'",(sid,)).fetchone()
        if not row:raise ValueError("Completed snapshot required")
        admitted,pilot_sid,pilot_wallets=load_context(store,sid,row[0]);end=int(row[0]["window_end_ms"])
        if not admitted:raise ValueError("No admitted wallets")
        pool=select_wallets(admitted,wallets,batch_size) if wallets else admitted
        used=consumed(store);ds=dataset_used(store);cache=QuoteCache()
        if execute:
            policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
            if not policy or not policy[0] or type(monthly_cap) is not int or not used<=monthly_cap<=policy[1] or type(dataset_cap) is not int or dataset_cap<ds or type(batch_cap) is not int or batch_cap<=0:raise BudgetError("Explicit risk ceilings required")
            _,h=request_spec(DS,admitted[0],Q)
            if not validate_retained_pilot(store,pilot_sid,pilot_wallets,end,int(time.time()*1000)):raise BudgetError("Validated risk pilot required; empty pilot needs nonempty admitted retained evidence")
        def allowed(cap):budget_check(consumed(store),dataset_used(store),used,cap,monthly_cap,dataset_cap,batch_cap)
        def replay(w,r,write):
            a=inspect(r[2],w,end,int(time.time()*1000),max_age_seconds*1000)
            _,ph=request_spec("account_portfolio",w,{"all_dexes":"true"})
            pr=receipt(store,"account_portfolio",ph)
            a["portfolio_comparison"]=compare(a,portfolio.inspect(pr[2],w,end,int(time.time()*1000),max_age_seconds*1000) if pr else None)
            a["portfolio_receipt_id"]=pr[0] if pr else None
            report=dict({k:v for k,v in a.items() if k!="evidence"},wallet=w,receipt_id=r[0],credits_actual=r[3],new_credits=0,positions=a["valid_rows"])
            if write:
                discipline.save(store,a["evidence"]) if not a["issues"] else None
                _,h=request_spec(DS,w,Q)
                # Serialize Decimal exactly rather than cast to float.
                import json
                record(store,sid,dict(dataset="risk",hash=h),"coverage",json.loads(json.dumps(dict(report,address=w,approved=False),default=str)))
            return report
        reports={};pending=[]
        for w in pool:
            _,h=request_spec(DS,w,Q);r=receipt(store,DS,h)
            if r is None:
                pending.append(w);reports[w]=dict(wallet=w,status="NOT_STARTED",new_credits=0)
            else:reports[w]=replay(w,r,execute or reprocess)
        active=[] if reprocess else pending[:batch_size];plans={}
        for w in active:
            url,h=request_spec(DS,w,Q);cap=None;diagnostic=None
            if execute or quote_only:
                try:cap=checked_quote(url,cache)
                except (ValueError,BudgetError,Incomplete,URLError) as exc:diagnostic=quote_diagnostic(exc,Q)
            plans[w]=cap;reports[w].update(ceiling=cap,quote_diagnostic=diagnostic)
        first=None if any(v is None for v in plans.values()) else sum(plans.values())
        halted=bool(execute and first is None)
        if execute and not halted:allowed(first)
        for w in active:
            if not execute or halted:continue
            try:
                cap=plans[w];allowed(cap)
                _,h=request_spec(DS,w,Q)
                if receipt(store,DS,h) is not None:raise BudgetError("Unexpected retained receipt; rescan")
                def fresh(url):
                    v=checked_quote(url,lambda u:cache(u,fresh=True));allowed(v)
                    if v>cap:raise BudgetError("Risk quote increased")
                    return v
                client=PaidClient(store,approved=True,max_requests=1,max_pages=1,quoter=fresh)
                client.page(DS,w,Q,estimate=max(1,cap))
                r=receipt(store,DS,h)
                if client.halted or r is None:raise BudgetError("Unreconciled risk charge")
                reports[w].update(receipt_id=r[0],new_credits=r[3],status="RAW_RETAINED")
                reports[w]=dict(replay(w,r,True),new_credits=r[3])
            except (BudgetError,Incomplete,URLError,ValueError,TypeError,KeyError) as exc:
                halted=True;reports[w]["error"]=str(exc)
        result=list(reports.values());after=consumed(store)
        return dict(snapshot_id=sid,dataset="risk",eligible_count=len(admitted),selected_count=len(active),first_wave_max=first,
            monthly_used_before=used,monthly_used_after=after,dataset_used_before=ds,dataset_used_after=dataset_used(store),
            unattributed_run_credits=after-used-sum(r["new_credits"] for r in result),halted=halted,
            quote_stats=cache.stats(),status_counts=dict(Counter(r["status"] for r in result)),wallet_reports=result,
            live_observations=True,approved_kpis=False,coverage_verified=False)
    finally:store.db.execute("SELECT pg_advisory_unlock(426091)")


def compact(r):
    return dict(r,wallet_reports=[dict({k:v for k,v in x.items() if k not in ("issues","markets")},issue_reasons=dict(Counter(i["reason"] for i in x.get("issues",[])))) for x in r["wallet_reports"]])
