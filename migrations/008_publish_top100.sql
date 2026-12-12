-- Ranking publication is atomic; only TOP100 memberships may change.
CREATE OR REPLACE FUNCTION whale.publish_top100(p_rows jsonb)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,whale AS $$
DECLARE rid bigint; ts timestamptz; n integer;
BEGIN
  IF jsonb_typeof(p_rows) IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'Expected array'; END IF;
  SELECT count(DISTINCT x->>'address') INTO n FROM jsonb_array_elements(p_rows) x;
  IF jsonb_array_length(p_rows)<>100 OR n<>100 OR EXISTS (
    SELECT 1 FROM jsonb_array_elements(p_rows) x WHERE coalesce(x->>'address','') !~ '^0x[0-9a-f]{40}$'
  ) THEN RAISE EXCEPTION 'Expected 100 unique normalized addresses'; END IF;
  PERFORM pg_advisory_xact_lock(426090);
  ts:=clock_timestamp();
  INSERT INTO whale.screening_runs(criteria,status) VALUES ('{"group":"copytraders","limit":100}'::jsonb,'completed') RETURNING id INTO rid;
  INSERT INTO whale.wallets(address,alias)
    SELECT x->>'address','Trader-'||substr(x->>'address',3) FROM jsonb_array_elements(p_rows) x
    ON CONFLICT(address) DO NOTHING;
  INSERT INTO whale.screening_candidates(run_id,address,rank,metrics)
    SELECT rid,x->>'address',ord::integer,x FROM jsonb_array_elements(p_rows) WITH ORDINALITY t(x,ord);
  UPDATE whale.wallet_memberships SET valid_to=ts WHERE universe='TOP100' AND NOT protected AND valid_to IS NULL
    AND NOT EXISTS (SELECT 1 FROM whale.screening_candidates c WHERE c.run_id=rid AND c.address=wallet_memberships.address);
  INSERT INTO whale.wallet_memberships(address,universe,valid_from,protected)
    SELECT c.address,'TOP100',ts,false FROM whale.screening_candidates c WHERE c.run_id=rid
    AND NOT EXISTS (SELECT 1 FROM whale.wallet_memberships m WHERE m.address=c.address AND m.universe='TOP100' AND m.valid_to IS NULL);
  RETURN rid;
END $$;
REVOKE ALL ON FUNCTION whale.publish_top100(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION whale.publish_top100(jsonb) TO whale_importer;
INSERT INTO whale.schema_migrations(version) VALUES ('008_publish_top100') ON CONFLICT DO NOTHING;
