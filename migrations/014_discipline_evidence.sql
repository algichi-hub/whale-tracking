-- Immutable point-in-time protection evidence, separate from fills and CTS.
CREATE TABLE IF NOT EXISTS whale.discipline_evidence (
 address text NOT NULL REFERENCES whale.wallets(address),
 source text NOT NULL, dataset text NOT NULL CHECK(dataset IN ('open_orders','order_history','risk')),
 digest text NOT NULL, observed_at timestamptz NOT NULL DEFAULT now(),
 provider_at timestamptz, complete boolean NOT NULL,
 payload jsonb NOT NULL,
 PRIMARY KEY(address,source,dataset,digest)
);
CREATE INDEX IF NOT EXISTS discipline_evidence_lookup ON whale.discipline_evidence(address,dataset,observed_at DESC);
GRANT SELECT, INSERT ON whale.discipline_evidence TO whale_importer;
GRANT SELECT ON whale.discipline_evidence TO whale_analytics,whale_reader;
INSERT INTO whale.schema_migrations(version) VALUES ('014_discipline_evidence') ON CONFLICT DO NOTHING;
