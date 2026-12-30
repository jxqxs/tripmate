"""M00：A00 默认自检与健康检查，B00 非法配置不能启动，X00 缺变量只报名称。"""
import hashlib  # 用配置文件字节算摘要，确认自检没有改写 ini
import json  # 验收结果写成 JSON 文件
import os  # 子进程环境从当前环境复制，再去掉阶段覆盖
import socket  # 把建连函数换成会失败的替身，确认 fixture 根本不调用它
import subprocess  # 用独立进程跑命令行自检，避免和当前进程的环境混在一起
import sys  # 子进程使用跑测试的同一个解释器
import time  # 记录每条验收从开始到写结果的耗时

import pytest  # 用它断言会抛出指定异常
from fastapi.testclient import TestClient  # 在进程内访问健康检查，不另起端口

from app.core.ini_check import CheckError, check  # 直接调用配置检查，以及它拒绝时抛出的类别错误
from app.core.net import BoundaryError, external_requests, transmit  # 外网边界和已经放行的请求次数
from app.core.settings import ROOT, load_settings  # 项目根，以及启动时会再跑一遍的配置加载
from app.main import create_app  # 按给定环境创建应用。这里不读 .env

CONFIG = ROOT / "document" / "config.ini"  # 正式配置。默认阶段必须仍是 M00
ARTIFACTS = ROOT / "var" / "test-artifacts" / "m00"  # 三条验收的结果目录
PYTHON = sys.executable  # 和当前测试相同的 Python，保证能导入 app


def _digest() -> str:
    """作用：计算正式配置文件的摘要，用来确认自检没有改写它。
    输入：无。读取 document/config.ini。
    输出：SHA-256 十六进制字符串。
    """
    return hashlib.sha256(CONFIG.read_bytes()).hexdigest()  # 按原始字节计算，不经过文本换行转换


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float, profile: str = "fixture") -> None:
    """作用：把一条 M00 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果字段；started 为起始时刻；profile 默认为 fixture。
    输出：无。写入 var/test-artifacts/m00。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 目录不存在就创建。已有则保留别的用例结果
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)  # 记录当时的提交号。失败时下面改记 none
    payload = {
        "module": "M00",  # 这一模块的验收
        "case_id": case_id,  # A00、A00-net、B00 或 X00
        "profile": profile,  # 默认 fixture。缺变量那条标明它是按 live 检查的
        "commit": commit.stdout.strip() or "none",  # 没有 git 提交号时写 none
        "config_digest": _digest(),  # 配置摘要，用来对照有没有改过 ini
        "fixture_version": "tm-5.0.0",  # 固定夹具版本
        "prompt_version": "tm-5.0.0",  # 与配置里的提示词版本一致
        "model": "none",  # M00 不调用模型
        "status": status,  # 走到写文件时是 PASS
        "expected": expected,  # 文档里的通过标准
        "actual": actual,  # 这次实际看到的结果摘要
        "trace_id": None,  # M00 没有模型追踪号
        "elapsed_ms": int((time.perf_counter() - started) * 1000),  # 从用例开始到写结果的毫秒数
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")  # 中文不转义


def _clean_env() -> dict[str, str]:
    """作用：复制环境并去掉阶段覆盖，让自检走 ini 的默认 M00。
    输入：无。
    输出：环境变量字典。
    """
    env = dict(os.environ)  # 复制一份，避免改到测试进程自己的环境
    for key in ("TM_STAGE", "TM_PROFILE"):
        env.pop(key, None)  # 没有这两项时静默跳过。默认阶段仍由 ini 决定
    return env  # 交给 create_app 或子进程


def test_a00_config_and_health():
    """作用：确认默认配置是 M00 fixture，健康检查成功且不泄露连接串。
    输入：无。
    输出：无。通过后写入 A00 结果。
    """
    started = time.perf_counter()  # 这条验收的起点
    stage, profile, art = check(str(CONFIG), _clean_env())  # 不带覆盖地检查正式 ini
    assert (stage, profile, art) == ("M00", "fixture", "fixture")  # 阶段、档位和生图都停在夹具
    before = external_requests  # 记下已经放行过的外网次数，后面确认健康检查没有增加
    with TestClient(create_app(env=_clean_env(), use_dotenv=False)) as client:  # 不读 .env，避免把密钥带进这次检查
        live = client.get("/health/live")  # 进程活着即可，不查数据库
        ready = client.get("/health/ready")  # M00 还不应要求数据库就绪
        page = client.get("/health")  # 给人看的健康页
    assert live.status_code == 200  # 存活检查成功
    assert live.json()["external_requests"] == before  # 健康检查没有放行任何外网请求
    assert ready.status_code == 200  # M00 的就绪是延后到 M01，所以这里仍是 200
    assert ready.json()["stage"] == "M00"  # 响应里的阶段与 ini 一致
    body = live.text + ready.text + page.text  # 三份响应拼在一起查泄露
    assert "postgresql://" not in body and "sk-" not in body  # 不出现连接串，也不出现密钥前缀
    script = subprocess.run(
        [PYTHON, str(ROOT / "app" / "core" / "ini_check.py"), str(CONFIG)],  # 用验证包里的命令行再查一次同一份 ini
        cwd=ROOT,  # 在项目根运行，相对路径才能找到配置
        env=_clean_env(),  # 不带 TM_STAGE，结果必须是默认 M00
        capture_output=True,  # 断言看标准输出，不把过程打到测试日志
        text=True,  # 输出按文本比较
    )
    assert script.returncode == 0  # 命令行自检成功
    assert "CONFIG_OK M00 fixture art=fixture" in script.stdout  # 固定的成功句子
    _verdict("A00", "PASS", "CONFIG_OK M00 fixture; /health/live 200; external 0", "live 200", started)  # 写入 A00 结果


def test_a00_fixture_blocks_network(monkeypatch):
    """作用：确认 fixture 和未知主机在建连前被拒绝，且不增加计数。
    输入：monkeypatch 用来替换套接字建连。
    输出：无。通过后写入 A00-net 结果。
    """
    started = time.perf_counter()  # 这条验收的起点

    def blocked(*_args, **_kwargs):
        """作用：一旦真的去建连就让用例失败。
        输入：任意参数，均忽略。
        输出：无。总会抛出 AssertionError。
        """
        raise AssertionError("socket")  # 如果边界没有挡住，测试会在这里失败，而不是真的连出去

    monkeypatch.setattr(socket, "create_connection", blocked)  # 替换建连。本用例不应走到它
    with pytest.raises(BoundaryError, match="offline boundary"):
        transmit("https://maas.qianwenaiapi.com/compatible-mode/v1/chat/completions", "fixture")  # 即使主机允许，fixture 也不发送
    with pytest.raises(BoundaryError, match="^host$"):
        transmit("https://evil.example/v1", "live")  # 未知主机在计数之前被拒绝
    assert external_requests == 0  # 两次拒绝都没有放行
    _verdict("A00-net", "PASS", "fixture 不连外网，未授权主机被拒绝", "offline boundary / host", started)  # 写入网络边界结果


def test_b00_rejects_bad_config(tmp_path):
    """作用：确认三种非法配置都不能启动，且错误只含类别。
    输入：tmp_path 为临时目录。
    输出：无。通过后写入 B00 结果。
    """
    started = time.perf_counter()  # 这条验收的起点
    cases = {
        "stage/profile": ("stage = M00", "stage = M99"),  # 未知阶段
        "embedding dimension": ("vector_dim = 1024", "vector_dim = 768"),  # 向量维数必须是 1024
        "app.local_model": ("local_model = false", "local_model = true"),  # 不允许改成本地模型
    }
    source = CONFIG.read_text(encoding="utf-8")  # 以正式 ini 为底，只替换其中一行
    for index, (category, (old, new)) in enumerate(cases.items()):
        path = tmp_path / f"bad-{index}.ini"  # 每一种非法配置单独一个临时文件
        path.write_text(source.replace(old, new, 1), encoding="utf-8")  # 只替换第一次出现，避免误改注释里的相同字样
        with pytest.raises(CheckError) as caught:
            load_settings(path, _clean_env(), use_dotenv=False)  # 启动加载必须拒绝
        message = str(caught.value)  # 抛出的应是类别名
        assert message == category  # 错误文本等于这一类的名字
        assert "768" not in message and "M99" not in message and "true" not in message  # 非法值本身不出现在错误里
    _verdict("B00", "PASS", "M99、768、local_model 均启动失败且只报类别", "stage/profile, embedding dimension, app.local_model", started)


def test_x00_missing_live_env_names_only():
    """作用：确认 live 缺变量时只输出名称，随后默认自检仍能恢复。
    输入：无。
    输出：无。通过后写入 X00 结果。
    """
    started = time.perf_counter()  # 这条验收的起点
    before = _digest()  # 先记下配置摘要
    env = _clean_env()  # 从干净环境出发
    env["TM_STAGE"] = "M02"  # 用环境变量把阶段抬到需要密钥的一档
    env["TM_PROFILE"] = "live"  # live 才会检查这些变量是否存在
    for name in ("TM_SESSION_SECRET", "DATABASE_URL", "REDIS_URL", "DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL", "LANGSMITH_API_KEY"):
        env.pop(name, None)  # 从子进程环境里拿掉。当前测试进程的环境不动
    proc = subprocess.run(
        [PYTHON, "-m", "app.core.check", str(CONFIG)],  # 独立进程跑自检
        cwd=ROOT,
        env=env,  # 这个进程看不到那六个变量
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0  # 缺变量必须失败
    output = proc.stderr  # 名称写在标准错误
    for name in ("TM_SESSION_SECRET", "DATABASE_URL", "REDIS_URL", "DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL", "LANGSMITH_API_KEY"):
        assert name in output  # 每个缺失名称都要出现，方便补齐
    assert "postgresql://" not in output and "sk-" not in output  # 不能把连接串或密钥前缀打出来
    restored = subprocess.run(
        [PYTHON, "-m", "app.core.check", str(CONFIG)],  # 再跑一次，这次不覆盖阶段
        cwd=ROOT,
        env=_clean_env(),  # 回到 ini 的默认 M00
        capture_output=True,
        text=True,
    )
    assert restored.returncode == 0  # 默认自检恢复成功
    assert "CONFIG_OK M00 fixture art=fixture" in restored.stdout  # 成功句子与 A00 相同
    assert _digest() == before  # 整个过程没有改写配置文件
    _verdict("X00", "PASS", "缺变量非零退出且只含名称，随后默认自检恢复", output.strip(), started, profile="live")  # 这条按 live 档位记录
