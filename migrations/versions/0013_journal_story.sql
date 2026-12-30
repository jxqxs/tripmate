-- V3 旅行记忆：按行程隔离的原话片段。手账成书仍写在 journals / journal_versions。
CREATE TABLE IF NOT EXISTS app.journal_moments (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 内部编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  trip_id uuid NOT NULL,  -- 必须挂在一趟旅行上
  public_id text NOT NULL,  -- 对外 m1、m2
  version int NOT NULL DEFAULT 1,  -- 更正时递增
  seq int NOT NULL,  -- 行程内顺序
  quote text NOT NULL DEFAULT '',  -- 必须是用户原话片段
  kind text NOT NULL DEFAULT 'scene',  -- scene、opinion、move
  status text NOT NULL DEFAULT 'experienced',  -- experienced、opinion
  day text NOT NULL DEFAULT '',  -- 业务日 YYYY-MM-DD
  place text NOT NULL DEFAULT '',  -- 地点短名，可空
  source text NOT NULL DEFAULT 'chat',  -- chat、quest、event、generate
  source_ref text NOT NULL DEFAULT '',  -- 奇遇或到访编号
  omitted boolean NOT NULL DEFAULT false,  -- 从手账拿掉，不删完成记录
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (environment, id),
  UNIQUE (environment, owner_id, trip_id, public_id)
);

CREATE INDEX IF NOT EXISTS journal_moments_trip_idx
  ON app.journal_moments (environment, owner_id, trip_id, seq);

ALTER TABLE app.journal_moments OWNER TO postgres;
ALTER TABLE app.journal_moments ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journal_moments FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS journal_moments_owner ON app.journal_moments;
CREATE POLICY journal_moments_owner ON app.journal_moments
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON app.journal_moments TO tripmate;
