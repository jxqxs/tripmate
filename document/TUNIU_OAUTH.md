# 途牛 DCR 与 OAuth 使用说明

默认配置仍是 `M00` + `fixture`，`[tools.tuniu] enable_in_live=false`。真实途牛调用只通过启动前的临时环境变量打开，不要改 `config.ini`。

## 临时打开

环境变量必须在启动后端进程之前设置。在另一个终端里 `export` 不会改变已经启动的服务。

```bash
cd /home/ubuntu/agent-learning/tripmate
set -a
source document/.env
set +a
export TM_STAGE=M06
export TM_PROFILE=live
export TM_TUNIU_ENABLE=true
```

`TM_OAUTH_VAULT_KEY` 必须是 Fernet 密钥。若 `.env` 里还是空的，先自己生成一次并写入 `.env`，不要覆盖已经填好的值：

```bash
/home/ubuntu/miniconda3/envs/tripmate/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

`TM_TUNIU_REDIRECT_URI` 必须是已登记的 HTTPS 地址，路径固定为 `/api/v1/oauth/tuniu/callback`。本机没有公网 HTTPS 回调时，真实授权无法完成。

`TUNIU_API_KEY` 和 `TM_OAUTH_VAULT_KEY` 都不是 OAuth `client_secret`。客户端编号由首次 DCR 自动获得。

启动：

```bash
/home/ubuntu/miniconda3/envs/tripmate/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

测完后撤销临时覆盖：

```bash
unset TM_STAGE TM_PROFILE TM_TUNIU_ENABLE TM_TUNIU_ALLOW_REGISTER
```

然后重新启动后端，才会回到原来的进程配置。

## 从注册到查询

1. 登录 `POST /api/v1/sessions`，保存 Cookie 和 `csrf_token`。
2. `POST /api/v1/oauth/tuniu/start`，头里带 `X-CSRF-Token`，正文 `{"resource":"train"}`。
3. 浏览器打开返回的 `authorization_url`，登录途牛并同意授权。
4. 途牛回调 `GET /api/v1/oauth/tuniu/callback`。回调不带 CSRF 头，靠一次性 `state` 和当前登录会话核对。
5. `GET /api/v1/connections` 查看连接。火车和酒店要分别授权，断开一条不影响另一条。
6. `POST /api/v1/lookups` 查火车或酒店。带车次号或酒店编号时走详情。
7. `DELETE /api/v1/connections/{id}` 断开。本地立即不可用。

代理访问日志不要记录回调查询串，其中含有 `code` 和 `state`。应用日志只记阶段、状态和错误类别。

## 接口示例

发起授权：

```json
{"resource":"train"}
```

成功时的脱敏响应：

```json
{"status":"pending","provider":"tuniu","resource":"train","authorization_url":"https://openapi.tuniu.cn/oauth2/auth?..."}
```

回调成功：

```json
{"status":"connected","provider":"tuniu","resource":"train","connection_id":"..."}
```

火车搜索：

```json
{"operation":"train","params":{"departureCityName":"南京","arrivalCityName":"上海","departureDate":"2026-12-20"}}
```

酒店搜索必须同时给出入住和离店日期，系统不会默认成今天。

## 测试

默认模拟测试：

```bash
/home/ubuntu/miniconda3/envs/tripmate/bin/python -m pytest tests/m06/test_tuniu_oauth.py tests/m06/test_m06.py -q
```

真实途牛测试带 `live` 标记，默认跳过。只有同时设置 `TM_PROFILE=live`、`TM_TUNIU_ENABLE=true`、`TM_TUNIU_ALLOW_REGISTER=1`，并且已经具备回调地址和用户授权后，才能做真实搜索和详情。当前若缺少公网 HTTPS 回调，这一步记为未验证。
