-- AV2: derived research, no acquisition or financial approval.

CREATE OR REPLACE VIEW whale.av2_universe AS
SELECT p.id AS manifest_id,
    w.address,
    w.wallet_id,
    w.alias,
    (j.value ->> 'inherited'::text)::boolean AS inherited,
    j.value ->> 'admission_status'::text AS admission_status,
        CASE
            WHEN (j.value ->> 'inherited'::text)::boolean THEN (p.details ->> 'source_snapshot_id'::text)::bigint
            ELSE p.id
        END AS evidence_snapshot_id,
    to_timestamp(((p.details ->> 'window_end_ms'::text)::double precision) / 1000::double precision) AS window_end,
    to_timestamp(((p.details ->> 'window_end_ms'::text)::double precision) / 1000::double precision) - '88 days'::interval AS window_start
   FROM whale.pipeline_runs p
     CROSS JOIN LATERAL jsonb_each(p.details -> 'members'::text) j(key, value)
     JOIN whale.wallets w ON w.address = j.key
  WHERE p.mode = 'differential_enrichment'::text AND p.status = 'completed'::text;

CREATE OR REPLACE VIEW whale.av2_coverage AS
SELECT u.manifest_id,
    u.address,
    u.alias,
    d.dataset,
    COALESCE(c.details ->> 'status'::text, 'MISSING'::text) AS status,
    COALESCE(c.details -> 'issues'::text, '[]'::jsonb) AS issues,
    c.details,
    c.recorded_at,
    false AS coverage_certified
   FROM whale.av2_universe u
     CROSS JOIN ( VALUES ('equity_history'::text), ('completed_trades'::text), ('pnl_calendar'::text), ('account_portfolio'::text), ('risk'::text)) d(dataset)
     LEFT JOIN LATERAL ( SELECT c_1.details,
            c_1.recorded_at
           FROM whale.full_enrichment_checks c_1
          WHERE c_1.snapshot_id = u.evidence_snapshot_id AND c_1.dataset = d.dataset AND c_1.check_kind = 'coverage'::text AND (c_1.details ->> 'address'::text) = u.address
          ORDER BY c_1.recorded_at DESC, c_1.digest DESC
         LIMIT 1) c ON true;

CREATE OR REPLACE VIEW whale.av2_equity AS
WITH e AS (
         SELECT u.manifest_id,
            u.address,
            p.observed_at,
            p.equity_usd,
            max(p.equity_usd) OVER (PARTITION BY u.manifest_id, u.address ORDER BY p.observed_at) AS peak,
            lag(p.observed_at) OVER (PARTITION BY u.manifest_id, u.address ORDER BY p.observed_at) AS prev
           FROM whale.av2_universe u
             JOIN whale.portfolio_history p ON p.address = u.address AND p.source = 'hyperdash'::text AND p.scope = 'account_value'::text AND p.observed_at >= u.window_start AND p.observed_at < u.window_end AND p.equity_usd >= 0::numeric
        )
 SELECT manifest_id,
    address,
    count(*) AS samples,
    min(observed_at) AS first_at,
    max(observed_at) AS last_at,
    (array_agg(equity_usd ORDER BY observed_at))[1] AS initial_equity,
    (array_agg(equity_usd ORDER BY observed_at DESC))[1] AS final_equity,
    avg(equity_usd) AS mean_equity,
    min(equity_usd) AS min_equity,
    max(equity_usd) AS max_equity,
    max((peak - equity_usd) / NULLIF(peak, 0::numeric)) AS observed_drawdown,
    max(EXTRACT(epoch FROM observed_at - prev) / 3600::numeric) AS max_gap_hours
   FROM e
  GROUP BY manifest_id, address;

CREATE OR REPLACE VIEW whale.av2_trade_evidence AS
SELECT u.manifest_id,
    t.address,
    t.trade_id,
    t.market,
    t.side,
    t.opened_at,
    t.closed_at,
    t.net_pnl_usd,
    t.notional_usd,
    t.fee_usd,
    t.funding_usd,
    e.equity_usd AS entry_equity,
    e.observed_at AS equity_at,
    t.net_pnl_usd / NULLIF(e.equity_usd, 0::numeric) AS relative_pnl,
    t.notional_usd / NULLIF(e.equity_usd, 0::numeric) AS nominal_ratio,
        CASE
            WHEN t.market ~~ '#%'::text THEN 'outcome'::text
            WHEN t.market ~~ '@%'::text THEN 'spot'::text
            WHEN t.market ~~ '%:%'::text THEN 'hip3'::text
            WHEN t.market = ANY (ARRAY['PAXG'::text, 'XAUT'::text]) THEN 'tokenized_gold'::text
            ELSE 'native_candidate'::text
        END AS market_scope
   FROM whale.av2_universe u
     JOIN whale.trades t ON t.address = u.address AND t.source = 'hyperdash'::text AND t.closed_at >= u.window_start AND t.closed_at < u.window_end
     LEFT JOIN LATERAL ( SELECT p.equity_usd,
            p.observed_at
           FROM whale.portfolio_history p
          WHERE p.address = t.address AND p.source = 'hyperdash'::text AND p.scope = 'account_value'::text AND p.observed_at <= t.opened_at AND p.observed_at >= (t.opened_at - '02:00:00'::interval) AND p.observed_at >= u.window_start AND p.equity_usd >= 100::numeric
          ORDER BY p.observed_at DESC
         LIMIT 1) e ON true;

CREATE OR REPLACE VIEW whale.av2_assets AS
SELECT manifest_id,
    address,
    market,
    market_scope,
    count(*) AS trades,
    count(*) FILTER (WHERE net_pnl_usd > 0::numeric) AS wins,
    sum(net_pnl_usd) AS net_pnl,
    avg(relative_pnl) AS mean_relative_pnl,
    count(relative_pnl) AS relative_n,
    sum(notional_usd) AS notional
   FROM whale.av2_trade_evidence
  GROUP BY manifest_id, address, market, market_scope;

CREATE OR REPLACE VIEW whale.av2_metrics AS
WITH t AS (
         SELECT av2_trade_evidence.manifest_id,
            av2_trade_evidence.address,
            av2_trade_evidence.trade_id,
            av2_trade_evidence.market,
            av2_trade_evidence.side,
            av2_trade_evidence.opened_at,
            av2_trade_evidence.closed_at,
            av2_trade_evidence.net_pnl_usd,
            av2_trade_evidence.notional_usd,
            av2_trade_evidence.fee_usd,
            av2_trade_evidence.funding_usd,
            av2_trade_evidence.entry_equity,
            av2_trade_evidence.equity_at,
            av2_trade_evidence.relative_pnl,
            av2_trade_evidence.nominal_ratio,
            av2_trade_evidence.market_scope,
            row_number() OVER (PARTITION BY av2_trade_evidence.manifest_id, av2_trade_evidence.address ORDER BY av2_trade_evidence.relative_pnl DESC NULLS LAST, av2_trade_evidence.trade_id) AS best_relative,
            floor(EXTRACT(epoch FROM av2_trade_evidence.closed_at) / 86400::numeric)::bigint AS day_bucket
           FROM whale.av2_trade_evidence
          WHERE av2_trade_evidence.market_scope <> ALL (ARRAY['outcome'::text, 'spot'::text])
        ), a AS (
         SELECT t.manifest_id,
            t.address,
            count(*) AS trades,
            count(*) FILTER (WHERE t.net_pnl_usd > 0::numeric) AS wins,
            count(t.relative_pnl) AS relative_n,
            sum(t.net_pnl_usd) AS net_pnl,
            sum(t.net_pnl_usd) FILTER (WHERE t.net_pnl_usd > 0::numeric) AS gross_profit,
            - sum(t.net_pnl_usd) FILTER (WHERE t.net_pnl_usd < 0::numeric) AS gross_loss,
            avg(t.relative_pnl) AS mean_relative_pnl,
            avg(t.relative_pnl) FILTER (WHERE t.best_relative > 3) AS ex_top3_mean,
            stddev_samp(t.relative_pnl) AS relative_sd,
            min(t.relative_pnl) AS worst_relative,
            avg(t.nominal_ratio) AS mean_nominal_ratio,
            percentile_cont(0.5::double precision) WITHIN GROUP (ORDER BY (t.nominal_ratio::double precision)) AS median_nominal_ratio,
            count(DISTINCT t.market) AS markets,
            count(DISTINCT t.day_bucket) AS active_days,
            max(t.closed_at) AS last_close,
            avg(EXTRACT(epoch FROM t.closed_at - t.opened_at) / 3600::numeric) AS mean_hold_hours
           FROM t
          GROUP BY t.manifest_id, t.address
        ), b AS (
         SELECT t.manifest_id,
            t.address,
            floor(EXTRACT(epoch FROM t.closed_at) / 604800::numeric)::bigint AS week_bucket,
            sum(t.net_pnl_usd) AS pnl
           FROM t
          GROUP BY t.manifest_id, t.address, (floor(EXTRACT(epoch FROM t.closed_at) / 604800::numeric)::bigint)
        ), c AS (
         SELECT b.manifest_id,
            b.address,
            count(*) AS active_weeks,
            count(*) FILTER (WHERE b.pnl > 0::numeric) AS positive_weeks
           FROM b
          GROUP BY b.manifest_id, b.address
        )
 SELECT u.manifest_id,
    u.address,
    u.alias,
    u.inherited,
    u.admission_status,
    COALESCE(a.trades, 0::bigint) AS trades,
    a.wins,
    a.wins::numeric / NULLIF(a.trades, 0)::numeric AS win_rate,
    a.relative_n,
    a.net_pnl,
    a.gross_profit / NULLIF(a.gross_loss, 0::numeric) AS profit_factor,
    a.gross_loss,
    a.mean_relative_pnl,
    a.ex_top3_mean,
    a.relative_sd,
    a.worst_relative,
    a.mean_nominal_ratio,
    a.median_nominal_ratio,
    a.markets,
    a.active_days,
    a.mean_hold_hours,
    a.last_close,
    c.active_weeks,
    c.positive_weeks,
    e.samples,
    e.initial_equity,
    e.final_equity,
    e.mean_equity,
    e.observed_drawdown,
    e.max_gap_hours,
    e.first_at,
    e.last_at,
    (e.final_equity - e.initial_equity) / NULLIF(e.initial_equity, 0::numeric) AS raw_equity_change,
    a.relative_n::numeric / NULLIF(a.trades, 0)::numeric AS relative_coverage
   FROM whale.av2_universe u
     LEFT JOIN a USING (manifest_id, address)
     LEFT JOIN c USING (manifest_id, address)
     LEFT JOIN whale.av2_equity e USING (manifest_id, address);

CREATE OR REPLACE VIEW whale.av2_risk AS
SELECT u.manifest_id,
    u.address,
    p.details ->> 'status'::text AS portfolio_status,
    r.details ->> 'status'::text AS risk_status,
    p.details ->> 'observed_ms'::text AS portfolio_ms,
    r.details ->> 'observed_ms'::text AS risk_ms,
    p.details -> 'markets'::text AS positions,
    p.details ->> 'gross_notional'::text AS gross_notional,
    p.details ->> 'account_equity'::text AS reported_equity,
    p.details ->> 'effective_leverage'::text AS reported_leverage,
    p.details -> 'margin_modes'::text AS margin_modes,
    r.details -> 'projection'::text AS risk_projection,
    r.details -> 'portfolio_comparison'::text AS comparison,
        CASE
            WHEN (p.details ->> 'observed_ms'::text) IS NOT NULL AND (r.details ->> 'observed_ms'::text) IS NOT NULL THEN abs(((p.details ->> 'observed_ms'::text)::bigint) - ((r.details ->> 'observed_ms'::text)::bigint))
            ELSE NULL::bigint
        END AS skew_ms,
    false AS scope_certified
   FROM whale.av2_universe u
     LEFT JOIN whale.av2_coverage p ON p.manifest_id = u.manifest_id AND p.address = u.address AND p.dataset = 'account_portfolio'::text
     LEFT JOIN whale.av2_coverage r ON r.manifest_id = u.manifest_id AND r.address = u.address AND r.dataset = 'risk'::text;

CREATE OR REPLACE VIEW whale.av2_sizing AS
WITH f AS (
         SELECT u_1.manifest_id,
            u_1.address,
            x.market,
            x.order_id,
            x.executed_at,
            x.size,
            x.price,
            x.start_position,
            x.side,
            e.equity_usd
           FROM whale.av2_universe u_1
             JOIN whale.fills x ON x.address = u_1.address AND x.source = 'hyperliquid'::text AND x.executed_at >= u_1.window_start AND x.executed_at < u_1.window_end AND x.market !~~ '@%'::text AND x.market !~~ '#%'::text AND x.market !~~ '%/%'::text
             LEFT JOIN LATERAL ( SELECT e_1.equity_usd
                   FROM whale.portfolio_history e_1
                  WHERE e_1.address = x.address AND e_1.source = 'hyperdash'::text AND e_1.scope = 'account_value'::text AND e_1.observed_at <= x.executed_at AND e_1.observed_at >= GREATEST(u_1.window_start, x.executed_at - '02:00:00'::interval) AND e_1.equity_usd >= 100::numeric
                  ORDER BY e_1.observed_at DESC
                 LIMIT 1) e ON true
        ), o AS (
         SELECT f.manifest_id,
            f.address,
            f.market,
            f.order_id,
            sum(abs(f.size * f.price)) / (array_agg(f.equity_usd ORDER BY f.executed_at))[1] AS rop
           FROM f
          WHERE f.order_id IS NOT NULL
          GROUP BY f.manifest_id, f.address, f.market, f.order_id
        ), a AS (
         SELECT o.manifest_id,
            o.address,
            count(*) AS orders,
            count(o.rop) AS valid_orders,
            avg(o.rop) AS rop_mean,
            percentile_cont(0.5::double precision) WITHIN GROUP (ORDER BY ((10::numeric / (o.rop / 3::numeric))::double precision)) FILTER (WHERE o.rop > 0::numeric) AS cmr_p50_valid,
            percentile_cont(0.9::double precision) WITHIN GROUP (ORDER BY ((10::numeric / (o.rop / 3::numeric))::double precision)) FILTER (WHERE o.rop > 0::numeric) AS cmr_p90_valid,
            100.0 * count(*) FILTER (WHERE (100::numeric * o.rop / 3::numeric) >= 10::numeric)::numeric / NULLIF(count(o.rop), 0)::numeric AS por_100_valid,
            100.0 * count(*) FILTER (WHERE (600::numeric * o.rop / 3::numeric) >= 10::numeric)::numeric / NULLIF(count(o.rop), 0)::numeric AS por_600_valid,
            100.0 * count(*) FILTER (WHERE (1000::numeric * o.rop / 3::numeric) >= 10::numeric)::numeric / NULLIF(count(o.rop), 0)::numeric AS por_1000_valid
           FROM o
          GROUP BY o.manifest_id, o.address
        ), b AS (
         SELECT f.manifest_id,
            f.address,
            count(*) AS fills,
            count(*) FILTER (WHERE f.order_id IS NULL) AS missing_order_id,
            count(*) FILTER (WHERE f.equity_usd IS NOT NULL AND (f.side = ANY (ARRAY['B'::text, 'A'::text, 'buy'::text, 'sell'::text])) AND f.start_position IS NOT NULL) AS rpp_n,
            avg(abs(f.start_position +
                CASE
                    WHEN f.side = ANY (ARRAY['B'::text, 'buy'::text]) THEN f.size
                    ELSE - f.size
                END) * f.price / NULLIF(f.equity_usd, 0::numeric)) FILTER (WHERE f.side = ANY (ARRAY['B'::text, 'A'::text, 'buy'::text, 'sell'::text])) AS rpp_mean
           FROM f
          GROUP BY f.manifest_id, f.address
        ), m AS (
         SELECT u_1.manifest_id,
            u_1.address,
            count(*) AS margin_n,
            avg(x.margin_usd / e.equity_usd) AS rmp_mean
           FROM whale.av2_universe u_1
             JOIN whale.position_margin_history x ON x.address = u_1.address AND x.observed_at >= u_1.window_start AND x.observed_at < u_1.window_end AND x.margin_usd >= 0::numeric
             JOIN LATERAL ( SELECT e_1.equity_usd
                   FROM whale.portfolio_history e_1
                  WHERE e_1.address = x.address AND e_1.source = 'hyperdash'::text AND e_1.scope = 'account_value'::text AND e_1.observed_at <= x.observed_at AND e_1.observed_at >= GREATEST(u_1.window_start, x.observed_at - '02:00:00'::interval) AND e_1.equity_usd >= 100::numeric
                  ORDER BY e_1.observed_at DESC
                 LIMIT 1) e ON true
          GROUP BY u_1.manifest_id, u_1.address
        )
 SELECT u.manifest_id,
    u.address,
    a.orders,
    a.valid_orders,
    a.rop_mean,
    a.cmr_p50_valid,
    a.cmr_p90_valid,
    a.por_100_valid,
    a.por_600_valid,
    a.por_1000_valid,
    b.fills,
    b.missing_order_id,
    b.rpp_n,
    b.rpp_mean,
    m.margin_n,
    m.rmp_mean,
    false AS coverage_certified
   FROM whale.av2_universe u
     LEFT JOIN a USING (manifest_id, address)
     LEFT JOIN b USING (manifest_id, address)
     LEFT JOIN m USING (manifest_id, address);

CREATE OR REPLACE VIEW whale.av2_policy AS
SELECT '{"version": 1, "weights": {"sample": 10, "drawdown": 25, "win_rate": 25, "positive_weeks": 15, "robust_relative": 25}, "simulation": {"stress": [0, 3], "capitals": [100, 600, 1000], "cost_bps": 10, "min_order": 10, "nominal_cap": 2}, "thresholds": {"win_span": 0.47, "min_weeks": 3, "win_floor": 0.33, "min_trades": 10, "min_coverage": 0.7, "min_relative": 8, "sample_target": 30, "drawdown_limit": 0.4, "relative_target": 0.01}}'::jsonb AS config;

CREATE OR REPLACE VIEW whale.av2_ranking AS
WITH s AS (
         SELECT m.manifest_id,
            m.address,
            m.alias,
            m.inherited,
            m.admission_status,
            m.trades,
            m.wins,
            m.win_rate,
            m.relative_n,
            m.net_pnl,
            m.profit_factor,
            m.gross_loss,
            m.mean_relative_pnl,
            m.ex_top3_mean,
            m.relative_sd,
            m.worst_relative,
            m.mean_nominal_ratio,
            m.median_nominal_ratio,
            m.markets,
            m.active_days,
            m.mean_hold_hours,
            m.last_close,
            m.active_weeks,
            m.positive_weeks,
            m.samples,
            m.initial_equity,
            m.final_equity,
            m.mean_equity,
            m.observed_drawdown,
            m.max_gap_hours,
            m.first_at,
            m.last_at,
            m.raw_equity_change,
            m.relative_coverage,
                CASE
                    WHEN m.trades >= ((p.config #>> '{thresholds,min_trades}'::text[])::integer) AND m.relative_n >= ((p.config #>> '{thresholds,min_relative}'::text[])::integer) AND m.relative_coverage >= ((p.config #>> '{thresholds,min_coverage}'::text[])::numeric) AND m.observed_drawdown IS NOT NULL AND m.ex_top3_mean IS NOT NULL AND m.active_weeks >= ((p.config #>> '{thresholds,min_weeks}'::text[])::integer) THEN ((p.config #>> '{weights,win_rate}'::text[])::numeric) * LEAST(1::numeric, GREATEST(0::numeric, (m.win_rate - ((p.config #>> '{thresholds,win_floor}'::text[])::numeric)) / ((p.config #>> '{thresholds,win_span}'::text[])::numeric))) + ((p.config #>> '{weights,robust_relative}'::text[])::numeric) * LEAST(1::numeric, GREATEST(0::numeric, m.ex_top3_mean / ((p.config #>> '{thresholds,relative_target}'::text[])::numeric))) + ((p.config #>> '{weights,drawdown}'::text[])::numeric) * LEAST(1::numeric, GREATEST(0::numeric, 1::numeric - m.observed_drawdown / ((p.config #>> '{thresholds,drawdown_limit}'::text[])::numeric))) + ((p.config #>> '{weights,positive_weeks}'::text[])::numeric) * m.positive_weeks::numeric / NULLIF(m.active_weeks, 0)::numeric + ((p.config #>> '{weights,sample}'::text[])::numeric) * LEAST(1::numeric, m.relative_n::numeric / ((p.config #>> '{thresholds,sample_target}'::text[])::numeric))
                    ELSE NULL::numeric
                END AS research_score
           FROM whale.av2_metrics m
             CROSS JOIN whale.av2_policy p
        )
 SELECT manifest_id,
    address,
    alias,
    inherited,
    admission_status,
    trades,
    wins,
    win_rate,
    relative_n,
    net_pnl,
    profit_factor,
    gross_loss,
    mean_relative_pnl,
    ex_top3_mean,
    relative_sd,
    worst_relative,
    mean_nominal_ratio,
    median_nominal_ratio,
    markets,
    active_days,
    mean_hold_hours,
    last_close,
    active_weeks,
    positive_weeks,
    samples,
    initial_equity,
    final_equity,
    mean_equity,
    observed_drawdown,
    max_gap_hours,
    first_at,
    last_at,
    raw_equity_change,
    relative_coverage,
    research_score,
        CASE
            WHEN research_score IS NOT NULL THEN rank() OVER (PARTITION BY manifest_id ORDER BY research_score DESC NULLS LAST)
            ELSE NULL::bigint
        END AS research_rank,
    false AS approved_for_copytrade
   FROM s;

CREATE OR REPLACE FUNCTION whale.av2_simulate(p_manifest bigint, p_capital numeric, p_min numeric DEFAULT 10, p_cost_bps numeric DEFAULT 10, p_exclude_best integer DEFAULT 0)
 RETURNS TABLE(address text, initial_capital numeric, final_capital numeric, executed integer, skipped_min integer, skipped_overlap integer, skipped_data integer, skipped_stress integer, realized_drawdown numeric, coverage_certified boolean)
 LANGUAGE plpgsql
 STABLE
AS $function$
DECLARE w record; t record; cash numeric; peak numeric; dd numeric; finish timestamptz; nominal numeric; pnl numeric; nominal_cap numeric;
BEGIN
SELECT (config#>>'{simulation,nominal_cap}')::numeric INTO nominal_cap FROM whale.av2_policy;
IF nominal_cap IS NULL OR nominal_cap<=0 THEN RAISE EXCEPTION 'Invalid nominal cap'; END IF;
IF p_capital IS NULL OR p_capital<=0 OR p_min IS NULL OR p_min<0 OR p_cost_bps IS NULL OR p_cost_bps<0 OR p_exclude_best IS NULL OR p_exclude_best<0 THEN RAISE EXCEPTION 'Invalid simulation parameters'; END IF;
FOR w IN SELECT u.address FROM whale.av2_universe u WHERE u.manifest_id=p_manifest ORDER BY u.address LOOP
address:=w.address;initial_capital:=p_capital;cash:=p_capital;peak:=cash;dd:=0;finish:=NULL;executed:=0;skipped_min:=0;skipped_overlap:=0;skipped_data:=0;skipped_stress:=0;
FOR t IN SELECT x.*,row_number() OVER(ORDER BY x.relative_pnl DESC NULLS LAST,x.trade_id) best FROM whale.av2_trade_evidence x JOIN whale.av2_universe u ON u.manifest_id=x.manifest_id AND u.address=x.address WHERE x.manifest_id=p_manifest AND x.address=w.address AND x.market_scope NOT IN ('outcome','spot') ORDER BY x.opened_at,x.closed_at,x.trade_id LOOP
IF t.relative_pnl IS NULL OR t.nominal_ratio IS NULL OR t.nominal_ratio<=0 OR t.closed_at<=t.opened_at THEN skipped_data:=skipped_data+1;CONTINUE;END IF;
IF t.best<=p_exclude_best AND t.relative_pnl>0 THEN skipped_stress:=skipped_stress+1;CONTINUE;END IF;
IF finish IS NOT NULL AND t.opened_at<finish THEN skipped_overlap:=skipped_overlap+1;CONTINUE;END IF;
nominal:=cash*least(t.nominal_ratio,nominal_cap);IF nominal<p_min OR cash<=0 THEN skipped_min:=skipped_min+1;CONTINUE;END IF;
pnl:=greatest(-cash, cash*t.relative_pnl*least(1,nominal_cap/t.nominal_ratio)-nominal*p_cost_bps/10000);
cash:=cash+pnl;peak:=greatest(peak,cash);dd:=greatest(dd,(peak-cash)/peak);finish:=t.closed_at;executed:=executed+1;
END LOOP;
final_capital:=cash;realized_drawdown:=dd;coverage_certified:=false;RETURN NEXT;
END LOOP;
END $function$;

REVOKE ALL ON FUNCTION whale.av2_simulate(bigint,numeric,numeric,numeric,integer) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION whale.av2_simulate(bigint,numeric,numeric,numeric,integer) TO whale_importer,whale_analytics,whale_reader;

CREATE OR REPLACE VIEW whale.av2_simulations AS
SELECT u.manifest_id,
    u.alias,
    s.address,
    s.initial_capital,
    s.final_capital,
    s.executed,
    s.skipped_min,
    s.skipped_overlap,
    s.skipped_data,
    s.skipped_stress,
    s.realized_drawdown,
    s.coverage_certified,
    c.capital,
    c.stress,
    s.final_capital / s.initial_capital - 1::numeric AS simulated_return
   FROM ( SELECT DISTINCT av2_universe.manifest_id
           FROM whale.av2_universe) m
     CROSS JOIN whale.av2_policy p
     CROSS JOIN LATERAL ( SELECT a.value::numeric AS capital,
            b.value::integer AS stress
           FROM jsonb_array_elements_text(p.config #> '{simulation,capitals}'::text[]) a(value)
             CROSS JOIN jsonb_array_elements_text(p.config #> '{simulation,stress}'::text[]) b(value)) c
     CROSS JOIN LATERAL whale.av2_simulate(m.manifest_id, c.capital, (p.config #>> '{simulation,min_order}'::text[])::numeric, (p.config #>> '{simulation,cost_bps}'::text[])::numeric, c.stress) s(address, initial_capital, final_capital, executed, skipped_min, skipped_overlap, skipped_data, skipped_stress, realized_drawdown, coverage_certified)
     JOIN whale.av2_universe u ON u.manifest_id = m.manifest_id AND u.address = s.address;

CREATE OR REPLACE VIEW whale.av2_consolidated AS
SELECT r.manifest_id,
    r.address,
    r.alias,
    r.inherited,
    r.admission_status,
    r.trades,
    r.wins,
    r.win_rate,
    r.relative_n,
    r.net_pnl,
    r.profit_factor,
    r.gross_loss,
    r.mean_relative_pnl,
    r.ex_top3_mean,
    r.relative_sd,
    r.worst_relative,
    r.mean_nominal_ratio,
    r.median_nominal_ratio,
    r.markets,
    r.active_days,
    r.mean_hold_hours,
    r.last_close,
    r.active_weeks,
    r.positive_weeks,
    r.samples,
    r.initial_equity,
    r.final_equity,
    r.mean_equity,
    r.observed_drawdown,
    r.max_gap_hours,
    r.first_at,
    r.last_at,
    r.raw_equity_change,
    r.relative_coverage,
    r.research_score,
    r.research_rank,
    r.approved_for_copytrade,
    s.rop_mean,
    s.rpp_mean,
    s.rmp_mean,
    s.orders,
    s.valid_orders,
    s.rpp_n,
    s.margin_n,
    s.cmr_p50_valid,
    s.cmr_p90_valid,
    s.por_100_valid,
    s.por_600_valid,
    s.por_1000_valid,
    k.portfolio_status,
    k.risk_status,
    k.reported_leverage,
    k.skew_ms,
    k.scope_certified,
    c.dataset_statuses,
    c.terminal_count,
    c.quality_errors,
    c.coverage_certified
   FROM whale.av2_ranking r
     LEFT JOIN whale.av2_sizing s USING (manifest_id, address)
     LEFT JOIN whale.av2_risk k USING (manifest_id, address)
     LEFT JOIN LATERAL ( SELECT jsonb_object_agg(c_1.dataset, c_1.status) AS dataset_statuses,
            count(*) FILTER (WHERE c_1.status = ANY (ARRAY['COMPLETE_WITH_GAPS'::text, 'ACQUISITION_EXHAUSTED'::text, 'DATA_QUALITY_ERROR'::text, 'EMPTY_UNCERTIFIED'::text, 'PARSED'::text, 'NO_PERP_POSITIONS_RETURNED'::text, 'NO_RISK_ROWS_RETURNED'::text])) AS terminal_count,
            count(*) FILTER (WHERE c_1.status = ANY (ARRAY['DATA_QUALITY_ERROR'::text, 'EMPTY_UNCERTIFIED'::text])) AS quality_errors,
            false AS coverage_certified
           FROM whale.av2_coverage c_1
          WHERE c_1.manifest_id = r.manifest_id AND c_1.address = r.address) c ON true;

CREATE OR REPLACE VIEW whale.av2_audit AS
SELECT u.manifest_id,
    count(*) AS wallets,
    count(DISTINCT u.address) AS distinct_wallets,
    count(DISTINCT lower(u.alias)) AS unique_aliases,
    count(*) FILTER (WHERE u.inherited) AS inherited,
    count(*) FILTER (WHERE NOT u.inherited) AS new_wallets,
    count(*) FILTER (WHERE c.terminal_count = 5) AS terminal_wallets,
    count(c.research_score) AS ranked,
    count(c.rpp_mean) AS rpp_wallets,
    count(c.rop_mean) AS rop_wallets,
    count(c.rmp_mean) AS rmp_wallets,
    count(*) FILTER (WHERE c.samples IS NOT NULL) AS equity_wallets,
    count(*) FILTER (WHERE c.approved_for_copytrade) AS approved_wallets
   FROM whale.av2_universe u
     LEFT JOIN whale.av2_consolidated c USING (manifest_id, address)
  GROUP BY u.manifest_id;

CREATE OR REPLACE FUNCTION whale.av2_assign_aliases(p_manifest bigint) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,whale AS $$
DECLARE n integer;
BEGIN
PERFORM pg_advisory_xact_lock(426090);
IF NOT EXISTS(SELECT 1 FROM whale.av2_universe WHERE manifest_id=p_manifest) THEN RAISE EXCEPTION 'Unknown manifest'; END IF;
WITH target AS (SELECT u.address,row_number() OVER(ORDER BY c.rank,u.address) n FROM whale.av2_universe u JOIN whale.pipeline_runs p ON p.id=u.manifest_id JOIN whale.screening_candidates c ON c.run_id=(p.details->>'screening_run_id')::bigint AND c.address=u.address WHERE u.manifest_id=p_manifest AND NOT u.inherited AND u.alias IS NULL), pool AS (SELECT a.alias||CASE WHEN cy=1 THEN '' ELSE ' '||cy::text END alias,cy,a.ordinal FROM whale.alias_catalog a CROSS JOIN generate_series(1,100) cy), free AS (SELECT alias,row_number() OVER(ORDER BY cy,ordinal) n FROM pool WHERE NOT EXISTS(SELECT 1 FROM whale.wallets w WHERE lower(w.alias)=lower(pool.alias))) UPDATE whale.wallets w SET alias=f.alias FROM target t JOIN free f USING(n) WHERE w.address=t.address AND w.alias IS NULL;
GET DIAGNOSTICS n=ROW_COUNT;
IF EXISTS(SELECT 1 FROM whale.av2_universe WHERE manifest_id=p_manifest AND alias IS NULL) THEN RAISE EXCEPTION 'Unassigned aliases'; END IF;
RETURN n;
END $$;

REVOKE ALL ON FUNCTION whale.av2_assign_aliases(bigint) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION whale.av2_assign_aliases(bigint) TO whale_importer;

GRANT SELECT ON whale.av2_universe,whale.av2_coverage,whale.av2_equity,whale.av2_trade_evidence,whale.av2_assets,whale.av2_metrics,whale.av2_risk,whale.av2_sizing,whale.av2_policy,whale.av2_ranking,whale.av2_simulations,whale.av2_consolidated,whale.av2_audit TO whale_importer,whale_analytics,whale_reader;

INSERT INTO whale.schema_migrations(version) VALUES ('019_av2_consolidation') ON CONFLICT DO NOTHING;
