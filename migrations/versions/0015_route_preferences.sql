-- R9: preference metadata and route recommendation fixtures. All rows stay account and trip scoped.
ALTER TABLE app.memories ADD COLUMN IF NOT EXISTS trip_id uuid;
ALTER TABLE app.memories ADD COLUMN IF NOT EXISTS purpose text NOT NULL DEFAULT 'route_recommendation';
ALTER TABLE app.memories ADD COLUMN IF NOT EXISTS allow_model boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS app.trip_route_context (
  environment text NOT NULL,
  trip_id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  origin_ref text NOT NULL,
  origin_label text NOT NULL DEFAULT '',
  destination_ref text NOT NULL,
  destination_label text NOT NULL DEFAULT '',
  provider text NOT NULL DEFAULT 'fixture',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, trip_id)
);

CREATE TABLE IF NOT EXISTS app.route_candidates (
  environment text NOT NULL,
  trip_id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  ref text NOT NULL,
  label text NOT NULL,
  tags text[] NOT NULL DEFAULT '{}',
  stay_min int NOT NULL CHECK (stay_min > 0),
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, trip_id, ref)
);

CREATE TABLE IF NOT EXISTS app.route_legs (
  environment text NOT NULL,
  trip_id uuid NOT NULL,
  owner_id uuid NOT NULL REFERENCES app.users (id),
  origin_ref text NOT NULL,
  destination_ref text NOT NULL,
  seconds int,
  status text NOT NULL DEFAULT 'ok',
  distance_m int,
  observed_at timestamptz,
  provider text NOT NULL DEFAULT 'fixture',
  PRIMARY KEY (environment, trip_id, origin_ref, destination_ref)
);

ALTER TABLE app.trip_route_context OWNER TO postgres;
ALTER TABLE app.route_candidates OWNER TO postgres;
ALTER TABLE app.route_legs OWNER TO postgres;

ALTER TABLE app.trip_route_context ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.trip_route_context FORCE ROW LEVEL SECURITY;
ALTER TABLE app.route_candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.route_candidates FORCE ROW LEVEL SECURITY;
ALTER TABLE app.route_legs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.route_legs FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS trip_route_context_owner ON app.trip_route_context;
CREATE POLICY trip_route_context_owner ON app.trip_route_context
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS route_candidates_owner ON app.route_candidates;
CREATE POLICY route_candidates_owner ON app.route_candidates
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS route_legs_owner ON app.route_legs;
CREATE POLICY route_legs_owner ON app.route_legs
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON app.trip_route_context, app.route_candidates, app.route_legs TO tripmate;
