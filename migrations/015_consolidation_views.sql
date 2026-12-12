-- Read-only dashboard surfaces. No KPI approvals or data mutation.
CREATE OR REPLACE VIEW whale.dashboard_favorites AS
SELECT w.wallet_id,w.address,w.alias
FROM whale.wallets w
JOIN whale.pipeline_settings s ON s.key='analysis_favorites' AND (s.value->'addresses') ? w.address;
CREATE OR REPLACE VIEW whale.dashboard_kpis AS
SELECT f.address,f.alias,e.window_end_ms,e.window_days,e.scope,e.profile,e.model_version,e.evaluated_at,
 e.result->'sizing'->'RPP' AS rpp,e.result->'sizing'->'ROP' AS rop,e.result->'sizing'->'RMP' AS rmp,
 e.result->'sizing'->'CMR' AS cmr,e.result->'sizing'->'POR' AS por,
 e.result->'sizing'->'coverage_verified' AS coverage_verified,
 e.result->'sizing'->>'equity_method' AS equity_method,e.result->'scoped' AS scoped,
 e.result->'legacy'->'copy_trade_score' AS local_cts
FROM whale.dashboard_favorites f JOIN whale.evaluation_results e USING(wallet_id)
WHERE e.window_end_ms=(SELECT (details->>'window_end_ms')::bigint FROM whale.pipeline_runs WHERE mode='snapshot' AND status='completed' ORDER BY id DESC LIMIT 1);
CREATE OR REPLACE VIEW whale.dashboard_official_cts AS
SELECT f.address,f.alias,c.as_of,c.observed_at,c.score,c.components,c.inputs,c.digest,
 c.inputs->>'as_of_precision' AS cutoff_precision
FROM whale.dashboard_favorites f JOIN whale.official_copy_scores c USING(address)
WHERE c.source='hyperdash';
CREATE OR REPLACE VIEW whale.dashboard_premium_positions AS
SELECT f.address,f.alias,p.observed_at,p.market,p.signed_size,p.margin_mode,p.leverage,p.margin_usd,p.notional_usd,
 'OBSERVED_POINT_ONLY'::text AS quality,false AS approved
FROM whale.dashboard_favorites f JOIN whale.position_leverage_observations p USING(address) WHERE p.source='hyperdash';
CREATE OR REPLACE VIEW whale.dashboard_premium_receipts AS
SELECT id,endpoint,params->>'address' AS address,request_hash,requested_at,status,credits_estimated,credits_actual,
 response IS NOT NULL AS response_retained, expires_at
FROM whale.api_requests WHERE provider='hyperdash';
GRANT SELECT ON whale.dashboard_favorites,whale.dashboard_kpis,whale.dashboard_official_cts,whale.dashboard_premium_positions,whale.dashboard_premium_receipts TO whale_reader,whale_analytics;
