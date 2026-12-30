-- M09：原图、分组、独立事件和看图排队。原件按账号隔离，预览可过期。
CREATE TABLE IF NOT EXISTS app.media (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 素材编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  trip_id uuid,  -- 可空，未建旅行也能保存
  sha256 text NOT NULL,  -- 同一账号内精确去重
  phash text NOT NULL,  -- 64 位感知哈希的十六进制
  mime text NOT NULL,  -- 以解码结果为准
  byte_len int NOT NULL,  -- 原件字节
  width int NOT NULL,  -- 像素宽
  height int NOT NULL,  -- 像素高
  captured_at timestamptz,  -- 拍摄时间，可空
  timezone_known boolean NOT NULL DEFAULT false,  -- 缺时区要待核实
  has_gps boolean NOT NULL DEFAULT false,  -- 原件是否带定位，预览不得带
  gps jsonb,  -- 仅在位置授权下保存
  object_key text NOT NULL,  -- 私有原件路径名
  preview_key text,  -- 去 EXIF 预览，可空
  preview_expires_at timestamptz,  -- 24 小时后清理
  group_id uuid NOT NULL,  -- 折叠组
  role text NOT NULL,  -- representative、exact、near
  exact_of uuid,  -- 精确重复指向的代表
  hamming int,  -- 与组代表的汉明距离，代表为空
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  revoked_at timestamptz,  -- 用户删除
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.life_events (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 事件编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 事件归属
  trip_id uuid,  -- 可空
  media_id uuid,  -- 可空，手填事件没有图
  kind text NOT NULL,  -- candidate 或 visited
  confirmed boolean NOT NULL DEFAULT false,  -- 未确认不能进到访
  place_text text NOT NULL DEFAULT '',  -- 用户手填地点
  possible_place text,  -- 候选地名，不能当成到访
  occurred_at timestamptz,  -- 发生时间
  timezone_known boolean NOT NULL DEFAULT false,  -- 时区是否明确
  needs_confirmation boolean NOT NULL DEFAULT true,  -- 缺证据则待核实
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.analyze_jobs (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 作业编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 作业归属
  media_ids jsonb NOT NULL,  -- 已选素材
  consent_revision int,  -- 排队时的看图授权版本
  status text NOT NULL,  -- queued、blocked、sent、cancelled
  vision_calls int NOT NULL DEFAULT 0,  -- 实际进入传输层的看图次数
  created_at timestamptz NOT NULL DEFAULT now(),  -- 排队时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.media_captions (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 说明编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 归属
  media_id uuid NOT NULL,  -- 对应图片
  text text NOT NULL,  -- 候选或已确认说明
  confirmed boolean NOT NULL DEFAULT false,  -- 确认后才进个人索引
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

ALTER TABLE app.media OWNER TO postgres;
ALTER TABLE app.life_events OWNER TO postgres;
ALTER TABLE app.analyze_jobs OWNER TO postgres;
ALTER TABLE app.media_captions OWNER TO postgres;

ALTER TABLE app.media ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.media FORCE ROW LEVEL SECURITY;
ALTER TABLE app.life_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.life_events FORCE ROW LEVEL SECURITY;
ALTER TABLE app.analyze_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.analyze_jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE app.media_captions ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.media_captions FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS media_owner ON app.media;
CREATE POLICY media_owner ON app.media
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS life_events_owner ON app.life_events;
CREATE POLICY life_events_owner ON app.life_events
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS analyze_jobs_owner ON app.analyze_jobs;
CREATE POLICY analyze_jobs_owner ON app.analyze_jobs
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

DROP POLICY IF EXISTS media_captions_owner ON app.media_captions;
CREATE POLICY media_captions_owner ON app.media_captions
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON
  app.media, app.life_events, app.analyze_jobs, app.media_captions
  TO tripmate;
