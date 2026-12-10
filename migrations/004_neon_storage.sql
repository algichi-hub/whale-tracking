-- Additive migration, run as owner in one transaction.
ALTER TABLE whale.wallets ADD COLUMN IF NOT EXISTS wallet_id bigint GENERATED ALWAYS AS IDENTITY;
CREATE UNIQUE INDEX IF NOT EXISTS wallets_wallet_id_key ON whale.wallets(wallet_id);
CREATE TABLE IF NOT EXISTS whale.wallet_collection (
 address text PRIMARY KEY REFERENCES whale.wallets(address),
 window_start_ms bigint NOT NULL, window_end_ms bigint NOT NULL,
 metadata jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK(window_end_ms >= window_start_ms)
);
CREATE TABLE IF NOT EXISTS whale.collection_progress (
 address text PRIMARY KEY REFERENCES whale.wallets(address),
 metadata jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS whale.evaluation_results (
 wallet_id bigint NOT NULL REFERENCES whale.wallets(wallet_id),
 window_end_ms bigint NOT NULL, window_days integer NOT NULL CHECK(window_days IN (30,60,90)),
 scope text NOT NULL CHECK(scope IN ('native','hip3','all_perps')),
 profile text NOT NULL, model_version text NOT NULL, result jsonb NOT NULL,
 evaluated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(wallet_id,window_end_ms,window_days,scope,profile,model_version)
);
GRANT SELECT,INSERT,UPDATE ON whale.wallet_collection,whale.collection_progress TO whale_importer;
GRANT SELECT ON whale.wallet_collection TO whale_analytics;
GRANT SELECT,INSERT,UPDATE ON whale.evaluation_results TO whale_analytics;
GRANT SELECT ON whale.evaluation_results TO whale_reader;
GRANT USAGE,SELECT ON SEQUENCE whale.wallets_wallet_id_seq TO whale_importer;
INSERT INTO whale.schema_migrations(version) VALUES ('004_neon_storage') ON CONFLICT DO NOTHING;
