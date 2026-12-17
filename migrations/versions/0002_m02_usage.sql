-- M02：根任务额度、调用预留和本地用量账本。费用未知时 cost_cny 保持空值。
CREATE TABLE IF NOT EXISTS app.run_budgets (
  environment text NOT NULL,
  root_run_id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  task text NOT NULL,
  text_used int NOT NULL DEFAULT 0,
  tool_used int NOT NULL DEFAULT 0,
  embed_used int NOT NULL DEFAULT 0,
  art_used int NOT NULL DEFAULT 0,
  text_limit int NOT NULL,
  tool_limit int NOT NULL,
  embed_limit int NOT NULL,
  art_limit int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, root_run_id)
);

CREATE TABLE IF NOT EXISTS app.daily_usage (
  environment text NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  day date NOT NULL,
  generation_used int NOT NULL DEFAULT 0,
  embedding_used int NOT NULL DEFAULT 0,
  PRIMARY KEY (environment, owner_id, day)
);

CREATE TABLE IF NOT EXISTS app.usage_holds (
  environment text NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  operation_id text NOT NULL,
  root_run_id uuid NOT NULL,
  status text NOT NULL,
  attempt_count int NOT NULL DEFAULT 0,
  held_fen int,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, owner_id, operation_id)
);

CREATE TABLE IF NOT EXISTS app.usage_ledger (
  environment text NOT NULL,
  attempt_id uuid NOT NULL,
  root_run_id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  operation_id text NOT NULL,
  operation text NOT NULL,
  model text NOT NULL,
  status text NOT NULL,
  attempt_no int NOT NULL,
  input_tokens int,
  output_tokens int,
  cost_cny numeric,
  duration_ms int,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, attempt_id)
);

CREATE INDEX IF NOT EXISTS usage_ledger_root ON app.usage_ledger (environment, owner_id, root_run_id);

ALTER TABLE app.run_budgets OWNER TO postgres;
ALTER TABLE app.daily_usage OWNER TO postgres;
ALTER TABLE app.usage_holds OWNER TO postgres;
ALTER TABLE app.usage_ledger OWNER TO postgres;

ALTER TABLE app.run_budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.run_budgets FORCE ROW LEVEL SECURITY;
ALTER TABLE app.daily_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.daily_usage FORCE ROW LEVEL SECURITY;
ALTER TABLE app.usage_holds ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.usage_holds FORCE ROW LEVEL SECURITY;
ALTER TABLE app.usage_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.usage_ledger FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS run_budgets_owner ON app.run_budgets;
CREATE POLICY run_budgets_owner ON app.run_budgets
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

DROP POLICY IF EXISTS daily_usage_owner ON app.daily_usage;
CREATE POLICY daily_usage_owner ON app.daily_usage
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

DROP POLICY IF EXISTS usage_holds_owner ON app.usage_holds;
CREATE POLICY usage_holds_owner ON app.usage_holds
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

DROP POLICY IF EXISTS usage_ledger_owner ON app.usage_ledger;
CREATE POLICY usage_ledger_owner ON app.usage_ledger
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.run_budgets, app.daily_usage, app.usage_holds, app.usage_ledger
  TO tripmate;
