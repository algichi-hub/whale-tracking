-- Append-only pilot attestations and coverage records, never KPI approvals.
CREATE TABLE IF NOT EXISTS whale.full_enrichment_checks (
 snapshot_id bigint NOT NULL REFERENCES whale.pipeline_runs(id),
 dataset text NOT NULL,
 request_hash text NOT NULL CHECK(length(request_hash)=64),
 check_kind text NOT NULL CHECK(check_kind IN ('coverage','pilot')),
 details jsonb NOT NULL,
 digest text NOT NULL CHECK(length(digest)=64),
 recorded_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(snapshot_id,dataset,request_hash,check_kind,digest)
);
GRANT SELECT,INSERT ON whale.full_enrichment_checks TO whale_importer;
GRANT SELECT ON whale.full_enrichment_checks TO whale_analytics,whale_reader;
