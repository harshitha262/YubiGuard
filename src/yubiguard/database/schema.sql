-- YubiGuard schema. Idempotent (safe to run at every start). Invariants are enforced IN the database.

CREATE TABLE IF NOT EXISTS api_keys (
  key_hash   text PRIMARY KEY,
  tenant_id  text NOT NULL,
  role       text NOT NULL CHECK (role IN ('reader','writer','admin')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS policy_sets (
  version    text PRIMARY KEY,
  definition jsonb NOT NULL,
  checksum   text NOT NULL,
  is_active  boolean NOT NULL DEFAULT false,
  created_by text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_policy_one_active ON policy_sets ((true)) WHERE is_active;

CREATE TABLE IF NOT EXISTS calls (
  id               uuid PRIMARY KEY,
  tenant_id        text NOT NULL,
  external_call_id text NOT NULL,
  agent_id         text,
  started_at       timestamptz NOT NULL,
  payload_hash     text NOT NULL,
  quality          jsonb NOT NULL DEFAULT '{}',
  message_count    int  NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, external_call_id)
);
CREATE INDEX IF NOT EXISTS ix_calls_tenant_created ON calls (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS messages (
  call_id     uuid NOT NULL REFERENCES calls(id),
  seq         int  NOT NULL,
  speaker     text NOT NULL CHECK (speaker IN ('agent','customer')),
  text        text,                       -- NULL after retention purge
  text_sha256 text NOT NULL,
  ts          timestamptz,
  purged_at   timestamptz,
  PRIMARY KEY (call_id, seq)
);

CREATE TABLE IF NOT EXISTS audit_jobs (
  id             uuid PRIMARY KEY,
  call_id        uuid NOT NULL REFERENCES calls(id),
  tenant_id      text NOT NULL,
  policy_version text NOT NULL REFERENCES policy_sets(version),
  revision       int  NOT NULL DEFAULT 1,
  state          text NOT NULL DEFAULT 'QUEUED' CHECK (state IN ('QUEUED','RUNNING','DONE','DEAD')),
  attempts       int  NOT NULL DEFAULT 0,
  max_attempts   int  NOT NULL DEFAULT 3,
  run_after      timestamptz NOT NULL DEFAULT now(),
  locked_by      text,
  locked_until   timestamptz,
  last_error     text,
  correlation_id text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (call_id, policy_version, revision)
);
CREATE INDEX IF NOT EXISTS ix_jobs_claim ON audit_jobs (run_after, created_at) WHERE state IN ('QUEUED','RUNNING');
CREATE INDEX IF NOT EXISTS ix_jobs_call ON audit_jobs (call_id);

CREATE TABLE IF NOT EXISTS processing_attempts (
  id             bigserial PRIMARY KEY,
  job_id         uuid NOT NULL REFERENCES audit_jobs(id),
  attempt_no     int  NOT NULL,
  worker_id      text NOT NULL,
  started_at     timestamptz NOT NULL DEFAULT now(),
  finished_at    timestamptz,
  outcome        text NOT NULL DEFAULT 'STARTED',
  llm_status     text,
  error          text,
  duration_ms    double precision,
  queue_wait_ms  double precision,
  correlation_id text,
  UNIQUE (job_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS audits (
  id                uuid PRIMARY KEY,
  call_id           uuid NOT NULL REFERENCES calls(id),
  tenant_id         text NOT NULL,
  policy_version    text NOT NULL REFERENCES policy_sets(version),
  revision          int  NOT NULL,
  job_id            uuid REFERENCES audit_jobs(id),
  verdict           text NOT NULL CHECK (verdict IN ('SAFE','WARNING','CRITICAL','REVIEW_REQUIRED','EVALUATION_FAILED')),
  completeness      text NOT NULL CHECK (completeness IN ('COMPLETE','INCOMPLETE')),
  max_severity      text NOT NULL CHECK (max_severity IN ('NONE','LOW','MEDIUM','HIGH','CRITICAL')),
  llm_status        text NOT NULL CHECK (llm_status IN ('OK','FAILED','INVALID')),
  llm_model         text,
  llm_prompt_version text,
  decision_trace    jsonb NOT NULL,
  evaluation_ms     double precision,
  created_at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE (call_id, policy_version, revision),                       -- INV-012: one final audit per revision
  CONSTRAINT inv002_incomplete_not_safe CHECK (NOT (verdict = 'SAFE' AND completeness <> 'COMPLETE')),
  CONSTRAINT inv002_failed_llm_not_safe CHECK (NOT (verdict = 'SAFE' AND llm_status <> 'OK'))
);
CREATE INDEX IF NOT EXISTS ix_audits_tenant_verdict ON audits (tenant_id, verdict, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_audits_call ON audits (call_id, created_at DESC);

CREATE TABLE IF NOT EXISTS violations (
  id               uuid PRIMARY KEY,
  audit_id         uuid NOT NULL REFERENCES audits(id),
  call_id          uuid NOT NULL REFERENCES calls(id),
  policy_id        text NOT NULL,
  policy_version   text NOT NULL,
  category         text NOT NULL,
  severity         text NOT NULL CHECK (severity IN ('LOW','MEDIUM','HIGH','CRITICAL')),
  method           text NOT NULL CHECK (method IN ('DETERMINISTIC','LLM')),
  status           text NOT NULL CHECK (status IN ('CONFIRMED','REVIEW','FLAGGED')),
  enforcement      text NOT NULL CHECK (enforcement IN ('BLOCK','ESCALATE','FLAG')),
  explanation      text NOT NULL,
  model_confidence double precision,
  evidence_quality text NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_violations_audit ON violations (audit_id);
CREATE INDEX IF NOT EXISTS ix_violations_sev ON violations (severity, policy_id);

CREATE TABLE IF NOT EXISTS evidence (
  id             uuid PRIMARY KEY,
  violation_id   uuid NOT NULL REFERENCES violations(id),
  call_id        uuid NOT NULL,
  message_seq    int  NOT NULL,
  speaker        text NOT NULL,
  span_start     int  NOT NULL,
  span_end       int  NOT NULL,
  kind           text NOT NULL CHECK (kind IN ('MATCH','ABSENCE','QUOTE')),
  snippet_redacted text NOT NULL,
  snippet_sha256 text NOT NULL,
  CHECK (span_start >= 0 AND span_end > span_start),
  FOREIGN KEY (call_id, message_seq) REFERENCES messages(call_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_evidence_violation ON evidence (violation_id);

CREATE TABLE IF NOT EXISTS audit_events (
  id             bigserial PRIMARY KEY,
  tenant_id      text,
  call_id        uuid,
  job_id         uuid,
  event_type     text NOT NULL,
  correlation_id text,
  detail         jsonb NOT NULL DEFAULT '{}',
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_events_call ON audit_events (call_id, id);
CREATE INDEX IF NOT EXISTS ix_events_type ON audit_events (event_type, id DESC);

-- ---------------------------------------------------------------- triggers
CREATE OR REPLACE FUNCTION yg_append_only() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'table % is append-only (INV-011)', TG_TABLE_NAME USING ERRCODE = '23514'; END
$$ LANGUAGE plpgsql;
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['audits','violations','evidence','audit_events'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_append_only ON %I', t);
    EXECUTE format('CREATE TRIGGER trg_append_only BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION yg_append_only()', t);
  END LOOP; END $$;

CREATE OR REPLACE FUNCTION yg_policy_immutable() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'policy versions cannot be deleted (INV-011)' USING ERRCODE='23514'; END IF;
  IF NEW.definition IS DISTINCT FROM OLD.definition OR NEW.checksum <> OLD.checksum OR NEW.version <> OLD.version THEN
    RAISE EXCEPTION 'policy version % is immutable (INV-011)', OLD.version USING ERRCODE='23514'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_policy_immutable ON policy_sets;
CREATE TRIGGER trg_policy_immutable BEFORE UPDATE OR DELETE ON policy_sets FOR EACH ROW EXECUTE FUNCTION yg_policy_immutable();

CREATE OR REPLACE FUNCTION yg_job_state_machine() RETURNS trigger AS $$
BEGIN
  IF OLD.state IN ('DONE','DEAD') AND NEW.state <> OLD.state THEN
    RAISE EXCEPTION 'illegal job transition % -> % (INV-015)', OLD.state, NEW.state USING ERRCODE='23514'; END IF;
  IF OLD.state = 'QUEUED' AND NEW.state = 'DONE' THEN
    RAISE EXCEPTION 'illegal job transition QUEUED -> DONE (INV-015)' USING ERRCODE='23514'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_job_state ON audit_jobs;
CREATE TRIGGER trg_job_state BEFORE UPDATE ON audit_jobs FOR EACH ROW EXECUTE FUNCTION yg_job_state_machine();

-- INV-003 (deferred, checked at COMMIT): every violation has evidence
CREATE OR REPLACE FUNCTION yg_violation_needs_evidence() RETURNS trigger AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM evidence WHERE violation_id = NEW.id) THEN
    RAISE EXCEPTION 'INV-003: violation % has no evidence', NEW.id USING ERRCODE='23514'; END IF;
  RETURN NULL;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_violation_evidence ON violations;
CREATE CONSTRAINT TRIGGER trg_violation_evidence AFTER INSERT ON violations
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION yg_violation_needs_evidence();

-- INV-001 (deferred): deterministic CRITICAL violation => audit verdict CRITICAL
CREATE OR REPLACE FUNCTION yg_inv001() RETURNS trigger AS $$
DECLARE v text;
BEGIN
  IF NEW.method = 'DETERMINISTIC' AND NEW.severity = 'CRITICAL' THEN
    SELECT verdict INTO v FROM audits WHERE id = NEW.audit_id;
    IF v <> 'CRITICAL' THEN
      RAISE EXCEPTION 'INV-001: deterministic CRITICAL violation but audit verdict=%', v USING ERRCODE='23514'; END IF;
  END IF; RETURN NULL;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_inv001 ON violations;
CREATE CONSTRAINT TRIGGER trg_inv001 AFTER INSERT ON violations
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION yg_inv001();
