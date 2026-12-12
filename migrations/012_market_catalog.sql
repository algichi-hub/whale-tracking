-- Immutable taxonomy snapshots and independently evidenced asset IDs.
CREATE TABLE IF NOT EXISTS whale.market_taxonomy (
 source text NOT NULL, market text NOT NULL, effective_at timestamptz NOT NULL,
 asset_class text, sector text, category text, display_name text, raw jsonb NOT NULL,
 PRIMARY KEY(source,market,effective_at)
);
CREATE TABLE IF NOT EXISTS whale.market_asset_ids (
 source text NOT NULL, asset_id bigint NOT NULL CHECK(asset_id>=0),
 market text NOT NULL, observed_at timestamptz NOT NULL, raw jsonb NOT NULL,
 PRIMARY KEY(source,asset_id,observed_at,market)
);
CREATE TABLE IF NOT EXISTS whale.market_catalog_runs (
 source text NOT NULL, digest text NOT NULL, observed_at timestamptz NOT NULL DEFAULT now(),
 row_count integer NOT NULL CHECK(row_count>0),
 PRIMARY KEY(source,digest)
);
GRANT SELECT, INSERT ON whale.market_taxonomy,whale.market_asset_ids,whale.market_catalog_runs TO whale_importer;
GRANT SELECT ON whale.market_taxonomy,whale.market_asset_ids,whale.market_catalog_runs TO whale_analytics,whale_reader;
INSERT INTO whale.schema_migrations(version) VALUES ('012_market_catalog') ON CONFLICT DO NOTHING;
