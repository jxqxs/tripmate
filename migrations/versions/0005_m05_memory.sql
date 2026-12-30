-- M05：候选记忆、有效版本、来源撤销和当天覆盖。同一偏好键最多一条 active。
CREATE TABLE IF NOT EXISTS app.memories (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 这一版记忆的编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  kind text NOT NULL CHECK (kind IN ('short_term', 'preference', 'travel_fact', 'relation')),  -- 四类记忆
  key text NOT NULL,  -- 偏好键，例如 depart_after
  value text NOT NULL,  -- 当前这一版的内容
  scope text NOT NULL,  -- long_term 或 day
  source_ref text NOT NULL,  -- 来源。删除后重新提交必须换新来源
  confidence real NOT NULL DEFAULT 1,  -- 候选可信度。未确认前不参与推荐
  state text NOT NULL CHECK (state IN ('candidate', 'active', 'superseded', 'revoked')),  -- 只有 active 生效
  expires_at timestamptz,  -- 短期状态和当天覆盖的失效时间
  version int NOT NULL,  -- 同一键内递增
  supersedes uuid,  -- 被这一版替换的旧编号
  index_doc_id uuid,  -- 对应的私人检索文档。撤销后旧向量不可再读
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  revoked_at timestamptz,  -- 删除时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE UNIQUE INDEX IF NOT EXISTS memories_one_active  -- 同一账号、范围和偏好键只能有一条有效记忆
  ON app.memories (environment, owner_id, scope, key)  -- 锁和唯一约束都按这三项
  WHERE state = 'active';  -- 候选、已替换和已删除不占这个位置

CREATE TABLE IF NOT EXISTS app.memory_revocations (
  environment text NOT NULL,  -- 环境
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 账号
  source_ref text NOT NULL,  -- 被撤销的来源
  memory_key text NOT NULL,  -- 被撤销的偏好键
  value text NOT NULL,  -- 旧值。回查时用来屏蔽原文
  revoked_at timestamptz NOT NULL DEFAULT now(),  -- 撤销时间
  PRIMARY KEY (environment, owner_id, source_ref)  -- 同一来源只撤销一次
);

CREATE TABLE IF NOT EXISTS app.memory_overrides (
  environment text NOT NULL,  -- 环境
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 账号
  key text NOT NULL,  -- 被当天指令覆盖的偏好键
  value text NOT NULL,  -- 只在这一天生效的值
  on_date date NOT NULL,  -- 覆盖哪一天
  source_ref text NOT NULL,  -- 这次指令的来源
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, owner_id, key, on_date)  -- 同一天同一键只保留最新指令
);

ALTER TABLE app.memories OWNER TO postgres;  -- 表主是迁移角色
ALTER TABLE app.memory_revocations OWNER TO postgres;  -- 撤销清单同样归迁移角色
ALTER TABLE app.memory_overrides OWNER TO postgres;  -- 当天覆盖归迁移角色

ALTER TABLE app.memories ENABLE ROW LEVEL SECURITY;  -- 打开行级安全
ALTER TABLE app.memories FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.memory_revocations ENABLE ROW LEVEL SECURITY;  -- 撤销清单也隔离
ALTER TABLE app.memory_revocations FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.memory_overrides ENABLE ROW LEVEL SECURITY;  -- 当天覆盖也隔离
ALTER TABLE app.memory_overrides FORCE ROW LEVEL SECURITY;  -- 强制执行

DROP POLICY IF EXISTS memories_owner ON app.memories;  -- 重复迁移时先去掉旧策略
CREATE POLICY memories_owner ON app.memories
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的记忆
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS memory_revocations_owner ON app.memory_revocations;  -- 撤销清单策略
CREATE POLICY memory_revocations_owner ON app.memory_revocations
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的撤销
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS memory_overrides_owner ON app.memory_overrides;  -- 当天覆盖策略
CREATE POLICY memory_overrides_owner ON app.memory_overrides
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的覆盖
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

CREATE OR REPLACE FUNCTION app.index_private_memory(
  p_environment text, p_doc uuid, p_chunk uuid, p_owner uuid, p_source text, p_title text, p_body text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, public, pg_temp AS $$
BEGIN
  INSERT INTO app.documents (  -- 私人记忆进入检索库，归属必须是本人
    environment, id, owner_id, scope, source_key, title, source_uri, version, checksum, state,
    province, city, city_key, aliases, body
  ) VALUES (
    p_environment, p_doc, p_owner, 'private_memory', p_source, p_title, 'memory:' || p_source, 1, md5(p_body), 'active',
    '', '', '', '{}', p_body
  );
  INSERT INTO app.chunks (environment, id, doc_id, seq, body, search_text, embed_version, start_offset, end_offset)  -- 先写切片，向量可空
  VALUES (p_environment, p_chunk, p_doc, 0, p_body, p_title || E'\n' || p_body, 'memory-sql', 0, char_length(p_body));
END $$;

CREATE OR REPLACE FUNCTION app.revoke_private_memory(p_environment text, p_doc uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = app, pg_temp AS $$
  UPDATE app.documents SET state = 'revoked', revoked_at = now()  -- 旧版本立即不可检索
  WHERE environment = p_environment AND id = p_doc AND scope = 'private_memory';  -- 只动私人记忆文档
$$;

REVOKE ALL ON FUNCTION app.index_private_memory(text, uuid, uuid, uuid, text, text, text) FROM PUBLIC;  -- 默认不公开
REVOKE ALL ON FUNCTION app.revoke_private_memory(text, uuid) FROM PUBLIC;  -- 默认不公开
GRANT SELECT, INSERT, UPDATE, DELETE ON app.memories, app.memory_revocations, app.memory_overrides TO tripmate;  -- 应用角色按行级安全读写自己的记忆
GRANT EXECUTE ON FUNCTION app.index_private_memory(text, uuid, uuid, uuid, text, text, text), app.revoke_private_memory(text, uuid) TO tripmate;  -- 索引写入走安全函数
