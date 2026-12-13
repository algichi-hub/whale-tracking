-- Derived OR admission, preserving original order evidence.
CREATE OR REPLACE VIEW whale.combined_admission AS
 WITH base AS (
         SELECT s.id AS screening_run_id,
            c.address,
            w.alias,
            c.rank,
            c.metrics ->> 'copy_rank'::text AS copy_rank,
            c.metrics ->> 'capital_rank'::text AS capital_rank,
            p.id AS prefilter_run_id,
            p.details ->> 'window_end_ms'::text AS order_window_end_ms,
            (p.details -> 'prefilter'::text) -> c.address AS order_decision,
            c.metrics -> 'capital_metrics'::text AS stats,
            s.criteria -> 'admission_policy'::text AS policy
           FROM whale.screening_runs s
             JOIN whale.screening_candidates c ON c.run_id = s.id
             JOIN whale.wallets w ON w.address = c.address
             LEFT JOIN whale.pipeline_runs p ON p.id =
                CASE
                    WHEN (s.criteria ->> 'prefilter_run_id'::text) ~ '^[0-9]+$'::text THEN (s.criteria ->> 'prefilter_run_id'::text)::bigint
                    ELSE NULL::bigint
                END AND p.mode = 'combined_prefilter'::text AND (p.details ->> 'screening_run_id'::text) = s.id::text
          WHERE s.status = 'completed'::text AND (s.criteria ->> 'group'::text) = 'combined_copytraders_capital'::text AND ((s.criteria -> 'admission_policy'::text) ->> 'enabled'::text) = 'true'::text AND ((s.criteria -> 'admission_policy'::text) ->> 'admission_logic'::text) = 'OR'::text
        ), counts AS (
         SELECT base.screening_run_id,
            base.address,
            base.alias,
            base.rank,
            base.copy_rank,
            base.capital_rank,
            base.prefilter_run_id,
            base.order_window_end_ms,
            base.order_decision,
            base.stats,
            base.policy,
                CASE
                    WHEN (base.stats ->> 'trades_7d'::text) ~ '^[0-9]{1,9}$'::text THEN (base.stats ->> 'trades_7d'::text)::integer
                    ELSE NULL::integer
                END AS trades_7d,
                CASE
                    WHEN (base.stats ->> 'trades_30d'::text) ~ '^[0-9]{1,9}$'::text THEN (base.stats ->> 'trades_30d'::text)::integer
                    ELSE NULL::integer
                END AS trades_30d,
            COALESCE(base.order_decision ->> 'status'::text, 'PENDING'::text) AS order_status
           FROM base
        ), classified AS (
         SELECT counts.screening_run_id,
            counts.address,
            counts.alias,
            counts.rank,
            counts.copy_rank,
            counts.capital_rank,
            counts.prefilter_run_id,
            counts.order_window_end_ms,
            counts.order_decision,
            counts.stats,
            counts.policy,
            counts.trades_7d,
            counts.trades_30d,
            counts.order_status,
                CASE
                    WHEN counts.trades_7d IS NULL OR counts.trades_30d IS NULL OR counts.trades_7d > counts.trades_30d THEN 'INDETERMINATE'::text
                    WHEN counts.trades_7d <= (((counts.policy -> 'completed_trades'::text) ->> 'max_7d'::text)::integer) AND counts.trades_30d >= (((counts.policy -> 'completed_trades'::text) ->> 'min_30d'::text)::integer) AND counts.trades_30d <= (((counts.policy -> 'completed_trades'::text) ->> 'max_30d'::text)::integer) THEN 'COMPATIBLE'::text
                    ELSE 'EXCLUDED'::text
                END AS trade_status
           FROM counts
        )
 SELECT screening_run_id,
    address,
    alias,
    rank,
    copy_rank,
    capital_rank,
    prefilter_run_id,
    order_window_end_ms,
    order_status,
    order_decision ->> 'reason'::text AS order_reason,
    trades_7d,
    trades_30d,
    stats ->> 'updated_at'::text AS trade_stats_updated_at,
    trade_status,
        CASE
            WHEN order_status = 'COMPATIBLE'::text AND trade_status = 'COMPATIBLE'::text THEN 'COMPATIBLE_BOTH'::text
            WHEN order_status = 'COMPATIBLE'::text THEN 'COMPATIBLE_ORDERS'::text
            WHEN trade_status = 'COMPATIBLE'::text THEN 'COMPATIBLE_TRADES'::text
            WHEN order_status = 'PENDING'::text THEN 'PENDING'::text
            WHEN order_status = 'EXCLUDED'::text AND trade_status = 'EXCLUDED'::text THEN 'EXCLUDED'::text
            ELSE 'INDETERMINATE'::text
        END AS admission_status,
    order_status = 'COMPATIBLE'::text OR trade_status = 'COMPATIBLE'::text AS eligible,
    COALESCE((order_decision ->> 'coverage_verified'::text)::boolean, false) AS order_coverage_verified,
    policy
   FROM classified;
CREATE OR REPLACE VIEW whale.combined_eligible_wallets AS SELECT * FROM whale.combined_admission WHERE eligible;
GRANT SELECT ON whale.combined_admission,whale.combined_eligible_wallets TO whale_importer,whale_analytics,whale_reader;
