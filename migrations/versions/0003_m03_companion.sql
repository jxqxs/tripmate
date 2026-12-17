-- M03：会话、最近对话、已核实事实和站内提醒。
CREATE TABLE IF NOT EXISTS app.threads (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  persona text NOT NULL,
  trip_id uuid,
  fatigue_until timestamptz,
  quiet_until timestamptz,
  quiet_permanent boolean NOT NULL DEFAULT false,
  revision int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id)
);

CREATE TABLE IF NOT EXISTS app.messages (
  environment text NOT NULL,
  thread_id uuid NOT NULL,
  seq int NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  role text NOT NULL,
  body text NOT NULL,
  persona text NOT NULL,
  card_json jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, thread_id, seq)
);

CREATE TABLE IF NOT EXISTS app.turns (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  thread_id uuid NOT NULL,
  seq int NOT NULL,
  persona text NOT NULL,
  fact_check text NOT NULL,
  action text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id)
);

CREATE TABLE IF NOT EXISTS app.summaries (
  environment text NOT NULL,
  thread_id uuid NOT NULL,
  rev int NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  covered_seq int NOT NULL,
  source_id text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, thread_id, rev)
);

CREATE TABLE IF NOT EXISTS app.fact_cards (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  trip_id uuid,
  amount_fen int NOT NULL,
  currency text NOT NULL,
  train_code text NOT NULL,
  depart_at text NOT NULL,
  action text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id)
);

CREATE TABLE IF NOT EXISTS app.proposals (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  trip_id uuid,
  fact_id uuid NOT NULL,
  kind text NOT NULL,
  status text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id)
);

CREATE TABLE IF NOT EXISTS app.consents (
  environment text NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  scope text NOT NULL,
  enabled boolean NOT NULL,
  revision int NOT NULL DEFAULT 1,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, owner_id, scope)
);

CREATE TABLE IF NOT EXISTS app.reminders (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  due_at timestamptz NOT NULL,
  status text NOT NULL,
  sent_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id)
);

ALTER TABLE app.threads OWNER TO postgres;
ALTER TABLE app.messages OWNER TO postgres;
ALTER TABLE app.turns OWNER TO postgres;
ALTER TABLE app.summaries OWNER TO postgres;
ALTER TABLE app.fact_cards OWNER TO postgres;
ALTER TABLE app.proposals OWNER TO postgres;
ALTER TABLE app.consents OWNER TO postgres;
ALTER TABLE app.reminders OWNER TO postgres;

DO $$
DECLARE
  item text;
BEGIN
  FOREACH item IN ARRAY ARRAY[
    'threads','messages','turns','summaries','fact_cards','proposals','consents','reminders'
  ]
  LOOP
    EXECUTE format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', item);
    EXECUTE format('ALTER TABLE app.%I FORCE ROW LEVEL SECURITY', item);
    EXECUTE format('DROP POLICY IF EXISTS %I ON app.%I', item || '_owner', item);
    EXECUTE format(
      'CREATE POLICY %I ON app.%I USING (owner_id = NULLIF(current_setting(''tripmate.user_id'', true), '''')::uuid AND environment = current_setting(''tripmate.environment'', true)) WITH CHECK (owner_id = NULLIF(current_setting(''tripmate.user_id'', true), '''')::uuid AND environment = current_setting(''tripmate.environment'', true))',
      item || '_owner', item
    );
  END LOOP;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.threads, app.messages, app.turns, app.summaries,
  app.fact_cards, app.proposals, app.consents, app.reminders
  TO tripmate;
