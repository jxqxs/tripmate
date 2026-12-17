"""本地追踪只保留白名单字段。fixture 不创建 LangSmith 客户端。"""
import json  # 每条追踪是一行 JSON
import os  # 写临时文件后收紧权限
import threading  # 同一进程里两次对话同时写文件时要串行
import uuid  # live 导出时给每条远端记录一个编号
from datetime import datetime, timedelta, timezone  # 用 UTC 判断是否超过保留期
from pathlib import Path  # 追踪文件路径

_locks: dict[str, threading.Lock] = {}  # 每个文件一把锁。不同测试目录互不阻塞

# 允许出现在追踪里的字段。用户原话、密钥、坐标都不在其中
ALLOW = frozenset({
    "request_id", "module", "agent", "skill", "operation", "profile", "prompt_version",
    "ls_provider", "ls_model_name", "status", "error_code", "cache_hit", "retrieval_count",
    "duration_ms", "ttft_ms", "fallback_level", "transport", "server_alias",
    "protocol_revision", "schema_digest", "attempt_no",
})


def project(event: dict) -> dict:
    """作用：按白名单裁掉追踪里不能外送的字段。
    输入：event 为一条追踪字典。
    输出：只保留白名单字段的新字典。
    """
    return {key: event[key] for key in event if key in ALLOW}  # 只保留两边都有的字段


def append_local(path: Path, events: list[dict], sensitive: list[str], retention_days: int) -> None:
    """作用：把追踪追加到本地文件，并丢掉过期行。正文含哨兵时拒绝写入。
    输入：path 为文件路径；events 为待写记录；sensitive 为不能出现的字符串；retention_days 为保留天数。
    输出：无。失败时抛出 RuntimeError。
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)  # 目录只有当前用户可进
    blob = "\n".join(json.dumps(event, ensure_ascii=False) for event in events)  # 先序列化，再检查会不会泄露
    for item in sensitive:
        if item and item in blob:
            raise RuntimeError("sentinel")  # 用户原话或坐标出现在追踪正文里，整批不写
    if "sk-" in blob:
        raise RuntimeError("sentinel")  # 任何看起来像密钥前缀的内容都不落盘
    lock = _locks.setdefault(str(path), threading.Lock())  # 同一路径共用一把锁
    with lock:
        _write(path, events, retention_days)  # 读旧文件、过滤、写回都在锁里


def _write(path: Path, events: list[dict], retention_days: int) -> None:
    """作用：在锁内重写追踪文件，先写临时文件再替换。
    输入：path 为目标文件；events 为新记录；retention_days 为保留天数。
    输出：无。文件以 0600 权限替换完成。
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)  # 早于这个时刻的行删掉
    kept: list[str] = []  # 仍在保留期内的旧行
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue  # 空行没有记录，直接跳过
            try:
                item = json.loads(line)  # 坏行不保留，避免一次损坏拖住整个文件
                stamp = datetime.fromisoformat(item["recorded_at"])  # 用写入时的 UTC 时间
            except (json.JSONDecodeError, KeyError, ValueError):
                continue  # 没有时间戳或不是 JSON 的行不再留
            if stamp >= cutoff:
                kept.append(line)  # 还没过期，原样保留
    kept.extend(json.dumps(event, ensure_ascii=False) for event in events)  # 新事件接在末尾
    temporary = path.with_suffix(".tmp")  # 和目标文件同目录，替换才是原子的
    temporary.write_text("\n".join(kept) + "\n", encoding="utf-8")  # 每条记录一行，文件以换行结束
    os.chmod(temporary, 0o600)  # 只有当前用户能读这批追踪
    temporary.replace(path)  # 替换成功后读者只会看到完整文件


def export_langsmith(events: list[dict]) -> str | None:
    """作用：把追踪送到远端，输入和输出固定为空，子记录挂在根记录下。
    输入：events 为同一请求的根记录和可选子记录。
    输出：最后一条远端编号；没有事件时为空。
    """
    os.environ["LANGSMITH_HIDE_INPUTS"] = "true"  # 进程级再挡一次，避免 SDK 默认把输入传上去
    os.environ["LANGSMITH_HIDE_OUTPUTS"] = "true"  # 输出同样隐藏
    from langsmith import Client  # 放在函数里。fixture 不调用这个函数，也就不会创建客户端

    client = Client()  # 密钥从环境变量读取，不作为参数出现在业务代码里
    root_id = None  # 第一条是根。后面的记录挂到它下面
    last = None  # 返回最后一条的编号，测试用它作为追踪号
    now = datetime.now(timezone.utc)  # 开始和结束用同一时刻。这里不做流式计时
    for event in events:
        run_id = uuid.uuid4()  # 远端记录自己的编号
        metadata = {key: event[key] for key in ALLOW if key in event and event[key] is not None}  # 空值不送，减少无意义字段
        client.create_run(
            name=str(event.get("operation") or "route"),  # 没有操作名时记成路由
            inputs={},  # 不上传提示词或用户原话
            run_type="llm" if event.get("attempt_no") else "chain",  # 尝试号 0 是链，其余是模型调用
            project_name="tripmate-v5-dev",  # 开发和正式项目分开。这里固定开发项目
            id=run_id,  # 使用上面生成的编号，方便失败时知道是哪一条
            parent_run_id=root_id,  # 第一条没有父级；后面的都挂在第一条下
            start_time=now,  # 远端需要起止时间
            end_time=now,  # 非流式调用不拆首字时间
            hide_inputs=True,  # SDK 参数再隐藏一次输入
            hide_outputs=True,  # SDK 参数再隐藏一次输出
            extra={"metadata": metadata},  # 只放白名单元数据
        )
        if root_id is None:
            root_id = run_id  # 第一条成为后面所有记录的父级
        last = run_id  # 记住最后一条，函数结束时返回它
    return None if last is None else str(last)  # 没有事件时没有追踪号
