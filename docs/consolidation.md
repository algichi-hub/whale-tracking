# Block 10 consolidation
Manual, read-only shadow report: ` .\scripts\update_snapshot.ps1 -Consolidation `.
Run the full regression first with ` .\scripts\update_snapshot.ps1 `.
No Hyperdash HTTP requests, no KPI publication, no automatic approval.
The report reads the latest completed snapshot and current analysis favorites. It rejects mismatched wallet cutoffs. Baseline uses local margin history and local equity; experimental sizing uses prior premium equity (max 2h) and observed margins, with local margin precedence. Both are separate, and experimental results have approved=false, coverage_verified=false. A snapshot of a position after the historical cutoff is excluded. CTS comparison is descriptive only when exact cutoff and verified local coverage coincide; daily provider cutoffs are not exact. Provider round trips are compared to fill-derived round trips, never substituted.

## Durable pagination
`durable_pages.replay` walks an immutable initial query via exact ledger identities, regardless of expiry. Existing successful reconciled receipts are replayed without network. A missing page raises Incomplete by default. Optional future acquisition requires explicit approved PaidClient plus max_new; cursor replaces range while retaining other query filters. A repeated cursor, ambiguous receipt, sample or truncated response stops the chain. Callers must persist each page idempotently and only mark complete after terminal continuation. This helper is not yet wired into every legacy acquisition adapter; no live multi-page contract is certified. Never auto-retry an unknown charge.

## Dashboard
Migration 015 creates whale.dashboard_favorites, dashboard_kpis, dashboard_official_cts, dashboard_premium_positions, dashboard_premium_receipts. Connect Streamlit as whale_reader; filter KPI by model_version, profile, scope and window_days. The views show existing published KPIs and separately sourced official CTS and position observations; shadow report is not stored. Receipts omit raw payload. The catalog is shared, no automatic refresh. Pending: nonempty L1 action schema, live multipage contract, PnL90d route, expensive order and PnL endpoints.

No migrations delete data. No approvals are written. No scheduled jobs.
