"""统一 Agent 工具注册中心：用 Pydantic 定义模型可见的工具参数并生成 JSON Schema。

模型只能输出结构化参数；参数进入服务端后先经过 Pydantic 校验，再补充上下文、
绑定候选、校验权限和业务约束，最后调用与规则入口共用的业务服务。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


TaskName = Literal["train_search", "hotel_search", "nearby_search"]


class GetTripContextArgs(ToolArgs):
    include_candidates: bool = True


class GetItineraryArgs(ToolArgs):
    include_draft: bool = True


class SearchTrainsArgs(ToolArgs):
    origin: str = Field(default="", max_length=20, description="出发城市；不填则尝试从上下文补充")
    destination: str = Field(default="", max_length=20, description="到达城市；草案或行程已有目的地时可留空")
    date: str = Field(default="", max_length=20, description="出发日期 YYYY-MM-DD；可留空使用行程日期")


class SearchHotelsArgs(ToolArgs):
    city: str = Field(default="", max_length=20, description="城市；可留空使用行程/草案目的地")
    check_in: str = Field(default="", max_length=20, description="入住日期 YYYY-MM-DD")
    check_out: str = Field(default="", max_length=20, description="退房日期 YYYY-MM-DD")
    nights: int | None = Field(default=None, ge=1, le=30, description="住几晚；未给退房日期时用")
    keyword: str = Field(default="", max_length=30, description="酒店关键词，可留空")


class SearchNearbyArgs(ToolArgs):
    center: str = Field(default="", max_length=30, description="中心地点名称，如西湖；缺失时服务端会先追问")
    radius_m: int | None = Field(default=None, ge=100, le=50000, description="搜索半径（米）；缺失时服务端会先追问")
    category: str = Field(default="", max_length=20, description="类别，如美食、景点、咖啡")
    city: str = Field(default="", max_length=20, description="城市；可留空使用行程/草案目的地")
    interests: list[str] = Field(default_factory=list, max_length=6, description="兴趣标签")
    day: int | None = Field(default=None, ge=1, le=30, description="安排到第几天")
    replace_activity: str = Field(default="", max_length=80, description="若用户想把某个现有行程活动换一个地方，填写该活动名称或ID；推荐结果将标记为替换这个活动")


class GetWeatherArgs(ToolArgs):
    city: str = Field(default="", max_length=20)
    date: str = Field(default="", max_length=20)


class SearchPlacesArgs(ToolArgs):
    city: str = Field(default="", max_length=20)
    keywords: str = Field(default="景点", max_length=30)


RouteMode = Literal["walk", "drive", "transit", "bike"]


class GetRouteArgs(ToolArgs):
    origin_ref: str = Field(default="", max_length=80)
    destination_ref: str = Field(default="", max_length=80)
    walking: bool = True
    mode: RouteMode = Field(default="walk", description="出行方式：walk 步行、drive 驾车/打车、transit 公交/地铁、bike 骑行")


class GetDistanceArgs(ToolArgs):
    origin: str = Field(default="", max_length=40, description="起点地点名或当前行程里的活动名")
    destination: str = Field(default="", max_length=40, description="终点地点名或当前行程里的活动名")
    origin_ref: str = Field(default="", max_length=80, description="可选起点引用（活动 ID、地点 ID 或 经度,纬度）")
    destination_ref: str = Field(default="", max_length=80, description="可选终点引用（活动 ID、地点 ID 或 经度,纬度）")
    city: str = Field(default="", max_length=20, description="城市；可留空使用行程/草案目的地")
    mode: RouteMode = Field(default="walk", description="出行方式：walk 步行、drive 驾车/打车、transit 公交/地铁、bike 骑行")


class GetTaskCandidatesArgs(ToolArgs):
    task: TaskName | None = None
    page_size: int = Field(default=6, ge=1, le=20)


class SelectCandidateArgs(ToolArgs):
    task: TaskName | None = None
    index: int | None = Field(default=None, ge=1, le=50, description="候选展示序号，1 起")
    name: str = Field(default="", max_length=40, description="候选名称或车次号")
    candidate_id: str = Field(default="", max_length=160, description="服务端返回的候选 ID；服务端仍会校验存在性")


class RefineSearchArgs(ToolArgs):
    task: TaskName | None = None
    sort: Literal["cheap", "expensive"] | None = None
    radius_m: int | None = Field(default=None, ge=100, le=50000)
    category: str = Field(default="", max_length=20)
    center: str = Field(default="", max_length=30)
    keyword: str = Field(default="", max_length=30)


class GetMoreResultsArgs(ToolArgs):
    task: TaskName | None = None


class SimulateItineraryArgs(ToolArgs):
    action: Literal["add", "remove", "reschedule", "resize", "shift_after"]
    target: str = Field(default="", max_length=80, description="目标活动 ID 或名称")
    activity_id: str = Field(default="", max_length=80, description="目标活动 ID")
    activity_name: str = Field(default="", max_length=80, description="目标活动名称")
    after_activity_id: str = Field(default="", max_length=80, description="新增活动插在哪个活动之后")
    candidate_ref: str = Field(default="", max_length=80, description="可选候选引用，仅作标识")
    ref: str = Field(default="", max_length=120, description="新增或模拟地点的已核实引用（如有）")
    day: int | None = Field(default=None, ge=1, le=30, description="仅当用户明确指定第几天时填写；留空表示智能分配到最合适的日期")
    start: str = Field(default="", max_length=5, description="仅当用户明确指定时间时填写；留空由服务端智能安排时段")
    end: str = Field(default="", max_length=5)
    duration_min: int | None = Field(default=None, ge=1, le=1440)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    delta_min: int | None = Field(default=None, ge=-1440, le=1440)
    delta_minutes: int | None = Field(default=None, ge=-1440, le=1440)
    policy: Literal["strict", "reflow"] | None = None


class CheckItineraryConflictsArgs(ToolArgs):
    day: int | None = Field(default=None, ge=1, le=30, description="只检查第几天；留空检查全部天数")
    policy: Literal["strict", "reflow"] = Field(default="strict", description="strict 不改其他活动；reflow 仅前向顺延可移动的后续站")
    action: Literal["check", "add", "remove", "reschedule", "resize", "shift_after"] = Field(default="check", description="check 只检查当前行程；其余动作在内存模拟候选")
    activity_id: str = Field(default="", max_length=80)
    ref: str = Field(default="", max_length=120, description="新增或模拟地点的已核实引用（如有）")
    activity_names: list[str] = Field(default_factory=list, max_length=8, description="要新增/删除/调整的活动名称；新增景点默认由服务端智能分配到合适日期，不需要先问用户第几天")
    after_activity_id: str = Field(default="", max_length=80)
    start: str = Field(default="", max_length=5)
    end: str = Field(default="", max_length=5)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    delta_minutes: int | None = Field(default=None, ge=-1440, le=1440)
    simulate: SimulateItineraryArgs | None = Field(default=None, description="可选模拟候选，例如 {action:'add', after_activity_id:'M', start:'17:10', duration_min:25, policy:'strict'}")


class BatchItineraryChange(ToolArgs):
    action: Literal["add", "remove", "reschedule", "resize", "shift_after"]
    activity_names: list[str] = Field(default_factory=list, max_length=8)
    activity_id: str = Field(default="", max_length=80)
    ref: str = Field(default="", max_length=120, description="新增地点的已核实引用（如有）")
    after_activity_id: str = Field(default="", max_length=80)
    day: int | None = Field(default=None, ge=1, le=30)
    start: str = Field(default="", max_length=5)
    end: str = Field(default="", max_length=5)
    duration_min: int | None = Field(default=None, ge=1, le=1440)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    delta_min: int | None = Field(default=None, ge=-1440, le=1440)
    delta_minutes: int | None = Field(default=None, ge=-1440, le=1440)


class ArrangeItineraryArgs(ToolArgs):
    add_activity_names: list[str] = Field(default_factory=list, max_length=8, description="要新增到行程的地点/景点名称；默认智能分配到最合适的日期")
    remove_activity_names: list[str] = Field(default_factory=list, max_length=8, description="要移除的当前行程活动名称或ID")
    day: int | None = Field(default=None, ge=1, le=30, description="仅当用户明确指定第几天时填写；留空由服务端结合坐标、通行耗时和松紧智能分配")
    start: str = Field(default="", max_length=5, description="可选新增景点参考开始时间 HH:MM；留空智能安排")
    duration_minutes: int | None = Field(default=None, ge=1, le=1440, description="可选新增景点停留分钟数；留空按 90 分钟")
    mode: Literal["walk", "drive", "transit", "bike"] = Field(default="walk", description="计算两两通行耗时的出行方式")
    note: str = Field(default="", max_length=200, description="可选补充偏好或重排说明，如“按顺路安排”“第2天优先”")


class PreviewItineraryChangeArgs(ToolArgs):
    action: Literal["add", "remove", "reschedule", "resize", "shift_after", "batch", "adopt_option", "replace"]
    activity_names: list[str] = Field(default_factory=list, max_length=8)
    activity_id: str = Field(default="", max_length=80)
    replace_activity: str = Field(default="", max_length=80, description="action=replace 时要被替换掉的现有行程活动名称或ID")
    replace_with: list[str] = Field(default_factory=list, max_length=4, description="action=replace 时替换上去的新地点名称，可来自当前推荐列表")
    ref: str = Field(default="", max_length=120, description="新增地点的已核实引用（如有）")
    after_activity_id: str = Field(default="", max_length=80, description="新增活动插在哪个活动之后")
    day: int | None = Field(default=None, ge=1, le=30)
    start: str = Field(default="", max_length=5)
    end: str = Field(default="", max_length=5)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440, description="新增或调整时长后的停留分钟数")
    delta_minutes: int | None = Field(default=None, ge=-1440, le=1440, description="shift_after 的整段平移分钟数，正数向后")
    policy: Literal["strict", "reflow"] = Field(default="strict", description="strict 只执行指定改动；reflow 仅前向顺延受影响的后续可移动活动，固定项不动")
    batch_changes: list[BatchItineraryChange] = Field(default_factory=list, max_length=12, description="action=batch 时的原子变更列表")
    option_id: str = Field(default="", max_length=40, description="action=adopt_option 时采纳的备选方案编号")
    option_index: int | None = Field(default=None, ge=1, le=8, description="action=adopt_option 时按展示序号选择")
    option_kind: Literal["", "reflow", "shorter_duration", "earlier_start"] = Field(default="", description="action=adopt_option 时按类型选择")
    adopt_option: dict | None = Field(default=None, description="直接采纳备选方案字典，例如 {kind:'reflow'} 或 {kind:'shorter_duration', activity_id:'X', duration_min:50}")


class SelectItineraryOptionArgs(ToolArgs):
    option_id: str = Field(default="", max_length=40, description="待选备选方案编号，如 opt-1")
    index: int | None = Field(default=None, ge=1, le=8, description="备选方案展示序号，1 起")
    kind: Literal["", "reflow", "shorter_duration", "earlier_start"] = Field(default="", description="按类型选择备选方案")


class PreviewJournalChangeArgs(ToolArgs):
    action: Literal["include", "generate", "preview"] = "preview"
    source_ids: list[str] = Field(default_factory=list, max_length=8)
    text: str = Field(default="", max_length=300)


class ManageTripDraftArgs(ToolArgs):
    action: Literal["update", "confirm", "cancel"] = Field(
        default="update",
        description="update 创建或补充草案字段；confirm 确认创建正式行程；cancel 放弃当前草案",
    )
    city: str = Field(default="", max_length=20, description="目的地城市")
    dates: list[str] = Field(default_factory=list, max_length=15, description="出发/旅行日期，YYYY-MM-DD")
    days: int | None = Field(default=None, ge=1, le=30, description="旅行天数")
    party_size: int | None = Field(default=None, ge=1, le=20, description="同行人数")
    budget_yuan: int | None = Field(default=None, ge=0, le=10000000, description="总预算（元）；0 表示不限")
    activities: list[str] = Field(default_factory=list, max_length=12, description="用户提到的想去活动或景点名称")
    reply: str = Field(default="", max_length=300, description="可选的自然语言回复")


class PlanTripItineraryArgs(ToolArgs):
    city: str = Field(default="", max_length=20, description="规划城市；可留空使用当前草案或行程城市")
    dates: list[str] = Field(default_factory=list, max_length=15, description="旅行日期 YYYY-MM-DD；可留空使用上下文日期")
    days: int | None = Field(default=None, ge=1, le=14, description="规划天数；可留空按日期跨度或上下文")
    origin: str = Field(default="", max_length=40, description="若从当前位置或某个地点附近规划多站路线，填写该地点名；整城规划留空")
    radius_m: int | None = Field(default=None, ge=300, le=50000, description="配合 origin 使用的附近范围半径（米）")
    day: int | None = Field(default=None, ge=1, le=14, description="只规划指定的第几天")
    interests: list[str] = Field(default_factory=list, max_length=6, description="用户明确说出的兴趣偏好，如博物馆、美食、古镇")


class JournalActionArgs(ToolArgs):
    action: Literal["record", "generate", "preview", "include", "recall", "omit", "correct", "complete", "join", "delete_page"] = Field(
        default="preview",
        description="手账或旅行记录业务动作：record 记录经历，generate/preview 预览或生成手账，join 把当前记录/照片/文案直接加入现有手账（可带 source_ids 如 m7），delete_page 删除现有手账的最后一页或指定页（如“删除最后一页手账”），include 加入来源，recall 查原话，omit 移出，correct 更正，complete 完成奇遇",
    )
    text: str = Field(default="", max_length=300, description="用户关于手账/旅行记录的原话或要记录的内容")
    source_ids: list[str] = Field(default_factory=list, max_length=8, description="加入手账时指定的已有记录/奇遇来源 ID")


class TripExpenseArgs(ToolArgs):
    action: Literal["add", "summary", "list", "delete"] = Field(
        default="summary",
        description="记账动作：add 记录一笔消费（如“花了20买海南鸡饭”），summary/list 查询预算、计划消费、已消费与剩余，delete 删除一笔消费。",
    )
    amount_yuan: float | None = Field(default=None, ge=0, le=10000000, description="金额（元），如 20 或 35.5；用户说 20 元/20 块时填 20")
    amount_fen: int | None = Field(default=None, ge=0, description="金额（分）；仅在明确按分计算时填写，通常用 amount_yuan")
    title: str = Field(default="", max_length=80, description="消费项目名称，如 海南鸡饭、打车、酒店")
    category: str = Field(default="", max_length=20, description="分类：餐饮/交通/住宿/门票/购物/娱乐/其他；不确定可留空由服务端推断")
    expense_id: str = Field(default="", max_length=80, description="action=delete 时要删除的支出编号")
    text: str = Field(default="", max_length=300, description="用户关于记账或花费的原话，用于兜底解析金额和项目")


class SearchMemoriesArgs(ToolArgs):
    query: str = Field(default="", max_length=100)


class GetUserPreferencesArgs(ToolArgs):
    pass


class GetTripRecordsArgs(ToolArgs):
    kind: str = Field(default="", max_length=20)


class FinishArgs(ToolArgs):
    reply: str = Field(default="", max_length=1500, description="给用户的最终自然语言回复")


SCHEMAS: dict[str, tuple[type[ToolArgs], str, bool]] = {
    # name: (args model, description, read_only)
    "get_trip_context": (
        GetTripContextArgs,
        "读取当前旅行或草案的统一上下文：城市、日期、人数、预算、已有活动、待确认选择、进行中的任务和候选摘要。",
        True,
    ),
    "get_itinerary": (
        GetItineraryArgs,
        "读取当前行程或草案的活动列表与版本，用于核对真实活动 ID、时间和是否锁定。",
        True,
    ),
    "search_trains": (
        SearchTrainsArgs,
        "按结构化条件查询火车/高铁/车次（途牛只读）。草案或行程已有目的地时可只说出出发地，服务端自动继承目的地和行程日期。",
        False,
    ),
    "search_hotels": (
        SearchHotelsArgs,
        "按结构化条件查询酒店（途牛只读）。缺失城市或日期时服务端会结合行程/草案上下文补全，仍缺失则追问。",
        False,
    ),
    "get_weather": (GetWeatherArgs, "查询城市天气（高德只读）。", True),
    "search_places": (SearchPlacesArgs, "按关键词查询城市地点/景点（高德只读）。", True),
    "search_nearby": (
        SearchNearbyArgs,
        "按中心地点、范围半径、类别查询附近推荐。缺少中心或半径时服务端会先追问范围，不会擅自默认；结果保存到工作记忆供分页。",
        False,
    ),
    "get_route": (GetRouteArgs, "查询地点之间指定出行方式（步行/驾车/公交地铁/骑行）的路线与耗时（高德只读，需要已有地点引用）。", True),
    "get_distance": (
        GetDistanceArgs,
        "查询两个地点之间指定出行方式的距离和耗时（高德只读）。可传地点名称或当前行程活动名；缺城市时服务端会结合行程/草案上下文或追问。",
        True,
    ),
    "get_task_candidates": (
        GetTaskCandidatesArgs,
        "读取工作记忆里最近一次查询的候选列表（带展示序号和稳定候选 ID），供选择和分页使用。",
        True,
    ),
    "select_candidate": (
        SelectCandidateArgs,
        "从工作记忆的候选中选择一项并生成待确认提案。必须由服务端校验候选序号/名称/ID、归属、版本和实时价格有效期。",
        False,
    ),
    "refine_search": (
        RefineSearchArgs,
        "修改当前查询条件：按价格排序、调整附近半径、换类别/中心或关键词。",
        False,
    ),
    "get_more_results": (
        GetMoreResultsArgs,
        "返回当前任务候选池的下一批结果，不重复已展示项，也不重新请求上游。",
        True,
    ),
    "check_itinerary_conflicts": (
        CheckItineraryConflictsArgs,
        "只读检查当前行程的时间/路程/预留/返程冲突，或在内存模拟 add/remove/reschedule/resize/shift_after 候选（strict 或 reflow）；不创建提案、不写正式行程。",
        True,
    ),
    "arrange_itinerary": (
        ArrangeItineraryArgs,
        "只读智能重排工具：把新增/移除后的完整活动集合放在一起，先补齐各地点经纬度和两两真实通行耗时矩阵，再按顺路程度、每天松紧和固定锚点重新安排所有活动的日期与起止时间，返回建议的 times/adds（不写正式行程、不生成提案）。用户要加景点、删景点、或没有指定第几天要智能分配时，先调用本工具排好顺序，再调用 preview_itinerary_change 生成待确认提案。",
        True,
    ),
    "preview_itinerary_change": (
        PreviewItineraryChangeArgs,
        "为正式行程生成待确认的增删、改期、调整时长、整段平移、替换某个活动或批量原子修改提案（action=batch 配 batch_changes，action=replace 配 replace_activity 与 replace_with 在原时段替换并自动顺延后续），也可用 action=adopt_option 采纳冲突返回的备选方案；会优先采用最近一次 arrange_itinerary 给出的智能排期；可带 policy=strict|reflow，自动检查时间与路程，不直接写入正式计划，仍需用户确认。",
        False,
    ),
    "select_itinerary_option": (
        SelectItineraryOptionArgs,
        "采纳最近一次行程冲突/体检返回的备选方案（reflow、缩短时长、提前开始），服务端会基于当前正式版本重新校验并生成新的待确认提案，不直接写正式计划。",
        False,
    ),
    "preview_journal_change": (
        PreviewJournalChangeArgs,
        "手账变更预览适配器：preview 生成展示层预览；include 把指定来源（source_ids 传记录编号如 m7，或用户要求把图片/文案加入现有手账）追加到最近一本现有手账并自动配图；generate 只读预览素材；preview 不直接写入正式手账。",
        False,
    ),
    "journal_action": (
        JournalActionArgs,
        "手账与旅行记录工具适配器：记录经历、查询/移出/更正记录、完成奇遇，把记录/照片/缩略文案加入最近一本现有手账（action=join，可带 source_ids 如 m7），或删除现有手账的一页（action=delete_page，text 写“最后一页/第2页”）；加入手账会直接追加页面并绑定照片，删除会真实改书稿并写入新版本。",
        False,
    ),
    "trip_expense": (
        TripExpenseArgs,
        "旅行记账工具：用户说“我花了20买了份海南鸡饭”“记账打车35元”“记一笔咖啡28元”时用 action=add 记录消费（金额用 amount_yuan 元，title 填消费项目）；用户问“花了多少钱/预算还剩多少/消费明细/账单”时用 action=summary 返回预算、计划消费、已消费和剩余；用户要删掉某笔消费时用 action=delete。不要把这些记账话术当作加入手账。",
        False,
    ),
    "manage_trip_draft": (
        ManageTripDraftArgs,
        "对话内新建行程草案适配器：用结构化字段创建或补充草案（城市、日期、天数、人数、预算、活动），confirm 确认创建正式行程，cancel 放弃草案。",
        False,
    ),
    "plan_trip_itinerary": (
        PlanTripItineraryArgs,
        "按城市/日期/天数或某个中心地点附近，用地图、天气、距离和偏好生成按天行程与可勾选的推荐景点（会返回结构化 suggestions 供用户勾选，不直接写正式行程；草案阶段会记入待确认草案）。用户要“推荐路线/两日推荐/换一批/附近怎么安排”时调用。",
        False,
    ),
    "search_memories": (SearchMemoriesArgs, "检索已授权记忆；不返回已删除或未授权的值。", True),
    "get_user_preferences": (GetUserPreferencesArgs, "读取当前有效的用户旅行偏好和来源。", True),
    "get_trip_records": (GetTripRecordsArgs, "读取当前旅行的记录/奇遇摘要。", True),
    "finish": (FinishArgs, "完成本轮决策并返回最终自然语言回复。", True),
}


def _json_schema(model: type[ToolArgs]) -> dict:
    schema = model.model_json_schema()
    schema.pop("title", None)
    schema.setdefault("type", "object")
    schema.setdefault("additionalProperties", False)
    return schema


def tool_schemas(names: list[str] | None = None) -> list[dict]:
    """作用：生成模型可见的 OpenAI 风格工具定义。
    输入：names 可选工具名子集。
    输出：工具定义列表。
    """
    selected = names or list(SCHEMAS.keys())
    rows = []
    for name in selected:
        if name not in SCHEMAS:
            continue
        model, description, _read_only = SCHEMAS[name]
        rows.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": _json_schema(model),
                },
            }
        )
    return rows
