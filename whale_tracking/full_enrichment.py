"""Strict Top100 enrichment. Plan first; explicit approval and pinned snapshot required.
No KPI approval, no purge, no ranking refresh. Raw unverified schemas remain blocked.
"""
import argparse,json
from urllib.error import URLError
from datetime import datetime,timezone,timedelta
from .neon_store import NeonStore
from .hyperdash_client import PaidClient,request_spec,quote,BudgetError,Incomplete
from .four_contracts import receipt
from .durable_pages import job_pages,continuation
from . import hyperdash_equity as eq,hyperdash_trades as tr,hyperdash_pnl as pnl,hyperdash_leverage as lev,hyperdash_cts as cts,market_catalog as cat,discipline as disc
from .core import address
from .full_enrichment_checks import historical_coverage,guard_history,summarize,record,pilot_ok,pilot_candidates,response_rows,guard_url
import time
from .full_quote_diagnostics import diagnostics,intervals,error_details,HISTORICAL,DEPTHS
DATASETS=('official_cts','risk','account_portfolio','equity_history','completed_trades','open_orders','order_history','pnl_calendar','l1_updateLeverage','l1_updateIsolatedMargin','market_catalog')

DAY=86400000
BLOCKED={"pnl90d":"route not verified"}
def eligible(details):
    if not details.get("strict_prefilter") or not (details.get("prefilter_config") or {}).get("enabled") or details["prefilter_config"].get("protected_wallets_exempt") is not False:
        raise ValueError("Strict prefilter snapshot required")
    decisions=details.get("prefilter") or {}
    if details.get("wallet_count")!=100 or len(decisions)!=100:raise ValueError("Exactly 100 prefilter decisions required")
    wallets=sorted(address(w) for w,d in decisions.items() if d.get("status")=="COMPATIBLE")
    if len(set(wallets))!=len(wallets) or len(wallets)!=details.get("accepted_count"):raise ValueError("Admission count mismatch")
    return wallets

def specs(wallets,end,include_catalog=True,depth=88):
    start=end-depth*DAY
    day=lambda t:datetime.fromtimestamp(t/1000,timezone.utc).date().isoformat()
    result=[]
    if wallets and include_catalog:result.append(("market_catalog",None,"market_catalog",{},False))
    for w in wallets:
        result.extend([
          ("official_cts",w,"official_cts",{},False),
          ("discipline_risk",w,"risk",{},False),
          ("account_portfolio",w,"account_portfolio",{"all_dexes":"true"},False),
          ("equity_history",w,"equity_history",{"start_time":start,"end_time":end-1,"limit":depth*24},True),
          ("completed_trades",w,"completed_trades",{"start_time":start,"end_time":end-1,"limit":100},True),
          ("discipline_open_orders",w,"open_orders",{"all_dexes":"true"},False),
          ("discipline_order_history",w,"order_history",{},False),
          ("pnl_calendar",w,"pnl_calendar",{"from":day(end-(depth+1)*DAY),"to":day(end-DAY)},True),
        ])
        if end>lev.EARLIEST:
            for kind in lev.TYPES:result.append(("l1_actions",w,"l1_"+kind,{"action_type":kind,"start_time":max(start,lev.EARLIEST),"end_time":end-1,"limit":100},True))
    return result

def normalize(store,route,w,dataset,q,payload):
    # Every page has already been retained in the ledger. Unknown schemas fail closed.
    if route=="official_cts":return cts.save(store,cts.parse(payload,w))
    if route in ("discipline_risk","discipline_open_orders","discipline_order_history"):
        evidence=disc.parse(payload,w,dataset)
        # Do not certify absence of protection from an unverified order schema.
        if dataset!="risk":
            for row in evidence["rows"]:
                if not isinstance(row.get("coin",row.get("market")),str) or row.get("oid",row.get("order_id")) is None:
                    raise ValueError("Unverified order row identity")
                if dataset=="order_history" and not isinstance(row.get("status"),str):raise ValueError("Unverified order status")
            evidence["complete"]=False
        return disc.save(store,evidence)
    if route=="account_portfolio":
        from .neon_store import stamp
        rows=lev.parse_positions(payload,w)
        with store.db.transaction():
            for r in rows:
                old=store.db.execute("""SELECT signed_size,margin_mode,leverage,margin_usd,notional_usd FROM whale.position_leverage_observations WHERE address=%s AND source=%s AND observed_at=%s AND market=%s""",(w,r["source"],stamp(r["time"]),r["coin"])).fetchone()
                if old is not None and tuple(old)!=(r["size"],r["mode"],r["leverage"],r["margin_usd"],r["notional"]):raise ValueError("Conflicting portfolio observation")
            return lev.save_positions(store,w,rows)
    if route=="equity_history":
        rows=eq.parse_page(payload,q["start_time"],q["end_time"])
        with store.db.transaction():
            known=dict(eq.load(store,w,q["start_time"],q["end_time"]))
            if any(t in known and known[t]!=v for t,v in rows):raise ValueError("Conflicting equity observation")
            return eq.save(store,w,rows)
    if route=="completed_trades":
        rows=tr.parse_page(payload,q["start_time"],q["end_time"])
        with store.db.transaction():
            known=dict(store.db.execute("SELECT trade_id,raw FROM whale.trades WHERE address=%s AND source='hyperdash' AND trade_id=ANY(%s)",(w,[r["trade_id"] for r in rows])).fetchall())
            if any(r["trade_id"] in known and known[r["trade_id"]]!=r["raw"] for r in rows):raise ValueError("Conflicting trade")
            return tr.save(store,w,rows)
    if route=="pnl_calendar":
        from datetime import date
        lo,hi=date.fromisoformat(q["from"]),date.fromisoformat(q["to"])
        rows=pnl.parse(payload,pnl.CALENDAR,lo,hi)
        with store.db.transaction():
            known={r["day"]:r for r in pnl.load(store,w,pnl.CALENDAR,lo,hi)}
            if any(r["day"] in known and any(r[k]!=known[r["day"]][k] for k in ("pnl","equity","flow")) for r in rows):raise ValueError("Conflicting PnL revision")
            return pnl.save(store,w,pnl.CALENDAR,rows)
    if route=="l1_actions":
        rows=lev.parse_actions(payload,q["start_time"],q["end_time"],q["action_type"])
        from .neon_store import stamp
        with store.db.transaction(),store.db.cursor() as cur:
            known=dict(store.db.execute("SELECT event_id,raw FROM whale.leverage_actions WHERE address=%s AND source='hyperdash' AND event_id=ANY(%s)",(w,[r["id"] for r in rows])).fetchall())
            if any(r["id"] in known and known[r["id"]]!=r["raw"] for r in rows):raise ValueError("Conflicting action")
            cur.executemany("""INSERT INTO whale.leverage_actions(address,source,event_id,observed_at,action_type,market,asset_id,margin_mode,leverage,margin_delta_raw,accepted,raw)
              VALUES (%s,'hyperdash',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
              [(w,r["id"],stamp(r["time"]),r["kind"],r["market"],r["asset"],r["mode"],r["leverage"],r["delta"],r["accepted"],store.json(r["raw"])) for r in rows])
        return
    if route=="market_catalog":return cat.publish(store,cat.parse(payload))
    raise ValueError("Unsupported normalization")

def consumed(store):
    return int(store.db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0) FROM whale.api_requests
        WHERE provider='hyperdash' AND requested_at>=date_trunc('month',now()) AND status IN ('planned','success','error')""").fetchone()[0])

def run(store,snapshot_id,execute=False,monthly_cap=None,quote_only=False,max_pages=5,selected=None,depth=88,segment=90,diagnose=False,pilot=False):
    selected=set(DATASETS if selected is None else selected)
    if not selected or not selected.issubset(DATASETS):raise ValueError("Invalid dataset selection")
    if depth not in DEPTHS or segment not in DEPTHS:raise ValueError("Invalid historical depth or segment")
    if pilot and len(selected)!=1:raise ValueError("Select exactly one dataset for progressive pilot validation")
    if pilot and not execute:raise ValueError("Pilot requires explicit execution approval")
    if diagnose and execute:raise ValueError("Diagnostics cannot acquire premium data")
    if type(max_pages) is not int or not 1<=max_pages<=20:raise ValueError("Invalid page bound")
    if not store.db.execute("SELECT pg_try_advisory_lock(426091)").fetchone()[0]:raise RuntimeError("Snapshot active")
    row=store.db.execute("SELECT id,details FROM whale.pipeline_runs WHERE id=%s AND mode='snapshot' AND status='completed'",(snapshot_id,)).fetchone()
    if not row:raise ValueError("Completed snapshot required")
    wallets=eligible(row[1]);end=int(row[1]["window_end_ms"])
    policy=store.db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash'").fetchone()
    used=consumed(store)
    if execute and (not policy or not policy[0] or type(monthly_cap) is not int or monthly_cap<=used or monthly_cap>policy[1]):raise BudgetError("Explicit cumulative monthly ceiling required within Neon policy")
    catalog_exists=store.db.execute("SELECT EXISTS(SELECT 1 FROM whale.market_catalog_runs WHERE source='hyperdash')").fetchone()[0]
    if diagnose:
        return dict(snapshot_id=snapshot_id,eligible_count=len(wallets),diagnostics=diagnostics(wallets[0],end) if wallets else [],monthly_used_before=used,monthly_used_after=consumed(store),approved_kpis=False)
    plan=[];quotes={};quote_errors={}
    requested=[]
    for route,w,dataset,q,multi in specs(wallets,end,not catalog_exists,depth):
        if dataset not in selected:continue
        if dataset in HISTORICAL:
            requested.extend((route,w,dataset,params,multi) for params in intervals(dataset,end,depth,segment))
        else:requested.append((route,w,dataset,q,multi))
    for route,w,dataset,q,multi in requested:
        url,h=request_spec(route,w,q)
        previous=receipt(store,route,h)
        key=(route,json.dumps(q,sort_keys=True))
        if previous:cost=int(previous[4])
        elif execute or quote_only:
            if key not in quotes and key not in quote_errors:
                try:
                    guard_history(dataset,q,int(time.time()*1000))
                    quotes[key]=quote(url)
                except (BudgetError,ValueError,URLError,TimeoutError) as exc:quote_errors[key]=error_details(exc)
            cost=quotes.get(key)
        else:cost=None
        plan.append(dict(route=route,address=w,dataset=dataset,params=q,multi=multi,hash=h,ceiling=cost,replay=previous is not None,quote_error=quote_errors.get(key),coverage=historical_coverage(dataset,q,end,depth)))
    all_plan=plan
    candidates=pilot_candidates(plan)
    if execute:
        if not pilot and "equity_history" in selected:
            raise BudgetError("Equity bulk requires incremental acquisition workflow; use recovery validation only")
        if pilot:plan=candidates
        else:
            missing=[x["dataset"] for x in candidates if not pilot_ok(store,snapshot_id,x)]
            if missing:raise BudgetError("Pilot validation required: "+",".join(sorted(set(missing))))
    known_max=sum(x["ceiling"] or 0 for x in plan if not x["replay"] and x["ceiling"] is not None)
    first_max=sum(x["ceiling"] or 0 for x in plan if not x["replay"]) if all(x["ceiling"] is not None for x in plan) else None
    if execute and first_max is None:raise BudgetError("Unverified quote; run FullQuote and inspect errors before acquisition")
    if execute and first_max is not None and used+first_max>monthly_cap:raise BudgetError("First-page quote total exceeds ceiling; no new calls")
    output=[];failed_datasets=set()
    def guarded_quote(url):
        guard_url(url,int(time.time()*1000))
        from .equity_recovery import checked_quote
        maximum=checked_quote(url,quote)
        if consumed(store)+maximum>monthly_cap:raise BudgetError("Cumulative execution ceiling")
        return maximum
    if execute:
        client=PaidClient(store,approved=True,max_requests=max(1,len(plan)*max_pages),max_pages=max_pages,quoter=guarded_quote)
        for x in plan:
            record(store,snapshot_id,x,"coverage",dict(x["coverage"] or {},address=x["address"],params=x["params"],status="REQUESTED",coverage_verified=False,approved=False))
            route,w,dataset,q=x["route"],x["address"],x["dataset"],x["params"]
            # Defense in depth: no wallet outside strict admission can reach the paid client.
            if w is not None and w not in wallets:raise BudgetError("Wallet not admitted")
            if dataset in failed_datasets and not x["replay"]:
                output.append(dict(x,status="BLOCKED_AFTER_SCHEMA_FAILURE",coverage_verified=False));continue
            try:
                nonempty=False
                if x["multi"]:
                    n=0
                    for payload in job_pages(store,client,route,w,dataset,{"snapshot_id":snapshot_id,"query":q},q,max(1,x["ceiling"]),credit_cap=max(1,x["ceiling"])*max_pages):
                        normalize(store,route,w,dataset,q,payload);n+=1
                        nonempty=nonempty or bool(response_rows(payload))
                else:
                    prior=receipt(store,route,x["hash"])
                    if prior is None:
                        client.page(route,w,q,estimate=max(1,x["ceiling"]))
                        if client.halted:raise BudgetError("Unreconciled charge")
                        prior=receipt(store,route,x["hash"])
                    if not prior:raise BudgetError("Receipt missing")
                    if continuation(prior[2]):raise Incomplete("Single-page contract continued")
                    normalize(store,route,w,dataset,q,prior[2]);n=1
                    payload=prior[2]
                    nonempty=bool(payload if isinstance(payload,list) else payload.get("data",payload.get("rows")))
                if pilot:
                    record(store,snapshot_id,x,"pilot",dict(status="PARSED" if nonempty else "EMPTY_UNCERTIFIED",contract_version="1",pages=n,approved=False,coverage_verified=False))
                output.append(dict(x,status="EVIDENCE_ONLY" if dataset in ("open_orders","order_history") else "PARSED",pages=n,coverage_verified=False))
            except (ValueError,TypeError,KeyError,AttributeError,Incomplete) as exc:
                failed_datasets.add(dataset)
                output.append(dict(x,status="RAW_RETAINED_OR_INCOMPLETE",error=str(exc),coverage_verified=False))
            except URLError as exc:
                failed_datasets.add(dataset)
                output.append(dict(x,status="HTTP_INTERRUPTED",error=error_details(exc),coverage_verified=False))
            record(store,snapshot_id,x,"coverage",dict(x["coverage"] or {},address=w,params=q,status=output[-1]["status"],coverage_verified=False,approved=False))
            print(json.dumps({"progress":len(output),"total":len(plan),"dataset":dataset,"address":w,"status":output[-1]["status"]}),file=__import__("sys").stderr,flush=True)
    return dict(snapshot_id=snapshot_id,end_ms=end,eligible_count=len(wallets),wallets=wallets,blocked=BLOCKED,first_page_new_max=first_max,
        selected_datasets=sorted(selected),depth_days=depth,segment_days=segment,known_first_page_new_max=known_max,unquoted_count=sum(x["ceiling"] is None for x in plan),monthly_used_before=used,monthly_used_after=consumed(store),monthly_cap=policy[1] if policy else None,quote_summary=summarize(all_plan),pilot_quote_summary=summarize(candidates),pilot_mode=pilot,plan=plan,results=output,approved_kpis=False,
        complete=False,note="First-page cost only; coverage and blocked datasets remain uncertified. Live snapshots reuse exact retained receipts, not guaranteed fresh. Order evidence remains unapproved; historical coverage is not certified.")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--snapshot-id",type=int)
    p.add_argument("--reprocess-equity",action="store_true",help="Normalize retained equity receipts only; no network")
    p.add_argument("--risk-batch",action="store_true")
    p.add_argument("--reprocess-risk",action="store_true")
    p.add_argument("--risk-max-age",type=int,default=3600)
    p.add_argument("--portfolio-batch",action="store_true")
    p.add_argument("--reprocess-portfolio",action="store_true")
    p.add_argument("--portfolio-max-age",type=int,default=3600)
    p.add_argument("--pnl-batch",action="store_true")
    p.add_argument("--reprocess-pnl",action="store_true")
    p.add_argument("--trades-batch",action="store_true")
    p.add_argument("--reprocess-trades",action="store_true")
    p.add_argument("--allow-trade-split",action="store_true")
    p.add_argument("--equity-batch",action="store_true")
    p.add_argument("--validate-recovery",action="store_true")
    p.add_argument("--recover-equity",action="store_true",help="Audit or recover one admitted wallet from retained receipts")
    p.add_argument("--recovery-cap",type=int,default=0)
    p.add_argument("--recovery-wallets",nargs="+")
    p.add_argument("--recovery-batch-size",type=int,default=1)
    p.add_argument("--dataset-cap",type=int)
    p.add_argument("--quote",action="store_true")
    p.add_argument("--execute",action="store_true")
    p.add_argument("--monthly-cap",type=int)
    p.add_argument("--max-pages",type=int,default=5)
    p.add_argument("--datasets",nargs="+",choices=DATASETS)
    p.add_argument("--depth",type=int,choices=DEPTHS,default=88)
    p.add_argument("--segment",type=int,choices=DEPTHS,default=90)
    p.add_argument("--diagnose",action="store_true")
    p.add_argument("--pilot-validation",action="store_true")
    p.add_argument("--verbose-plan",action="store_true")
    a=p.parse_args()
    if a.execute and not a.snapshot_id:p.error("Explicit strict snapshot ID required for execution")
    s=NeonStore()
    try:
        sid=a.snapshot_id
        if sid is None:
            row=s.db.execute("SELECT id FROM whale.pipeline_runs WHERE mode='snapshot' AND status='completed' ORDER BY id DESC LIMIT 1").fetchone()
            if not row:raise ValueError("No completed snapshot")
            sid=row[0]
        if a.risk_batch or a.reprocess_risk:
            if not a.snapshot_id or a.portfolio_batch or a.reprocess_portfolio or a.pnl_batch or a.reprocess_pnl or a.trades_batch or a.reprocess_trades or a.equity_batch or a.reprocess_equity or a.recover_equity or a.validate_recovery or a.pilot_validation or a.diagnose or (a.datasets and a.datasets!=["risk"]):p.error("Separate risk batch and explicit snapshot required")
            from .risk_batch import batch,compact
            result=batch(s,sid,execute=a.execute,quote_only=a.quote,reprocess=a.reprocess_risk,monthly_cap=a.monthly_cap,dataset_cap=a.dataset_cap,batch_cap=a.recovery_cap,batch_size=a.recovery_batch_size,wallets=a.recovery_wallets,max_age_seconds=a.risk_max_age)
            print(json.dumps(result if a.verbose_plan else compact(result),indent=2,default=str));return
        if a.portfolio_batch or a.reprocess_portfolio:
            if not a.snapshot_id or a.pnl_batch or a.reprocess_pnl or a.trades_batch or a.reprocess_trades or a.equity_batch or a.reprocess_equity or a.recover_equity or a.validate_recovery or a.pilot_validation or a.diagnose or (a.datasets and a.datasets!=["account_portfolio"]):p.error("Separate portfolio batch and explicit snapshot required")
            from .portfolio_batch import batch,compact
            result=batch(s,sid,execute=a.execute,quote_only=a.quote,reprocess=a.reprocess_portfolio,monthly_cap=a.monthly_cap,dataset_cap=a.dataset_cap,batch_cap=a.recovery_cap,batch_size=a.recovery_batch_size,wallets=a.recovery_wallets,max_age_seconds=a.portfolio_max_age)
            print(json.dumps(result if a.verbose_plan else compact(result),indent=2,default=str));return
        if a.pnl_batch or a.reprocess_pnl:
            if not a.snapshot_id or a.trades_batch or a.reprocess_trades or a.equity_batch or a.reprocess_equity or a.recover_equity or a.validate_recovery or a.pilot_validation or a.diagnose or (a.datasets and a.datasets!=["pnl_calendar"]):p.error("Separate PnL batch and explicit snapshot required")
            from .pnl_batch import batch,compact
            result=batch(s,sid,depth=a.depth,execute=a.execute,quote_only=a.quote,reprocess=a.reprocess_pnl,monthly_cap=a.monthly_cap,dataset_cap=a.dataset_cap,batch_cap=a.recovery_cap,batch_size=a.recovery_batch_size,wallets=a.recovery_wallets,max_pages=a.max_pages)
            print(json.dumps(result if a.verbose_plan else compact(result),indent=2,default=str));return
        if a.trades_batch or a.reprocess_trades:
            if a.equity_batch or a.reprocess_equity or a.recover_equity or a.pilot_validation or a.diagnose or (a.datasets and a.datasets!=["completed_trades"]):p.error("Separate trades batch mode required")
            from .trades_batch import batch,compact
            result=batch(s,sid,depth=a.depth,execute=a.execute,quote_only=a.quote,reprocess=a.reprocess_trades,monthly_cap=a.monthly_cap,dataset_cap=a.dataset_cap,batch_cap=a.recovery_cap,batch_size=a.recovery_batch_size,wallets=a.recovery_wallets,max_pages=a.max_pages,allow_split=a.allow_trade_split)
            print(json.dumps(result if a.verbose_plan else compact(result),indent=2,default=str));return
        if a.reprocess_equity or a.equity_batch or (a.datasets==["equity_history"] and not a.recover_equity and not a.pilot_validation and not a.diagnose):
            if a.recover_equity or a.validate_recovery or a.pilot_validation or a.diagnose or (a.datasets and a.datasets!=["equity_history"]):p.error("Equity batch requires separate dataset mode")
            from .equity_batch import batch,compact
            result=batch(s,sid,depth=a.depth,segment=a.segment,execute=a.execute,quote_only=a.quote,monthly_cap=a.monthly_cap,dataset_cap=a.dataset_cap,batch_cap=a.recovery_cap,batch_size=a.recovery_batch_size,wallets=a.recovery_wallets,max_pages=a.max_pages,reprocess=a.reprocess_equity)
            if not a.verbose_plan:result=compact(result)
            print(json.dumps(result,indent=2,default=str))
            return
        if a.recover_equity:
            from .equity_recovery import recover
            result=recover(s,sid,depth=a.depth,quote_only=a.quote,execute=a.execute,monthly_cap=a.monthly_cap,recovery_cap=a.recovery_cap,wallets=a.recovery_wallets,batch_size=a.recovery_batch_size,dataset_cap=a.dataset_cap,validate_only=a.validate_recovery)
            print(json.dumps(result,indent=2,default=str))
            return
        if a.execute or a.quote or a.diagnose:
            from .equity_recovery import schema_preflight
            schema_preflight(s, equity=False)
        result=run(s,sid,a.execute,a.monthly_cap,a.quote,a.max_pages,a.datasets,a.depth,a.segment,a.diagnose,a.pilot_validation)
        if not a.verbose_plan:
            result.pop("plan",None);result.pop("wallets",None)
        print(json.dumps(result,indent=2,default=str))
    finally:s.close()
if __name__=="__main__":main()
