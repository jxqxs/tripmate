"""青禾市验收样例。地名和价格都是固定夹具，不代表真实供应。"""


def qinghe_plan() -> dict:
    """作用：给出需求文档第 02 节的两人两天样例计划。
    输入：无。
    输出：含活动、费用、预算和返程锁定的计划字典。
    """
    return {
        "city": "青禾市",  # 虚构目的地
        "party_size": 2,  # 两人
        "budget_fen": 120000,  # 预算 1200 元
        "days": 2,  # 两天
        "return_arrive_by": "17:00",  # 第二天最晚到站
        "activities": [
            {
                "id": "park",  # 河岸公园
                "name": "河岸公园",
                "day": 1,
                "start": "09:30",
                "end": "11:30",
                "status": "visited",  # 已到访，后续重排必须保留
                "locked": False,
                "reservation": False,
                "cost_slot": None,
            },
            {
                "id": "old_tower",  # 旧塔
                "name": "旧塔",
                "day": 1,
                "start": "15:10",
                "end": "16:40",
                "status": "planned",  # 尚未付款，可以提案取消
                "locked": False,
                "reservation": False,
                "cost_slot": 4,
            },
            {
                "id": "return_station",  # 返程
                "name": "返程车站",
                "day": 2,
                "start": "16:00",
                "end": "17:00",
                "status": "confirmed",
                "locked": True,  # 锁定项
                "reservation": True,  # 固定交通
                "cost_slot": None,
            },
        ],
        "costs": [
            {"slot": 1, "name": "往返交通", "unit_fen": 18000, "quantity": 2, "activity_id": None},  # 每人 180 元
            {"slot": 2, "name": "住宿", "unit_fen": 32000, "quantity": 1, "activity_id": None},  # 1 间 1 晚 320 元
            {"slot": 3, "name": "餐食", "unit_fen": 26000, "quantity": 1, "activity_id": None},  # 总额 260 元
            {"slot": 4, "name": "旧塔门票", "unit_fen": 4000, "quantity": 2, "activity_id": "old_tower"},  # 每人 40 元
        ],
        "approved_extra_fen": 0,  # 未同意额外消费
    }
