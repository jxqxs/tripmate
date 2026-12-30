-- V3 旅行记忆补齐：发生日、来源、必写、随行记录开关与幂等回执。
ALTER TABLE app.journal_moments
  ADD COLUMN IF NOT EXISTS node text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS pinned boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS source_id text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS occurred_on text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS message_at timestamptz,
  ADD COLUMN IF NOT EXISTS withdrawn_at timestamptz;

CREATE TABLE IF NOT EXISTS app.journal_capture (
  environment text NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  trip_id uuid NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  revision int NOT NULL DEFAULT 0,
  last_source_id text NOT NULL DEFAULT '',
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, owner_id, trip_id)
);

CREATE TABLE IF NOT EXISTS app.journal_receipts (
  environment text NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  trip_id uuid NOT NULL,
  source_id text NOT NULL,
  result jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, owner_id, trip_id, source_id)
);

ALTER TABLE app.journal_capture OWNER TO postgres;
ALTER TABLE app.journal_receipts OWNER TO postgres;
ALTER TABLE app.journal_capture ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journal_capture FORCE ROW LEVEL SECURITY;
ALTER TABLE app.journal_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journal_receipts FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS journal_capture_owner ON app.journal_capture;
CREATE POLICY journal_capture_owner ON app.journal_capture
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS journal_receipts_owner ON app.journal_receipts;
CREATE POLICY journal_receipts_owner ON app.journal_receipts
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON app.journal_capture TO tripmate;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.journal_receipts TO tripmate;
