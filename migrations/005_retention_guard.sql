-- Purge preview only: no data deletion in this migration.
CREATE OR REPLACE VIEW whale.expired_fill_candidates AS
SELECT f.address,f.source,f.market,f.fill_id,f.executed_at
FROM whale.fills f
WHERE f.executed_at < now() - interval '90 days'
AND NOT EXISTS (SELECT 1 FROM whale.wallet_memberships m WHERE m.address=f.address AND (m.protected OR m.universe='COPYTRADE'));
GRANT SELECT ON whale.expired_fill_candidates TO whale_importer;
INSERT INTO whale.schema_migrations(version) VALUES ('005_retention_guard') ON CONFLICT DO NOTHING;
