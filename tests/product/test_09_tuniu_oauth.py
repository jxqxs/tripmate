"""途牛 OAuth 与只读查询的模拟验收。默认不出网。"""
import json  # 解析模拟请求
import os  # 组装测试环境
import threading  # 并发注册
import uuid  # 每次使用新账号
from urllib.parse import parse_qs, urlsplit  # 从授权地址取出 state

from cryptography.fernet import Fernet  # 测试用保管密钥，不是生产密钥
from fastapi.testclient import TestClient  # 走应用接口

from app.main import create_app  # 打开 M06 接口
from app.oauth.vault import seal, unseal  # 核对加解密
from app.services.accounts import provision_user  # 建立账号
from app.services.trips import TripError  # 密文损坏应失败

VAULT = Fernet.generate_key().decode()  # 本文件专用测试密钥
REDIRECT = "https://tripmate.test/api/v1/oauth/tuniu/callback"  # 测试回调，不出网
TRAIN = "https://openapi.tuniu.cn/hybrid/mcp/train"  # 火车资源
HOTEL = "https://openapi.tuniu.cn/hybrid/mcp/hotel"  # 酒店资源


class FakeResp:
    """模拟 HTTP 响应。"""

    def __init__(self, status: int, payload=None, headers=None, text: str | None = None):
        """作用：构造一份假响应。
        输入：status 为状态码；payload 为 JSON；headers 为响应头；text 可覆盖正文。
        输出：无。
        """
        self.status_code = status  # HTTP 状态
        self._payload = payload  # JSON 对象
        self.headers = headers or {}  # 响应头
        if text is not None:
            self.text = text  # 调用方指定正文
            self.content = text.encode()  # 字节正文
        elif payload is None:
            self.text = ""  # 空正文
            self.content = b""  # 空字节
        else:
            self.text = json.dumps(payload)  # 序列化 JSON
            self.content = self.text.encode()  # 字节正文

    def json(self):
        """作用：返回 JSON 对象。
        输入：无。
        输出：原先放入的 payload。
        """
        if self._payload is None:
            return json.loads(self.text)  # 从正文还原
        return self._payload  # 直接返回


class TuniuMock:
    """模拟途牛发现、注册、换票、撤销和 MCP 查询。"""

    def __init__(self):
        """作用：准备计数器和可切换的故障。
        输入：无。
        输出：无。
        """
        self.calls = []  # 记录方法和路径，不记令牌
        self.register_count = 0  # 注册次数
        self.token_count = 0  # 换票次数
        self.refresh_count = 0  # 刷新次数
        self.tool_calls = []  # 实际调用的工具名
        self.fault = None  # 可注入发现或注册故障
        self.rotate_refresh = False  # 刷新时是否轮换 refresh_token
        self.deny_refresh = False  # 刷新是否被拒绝
        self.client_secret = None  # 默认不返回客户端密钥

    def __call__(self, method: str, url: str, **kwargs):
        """作用：按地址返回模拟结果。
        输入：method、url 为请求；kwargs 含 json 或 data。
        输出：FakeResp。
        """
        path = urlsplit(url).path  # 只看路径
        self.calls.append((method, path))  # 不记录查询串和令牌
        if self.fault == "missing_register" and (path.endswith("openid-configuration") or path.endswith("oauth-authorization-server")):
            return FakeResp(200, {
                "issuer": "https://openapi.tuniu.cn",
                "authorization_endpoint": "https://openapi.tuniu.cn/oauth2/auth",
                "token_endpoint": "https://openapi.tuniu.cn/oauth2/token",
                "code_challenge_methods_supported": ["S256"],
            })  # 两处发现文档都缺少 registration_endpoint
        if self.fault == "issuer_mismatch" and "oauth-protected-resource" in path:
            return FakeResp(200, {
                "resource": TRAIN if path.endswith("/train") else HOTEL,
                "authorization_servers": ["https://evil.example"],
            })  # 签发方不是途牛
        if "oauth-protected-resource" in path:
            resource = TRAIN if path.endswith("/train") else HOTEL  # 按路径区分资源
            return FakeResp(200, {
                "resource": resource,
                "authorization_servers": ["https://openapi.tuniu.cn"],
                "scopes_supported": ["capability:invoke", "offline_access"],
            })  # 受保护资源元数据
        if path.endswith("openid-configuration") or path.endswith("oauth-authorization-server"):
            return FakeResp(200, {
                "issuer": "https://openapi.tuniu.cn",
                "authorization_endpoint": "https://openapi.tuniu.cn/oauth2/auth",
                "token_endpoint": "https://openapi.tuniu.cn/oauth2/token",
                "registration_endpoint": "https://openapi.tuniu.cn/oauth2/register",
                "revocation_endpoint": "https://openapi.tuniu.cn/oauth2/revoke",
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            })  # 授权服务器元数据
        if path.endswith("/oauth2/register"):
            self.register_count += 1  # 记录注册次数
            if self.fault == "register_denied":
                return FakeResp(403, {"error": "access_denied"})  # 拒绝注册
            if self.fault == "register_invalid":
                return FakeResp(201, {"token_endpoint_auth_method": "none"})  # 缺少 client_id
            if self.fault == "register_timeout":
                from app.services.trips import TripError as TE  # 模拟超时

                raise TE(503, "UPSTREAM_TIMEOUT", True)  # 注册超时不重试
            body = {"client_id": "cid-test", "token_endpoint_auth_method": "none"}  # 公共客户端
            if self.client_secret:
                body["client_secret"] = self.client_secret  # 仅在用例需要时返回
                body["token_endpoint_auth_method"] = "client_secret_post"  # 按返回方式认证
            return FakeResp(201, body)  # 注册成功
        if path.endswith("/oauth2/token"):
            form = kwargs.get("data") or {}  # 必须是表单
            if form.get("grant_type") == "refresh_token":
                self.refresh_count += 1  # 刷新次数
                if self.deny_refresh:
                    return FakeResp(400, {"error": "invalid_grant"})  # 刷新被拒绝
                payload = {
                    "access_token": "access-refreshed",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": "capability:invoke offline_access",
                }  # 新访问令牌
                if self.rotate_refresh:
                    payload["refresh_token"] = "refresh-rotated"  # 轮换刷新令牌
                else:
                    payload["refresh_token"] = form.get("refresh_token")  # 未轮换
                return FakeResp(200, payload)  # 刷新成功
            self.token_count += 1  # 授权码换票
            if self.fault == "token_denied" or form.get("code") == "bad-code":
                return FakeResp(400, {"error": "invalid_grant"})  # 平台拒绝换票
            return FakeResp(200, {
                "access_token": "access-live",
                "refresh_token": "refresh-live",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "capability:invoke offline_access",
            })  # 换票成功
        if path.endswith("/oauth2/revoke"):
            return FakeResp(200, {})  # 撤销成功
        if path.endswith("/hybrid/mcp/train") or path.endswith("/hybrid/mcp/hotel"):
            return self._mcp(path, kwargs.get("json") or {})  # MCP 调用
        return FakeResp(404, {"error": "not_found"})  # 未知地址

    def _mcp(self, path: str, body: dict):
        """作用：模拟 MCP 初始化、清单和只读调用。
        输入：path 为资源路径；body 为 JSON-RPC。
        输出：FakeResp。
        """
        method = body.get("method")  # RPC 方法
        headers = {"Mcp-Session-Id": "sess-test"}  # 模拟会话号
        if method == "initialize":
            return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"protocolVersion": "2025-11-25"}}, headers)  # 握手成功
        if method == "notifications/initialized":
            return FakeResp(202, None, headers)  # 通知已接受
        if method == "tools/list":
            tools = [  # 清单里故意放入下单工具
                {"name": "searchLowestPriceTrain"},
                {"name": "queryTrainDetail"},
                {"name": "bookTrain"},
                {"name": "tuniuHotelSearch"},
                {"name": "tuniuHotelDetail"},
                {"name": "tuniuHotelCreateOrder"},
            ]
            return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": tools}}, headers)  # 返回清单
        if method == "tools/call":
            name = (body.get("params") or {}).get("name")  # 工具名
            self.tool_calls.append(name)  # 记录实际调用
            if name in {"bookTrain", "tuniuHotelCreateOrder"}:
                return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"isError": True}}, headers)  # 下单不应被调用到这里
            if name == "searchLowestPriceTrain":
                data = {"successCode": True, "data": [{
                    "trainNum": "G1",
                    "departStationName": "南京南",
                    "destStationName": "上海虹桥",
                    "departureTime": "2026-12-20 08:00",
                    "arrivalTime": "2026-12-20 09:20",
                    "price": {"edzPrice": "139.5"},
                    "seatAvailable": {"edzNum": 3},
                }]}  # 模拟列表
                return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"structuredContent": data}}, headers)
            if name == "queryTrainDetail":
                data = {"successCode": True, "data": {"trainInfo": {
                    "trainNum": "G1",
                    "departStationName": "南京南",
                    "destStationName": "上海虹桥",
                }, "seatInfo": [{"seatName": "二等", "price": 139.5, "leftNumber": 3, "resId": 1}]}}  # 详情含下单字段，规范化时应丢掉
                return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"structuredContent": data}}, headers)
            if name == "tuniuHotelSearch":
                data = {"success": True, "hotels": [{"hotelId": 88, "hotelName": "测试酒店", "cityName": "南京", "lowestPrice": 320}]}  # 起价
                return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"structuredContent": data}}, headers)
            if name == "tuniuHotelDetail":
                data = {"hotelId": 88, "hotelName": "测试酒店", "roomTypes": [{"roomTypeName": "大床", "ratePlans": [{"ratePlanName": "含早", "rmbPrices": "640", "count": 2, "preBookParam": "secret-book"}]}]}  # 详情含预订参数
                return FakeResp(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"structuredContent": data}}, headers)
        return FakeResp(400, {"error": "bad_mcp"})  # 未知 MCP 方法


def _env(live: bool = False) -> dict[str, str]:
    """作用：组装测试环境。
    输入：live 为是否打开 live 档。
    输出：环境变量字典。
    """
    env = dict(os.environ)  # 数据库和 Redis 沿用当前进程
    env["TM_STAGE"] = "M06"  # 打开旅行工具
    env["TM_PROFILE"] = "live" if live else "fixture"  # 默认 fixture
    env["TM_ENVIRONMENT"] = "oauth-" + uuid.uuid4().hex[:8]  # 每次使用独立环境，避免复用上次注册
    if live:
        env["DASHSCOPE_API_KEY"] = env.get("DASHSCOPE_API_KEY") or "test-llm"  # live 自检需要占位，不访问模型
        env["DASHSCOPE_BASE_URL"] = "https://maas.qianwenaiapi.com/compatible-mode/v1"  # 锁定主机
        env["LANGSMITH_API_KEY"] = env.get("LANGSMITH_API_KEY") or "test-trace"  # 监测占位
        env["AMAP_WEB_KEY"] = env.get("AMAP_WEB_KEY") or "test-map"  # 高德开关默认打开，给占位
        env["TM_OAUTH_VAULT_KEY"] = VAULT  # 测试保管密钥
        env["TM_TUNIU_REDIRECT_URI"] = REDIRECT  # 测试回调
        env["TM_TUNIU_ENABLE"] = "true"  # 临时打开途牛，不改 ini
    return env  # 交给 create_app


def _app(live: bool = False, mock: TuniuMock | None = None):
    """作用：创建测试应用并挂上模拟途牛。
    输入：live 为档位；mock 为假传输。
    输出：FastAPI 应用。
    """
    app = create_app(env=_env(live), use_dotenv=False)  # 测试不读 .env
    if mock is not None:
        app.state.runtime.tuniu_http = mock  # 注入模拟服务
        app.state.runtime.tuniu_force = True  # 打开模拟途牛链路
        app.state.runtime.oauth_vault_key = VAULT  # 测试保管密钥
        app.state.runtime.tuniu_redirect = REDIRECT  # 测试回调
    return app  # 交给用例


def _close(app) -> None:
    """作用：关闭检查点池和数据库引擎。
    输入：app 为应用。
    输出：无。
    """
    app.state.runtime.pool.close()  # 关闭检查点池
    app.state.runtime.engine.dispose()  # 释放数据库连接


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client、username、password。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})  # 登录
    assert response.status_code == 200, response.text  # 必须成功
    return response.json()["csrf_token"]  # 后续写请求使用


def _user(app):
    """作用：建立本用例账号。
    输入：app 为应用。
    输出：用户名和口令。
    """
    username = f"tn-{uuid.uuid4().hex[:8]}"  # 新账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 写入数据库
    return username, password  # 给登录使用


def _connect(client: TestClient, csrf: str, resource: str) -> dict:
    """作用：走完模拟授权，返回回调结果。
    输入：client、csrf、resource。
    输出：回调 JSON。
    """
    started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf}, json={"resource": resource})  # 发起授权
    assert started.status_code == 200, started.text  # 必须返回跳转地址
    url = started.json()["authorization_url"]  # 授权地址只在测试内解析
    state = parse_qs(urlsplit(url).query)["state"][0]  # 取出一次性 state
    done = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code", "iss": "https://openapi.tuniu.cn"})  # 模拟回调
    assert done.status_code == 200, done.text  # 回调成功
    return done.json()  # 连接状态


def test_fixture_and_disabled_tuniu_stay_offline():
    """作用：确认 fixture 和途牛关闭时不访问外部，并保持未连接。
    输入：无。
    输出：无。
    """
    mock = TuniuMock()  # 即使挂上模拟服务，fixture 也不该调用
    app = _app(False, mock)  # fixture 应用
    username, password = _user(app)  # 建账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf}, json={"resource": "train"})  # 发起连接
            assert started.json()["status"] == "not_connected", started.text  # 关闭时未连接
            looked = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "train", "params": {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"}},
            )  # fixture 火车仍走固定响应
            assert looked.json()["provider"] == "fixture_map", looked.text  # 不是途牛 live
        assert mock.calls == []  # 没有任何途牛 HTTP
    finally:
        _close(app)  # 释放连接


def test_discovery_register_callback_and_query():
    """作用：确认发现、首次注册、回调换票和只读查询能走通，且响应不含令牌。
    输入：无。
    输出：无。
    """
    mock = TuniuMock()  # 模拟途牛
    app = _app(True, mock)  # live 档加模拟传输
    username, password = _user(app)  # 建账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            first = _connect(client, csrf, "train")  # 首次连接会注册
            assert first["status"] == "connected", first  # 已连接
            assert "access-live" not in json.dumps(first)  # 回调不回令牌
            assert mock.register_count == 1, mock.register_count  # 只注册一次
            again = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf}, json={"resource": "hotel"})  # 酒店另开授权
            assert again.json()["status"] == "pending", again.text  # 返回跳转地址
            assert mock.register_count == 1, mock.register_count  # 复用客户端
            hotel = _connect(client, csrf, "hotel")  # 酒店也要单独授权
            assert hotel["status"] == "connected", hotel  # 酒店已连接
            listed = client.get("/api/v1/connections")  # 查询状态
            assert listed.status_code == 200, listed.text  # 成功
            blob = listed.text  # 状态正文
            assert "access-live" not in blob and "refresh-live" not in blob  # 不含令牌
            train = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "train", "params": {"departureCityName": "南京", "arrivalCityName": "上海", "departureDate": "2026-12-20"}},
            )  # 火车搜索
            assert train.json()["status"] == "ok", train.text  # 查到列表
            assert train.json()["items"][0]["lowest_price_fen"] == 13950, train.text  # 元转分
            assert "resId" not in train.text  # 不回下单字段
            detail = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "train", "params": {
                    "departureStationName": "南京南",
                    "arrivalStationName": "上海虹桥",
                    "departureDate": "2026-12-20",
                    "trainNum": "G1",
                }},
            )  # 火车详情
            assert detail.json()["items"][0]["price_fen"] == 13950, detail.text  # 席别价
            hotel_list = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "hotel", "params": {"cityName": "南京", "checkIn": "2026-12-20", "checkOut": "2026-12-21", "adultNum": 2}},
            )  # 酒店搜索
            assert hotel_list.json()["items"][0]["total_fen"] is None, hotel_list.text  # 起价不当总价
            hotel_detail = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "hotel", "params": {"hotelId": 88, "checkIn": "2026-12-20", "checkOut": "2026-12-21"}},
            )  # 酒店详情
            assert "secret-book" not in hotel_detail.text  # 不回预订参数
            assert "bookTrain" not in mock.tool_calls and "tuniuHotelCreateOrder" not in mock.tool_calls  # 下单次数为 0
            blocked = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "bookTrain", "params": {}},
            )  # 名单外操作
            assert blocked.status_code == 403, blocked.text  # 阻断
    finally:
        _close(app)  # 释放连接


def test_discovery_and_register_faults():
    """作用：确认缺少注册地址、签发方不匹配、注册拒绝和无效注册都会失败。
    输入：无。
    输出：无。
    """
    for fault, code in (
        ("missing_register", "DISCOVERY_REGISTER"),
        ("issuer_mismatch", "DISCOVERY_ISSUER"),
        ("register_denied", "REGISTRATION_DENIED"),
        ("register_invalid", "REGISTRATION_INVALID"),
        ("register_timeout", "UPSTREAM_TIMEOUT"),
    ):
        mock = TuniuMock()  # 每个故障单独一份模拟服务
        mock.fault = fault  # 注入故障
        app = _app(True, mock)  # live 模拟
        username, password = _user(app)  # 建账号
        try:
            with TestClient(app) as client:
                csrf = _login(client, username, password)  # 登录
                started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf}, json={"resource": "train"})  # 发起
                assert started.status_code >= 400, started.text  # 失败
                assert started.json()["error"]["code"] == code, started.text  # 类别可诊断
        finally:
            _close(app)  # 释放连接


def test_state_replay_cross_user_and_deny():
    """作用：确认 state 重放、跨用户和用户拒绝都不会留下已连接。
    输入：无。
    输出：无。
    """
    mock = TuniuMock()  # 模拟途牛
    app = _app(True, mock)  # live 模拟
    user_a, pass_a = _user(app)  # 用户甲
    user_b, pass_b = _user(app)  # 用户乙
    try:
        with TestClient(app) as client:
            csrf_a = _login(client, user_a, pass_a)  # 甲登录
            started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf_a}, json={"resource": "train"})  # 甲发起
            state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]  # 甲的 state
            client.delete("/api/v1/sessions/current", headers={"X-CSRF-Token": csrf_a})  # 甲退出
            csrf_b = _login(client, user_b, pass_b)  # 乙登录
            stolen = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})  # 乙拿甲的 state
            assert stolen.status_code == 403, stolen.text  # 跨用户拒绝
            csrf_a = _login(client, user_a, pass_a)  # 甲重新登录
            started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf_a}, json={"resource": "train"})  # 再发起
            state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]  # 新 state
            denied = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "error": "access_denied"})  # 用户拒绝
            assert denied.json()["status"] == "not_connected", denied.text  # 不标已连接
            replay = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})  # 重放
            assert replay.status_code == 400, replay.text  # 一次性 state 已消费
            bad = client.get("/api/v1/oauth/tuniu/callback", params={"state": "tampered", "code": "good-code"})  # 篡改
            assert bad.status_code == 400, bad.text  # 拒绝
            mock.fault = "token_denied"  # 平台拒绝换票
            started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf_a}, json={"resource": "train"})  # 再发起
            state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]  # 新 state
            failed = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})  # 换票失败
            assert failed.status_code >= 400, failed.text  # 失败
            listed = client.get("/api/v1/connections")  # 查看状态
            assert all(item["status"] != "connected" for item in listed.json()["items"])  # 没有错误的已连接
    finally:
        _close(app)  # 释放连接


def test_vault_restart_refresh_isolation_and_disconnect():
    """作用：确认密文保存、重启恢复、刷新轮换、用户隔离和断开后不能再查。
    输入：无。
    输出：无。
    """
    mock = TuniuMock()  # 模拟途牛
    app = _app(True, mock)  # 第一次启动
    user_a, pass_a = _user(app)  # 用户甲
    user_b, pass_b = _user(app)  # 用户乙
    env_name = app.state.runtime.environment  # 重启后沿用同一环境
    try:
        with TestClient(app) as client:
            csrf_a = _login(client, user_a, pass_a)  # 甲登录
            connected = _connect(client, csrf_a, "train")  # 甲连接火车
            connection_id = connected["connection_id"]  # 连接编号
            cipher_row = None  # 后面从库里读密文
            from sqlalchemy import text  # 按行级安全读取密文
            from app.services.accounts import authenticate  # 找回甲的用户编号
            from app.services.trips import bind_user  # 打开自己的令牌行

            owner_a = authenticate(app.state.runtime.engine, user_a, pass_a)  # 甲的编号
            with app.state.runtime.engine.begin() as conn:
                bind_user(conn, owner_a, app.state.runtime.environment)  # 只能看见自己的令牌
                cipher_row = conn.execute(text("SELECT token_cipher FROM app.oauth_tokens LIMIT 1")).scalar()  # 只取密文
            assert cipher_row and "access-live" not in cipher_row  # 库里不是明文
            restored = unseal(VAULT, cipher_row)  # 正确密钥能解开
            assert restored["access_token"] == "access-live"  # 明文只在测试断言里
            try:
                unseal(Fernet.generate_key().decode(), cipher_row)  # 错误密钥
                raise AssertionError("vault should fail")  # 必须失败
            except TripError as exc:
                assert exc.code == "VAULT_CORRUPT"  # 明确报错
            client.delete("/api/v1/sessions/current", headers={"X-CSRF-Token": csrf_a})  # 甲退出
            csrf_b = _login(client, user_b, pass_b)  # 乙登录
            stolen = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf_b, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "train", "params": {"departureCityName": "南京", "arrivalCityName": "上海", "departureDate": "2026-12-20"}},
            )  # 乙未连接
            assert stolen.json()["status"] == "not_connected", stolen.text  # 不能用甲的令牌
    finally:
        _close(app)  # 模拟进程退出
    mock.rotate_refresh = True  # 下次刷新轮换 refresh_token
    app2 = create_app(env={**_env(True), "TM_ENVIRONMENT": env_name}, use_dotenv=False)  # 重启
    app2.state.runtime.tuniu_http = mock  # 继续用同一模拟服务
    app2.state.runtime.tuniu_force = True  # 打开模拟链路
    app2.state.runtime.oauth_vault_key = VAULT  # 同一保管密钥
    app2.state.runtime.tuniu_redirect = REDIRECT  # 同一回调
    try:
        with TestClient(app2) as client:
            csrf_a = _login(client, user_a, pass_a)  # 甲再登录
            looked = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf_a, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "train", "params": {"departureCityName": "南京", "arrivalCityName": "上海", "departureDate": "2026-12-20"}},
            )  # 重启后仍能查
            assert looked.json()["status"] == "ok", looked.text  # 复用已存令牌
            assert mock.register_count == 1, mock.register_count  # 没有重新注册
            from app.oauth.flow import refresh_tokens  # 直接测刷新
            from app.services.accounts import authenticate  # 找回甲的用户编号

            owner = authenticate(app2.state.runtime.engine, user_a, pass_a)  # 甲的编号
            fresh = refresh_tokens(app2.state.runtime, owner, "train")  # 刷新
            assert fresh["refresh_token"] == "refresh-rotated"  # 轮换后保存新刷新令牌
            mock.deny_refresh = True  # 下一次刷新拒绝
            try:
                refresh_tokens(app2.state.runtime, owner, "train")  # 再刷新
                raise AssertionError("refresh should fail")  # 必须失败
            except TripError as exc:
                assert exc.code == "AUTH_REQUIRED"  # 需要重新授权
            mock.deny_refresh = False  # 恢复
            gone = client.delete(f"/api/v1/connections/{connection_id}", headers={"X-CSRF-Token": csrf_a})  # 断开火车
            assert gone.json()["status"] == "revoked", gone.text  # 已撤销
            after = client.post(
                "/api/v1/lookups",
                headers={"X-CSRF-Token": csrf_a, "Idempotency-Key": uuid.uuid4().hex},
                json={"operation": "train", "params": {"departureCityName": "南京", "arrivalCityName": "上海", "departureDate": "2026-12-20"}},
            )  # 断开后再查
            assert after.json()["status"] == "not_connected", after.text  # 不能继续调用
    finally:
        _close(app2)  # 释放连接


def test_concurrent_register_reuses_one_client():
    """作用：确认并发首次连接不会注册出多份客户端。
    输入：无。
    输出：无。
    """
    mock = TuniuMock()  # 模拟途牛
    app = _app(True, mock)  # live 模拟
    username, password = _user(app)  # 建账号
    errors = []  # 线程错误

    def _one():
        """作用：用独立客户端发起一次授权。
        输入：无。
        输出：无。
        """
        try:
            with TestClient(app) as client:
                csrf = _login(client, username, password)  # 登录
                started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf}, json={"resource": "train"})  # 发起
                if started.status_code != 200:
                    errors.append(started.text)  # 记下失败
        except Exception as exc:
            errors.append(type(exc).__name__)  # 只记类型

    try:
        workers = [threading.Thread(target=_one), threading.Thread(target=_one)]  # 两路并发
        for worker in workers:
            worker.start()  # 同时出发
        for worker in workers:
            worker.join()  # 等待结束
        assert not errors, errors  # 两路都成功
        assert mock.register_count == 1, mock.register_count  # 只注册一次
    finally:
        _close(app)  # 释放连接


def test_expired_state_rejected():
    """作用：确认过期 state 不能完成回调。
    输入：无。
    输出：无。
    """
    mock = TuniuMock()  # 模拟途牛
    app = _app(True, mock)  # live 模拟
    username, password = _user(app)  # 建账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            started = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf}, json={"resource": "train"})  # 发起
            state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]  # 取出 state
            key = None  # 找到 Redis 里的待授权键
            for item in app.state.runtime.redis.scan_iter(match=f"tm:v5:{app.state.runtime.environment}:oauth:state:*"):
                key = item  # 测试环境只有这一条
            pending = json.loads(app.state.runtime.redis.get(key))  # 读出绑定
            pending["expires_at"] = "2020-01-01T00:00:00+00:00"  # 改成已过期
            app.state.runtime.redis.set(key, json.dumps(pending), ex=60)  # 写回
            expired = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})  # 过期回调
            assert expired.status_code == 400, expired.text  # 拒绝
    finally:
        _close(app)  # 释放连接
