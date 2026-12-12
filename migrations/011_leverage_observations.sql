CREATE TABLE IF NOT EXISTS whale.leverage_actions (
 address text NOT NULL REFERENCES whale.wallets(address),
 source text NOT NULL, event_id text NOT NULL, observed_at timestamptz NOT NULL,
 action_type text NOT NULL, market text, asset_id bigint, margin_mode text,
 leverage integer, margin_delta_raw numeric, accepted boolean, raw jsonb NOT NULL,
 PRIMARY KEY(address,source,event_id),
 CHECK(margin_mode IN ('cross','isolated')), CHECK(leverage>0)
);
CREATE TABLE IF NOT EXISTS whale.position_leverage_observations (
 address text NOT NULL REFERENCES whale.wallets(address),
 source text NOT NULL, observed_at timestamptz NOT NULL, market text NOT NULL,
 signed_size numeric NOT NULL CHECK(signed_size<>0), margin_mode text,
 leverage integer CHECK(leverage>0), margin_usd numeric CHECK(margin_usd>=0),
 notional_usd numeric CHECK(notional_usd>=0),
 PRIMARY KEY(address,source,observed_at,market),
 CHECK(margin_mode IN ('cross','isolated'))
);
GRANT SELECT, INSERT ON whale.leverage_actions,whale.position_leverage_observations TO whale_importer;
GRANT SELECT ON whale.leverage_actions,whale.position_leverage_observations TO whale_analytics,whale_reader;
