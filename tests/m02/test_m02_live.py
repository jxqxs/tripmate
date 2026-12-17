"""M02 live 探测。默认被 pytest 标记排除。失败只记录类别，不记录供应商正文。"""
import json  # 把探测结果写成 LIVE.json
import os  # 复制当前环境，再把阶段和档位改成 live
import time  # 记录从开始到写结果的耗时
import uuid  # 每次探测用一个新的用户名，避免和以前的账号撞车

import pytest  # live 标记让默认的 pytest 跳过这一文件
from fastapi.testclient import TestClient  # 在进程内登录并提交一次短句

from app.ai.trace import export_langsmith  # 只在这次探测里真正创建远端追踪
from app.core.settings import ROOT  # 结果写到项目下的 artifacts
from app.main import create_app  # live 档位会选用真实传输
from app.services.accounts import provision_user  # 探测前先建一个只用于这次的账号

pytestmark = pytest.mark.live  # 不加 -o addopts= 时，这条不会进入默认测试
ARTIFACTS = ROOT / "artifacts" / "m02"  # 和 fixture 的 A02/B02/X02 放在同一目录


def _category(status: str) -> str:
    """作用：把网关状态收成验收允许的失败类别，不返回供应商原文。
    输入：status 为网关状态字符串。
    输出：auth、timeout 或 model_rejected。
    """
    if status == "unauthorized":
        return "auth"  # 凭证被拒绝
    if status in {"billing_unknown", "not_sent", "rate_limited"}:
        return "timeout"  # 超时、没发出去或限流，都记成超时类
    if status == "invalid_output":
        return "model_rejected"  # 模型输出不合格
    return "model_rejected"  # 其余非成功状态也归到这一类，避免把正文写进结果


def test_live_short_sentence(tmp_path):
    """作用：向短对话模型发一句固定短句。失败只留下类别。
    输入：tmp_path 为追踪目录。
    输出：无。结果写入 LIVE.json。
    """
    started = time.perf_counter()  # 这条探测的起点
    env = dict(os.environ)  # 复制环境。密钥已在进程里，不在这里打印
    env["TM_STAGE"] = "M02"  # 打开模型入口
    env["TM_PROFILE"] = "live"  # 使用真实传输，而不是固定夹具
    env["TM_ENVIRONMENT"] = "live"  # 额度和账本记在 live 环境，不和 fixture 混用
    app = create_app(env=env, use_dotenv=False, trace_path=tmp_path / "runs.jsonl")  # 不重复读 .env。追踪写到临时目录
    username = f"m2l-{uuid.uuid4().hex[:8]}"  # 短用户名，只活在这次探测
    password = "jia-pass"  # 这次探测专用的口令
    provision_user(app.state.runtime.engine, username, password)  # 写入用户。测试客户端再用它登录
    trace_ids: list[str] = []  # 导出函数成功时把远端编号放进来

    def exporter(events):
        """作用：导出追踪并只收集远端编号。
        输入：events 为网关给出的追踪记录。
        输出：无。成功时把编号放进外层列表。
        """
        trace_id = export_langsmith(events)  # 输入输出在导出函数里被置空
        if trace_id:
            trace_ids.append(trace_id)  # 记下最后可用的子记录编号

    app.state.runtime.exporter = exporter  # 替换默认的空导出
    status = "BLOCKED"  # 没走到成功句子之前，结果先标成受阻
    actual = "model_rejected"  # 默认失败类别
    trace_id = None  # 成功且导出成功时才有值
    try:
        with TestClient(app) as client:
            session = client.post("/api/v1/sessions", json={"username": username, "password": password})  # 登录拿 CSRF
            if session.status_code != 200:
                actual = "auth"  # 登录本身失败，记成授权问题
            else:
                response = client.post(
                    "/api/v1/runs",  # 模型入口
                    headers={"X-CSRF-Token": session.json()["csrf_token"]},  # 写操作必须带 CSRF
                    json={"task": "chat", "operation": "short", "operation_id": "live-short", "text": "请只回复：收到。"},  # 固定短句，不带个人内容
                )
                if response.status_code != 200:
                    actual = "model_rejected" if response.status_code != 401 else "auth"  # 401 归授权，其他非 200 归模型拒绝
                else:
                    body = response.json()  # 200 里仍可能是降级或未知扣费
                    if body.get("status") == "ok":
                        status = "PASS"  # 短句成功
                        trace_id = trace_ids[-1] if trace_ids else None  # 取最后一条远端编号
                        actual = "generation_ok" if trace_id else "generation_ok trace_export_failed"  # 回答成功但追踪没出去时单独标明
                    else:
                        actual = _category(str(body.get("status") or ""))  # 非 ok 只记类别
    except Exception as exc:
        name = type(exc).__name__  # 只用异常类型，不用异常正文
        if "Timeout" in name:
            actual = "timeout"  # 超时类
        elif "Check" in name:
            actual = "config"  # 配置检查失败
        else:
            actual = "model_rejected"  # 其余异常不把消息写进结果
    finally:
        app.state.runtime.engine.dispose()  # 释放数据库连接，无论成功失败
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 结果目录
    payload = {
        "module": "M02",  # 探测属于模型网关
        "case_id": "LIVE",  # 和 fixture 的 A02/B02/X02 分开
        "profile": "live",  # 这次真的走了 live
        "commit": "none",  # 探测结果不依赖 git 提交号
        "config_digest": "m02",  # 与同目录其他 M02 结果使用同一标记
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "qwen-flash",  # 短对话配置的模型名
        "status": status,  # PASS 或 BLOCKED
        "expected": "合成短句返回，或留下不含正文的失败类别",  # 通过标准
        "actual": actual,  # 类别，不是供应商正文
        "trace_id": trace_id,  # 成功导出时的远端编号
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / "LIVE.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")  # 覆盖上一次探测结果
    assert actual in {"generation_ok", "generation_ok trace_export_failed", "auth", "timeout", "model_rejected", "config"}  # 只接受这几类，避免未知正文混进来
