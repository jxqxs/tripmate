"""Companion 内部的 Explorer Skill。没有独立推理循环。"""
from app.agents.companion.skills.explorer.suggest import suggest  # 先过滤再排序

__all__ = ["suggest"]
