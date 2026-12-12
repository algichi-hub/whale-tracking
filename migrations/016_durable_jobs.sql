-- Append-only job identity and completion journal. No data removal or KPI approval.
CREATE TABLE IF NOT EXISTS whale.enrichment_jobs (
 job_id text PRIMARY KEY CHECK (length(job_id)=64),
 endpoint text NOT NULL,
 address text REFERENCES whale.wallets(address),
 dataset text NOT NULL,
 target jsonb NOT NULL,
 initial_query jsonb NOT NULL,
 credit_cap integer NOT NULL CHECK (credit_cap>0),
 page_ceiling integer NOT NULL CHECK (page_ceiling>0),
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK (page_ceiling<=credit_cap)
);
CREATE TABLE IF NOT EXISTS whale.enrichment_job_events (
 job_id text NOT NULL REFERENCES whale.enrichment_jobs(job_id),
 event_key text NOT NULL,
 ledger_id bigint REFERENCES whale.api_requests(id),
 details jsonb NOT NULL,
 observed_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(job_id,event_key)
);
GRANT SELECT,INSERT ON whale.enrichment_jobs,whale.enrichment_job_events TO whale_importer;
GRANT SELECT ON whale.enrichment_jobs,whale.enrichment_job_events TO whale_reader,whale_analytics;
