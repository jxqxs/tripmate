-- M10：手账、版本、增强作业和页内素材槽。版本只追加，晚到作业不得覆盖当前修订。
CREATE TABLE IF NOT EXISTS app.journals (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 手账编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  trip_id uuid,  -- 可空，未建旅行也能做页
  title text NOT NULL DEFAULT '',  -- 可选标题
  current_revision int NOT NULL DEFAULT 1,  -- 当前对外修订
  created_at timestamptz NOT NULL DEFAULT now(),  -- 创建时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.journal_versions (
  environment text NOT NULL,  -- 环境
  journal_id uuid NOT NULL,  -- 所属手账
  revision int NOT NULL,  -- 从 1 递增
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  template text NOT NULL,  -- paper 或 postcard
  level text NOT NULL,  -- L1、L2、L3、draft
  payload jsonb NOT NULL,  -- 图层、原句、警告和编辑
  export_key text,  -- 私有 PNG 对象键，可空
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, journal_id, revision)  -- 一页一版
);

CREATE TABLE IF NOT EXISTS app.journal_items (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 槽位记录编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  journal_id uuid NOT NULL,  -- 所属手账
  revision int NOT NULL,  -- 对应版本
  media_id uuid,  -- 可空，缺图时仍占槽
  slot int NOT NULL,  -- 0 起
  crop jsonb NOT NULL DEFAULT '[0,0,1,1]',  -- 相对裁剪
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.journal_jobs (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 作业编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  journal_id uuid NOT NULL,  -- 所属手账
  kind text NOT NULL,  -- art 或 text
  status text NOT NULL,  -- queued、running、ready、blocked、cancelled、stale、quality_fail、billing_unknown
  base_revision int NOT NULL,  -- 启动时的手账版本
  source_refs jsonb NOT NULL DEFAULT '[]',  -- 素材引用
  consent_revision int,  -- 排队时的看图授权版本
  budget_ref text,  -- 根任务或策略标记
  style_version text,  -- 背景风格版本
  request_hash text,  -- 幂等指纹
  reserve_fen int,  -- 本次预留分，未知价格为空
  settled_fen int,  -- 已结算分，未知扣费为空
  art_calls int NOT NULL DEFAULT 0,  -- 实际进入传输层的生图次数
  result jsonb,  -- 候选图层，未应用前不写入手账当前版
  reason text,  -- 阻断或降级原因
  created_at timestamptz NOT NULL DEFAULT now(),  -- 排队时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

ALTER TABLE app.journals OWNER TO postgres;
ALTER TABLE app.journal_versions OWNER TO postgres;
ALTER TABLE app.journal_items OWNER TO postgres;
ALTER TABLE app.journal_jobs OWNER TO postgres;

ALTER TABLE app.journals ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journals FORCE ROW LEVEL SECURITY;
ALTER TABLE app.journal_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journal_versions FORCE ROW LEVEL SECURITY;
ALTER TABLE app.journal_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journal_items FORCE ROW LEVEL SECURITY;
ALTER TABLE app.journal_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.journal_jobs FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS journals_owner ON app.journals;
CREATE POLICY journals_owner ON app.journals
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS journal_versions_owner ON app.journal_versions;
CREATE POLICY journal_versions_owner ON app.journal_versions
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS journal_items_owner ON app.journal_items;
CREATE POLICY journal_items_owner ON app.journal_items
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS journal_jobs_owner ON app.journal_jobs;
CREATE POLICY journal_jobs_owner ON app.journal_jobs
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.journals, app.journal_versions, app.journal_items, app.journal_jobs
  TO tripmate;
