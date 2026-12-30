-- M01：账号、会话、空旅行、幂等与事务消息。表归 postgres 所有，应用角色受行级安全约束。
CREATE SCHEMA IF NOT EXISTS app;

CREATE TABLE IF NOT EXISTS app.users (
  id uuid PRIMARY KEY,
  username text NOT NULL UNIQUE,
  password_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz
);

CREATE TABLE IF NOT EXISTS app.sessions (
  id uuid PRIMARY KEY,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  secret_hash text NOT NULL UNIQUE,
  csrf_hash text NOT NULL,
  scope text NOT NULL DEFAULT 'user',
  expires_at timestamptz NOT NULL,
  revision int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz
);

CREATE TABLE IF NOT EXISTS app.trips (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  title text NOT NULL DEFAULT '',
  status text NOT NULL DEFAULT 'empty',
  revision int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz,
  PRIMARY KEY (environment, id)
);

CREATE TABLE IF NOT EXISTS app.idempotency (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  scope text NOT NULL,
  key text NOT NULL,
  request_hash text NOT NULL,
  result_ref uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id),
  UNIQUE (environment, owner_id, scope, key)
);

CREATE TABLE IF NOT EXISTS app.outbox (
  environment text NOT NULL,
  id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  topic text NOT NULL,
  payload jsonb NOT NULL,
  attempts int NOT NULL DEFAULT 0,
  lease_until timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id)
);

ALTER TABLE app.users OWNER TO postgres;
ALTER TABLE app.sessions OWNER TO postgres;
ALTER TABLE app.trips OWNER TO postgres;
ALTER TABLE app.idempotency OWNER TO postgres;
ALTER TABLE app.outbox OWNER TO postgres;

ALTER TABLE app.sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.sessions FORCE ROW LEVEL SECURITY;
ALTER TABLE app.trips ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.trips FORCE ROW LEVEL SECURITY;
ALTER TABLE app.idempotency ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.idempotency FORCE ROW LEVEL SECURITY;
ALTER TABLE app.outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.outbox FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS sessions_owner ON app.sessions;
CREATE POLICY sessions_owner ON app.sessions
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid)
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid);

DROP POLICY IF EXISTS trips_owner ON app.trips;
CREATE POLICY trips_owner ON app.trips
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

DROP POLICY IF EXISTS idempotency_owner ON app.idempotency;
CREATE POLICY idempotency_owner ON app.idempotency
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

DROP POLICY IF EXISTS outbox_owner ON app.outbox;
CREATE POLICY outbox_owner ON app.outbox
  USING (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  )
  WITH CHECK (
    owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid
    AND environment = current_setting('tripmate.environment', true)
  );

CREATE OR REPLACE FUNCTION app.provision_user(p_username text, p_hash text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  new_id uuid := gen_random_uuid();
BEGIN
  INSERT INTO app.users (id, username, password_hash) VALUES (new_id, p_username, p_hash);
  RETURN new_id;
END $$;

CREATE OR REPLACE FUNCTION app.user_credentials(p_username text)
RETURNS TABLE (id uuid, password_hash text)
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT id, password_hash FROM app.users
  WHERE username = p_username AND revoked_at IS NULL;
$$;

CREATE OR REPLACE FUNCTION app.session_owner(p_secret_hash text)
RETURNS TABLE (owner_id uuid, csrf_hash text, expires_at timestamptz)
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT owner_id, csrf_hash, expires_at FROM app.sessions
  WHERE secret_hash = p_secret_hash AND revoked_at IS NULL AND expires_at > now();
$$;

REVOKE ALL ON FUNCTION app.provision_user(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.user_credentials(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.session_owner(text) FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO tripmate;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.sessions, app.trips, app.idempotency, app.outbox TO tripmate;
GRANT EXECUTE ON FUNCTION app.provision_user(text, text), app.user_credentials(text), app.session_owner(text) TO tripmate;
