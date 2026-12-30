-- M06 途牛 OAuth：应用级客户端注册与用户级令牌分开存放。密文不含明文令牌。
ALTER TABLE app.tool_connections
  -- 记下资源、授权服务器和授权范围，便于按火车或酒店分别断开
  ADD COLUMN IF NOT EXISTS resource text,
  ADD COLUMN IF NOT EXISTS issuer text,
  ADD COLUMN IF NOT EXISTS scopes text;

CREATE TABLE IF NOT EXISTS app.oauth_clients (
  environment text NOT NULL,  -- 开发环境和正式环境分开复用注册
  issuer text NOT NULL,  -- 授权服务器
  redirect_uri text NOT NULL,  -- 登记过的回调地址
  client_id text NOT NULL,  -- 平台发给本次部署的客户端编号
  auth_method text NOT NULL,  -- none、client_secret_post 或 client_secret_basic
  secret_cipher text,  -- 若平台返回密钥，只存密文
  expires_at timestamptz,  -- 客户端密钥或注册本身的到期时间，可空
  payload_cipher text NOT NULL,  -- 完整 client_info 密文
  created_at timestamptz NOT NULL DEFAULT now(),  -- 首次注册时间
  PRIMARY KEY (environment, issuer, redirect_uri)  -- 同一环境同一回调只保留一份
);

CREATE TABLE IF NOT EXISTS app.oauth_tokens (
  environment text NOT NULL,  -- 环境
  owner_id uuid NOT NULL REFERENCES app.users (id),  -- 令牌只属于这个登录用户
  resource text NOT NULL,  -- 火车或酒店资源地址
  connection_id uuid NOT NULL,  -- 对应 tool_connections.id
  issuer text NOT NULL,  -- 签发方
  scopes text NOT NULL,  -- 实际授予的范围
  token_cipher text NOT NULL,  -- access_token、refresh_token 等整包密文
  expires_at timestamptz,  -- 访问令牌到期时间
  updated_at timestamptz NOT NULL DEFAULT now(),  -- 最近一次写入或刷新
  PRIMARY KEY (environment, owner_id, resource)  -- 同一用户同一资源一份令牌
);

ALTER TABLE app.oauth_clients OWNER TO postgres;  -- 迁移角色持有表
ALTER TABLE app.oauth_tokens OWNER TO postgres;  -- 令牌表同样归迁移角色

ALTER TABLE app.oauth_tokens ENABLE ROW LEVEL SECURITY;  -- 用户令牌按账号隔离
ALTER TABLE app.oauth_tokens FORCE ROW LEVEL SECURITY;  -- 强制执行

DROP POLICY IF EXISTS oauth_tokens_owner ON app.oauth_tokens;  -- 重复迁移时先去掉旧策略
CREATE POLICY oauth_tokens_owner ON app.oauth_tokens
  USING (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true))  -- 只能看见自己的令牌
  WITH CHECK (owner_id = NULLIF(current_setting('tripmate.user_id', true), '')::uuid AND environment = current_setting('tripmate.environment', true));  -- 写入也必须是自己

GRANT SELECT, INSERT, UPDATE, DELETE ON app.oauth_clients TO tripmate;  -- 客户端注册是部署级资料，应用按环境读写
GRANT SELECT, INSERT, UPDATE, DELETE ON app.oauth_tokens TO tripmate;  -- 用户令牌仍受行级安全约束
GRANT SELECT, INSERT, UPDATE, DELETE ON app.tool_connections TO tripmate;  -- 连接表继续给应用使用
