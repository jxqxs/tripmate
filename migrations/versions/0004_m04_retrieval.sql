-- M04：公共资料、切片、知识库版本和地点规则。写入走安全函数，读取受行级安全约束。
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS role text NOT NULL DEFAULT 'user';  -- 导入只允许 admin，普通账号保持 user

CREATE TABLE IF NOT EXISTS app.knowledge_versions (
  environment text PRIMARY KEY,  -- fixture 与 live 的版本分开
  version int NOT NULL DEFAULT 0  -- 每次成功换版加一，旧缓存据此失效
);

CREATE TABLE IF NOT EXISTS app.documents (
  environment text NOT NULL,  -- 与当前进程环境一致才能读到
  id uuid NOT NULL,  -- 服务端生成的文档编号
  owner_id uuid REFERENCES app.users (id),  -- 公共资料必须为空，私人资料指向账号
  scope text NOT NULL CHECK (scope IN ('public_guide', 'private_memory', 'private_event')),  -- 三类集合
  source_key text NOT NULL,  -- 同一资料更新时保持不变
  title text NOT NULL,  -- 展示标题，也进入检索文本
  source_uri text NOT NULL,  -- 上游出处链接
  version int NOT NULL,  -- 同一 source_key 内递增
  checksum text NOT NULL,  -- 标题加正文的哈希，相同则跳过
  state text NOT NULL CHECK (state IN ('staging', 'active', 'revoked')),  -- 未完成的版本不能被检索
  valid_until timestamptz,  -- 空表示没有到期时间
  revoked_at timestamptz,  -- 撤销后立即不可检索
  province text NOT NULL DEFAULT '',  -- 省份，用来区分同名城市
  city text NOT NULL DEFAULT '',  -- 城市名，问题里出现时用来过滤
  city_key text NOT NULL DEFAULT '',  -- 内部城市键，江苏泰州和浙江台州不同
  aliases text[] NOT NULL DEFAULT '{}',  -- 别名，供名称命中
  body text NOT NULL,  -- 可引用的事实正文，不含来源附录
  created_at timestamptz NOT NULL DEFAULT now(),  -- 入库时间
  PRIMARY KEY (environment, id),  -- 环境加编号
  UNIQUE (environment, source_key, version),  -- 同一资料的版本不重复
  CHECK ((scope = 'public_guide') = (owner_id IS NULL))  -- 公共资料不能挂在某个账号下
);

CREATE TABLE IF NOT EXISTS app.chunks (
  environment text NOT NULL,  -- 与父文档同一环境
  id uuid NOT NULL,  -- 切片编号，回答只能引用本次候选里的编号
  doc_id uuid NOT NULL,  -- 父文档
  seq int NOT NULL,  -- 文档内顺序，从 0 开始
  body text NOT NULL,  -- 这一段可引用原文
  search_text text NOT NULL,  -- 标题、别名、城市和正文，供词面检索
  embedding vector(1024),  -- 1024 维。未完成向量前保持空
  embed_version text NOT NULL,  -- 模型、维度和规范化版本，不能混排
  start_offset int NOT NULL,  -- 在正文中的起点
  end_offset int NOT NULL,  -- 在正文中的终点
  PRIMARY KEY (environment, id),  -- 环境加切片编号
  UNIQUE (environment, doc_id, seq),  -- 同一文档切片序号唯一
  FOREIGN KEY (environment, doc_id) REFERENCES app.documents (environment, id) ON DELETE CASCADE  -- 文档删除时切片一起删
);

CREATE TABLE IF NOT EXISTS app.place_rules (
  environment text NOT NULL,  -- 规则也按环境隔离
  id uuid NOT NULL,  -- 规则编号
  poi_name text,  -- 专属规则的地点名。场景和通用规则为空
  city_key text NOT NULL,  -- 必须带城市，避免同名异城串用
  scene text,  -- 场景标签。未知场景不能走这一层
  level text NOT NULL CHECK (level IN ('poi', 'scene', 'generic')),  -- 专属、场景、通用
  body text NOT NULL,  -- 可核查的规则正文
  source_uri text NOT NULL,  -- 规则出处
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE INDEX IF NOT EXISTS doc_scope ON app.documents (environment, owner_id, scope, state);  -- 检索前按归属和状态过滤
CREATE INDEX IF NOT EXISTS chunk_terms ON app.chunks USING gin (search_text gin_trgm_ops);  -- 词面相似度走三元组索引

ALTER TABLE app.documents OWNER TO postgres;  -- 表主是迁移角色，应用角色不能改表结构
ALTER TABLE app.chunks OWNER TO postgres;  -- 切片表同样归迁移角色
ALTER TABLE app.knowledge_versions OWNER TO postgres;  -- 版本表归迁移角色
ALTER TABLE app.place_rules OWNER TO postgres;  -- 规则表归迁移角色

ALTER TABLE app.documents ENABLE ROW LEVEL SECURITY;  -- 打开行级安全
ALTER TABLE app.documents FORCE ROW LEVEL SECURITY;  -- 即使表主查询也走策略。安全函数以超级用户执行，不受此限
ALTER TABLE app.chunks ENABLE ROW LEVEL SECURITY;  -- 切片同样隔离
ALTER TABLE app.chunks FORCE ROW LEVEL SECURITY;  -- 禁止应用角色绕过
ALTER TABLE app.place_rules ENABLE ROW LEVEL SECURITY;  -- 规则按环境可见
ALTER TABLE app.place_rules FORCE ROW LEVEL SECURITY;  -- 强制执行

DROP POLICY IF EXISTS documents_read ON app.documents;  -- 重复迁移时先去掉旧策略
CREATE POLICY documents_read ON app.documents
  USING (
    environment = current_setting('tripmate.environment', true)  -- 先限制环境
    AND state = 'active'  -- 暂存和已撤销的版本对应用角色不可见
    AND revoked_at IS NULL  -- 撤销标记存在即不可读
    AND (valid_until IS NULL OR valid_until > now())  -- 过期资料不可读
    AND (
      (scope = 'public_guide' AND owner_id IS NULL)  -- 公共攻略对已登录检索可见
      OR owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid  -- 私人资料只给本人
    )
  );

DROP POLICY IF EXISTS chunks_read ON app.chunks;  -- 切片不能脱离父文档单独放开
CREATE POLICY chunks_read ON app.chunks
  USING (
    environment = current_setting('tripmate.environment', true)  -- 环境一致
    AND EXISTS (
      SELECT 1 FROM app.documents d  -- 父文档必须已经通过上面的可见条件
      WHERE d.environment = chunks.environment AND d.id = chunks.doc_id
    )
  );

DROP POLICY IF EXISTS place_rules_read ON app.place_rules;  -- 规则只按环境读取
CREATE POLICY place_rules_read ON app.place_rules
  USING (environment = current_setting('tripmate.environment', true));  -- 不跨 fixture 与 live

CREATE OR REPLACE FUNCTION app.user_is_admin(p_owner uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM app.users WHERE id = p_owner AND role = 'admin' AND revoked_at IS NULL);  -- 只回答是不是管理员
$$;

CREATE OR REPLACE FUNCTION app.knowledge_version(p_environment text) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  current_version int;  -- 当前环境的知识库版本
BEGIN
  INSERT INTO app.knowledge_versions (environment, version) VALUES (p_environment, 0)  -- 第一次读取时建一行
    ON CONFLICT (environment) DO NOTHING;  -- 已有行则保持
  SELECT version INTO current_version FROM app.knowledge_versions WHERE environment = p_environment;  -- 读出版本
  RETURN current_version;  -- 给检索缓存做键
END $$;

CREATE OR REPLACE FUNCTION app.active_checksum(p_environment text, p_source_key text) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT checksum FROM app.documents  -- 只看当前生效版本
  WHERE environment = p_environment AND source_key = p_source_key AND state = 'active' AND revoked_at IS NULL
  ORDER BY version DESC LIMIT 1;  -- 同一资料只应有一个生效版本
$$;

CREATE OR REPLACE FUNCTION app.stage_document(
  p_environment text, p_id uuid, p_owner uuid, p_scope text, p_source_key text, p_title text,
  p_source_uri text, p_checksum text, p_valid_until timestamptz, p_province text, p_city text,
  p_city_key text, p_aliases text[], p_body text
) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  next_version int;  -- 这一资料的下一版本号
BEGIN
  SELECT COALESCE(MAX(version), 0) + 1 INTO next_version FROM app.documents  -- 没有旧版时从 1 开始
    WHERE environment = p_environment AND source_key = p_source_key;
  INSERT INTO app.documents (
    environment, id, owner_id, scope, source_key, title, source_uri, version, checksum, state,
    valid_until, province, city, city_key, aliases, body
  ) VALUES (
    p_environment, p_id, p_owner, p_scope, p_source_key, p_title, p_source_uri, next_version, p_checksum, 'staging',
    p_valid_until, p_province, p_city, p_city_key, p_aliases, p_body
  );  -- 先放进暂存，向量全部成功前旧版继续可检索
  RETURN next_version;  -- 调用方把版本写进响应
END $$;

CREATE OR REPLACE FUNCTION app.stage_chunk(
  p_environment text, p_id uuid, p_doc uuid, p_seq int, p_body text, p_search text,
  p_embed_version text, p_start int, p_end int
) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  INSERT INTO app.chunks (environment, id, doc_id, seq, body, search_text, embed_version, start_offset, end_offset)
  VALUES (p_environment, p_id, p_doc, p_seq, p_body, p_search, p_embed_version, p_start, p_end);  -- 向量稍后单独写入
$$;

CREATE OR REPLACE FUNCTION app.set_chunk_embedding(p_environment text, p_id uuid, p_vector text, p_embed_version text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = app, public, pg_temp AS $$
  UPDATE app.chunks SET embedding = CAST(p_vector AS vector), embed_version = p_embed_version  -- 维数由列类型约束。vector 类型在 public
  WHERE environment = p_environment AND id = p_id;  -- 只更新这一片
$$;

CREATE OR REPLACE FUNCTION app.activate_document(p_environment text, p_id uuid) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  target_key text;  -- 正在换版的资料键
  next_version int;  -- 换版后的知识库版本
BEGIN
  SELECT source_key INTO target_key FROM app.documents WHERE environment = p_environment AND id = p_id AND state = 'staging';  -- 只能激活暂存行
  IF target_key IS NULL THEN
    RAISE EXCEPTION 'not staging';  -- 找不到暂存文档就整笔失败
  END IF;
  IF EXISTS (SELECT 1 FROM app.chunks WHERE environment = p_environment AND doc_id = p_id AND embedding IS NULL) THEN
    RAISE EXCEPTION 'missing embedding';  -- 还有切片没有向量，不能替换旧版
  END IF;
  UPDATE app.documents SET state = 'revoked', revoked_at = now()  -- 旧的生效版本退出检索
    WHERE environment = p_environment AND source_key = target_key AND state = 'active' AND id <> p_id;
  UPDATE app.documents SET state = 'active' WHERE environment = p_environment AND id = p_id;  -- 新版本开始可检索
  INSERT INTO app.knowledge_versions (environment, version) VALUES (p_environment, 1)  -- 第一次换版记为 1
    ON CONFLICT (environment) DO UPDATE SET version = app.knowledge_versions.version + 1;  -- 以后每次加一
  SELECT version INTO next_version FROM app.knowledge_versions WHERE environment = p_environment;  -- 读出新版本
  RETURN next_version;  -- 返回给入库结果
END $$;

CREATE OR REPLACE FUNCTION app.abort_document(p_environment text, p_id uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  DELETE FROM app.documents WHERE environment = p_environment AND id = p_id AND state = 'staging';  -- 失败只删暂存，旧版不动
$$;

CREATE OR REPLACE FUNCTION app.revoke_source(p_environment text, p_source_key text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_temp AS $$
BEGIN
  UPDATE app.documents SET state = 'revoked', revoked_at = now()  -- 生效版本立即不可检索
    WHERE environment = p_environment AND source_key = p_source_key AND state = 'active';
  INSERT INTO app.knowledge_versions (environment, version) VALUES (p_environment, 1)  -- 撤销也要让缓存失效
    ON CONFLICT (environment) DO UPDATE SET version = app.knowledge_versions.version + 1;
END $$;

REVOKE ALL ON FUNCTION app.user_is_admin(uuid) FROM PUBLIC;  -- 默认不给公共角色
REVOKE ALL ON FUNCTION app.knowledge_version(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.active_checksum(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.stage_document(text, uuid, uuid, text, text, text, text, text, timestamptz, text, text, text, text[], text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.stage_chunk(text, uuid, uuid, int, text, text, text, int, int) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.set_chunk_embedding(text, uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.activate_document(text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.abort_document(text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.revoke_source(text, text) FROM PUBLIC;

GRANT SELECT ON app.documents, app.chunks, app.place_rules, app.knowledge_versions TO tripmate;  -- 应用角色只读，写入走函数
GRANT EXECUTE ON FUNCTION app.user_is_admin(uuid), app.knowledge_version(text), app.active_checksum(text, text) TO tripmate;
GRANT EXECUTE ON FUNCTION app.stage_document(text, uuid, uuid, text, text, text, text, text, timestamptz, text, text, text, text[], text) TO tripmate;
GRANT EXECUTE ON FUNCTION app.stage_chunk(text, uuid, uuid, int, text, text, text, int, int) TO tripmate;
GRANT EXECUTE ON FUNCTION app.set_chunk_embedding(text, uuid, text, text) TO tripmate;
GRANT EXECUTE ON FUNCTION app.activate_document(text, uuid), app.abort_document(text, uuid), app.revoke_source(text, text) TO tripmate;
