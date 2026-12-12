-- Zero-price outcomes are legitimate only for settlement of outcome markets.
ALTER TABLE whale.fills DROP CONSTRAINT fills_price_check;
ALTER TABLE whale.fills ADD CONSTRAINT fills_price_check CHECK
(price > 0 OR (price = 0 AND market LIKE '#%' AND direction IS NOT NULL AND direction = 'Settlement'));
INSERT INTO whale.schema_migrations(version) VALUES ('010_outcome_settlements') ON CONFLICT DO NOTHING;
