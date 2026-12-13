"""Combined Copytrade + Capital discovery and free, resumable order prefilter.

Discovery is opt-in and capped; a prefilter run never invokes the paid API.
A completed prefilter is an analytical selection, not live copytrade membership.
"""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation
import re
import time

from .hyperdash_client import PaidClient, request_spec
from .neon_store import NeonStore
from .order_prefilter import acquire as screen
from .snapshot import config
from .resilience import policy

GROUP = "combined_copytraders_capital"
MODE = "combined_prefilter"
LOCK = 426091
QUERY = {"sort": "accountValue", "order": "desc", "limit": 100}
TERMINAL = {"COMPATIBLE", "EXCLUDED", "INDETERMINATE"}


def wallet(value):
    a = str(value).lower()
    if not re.fullmatch(r"0x[0-9a-f]{40}", a):
        raise ValueError("Invalid wallet address")
    return a


def normalize_capital(payload):
    if not isinstance(payload, dict) or payload.get("meta", {}).get("sample"):
        raise ValueError("Expected real screener response")
    rows = payload.get("data")
    if not isinstance(rows, list) or len(rows) != 100:
        raise ValueError("Expected complete Capital100")
    result = []
    last = None
    for row in rows:
        try:
            value = Decimal(str(row["account_value"]))
            if not value.is_finite() or value < 0 or (last is not None and value > last):
                raise ValueError("Invalid descending account value")
            last = value
        except (KeyError, InvalidOperation, TypeError) as exc:
            raise ValueError("Invalid capital row") from exc
        result.append(dict(row, address=wallet(row["address"])))
    if len({r["address"] for r in result}) != 100:
        raise ValueError("Duplicate capital wallets")
    return result


def combine(copy_rows, capital_rows):
    """Preserve both ranks; provider PnL rank is not the capital rank."""
    rows = {}
    if len(copy_rows) != 100 or sorted(r[1] for r in copy_rows) != list(range(1, 101)):
        raise ValueError("Incomplete Copytrade100")
    for a, rank, metrics in sorted(copy_rows, key=lambda r: r[1]):
        a = wallet(a)
        if a in rows:
            raise ValueError("Duplicate copy wallets")
        rows[a] = {"copy_rank": rank, "capital_rank": None,
                   "copy_metrics": metrics, "capital_metrics": None}
    if len(capital_rows) != 100 or len({wallet(r["address"]) for r in capital_rows}) != 100:
        raise ValueError("Incomplete Capital100")
    for rank, metrics in enumerate(capital_rows, 1):
        a = wallet(metrics["address"])
        row = rows.setdefault(a, {"copy_rank": None, "capital_rank": None,
                                  "copy_metrics": None, "capital_metrics": None})
        row.update(capital_rank=rank, capital_metrics=metrics)
    return list(rows.items())


def load_members(db, screening_id):
    row = db.execute("SELECT criteria FROM whale.screening_runs WHERE id=%s AND status='completed'",
                     (screening_id,)).fetchone()
    if not row or row[0].get("group") != GROUP:
        raise ValueError("Unknown combined discovery")
    rows = list(db.execute("SELECT address,metrics FROM whale.screening_candidates WHERE run_id=%s ORDER BY rank,address",
                           (screening_id,)))
    addresses = [wallet(a) for a, _ in rows]
    if not 100 <= len(rows) <= 200 or len(set(addresses)) != len(rows):
        raise ValueError("Invalid combined membership")
    for key in ("copy_rank", "capital_rank"):
        ranks = [m[key] for _, m in rows if m.get(key) is not None]
        if sorted(ranks) != list(range(1, 101)):
            raise ValueError("Missing or repeated source rank")
    return addresses


def admission_policy(cfg):
    """Validate independent completed-trade admission."""
    if cfg.get("enabled") is not True or cfg.get("admission_logic") != "OR":
        raise ValueError("Enabled OR admission policy required")
    t = cfg.get("completed_trades")
    if not isinstance(t, dict) or any(type(t.get(k)) is not int for k in ("min_30d", "max_30d", "max_7d")):
        raise ValueError("Integer completed-trade thresholds required")
    if not 0 <= t["min_30d"] <= t["max_30d"] or not 0 <= t["max_7d"] <= t["max_30d"]:
        raise ValueError("Invalid completed-trade thresholds")
    return dict(enabled=True, admission_logic="OR", completed_trades={k:t[k] for k in ("min_30d", "max_30d", "max_7d")})


def order_config(cfg):
    return {k:v for k,v in cfg.items() if k not in ("admission_logic", "completed_trades")}


def admission_summary(db, screening_id):
    counts = dict(db.execute("""SELECT admission_status,count(*) FROM whale.combined_admission
        WHERE screening_run_id=%s GROUP BY admission_status ORDER BY admission_status""", (screening_id,)))
    if not 100 <= sum(counts.values()) <= 200:
        raise ValueError("Missing or incomplete combined admission view")
    return dict(screening_run_id=screening_id, total=sum(counts.values()),
                eligible=sum(n for k,n in counts.items() if k.startswith("COMPATIBLE_")),
                statuses=counts)


def publish_admission(store, screening_id):
    """Reimport derived eligibility from stored rows; no HTTP calls."""
    load_members(store.db, screening_id)
    value = admission_policy(config("prefilter"))
    with store.db.transaction():
        store.db.execute("UPDATE whale.screening_runs SET criteria=criteria||%s WHERE id=%s",
                         (store.json({"admission_policy":value}),screening_id))
        return admission_summary(store.db, screening_id)


def discover(store, credit_cap):
    """Reuse recent Copytrade and combined rankings; at most one paid data call."""
    if type(credit_cap) is not int or credit_cap < 1:
        raise ValueError("Explicit positive discovery credit cap required")
    db = store.db
    copy = db.execute("""SELECT id FROM whale.screening_runs
        WHERE status='completed' AND criteria->>'group'='copytraders'
          AND created_at>=now()-interval '30 days' ORDER BY id DESC LIMIT 1""").fetchone()
    if not copy:
        raise RuntimeError("Refresh Copytrade100 first")
    copy_id = copy[0]
    prior = db.execute("""SELECT id FROM whale.screening_runs
        WHERE status='completed' AND criteria->>'group'=%s
          AND criteria->>'copytrade_run_id'=%s AND created_at>=now()-interval '24 hours'
        ORDER BY id DESC LIMIT 1""", (GROUP, str(copy_id))).fetchone()
    if prior:
        publish_admission(store, prior[0])
        return prior[0]
    copy_rows = list(db.execute("SELECT address,rank,metrics FROM whale.screening_candidates WHERE run_id=%s ORDER BY rank",
                                (copy_id,)))
    # Fail before paying if the original ranking is incomplete.
    if len(copy_rows) != 100 or sorted(r[1] for r in copy_rows) != list(range(1, 101)) or len({wallet(r[0]) for r in copy_rows}) != 100:
        raise ValueError("Invalid Copytrade100")
    client = PaidClient(store, approved=True, max_requests=1, max_pages=1)
    payload = client.page("trader_screener", params=QUERY, estimate=credit_cap, ttl_seconds=86400)
    capital = normalize_capital(payload)
    combined = combine(copy_rows, capital)
    _, digest = request_spec("trader_screener", params=QUERY)
    receipt = db.execute("""SELECT id FROM whale.api_requests WHERE provider='hyperdash'
        AND endpoint='trader_screener' AND request_hash=%s AND status='success'
        ORDER BY id DESC LIMIT 1""", (digest,)).fetchone()
    if not receipt:
        raise RuntimeError("Missing discovery receipt")
    criteria = dict(group=GROUP, copytrade_run_id=copy_id, capital_sort="accountValue",
                    capital_limit=100, prefilter_status="pending",
                    admission_policy=admission_policy(config("prefilter")))
    with db.transaction():
        run_id = db.execute("""INSERT INTO whale.screening_runs(criteria,source_request_id,status)
            VALUES (%s,%s,'completed') RETURNING id""",
            (store.json(criteria), receipt[0])).fetchone()[0]
        for rank, (a, metrics) in enumerate(combined, 1):
            db.execute("INSERT INTO whale.wallets(address) VALUES (%s) ON CONFLICT(address) DO NOTHING", (a,))
            db.execute("""INSERT INTO whale.screening_candidates(run_id,address,rank,metrics)
                VALUES (%s,%s,%s,%s)""", (run_id, a, rank, store.json(metrics)))
    return run_id


def validate_config(cfg):
    if not cfg.get("enabled") or cfg.get("protected_wallets_exempt") is not False:
        raise ValueError("Combined prefilter must be strict for every wallet")
    windows = cfg["windows"]
    for d in (7, 30, 60, 90):
        cap = windows[str(d)]["max_orders"]
        if type(cap) is not int or cap < 1:
            raise ValueError("Invalid order threshold")
    minimum = windows["90"]["min_orders"]
    if type(minimum) is not int or not 0 <= minimum <= windows["90"]["max_orders"]:
        raise ValueError("Invalid minimum")
    return cfg


def summarize(addresses, decisions):
    if set(decisions) - set(addresses):
        raise ValueError("Decision outside discovery")
    if any(d.get("status") not in TERMINAL for d in decisions.values()):
        raise ValueError("Invalid decision status")
    counts = Counter(d["status"] for d in decisions.values())
    return dict(wallet_count=len(addresses), wallets_processed=len(decisions),
                pending_count=len(addresses)-len(decisions),
                accepted_count=counts["COMPATIBLE"], excluded_count=counts["EXCLUDED"],
                indeterminate_count=counts["INDETERMINATE"])


def prepare(store, screening_id, reuse_snapshot=None):
    """Pin one common cutoff. Reuse decisions only from that exact cutoff."""
    db = store.db
    addresses = load_members(db, screening_id)
    prior = db.execute("""SELECT id FROM whale.pipeline_runs WHERE mode=%s
        AND details->>'screening_run_id'=%s AND status IN ('partial','completed')
        ORDER BY id DESC LIMIT 1""", (MODE, str(screening_id))).fetchone()
    if prior:
        publish_admission(store, screening_id)
        return prior[0]
    full_cfg = config("prefilter")
    rule = admission_policy(full_cfg)
    cfg = order_config(full_cfg)
    cfg["protected_wallets_exempt"] = False
    validate_config(cfg)
    end = int(time.time() // 3600 * 3600000)
    decisions = {}
    if reuse_snapshot is not None:
        row = db.execute("""SELECT details FROM whale.pipeline_runs
            WHERE id=%s AND mode='snapshot' AND status='completed'""", (reuse_snapshot,)).fetchone()
        if not row or not row[0].get("strict_prefilter") or order_config(row[0].get("prefilter_config") or {}) != cfg:
            raise ValueError("Source snapshot does not match strict prefilter")
        old = row[0]
        end = int(old["window_end_ms"])
        decisions = {a: old["prefilter"][a] for a in addresses if a in old["prefilter"]}
    details = dict(screening_run_id=screening_id, source_snapshot_id=reuse_snapshot,
                   window_end_ms=end, prefilter_config=cfg, strict_prefilter=True,
                   prefilter=decisions, validated=False,
                   note="Analytical order prefilter only; no premium enrichment")
    details.update(summarize(addresses, decisions))
    state = "partial" if details["pending_count"] else "completed"
    with db.transaction():
        run_id = db.execute("""INSERT INTO whale.pipeline_runs(mode,status,details,finished_at)
            VALUES (%s,%s,%s,CASE WHEN %s='completed' THEN now() END) RETURNING id""",
            (MODE, state, store.json(details), state)).fetchone()[0]
        db.execute("""UPDATE whale.screening_runs SET criteria=criteria||%s WHERE id=%s""",
                   (store.json(dict(prefilter_run_id=run_id,prefilter_status=state,admission_policy=rule)),screening_id))
    return run_id


def persist(store, run_id, details, addresses):
    details.update(summarize(addresses, details["prefilter"]))
    state = "partial" if details["pending_count"] else "completed"
    with store.db.transaction():
        store.db.execute("""UPDATE whale.pipeline_runs SET status=%s,details=%s,
            finished_at=CASE WHEN %s='completed' THEN now() ELSE NULL END WHERE id=%s AND mode=%s""",
            (state, store.json(details), state, run_id, MODE))
        store.db.execute("UPDATE whale.screening_runs SET criteria=criteria||%s WHERE id=%s",
            (store.json(dict(prefilter_status=state,prefilter_run_id=run_id)),
             details["screening_run_id"]))
    return state


def resume(store, run_id, max_wallets=None, *, acquire=screen):
    """Keep terminal decisions; process pending wallets with free API/checkpoints."""
    if max_wallets is not None and (type(max_wallets) is not int or max_wallets < 1):
        raise ValueError("Invalid wallet cap")
    row = store.db.execute("""SELECT details FROM whale.pipeline_runs WHERE id=%s AND mode=%s
        AND status IN ('partial','completed')""", (run_id, MODE)).fetchone()
    if not row:
        raise ValueError("Unknown combined prefilter run")
    details = row[0]
    cfg = validate_config(details["prefilter_config"])
    if details.get("strict_prefilter") is not True:
        raise ValueError("Strict prefilter required")
    addresses = load_members(store.db, details["screening_run_id"])
    if details["wallet_count"] != len(addresses):
        raise ValueError("Discovery membership changed")
    end = int(details["window_end_ms"])
    if not 0 < end <= int(time.time()*1000):
        raise ValueError("Invalid cutoff")
    decisions = details["prefilter"]
    summarize(addresses, decisions)
    pending = [a for a in addresses if a not in decisions]
    for a in pending[:max_wallets]:
        result = acquire(store, a, end, cfg, store.get("wallet_meta:"+a))
        if result.get("status") not in TERMINAL:
            raise ValueError("Invalid prefilter result")
        decisions[a] = {k:v for k,v in result.items() if k != "fills"}
        persist(store, run_id, details, addresses)
        print(f"{len(decisions)}/{len(addresses)} {a} {result['status']} {result.get('reason','')}", flush=True)
    state = persist(store, run_id, details, addresses)
    return dict(run_id=run_id, status=state, **summarize(addresses, decisions))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--discover", action="store_true")
    modes.add_argument("--prepare", type=int, metavar="SCREENING_RUN_ID")
    modes.add_argument("--run-id", type=int)
    modes.add_argument("--reimport-admission", type=int, metavar="SCREENING_RUN_ID")
    p.add_argument("--estimated-credits", type=int)
    p.add_argument("--reuse-snapshot-id", type=int)
    p.add_argument("--allow-network", action="store_true")
    p.add_argument("--max-wallets", type=int)
    a = p.parse_args(argv)
    if a.discover and (not a.allow_network or not a.estimated_credits or a.estimated_credits < 1):
        p.error("Discovery requires explicit network approval and credit cap")
    if a.run_id and not a.allow_network:
        p.error("Explicit --allow-network required for free acquisition")
    if a.estimated_credits is not None and not a.discover:
        p.error("Credit ceiling applies to discovery only")
    if a.reuse_snapshot_id is not None and a.prepare is None:
        p.error("Reuse applies to preparation only")
    if a.max_wallets is not None and a.run_id is None:
        p.error("Wallet cap applies to resume only")
    cfg = config("screening")
    store = NeonStore(network=cfg.get("network"), resilience=policy(cfg.get("database_resilience")))
    try:
        if store.db.execute("SELECT current_user").fetchone()[0] != "whale_importer":
            raise RuntimeError("Incorrect importer role")
        if not store.db.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            raise RuntimeError("Another snapshot worker is active")
        if a.discover:
            print("Combined screening run", discover(store, a.estimated_credits))
        elif a.prepare is not None:
            print("Combined prefilter run", prepare(store, a.prepare, a.reuse_snapshot_id))
        elif a.reimport_admission is not None:
            print(publish_admission(store, a.reimport_admission))
        else:
            print(resume(store, a.run_id, a.max_wallets))
            row = store.db.execute("SELECT details->>'screening_run_id' FROM whale.pipeline_runs WHERE id=%s", (a.run_id,)).fetchone()
            if row:
                print(publish_admission(store, int(row[0])))
    finally:
        store.close()


if __name__ == "__main__":
    main()
