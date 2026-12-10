-- Owner-only, explicitly enabled, validated-run gated purge. No invocation here.
CREATE OR REPLACE FUNCTION whale.purge_expired_fills(p_run_id bigint, p_apply boolean DEFAULT false)
RETURNS bigint
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, whale
AS $$
DECLARE n bigint; cutoff timestamptz;
BEGIN
  IF p_apply IS NULL THEN RAISE EXCEPTION 'Explicit apply flag required'; END IF;
  PERFORM pg_advisory_xact_lock(426090);
  LOCK TABLE whale.wallet_memberships IN SHARE MODE;
  LOCK TABLE whale.pipeline_settings IN SHARE MODE;
  LOCK TABLE whale.pipeline_runs IN SHARE MODE;
  SELECT finished_at - interval '90 days' INTO cutoff FROM whale.pipeline_runs
  WHERE id=p_run_id AND status='completed' AND details @> '{"validated":true}'::jsonb
  AND finished_at BETWEEN now()-interval '24 hours' AND now();
  IF cutoff IS NULL THEN RAISE EXCEPTION 'No recent validated completed run'; END IF;
  IF p_apply AND NOT EXISTS (SELECT 1 FROM whale.pipeline_settings WHERE key='purge_enabled' AND value='true'::jsonb) THEN
    RAISE EXCEPTION 'Purge disabled';
  END IF;
  IF p_apply THEN
    DELETE FROM whale.fills f WHERE f.executed_at < cutoff
    AND NOT EXISTS (SELECT 1 FROM whale.wallet_memberships m WHERE m.address=f.address AND (m.protected OR m.universe='COPYTRADE'));
    GET DIAGNOSTICS n = ROW_COUNT;
  ELSE
    SELECT count(*) INTO n FROM whale.fills f WHERE f.executed_at < cutoff
    AND NOT EXISTS (SELECT 1 FROM whale.wallet_memberships m WHERE m.address=f.address AND (m.protected OR m.universe='COPYTRADE'));
  END IF;
  RETURN n;
END;
$$;
REVOKE ALL ON FUNCTION whale.purge_expired_fills(bigint,boolean) FROM PUBLIC;
INSERT INTO whale.schema_migrations(version) VALUES ('006_safe_purge') ON CONFLICT DO NOTHING;
