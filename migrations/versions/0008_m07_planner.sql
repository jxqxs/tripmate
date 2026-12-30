-- M07：行程版本、规划提案、到访事件和实付。计划与事实分开保存。
CREATE TABLE IF NOT EXISTS app.plan_versions (
  environment text NOT NULL,  -- fixture 与 live 分开
  trip_id uuid NOT NULL,  -- 所属旅行
  revision int NOT NULL,  -- 从 1 递增的正式版本
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  status text NOT NULL,  -- confirmed、draft 或 incomplete
  known_fen int NOT NULL,  -- 已知费用合计，单位分
  unknown_slots jsonb NOT NULL DEFAULT '[]'::jsonb,  -- 缺价序号
  remaining_fen int,  -- 有未知项时为空，不能写成 0
  payload jsonb NOT NULL,  -- 活动、锁定项和费用行
  created_at timestamptz NOT NULL DEFAULT now(),  -- 提交时间
  PRIMARY KEY (environment, trip_id, revision)  -- 同一旅行同一版本只有一行
);

CREATE TABLE IF NOT EXISTS app.plan_proposals (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 提案编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 提案归属
  trip_id uuid NOT NULL,  -- 针对哪一趟旅行
  base_revision int NOT NULL,  -- 生成时所依据的正式版本
  status text NOT NULL,  -- needs_confirmation、accepted、rejected、conflict、incomplete
  preview_ref text NOT NULL,  -- 预览摘要，确认时必须带回
  before_fen int NOT NULL,  -- 变更前已知费用
  after_fen int,  -- 变更后已知费用。冲突提案可空
  remaining_fen int,  -- 变更后余额。未知时为空
  payload jsonb NOT NULL,  -- 差异、原因和候选计划
  expires_at timestamptz NOT NULL,  -- 默认 15 分钟后失效
  decided_at timestamptz,  -- 用户决定时间
  created_at timestamptz NOT NULL DEFAULT now(),  -- 生成时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.trip_events (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 事件编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 事件归属
  trip_id uuid NOT NULL,  -- 所属旅行
  kind text NOT NULL,  -- visited 等到访事实
  place_id text NOT NULL,  -- 地点编号，例如 park
  note text NOT NULL DEFAULT '',  -- 用户原话或备注
  occurred_at timestamptz NOT NULL,  -- 实际发生时间
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.trip_expenses (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 支出编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 支出归属
  trip_id uuid NOT NULL,  -- 所属旅行
  slot int NOT NULL,  -- 对应费用行
  amount_fen int NOT NULL,  -- 实付，单位分
  source text NOT NULL,  -- user 或供应商标识
  refund_status text NOT NULL DEFAULT 'none',  -- none、unknown、refunded
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

ALTER TABLE app.plan_versions OWNER TO postgres;  -- 表主是迁移角色
ALTER TABLE app.plan_proposals OWNER TO postgres;  -- 提案表同样归迁移角色
ALTER TABLE app.trip_events OWNER TO postgres;  -- 事件表
ALTER TABLE app.trip_expenses OWNER TO postgres;  -- 支出表

ALTER TABLE app.plan_versions ENABLE ROW LEVEL SECURITY;  -- 打开行级安全
ALTER TABLE app.plan_versions FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.plan_proposals ENABLE ROW LEVEL SECURITY;  -- 提案隔离
ALTER TABLE app.plan_proposals FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.trip_events ENABLE ROW LEVEL SECURITY;  -- 事件隔离
ALTER TABLE app.trip_events FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.trip_expenses ENABLE ROW LEVEL SECURITY;  -- 支出隔离
ALTER TABLE app.trip_expenses FORCE ROW LEVEL SECURITY;  -- 强制执行

DROP POLICY IF EXISTS plan_versions_owner ON app.plan_versions;  -- 重复迁移时先去掉旧策略
CREATE POLICY plan_versions_owner ON app.plan_versions
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的版本
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS plan_proposals_owner ON app.plan_proposals;  -- 提案策略
CREATE POLICY plan_proposals_owner ON app.plan_proposals
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的提案
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS trip_events_owner ON app.trip_events;  -- 事件策略
CREATE POLICY trip_events_owner ON app.trip_events
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的到访
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS trip_expenses_owner ON app.trip_expenses;  -- 支出策略
CREATE POLICY trip_expenses_owner ON app.trip_expenses
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的实付
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.plan_versions, app.plan_proposals, app.trip_events, app.trip_expenses
  TO tripmate;  -- 应用角色只能读写这些业务表
