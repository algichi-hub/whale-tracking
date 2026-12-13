"""Receipt quality evidence. Raw ledger remains immutable; signed values quarantined logically."""
from decimal import Decimal
from . import hyperdash_equity as eq

class IntegrityError(ValueError):
    pass

def analyze(payload,start,end,receipt_id):
    # Envelope and conflicting timestamps remain global integrity failures.
    rows=payload.get("data",payload.get("rows")) if isinstance(payload,dict) else payload
    if isinstance(rows,dict):rows=rows.get("rows")
    if not isinstance(rows,list):raise IntegrityError("Unrecognized equity envelope")
    accepted={};issues=[];observed={};signed_count=0;valid_count=0
    for i,row in enumerate(rows,1):
        try:
            t,v=eq.parse_page([row],start,end,allow_signed=True)[0]
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            code="INVALID_ROW"
            if isinstance(row,dict):
                raw_t=row.get("time",row.get("timestamp",row.get("snapshot_time",row.get("observed_at"))))
                raw_v=row.get("account_value",row.get("account_value_usd",row.get("equity_usd")))
                try:
                    ts=Decimal(str(raw_t))
                    if not ts.is_finite() or ts!=ts.to_integral_value():raise ValueError()
                    if not start<=ts<=end:code="TIMESTAMP_OUTSIDE_RANGE"
                    else:
                        try:
                            if not Decimal(str(raw_v)).is_finite():raise ValueError()
                            code="INVALID_OBSERVATION"
                        except Exception:code="INVALID_EQUITY"
                except Exception:code="INVALID_TIMESTAMP"
            issues.append(dict(receipt_id=receipt_id,row_number=i,code=code,raw=row))
            continue
        if t in observed and observed[t]!=v:raise IntegrityError("Conflicting duplicate timestamp")
        observed[t]=v
        if v<0:
            signed_count+=1
            issues.append(dict(receipt_id=receipt_id,row_number=i,code="NEGATIVE_EQUITY",time=t,value=str(v),raw=row))
        else:
            valid_count+=1;accepted[t]=v
    return dict(observed=sorted(observed.items()),accepted=sorted(accepted.items()),issues=issues,
        raw_count=len(rows),accepted_count=valid_count,quarantined_count=len(issues),negative_count=signed_count,
        malformed_count=len(issues)-signed_count)

def quality(evidence):
    issues=[x for e in evidence for x in e.get("issues",[])]
    from collections import Counter
    counts=dict(Counter(x["code"] for x in issues))
    return dict(quality_status="DATA_QUALITY_ERROR" if any(k!="NEGATIVE_EQUITY" for k in counts) else ("NEGATIVE_EQUITY" if issues else "NO_ANOMALIES_DETECTED"),
        kpi_status="BLOCKED" if issues else "UNVERIFIED",approved_kpis=False,
        raw_rows=sum(e.get("raw_count",e["rows"]) for e in evidence),
        accepted_rows=sum(e.get("accepted_count",e["rows"]) for e in evidence),
        quarantined_rows=len(issues),anomaly_counts=counts,
        affected_kpis=["ROI","ROE","drawdown_pct","sharpe_equity","effective_leverage","ROP","RMP","CTS"] if issues else [],
        issues=issues)

def persist(store,sid,wallet,request_hash,evidence,report):
    from .full_enrichment_checks import record
    q=quality(evidence)
    # Existing append-only validation table is the logical quarantine index.
    # Each issue carries the original row and receipt ordinal; no new schema needed.
    for e in evidence:
        if e.get("issues"):
            record(store,sid,dict(dataset="equity_history",hash=request_hash),"coverage",
                dict(status="DATA_QUALITY_EVIDENCE",address=wallet,receipt_id=e["id"],
                    raw_count=e["raw_count"],accepted_count=e["accepted_count"],
                    quarantined_count=len(e["issues"]),issues=e["issues"],approved=False,coverage_verified=False))
    record(store,sid,dict(dataset="equity_history",hash=request_hash),"coverage",
        dict(status=report["status"],address=wallet,receipt_ids=[e["id"] for e in evidence],
             quality_status=q["quality_status"],kpi_status=q["kpi_status"],approved=False,coverage_verified=False,
             raw_rows=q["raw_rows"],accepted_rows=q["accepted_rows"],quarantined_rows=q["quarantined_rows"]))

def normalized_rows(rows):
    # Never place unverified negative equity into the existing analytics series.
    # Original signed observations stay in the immutable receipt and quarantine evidence.
    return [(t,v) for t,v in rows if v>=0]
