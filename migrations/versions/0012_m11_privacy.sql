-- M11：删除请求、清理回执、备份轮换和混合根任务。
CREATE TABLE IF NOT EXISTS app.privacy_requests (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 清理请求编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  kind text NOT NULL,  -- trip_delete 或 journal_delete
  target_id uuid NOT NULL,  -- 被删资源
  resource_revision int NOT NULL DEFAULT 1,  -- 主事务里加过的版本
  status text NOT NULL,  -- open、done、overdue
  created_at timestamptz NOT NULL DEFAULT now(),  -- 请求时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.privacy_items (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 回执编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  request_id uuid NOT NULL,  -- 所属请求
  object_type text NOT NULL,  -- reminders、cache、private_file、checkpoints、thumbnails、exports、backup
  status text NOT NULL,  -- pending、done
  due_at timestamptz NOT NULL,  -- 到期清理时刻
  receipt text,  -- 逐项回执
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.backups (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 备份编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  request_id uuid NOT NULL,  -- 对应清理请求
  object_key text NOT NULL,  -- 私有备份路径
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  expires_at timestamptz NOT NULL,  -- 7 天后轮换
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.root_runs (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 根任务编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  trip_id uuid,  -- 可空
  proposal_id uuid,  -- 行程卡片
  journal_id uuid,  -- 手账卡片
  plan_decision text,  -- accept、reject 或空
  disconnected boolean NOT NULL DEFAULT false,  -- SSE 断开后仍可恢复
  art_calls int NOT NULL DEFAULT 0,  -- 付费背景次数
  award_count int NOT NULL DEFAULT 0,  -- 发奖次数
  reminder_count int NOT NULL DEFAULT 0,  -- 提醒次数
  payload jsonb NOT NULL DEFAULT '{}',  -- 两张卡的摘要
  created_at timestamptz NOT NULL DEFAULT now(),  -- 创建时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

ALTER TABLE app.privacy_requests OWNER TO postgres;
ALTER TABLE app.privacy_items OWNER TO postgres;
ALTER TABLE app.backups OWNER TO postgres;
ALTER TABLE app.root_runs OWNER TO postgres;

ALTER TABLE app.privacy_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.privacy_requests FORCE ROW LEVEL SECURITY;
ALTER TABLE app.privacy_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.privacy_items FORCE ROW LEVEL SECURITY;
ALTER TABLE app.backups ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.backups FORCE ROW LEVEL SECURITY;
ALTER TABLE app.root_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.root_runs FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS privacy_requests_owner ON app.privacy_requests;
CREATE POLICY privacy_requests_owner ON app.privacy_requests
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS privacy_items_owner ON app.privacy_items;
CREATE POLICY privacy_items_owner ON app.privacy_items
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS backups_owner ON app.backups;
CREATE POLICY backups_owner ON app.backups
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS root_runs_owner ON app.root_runs;
CREATE POLICY root_runs_owner ON app.root_runs
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.privacy_requests, app.privacy_items, app.backups, app.root_runs
  TO tripmate;
