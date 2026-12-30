"""途牛联调页。现有 mock 前端没有登录入口，所以由后端在同一 HTTPS 源上提供。"""
from fastapi import APIRouter  # 注册页面路由
from fastapi.responses import HTMLResponse  # 返回给人看的页面

router = APIRouter()  # 页面不走 /api/v1 前缀


@router.get("/oauth/tuniu", response_class=HTMLResponse)
def tuniu_connect_page():
    """作用：给出与回调同一源的登录和授权页。
    输入：无。
    输出：HTML。页面脚本只调用本站接口，不保存令牌。
    """
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>TripMate 途牛连接</title>
  <style>
    body { font-family: sans-serif; max-width: 40rem; margin: 2rem auto; line-height: 1.5; }
    label { display: block; margin-top: 0.8rem; }
    input { width: 100%; padding: 0.4rem; }
    button { margin: 0.6rem 0.4rem 0 0; padding: 0.4rem 0.8rem; }
    pre { background: #f4f4f4; padding: 0.8rem; white-space: pre-wrap; }
  </style>
</head>
<body>
  <h1>TripMate 途牛连接</h1>
  <p>请在当前这个 HTTPS 地址登录。不要先在 localhost 登录再跳到这里，否则会话 Cookie 对不上。</p>
  <label>TripMate 用户名 <input id="username" autocomplete="username"></label>
  <label>TripMate 口令 <input id="password" type="password" autocomplete="current-password"></label>
  <button id="login" type="button">登录 TripMate</button>
  <button id="train" type="button">授权火车查询</button>
  <button id="hotel" type="button">授权酒店查询</button>
  <button id="status" type="button">查看连接</button>
  <pre id="out">尚未登录</pre>
  <script>
    let csrf = sessionStorage.getItem("tm_csrf") || "";
    const out = document.getElementById("out");
    function show(value) { out.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2); }
    async function api(path, options) {
      const headers = Object.assign({"Accept": "application/json"}, options && options.headers || {});
      if (csrf) headers["X-CSRF-Token"] = csrf;
      const response = await fetch(path, Object.assign({credentials: "same-origin"}, options || {}, {headers}));
      const text = await response.text();
      let body = text;
      try { body = JSON.parse(text); } catch (err) {}
      return {ok: response.ok, status: response.status, body};
    }
    async function restore() {
      if (!csrf) {
        show("请先登录 TripMate");
        return;
      }
      const result = await api("/api/v1/connections", {method: "GET"});
      if (result.ok) {
        show({status: "signed_in", connections: result.body});
      } else {
        sessionStorage.removeItem("tm_csrf");
        csrf = "";
        show("会话已过期，请重新登录");
      }
    }
    document.getElementById("login").onclick = async () => {
      const result = await api("/api/v1/sessions", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          username: document.getElementById("username").value,
          password: document.getElementById("password").value
        })
      });
      if (result.ok && result.body && result.body.csrf_token) {
        csrf = result.body.csrf_token;
        sessionStorage.setItem("tm_csrf", csrf);
        show({status: "signed_in"});
      } else {
        show(result.body);
      }
    };
    async function start(resource) {
      if (!csrf) {
        show("请先登录 TripMate");
        return;
      }
      const result = await api("/api/v1/oauth/tuniu/start", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({resource})
      });
      if (result.ok && result.body && result.body.authorization_url) {
        show({status: "pending", resource: result.body.resource, next: "即将跳转途牛授权页"});
        window.location.assign(result.body.authorization_url);
        return;
      }
      show(result.body);
    }
    document.getElementById("train").onclick = () => start("train");
    document.getElementById("hotel").onclick = () => start("hotel");
    document.getElementById("status").onclick = async () => {
      const result = await api("/api/v1/connections", {method: "GET"});
      show(result.body);
    };
    restore();
  </script>
</body>
</html>
"""  # 页面不含密钥和令牌
    return HTMLResponse(html)  # 同源页面才能带上会话 Cookie
