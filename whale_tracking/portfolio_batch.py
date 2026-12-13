"""Single-page live portfolio evidence, pinned admission, immutable receipt replay."""
from collections import Counter,defaultdict
from decimal import Decimal
import time
from urllib.error import URLError
from . import hyperdash_leverage as lev
from .hyperdash_pnl import num
from .hyperdash_client import PaidClient,BudgetError,Incomplete,request_spec
from .four_contracts import receipt
from .durable_pages import continuation
from .equity_quote import QuoteCache
from .equity_recovery import checked_quote,schema_preflight,select_wallets
from .full_enrichment_checks import record,pilot_ok
from .trades_batch import budget_check,quote_diagnostic
DS="account_portfolio"
Q={"all_dexes":"true"}

def inspect(payload,w,end,now,max_age_ms=3600000):
    raw,meta=lev.envelope(payload)
    if meta.get("sample") is not False or meta.get("address")!=w:raise ValueError("Unverified portfolio identity")
    if continuation(payload):raise Incomplete("Nonterminal portfolio")
    t=lev.timestamp(meta.get("snapshot_time",meta.get("time",meta.get("as_of"))))
    if t>now+60000:raise ValueError("Portfolio observation in future")
    rows={};issues=[];spot=flat=duplicates=0;dexes={}
    for i,r in enumerate(raw,1):
        try:
            if not isinstance(r,dict):raise ValueError("Invalid portfolio row")
            parsed=lev.parse_positions({"data":[r],"meta":meta},w)
            if r.get("kind")=="spot":spot+=1;continue
            if not parsed:flat+=1;continue
            x=parsed[0];k=x["coin"]
            dex=r.get("dex")
            if dex is not None and (not isinstance(dex,str) or not dex):raise ValueError("Invalid DEX")
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            issues.append(dict(row_number=i,reason=str(exc),raw=r));continue
        if k in rows:
            if rows[k]!=x or dexes[k]!=dex:raise ValueError("Conflicting portfolio position")
            duplicates+=1;continue
        rows[k]=x;dexes[k]=dex
    # Account-level denominator only: never sum spot values or infer equity from margin.
    equity=None
    for key in ("account_value","account_value_usd","equity_usd"):
        if meta.get(key) is not None:
            v=num(meta[key])
            if equity is not None and equity!=v:raise ValueError("Conflicting portfolio equity")
            equity=v
    if equity is not None and equity<0:
        issues.append(dict(reason="Negative account equity",raw_equity=str(equity)));equity=None
    vals=list(rows.values());gross=sum((r["notional"] for r in vals if r["notional"] is not None),Decimal(0))
    margin=sum((r["margin_usd"] for r in vals if r["margin_usd"] is not None),Decimal(0))
    nominal_complete=all(r["notional"] is not None for r in vals) and not issues
    margin_complete=all(r["margin_usd"] is not None for r in vals) and not issues
    groups=defaultdict(lambda:dict(positions=0,known_notional=0,gross_notional=Decimal(0)))
    markets={}
    for k,r in rows.items():
        d=dexes[k] or (k.split(":",1)[0] if ":" in k else "unknown")
        g=groups[d];g["positions"]+=1
        if r["notional"] is not None:g["known_notional"]+=1;g["gross_notional"]+=r["notional"]
        markets[k]=dict(dex=d,notional=r["notional"],mode=r["mode"],leverage=r["leverage"])
    return dict(rows=vals,issues=issues,observed_ms=t,snapshot_end_ms=end,age_ms=max(0,now-t),
        freshness="STALE" if now-t>max_age_ms else "RECENT",
        snapshot_relation="AFTER_SNAPSHOT" if t>end else "AT_SNAPSHOT" if t==end else "BEFORE_SNAPSHOT",
        raw_rows=len(raw),spot_rows=spot,flat_rows=flat,duplicates=duplicates,
        row_reconciliation=len(raw)-len(vals)-spot-flat-duplicates-sum("row_number" in i for i in issues),
        account_equity=equity,gross_notional=gross if nominal_complete else None,known_gross_notional=gross,
        total_margin=margin if margin_complete else None,known_margin=margin,
        effective_leverage=gross/equity if nominal_complete and equity is not None and equity>0 else None,
        margin_to_equity=margin/equity if margin_complete and equity is not None and equity>0 else None,
        margin_modes=dict(Counter(r["mode"] or "unknown" for r in vals)),
        dex_exposure=dict(groups),markets=markets,approved_kpis=False,coverage_verified=False,
        status="DATA_QUALITY_ERROR" if issues else "PARSED" if vals else "NO_PERP_POSITIONS_RETURNED")

def normalize(store,w,a):
    from .neon_store import stamp
    with store.db.transaction():
        for r in a["rows"]:
            old=store.db.execute("""SELECT signed_size,margin_mode,leverage,margin_usd,notional_usd
                FROM whale.position_leverage_observations WHERE address=%s AND source=%s AND observed_at=%s AND market=%s""",
                (w,r["source"],stamp(r["time"]),r["coin"])).fetchone()
            if old is not None and tuple(old)!=(r["size"],r["mode"],r["leverage"],r["margin_usd"],r["notional"]):raise ValueError("Conflicting stored portfolio observation")
        if a["rows"]:lev.save_positions(store,w,a["rows"])

def dataset_used(store):
    return int(store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0)
        FROM whale.api_requests WHERE provider='hyperdash' AND endpoint='account_portfolio'
        AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0])

def batch(store,sid,*,execute=False,quote_only=False,reprocess=False,monthly_cap=None,dataset_cap=None,batch_cap=0,batch_size=1,wallets=None,max_age_seconds=3600):
    from .full_enrichment import consumed
    from .differential_enrichment import load_context
    if sum(map(bool,(execute,quote_only,reprocess)))>1 or batch_size not in (1,5,10,50) or not 1<=max_age_seconds<=86400:raise ValueError("Invalid portfolio mode")
    schema_preflight(store,equity=False)
    for priv in ("SELECT","INSERT"):
        if not store.db.execute("SELECT has_table_privilege(current_user,'whale.position_leverage_observations',%s)",(priv,)).fetchone()[0]:raise BudgetError("Missing position permission")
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
            if not policy or not policy[0] or type(monthly_cap) is not int or not used<=monthly_cap<=policy[1] or type(dataset_cap) is not int or dataset_cap<ds or type(batch_cap) is not int or batch_cap<=0:raise BudgetError("Explicit portfolio ceilings required")
            _,h=request_spec(DS,pilot_wallets[0],Q)
            if not pilot_ok(store,pilot_sid,dict(dataset=DS,hash=h,address=pilot_wallets[0])):raise BudgetError("Validated portfolio pilot required")
        def allowed(cap):budget_check(consumed(store),dataset_used(store),used,cap,monthly_cap,dataset_cap,batch_cap)
        def replay(w,r,write):
            a=inspect(r[2],w,end,int(time.time()*1000),max_age_seconds*1000)
            report=dict({k:v for k,v in a.items() if k!="rows"},wallet=w,receipt_id=r[0],credits_actual=r[3],new_credits=0,positions=len(a["rows"]))
            if write:
                normalize(store,w,a)
                _,h=request_spec(DS,w,Q)
                # Serialize Decimal exactly rather than cast to float.
                import json
                record(store,sid,dict(dataset=DS,hash=h),"coverage",json.loads(json.dumps(dict(report,address=w,approved=False),default=str)))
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
                    if v>cap:raise BudgetError("Portfolio quote increased")
                    return v
                client=PaidClient(store,approved=True,max_requests=1,max_pages=1,quoter=fresh)
                client.page(DS,w,Q,estimate=max(1,cap))
                r=receipt(store,DS,h)
                if client.halted or r is None:raise BudgetError("Unreconciled portfolio charge")
                reports[w]=dict(replay(w,r,True),new_credits=r[3])
            except (BudgetError,Incomplete,URLError,ValueError,TypeError,KeyError) as exc:
                halted=True;reports[w]["error"]=str(exc)
        result=list(reports.values());after=consumed(store)
        return dict(snapshot_id=sid,dataset=DS,eligible_count=len(admitted),selected_count=len(active),first_wave_max=first,
            monthly_used_before=used,monthly_used_after=after,dataset_used_before=ds,dataset_used_after=dataset_used(store),
            unattributed_run_credits=after-used-sum(r["new_credits"] for r in result),halted=halted,
            quote_stats=cache.stats(),status_counts=dict(Counter(r["status"] for r in result)),wallet_reports=result,
            live_observations=True,approved_kpis=False,coverage_verified=False)
    finally:store.db.execute("SELECT pg_advisory_unlock(426091)")

def compact(r):
    return dict(r,wallet_reports=[dict({k:v for k,v in x.items() if k not in ("issues","markets")},issue_reasons=dict(Counter(i["reason"] for i in x.get("issues",[])))) for x in r["wallet_reports"]])
