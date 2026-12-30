"""MCP 工具放行。只允许审批清单里的只读动作。"""
AMAP_OPS = {"weather", "poi", "nearby", "detail", "walking", "driving", "transit", "bicycling"}  # 高德只读查询与路线方式
TRAIN_TOOLS = {"searchLowestPriceTrain", "queryTrainDetail"}  # 途牛火车只读工具
HOTEL_TOOLS = {"tuniuHotelSearch", "tuniuHotelDetail"}  # 途牛酒店只读工具
RULE_TOOLS = {"check_visit_window", "summarize_trip_cost"}  # 自研规则
BOOKING_MARKS = ("order", "book", "pay", "ticket_create")  # 下单类名字一律拦住
APPROVED_SCHEMAS = {
    "weather": {"required": ["city", "date"]},
    "poi": {"required": ["keywords"]},
    "nearby": {"required": ["place_ref"]},
    "detail": {"required": ["id"]},
    "walking": {"required": ["origin_ref", "destination_ref"]},
    "driving": {"required": ["origin_ref", "destination_ref"]},
    "transit": {"required": ["origin_ref", "destination_ref"]},
    "bicycling": {"required": ["origin_ref", "destination_ref"]},
    "searchLowestPriceTrain": {"required": ["departureCityName", "arrivalCityName", "departureDate"]},
    "queryTrainDetail": {"required": ["trainNum", "departureDate"]},
    "tuniuHotelSearch": {"required": ["cityName", "checkIn", "checkOut"]},
    "tuniuHotelDetail": {"required": ["hotelId", "checkIn", "checkOut"]},
    "check_visit_window": {"required": ["remaining_s", "activity_s"]},
    "summarize_trip_cost": {"required": ["budget_fen", "items"]},
}  # 指定服务的已审结构。多出必填项视为参数漂移


def review_tools(discovered: list[str], approved: set[str], schemas: dict | None = None) -> dict:
    """作用：把实时发现的工具和审批清单求交，并标出被阻断的项。
    输入：discovered 为发现到的工具名；approved 为允许的名字；schemas 可带远端结构。
    输出：放行名单、阻断名单和因同名或结构变化而暂停的项。
    """
    allowed = []  # 既发现又审批过、结构一致的工具
    blocked = []  # 新增、下单、同名重复或结构漂移
    paused = []  # 受影响操作暂停，不能继续调用
    seen = set()  # 同一名字只批准一次，跨服务同名视为未审
    schemas = schemas or {}
    for name in discovered:
        lowered = name.lower()  # 用小写判断下单字样
        if any(mark in lowered for mark in BOOKING_MARKS) or name not in approved:
            blocked.append(name)  # 名单外操作不能自动放行
            continue
        if name in seen:
            blocked.append(name)  # 同名第二份不自动放行
            paused.append(name)
            continue
        seen.add(name)
        incoming = schemas.get(name)
        expected = APPROVED_SCHEMAS.get(name)
        if incoming and expected:
            got = set(incoming.get("required") or [])
            want = set(expected.get("required") or [])
            if got != want:
                blocked.append(name)  # 必填项变化视为参数漂移
                paused.append(name)
                continue
        allowed.append(name)  # 审批过的只读工具
    return {"allowed": allowed, "blocked": blocked, "paused": paused}  # 受影响项单独停用


def halt_pagination(cursors: list[str]) -> dict:
    """作用：遇到重复翻页游标时停止，不再请求下一页。
    输入：cursors 为本次看到的游标序列。
    输出：正常完成或因重复游标停止。
    """
    seen = set()  # 已经出现过的游标
    pages = []  # 正常页
    for cursor in cursors:
        if cursor in seen:
            return {"status": "stopped", "reason": "DUPLICATE_CURSOR", "pages": pages}  # 异常翻页立刻停
        seen.add(cursor)
        pages.append(cursor)
    return {"status": "ok", "reason": None, "pages": pages}  # 游标都是新的


TOOL_OPERATIONS = {
    "weather": "weather",
    "poi": "poi",
    "nearby": "nearby",
    "detail": "detail",
    "walking": "walking",
    "driving": "driving",
    "transit": "transit",
    "bicycling": "bicycling",
    "searchLowestPriceTrain": "train",
    "queryTrainDetail": "train",
    "tuniuHotelSearch": "hotel",
    "tuniuHotelDetail": "hotel",
}  # 远端工具名对应的应用层操作。暂停时按操作停


def paused_operations(paused_tools: list[str] | None) -> set[str]:
    """作用：把被暂停的工具名收成应用层操作。
    输入：paused_tools 为复核结果里的暂停名单。
    输出：应停止的操作名集合。
    """
    ops = set()
    for name in paused_tools or []:
        ops.add(TOOL_OPERATIONS.get(name, name))
    return ops


def operation_allowed(operation: str) -> bool:
    """作用：判断应用层操作名是否在七类查询之内。
    输入：operation 为请求里的操作名。
    输出：允许为 True。
    """
    return operation in AMAP_OPS | {"train", "hotel"}  # 下单和任意工具名都拒绝
