CREATE TABLE IF NOT EXISTS whale.position_margin_history (
 address text NOT NULL REFERENCES whale.wallets(address),
 observed_at timestamptz NOT NULL,
 market text NOT NULL,
 margin_usd numeric CHECK(margin_usd>=0),
 PRIMARY KEY(address,observed_at,market)
);
GRANT SELECT,INSERT ON whale.position_margin_history TO whale_importer;
GRANT SELECT ON whale.position_margin_history TO whale_analytics,whale_reader;
INSERT INTO whale.schema_migrations(version) VALUES ('007_margin_history') ON CONFLICT DO NOTHING;
