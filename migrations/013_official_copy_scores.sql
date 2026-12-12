-- Immutable official score observations, independent of local CTS.
CREATE TABLE IF NOT EXISTS whale.official_copy_scores (
 address text NOT NULL REFERENCES whale.wallets(address),
 source text NOT NULL, digest text NOT NULL, observed_at timestamptz NOT NULL DEFAULT now(),
 as_of timestamptz, window_days integer NOT NULL CHECK(window_days=90),
 score numeric NOT NULL CHECK(score>=0 AND score<=100),
 components jsonb NOT NULL CHECK(jsonb_typeof(components)='object'),
 inputs jsonb NOT NULL CHECK(jsonb_typeof(inputs)='object'),
 raw jsonb NOT NULL,
 PRIMARY KEY(address,source,digest)
);
CREATE INDEX IF NOT EXISTS official_copy_scores_lookup ON whale.official_copy_scores(address,source,as_of DESC,observed_at DESC);
GRANT SELECT, INSERT ON whale.official_copy_scores TO whale_importer;
GRANT SELECT ON whale.official_copy_scores TO whale_analytics,whale_reader;
INSERT INTO whale.schema_migrations(version) VALUES ('013_official_copy_scores') ON CONFLICT DO NOTHING;
