"""Explorer Skill：先过滤再排序。只读，候选为空也是成功。"""
from datetime import timedelta  # 主题冷却 7 天

from app.agents.companion.skills.explorer.catalog import load_catalog  # 内置规则
from app.agents.companion.reminders import in_quiet  # 静默时段不发主动建议

WEIGHTS = {
    "interest": 0.25,
    "context": 0.30,
    "novelty": 0.10,
    "energy": 0.15,
    "feedback": 0.10,
    "material_gap": 0.10,
}  # 与 [explorer.weights] 一致
PROACTIVE = {"place_confirmed", "photo_shared", "weather_changed", "rest_started", "day_end"}  # 主动触发
MAX_ACTIVE = 1  # 同一时刻最多 1 个进行中
MAX_NEW = 2  # 每日最多 2 个新奇遇
REPEAT_DAYS = 7  # 跳过同主题冷却
MAX_MINUTES = 20  # 单项上限
MAX_COST = 0  # 不允许额外消费


def suggest(context: dict, preferences: dict, catalog: list[dict] | None, history: dict, trigger: str) -> dict:
    """作用：按情境过滤规则并选出一条建议。
    输入：context 为现场条件；preferences 为兴趣和禁忌；catalog 为规则，空则用内置；history 为已展示和跳过；trigger 为触发来源。
    输出：suggested 或 empty，含过滤原因和分项。不写行程，不出网。
    """
    context = dict(context or {})  # 复制，避免调用方被改
    preferences = dict(preferences or {})  # 兴趣和排除
    history = dict(history or {})  # 进度
    catalog = list(catalog or load_catalog())  # 默认内置
    blocked = _gate(context, history, trigger)  # 授权、静默、额度和进行中
    if blocked is not None:
        return blocked  # 主动路径在展示前就停
    layers = _layers(context, catalog)  # poi → scene → generic
    chosen = None  # 当前层最优
    filtered = []  # 被去掉的规则和原因
    used_layer = None  # 实际命中的层
    for name, rows in layers:
        scored = []  # 本层合格项
        for item in rows:
            reason = _reject(item, context, preferences, history)  # 硬条件
            if reason:
                filtered.append({"template_id": item["template_id"], "reason": reason})  # 记下原因
                continue
            parts = _scores(item, context, preferences, history, name)  # 分项 0–1
            scored.append((item, parts, _total(parts), -int(item.get("priority") or 1), item["template_id"]))  # 平分先看具体程度
        if scored:
            scored.sort(key=lambda row: (-row[2], row[3], row[4]))  # 加权和最大，再按优先级和编号
            chosen, parts, total, _prio, _tid = scored[0]  # 取一条
            used_layer = name  # 不再降级
            break
    if chosen is None:
        return {
            "status": "empty",
            "item": None,
            "filtered": filtered,
            "scores": None,
            "plan_writes": 0,
            "network": False,
        }  # 无合适任务也是成功
    return {
        "status": "suggested",
        "item": _view(chosen, context, used_layer),
        "filtered": filtered,
        "scores": {**parts, "total": round(total, 3)},
        "plan_writes": 0,
        "network": False,
    }  # 结构化对象，不含自动写入


def _gate(context: dict, history: dict, trigger: str) -> dict | None:
    """作用：主动发起前检查授权、静默和额度。
    输入：context、history、trigger。
    输出：需要拦截时返回 empty，否则为空。
    """
    empty = {
        "status": "empty",
        "item": None,
        "filtered": [],
        "scores": None,
        "plan_writes": 0,
        "network": False,
    }  # 共用空结果
    if trigger in PROACTIVE:
        if not history.get("consent"):
            empty["filtered"] = [{"template_id": "*", "reason": "NO_CONSENT"}]  # 未授权不发
            return empty
        moment = context.get("now")  # 可注入时钟
        if moment is not None and in_quiet(moment):
            empty["filtered"] = [{"template_id": "*", "reason": "QUIET"}]  # 静默不发
            return empty
        if int(history.get("proactive_today") or 0) >= MAX_NEW or int(history.get("new_today") or 0) >= MAX_NEW:
            empty["filtered"] = [{"template_id": "*", "reason": "DAILY_CAP"}]  # 主动占用两种额度
            return empty
    if int(history.get("active_count") or 0) >= MAX_ACTIVE:
        empty["filtered"] = [{"template_id": "*", "reason": "ACTIVE_CAP"}]  # 已有进行中
        return empty
    if trigger == "user_request" and int(history.get("new_today") or 0) >= MAX_NEW:
        empty["filtered"] = [{"template_id": "*", "reason": "DAILY_CAP"}]  # 用户点选也算新奇遇
        return empty
    return None  # 可以继续过滤规则


def _layers(context: dict, catalog: list[dict]) -> list[tuple[str, list[dict]]]:
    """作用：按 poi、场景、通用分层。当前层有规则才停留，没有规则才降一级。
    输入：context 含 poi_id 和 scene；catalog 为全部规则。
    输出：从高到低的层列表。
    """
    poi = str(context.get("poi_id") or "")  # 已确认地点
    scene = str(context.get("scene") or "")  # 可信场景
    poi_rows = [item for item in catalog if poi and poi in (item.get("poi_ids") or [])]  # 地点专用
    scene_rows = [
        item for item in catalog
        if item.get("scene") == scene and not (item.get("poi_ids") or [])
    ]  # 场景通用，不含已绑地点的规则
    generic = [item for item in catalog if item.get("scene") == "generic"]  # 情境不明
    if poi and poi_rows:
        return [("poi", poi_rows)]  # 该地点有规则时，过滤后为空也不降级
    if scene and scene not in {"", "unknown", "idle", "generic"} and scene_rows:
        return [("scene", scene_rows)]  # 有场景规则时停留，时间不够就空结果
    return [("generic", generic)]  # 未知场景只用通用观察


def _reject(item: dict, context: dict, preferences: dict, history: dict) -> str | None:
    """作用：用硬条件去掉不合格规则。
    输入：item 为规则；context、preferences、history。
    输出：原因码，通过时为空。
    """
    evidence = dict(context.get("evidence") or {})  # 现场证据，不能从地名推断
    exclusions = set(preferences.get("exclusions") or context.get("exclusions") or [])  # 用户禁忌
    if item["template_id"] in set(history.get("completed_templates") or []):
        return "ALREADY_DONE"  # 不同街景任务要换模板
    skipped = history.get("skipped_themes") or {}  # 主题到跳过时刻
    moment = context.get("now")  # 当前时刻
    skipped_at = skipped.get(item["theme"])  # 该主题上次跳过
    if skipped_at is not None and moment is not None and moment < skipped_at + timedelta(days=REPEAT_DAYS):
        return "THEME_COOLDOWN"  # 一周内同主题不再出现
    if int(item.get("minutes") or 0) > MAX_MINUTES or int(item.get("extra_cost_fen") or 0) > MAX_COST:
        return "OVER_LIMIT"  # 超过现场上限
    if int(item.get("travel_min") or 0) > 0:
        return "NEEDS_TRAVEL"  # 只要原地
    remaining = context.get("remaining_min")  # 已知空闲分钟，可空
    travel = int(context.get("travel_min") or 0)  # 额外路程
    if remaining is not None and int(item["minutes"]) + travel > int(remaining):
        return "TOO_LONG"  # 时间窗不够
    if travel > 0:
        return "NEEDS_TRAVEL"  # 上下文要求移动则不做现场任务
    for need in item.get("requirements") or []:
        if need == "photo_ok":
            if evidence.get("photo_ok") is False or evidence.get("shooting_rule") == "forbidden" or "photo" in exclusions:
                return "PHOTO_FORBIDDEN"  # 禁拍或用户不愿拍
            if evidence.get("photo_ok") is not True and evidence.get("shooting_rule") not in {"allowed"}:
                return "REQUIREMENT_MISSING"  # 拍摄条件未知时不给拍摄任务
        elif not evidence.get(need):
            return "REQUIREMENT_MISSING"  # 未点单、未见倒影、不在日出窗
    if item.get("output_type") == "photo" and (
        evidence.get("shooting_rule") == "forbidden" or "photo" in exclusions or evidence.get("photo_ok") is False
    ):
        return "PHOTO_FORBIDDEN"  # 禁忌不能因降级绕过
    energy = str(context.get("energy") or "unknown")  # 体力
    if energy == "low" and int(item.get("minutes") or 0) > 5:
        return "ENERGY"  # 过于费力排除
    return None  # 进入评分


def _scores(item: dict, context: dict, preferences: dict, history: dict, layer: str) -> dict:
    """作用：计算六项 0–1 分。
    输入：item、context、preferences、history、layer。
    输出：分项字典。
    """
    interests = dict(preferences.get("interests") or context.get("interests") or {})  # 主题兴趣
    theme = item["theme"]  # 当前主题
    if theme in interests:
        interest = 1.0 if interests[theme] else 0.0  # 明确拒绝应已过滤，这里按未匹配处理
    else:
        interest = 0.5  # 未表态
    if layer == "poi":
        context_score = 1.0  # 地点和现场条件完整
    elif layer == "scene":
        context_score = 0.8  # 场景匹配
    else:
        context_score = 0.5  # 通用
    shown = int((history.get("shown_themes") or {}).get(theme) or 0)  # 展示次数
    novelty = 1.0 if shown == 0 else max(0.0, 1.0 - 0.3 * shown)  # 近期同类递减
    energy = str(context.get("energy") or "unknown")  # 体力
    if energy == "unknown":
        energy_score = 0.5  # 未知中性
    else:
        energy_score = 1.0  # 低体力过长已排除，其余视为匹配
    accepted = int((history.get("accepted_themes") or {}).get(theme) or 0)  # 同类已接受
    displayed = int((history.get("shown_themes") or {}).get(theme) or 0)  # 同类已展示
    if displayed == 0 and accepted == 0:
        feedback = 0.5  # 无记录
    else:
        feedback = (accepted + 1) / (displayed + 2)  # 平滑
    materials = set(context.get("materials") or [])  # 已授权查看的当日素材类型
    consent = context.get("material_consent")  # 未授权看素材时中性
    output = item.get("output_type")  # photo、note、observation
    if consent is False:
        gap = 0.5  # 未授权统一中性
    elif output in materials:
        gap = 0.0  # 已有该类型
    else:
        gap = 1.0  # 缺该类型
    return {
        "interest": interest,
        "context": context_score,
        "novelty": round(novelty, 3),
        "energy": energy_score,
        "feedback": round(feedback, 3),
        "material_gap": gap,
    }  # 加权前的分项


def _total(parts: dict) -> float:
    """作用：按默认权重求和。
    输入：parts 为分项。
    输出：加权和。
    """
    return sum(WEIGHTS[key] * float(parts[key]) for key in WEIGHTS)  # 六项之和为 1


def _view(item: dict, context: dict, layer: str) -> dict:
    """作用：收成给主控的结构化建议。
    输入：item 为规则；context 为情境；layer 为命中层。
    输出：不含自动写入动作的对象。
    """
    photo = item.get("photo")  # 构图可空
    shooting = (context.get("evidence") or {}).get("shooting_rule")  # 禁拍时去掉拍摄动作
    actions = list(item.get("allowed_actions") or [])  # 允许的动作
    if shooting == "forbidden":
        actions = [name for name in actions if name != "save_material"]  # 禁拍只留文字
        photo = None  # 不给拍摄指令
    return {
        "status": "suggested",
        "template_id": item["template_id"],
        "theme": item["theme"],
        "scene": item["scene"],
        "scope": "on_site",
        "minutes": item["minutes"],
        "extra_cost_fen": 0,
        "requires_plan_change": False,
        "prompt": item["prompt"],
        "alternative": item["alternative"],
        "allowed_actions": actions,
        "output_type": item["output_type"],
        "layer": layer,
        "photo": photo,
        "evidence_ids": list(context.get("evidence_ids") or []),
        "version": item["version"],
        "source_ids": list(item.get("source_ids") or []),
    }  # 主控再决定是否展示
