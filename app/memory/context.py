"""按预算拼接本轮上下文。旧闲聊可以丢掉，用户刚确认的更正不能丢。"""
from app.memory.service import recall  # 最多召回 4 条有效记忆

# 普通回复的输入上限和各段预算，与配置中的默认分配一致
BUDGET = {
    "rules": 500,  # 权限和业务约束
    "persona": 400,  # 角色
    "profile": 300,  # 画像
    "summary": 500,  # 摘要
    "recent": 1800,  # 近 6 轮
    "memory": 600,  # 记忆
    "travel": 500,  # 旅行事实
    "evidence": 1200,  # 检索证据
    "user": 300,  # 本轮输入
}
MAX_INPUT = 6100  # 各段之和


def _clip(text: str, limit: int) -> str:
    """作用：把一段文字裁到预算以内。
    输入：text 为原文；limit 为最多字符数。
    输出：裁切后的文字。
    """
    if len(text) <= limit:
        return text  # 没有超预算就原样保留
    return text[:limit]  # 超长时先裁低优先级内容，调用方保证更正不走这里被截掉


def assemble(runtime, owner_id, query: str, recent: list[str], summary: str, correction: str = "") -> dict:
    """作用：生成本轮上下文，并保证用户更正仍在。
    输入：runtime、owner_id 为用户；query 为本轮问题；recent 为近几轮；summary 为摘要；correction 为必须保留的更正。
    输出：各段文字和总长度。
    """
    memories = recall(runtime, owner_id, query)  # 只取已确认记忆
    memory_text = "；".join(item["value"] for item in memories)  # 记忆段
    parts = {
        "rules": _clip("只使用已确认记忆和当前指令。", BUDGET["rules"]),  # 规则段
        "persona": _clip("按当前角色说话。", BUDGET["persona"]),  # 角色段
        "profile": _clip("", BUDGET["profile"]),  # 画像暂空
        "summary": _clip(summary, BUDGET["summary"]),  # 摘要可压缩
        "recent": _clip("\n".join(recent[-6:]), BUDGET["recent"]),  # 只留近 6 轮
        "memory": _clip(memory_text, BUDGET["memory"]),  # 记忆段
        "travel": _clip(correction, BUDGET["travel"]),  # 用户更正放在旅行事实段，优先保留
        "evidence": _clip("", BUDGET["evidence"]),  # 证据由检索模块另行提供
        "user": _clip(query, BUDGET["user"]),  # 本轮输入
    }
    total = sum(len(value) for value in parts.values())  # 用字符数近似 token 预算
    if correction and correction not in parts["travel"]:
        parts["travel"] = correction  # 更正被裁掉时重新放回
        total = sum(len(value) for value in parts.values())  # 重算长度
    return {"parts": parts, "total": total, "limit": MAX_INPUT, "memory_count": len(memories)}  # 调用方可检查没有超限
