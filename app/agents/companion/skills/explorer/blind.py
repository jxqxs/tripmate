"""旅行盲盒。主题由 Explorer 提供，路线由 Planner 校验。不写正式计划。"""
from copy import deepcopy  # 候选计划不改原样例

from app.agents.planner.sample import qinghe_plan  # 没有行程时用夹具核对窗口
from app.agents.planner.validator import validate_plan  # 只读校验

# 内部完整路线。揭晓前对外隐藏地点名。
ROUTE = {
    "theme": "qinghe_lanes",
    "minutes": 40,
    "extra_cost_fen": 0,
    "intensity": "light",
    "return_condition": "16:00 前回车站",
    "stops": [
        {"id": "lane_east", "name": "东巷口", "minutes": 15},
        {"id": "river_bridge", "name": "河岸小桥", "minutes": 15},
    ],
}


def hidden_route() -> dict:
    """作用：返回对外展示的盲盒摘要，不含地点名。
    输入：无。
    输出：时长、费用、强度和返程条件。
    """
    return {
        "theme": ROUTE["theme"],
        "minutes": ROUTE["minutes"],
        "extra_cost_fen": ROUTE["extra_cost_fen"],
        "intensity": ROUTE["intensity"],
        "return_condition": ROUTE["return_condition"],
        "revealed": False,
        "stops": [{"id": item["id"], "name": None, "minutes": item["minutes"]} for item in ROUTE["stops"]],
    }  # 展示层隐藏目的地


def revealed_route() -> dict:
    """作用：一键揭晓后的内部路线。
    输入：无。
    输出：与 ROUTE 一致的公开字典。
    """
    payload = hidden_route()  # 先用同一结构
    payload["revealed"] = True  # 已揭晓
    payload["stops"] = [dict(item) for item in ROUTE["stops"]]  # 补上地点名
    return payload  # 与内部一致


def feasible(context: dict) -> dict:
    """作用：用规划校验器判断这条盲盒路线能不能走。
    输入：context 含剩余时间和回站路程。
    输出：feasible 为是否可执行，reasons 为原因码。不写版本。
    """
    remaining_s = context.get("remaining_to_return_s")  # 距最晚到站
    if remaining_s is None and context.get("remaining_min") is not None:
        remaining_s = int(context["remaining_min"]) * 60  # 只有空闲分钟时也折成秒
    travel_s = context.get("return_travel_s")  # 回站路程，未知则不能承诺
    if remaining_s is None or travel_s is None:
        return {"feasible": False, "reasons": ["RETURN_UNVERIFIED"], "plan_writes": 0}  # 无法核实则只给原地观察
    extra = int(context.get("extra_cost_fen") or ROUTE["extra_cost_fen"])  # 路线额外消费
    base = qinghe_plan()  # 夹具计划，含锁定返程
    candidate = deepcopy(base)  # 不改原对象
    last = ROUTE["stops"][-1]  # 最后一站
    candidate["activities"] = list(candidate["activities"]) + [
        {
            "id": last["id"],
            "name": last["name"],
            "day": 2,
            "start": "15:00",
            "end": "15:40",
            "status": "planned",
            "locked": False,
            "reservation": False,
            "cost_slot": None,
        }
    ]  # 把最后一站接到返程前
    evidence = {
        "remaining_to_return_s": int(remaining_s),
        "return_travel_s": int(travel_s),
        "last_activity_s": int(ROUTE["minutes"]) * 60,
        "extra_cost_fen": extra,
        "buffer_s": int(context.get("buffer_s") or 900),
    }  # 交给窗口和费用校验
    result = validate_plan(base, candidate, evidence=evidence)  # 只读
    return {
        "feasible": result["status"] == "feasible",
        "reasons": result.get("reasons") or [],
        "plan_writes": 0,
        "status": result["status"],
    }  # Explorer 不提交版本
