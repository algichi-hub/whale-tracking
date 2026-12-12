"""Read-only global enrichment inventory. A plan is never execution authorization."""
from collections import Counter
from datetime import datetime,timezone
from hashlib import sha256
import json
from .core import address
from .hyperdash_equity import DAY
from .hyperdash_client import ROUTES,request_spec
from .hyperdash_leverage import EARLIEST

BASIC=("equity_history","completed_trades","pnl90d","official_cts")
DEEP=BASIC+("pnl_calendar","l1_updateLeverage","l1_updateIsolatedMargin","account_portfolio","open_orders","order_history","risk")
PRIORITY={"deep":0,"basic":1,"review":2,"excluded":3}
# No live endpoint is certified by this planner. Keep costs and contracts explicit.
CONTRACTS=set()
SQL="""WITH latest AS (
 SELECT id,details FROM whale.pipeline_runs WHERE status='completed' AND mode='snapshot' ORDER BY id DESC LIMIT 1
), universe AS (
 SELECT w.address,w.alias,coalesce(a.protected,false) protected,
 coalesce((SELECT (value->'addresses') ? w.address FROM whale.pipeline_settings WHERE key='analysis_favorites'),false) favorite,
 l.details->'prefilter'->w.address->>'status' decision
 FROM whale.wallets w CROSS JOIN latest l LEFT JOIN whale.active_wallets a ON a.address=w.address
 WHERE l.details->'prefilter' ? w.address OR a.protected OR coalesce((SELECT (value->'addresses') ? w.address FROM whale.pipeline_settings WHERE key='analysis_favorites'),false)
), evidence AS (
 SELECT address,'equity_history' endpoint,count(*) n,min(observed_at) first,max(observed_at) last FROM whale.portfolio_history WHERE source='hyperdash' AND scope='account_value' GROUP BY address
 UNION ALL SELECT address,'pnl_calendar',count(*),min(day)::timestamp AT TIME ZONE 'UTC',max(day)::timestamp AT TIME ZONE 'UTC' FROM whale.daily_metrics WHERE source='hyperdash' AND scope='account_calendar' GROUP BY address
 UNION ALL SELECT address,'pnl90d',count(*),min(day)::timestamp AT TIME ZONE 'UTC',max(day)::timestamp AT TIME ZONE 'UTC' FROM whale.daily_metrics WHERE source='hyperdash' AND scope='perp_trading' GROUP BY address
 UNION ALL SELECT address,'completed_trades',count(*),min(closed_at),max(closed_at) FROM whale.trades WHERE source='hyperdash' GROUP BY address
 UNION ALL SELECT address,action_type::text,count(*),min(observed_at),max(observed_at) FROM whale.leverage_actions WHERE source='hyperdash' GROUP BY address,action_type
 UNION ALL SELECT address,'account_portfolio',count(*),min(observed_at),max(observed_at) FROM whale.position_leverage_observations WHERE source='hyperdash' GROUP BY address
 UNION ALL SELECT address,'official_cts',count(*),min(as_of),max(as_of) FROM whale.official_copy_scores WHERE source='hyperdash' GROUP BY address
 UNION ALL SELECT address,dataset,count(*),min(provider_at),max(provider_at) FROM whale.discipline_evidence WHERE source='hyperdash' GROUP BY address,dataset
) SELECT jsonb_build_object(
 'snapshot_id',(SELECT id FROM latest),'end_ms',(SELECT (details->>'window_end_ms')::bigint FROM latest),
 'wallets',coalesce((SELECT jsonb_agg(to_jsonb(u) ORDER BY address) FROM universe u),'[]'::jsonb),
 'evidence',coalesce((SELECT jsonb_agg(jsonb_build_object('address',e.address,'endpoint',e.endpoint,'n',e.n,'first_ms',(extract(epoch FROM e.first)*1000)::bigint,'last_ms',(extract(epoch FROM e.last)*1000)::bigint)) FROM evidence e JOIN universe u USING(address)),'[]'::jsonb),
 'checkpoints',coalesce((SELECT jsonb_agg(jsonb_build_object('address',c.address,'dataset',c.dataset,'details',c.details)) FROM whale.sync_checkpoints c JOIN universe u USING(address) WHERE source='hyperdash'),'[]'::jsonb),
 'ledger',coalesce((SELECT jsonb_agg(jsonb_build_object('endpoint',endpoint,'status',status,'hash',request_hash,'params',params,'actual',credits_actual,'estimate',credits_estimated,'current_month',requested_at>=date_trunc('month',now()),'cached',status='success' AND response IS NOT NULL AND expires_at>now(),'durable',status='success' AND response IS NOT NULL AND credits_actual IS NOT NULL AND credits_estimated IS NOT NULL AND credits_actual<=credits_estimated)) FROM whale.api_requests WHERE provider='hyperdash'),'[]'::jsonb),
 'catalog_runs',(SELECT count(*) FROM whale.market_catalog_runs WHERE source='hyperdash'),
 'policy',(SELECT jsonb_build_object('enabled',paid_enabled,'cap',monthly_credit_cap) FROM whale.api_policy WHERE provider='hyperdash')
)"""
def tier(w):
    if w.get("favorite") or w.get("protected"):return "deep"
    if w.get("decision")=="COMPATIBLE":return "basic"
    if w.get("decision")=="EXCLUDED":return "excluded"
    return "review"
def canonical(x):
    return sha256(json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
def build(inventory,cfg,max_requests=60):
    if type(max_requests) is not int or max_requests<1:raise ValueError("Invalid request cap")
    end=inventory.get("end_ms")
    if type(end) is not int or end<=0:raise ValueError("Completed snapshot required")
    start=end-90*DAY
    wallets={}
    for w in inventory["wallets"]:
        a=address(w["address"])
        if a in wallets:raise ValueError("Duplicate wallet inventory")
        wallets[a]=dict(w,address=a,tier=tier(w))
    ev={(r["address"],r["endpoint"]):r for r in inventory.get("evidence",[])}
    cp={(r["address"],r["dataset"]):r["details"] for r in inventory.get("checkpoints",[])}
    ledger=inventory.get("ledger",[])
    policy=inventory.get("policy") or {}
    used=sum((r.get("actual") if r.get("actual") is not None else r.get("estimate")) or 0 for r in ledger if r.get("current_month") and r["status"] in ("planned","success","error"))
    unresolved=any(r["status"]=="planned" or (r["status"]=="error" and r.get("actual") is None) or (r["status"]=="success" and r.get("current_month") and r.get("actual") is None and r["endpoint"]!="copytraders") for r in ledger)
    items=[]
    for a,w in sorted(wallets.items(),key=lambda x:(PRIORITY[x[1]["tier"]],x[0])):
        endpoints=DEEP if w["tier"]=="deep" else BASIC if w["tier"]=="basic" else ()
        for ep in endpoints:
            e=ev.get((a,ep.removeprefix("l1_")),{})
            dataset={"completed_trades":"completed_trades"}.get(ep,ep)
            checkpoint=cp.get((a,dataset),{})
            lo=max(start,EARLIEST) if ep.startswith("l1_") else start
            # Only terminal checkpoints with explicit bounds certify scanned intervals.
            complete=ep in ("completed_trades","l1_updateLeverage","l1_updateIsolatedMargin") and checkpoint.get("start",end)<=lo and checkpoint.get("end",0)>=end
            incremental_start=lo
            if ep in ("completed_trades","l1_updateLeverage","l1_updateIsolatedMargin") and checkpoint.get("start",end)<=lo<=checkpoint.get("end",0)<end:
                incremental_start=max(lo,checkpoint["end"]-DAY)
            status="SCANNED_INTERVAL" if complete else "PARTIAL_OR_UNVERIFIED" if e.get("n",0) else "MISSING"
            items.append(dict(address=a,alias=w.get("alias"),tier=w["tier"],endpoint=ep,start_ms=incremental_start,end_ms=end,evidence_count=e.get("n",0),first_ms=e.get("first_ms"),last_ms=e.get("last_ms"),coverage=status,request_needed=not complete))
    if wallets:
        items.append(dict(address=None,alias=None,tier="deep",endpoint="market_catalog",start_ms=None,end_ms=end,evidence_count=inventory.get("catalog_runs",0),coverage="PARTIAL_OR_UNVERIFIED" if inventory.get("catalog_runs") else "MISSING",request_needed=not inventory.get("catalog_runs")))
    pending=[r for r in items if r["request_needed"]]
    pending.sort(key=lambda r:(PRIORITY[r["tier"]],r["endpoint"]!="market_catalog",r["address"] or "",r["endpoint"]))
    remaining=max(0,(policy.get("cap") or 0)-used)
    for i,r in enumerate(pending):
        r["identity"]=canonical([r["address"],r["endpoint"],r["start_ms"],r["end_ms"]])
        estimate=cfg.get("estimates",{}).get(r["endpoint"])
        r["estimate"]=estimate if type(estimate) is int and estimate>0 else None
        # Match only exact adapter query shapes, never an approximate wallet/endpoint cache hit.
        ep=r["endpoint"]; params=None; route=ep
        if ep.startswith("l1_"):
            route="l1_actions";params={"action_type":ep[3:],"start_time":r["start_ms"],"end_time":r["end_ms"],"limit":1000}
        elif ep=="completed_trades":params={"start_time":r["start_ms"],"end_time":r["end_ms"],"limit":500}
        elif ep=="account_portfolio":params={"all_dexes":"true"}
        if params is not None and route in ROUTES:
            _,h=request_spec(route,r["address"],params)
            r["request_hash"]=h
            r["cache_available"]=any(x["endpoint"]==route and x["hash"]==h and (x.get("durable") or x.get("cached")) for x in ledger)
            r["unresolved_exact_request"]=any(x["endpoint"]==route and x["hash"]==h and x["status"]=="error" for x in ledger)
        else:
            r["cache_available"]=False;r["unresolved_exact_request"]=False
        reasons=[]
        if not cfg.get("enabled") or not policy.get("enabled"):reasons.append("paid_disabled")
        if remaining<=0:reasons.append("budget_exhausted")
        if unresolved or r["unresolved_exact_request"]:reasons.append("unreconciled_ledger")
        if r["cache_available"]:reasons.append("cached_page_replay_first")
        if r["endpoint"] not in CONTRACTS:reasons.append("contract_unverified")
        if r["estimate"] is None:reasons.append("unknown_cost")
        if i>=max_requests:reasons.append("outside_request_cap")
        r["blockers"]=reasons
        r["authorized"]=False
    return dict(snapshot_id=inventory["snapshot_id"],end_ms=end,wallet_counts=dict(Counter(w["tier"] for w in wallets.values())),
        endpoint_counts=dict(Counter(r["endpoint"] for r in pending)),coverage_counts=dict(Counter(r["coverage"] for r in items)),total_candidates=len(pending),
        max_requests=max_requests,first_batch_candidates=min(max_requests,len(pending)),estimated_credits=None if any(r["estimate"] is None for r in pending) else sum(r["estimate"] for r in pending),
        monthly_cap=policy.get("cap"),recorded_monthly_credits=used,remaining_budget=remaining,unresolved_ledger=unresolved,network_calls=0,authorized_requests=0,cached_first_pages=sum(r["cache_available"] for r in pending),
        wallets=list(wallets.values()),items=items,plan_id=canonical([inventory["snapshot_id"],[(r["identity"],r["blockers"]) for r in pending]]))
def inventory(store):
    row=store.db.execute(SQL).fetchone()
    if not row or not row[0]:raise RuntimeError("Inventory unavailable")
    return row[0]
