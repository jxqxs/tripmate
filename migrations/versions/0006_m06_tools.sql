-- M06：外部连接状态和查询回执。途牛默认关闭，表先建好供撤销使用。
CREATE TABLE IF NOT EXISTS app.tool_connections (
  environment text NOT NULL,  -- fixture 与 live 分开
  id uuid NOT NULL,  -- 连接编号
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 只属于这个账号
  provider text NOT NULL,  -- tuniu_train 或 tuniu_hotel
  status text NOT NULL,  -- connected、revoked 或 not_connected
  created_at timestamptz NOT NULL DEFAULT now(),  -- 建立时间
  revoked_at timestamptz,  -- 撤销时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

CREATE TABLE IF NOT EXISTS app.lookup_receipts (
  environment text NOT NULL,  -- 环境
  id uuid NOT NULL,  -- 回执编号，也是对外 source_ref 的一部分
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 发起查询的账号
  operation text NOT NULL,  -- 七类操作之一
  result jsonb NOT NULL,  -- 规范化后的结果，不含密钥
  created_at timestamptz NOT NULL DEFAULT now(),  -- 写入时间
  PRIMARY KEY (environment, id)  -- 环境加编号
);

ALTER TABLE app.tool_connections OWNER TO postgres;  -- 表主是迁移角色
ALTER TABLE app.lookup_receipts OWNER TO postgres;  -- 回执表同样归迁移角色

ALTER TABLE app.tool_connections ENABLE ROW LEVEL SECURITY;  -- 打开行级安全
ALTER TABLE app.tool_connections FORCE ROW LEVEL SECURITY;  -- 强制执行
ALTER TABLE app.lookup_receipts ENABLE ROW LEVEL SECURITY;  -- 回执也隔离
ALTER TABLE app.lookup_receipts FORCE ROW LEVEL SECURITY;  -- 强制执行

DROP POLICY IF EXISTS tool_connections_owner ON app.tool_connections;  -- 重复迁移时先去掉旧策略
CREATE POLICY tool_connections_owner ON app.tool_connections
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的连接
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

DROP POLICY IF EXISTS lookup_receipts_owner ON app.lookup_receipts;  -- 回执策略
CREATE POLICY lookup_receipts_owner ON app.lookup_receipts
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的查询
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

GRANT SELECT, INSERT, UPDATE, DELETE ON app.tool_connections, app.lookup_receipts TO tripmate;  -- 应用角色按行级安全读写
