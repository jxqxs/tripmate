-- M08：奇遇模板、任务、授权素材和成就。模板共享，任务按账号隔离。
CREATE TABLE IF NOT EXISTS app.quest_templates (
  template_id text PRIMARY KEY,  -- 规则编号，例如 cafe_taste
  version int NOT NULL,  -- 规则版本
  theme text NOT NULL,  -- 同主题去重
  scene text NOT NULL,  -- cafe、lake、street 或 generic
  payload jsonb NOT NULL,  -- 条件、话术和耗时
  created_at timestamptz NOT NULL DEFAULT now()  -- 写入时间
);

CREATE TABLE IF NOT EXISTS app.quests (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 任务编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  trip_id uuid,  -- 可空，未建旅行也能玩
  template_id text NOT NULL,  -- 展示时的规则
  theme text NOT NULL,  -- 跳过冷却按主题
  scene text NOT NULL,  -- 街景成就按场景
  state text NOT NULL,  -- offered、taken、doing、review、done、skipped、cancelled、expired
  scope text NOT NULL DEFAULT 'on_site',  -- on_site 或 blind_box
  trigger text NOT NULL,  -- user_request 或主动事件
  minutes int NOT NULL,  -- 预计分钟
  extra_cost_fen int NOT NULL DEFAULT 0,  -- 额外费用，现场任务为 0
  scores jsonb NOT NULL DEFAULT '{}'::jsonb,  -- 分项解释
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,  -- 话术、路线和构图
  presented_at timestamptz NOT NULL,  -- 真正展示时间
  completed_at timestamptz,  -- 完成时间
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.quest_materials (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 素材编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 素材归属
  quest_id uuid NOT NULL,  -- 来源任务
  kind text NOT NULL,  -- note、rating、observation、photo
  body text NOT NULL DEFAULT '',  -- 原话
  rating int,  -- 1–10，可空
  allowed_for_journal boolean NOT NULL DEFAULT false,  -- 主动加入手账后才为真
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  revoked_at timestamptz,  -- 删除来源后重算成就
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.awards (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 奖励编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 成就归属
  rule_id text NOT NULL,  -- first_departure、street_observer、sunset_collector
  milestone int NOT NULL,  -- 例如街景 5、日落 3
  title text NOT NULL,  -- 显示名
  source_refs jsonb NOT NULL DEFAULT '[]'::jsonb,  -- 可回查来源
  created_at timestamptz NOT NULL DEFAULT now(),  -- 首次发奖时间
  PRIMARY KEY (environment, id),  -- 环境加编号
  UNIQUE (environment, owner_id, rule_id, milestone)  -- 同一里程碑只发一次
);

ALTER TABLE app.quest_templates OWNER TO postgres;  -- 模板归迁移角色
ALTER TABLE app.quests OWNER TO postgres;  -- 任务表
ALTER TABLE app.quest_materials OWNER TO postgres;  -- 素材表
ALTER TABLE app.awards OWNER TO postgres;  -- 成就表

ALTER TABLE app.quests ENABLE ROW LEVEL SECURITY;  -- 打开任务隔离
ALTER TABLE app.quests FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.quest_materials ENABLE ROW LEVEL SECURITY;  -- 素材隔离
ALTER TABLE app.quest_materials FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.awards ENABLE ROW LEVEL SECURITY;  -- 成就隔离
ALTER TABLE app.awards FORCE ROW LEVEL SECURITY;  -- 强制执行

DROP POLICY IF EXISTS quests_owner ON app.quests;  -- 重复迁移时先去掉旧策略
CREATE POLICY quests_owner ON app.quests
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的任务
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS quest_materials_owner ON app.quest_materials;  -- 素材策略
CREATE POLICY quest_materials_owner ON app.quest_materials
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的素材
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS awards_owner ON app.awards;  -- 成就策略
CREATE POLICY awards_owner ON app.awards
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的徽章
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

GRANT SELECT ON app.quest_templates TO tripmate;  -- 模板只读
GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.quests, app.quest_materials, app.awards
  TO tripmate;  -- 应用角色读写用户数据
